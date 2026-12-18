#!/usr/bin/env python3
"""End-to-end verification of the web admin UI (phase 3) at /admin.

Covers: login page, wrong/participant key rejection, admin login
(httpOnly + Secure session cookie), permanent sign-in (the cookie
Max-Age and the server-side session row both span 10 years, so the
session never lapses with time; only logout ends it), room list,
room detail reading, CSRF enforcement, lock/unlock, blind-room
non-display + web reveal, Markdown export download, logout, and the
read-only viewer key (login + browsing allowed, every operation
refused server-side, no MCP access, revocation takes effect at once;
the script restores revoked = 0 at the end so the issued key stays
usable), speaker chips with fixed per-speaker colors, message numbers
and JST timestamps, the related-materials section (seed link from the
production room to the round-6 materials room, inline readable
documents, rendered at the top of the room page above the message
list and initially expanded), admin-only link/unlink management
(viewer refused), and host interjections from the web UI (admin posts
as Fujii（主催者）without advancing the turn order; refused for the
viewer and in locked rooms; in a collecting blind room the host post
is encrypted, invisible to participants, and excluded from the
collection count).
The
production room <room-id-3> is only ever GET (read), never written or
state-changed.

Keys are loaded from keys.local.txt and never printed.
"""
import hashlib
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

sys.path.insert(0, "/opt/muse/skills/custom-connector-setup/bin")
from dynamic_credentials import add_surrogate_to_request  # noqa: F401  (kept for parity)

HERE = Path(__file__).resolve().parent
BASE = "https://debate.example.com"
ENDPOINT = BASE + "/mcp"
UA = "Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36"
ACCOUNT = "<cloudflare-account-id>"
DB = "<d1-database-id>"
SESSION_SPAN = 10 * 365 * 24 * 3600  # permanent sign-in span (10 years)

KEYS = {}
for line in (HERE / "keys.local.txt").read_text(encoding="utf-8").splitlines():
    if ": " in line:
        label, key = line.split(": ", 1)
        KEYS[label.strip()] = key.strip()

results = []


def check(name, ok, detail=""):
    results.append((name, ok))
    print(f"{'PASS' if ok else 'FAIL'}: {name}" + (f" -- {detail}" if detail else ""))


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def fetch(method, path, data=None, cookie=None):
    url = BASE + path
    body = None
    headers = {"User-Agent": UA}
    if data is not None:
        body = urllib.parse.urlencode(data).encode()
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    if cookie:
        headers["Cookie"] = cookie
    req = urllib.request.Request(url, data=body, method=method, headers=headers)
    opener = urllib.request.build_opener(NoRedirect())
    try:
        with opener.open(req, timeout=60) as r:
            return r.status, dict(r.headers), r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read().decode("utf-8", "replace")


_seq = [0]


def call_tool(key, name, args):
    _seq[0] += 1
    body = {"jsonrpc": "2.0", "id": _seq[0], "method": "tools/call",
            "params": {"name": name, "arguments": args}}
    last_err = None
    for _attempt in range(3):
        req = urllib.request.Request(
            ENDPOINT, data=json.dumps(body).encode(), method="POST")
        req.add_header("Content-Type", "application/json")
        req.add_header("Accept", "application/json, text/event-stream")
        req.add_header("User-Agent", "Mozilla/5.0")
        if key:
            req.add_header("Authorization", f"Bearer {key}")
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                payload = json.loads(r.read().decode())
            result = payload.get("result") or {}
            text = ""
            if result.get("content"):
                text = result["content"][0].get("text", "")
            return result.get("isError", False), text
        except Exception as e:
            last_err = e
    raise last_err


def rid():
    return "verify-admin-web-" + uuid.uuid4().hex[:10]


def d1_query(sql, params=None):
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
        raise RuntimeError(f"D1 query failed: {payload.get('errors')}")
    return payload["result"][0]["results"]


def csrf_of(html):
    m = re.search(r'name="csrf" value="([0-9a-f]+)"', html)
    return m.group(1) if m else None


def main():
    # 1. Login page without a session
    status, headers, html = fetch("GET", "/admin")
    check("GET /admin without session serves the login form",
          status == 200 and 'action="/admin/login"' in html and 'name="key"' in html,
          f"status={status}")
    check("login page sets no session cookie",
          "adr_admin=" not in headers.get("Set-Cookie", ""), "")

    # 2. Room detail without a session redirects to login
    status, headers, _ = fetch("GET", "/admin/rooms/<room-id-3>")
    check("GET room detail without session redirects to /admin",
          status == 302 and headers.get("Location") == "/admin",
          f"status={status} loc={headers.get('Location')}")

    # 3. Wrong key and participant key are both rejected
    status, headers, html = fetch("POST", "/admin/login", {"key": "adr_" + "0" * 64})
    check("POST /admin/login with a wrong key is rejected, no cookie",
          status == 401 and "adr_admin=" not in headers.get("Set-Cookie", ""),
          f"status={status}")
    status, headers, html = fetch("POST", "/admin/login", {"key": KEYS["muse"]})
    check("POST /admin/login with a participant key is rejected (admin only)",
          status == 401 and "adr_admin=" not in headers.get("Set-Cookie", ""),
          f"status={status}")

    # 4. Admin login succeeds with a hardened session cookie
    status, headers, _ = fetch("POST", "/admin/login", {"key": KEYS["admin"]})
    set_cookie = headers.get("Set-Cookie", "")
    m = re.search(r"adr_admin=([0-9a-f]+)", set_cookie)
    cookie = f"adr_admin={m.group(1)}" if m else None
    check("POST /admin/login with the admin key redirects to /admin",
          status == 302 and headers.get("Location") == "/admin" and bool(cookie),
          f"status={status}")
    check("session cookie is HttpOnly + Secure + SameSite=Lax",
          "HttpOnly" in set_cookie and "Secure" in set_cookie
          and "SameSite=Lax" in set_cookie,
          "attributes present (token value not printed)")
    mm = re.search(r"Max-Age=(\d+)", set_cookie)
    check("session cookie Max-Age spans 10 years (permanent sign-in)",
          bool(mm) and int(mm.group(1)) >= SESSION_SPAN,
          f"max-age={mm.group(1) if mm else 'none'}")
    token_hash = hashlib.sha256(m.group(1).encode()).hexdigest() if m else ""
    rows = d1_query(
        "SELECT created_at, expires_at FROM admin_sessions WHERE token_hash = ?",
        [token_hash])
    now = int(time.time())
    check("server-side session row also spans 10 years (never lapses by time)",
          len(rows) == 1
          and rows[0]["expires_at"] - rows[0]["created_at"] >= SESSION_SPAN - 60
          and rows[0]["expires_at"] > now + SESSION_SPAN - 3600,
          "checked via D1 (values not printed)")

    # 5. Room list shows the production room (read-only)
    status, _, html = fetch("GET", "/admin", cookie=cookie)
    check("GET /admin lists rooms including production room <room-id-3>",
          status == 200 and "<room-id-3>" in html
          and "理由を説明できない拒否はどこから来るのか" in html,
          f"status={status}")

    # 6. Production room detail is readable (GET only, 12 messages)
    status, _, html = fetch("GET", "/admin/rooms/<room-id-3>", cookie=cookie)
    check("GET production room detail shows its 12 messages read-only",
          status == 200 and "発言（12 件）" in html and "ロック中" in html,
          f"status={status}")

    # 7. Normal test room: read + lock/unlock through the web UI
    is_err, text = call_tool(KEYS["admin"], "create_room", {
        "topic": "管理画面検証・通常", "participants": ["Claude", "Gemini", "Muse"]})
    room_n = json.loads(text)["created"]["id"] if not is_err else None
    marker_n = "管理画面で読めるはずの本文 " + uuid.uuid4().hex[:6]
    is_err, _ = call_tool(KEYS["claude-app"], "post_message", {
        "room_id": room_n, "text": marker_n, "last_read": 0, "request_id": rid()})
    check("setup: normal test room with one post", not is_err and bool(room_n),
          f"room={room_n}")

    status, _, html = fetch("GET", f"/admin/rooms/{room_n}", cookie=cookie)
    csrf = csrf_of(html)
    check("room detail shows the message plaintext and a CSRF token",
          status == 200 and marker_n in html and bool(csrf), f"status={status}")

    status, _, _ = fetch("POST", f"/admin/rooms/{room_n}/lock", {}, cookie=cookie)
    check("POST lock without CSRF token is refused (403)",
          status == 403, f"status={status}")
    status, headers, _ = fetch("POST", f"/admin/rooms/{room_n}/lock",
                               {"csrf": csrf}, cookie=cookie)
    check("POST lock with CSRF redirects back to the room",
          status == 302 and headers.get("Location") == f"/admin/rooms/{room_n}",
          f"status={status}")
    is_err, text = call_tool(KEYS["gemini-app"], "post_message", {
        "room_id": room_n, "text": "ロック中のはず", "last_read": 1, "request_id": rid()})
    check("locked room refuses MCP posts (ROOM_LOCKED)",
          is_err and "ROOM_LOCKED" in text, text[:60])
    status, _, html = fetch("GET", f"/admin/rooms/{room_n}", cookie=cookie)
    csrf = csrf_of(html)
    status, headers, _ = fetch("POST", f"/admin/rooms/{room_n}/unlock",
                               {"csrf": csrf}, cookie=cookie)
    is_err, _ = call_tool(KEYS["gemini-app"], "post_message", {
        "room_id": room_n, "text": "ロック解除後の投稿", "last_read": 1, "request_id": rid()})
    check("POST unlock reopens the room for MCP posts",
          status == 302 and not is_err, f"status={status}")

    # 8. Blind test room: the admin UI cannot show collecting bodies
    is_err, text = call_tool(KEYS["admin"], "create_room", {
        "topic": "管理画面検証・ブラインド", "participants": ["Claude", "Gemini", "Muse"],
        "mode": "blind"})
    room_b = json.loads(text)["created"]["id"] if not is_err else None
    marker_b = "管理画面にも見えてはいけない本文 " + uuid.uuid4().hex[:6]
    is_err, _ = call_tool(KEYS["claude-app"], "post_message", {
        "room_id": room_b, "text": marker_b, "last_read": 0, "request_id": rid()})
    check("setup: blind test room with one collecting post", not is_err,
          f"room={room_b}")
    status, _, html = fetch("GET", f"/admin/rooms/{room_b}", cookie=cookie)
    csrf = csrf_of(html)
    check("blind room detail hides the collecting body, explains encryption",
          status == 200 and marker_b not in html and "暗号化" in html
          and "ブラインド収集中" in html,
          f"status={status}")
    status, headers, _ = fetch("POST", f"/admin/rooms/{room_b}/reveal",
                               {"csrf": csrf}, cookie=cookie)
    check("POST reveal from the web UI succeeds",
          status == 302, f"status={status}")
    status, _, html = fetch("GET", f"/admin/rooms/{room_b}", cookie=cookie)
    csrf = csrf_of(html)
    check("after web reveal the body is readable in the admin UI",
          status == 200 and marker_b in html, f"status={status}")

    # 9. Export download
    status, headers, body = fetch("POST", f"/admin/rooms/{room_b}/export",
                                  {"csrf": csrf}, cookie=cookie)
    check("POST export downloads Markdown with the full text",
          status == 200 and "attachment" in headers.get("Content-Disposition", "")
          and marker_b in body and body.startswith("# "),
          f"status={status} cd={headers.get('Content-Disposition')}")

    # 9b. Viewer (read-only) key: can sign in and browse, nothing else
    status, headers, _ = fetch("POST", "/admin/login", {"key": KEYS["viewer"]})
    vset = headers.get("Set-Cookie", "")
    vm = re.search(r"adr_admin=([0-9a-f]+)", vset)
    vcookie = f"adr_admin={vm.group(1)}" if vm else None
    vmm = re.search(r"Max-Age=(\d+)", vset)
    check("viewer key can sign in, with the same permanent cookie",
          status == 302 and bool(vcookie) and bool(vmm)
          and int(vmm.group(1)) >= SESSION_SPAN,
          f"status={status}")
    status, _, html = fetch("GET", "/admin", cookie=vcookie)
    vcsrf = csrf_of(html)
    check("viewer sees the room list with a read-only notice",
          status == 200 and "<room-id-3>" in html and "閲覧専用" in html,
          f"status={status}")
    status, _, html = fetch("GET", "/admin/rooms/<room-id-3>", cookie=vcookie)
    check("viewer can read a revealed room but gets no operation forms",
          status == 200 and "発言（12 件）" in html
          and "/lock" not in html and "/unlock" not in html
          and "/export" not in html and "Markdown をダウンロード" not in html,
          f"status={status}")
    status, _, _ = fetch("POST", "/admin/rooms/<room-id-3>/lock",
                         {"csrf": vcsrf or ""}, cookie=vcookie)
    check("viewer POST lock is refused server-side (403)",
          status == 403, f"status={status}")
    status, headers, _ = fetch("POST", "/admin/rooms/<room-id-3>/export",
                               {"csrf": vcsrf or ""}, cookie=vcookie)
    check("viewer POST export is refused server-side (403, no download)",
          status == 403 and "attachment" not in headers.get("Content-Disposition", ""),
          f"status={status}")
    is_err, text = call_tool(KEYS["admin"], "create_room", {
        "topic": "管理画面検証・閲覧専用ブラインド",
        "participants": ["Claude", "Gemini", "Muse"], "mode": "blind"})
    room_v = json.loads(text)["created"]["id"] if not is_err else None
    marker_v = "閲覧専用にも見えてはいけない本文 " + uuid.uuid4().hex[:6]
    is_err, _ = call_tool(KEYS["claude-app"], "post_message", {
        "room_id": room_v, "text": marker_v, "last_read": 0, "request_id": rid()})
    check("setup: blind room with one collecting post (viewer tests)",
          not is_err, f"room={room_v}")
    status, _, html = fetch("GET", f"/admin/rooms/{room_v}", cookie=vcookie)
    check("viewer cannot see a collecting blind body either",
          status == 200 and marker_v not in html and "ブラインド収集中" in html,
          f"status={status}")
    status, _, _ = fetch("POST", f"/admin/rooms/{room_v}/reveal",
                         {"csrf": vcsrf or ""}, cookie=vcookie)
    check("viewer POST reveal is refused server-side (403)",
          status == 403, f"status={status}")
    is_err, text = call_tool(KEYS["viewer"], "list_rooms", {})
    check("viewer key unlocks no MCP tool (VIEWER_KEY)",
          is_err and "VIEWER_KEY" in text, text[:60])

    # 9c. Speaker presentation, related materials, link management
    status, _, html = fetch("GET", "/admin/rooms/<room-id-3>", cookie=cookie)
    check("room detail marks each speaker with a colored chip, number, JST time",
          status == 200 and 'class="spk"' in html and "msgcard" in html
          and '<span class="msgno">#1</span>' in html
          and "#b3541e" in html and "#2456c8" in html
          and "2026-12-18 19:03" in html,
          f"status={status}")
    check("production room page shows its linked materials with titles",
          "関連資料" in html and "資料1：事例ファイル" in html
          and "資料2：会話抜粋" in html and "/admin/rooms/<room-id-35>" in html,
          "")
    check("materials bodies are readable inline (expandable) on the room page",
          "matdoc" in html and "第6ラウンド事例ファイル" in html, "")
    mpos = html.find("<h2>関連資料</h2>")
    bpos = html.find("<h2>発言（")
    check("related materials appear above the message list (HTML order)",
          mpos != -1 and bpos != -1 and mpos < bpos,
          f"materials_at={mpos} messages_at={bpos}")
    check("material documents start expanded (details open attribute)",
          '<details class="card matdoc" open>' in html, "")

    status, headers, _ = fetch("POST", f"/admin/rooms/{room_n}/links/add",
                               {"csrf": csrf, "materials_room_id": "<room-id-35>"},
                               cookie=cookie)
    check("admin can link a materials room (redirect back)",
          status == 302 and headers.get("Location") == f"/admin/rooms/{room_n}",
          f"status={status}")
    status, _, html = fetch("GET", f"/admin/rooms/{room_n}", cookie=cookie)
    check("linked materials appear on the room page",
          status == 200 and "関連資料" in html
          and "資料1：事例ファイル" in html, f"status={status}")
    fetch("POST", f"/admin/rooms/{room_n}/links/add",
          {"csrf": csrf, "materials_room_id": "<room-id-35>"}, cookie=cookie)
    status, _, html = fetch("GET", f"/admin/rooms/{room_n}", cookie=cookie)
    check("duplicate link add stays a single link",
          status == 200 and html.count("資料ルーム id: <room-id-35>") == 1,
          f"status={status}")
    status, _, _ = fetch("POST", f"/admin/rooms/{room_n}/links/add",
                         {"csrf": csrf, "materials_room_id": "deadbeef"},
                         cookie=cookie)
    check("link add with a nonexistent room id is refused (400)",
          status == 400, f"status={status}")
    status, _, _ = fetch("POST", f"/admin/rooms/{room_n}/links/remove",
                         {"materials_room_id": "<room-id-35>"}, cookie=cookie)
    check("link remove without CSRF token is refused (403)",
          status == 403, f"status={status}")
    status, _, vhtml = fetch("GET", "/admin/rooms/<room-id-3>", cookie=vcookie)
    check("viewer sees related materials but no link management forms",
          status == 200 and "資料1：事例ファイル" in vhtml
          and "links/add" not in vhtml and "links/remove" not in vhtml,
          f"status={status}")
    vmpos = vhtml.find("<h2>関連資料</h2>")
    vbpos = vhtml.find("<h2>発言（")
    check("viewer also sees materials above the message list, expanded",
          vmpos != -1 and vbpos != -1 and vmpos < vbpos
          and '<details class="card matdoc" open>' in vhtml,
          f"materials_at={vmpos} messages_at={vbpos}")
    status, _, _ = fetch("POST", f"/admin/rooms/{room_n}/links/remove",
                         {"csrf": vcsrf or "", "materials_room_id": "<room-id-35>"},
                         cookie=vcookie)
    check("viewer POST link remove is refused server-side (403)",
          status == 403, f"status={status}")
    status, headers, _ = fetch("POST", f"/admin/rooms/{room_n}/links/remove",
                               {"csrf": csrf, "materials_room_id": "<room-id-35>"},
                               cookie=cookie)
    check("admin can unlink the materials room (redirect back)",
          status == 302 and headers.get("Location") == f"/admin/rooms/{room_n}",
          f"status={status}")
    status, _, html = fetch("GET", f"/admin/rooms/{room_n}", cookie=cookie)
    check("after unlink the materials no longer appear on the room page",
          status == 200 and "資料1：事例ファイル" not in html,
          f"status={status}")

    # 9d. Host interjection from the web UI (admin only, turn-safe)
    status, _, html = fetch("GET", f"/admin/rooms/{room_n}", cookie=cookie)
    csrf = csrf_of(html)
    check("admin room page offers a host post form",
          status == 200 and f'action="/admin/rooms/{room_n}/post"' in html
          and 'name="text"' in html, f"status={status}")
    is_err, text = call_tool(KEYS["admin"], "read_room", {"room_id": room_n})
    before = json.loads(text) if not is_err else {}
    check("setup read: next speaker before the host post is Muse",
          before.get("next_speaker") == "Muse",
          f"next={before.get('next_speaker')}")
    status, _, _ = fetch("POST", f"/admin/rooms/{room_n}/post",
                         {"text": "CSRFなしでは投稿できないはず"}, cookie=cookie)
    check("host post without CSRF token is refused (403)",
          status == 403, f"status={status}")
    marker_h = "主催者の割り込み発言 " + uuid.uuid4().hex[:6]
    status, headers, _ = fetch("POST", f"/admin/rooms/{room_n}/post",
                               {"csrf": csrf, "text": marker_h}, cookie=cookie)
    check("admin can post as host (redirect back)",
          status == 302 and headers.get("Location") == f"/admin/rooms/{room_n}",
          f"status={status}")
    status, _, html = fetch("GET", f"/admin/rooms/{room_n}", cookie=cookie)
    csrf = csrf_of(html)
    check("host post is shown under Fujii（主催者）with the host color",
          status == 200 and marker_h in html and "Fujii（主催者）" in html
          and "#c2185b" in html, f"status={status}")
    is_err, text = call_tool(KEYS["admin"], "read_room", {"room_id": room_n})
    after = json.loads(text) if not is_err else {}
    check("host post does not advance the turn order",
          after.get("next_speaker") == "Muse"
          and after.get("message_count") == before.get("message_count", 0) + 1,
          f"next={after.get('next_speaker')} count={after.get('message_count')}")
    is_err, _ = call_tool(KEYS["muse"], "post_message", {
        "room_id": room_n, "text": "主催者発言の直後の通常投稿",
        "last_read": after.get("message_count"), "request_id": rid()})
    check("the participant whose turn it was can still post right after",
          not is_err, "")
    status, _, vhtml = fetch("GET", f"/admin/rooms/{room_n}", cookie=vcookie)
    check("viewer sees the host post but no post form",
          status == 200 and marker_h in vhtml
          and f'/admin/rooms/{room_n}/post"' not in vhtml
          and 'name="text"' not in vhtml, f"status={status}")
    status, _, _ = fetch("POST", f"/admin/rooms/{room_n}/post",
                         {"csrf": vcsrf or "", "text": "閲覧専用では投稿できないはず"},
                         cookie=vcookie)
    check("viewer POST post is refused server-side (403)",
          status == 403, f"status={status}")
    status, headers, _ = fetch("POST", f"/admin/rooms/{room_n}/lock",
                               {"csrf": csrf}, cookie=cookie)
    status_l, _, html_l = fetch("GET", f"/admin/rooms/{room_n}", cookie=cookie)
    csrf_l = csrf_of(html_l)
    status_p, _, _ = fetch("POST", f"/admin/rooms/{room_n}/post",
                           {"csrf": csrf_l, "text": "ロック中は投稿できないはず"},
                           cookie=cookie)
    check("locked room offers no post form and refuses host posts (400)",
          status == 302 and f'/admin/rooms/{room_n}/post"' not in html_l
          and status_p == 400,
          f"lock={status} get={status_l} post={status_p}")
    fetch("POST", f"/admin/rooms/{room_n}/unlock", {"csrf": csrf_l}, cookie=cookie)

    # 9e. Host post in a collecting blind room: encrypted, invisible to
    # participants, and excluded from the collection count, so the
    # reveal still waits for every participant's own post.
    is_err, text = call_tool(KEYS["admin"], "create_room", {
        "topic": "管理画面検証・主催者ブラインド",
        "participants": ["Claude", "Gemini", "Muse"], "mode": "blind"})
    room_h = json.loads(text)["created"]["id"] if not is_err else None
    marker_hb = "収集中は見えない主催者発言 " + uuid.uuid4().hex[:6]
    status, _, html = fetch("GET", f"/admin/rooms/{room_h}", cookie=cookie)
    hcsrf = csrf_of(html)
    status, headers, _ = fetch("POST", f"/admin/rooms/{room_h}/post",
                               {"csrf": hcsrf, "text": marker_hb}, cookie=cookie)
    check("admin can post as host into a collecting blind room",
          status == 302 and bool(room_h), f"status={status} room={room_h}")
    is_err, _ = call_tool(KEYS["claude-app"], "post_message", {
        "room_id": room_h, "text": "ブラインド検証の第一意見・Claude",
        "last_read": 1, "request_id": rid()})
    post_c = not is_err
    is_err, _ = call_tool(KEYS["gemini-app"], "post_message", {
        "room_id": room_h, "text": "ブラインド検証の第一意見・Gemini",
        "last_read": 2, "request_id": rid()})
    post_g = not is_err
    is_err, text = call_tool(KEYS["claude-app"], "read_room", {"room_id": room_h})
    rdata = json.loads(text) if not is_err else {}
    check("host post does not count toward blind collection (still blind)",
          post_c and post_g and rdata.get("mode") == "blind"
          and (rdata.get("blind") or {}).get("collected") == 2
          and marker_hb not in text,
          f"mode={rdata.get('mode')} "
          f"collected={(rdata.get('blind') or {}).get('collected')}")
    is_err, _ = call_tool(KEYS["muse"], "post_message", {
        "room_id": room_h, "text": "ブラインド検証の第一意見・Muse",
        "last_read": 3, "request_id": rid()})
    post_m = not is_err
    is_err, text = call_tool(KEYS["claude-app"], "read_room", {"room_id": room_h})
    rdata = json.loads(text) if not is_err else {}
    check("after all participants post, reveal shows the host post too",
          post_m and rdata.get("mode") == "normal" and marker_hb in text
          and "Fujii（主催者）" in text,
          f"mode={rdata.get('mode')}")

    # 10. Logout invalidates the session
    status, headers, _ = fetch("POST", "/admin/logout", {"csrf": csrf}, cookie=cookie)
    check("POST logout redirects and expires the cookie",
          status == 302 and "Max-Age=0" in headers.get("Set-Cookie", ""),
          f"status={status}")
    status, _, html = fetch("GET", "/admin", cookie=cookie)
    check("old cookie no longer grants access after logout",
          status == 200 and 'action="/admin/login"' in html,
          f"status={status}")

    # 11. Viewer revocation: takes effect at once, then restore the key
    d1_query("UPDATE keys SET revoked = 1 WHERE label = 'viewer'")
    status, _, _ = fetch("GET", "/admin", cookie=vcookie)
    check("after revocation the existing viewer session stops working",
          status == 302, f"status={status}")
    status, headers, _ = fetch("POST", "/admin/login", {"key": KEYS["viewer"]})
    check("after revocation the viewer key can no longer sign in",
          status == 401 and "adr_admin=" not in headers.get("Set-Cookie", ""),
          f"status={status}")
    d1_query("UPDATE keys SET revoked = 0 WHERE label = 'viewer'")
    status, headers, _ = fetch("POST", "/admin/login", {"key": KEYS["viewer"]})
    vm2 = re.search(r"adr_admin=([0-9a-f]+)", headers.get("Set-Cookie", ""))
    vcookie2 = f"adr_admin={vm2.group(1)}" if vm2 else None
    status2, _, html2 = fetch("GET", "/admin", cookie=vcookie2)
    vcsrf2 = csrf_of(html2)
    if vcookie2 and vcsrf2:
        fetch("POST", "/admin/logout", {"csrf": vcsrf2}, cookie=vcookie2)
    check("restoring revoked = 0 makes the viewer key usable again",
          status == 302 and bool(vcookie2) and status2 == 200
          and "<room-id-3>" in html2,
          f"status={status}")

    print(f"\nadmin-web rooms: normal={room_n} blind={room_b} viewer-blind={room_v} host-blind={room_h}")
    failed = [n for n, ok in results if not ok]
    print(f"TOTAL: {len(results) - len(failed)}/{len(results)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
