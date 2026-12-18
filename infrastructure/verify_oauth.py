#!/usr/bin/env python3
"""End-to-end verification of the OAuth 2.0 layer on ai-debate-room.

Secrets (participant keys, client secret, issued tokens) are loaded or
held in memory only and never printed. The gemini-app client's
redirect_uris ends up containing exactly the real Google redirect URI.
"""
import base64
import hashlib
import json
import secrets
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, "/opt/muse/skills/custom-connector-setup/bin")
from dynamic_credentials import add_surrogate_to_request

HERE = Path(__file__).resolve().parent
HOST = "https://debate.example.com"
DEV_HOST = "https://ai-debate-room.example.workers.dev"
GOOGLE_REDIRECT = (
    "https://oauth-redirect.googleusercontent.com/r/"
    "<redirect-id>"
)
EXAMPLE_REDIRECT = "https://example.com/callback"
UA = "Mozilla/5.0"

ACCOUNT = "<cloudflare-account-id>"
DB = "<d1-database-id>"


def load_kv(path):
    out = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if ": " in line:
            label, value = line.split(": ", 1)
            out[label.strip()] = value.strip()
    return out


KEYS = load_kv(HERE / "keys.local.txt")
CLIENT = load_kv(HERE / "oauth-clients.local.txt")
CLIENT_ID = CLIENT["gemini-app-client"]
CLIENT_SECRET = CLIENT["gemini-app-secret"]
MUSE_KEY = KEYS["muse"]


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


opener = urllib.request.build_opener(NoRedirect())


def http(method, url, data=None, headers=None, form=False):
    body = None
    hdrs = {"User-Agent": UA}
    if form:
        body = urllib.parse.urlencode(data).encode()
        hdrs["Content-Type"] = "application/x-www-form-urlencoded"
    elif data is not None:
        body = json.dumps(data).encode()
        hdrs["Content-Type"] = "application/json"
    if headers:
        hdrs.update(headers)
    last_err = None
    for _ in range(3):
        req = urllib.request.Request(url, data=body, method=method, headers=hdrs)
        try:
            with opener.open(req, timeout=60) as r:
                return r.status, dict(r.headers), r.read().decode()
        except urllib.error.HTTPError as e:
            return e.code, dict(e.headers), e.read().decode()
        except Exception as e:
            last_err = e
    raise last_err


def d1(sql, params=None):
    body = {"sql": sql}
    if params:
        body["params"] = params
    req = urllib.request.Request(
        f"https://api.cloudflare.com/client/v4/accounts/{ACCOUNT}/d1/database/{DB}/query",
        data=json.dumps(body).encode(), method="POST",
    )
    req.add_header("Content-Type", "application/json")
    add_surrogate_to_request(req, "custom.cloudflare",
                             allowed_hosts=["api.cloudflare.com"])
    with urllib.request.urlopen(req, timeout=60) as r:
        payload = json.loads(r.read().decode())
    if not payload.get("success"):
        raise RuntimeError(f"D1 failed: {payload.get('errors')}")
    return payload["result"]


def set_redirect_uris(uris):
    d1("UPDATE oauth_clients SET redirect_uris = ? WHERE client_id = ?",
       [json.dumps(uris), CLIENT_ID])


def b64url(raw):
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


results = []


def check(name, ok, detail=""):
    results.append((name, ok))
    print(f"{'PASS' if ok else 'FAIL'}: {name}" + (f" -- {detail}" if detail else ""))


def main():
    # 1. Well-known endpoints on both hostnames
    for base in (HOST, DEV_HOST):
        status, _, body = http("GET", base + "/.well-known/oauth-protected-resource")
        try:
            doc = json.loads(body)
        except ValueError:
            doc = {}
        check(f"protected-resource metadata ({base})",
              status == 200
              and doc.get("resource") == "https://debate.example.com"
              and doc.get("authorization_servers") == ["https://debate.example.com"],
              f"status={status}")
        status, _, body = http("GET", base + "/.well-known/oauth-authorization-server")
        try:
            doc = json.loads(body)
        except ValueError:
            doc = {}
        check(f"authorization-server metadata ({base})",
              status == 200
              and doc.get("issuer") == "https://debate.example.com"
              and doc.get("authorization_endpoint") == "https://debate.example.com/authorize"
              and doc.get("token_endpoint") == "https://debate.example.com/token"
              and doc.get("response_types_supported") == ["code"]
              and doc.get("grant_types_supported") == ["authorization_code", "refresh_token"]
              and doc.get("code_challenge_methods_supported") == ["S256"]
              and doc.get("token_endpoint_auth_methods_supported")
              == ["client_secret_post", "client_secret_basic"],
              f"status={status}")

    # PKCE material for the test flow
    verifier = secrets.token_urlsafe(48)
    challenge = b64url(hashlib.sha256(verifier.encode()).digest())
    auth_params = {
        "response_type": "code",
        "client_id": CLIENT_ID,
        "state": "oauth-verify-state",
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }

    # 2. Unregistered redirect_uri is rejected (example.com not yet added)
    q = urllib.parse.urlencode({**auth_params, "redirect_uri": EXAMPLE_REDIRECT})
    status, _, body = http("GET", f"{HOST}/authorize?{q}")
    check("authorize with unregistered redirect_uri rejected",
          status == 400 and "redirect_uri" in body, f"status={status}")

    # 3. Temporarily register the example callback
    set_redirect_uris([EXAMPLE_REDIRECT])

    q = urllib.parse.urlencode({**auth_params, "redirect_uri": EXAMPLE_REDIRECT})
    status, _, body = http("GET", f"{HOST}/authorize?{q}")
    check("authorize returns consent page",
          status == 200 and 'name="key"' in body and "参加者キー" in body,
          f"status={status}")

    # Wrong participant key -> consent page re-rendered with an error, no code
    status, headers, body = http(
        "POST", HOST + "/authorize",
        data={**auth_params, "redirect_uri": EXAMPLE_REDIRECT, "key": "adr_wrong"},
        form=True)
    check("authorize with wrong key re-renders error",
          status == 400 and "キーが正しくありません" in body, f"status={status}")

    # Correct muse key -> 302 with code + state
    status, headers, _ = http(
        "POST", HOST + "/authorize",
        data={**auth_params, "redirect_uri": EXAMPLE_REDIRECT, "key": MUSE_KEY},
        form=True)
    location = headers.get("Location", "")
    parsed = urllib.parse.urlparse(location)
    qs = urllib.parse.parse_qs(parsed.query)
    code = (qs.get("code") or [None])[0]
    check("authorize with muse key redirects with code and state",
          status == 302 and bool(code) and qs.get("state") == ["oauth-verify-state"]
          and location.startswith(EXAMPLE_REDIRECT),
          f"status={status}")

    token_form = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": EXAMPLE_REDIRECT,
        "client_id": CLIENT_ID,
        "client_secret": CLIENT_SECRET,
    }

    # Wrong PKCE verifier is rejected (and must not consume the code)
    status, _, body = http("POST", HOST + "/token",
                           data={**token_form, "code_verifier": "wrong-verifier"},
                           form=True)
    check("token with wrong code_verifier rejected",
          status == 400 and "invalid_grant" in body, f"status={status}")

    # Correct verifier -> tokens (client_secret_post)
    status, _, body = http("POST", HOST + "/token",
                           data={**token_form, "code_verifier": verifier}, form=True)
    tokens = json.loads(body) if status == 200 else {}
    access = tokens.get("access_token")
    refresh = tokens.get("refresh_token")
    check("token exchange returns access + refresh tokens",
          status == 200 and bool(access) and bool(refresh)
          and tokens.get("token_type") == "Bearer"
          and tokens.get("expires_in") == 86400,
          f"status={status}")

    # Code replay is rejected
    status, _, body = http("POST", HOST + "/token",
                           data={**token_form, "code_verifier": verifier}, form=True)
    check("authorization code cannot be replayed",
          status == 400 and "invalid_grant" in body, f"status={status}")

    # MCP with the OAuth access token
    status, _, body = http("POST", HOST + "/mcp", data={
        "jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": "2025-03-26", "capabilities": {},
                   "clientInfo": {"name": "verify-oauth", "version": "1"}},
    }, headers={"Authorization": f"Bearer {access}",
                "Accept": "application/json, text/event-stream"})
    doc = json.loads(body) if status == 200 else {}
    check("MCP initialize with OAuth access token",
          status == 200
          and (doc.get("result") or {}).get("serverInfo", {}).get("name") == "ai-debate-room",
          f"status={status}")

    status, _, body = http("POST", HOST + "/mcp", data={
        "jsonrpc": "2.0", "id": 2, "method": "tools/call",
        "params": {"name": "list_rooms", "arguments": {}},
    }, headers={"Authorization": f"Bearer {access}",
                "Accept": "application/json, text/event-stream"})
    doc = json.loads(body) if status == 200 else {}
    text = ((doc.get("result") or {}).get("content") or [{}])[0].get("text", "")
    check("MCP list_rooms with OAuth access token",
          status == 200 and "<room-id-2>" in text, f"status={status}")

    # Refresh grant (client_secret_basic this time), then old refresh dies
    basic = base64.b64encode(
        f"{urllib.parse.quote(CLIENT_ID, safe='')}:{urllib.parse.quote(CLIENT_SECRET, safe='')}".encode()
    ).decode()
    status, _, body = http("POST", HOST + "/token",
                           data={"grant_type": "refresh_token", "refresh_token": refresh},
                           form=True, headers={"Authorization": f"Basic {basic}"})
    tokens2 = json.loads(body) if status == 200 else {}
    check("refresh grant (client_secret_basic) issues a new pair",
          status == 200 and bool(tokens2.get("access_token"))
          and bool(tokens2.get("refresh_token"))
          and tokens2.get("refresh_token") != refresh,
          f"status={status}")
    status, _, body = http("POST", HOST + "/token",
                           data={"grant_type": "refresh_token", "refresh_token": refresh},
                           form=True, headers={"Authorization": f"Basic {basic}"})
    check("old refresh token cannot be reused",
          status == 400 and "invalid_grant" in body, f"status={status}")

    # Unauthenticated MCP 401 carries the resource_metadata challenge
    status, headers, _ = http("POST", HOST + "/mcp", data={
        "jsonrpc": "2.0", "id": 3, "method": "tools/list", "params": {}},
        headers={"Accept": "application/json, text/event-stream"})
    check("MCP 401 includes WWW-Authenticate resource_metadata",
          status == 401 and "resource_metadata" in headers.get("WWW-Authenticate", ""),
          f"status={status}")

    # Request log shows the OAuth-authenticated MCP calls under muse
    rows = d1("SELECT key_label, action FROM events WHERE action = 'request'"
              " ORDER BY id DESC LIMIT 12")[0]["results"]
    oauth_rows = [r for r in rows if r["key_label"] == "muse"]
    check("request log records OAuth MCP calls as muse",
          len(oauth_rows) >= 2, f"recent muse request rows={len(oauth_rows)}")

    # 4. Final state: redirect_uris is exactly the real Google URI
    set_redirect_uris([GOOGLE_REDIRECT])
    rows = d1("SELECT redirect_uris FROM oauth_clients WHERE client_id = ?",
              [CLIENT_ID])[0]["results"]
    stored = json.loads(rows[0]["redirect_uris"])
    check("redirect_uris final state is exactly the Google URI",
          stored == [GOOGLE_REDIRECT], f"stored={stored}")

    # Consent page is served for the real Google redirect (no POST made)
    q = urllib.parse.urlencode({**auth_params, "redirect_uri": GOOGLE_REDIRECT})
    status, _, body = http("GET", f"{HOST}/authorize?{q}")
    check("authorize with Google redirect_uri returns consent page",
          status == 200 and 'name="key"' in body, f"status={status}")

    # And example.com is rejected again now that it was removed
    q = urllib.parse.urlencode({**auth_params, "redirect_uri": EXAMPLE_REDIRECT})
    status, _, _ = http("GET", f"{HOST}/authorize?{q}")
    check("example.com redirect rejected after removal", status == 400,
          f"status={status}")

    failed = [n for n, ok in results if not ok]
    print(f"TOTAL: {len(results) - len(failed)}/{len(results)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
