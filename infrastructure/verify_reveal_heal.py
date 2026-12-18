#!/usr/bin/env python3
"""Verify the self-healing blind reveal.

The completing post's auto reveal once failed to fire in verification
(cause unproven, treated as unresolved). The Worker now heals on
access: any read_room / post_message that finds a room still blind
although message_count >= participants reveals it first (idempotent
UPDATE; exactly one blind_revealed event with detail
"room <id>: healed").

This script manufactures the stuck state directly in D1 (all first
opinions present, mode still 'blind') and checks:
  H1: a read_room heals the room and returns every message; a second
      read does not log another healed event.
  H2: a post_message heals the room first, then posts normally.
  H3: a blind room that is not yet complete is NOT healed.

Keys are loaded from keys.local.txt and never printed. Test rooms are
left in place as artefacts.
"""
import json
import sys
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timezone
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


def js_now():
    n = datetime.now(timezone.utc)
    return n.strftime("%Y-%m-%dT%H:%M:%S.") + f"{n.microsecond // 1000:03d}Z"


results = []


def check(name, ok, detail=""):
    results.append((name, ok))
    print(f"{'PASS' if ok else 'FAIL'}: {name}" + (f" -- {detail}" if detail else ""))


def rid():
    return "verify-heal-" + uuid.uuid4().hex[:10]


def make_stuck_room(topic):
    """Blind room whose 3 first opinions exist but mode stayed 'blind'.

    Claude and Gemini post through the API; Muse's completing post is
    inserted directly in D1, which is exactly the stuck state left by a
    missed auto reveal.
    """
    status, is_err, text = call_tool(KEYS["admin"], "create_room", {
        "topic": topic, "participants": ["Claude", "Gemini", "Muse"],
        "mode": "blind"})
    room_id = json.loads(text)["created"]["id"] if not is_err else None
    if not room_id:
        return None, None, None
    t1 = f"{topic} Claudeの第一意見 " + uuid.uuid4().hex[:6]
    t2 = f"{topic} Geminiの第一意見 " + uuid.uuid4().hex[:6]
    t3 = f"{topic} Museの第一意見 " + uuid.uuid4().hex[:6]
    call_tool(KEYS["claude-app"], "post_message", {
        "room_id": room_id, "text": t1, "last_read": 0, "request_id": rid()})
    call_tool(KEYS["gemini-app"], "post_message", {
        "room_id": room_id, "text": t2, "last_read": 1, "request_id": rid()})
    d1("INSERT INTO messages(room_id, n, speaker, text, request_id, at)"
       " VALUES(?,?,?,?,?,?)",
       [room_id, 3, "Muse", t3, rid(), js_now()])
    d1("UPDATE rooms SET next_idx = 0 WHERE id = ?", [room_id])
    return room_id, t1, t3


def healed_events(room_id):
    return d1("SELECT detail FROM events WHERE action = 'blind_revealed'"
              " AND detail = ?", [f"room {room_id}: healed"])


def room_mode(room_id):
    rows = d1("SELECT mode FROM rooms WHERE id = ?", [room_id])
    return rows[0]["mode"] if rows else None


def main():
    # --- H1: heal on read_room ----------------------------------------
    room_h1, t1, t3 = make_stuck_room("自己修復検証H1")
    check("H1: stuck blind room prepared (3 posts, mode blind)",
          bool(room_h1) and room_mode(room_h1) == "blind",
          f"room={room_h1} mode={room_mode(room_h1) if room_h1 else None}")

    status, is_err, text = call_tool(KEYS["gemini-app"], "read_room",
                                     {"room_id": room_h1})
    room = json.loads(text) if not is_err else {}
    msgs = room.get("messages", [])
    check("H1: read_room heals and returns all messages",
          not is_err and room.get("mode") == "normal" and len(msgs) == 3
          and "blind" not in room,
          f"mode={room.get('mode')} visible={len(msgs)}")
    check("H1: healed read exposes the other participants' texts",
          any(m["text"] == t1 for m in msgs) and any(m["text"] == t3 for m in msgs))
    check("H1: exactly one 'healed' blind_revealed event logged",
          len(healed_events(room_h1)) == 1,
          f"rows={len(healed_events(room_h1))}")

    status, is_err, text = call_tool(KEYS["claude-app"], "read_room",
                                     {"room_id": room_h1})
    room = json.loads(text) if not is_err else {}
    check("H1: second read stays normal and logs no further healed event",
          not is_err and room.get("mode") == "normal"
          and len(healed_events(room_h1)) == 1,
          f"mode={room.get('mode')}")

    # --- H2: heal on post_message --------------------------------------
    room_h2, _, _ = make_stuck_room("自己修復検証H2")
    check("H2: stuck blind room prepared (3 posts, mode blind)",
          bool(room_h2) and room_mode(room_h2) == "blind", f"room={room_h2}")

    t4 = "自己修復検証H2 Claudeの第二意見 " + uuid.uuid4().hex[:6]
    status, is_err, text = call_tool(KEYS["claude-app"], "post_message", {
        "room_id": room_h2, "text": t4, "last_read": 3, "request_id": rid()})
    posted = json.loads(text) if not is_err else {}
    check("H2: post_message heals first, then posts as n=4",
          not is_err and posted.get("posted", {}).get("n") == 4
          and "blind_revealed" not in posted,
          f"posted={posted.get('posted')}")
    check("H2: room is normal in D1 with exactly one healed event",
          room_mode(room_h2) == "normal" and len(healed_events(room_h2)) == 1,
          f"mode={room_mode(room_h2)}")

    status, is_err, text = call_tool(KEYS["gemini-app"], "read_room",
                                     {"room_id": room_h2})
    room = json.loads(text) if not is_err else {}
    check("H2: after heal, Gemini sees all 4 messages",
          not is_err and room.get("mode") == "normal"
          and len(room.get("messages", [])) == 4,
          f"visible={len(room.get('messages', []))}")

    # --- H3: incomplete blind room is not healed ------------------------
    status, is_err, text = call_tool(KEYS["admin"], "create_room", {
        "topic": "自己修復検証H3", "participants": ["Claude", "Gemini", "Muse"],
        "mode": "blind"})
    room_h3 = json.loads(text)["created"]["id"] if not is_err else None
    call_tool(KEYS["claude-app"], "post_message", {
        "room_id": room_h3, "text": "自己修復検証H3 Claudeの第一意見",
        "last_read": 0, "request_id": rid()})
    status, is_err, text = call_tool(KEYS["gemini-app"], "read_room",
                                     {"room_id": room_h3})
    room = json.loads(text) if not is_err else {}
    check("H3: incomplete blind room stays blind on read",
          not is_err and room.get("mode") == "blind"
          and room.get("messages") == []
          and len(healed_events(room_h3)) == 0,
          f"mode={room.get('mode')} visible={len(room.get('messages', []))}")

    print(f"\nrooms: H1={room_h1} H2={room_h2} H3={room_h3}")
    failed = [n for n, ok in results if not ok]
    print(f"TOTAL: {len(results) - len(failed)}/{len(results)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
