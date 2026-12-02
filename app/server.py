import errno
import json
import mimetypes
import os
import subprocess
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from . import chat_text, exporter, importer
from .db import connect

MAX_SLICE = 512 * 1024  # small slices free browser connections quickly
STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
MIME = {"jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png", "gif": "image/gif",
        "heic": "image/heic", "heif": "image/heif", "mp4": "video/mp4", "m4v": "video/mp4",
        "mov": "video/quicktime", "3gp": "video/3gpp"}

class _Con(threading.local):
    """One SQLite connection per request thread (sharing one across threads crashes)."""
    def __getattr__(self, name):
        if "c" not in self.__dict__:
            self.__dict__["c"] = connect()
        return getattr(self.__dict__["c"], name)


con = _Con()


def q(sql, args=()):
    return [dict(r) for r in con.execute(sql, args).fetchall()]


# ------------------------------------------------------------------ queries

DEDUP = "m.id IN (SELECT MIN(id) FROM media GROUP BY chat_id, hash)"

# "Small chats": every chat with fewer than SMALL_LIMIT photos/videos, reviewed together
# as one virtual chat with this id. Membership uses the chat's total, so it doesn't
# change while you review.
SMALL_CHATS = -1
SMALL_LIMIT = 500
SMALL_IDS = f"SELECT chat_id FROM media GROUP BY chat_id HAVING COUNT(DISTINCT hash) < {SMALL_LIMIT}"

STATS = """
          COUNT(*) AS total, SUM(m.size) AS total_size,
          COALESCE(SUM(d.hash IS NULL),0) AS pending, COALESCE(SUM(CASE WHEN d.hash IS NULL THEN m.size END),0) AS pending_size,
          COALESCE(SUM(d.decision = 'keep'),0) AS kept, COALESCE(SUM(CASE WHEN d.decision='keep' THEN m.size END),0) AS kept_size,
          COALESCE(SUM(d.decision = 'discard'),0) AS discarded"""


def scope(chat_id):
    """WHERE clause + args selecting one chat's media (each file once)."""
    if chat_id == SMALL_CHATS:
        return (f"m.chat_id IN ({SMALL_IDS}) AND "
                f"m.id IN (SELECT MIN(id) FROM media WHERE chat_id IN ({SMALL_IDS}) GROUP BY hash)"), []
    return f"{DEDUP} AND m.chat_id = ?", [chat_id]


def chats(group=False):
    rows = q(f"""
        SELECT c.id, c.name, c.is_group, {STATS}
        FROM media m JOIN chats c ON c.id = m.chat_id
        LEFT JOIN decisions d ON d.hash = m.hash
        WHERE {DEDUP}
        GROUP BY c.id ORDER BY total_size DESC
    """)
    if not group:
        return rows
    small = [r for r in rows if r["total"] < SMALL_LIMIT]
    if not small:
        return rows
    where, args = scope(SMALL_CHATS)
    agg = q(f"""SELECT {STATS} FROM media m LEFT JOIN decisions d ON d.hash = m.hash
                WHERE {where}""", args)[0]
    agg.update(id=SMALL_CHATS, name="Small chats", is_group=1, members=len(small))
    rows = [r for r in rows if r["total"] >= SMALL_LIMIT] + [agg]
    return sorted(rows, key=lambda r: r["total_size"] or 0, reverse=True)


def summary():
    r = q("""
        SELECT COUNT(*) AS total, COALESCE(SUM(m.size),0) AS total_size,
          COALESCE(SUM(d.hash IS NULL),0) AS pending, COALESCE(SUM(CASE WHEN d.hash IS NULL THEN m.size END),0) AS pending_size,
          SUM(d.decision='keep') AS kept, COALESCE(SUM(CASE WHEN d.decision='keep' THEN m.size END),0) AS kept_size,
          SUM(d.decision='discard') AS discarded,
          COALESCE(SUM(CASE WHEN d.decision='discard' THEN m.size END),0) AS discarded_size
        FROM media m LEFT JOIN decisions d ON d.hash = m.hash
        WHERE m.id IN (SELECT MIN(id) FROM media GROUP BY hash)
    """)[0]
    return {k: (v or 0) for k, v in r.items()}


def items(chat_id, status, kind, sort):
    w, args = scope(chat_id)
    where = [w]
    if status == "pending":
        where.append("d.hash IS NULL")
    else:
        where.append("d.decision = ?")
        args.append(status)
    if kind in ("image", "video"):
        where.append("m.kind = ?")
        args.append(kind)
    order = {"size": "m.size DESC", "new": "m.date DESC", "old": "m.date ASC"}.get(sort, "m.size DESC")
    return q(f"""
        SELECT m.id, m.kind, m.size, m.date, m.duration, m.sender, m.caption, m.hash,
          d.decision, c.name AS chat_name,
          (SELECT COUNT(DISTINCT chat_id) FROM media x WHERE x.hash = m.hash) AS chats
        FROM media m JOIN chats c ON c.id = m.chat_id
        LEFT JOIN decisions d ON d.hash = m.hash
        WHERE {' AND '.join(where)} ORDER BY {order}
    """, args)


def discard_rest(chat_id):
    """Discards everything in the chat that isn't decided yet, as one undoable batch."""
    where, args = scope(chat_id)
    batch, now = int(time.time() * 1000), int(time.time())
    n = con.execute(f"""
        INSERT OR IGNORE INTO decisions
        SELECT DISTINCT m.hash, 'discard', ?, ? FROM media m
        LEFT JOIN decisions d ON d.hash = m.hash
        WHERE {where} AND d.hash IS NULL
    """, [batch, now] + args).rowcount
    con.commit()
    return n


def decide(decisions):
    batch = int(time.time() * 1000)
    now = int(time.time())
    rows = []
    for d in decisions:
        if d.get("decision") not in ("keep", "discard"):
            continue
        h = con.execute("SELECT hash FROM media WHERE id=?", (d["id"],)).fetchone()
        if h:
            rows.append((h["hash"], d["decision"], batch, now))
    con.executemany("INSERT OR REPLACE INTO decisions VALUES (?,?,?,?)", rows)
    con.commit()
    return batch


def undo():
    r = con.execute("SELECT MAX(batch) AS b FROM decisions").fetchone()
    if not r or r["b"] is None:
        return 0, None
    c = con.execute("SELECT m.chat_id FROM media m JOIN decisions d ON d.hash = m.hash "
                    "WHERE d.batch = ? GROUP BY m.chat_id ORDER BY COUNT(*) DESC LIMIT 1", (r["b"],)).fetchone()
    n = con.execute("DELETE FROM decisions WHERE batch=?", (r["b"],)).rowcount
    con.commit()
    return n, (c["chat_id"] if c else None)


def has_library():
    return con.execute("SELECT COUNT(*) FROM media").fetchone()[0] > 0


# ------------------------------------------------------------------ http

class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def _json(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n) or b"{}")

    def _file(self, path, ctype, cache=True):
        try:
            size = os.path.getsize(path)
        except OSError:
            return self._json({"error": "not found"}, 404)
        start, end = 0, size - 1
        rng = self.headers.get("Range")
        if rng and rng.startswith("bytes="):
            a, _, b = rng[6:].partition("-")
            if a:
                start = int(a)
                # Open-ended range ("bytes=0-"): send a slice, not the whole video.
                # The browser asks for more as it plays. Keeps 12 big videos cheap.
                end = int(b) if b else start + MAX_SLICE - 1
            else:  # suffix range
                start = max(0, size - int(b))
            end = min(end, size - 1)
            if start > end:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        else:
            self.send_response(200)
        length = end - start + 1
        self.send_header("Content-Type", ctype)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(length))
        self.send_header("Cache-Control", "private, max-age=86400" if cache else "no-store")
        self.end_headers()
        if self.command == "HEAD":
            return
        try:
            with open(path, "rb") as f:
                f.seek(start)
                left = length
                while left > 0:
                    chunk = f.read(min(65536, left))
                    if not chunk:
                        break
                    self._send(chunk)
                    left -= len(chunk)
        except OSError:
            self.close_connection = True  # browser went away; nothing to do

    def _send(self, data):
        """sendall() that waits out macOS ENOBUFS instead of failing."""
        view = memoryview(data)
        tries = 0
        while view:
            try:
                n = self.connection.send(view)
                view = view[n:]
                tries = 0
            except OSError as e:
                if e.errno in (errno.ENOBUFS, errno.EAGAIN) and tries < 200:
                    tries += 1
                    time.sleep(0.01)
                    continue
                raise

    def _trusted(self, post):
        """Blocks other websites from reaching this server through the browser.

        Host check stops DNS rebinding (evil.com re-pointed at 127.0.0.1).
        Origin + JSON content type stop cross-site form/fetch POSTs.
        """
        port = self.server.server_address[1]
        local = {f"localhost:{port}", f"127.0.0.1:{port}"}
        if self.headers.get("Host") not in local:
            return False
        if post:
            origin = self.headers.get("Origin")
            if origin and origin not in {"http://" + h for h in local}:
                return False
            if not (self.headers.get("Content-Type") or "").startswith("application/json"):
                return False
        return True

    def _guarded(self, fn, post):
        if not self._trusted(post):
            self.close_connection = True  # don't bother reading the body
            return self._json({"error": "forbidden"}, 403)
        try:
            fn()
        except (ValueError, KeyError, IndexError):  # malformed id or body
            self.close_connection = True
            self._json({"error": "bad request"}, 400)

    def do_HEAD(self):
        self._guarded(self._get, post=False)

    def do_GET(self):
        self._guarded(self._get, post=False)

    def do_POST(self):
        self._guarded(self._post, post=True)

    def _get(self):
        u = urlparse(self.path)
        p, qs = u.path, {k: v[0] for k, v in parse_qs(u.query).items()}

        if p == "/" or p == "/index.html":
            return self._file(os.path.join(STATIC, "index.html"), "text/html; charset=utf-8", cache=False)
        if p.startswith("/static/"):
            f = os.path.normpath(os.path.join(STATIC, p[len("/static/"):]))
            if not f.startswith(STATIC):
                return self._json({"error": "bad path"}, 400)
            ctype = mimetypes.guess_type(f)[0] or "application/octet-stream"
            return self._file(f, ctype, cache=False)
        if p.startswith("/media/"):
            r = con.execute("SELECT file_path, rel_path FROM media WHERE id=?", (p[7:],)).fetchone()
            if not r:
                return self._json({"error": "not found"}, 404)
            ext = r["rel_path"].rsplit(".", 1)[-1].lower()
            return self._file(r["file_path"], MIME.get(ext, "application/octet-stream"))

        if p == "/api/state":
            return self._json({
                "library": has_library(),
                "import": dict(importer.STATUS),
                "export": dict(exporter.STATUS),
                "summary": summary() if has_library() else None,
            })
        if p == "/api/backups":
            backups, err = importer.list_backups()
            return self._json({"backups": backups, "error": err, "root": importer.BACKUP_ROOT,
                               "terminal": os.environ.get("TERM_PROGRAM", "Terminal")})
        if p == "/api/chats":
            return self._json({"chats": chats(qs.get("group") == "1"), "summary": summary()})
        if p.startswith("/api/chats/") and p.endswith("/items"):
            cid = int(p.split("/")[3])
            return self._json({"items": items(cid, qs.get("status", "pending"),
                                              qs.get("kind", "all"), qs.get("sort", "size"))})
        if p == "/api/export":
            return self._json(dict(exporter.STATUS))
        self._json({"error": "not found"}, 404)

    def _post(self):
        p = urlparse(self.path).path
        # Always consume the body, or leftover bytes corrupt the next keep-alive request.
        b = self._body()
        if p == "/api/import":
            ok = importer.start_import(b.get("path", ""), b.get("password") or None)
            return self._json({"ok": ok})
        if p == "/api/decide":
            batch = decide(b.get("decisions", []))
            return self._json({"batch": batch, "summary": summary()})
        if p.startswith("/api/chats/") and p.endswith("/discard-rest"):
            n = discard_rest(int(p.split("/")[3]))
            return self._json({"discarded": n, "summary": summary()})
        if p == "/api/undo":
            n, chat_id = undo()
            return self._json({"undone": n, "chat_id": chat_id, "summary": summary()})
        if p == "/api/export":
            return self._json({"ok": exporter.start_export()})
        if p == "/api/export-chats":
            try:
                res = chat_text.export_chats()
            except Exception as e:
                return self._json({"error": str(e)}, 500)
            subprocess.Popen(["open", res["path"]])
            return self._json(res)
        if p == "/api/open-export":
            os.makedirs(exporter.EXPORT_DIR, exist_ok=True)
            subprocess.Popen(["open", exporter.EXPORT_DIR])
            return self._json({"ok": True})
        self._json({"error": "not found"}, 404)


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        # Browsers abort media requests all the time (scrolling, next sheet). Not errors.
        if isinstance(sys.exc_info()[1], OSError):
            return
        super().handle_error(request, client_address)


def main():
    port = int(os.environ.get("PORT", "8765"))
    srv = Server(("127.0.0.1", port), Handler)
    srv.daemon_threads = True
    url = f"http://localhost:{port}"
    print(f"\n  WhatsApp Media Downloader running at {url}\n  (Ctrl+C to stop)\n")
    if "--no-browser" not in sys.argv:
        webbrowser.open(url)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
