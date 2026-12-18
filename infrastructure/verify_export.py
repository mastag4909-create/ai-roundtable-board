#!/usr/bin/env python3
"""Verification of phase 2 step 4 (2026-12-18): the admin-only tools
close_room (round-end lock / reopen) and export_room (Markdown export
generated from the canonical D1 record).

Flow: a fresh test room is created, two participants post, the room is
closed (posts are then rejected with ROOM_LOCKED), exported (Markdown
checked for both texts in order with the right speakers), reopened, a
further post succeeds, and the room is closed again. Real rooms are
never closed: exports of the imported room <room-id-24> and the blind
production room <room-id-3> are read-only sanity checks.

Keys are loaded from keys.local.txt and never printed.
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
    return "verify-export-" + uuid.uuid4().hex[:10]


def marker(label):
    return f"{label} " + uuid.uuid4().hex[:8]


def main():
    # --- tools/list -----------------------------------------------------
    status, payload = rpc(KEYS["muse"], "tools/list")
    tools = [t["name"] for t in payload.get("result", {}).get("tools", [])]
    check("tools/list includes close_room and export_room",
          "close_room" in tools and "export_room" in tools, f"tools={tools}")

    # --- admin-only enforcement -----------------------------------------
    status, is_err, text = call_tool(KEYS["claude-app"], "close_room",
                                     {"room_id": "<room-id-2>"})
    check("participant close_room rejected as ADMIN_ONLY",
          is_err and "[code: ADMIN_ONLY]" in text, text[:80])
    status, is_err, text = call_tool(KEYS["claude-app"], "export_room",
                                     {"room_id": "<room-id-2>"})
    check("participant export_room rejected as ADMIN_ONLY",
          is_err and "[code: ADMIN_ONLY]" in text, text[:80])

    # --- fresh test room, two posts --------------------------------------
    status, is_err, text = call_tool(KEYS["admin"], "create_room", {
        "topic": "書き出し検証", "participants": ["Claude", "Gemini", "Muse"]})
    room_id = json.loads(text)["created"]["id"] if not is_err else None
    check("admin creates test room", not is_err and bool(room_id), f"room={room_id}")

    text_a = marker("書き出し検証 Claudeの投稿")
    status, is_err, text = call_tool(KEYS["claude-app"], "post_message", {
        "room_id": room_id, "text": text_a, "last_read": 0, "request_id": rid()})
    check("Claude posts #1", not is_err, f"err={text[:60] if is_err else ''}")

    text_b = marker("書き出し検証 Geminiの投稿")
    status, is_err, text = call_tool(KEYS["gemini-app"], "post_message", {
        "room_id": room_id, "text": text_b, "last_read": 1, "request_id": rid()})
    check("Gemini posts #2", not is_err, f"err={text[:60] if is_err else ''}")

    # --- close ------------------------------------------------------------
    status, is_err, text = call_tool(KEYS["admin"], "close_room",
                                     {"room_id": room_id})
    closed = json.loads(text) if not is_err else {}
    check("close_room locks the room",
          not is_err and closed.get("changed") is True
          and closed.get("room", {}).get("locked") is True,
          f"resp={text[:120]}")

    status, is_err, text = call_tool(KEYS["admin"], "close_room",
                                     {"room_id": room_id})
    again = json.loads(text) if not is_err else {}
    check("closing an already-closed room is a no-op success",
          not is_err and again.get("changed") is False
          and again.get("room", {}).get("locked") is True,
          f"resp={text[:120]}")

    status, is_err, text = call_tool(KEYS["muse"], "post_message", {
        "room_id": room_id, "text": marker("ロック中の投稿"), "last_read": 2,
        "request_id": rid()})
    check("post to a locked room is rejected with ROOM_LOCKED",
          is_err and "[code: ROOM_LOCKED]" in text, text[:100])

    # --- export ------------------------------------------------------------
    status, is_err, md = call_tool(KEYS["admin"], "export_room",
                                   {"room_id": room_id})
    check("export_room returns Markdown for the closed room",
          not is_err and md.startswith("# 書き出し検証（全文）"),
          f"head={md[:60]!r}")
    check("export names the source room and locked state",
          f"出典：クラウド版討論ルーム room {room_id}" in md
          and "状態：ロック中" in md)
    check("export contains both texts in order with the right speakers",
          f"## Claude\n\n{text_a}" in md and f"## Gemini\n\n{text_b}" in md
          and md.index(text_a) < md.index(text_b))

    # --- reopen, post, re-close -------------------------------------------
    status, is_err, text = call_tool(KEYS["admin"], "close_room",
                                     {"room_id": room_id, "unlock": True})
    opened = json.loads(text) if not is_err else {}
    check("close_room unlock reopens the room",
          not is_err and opened.get("changed") is True
          and opened.get("room", {}).get("locked") is False,
          f"resp={text[:120]}")

    status, is_err, text = call_tool(KEYS["admin"], "close_room",
                                     {"room_id": room_id, "unlock": True})
    again = json.loads(text) if not is_err else {}
    check("unlocking an unlocked room is a no-op success",
          not is_err and again.get("changed") is False,
          f"resp={text[:120]}")

    text_c = marker("書き出し検証 Museの追記投稿")
    status, is_err, text = call_tool(KEYS["muse"], "post_message", {
        "room_id": room_id, "text": text_c, "last_read": 2, "request_id": rid()})
    check("post succeeds after reopening (appendix workflow)",
          not is_err and json.loads(text).get("posted", {}).get("n") == 3,
          f"err={text[:60] if is_err else ''}")

    status, is_err, text = call_tool(KEYS["admin"], "close_room",
                                     {"room_id": room_id})
    check("room re-closed", not is_err
          and json.loads(text).get("room", {}).get("locked") is True)

    status, is_err, md = call_tool(KEYS["admin"], "export_room",
                                   {"room_id": room_id})
    check("re-export includes the appended post",
          not is_err and text_c in md and md.index(text_b) < md.index(text_c))

    # --- events recorded ---------------------------------------------------
    rows = d1("SELECT action FROM events WHERE detail LIKE ? AND action IN "
              "('room_closed','room_reopened','room_exported') ORDER BY id",
              [f"room {room_id}%"])
    actions = [r["action"] for r in rows]
    check("close/reopen/export events recorded",
          actions == ["room_closed", "room_exported", "room_reopened",
                      "room_closed", "room_exported"],
          f"actions={actions}")

    # --- export of the imported room (read-only sanity) --------------------
    status, is_err, md = call_tool(KEYS["admin"], "export_room",
                                   {"room_id": "<room-id-24>"})
    check("export of imported room <room-id-24> does not error",
          not is_err and md.startswith("# "), f"head={md[:60]!r}")
    check("imported export keeps provenance markers (source_ref in headings)",
          "取り込み記録：threads/thread-05.md#" in md
          and "## 第1段階：Gemini（API版）" in md)

    # --- export of the production room (round 6 finished there) --------------
    # <room-id-3> collected round 6's first opinions blind, auto-revealed on
    # completion and was locked at round end (12 messages). The earlier
    # "blind, 0 messages, collecting" expectation predates round 6.
    status, is_err, md = call_tool(KEYS["admin"], "export_room",
                                   {"room_id": "<room-id-3>"})
    check("export of production room <room-id-3> (12 messages, revealed, locked)",
          not is_err and "モード：normal" in md and "ロック中" in md
          and "自動公開されました" in md,
          f"head={md[:120]!r}")

    print(f"\ntest room: {room_id}")
    failed = [n for n, ok in results if not ok]
    print(f"TOTAL: {len(results) - len(failed)}/{len(results)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
