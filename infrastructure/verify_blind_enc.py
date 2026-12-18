#!/usr/bin/env python3
"""End-to-end verification of the full blind mode (phase 3): while a
blind room is collecting, message bodies exist in D1 only as AES-GCM
ciphertext; plaintext is materialised at the reveal moment.

Keys are loaded from keys.local.txt and never printed. D1 is read
directly (the acceptance test: a raw D1 dump shows no plaintext).
Creates three blind test rooms (left in place as test artefacts).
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
    return "verify-blind-enc-" + uuid.uuid4().hex[:10]


def marker(tag):
    return f"暗号化検証{tag}ひみつの本文 " + uuid.uuid4().hex[:8]


def room_rows(room_id):
    return d1_query(
        "SELECT n, speaker, text, enc FROM messages WHERE room_id = ? ORDER BY n",
        [room_id],
    )


def main():
    participants = ["Claude", "Gemini", "Muse"]

    # --- Room E: full collection cycle, ciphertext at rest -----------
    status, is_err, text = call_tool(KEYS["admin"], "create_room", {
        "topic": "ブラインド本格版検証E", "participants": participants, "mode": "blind"})
    room_e = json.loads(text)["created"]["id"] if not is_err else None
    check("admin creates blind room E", not is_err and bool(room_e), f"room={room_e}")

    t1 = marker("E1")
    status, is_err, text = call_tool(KEYS["claude-app"], "post_message", {
        "room_id": room_e, "text": t1, "last_read": 0, "request_id": rid()})
    posted = json.loads(text) if not is_err else {}
    check("E: Claude posts first opinion (no reveal yet)",
          not is_err and posted.get("posted", {}).get("n") == 1
          and not posted.get("blind_revealed")
          and posted.get("posted", {}).get("text") == t1,
          f"posted n={posted.get('posted', {}).get('n')}")

    rows = room_rows(room_e)
    check("E: D1 holds exactly 1 row, enc=1, enc1: ciphertext, no plaintext",
          len(rows) == 1 and rows[0]["enc"] == 1
          and rows[0]["text"].startswith("enc1:") and t1 not in rows[0]["text"],
          f"enc={rows[0]['enc'] if rows else '?'} prefix={rows[0]['text'][:5] if rows else '?'}")
    leak = d1_query(
        "SELECT COUNT(*) AS c FROM messages WHERE room_id = ? AND text LIKE ?",
        [room_e, f"%{t1}%"])
    check("E: plaintext marker absent from the whole D1 table (LIKE scan)",
          leak[0]["c"] == 0, f"matches={leak[0]['c']}")

    status, is_err, text = call_tool(KEYS["gemini-app"], "read_room", {"room_id": room_e})
    room = json.loads(text) if not is_err else {}
    check("E: Gemini sees 0 messages while collecting, no leak",
          not is_err and room.get("messages") == [] and room.get("message_count") == 1
          and t1 not in text,
          f"visible={len(room.get('messages', []))}")

    status, is_err, text = call_tool(KEYS["claude-app"], "read_room", {"room_id": room_e})
    room = json.loads(text) if not is_err else {}
    msgs = room.get("messages", [])
    check("E: author reads own post back decrypted",
          not is_err and len(msgs) == 1 and msgs[0]["text"] == t1,
          f"visible={len(msgs)}")

    t2 = marker("E2")
    status, is_err, text = call_tool(KEYS["gemini-app"], "post_message", {
        "room_id": room_e, "text": t2, "last_read": 1, "request_id": rid()})
    check("E: Gemini posts second opinion", not is_err, text[:60] if is_err else "")
    rows = room_rows(room_e)
    check("E: D1 still all ciphertext after 2 posts",
          len(rows) == 2 and all(r["enc"] == 1 for r in rows)
          and all(t1 not in r["text"] and t2 not in r["text"] for r in rows),
          f"encs={[r['enc'] for r in rows]}")

    t3 = marker("E3")
    status, is_err, text = call_tool(KEYS["muse"], "post_message", {
        "room_id": room_e, "text": t3, "last_read": 2, "request_id": rid()})
    posted = json.loads(text) if not is_err else {}
    check("E: completing post triggers auto reveal",
          not is_err and posted.get("blind_revealed") is True,
          f"blind_revealed={posted.get('blind_revealed')}")
    rows = room_rows(room_e)
    plain = {r["n"]: r["text"] for r in rows}
    check("E: after reveal D1 holds plaintext (enc=0, exact texts)",
          len(rows) == 3 and all(r["enc"] == 0 for r in rows)
          and plain.get(1) == t1 and plain.get(2) == t2 and plain.get(3) == t3,
          f"encs={[r['enc'] for r in rows]}")
    status, is_err, text = call_tool(KEYS["gemini-app"], "read_room", {"room_id": room_e})
    room = json.loads(text) if not is_err else {}
    texts = [m["text"] for m in room.get("messages", [])]
    check("E: after reveal everyone reads all 3 plaintexts",
          not is_err and room.get("mode") == "normal" and texts == [t1, t2, t3],
          f"visible={len(texts)}")

    # --- Room F: manual reveal decrypts ------------------------------
    status, is_err, text = call_tool(KEYS["admin"], "create_room", {
        "topic": "ブラインド本格版検証F", "participants": participants, "mode": "blind"})
    room_f = json.loads(text)["created"]["id"] if not is_err else None
    t4 = marker("F1")
    call_tool(KEYS["claude-app"], "post_message", {
        "room_id": room_f, "text": t4, "last_read": 0, "request_id": rid()})
    rows = room_rows(room_f)
    check("F: D1 ciphertext before manual reveal",
          len(rows) == 1 and rows[0]["enc"] == 1 and t4 not in rows[0]["text"],
          f"enc={rows[0]['enc'] if rows else '?'}")
    status, is_err, text = call_tool(KEYS["admin"], "reveal_room", {"room_id": room_f})
    revealed = json.loads(text).get("revealed", {}) if not is_err else {}
    rows = room_rows(room_f)
    check("F: manual reveal materialises plaintext in D1",
          not is_err and revealed.get("mode") == "normal"
          and len(rows) == 1 and rows[0]["enc"] == 0 and rows[0]["text"] == t4,
          f"mode={revealed.get('mode')} enc={rows[0]['enc'] if rows else '?'}")

    # --- Room G: idempotent retry + export while blind ---------------
    status, is_err, text = call_tool(KEYS["admin"], "create_room", {
        "topic": "ブラインド本格版検証G", "participants": participants, "mode": "blind"})
    room_g = json.loads(text)["created"]["id"] if not is_err else None
    t5 = marker("G1")
    req_g = rid()
    call_tool(KEYS["claude-app"], "post_message", {
        "room_id": room_g, "text": t5, "last_read": 0, "request_id": req_g})
    status, is_err, text = call_tool(KEYS["claude-app"], "post_message", {
        "room_id": room_g, "text": t5, "last_read": 0, "request_id": req_g})
    posted = json.loads(text) if not is_err else {}
    rows = room_rows(room_g)
    check("G: same request_id retry returns the original post, no duplicate",
          not is_err and posted.get("posted", {}).get("text") == t5 and len(rows) == 1,
          f"rows={len(rows)}")

    status, is_err, text = call_tool(KEYS["admin"], "export_room", {"room_id": room_g})
    check("G: export while blind contains neither plaintext nor ciphertext",
          not is_err and t5 not in text and "enc1:" not in text
          and "未公開" in text,
          "")
    status, is_err, text = call_tool(KEYS["admin"], "reveal_room", {"room_id": room_g})
    status, is_err, text = call_tool(KEYS["admin"], "export_room", {"room_id": room_g})
    check("G: export after reveal contains the plaintext",
          not is_err and t5 in text, "")

    print(f"\nblind-enc rooms: E={room_e} F={room_f} G={room_g}")
    failed = [n for n, ok in results if not ok]
    print(f"TOTAL: {len(results) - len(failed)}/{len(results)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
