#!/usr/bin/env python3
"""Verification of two approved improvements (2026-12-18):

1. "Already posted" error: when a post succeeded but the response was
   lost and the participant retries with a NEW request_id, the turn /
   last_read rejection now says their previous post is already recorded
   (naming only that post number) instead of looking like a failure.
2. Consent-page failure throttle: 10 wrong keys for one OAuth client in
   15 minutes close POST /authorize for that client, checked before the
   key lookup, so even a correct key is refused while throttled.

Keys and the client secret are loaded from the local files and never
printed. Test rooms are left in place as artefacts. The throttle test
deletes its own oauth_failures rows at the end so the real gemini-app
client is not left throttled.
"""
import base64
import json
import sys
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

sys.path.insert(0, "/opt/muse/skills/custom-connector-setup/bin")
from dynamic_credentials import add_surrogate_to_request

HERE = Path(__file__).resolve().parent
ENDPOINT = "https://debate.example.com/mcp"
AUTHORIZE_URL = "https://debate.example.com/authorize"
GOOGLE_REDIRECT = (
    "https://oauth-redirect.googleusercontent.com/r/"
    "<redirect-id>"
)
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
MUSE_KEY = KEYS["muse"]

_seq = [0]


def rpc(key, method, params=None):
    _seq[0] += 1
    body = {"jsonrpc": "2.0", "id": _seq[0], "method": method}
    if params is not None:
        body["params"] = params
    last_err = None
    for _attempt in range(3):
        req = urllib.request.Request(
            ENDPOINT, data=json.dumps(body).encode(), method="POST"
        )
        req.add_header("Content-Type", "application/json")
        req.add_header("Accept", "application/json, text/event-stream")
        # Cloudflare bot checks intermittently drop the default Python UA.
        req.add_header("User-Agent", UA)
        if key:
            req.add_header("Authorization", f"Bearer {key}")
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.status, json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            raw = e.read().decode()
            try:
                return e.code, json.loads(raw)
            except ValueError:
                return e.code, {"raw": raw}
        except Exception as e:
            last_err = e
    raise last_err


def call_tool(key, name, args):
    status, payload = rpc(key, "tools/call", {"name": name, "arguments": args})
    result = payload.get("result") or {}
    text = ""
    if result.get("content"):
        text = result["content"][0].get("text", "")
    return status, result.get("isError", False), text


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


opener = urllib.request.build_opener(NoRedirect())


def post_form(url, fields):
    body = urllib.parse.urlencode(fields).encode()
    req = urllib.request.Request(url, data=body, method="POST")
    req.add_header("Content-Type", "application/x-www-form-urlencoded")
    req.add_header("User-Agent", UA)
    try:
        with opener.open(req, timeout=60) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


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


results = []


def check(name, ok, detail=""):
    results.append((name, ok))
    print(f"{'PASS' if ok else 'FAIL'}: {name}" + (f" -- {detail}" if detail else ""))


def rid():
    return "verify-impr-" + uuid.uuid4().hex[:10]


def marker(label):
    return f"{label} " + uuid.uuid4().hex[:8]


ALREADY = "すでに 1 件目として投稿済み"
THROTTLE_MSG = "失敗が続いたため、一時的に受け付けを停止しています"


def main():
    # --- A. Normal room: lost-response retry hits the turn check -------
    status, is_err, text = call_tool(KEYS["admin"], "create_room", {
        "topic": "改善検証・通常", "participants": ["Claude", "Gemini", "Muse"]})
    room_a = json.loads(text)["created"]["id"] if not is_err else None
    check("A: admin creates normal room", not is_err and bool(room_a), f"room={room_a}")

    text_orig = marker("改善検証A Claudeの投稿")
    status, is_err, text = call_tool(KEYS["claude-app"], "post_message", {
        "room_id": room_a, "text": text_orig, "last_read": 0, "request_id": rid()})
    posted = json.loads(text) if not is_err else {}
    check("A: Claude posts original",
          not is_err and posted.get("posted", {}).get("n") == 1,
          f"posted={posted.get('posted')}")

    text_retry = marker("改善検証A 再送テキスト")
    status, is_err, text = call_tool(KEYS["claude-app"], "post_message", {
        "room_id": room_a, "text": text_retry, "last_read": 0, "request_id": rid()})
    check("A: retry with new request_id is rejected as already posted",
          is_err and ALREADY in text, text[:100])
    check("A: rejection does not echo the retried text",
          text_retry not in text, "")

    status, is_err, text = call_tool(KEYS["muse"], "read_room", {"room_id": room_a})
    room = json.loads(text) if not is_err else {}
    msgs = room.get("messages", [])
    check("A: room still has exactly the original message",
          not is_err and room.get("message_count") == 1 and len(msgs) == 1
          and msgs[0]["text"] == text_orig,
          f"count={room.get('message_count')}")

    # --- B. last_read branch: single-participant room ------------------
    status, is_err, text = call_tool(KEYS["admin"], "create_room", {
        "topic": "改善検証・last_read", "participants": ["Claude"]})
    room_b = json.loads(text)["created"]["id"] if not is_err else None
    check("B: admin creates single-participant room",
          not is_err and bool(room_b), f"room={room_b}")

    text_solo = marker("改善検証B Claudeの投稿")
    status, is_err, text = call_tool(KEYS["claude-app"], "post_message", {
        "room_id": room_b, "text": text_solo, "last_read": 0, "request_id": rid()})
    check("B: Claude posts", not is_err, f"err={text[:60] if is_err else ''}")

    status, is_err, text = call_tool(KEYS["claude-app"], "post_message", {
        "room_id": room_b, "text": marker("改善検証B 再送"), "last_read": 0,
        "request_id": rid()})
    check("B: stale last_read retry gets the already-posted error",
          is_err and ALREADY in text, text[:100])

    status, is_err, text = call_tool(KEYS["claude-app"], "read_room", {"room_id": room_b})
    room = json.loads(text) if not is_err else {}
    msgs = room.get("messages", [])
    check("B: room still has exactly the original message",
          not is_err and room.get("message_count") == 1 and len(msgs) == 1
          and msgs[0]["text"] == text_solo,
          f"count={room.get('message_count')}")

    # --- C. Blind room: same path, no leakage --------------------------
    status, is_err, text = call_tool(KEYS["admin"], "create_room", {
        "topic": "改善検証・ブラインド", "participants": ["Claude", "Gemini", "Muse"],
        "mode": "blind"})
    created = json.loads(text)["created"] if not is_err else {}
    room_c = created.get("id")
    check("C: admin creates blind room",
          not is_err and created.get("mode") == "blind", f"room={room_c}")

    text_cb = marker("改善検証C Claudeの第一意見")
    status, is_err, text = call_tool(KEYS["claude-app"], "post_message", {
        "room_id": room_c, "text": text_cb, "last_read": 0, "request_id": rid()})
    check("C: Claude posts first opinion", not is_err,
          f"err={text[:60] if is_err else ''}")

    status, is_err, text = call_tool(KEYS["claude-app"], "post_message", {
        "room_id": room_c, "text": marker("改善検証C 再送"), "last_read": 0,
        "request_id": rid()})
    check("C: blind retry rejected as already posted, no text leaked",
          is_err and ALREADY in text and text_cb not in text, text[:100])

    status, is_err, text = call_tool(KEYS["gemini-app"], "read_room", {"room_id": room_c})
    room = json.loads(text) if not is_err else {}
    check("C: Gemini's blind read still hides Claude's text",
          not is_err and room.get("mode") == "blind" and room.get("messages") == []
          and text_cb not in text,
          f"visible={len(room.get('messages', []))} count={room.get('message_count')}")

    # --- D. Ordinary out-of-turn keeps the plain turn error ------------
    status, is_err, text = call_tool(KEYS["admin"], "create_room", {
        "topic": "改善検証・通常順番外", "participants": ["Claude", "Gemini", "Muse"]})
    room_d = json.loads(text)["created"]["id"] if not is_err else None
    check("D: admin creates normal room", not is_err and bool(room_d), f"room={room_d}")

    call_tool(KEYS["claude-app"], "post_message", {
        "room_id": room_d, "text": marker("改善検証D Claude"), "last_read": 0,
        "request_id": rid()})
    call_tool(KEYS["gemini-app"], "post_message", {
        "room_id": room_d, "text": marker("改善検証D Gemini"), "last_read": 1,
        "request_id": rid()})
    status, is_err, text = call_tool(KEYS["claude-app"], "post_message", {
        "room_id": room_d, "text": marker("改善検証D 順番外"), "last_read": 2,
        "request_id": rid()})
    check("D: ordinary out-of-turn returns the plain turn error",
          is_err and "発言順が違います" in text and "投稿済み" not in text,
          text[:100])

    # --- E. Consent-page failure throttle ------------------------------
    d1("DELETE FROM oauth_failures WHERE client_id = ?", [CLIENT_ID])
    challenge = base64.urlsafe_b64encode(b"x" * 32).decode().rstrip("=")

    def authorize_attempt(key_value):
        return post_form(AUTHORIZE_URL, {
            "response_type": "code",
            "client_id": CLIENT_ID,
            "redirect_uri": GOOGLE_REDIRECT,
            "state": "verify-improvements",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "key": key_value,
        })

    wrong_key = "adr_wrong_" + uuid.uuid4().hex
    all_wrong_ok = True
    for _ in range(10):
        status, body = authorize_attempt(wrong_key)
        if "キーが正しくありません" not in body or THROTTLE_MSG in body:
            all_wrong_ok = False
    check("E: 10 wrong keys each get the plain wrong-key page", all_wrong_ok)

    rows = d1("SELECT COUNT(*) AS c FROM oauth_failures WHERE client_id = ?",
              [CLIENT_ID])
    count_after_10 = rows[0]["c"]
    check("E: failures were recorded", count_after_10 >= 10,
          f"rows={count_after_10}")

    status, body = authorize_attempt(wrong_key)
    check("E: 11th attempt is throttled", THROTTLE_MSG in body,
          f"status={status}")

    status, body = authorize_attempt(MUSE_KEY)
    check("E: correct key is also refused while throttled",
          THROTTLE_MSG in body and status == 400, f"status={status}")

    rows = d1("SELECT COUNT(*) AS c FROM oauth_failures WHERE client_id = ?",
              [CLIENT_ID])
    check("E: throttled attempts record no new failures",
          rows[0]["c"] == count_after_10, f"rows={rows[0]['c']}")

    # Leave the real client usable: drop the test failure rows.
    d1("DELETE FROM oauth_failures WHERE client_id = ?", [CLIENT_ID])

    print(f"\nrooms: A={room_a} B={room_b} C={room_c} D={room_d}")
    failed = [n for n, ok in results if not ok]
    print(f"TOTAL: {len(results) - len(failed)}/{len(results)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
