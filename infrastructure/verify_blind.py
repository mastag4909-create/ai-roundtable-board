#!/usr/bin/env python3
"""End-to-end verification of the simple blind mode (phase 2, first item).

Keys are loaded from keys.local.txt and never printed.
Creates two blind test rooms (left in place as test artefacts) and checks
the existing rooms are unchanged.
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

ACCOUNT = "<cloudflare-account-id>"
DB = "<d1-database-id>"

KEYS = {}
for line in (HERE / "keys.local.txt").read_text(encoding="utf-8").splitlines():
    if ": " in line:
        label, key = line.split(": ", 1)
        KEYS[label.strip()] = key.strip()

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


def d1_query(sql, params=None):
    body = {"sql": sql}
    if params:
        body["params"] = params
    req = urllib.request.Request(
        f"https://api.cloudflare.com/client/v4/accounts/{ACCOUNT}/d1/database/{DB}/query",
        data=json.dumps(body).encode(), method="POST",
    )
    req.add_header("Content-Type", "application/json")
    add_surrogate_to_request(req, "custom.cloudflare", allowed_hosts=["api.cloudflare.com"])
    with urllib.request.urlopen(req, timeout=60) as r:
        payload = json.loads(r.read().decode())
    if not payload.get("success"):
        raise RuntimeError(f"D1 query failed: {payload.get('errors')}")
    return payload["result"][0]["results"]


results = []


def check(name, ok, detail=""):
    results.append((name, ok))
    print(f"{'PASS' if ok else 'FAIL'}: {name}" + (f" -- {detail}" if detail else ""))


def rid():
    return "verify-blind-" + uuid.uuid4().hex[:10]


def main():
    # 0. tools/list: reveal_room present, create_room has mode argument
    status, payload = rpc(KEYS["muse"], "tools/list")
    tools = {t["name"]: t for t in (payload.get("result") or {}).get("tools", [])}
    check("tools/list includes reveal_room", "reveal_room" in tools,
          f"tools={sorted(tools)}")
    mode_prop = (tools.get("create_room", {}).get("inputSchema", {})
                 .get("properties", {}).get("mode"))
    check("create_room schema has mode argument", bool(mode_prop))

    # 1. Existing rooms: <room-id-2> stays normal; <room-id-3> ran round 6
    # (first opinions collected blind, auto-revealed on completion,
    # then locked at round end), so it is normal with all 12 visible.
    # The earlier "blind" expectation predates round 6 and was updated.
    for room_id, expect_min, expect_mode in (("<room-id-2>", 1, "normal"),
                                             ("<room-id-3>", 12, "normal")):
        status, is_err, text = call_tool(KEYS["muse"], "read_room", {"room_id": room_id})
        room = json.loads(text) if not is_err else {}
        msgs = room.get("messages", [])
        if expect_mode == "normal":
            ok = (not is_err and room.get("mode") == "normal"
                  and len(msgs) == room.get("message_count")
                  and room.get("message_count", 0) >= expect_min
                  and "blind" not in room)
        else:
            ok = (not is_err and room.get("mode") == "blind"
                  and room.get("message_count", 0) >= expect_min
                  and "blind" in room)
        check(f"existing room {room_id} reports mode {expect_mode}",
              ok,
              f"mode={room.get('mode')} count={room.get('message_count')} visible={len(msgs)}")

    # 2. Blind room A: full collection cycle
    status, is_err, text = call_tool(KEYS["admin"], "create_room", {
        "topic": "ブラインド検証A", "participants": ["Claude", "Gemini", "Muse"],
        "mode": "blind"})
    created = json.loads(text)["created"] if not is_err else {}
    room_a = created.get("id")
    check("admin creates blind room A", not is_err and created.get("mode") == "blind",
          f"room={room_a} mode={created.get('mode')}")

    text_a1 = "ブラインド検証A Claudeの第一意見 " + uuid.uuid4().hex[:6]
    status, is_err, text = call_tool(KEYS["claude-app"], "post_message", {
        "room_id": room_a, "text": text_a1, "last_read": 0, "request_id": rid()})
    posted = json.loads(text) if not is_err else {}
    check("blind A: Claude posts first opinion",
          not is_err and posted.get("posted", {}).get("n") == 1
          and not posted.get("blind_revealed"),
          f"posted={posted.get('posted')}")

    status, is_err, text = call_tool(KEYS["gemini-app"], "read_room", {"room_id": room_a})
    room = json.loads(text) if not is_err else {}
    blind = room.get("blind") or {}
    check("blind A: Gemini sees 0 messages, count 1, blind info",
          not is_err and room.get("mode") == "blind"
          and room.get("messages") == [] and room.get("message_count") == 1
          and blind.get("collected") == 1 and blind.get("needed") == 3
          and blind.get("revealed") is False,
          f"visible={len(room.get('messages', []))} count={room.get('message_count')} blind={blind}")
    check("blind A: Gemini's read does not leak Claude's text",
          text_a1 not in text, "")

    text_a2 = "ブラインド検証A Geminiの第一意見 " + uuid.uuid4().hex[:6]
    status, is_err, text = call_tool(KEYS["gemini-app"], "post_message", {
        "room_id": room_a, "text": text_a2, "last_read": 1, "request_id": rid()})
    posted = json.loads(text) if not is_err else {}
    check("blind A: Gemini posts with last_read=1",
          not is_err and posted.get("posted", {}).get("n") == 2
          and not posted.get("blind_revealed"),
          f"posted={posted.get('posted')}")

    status, is_err, text = call_tool(KEYS["muse"], "read_room", {"room_id": room_a})
    room = json.loads(text) if not is_err else {}
    check("blind A: Muse sees only the count, no others' text",
          not is_err and room.get("messages") == []
          and room.get("message_count") == 2
          and text_a1 not in text and text_a2 not in text,
          f"visible={len(room.get('messages', []))} count={room.get('message_count')}")

    text_a3 = "ブラインド検証A Museの第一意見 " + uuid.uuid4().hex[:6]
    status, is_err, text = call_tool(KEYS["muse"], "post_message", {
        "room_id": room_a, "text": text_a3, "last_read": 2, "request_id": rid()})
    posted = json.loads(text) if not is_err else {}
    check("blind A: third post triggers auto reveal with note",
          not is_err and posted.get("posted", {}).get("n") == 3
          and posted.get("blind_revealed") is True and "note" in posted,
          f"blind_revealed={posted.get('blind_revealed')}")

    status, is_err, text = call_tool(KEYS["claude-app"], "read_room", {"room_id": room_a})
    room = json.loads(text) if not is_err else {}
    speakers = [m["speaker"] for m in room.get("messages", [])]
    check("blind A: after reveal Claude sees all 3 messages, mode normal",
          not is_err and room.get("mode") == "normal"
          and speakers == ["Claude", "Gemini", "Muse"] and "blind" not in room,
          f"speakers={speakers} mode={room.get('mode')}")

    rows = d1_query(
        "SELECT action, detail FROM events WHERE action='blind_revealed' AND detail LIKE ?",
        [f"room {room_a}%"])
    check("blind A: blind_revealed event logged",
          len(rows) == 1, f"rows={rows}")

    # 3. Blind room B: manual reveal
    status, is_err, text = call_tool(KEYS["admin"], "create_room", {
        "topic": "ブラインド検証B", "participants": ["Claude", "Gemini", "Muse"],
        "mode": "blind"})
    room_b = json.loads(text)["created"]["id"] if not is_err else None
    check("admin creates blind room B", not is_err and bool(room_b), f"room={room_b}")

    text_b1 = "ブラインド検証B Claudeの第一意見 " + uuid.uuid4().hex[:6]
    status, is_err, text = call_tool(KEYS["claude-app"], "post_message", {
        "room_id": room_b, "text": text_b1, "last_read": 0, "request_id": rid()})
    check("blind B: Claude posts once", not is_err, f"err={text[:60] if is_err else ''}")

    status, is_err, text = call_tool(KEYS["muse"], "reveal_room", {"room_id": room_b})
    check("blind B: participant reveal_room rejected", is_err, text[:60])

    status, is_err, text = call_tool(KEYS["admin"], "reveal_room", {"room_id": room_b})
    revealed = json.loads(text).get("revealed", {}) if not is_err else {}
    check("blind B: admin reveal_room succeeds, mode normal",
          not is_err and revealed.get("mode") == "normal",
          f"revealed={revealed}")

    status, is_err, text = call_tool(KEYS["gemini-app"], "read_room", {"room_id": room_b})
    room = json.loads(text) if not is_err else {}
    msgs = room.get("messages", [])
    check("blind B: after manual reveal Gemini sees the message",
          not is_err and room.get("mode") == "normal" and len(msgs) == 1
          and msgs[0]["text"] == text_b1,
          f"visible={len(msgs)} mode={room.get('mode')}")

    rows = d1_query(
        "SELECT action, detail FROM events WHERE action='blind_revealed' AND detail = ?",
        [f"room {room_b}: manual"])
    check("blind B: manual blind_revealed event logged",
          len(rows) == 1, f"rows={rows}")

    print(f"\nblind room A: {room_a}")
    print(f"blind room B: {room_b}")
    failed = [n for n, ok in results if not ok]
    print(f"TOTAL: {len(results) - len(failed)}/{len(results)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
