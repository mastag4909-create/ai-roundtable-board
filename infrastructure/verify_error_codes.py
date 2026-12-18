#!/usr/bin/env python3
"""Verify the machine-readable [code: XXX] prefixes on rejections.

post_message rejections carry a stable code at the start of the
message so an AI client can distinguish states mechanically, while the
human-readable Japanese text (including the "すでに n 件目として
投稿済みです" wording) is unchanged:
  ALREADY_POSTED, DUPLICATE_REQUEST_ID, TURN_ORDER,
  LAST_READ_MISMATCH, ROOM_LOCKED, ROOM_NOT_FOUND, TOO_LONG.
create_room / reveal_room admin-only rejections carry ADMIN_ONLY.
Blind safety: no code or message may contain another participant's
hidden text.

Keys are loaded from keys.local.txt and never printed. Test rooms are
left in place as artefacts.
"""
import json
import sys
import urllib.error
import urllib.request
import uuid
from pathlib import Path

sys.path.insert(0, "/opt/muse/skills/custom-connector-setup/bin")
from dynamic_credentials import add_surrogate_to_request

HERE = Path(__file__).resolve().parent
ENDPOINT = "https://debate.example.com/mcp"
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
    return "verify-codes-" + uuid.uuid4().hex[:10]


def marker(label):
    return f"{label} " + uuid.uuid4().hex[:8]


def main():
    # --- E1: normal room, the main rejection paths ---------------------
    status, is_err, text = call_tool(KEYS["admin"], "create_room", {
        "topic": "エラーコード検証・通常",
        "participants": ["Claude", "Gemini", "Muse"]})
    room1 = json.loads(text)["created"]["id"] if not is_err else None
    check("E1: admin creates normal room", not is_err and bool(room1),
          f"room={room1}")

    req1 = rid()
    status, is_err, text = call_tool(KEYS["claude-app"], "post_message", {
        "room_id": room1, "text": marker("E1 Claude"), "last_read": 0,
        "request_id": req1})
    check("E1: Claude posts", not is_err, f"err={text[:60] if is_err else ''}")

    status, is_err, text = call_tool(KEYS["claude-app"], "post_message", {
        "room_id": room1, "text": marker("E1 別文面"), "last_read": 0,
        "request_id": req1})
    check("E1: same request_id, different text -> DUPLICATE_REQUEST_ID",
          is_err and "[code: DUPLICATE_REQUEST_ID]" in text, text[:110])

    status, is_err, text = call_tool(KEYS["claude-app"], "post_message", {
        "room_id": room1, "text": marker("E1 再送"), "last_read": 0,
        "request_id": rid()})
    check("E1: new request_id retry -> ALREADY_POSTED with Japanese wording",
          is_err and "[code: ALREADY_POSTED]" in text
          and "すでに 1 件目として投稿済みです" in text, text[:110])

    status, is_err, text = call_tool(KEYS["gemini-app"], "post_message", {
        "room_id": room1, "text": marker("E1 Gemini古いlast_read"),
        "last_read": 0, "request_id": rid()})
    check("E1: stale last_read on own turn -> LAST_READ_MISMATCH",
          is_err and "[code: LAST_READ_MISMATCH]" in text, text[:110])

    status, is_err, text = call_tool(KEYS["gemini-app"], "post_message", {
        "room_id": room1, "text": marker("E1 Gemini"), "last_read": 1,
        "request_id": rid()})
    check("E1: Gemini posts", not is_err, f"err={text[:60] if is_err else ''}")

    status, is_err, text = call_tool(KEYS["claude-app"], "post_message", {
        "room_id": room1, "text": marker("E1 順番外"), "last_read": 2,
        "request_id": rid()})
    check("E1: plain out-of-turn -> TURN_ORDER (not ALREADY_POSTED)",
          is_err and "[code: TURN_ORDER]" in text
          and "ALREADY_POSTED" not in text
          and "発言順が違います" in text, text[:110])

    status, is_err, text = call_tool(KEYS["muse"], "post_message", {
        "room_id": room1, "text": "あ" * 4001, "last_read": 2,
        "request_id": rid()})
    check("E1: over-length text -> TOO_LONG",
          is_err and "[code: TOO_LONG]" in text, text[:110])

    # --- ROOM_NOT_FOUND -------------------------------------------------
    status, is_err, text = call_tool(KEYS["muse"], "post_message", {
        "room_id": "deadbeef", "text": "存在しない部屋への投稿",
        "last_read": 0, "request_id": rid()})
    check("post to unknown room -> ROOM_NOT_FOUND",
          is_err and "[code: ROOM_NOT_FOUND]" in text, text[:110])

    # --- ROOM_LOCKED ------------------------------------------------------
    status, is_err, text = call_tool(KEYS["admin"], "create_room", {
        "topic": "エラーコード検証・ロック",
        "participants": ["Claude", "Gemini", "Muse"]})
    room2 = json.loads(text)["created"]["id"] if not is_err else None
    d1("UPDATE rooms SET locked = 1 WHERE id = ?", [room2])
    status, is_err, text = call_tool(KEYS["claude-app"], "post_message", {
        "room_id": room2, "text": marker("E2 ロック中"), "last_read": 0,
        "request_id": rid()})
    check("post to locked room -> ROOM_LOCKED",
          is_err and "[code: ROOM_LOCKED]" in text, text[:110])

    # --- ADMIN_ONLY -------------------------------------------------------
    status, is_err, text = call_tool(KEYS["muse"], "create_room", {"topic": "x"})
    check("participant create_room -> ADMIN_ONLY",
          is_err and "[code: ADMIN_ONLY]" in text, text[:110])
    status, is_err, text = call_tool(KEYS["muse"], "reveal_room",
                                     {"room_id": room1})
    check("participant reveal_room -> ADMIN_ONLY",
          is_err and "[code: ADMIN_ONLY]" in text, text[:110])

    # --- E3: blind room, codes must not leak hidden text ------------------
    status, is_err, text = call_tool(KEYS["admin"], "create_room", {
        "topic": "エラーコード検証・ブラインド",
        "participants": ["Claude", "Gemini", "Muse"], "mode": "blind"})
    room3 = json.loads(text)["created"]["id"] if not is_err else None
    secret = marker("E3 Claudeの秘密の第一意見")
    status, is_err, text = call_tool(KEYS["claude-app"], "post_message", {
        "room_id": room3, "text": secret, "last_read": 0, "request_id": rid()})
    check("E3: Claude posts blind first opinion", not is_err,
          f"err={text[:60] if is_err else ''}")

    status, is_err, text = call_tool(KEYS["muse"], "post_message", {
        "room_id": room3, "text": marker("E3 順番外"), "last_read": 1,
        "request_id": rid()})
    check("E3: blind out-of-turn -> TURN_ORDER, hidden text not leaked",
          is_err and "[code: TURN_ORDER]" in text and secret not in text,
          text[:110])

    status, is_err, text = call_tool(KEYS["claude-app"], "post_message", {
        "room_id": room3, "text": marker("E3 再送"), "last_read": 0,
        "request_id": rid()})
    check("E3: blind retry -> ALREADY_POSTED, own text not echoed back",
          is_err and "[code: ALREADY_POSTED]" in text and secret not in text,
          text[:110])

    print(f"\nrooms: E1={room1} E2={room2} E3={room3}")
    failed = [n for n, ok in results if not ok]
    print(f"TOTAL: {len(results) - len(failed)}/{len(results)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
