#!/usr/bin/env python3
"""End-to-end verification of the cloud ai-debate-room.

Keys are loaded from keys.local.txt and never printed.
Prints PASS/FAIL per check and the test room id.
"""
import json
import sys
import urllib.error
import urllib.request
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
ENDPOINT = "https://ai-debate-room.example.workers.dev/mcp"

KEYS = {}
for line in (HERE / "keys.local.txt").read_text(encoding="utf-8").splitlines():
    if ": " in line:
        label, key = line.split(": ", 1)
        KEYS[label.strip()] = key.strip()

_seq = [0]


def rpc(key, method, params=None, raw_path=None):
    _seq[0] += 1
    body = {"jsonrpc": "2.0", "id": _seq[0], "method": method}
    if params is not None:
        body["params"] = params
    url = raw_path or ENDPOINT
    last_err = None
    for _attempt in range(3):
        req = urllib.request.Request(
            url, data=json.dumps(body).encode(), method="POST"
        )
        req.add_header("Content-Type", "application/json")
        req.add_header("Accept", "application/json, text/event-stream")
        # This VM's egress plus Cloudflare bot checks intermittently drop
        # the default Python-urllib UA; a browser UA passes reliably.
        req.add_header("User-Agent", "Mozilla/5.0")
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
        except Exception as e:  # connection-level failure: retry
            last_err = e
    raise last_err


def call_tool(key, name, args):
    status, payload = rpc(key, "tools/call", {"name": name, "arguments": args})
    result = payload.get("result") or {}
    text = ""
    if result.get("content"):
        text = result["content"][0].get("text", "")
    return status, result.get("isError", False), text


def init(key):
    status, payload = rpc(key, "initialize", {
        "protocolVersion": "2025-03-26",
        "capabilities": {},
        "clientInfo": {"name": "verify", "version": "1"},
    })
    return status, payload


results = []


def check(name, ok, detail=""):
    results.append((name, ok))
    print(f"{'PASS' if ok else 'FAIL'}: {name}" + (f" -- {detail}" if detail else ""))


def main():
    # 1. No auth -> 401
    status, _ = rpc(None, "tools/list")
    check("unauthenticated request returns 401", status == 401, f"status={status}")
    status, _ = rpc("adr_invalid_key", "tools/list")
    check("invalid key returns 401", status == 401, f"status={status}")

    # initialize with a valid key
    status, payload = init(KEYS["muse"])
    ri = (payload.get("result") or {})
    check("initialize (muse key)",
          status == 200 and ri.get("serverInfo", {}).get("version") == "2.0.0"
          and ri.get("protocolVersion") == "2025-03-26",
          f"status={status} protocol={ri.get('protocolVersion')}")

    # path-segment key form also works
    status, payload = rpc(None, "tools/list",
                          raw_path=f"https://ai-debate-room.example.workers.dev/{KEYS['muse']}/mcp")
    tools = [t["name"] for t in (payload.get("result") or {}).get("tools", [])]
    check("path-segment key + tools/list",
          status == 200 and tools == ["list_rooms", "read_room", "post_message",
                                      "create_room", "reveal_room", "close_room",
                                      "export_room"],
          f"tools={tools}")

    # 2. Admin creates the test room
    status, is_err, text = call_tool(KEYS["admin"], "create_room",
                                     {"topic": "クラウド移行テスト"})
    room_id = None
    if not is_err:
        room_id = json.loads(text)["created"]["id"]
    check("admin create_room", not is_err and bool(room_id), f"room={room_id}")

    # participant key cannot create rooms
    status, is_err, text = call_tool(KEYS["muse"], "create_room", {"topic": "x"})
    check("participant create_room rejected", is_err, text[:60])

    # 3. Muse reads
    status, is_err, text = call_tool(KEYS["muse"], "list_rooms", {})
    rooms = json.loads(text) if not is_err else []
    found = any(r["id"] == room_id for r in rooms)
    check("muse list_rooms sees test room", not is_err and found,
          f"rooms={len(rooms)}")

    status, is_err, text = call_tool(KEYS["muse"], "read_room", {"room_id": room_id})
    room = json.loads(text) if not is_err else {}
    check("muse read_room",
          not is_err and room.get("message_count") == 0
          and room.get("next_speaker") == "Claude" and "rules" in room,
          f"count={room.get('message_count')} next={room.get('next_speaker')}")

    # Muse posting out of turn -> rejected (turn check evidence)
    status, is_err, text = call_tool(KEYS["muse"], "post_message", {
        "room_id": room_id, "text": "順番外の投稿テスト", "last_read": 0,
        "request_id": "verify-muse-" + uuid.uuid4().hex[:8]})
    check("muse post rejected by turn check", is_err, text[:80])

    # 4. Claude posts successfully
    req_id = "verify-claude-" + uuid.uuid4().hex[:8]
    args = {"room_id": room_id,
            "text": "Claude（アプリ版）です。クラウド版ルームの疎通テストとして投稿します。",
            "last_read": 0, "request_id": req_id}
    status, is_err, text = call_tool(KEYS["claude-app"], "post_message", args)
    posted = json.loads(text) if not is_err else {}
    check("claude post succeeds, next=Gemini",
          not is_err and posted.get("posted", {}).get("n") == 1
          and posted.get("next_speaker") == "Gemini",
          f"posted={posted.get('posted')} next={posted.get('next_speaker')}")

    # Idempotent retry: same request_id + same text returns original, no dup
    status, is_err, text = call_tool(KEYS["claude-app"], "post_message", args)
    again = json.loads(text) if not is_err else {}
    status2, is_err2, text2 = call_tool(KEYS["muse"], "read_room", {"room_id": room_id})
    count = json.loads(text2).get("message_count") if not is_err2 else None
    check("idempotent retry returns original, count stays 1",
          not is_err and again.get("posted", {}).get("n") == 1 and count == 1,
          f"retry n={again.get('posted', {}).get('n')} count={count}")

    # Same request_id, different text -> error
    bad = dict(args, text="別の文面")
    status, is_err, text = call_tool(KEYS["claude-app"], "post_message", bad)
    check("same request_id with different text rejected", is_err, text[:60])

    # last_read mismatch -> rejected (Gemini's turn, correct key, wrong count)
    status, is_err, text = call_tool(KEYS["gemini-app"], "post_message", {
        "room_id": room_id, "text": "件数がずれた投稿", "last_read": 0,
        "request_id": "verify-gemini-" + uuid.uuid4().hex[:8]})
    check("last_read mismatch rejected", is_err, text[:80])

    print(f"\nroom_id: {room_id}")
    failed = [n for n, ok in results if not ok]
    print(f"TOTAL: {len(results) - len(failed)}/{len(results)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
