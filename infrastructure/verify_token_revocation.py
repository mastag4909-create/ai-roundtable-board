#!/usr/bin/env python3
"""Verify that revoking a participant key invalidates its OAuth tokens.

Creates a temporary participant key and a temporary OAuth client
(redirect https://example.com/callback), runs the full authorization
flow, confirms the access token works, revokes the key, and confirms:
  - the previously issued access token now gets 401,
  - the refresh token can no longer mint new tokens (invalid_grant),
  - the raw key itself is rejected.
Then deletes the temp key, client, codes and tokens and confirms the
cleanup. All raw secrets are held in memory only and never printed.
"""
import base64
import hashlib
import json
import secrets
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, "/opt/muse/skills/custom-connector-setup/bin")
from dynamic_credentials import add_surrogate_to_request

HERE = Path(__file__).resolve().parent
HOST = "https://debate.example.com"
EXAMPLE_REDIRECT = "https://example.com/callback"
UA = "Mozilla/5.0"

ACCOUNT = "<cloudflare-account-id>"
DB = "<d1-database-id>"

SUFFIX = secrets.token_hex(4)
TEMP_LABEL = f"temp-revoke-{SUFFIX}"
TEMP_SPEAKER = "TempRevoke"
TEMP_KEY = "adr_" + secrets.token_hex(32)
CLIENT_ID = f"temp-revoke-{SUFFIX}"
CLIENT_SECRET = secrets.token_urlsafe(36)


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
    return payload["result"][0]["results"]


def mcp_initialize(bearer):
    status, _, body = http("POST", HOST + "/mcp", data={
        "jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": "2025-03-26", "capabilities": {},
                   "clientInfo": {"name": "verify-token-revocation", "version": "1"}},
    }, headers={"Authorization": f"Bearer {bearer}",
                "Accept": "application/json, text/event-stream"})
    return status, body


def b64url(raw):
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


results = []


def check(name, ok, detail=""):
    results.append((name, ok))
    print(f"{'PASS' if ok else 'FAIL'}: {name}" + (f" -- {detail}" if detail else ""))


def cleanup():
    d1("DELETE FROM oauth_tokens WHERE key_label = ?", [TEMP_LABEL])
    d1("DELETE FROM oauth_codes WHERE key_label = ?", [TEMP_LABEL])
    d1("DELETE FROM oauth_clients WHERE client_id = ?", [CLIENT_ID])
    d1("DELETE FROM keys WHERE label = ?", [TEMP_LABEL])


def main():
    try:
        # Setup: temp key (hash only in D1) and temp OAuth client.
        now = datetime.now(timezone.utc).isoformat()
        d1("INSERT INTO keys(label, key_hash, role, speaker, created_at, revoked)"
           " VALUES(?,?,?,?,?,0)",
           [TEMP_LABEL, hashlib.sha256(TEMP_KEY.encode()).hexdigest(),
            "participant", TEMP_SPEAKER, now])
        d1("INSERT INTO oauth_clients(client_id, secret_hash, name, redirect_uris, created_at)"
           " VALUES(?,?,?,?,?)",
           [CLIENT_ID, hashlib.sha256(CLIENT_SECRET.encode()).hexdigest(),
            "temp-revoke-test", json.dumps([EXAMPLE_REDIRECT]), now])
        check("temp key and client registered", True, f"label={TEMP_LABEL}")

        verifier = secrets.token_urlsafe(48)
        challenge = b64url(hashlib.sha256(verifier.encode()).digest())
        auth_params = {
            "response_type": "code",
            "client_id": CLIENT_ID,
            "redirect_uri": EXAMPLE_REDIRECT,
            "state": "revocation-verify",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }

        status, _, body = http(
            "GET", f"{HOST}/authorize?{urllib.parse.urlencode(auth_params)}")
        check("authorize returns consent page for temp client",
              status == 200 and 'name="key"' in body, f"status={status}")

        status, headers, _ = http(
            "POST", HOST + "/authorize",
            data={**auth_params, "key": TEMP_KEY}, form=True)
        location = headers.get("Location", "")
        code = (urllib.parse.parse_qs(
            urllib.parse.urlparse(location).query).get("code") or [None])[0]
        check("authorize with temp key redirects with code",
              status == 302 and bool(code), f"status={status}")

        status, _, body = http("POST", HOST + "/token", data={
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": EXAMPLE_REDIRECT,
            "client_id": CLIENT_ID,
            "client_secret": CLIENT_SECRET,
            "code_verifier": verifier,
        }, form=True)
        tokens = json.loads(body) if status == 200 else {}
        access1, refresh1 = tokens.get("access_token"), tokens.get("refresh_token")
        check("token exchange returns access + refresh tokens",
              status == 200 and bool(access1) and bool(refresh1),
              f"status={status}")

        status, body = mcp_initialize(access1)
        doc = json.loads(body) if status == 200 else {}
        check("MCP initialize with access token (before revocation)",
              status == 200
              and (doc.get("result") or {}).get("serverInfo", {}).get("name")
              == "ai-debate-room",
              f"status={status}")

        # Refresh rotation works while the key is active.
        status, _, body = http("POST", HOST + "/token", data={
            "grant_type": "refresh_token",
            "refresh_token": refresh1,
            "client_id": CLIENT_ID,
            "client_secret": CLIENT_SECRET,
        }, form=True)
        tokens2 = json.loads(body) if status == 200 else {}
        access2, refresh2 = tokens2.get("access_token"), tokens2.get("refresh_token")
        check("refresh grant issues a new pair (before revocation)",
              status == 200 and bool(access2) and bool(refresh2)
              and refresh2 != refresh1,
              f"status={status}")

        status, _ = mcp_initialize(access2)
        check("MCP initialize with refreshed access token", status == 200,
              f"status={status}")

        # Revoke the participant key.
        d1("UPDATE keys SET revoked = 1 WHERE label = ?", [TEMP_LABEL])
        rows = d1("SELECT revoked FROM keys WHERE label = ?", [TEMP_LABEL])
        check("temp key is revoked in D1", rows and rows[0]["revoked"] == 1)

        status, _ = mcp_initialize(access2)
        check("access token rejected after key revocation (401)",
              status == 401, f"status={status}")
        status, _ = mcp_initialize(access1)
        check("earlier access token also rejected after revocation (401)",
              status == 401, f"status={status}")

        status, _, body = http("POST", HOST + "/token", data={
            "grant_type": "refresh_token",
            "refresh_token": refresh2,
            "client_id": CLIENT_ID,
            "client_secret": CLIENT_SECRET,
        }, form=True)
        check("refresh grant rejected after key revocation",
              status == 400 and "invalid_grant" in body, f"status={status}")

        status, _ = mcp_initialize(TEMP_KEY)
        check("raw temp key itself rejected after revocation (401)",
              status == 401, f"status={status}")
    finally:
        cleanup()

    counts = {
        "keys": d1("SELECT COUNT(*) AS c FROM keys WHERE label = ?",
                   [TEMP_LABEL])[0]["c"],
        "oauth_clients": d1(
            "SELECT COUNT(*) AS c FROM oauth_clients WHERE client_id = ?",
            [CLIENT_ID])[0]["c"],
        "oauth_codes": d1(
            "SELECT COUNT(*) AS c FROM oauth_codes WHERE key_label = ?",
            [TEMP_LABEL])[0]["c"],
        "oauth_tokens": d1(
            "SELECT COUNT(*) AS c FROM oauth_tokens WHERE key_label = ?",
            [TEMP_LABEL])[0]["c"],
    }
    check("cleanup removed temp key, client, codes and tokens",
          all(v == 0 for v in counts.values()), f"counts={counts}")

    failed = [n for n, ok in results if not ok]
    print(f"TOTAL: {len(results) - len(failed)}/{len(results)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
