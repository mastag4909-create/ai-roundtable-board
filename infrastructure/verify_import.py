#!/usr/bin/env python3
"""Verify the phase-2 history import (step 3 of the agreed order: 照合).

For each source file, the expected statements come from the same
parser used by import_history.py. The imported room is read back
through the MCP endpoint (muse key, debate.example.com) and every
message is compared per-message: n, speaker, SHA-256 of text,
origin='import', source_ref, orig_at (None for the older files; the
※原文投稿 annotation date at 00:00 JST for thread-05.md / thread-06.md).
Room topic, participants and locked state are checked too (locked
via D1, since read_room does not expose it).

Keys are loaded from keys.local.txt and never printed.
"""
import hashlib
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from import_history import FILES, parse_all
from migrate_blind import query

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
        "clientInfo": {"name": "verify-import", "version": "1"}})
    parsed = parse_all()
    total_expected = 0
    for fname in FILES:
        data = parsed[fname]
        stmts = data["statements"]
        total_expected += len(stmts)
        rows = query(
            "SELECT room_id FROM imports WHERE source_ref LIKE ? LIMIT 1",
            [f"threads/{fname}#%"],
        )[0]["results"]
        if not rows:
            check(f"{fname}: room recorded in imports", False, "no imports rows")
            continue
        room_id = rows[0]["room_id"]
        room_row = query(
            "SELECT topic, participants, locked, mode FROM rooms WHERE id = ?",
            [room_id],
        )[0]["results"][0]
        check(f"{fname}: room {room_id} locked=1, mode=normal",
              room_row["locked"] == 1 and room_row["mode"] == "normal",
              f"locked={room_row['locked']} mode={room_row['mode']}")
        status, is_err, text = call_tool(KEYS["muse"], "read_room",
                                         {"room_id": room_id})
        if is_err:
            check(f"{fname}: read_room via MCP", False, text[:100])
            continue
        room = json.loads(text)
        check(f"{fname}: topic matches",
              room["topic"] == data["topic"], room["topic"][:40])
        check(f"{fname}: participants match",
              room["participants"] == data["participants"],
              f"{room['participants']}")
        check(f"{fname}: message_count {room['message_count']} == {len(stmts)}",
              room["message_count"] == len(stmts)
              and len(room["messages"]) == len(stmts))
        mismatches = []
        for i, st in enumerate(stmts, 1):
            msg = room["messages"][i - 1] if i - 1 < len(room["messages"]) else {}
            problems = []
            if msg.get("n") != i:
                problems.append(f"n={msg.get('n')}")
            if msg.get("speaker") != st["speaker"]:
                problems.append(f"speaker={msg.get('speaker')!r} != {st['speaker']!r}")
            if sha(msg.get("text", "")) != sha(st["text"]):
                problems.append("text hash mismatch")
            if msg.get("origin") != "import":
                problems.append(f"origin={msg.get('origin')!r}")
            if msg.get("source_ref") != st["source_ref"]:
                problems.append(f"source_ref={msg.get('source_ref')!r}")
            if msg.get("orig_at") != st.get("orig_at"):
                problems.append(f"orig_at={msg.get('orig_at')!r} "
                                f"!= {st.get('orig_at')!r}")
            if problems:
                mismatches.append(f"#{i} [{st['heading'][:40]}]: " + "; ".join(problems))
        check(f"{fname}: all {len(stmts)} messages match source "
              f"(speaker + text hash + provenance)",
              not mismatches, " | ".join(mismatches[:3]))
        print(f"   {fname}: statements found={len(stmts)} imported="
              f"{len(room['messages'])} framing_blocks_skipped="
              f"{data['framing_blocks']}")
    failed = [n for n, ok in results if not ok]
    print(f"\nTOTAL: {len(results) - len(failed)}/{len(results)} passed "
          f"({total_expected} statements expected)")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
