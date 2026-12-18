#!/usr/bin/env python3
"""Verify the thread-00-prehistory.md import.

Expected statements come from import_prehistory.py's parser. The room
is read back through the MCP endpoint (muse key, debate.example.com)
and every message is compared per-message: n, speaker, SHA-256 of
text, origin='import', source_ref, orig_at (heading timestamp in JST
when present, else None). Room topic, participants and locked state
are checked too (locked via D1).

Keys are loaded from keys.local.txt and never printed.
"""
import hashlib
import json
import sys
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from import_prehistory import FNAME, parse_prehistory  # noqa: E402
from import_history import fetch_source  # noqa: E402
from migrate_blind import query  # noqa: E402

ENDPOINT = "https://debate.example.com/mcp"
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
    req = urllib.request.Request(ENDPOINT, data=json.dumps(body).encode(),
                                 method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("Accept", "application/json, text/event-stream")
    req.add_header("User-Agent", "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                                 "AppleWebKit/537.36 (KHTML, like Gecko) "
                                 "Chrome/131.0.0.0 Safari/537.36")
    if key:
        req.add_header("Authorization", f"Bearer {key}")
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.status, json.loads(r.read().decode())


def call_tool(key, name, args):
    status, payload = rpc(key, "tools/call", {"name": name, "arguments": args})
    result = payload.get("result") or {}
    text = ""
    if result.get("content"):
        text = result["content"][0].get("text", "")
    return status, result.get("isError", False), text


results = []


def check(name, ok, detail=""):
    results.append((name, ok))
    print(f"{'PASS' if ok else 'FAIL'}: {name}" + (f" -- {detail}" if detail else ""))


def sha(s):
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def main():
    rpc(KEYS["muse"], "initialize", {
        "protocolVersion": "2025-03-26", "capabilities": {},
        "clientInfo": {"name": "verify-prehistory", "version": "1"}})
    data = parse_prehistory(fetch_source(FNAME))
    stmts = data["statements"]
    rows = query(
        "SELECT room_id FROM imports WHERE source_ref LIKE ? LIMIT 1",
        [f"threads/{FNAME}#%"])[0]["results"]
    if not rows:
        check("room recorded in imports", False, "no imports rows")
        return 1
    room_id = rows[0]["room_id"]
    room_row = query(
        "SELECT topic, participants, locked, mode FROM rooms WHERE id = ?",
        [room_id])[0]["results"][0]
    check("room locked=1, mode=normal",
          room_row["locked"] == 1 and room_row["mode"] == "normal",
          f"locked={room_row['locked']} mode={room_row['mode']}")
    status, is_err, text = call_tool(KEYS["muse"], "read_room",
                                     {"room_id": room_id})
    if is_err:
        check("read_room via MCP", False, text[:100])
        return 1
    room = json.loads(text)
    check("topic matches", room["topic"] == data["topic"], room["topic"][:40])
    check("participants match", room["participants"] == data["participants"],
          f"{room['participants']}")
    check(f"message_count {room['message_count']} == {len(stmts)}",
          room["message_count"] == len(stmts)
          and len(room["messages"]) == len(stmts))
    mismatches = []
    for i, st in enumerate(stmts, 1):
        msg = room["messages"][i - 1] if i - 1 < len(room["messages"]) else {}
        problems = []
        if msg.get("n") != i:
            problems.append(f"n={msg.get('n')}")
        if msg.get("speaker") != st["speaker"]:
            problems.append(f"speaker={msg.get('speaker')}")
        if sha(msg.get("text", "")) != sha(st["text"]):
            problems.append("text hash")
        if msg.get("origin") != "import":
            problems.append(f"origin={msg.get('origin')}")
        if msg.get("source_ref") != st["source_ref"]:
            problems.append(f"source_ref={msg.get('source_ref')}")
        if msg.get("orig_at") != st["orig_at"]:
            problems.append(f"orig_at={msg.get('orig_at')} != {st['orig_at']}")
        if problems:
            mismatches.append(f"#{i}: {', '.join(problems)}")
    check("all messages match (n/speaker/sha256/origin/source_ref/orig_at)",
          not mismatches, "; ".join(mismatches[:5]))
    failed = [n for n, ok in results if not ok]
    print(f"\n{len(results) - len(failed)}/{len(results)} checks passed"
          f" (room {room_id}, {len(stmts)} statements)")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
