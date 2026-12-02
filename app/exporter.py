"""Copies the media you chose to keep into export/<chat>/, stamped with the real date.

WhatsApp strips the capture date from photos, so Google Photos would otherwise
put everything on the upload day. We write the WhatsApp message date into:
  - JPEG: EXIF DateTimeOriginal (only if the file has no EXIF already)
  - MP4/MOV: the movie header creation time (if empty or later than the message)
  - every file: the file modification time
"""
import os
import re
import shutil
import struct
import threading
import time
from datetime import datetime, timezone

from .db import ROOT, connect

EXPORT_DIR = os.path.join(ROOT, "export")
STATUS = {"state": "idle", "done": 0, "total": 0, "error": None, "path": EXPORT_DIR}
_lock = threading.Lock()


def _set(**kw):
    with _lock:
        STATUS.update(kw)


def start_export():
    with _lock:
        if STATUS["state"] == "running":
            return False
        STATUS.update(state="running", done=0, total=0, error=None)
    threading.Thread(target=_run, daemon=True).start()
    return True


def _safe(name):
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", name or "Unknown").strip(" .")
    return name[:80] or "Unknown"


def _run():
    try:
        con = connect()
        # One row per kept hash: the earliest occurrence.
        rows = con.execute("""
            SELECT m.id, m.file_path, m.rel_path, m.date, c.name AS chat
            FROM media m JOIN chats c ON c.id = m.chat_id
            JOIN decisions d ON d.hash = m.hash AND d.decision = 'keep'
            WHERE m.id IN (SELECT MIN(id) FROM media GROUP BY hash)
            ORDER BY c.name, m.date
        """).fetchall()
        con.close()
        _set(total=len(rows))
        for i, r in enumerate(rows):
            ext = r["rel_path"].rsplit(".", 1)[-1].lower()
            ts = r["date"] or int(time.time())
            stamp = datetime.fromtimestamp(ts).strftime("%Y-%m-%d_%H-%M-%S")
            folder = os.path.join(EXPORT_DIR, _safe(r["chat"]))
            os.makedirs(folder, exist_ok=True)
            dest = os.path.join(folder, f"WA_{stamp}_{r['id']}.{ext}")
            if not os.path.exists(dest):
                tmp = dest + ".part"
                shutil.copyfile(r["file_path"], tmp)
                try:
                    if ext in ("jpg", "jpeg"):
                        add_jpeg_date(tmp, ts)
                    elif ext in ("mp4", "mov", "m4v", "3gp"):
                        set_mp4_date(tmp, ts)
                except Exception:
                    pass  # date stamping is best-effort; the file itself is fine
                os.utime(tmp, (ts, ts))
                os.replace(tmp, dest)
            if i % 10 == 0:
                _set(done=i + 1)
        _set(state="done", done=len(rows))
    except Exception as e:
        _set(state="error", error=str(e))


# ------------------------------------------------------------------ JPEG EXIF

def _has_exif(data):
    i = 2
    while i + 4 <= len(data) and data[i] == 0xFF:
        marker = data[i + 1]
        if marker == 0xDA:  # start of scan
            return False
        seg_len = struct.unpack(">H", data[i + 2:i + 4])[0]
        if marker == 0xE1 and data[i + 4:i + 10] == b"Exif\x00\x00":
            return True
        i += 2 + seg_len
    return False


def _exif_segment(ts):
    s = datetime.fromtimestamp(ts).strftime("%Y:%m:%d %H:%M:%S").encode() + b"\x00"  # 20 bytes

    def entry(tag, typ, count, value):
        return struct.pack(">HHI", tag, typ, count) + struct.pack(">I", value)

    # IFD0 @8: DateTime, ExifIFD pointer. Ends at 8+30=38; string @38..58. Exif IFD @58.
    ifd0 = struct.pack(">H", 2) + entry(0x0132, 2, 20, 38) + entry(0x8769, 4, 1, 58) + struct.pack(">I", 0)
    exif = struct.pack(">H", 2) + entry(0x9003, 2, 20, 88) + entry(0x9004, 2, 20, 108) + struct.pack(">I", 0)
    tiff = b"MM\x00\x2a" + struct.pack(">I", 8) + ifd0 + s + exif + s + s
    payload = b"Exif\x00\x00" + tiff
    return b"\xff\xe1" + struct.pack(">H", len(payload) + 2) + payload


def add_jpeg_date(path, ts):
    with open(path, "rb") as f:
        data = f.read()
    if data[:2] != b"\xff\xd8" or _has_exif(data):
        return
    pos = 2
    if data[2:4] == b"\xff\xe0":  # keep JFIF APP0 first
        pos = 4 + struct.unpack(">H", data[4:6])[0]
    with open(path, "wb") as f:
        f.write(data[:pos] + _exif_segment(ts) + data[pos:])


# ------------------------------------------------------------------ MP4 date

MAC_EPOCH_OFFSET = 2082844800  # seconds between 1904-01-01 and 1970-01-01


def _boxes(f, start, end):
    pos = start
    while pos + 8 <= end:
        f.seek(pos)
        hdr = f.read(8)
        if len(hdr) < 8:
            return
        size, typ = struct.unpack(">I4s", hdr)
        hlen = 8
        if size == 1:
            size = struct.unpack(">Q", f.read(8))[0]
            hlen = 16
        elif size == 0:
            size = end - pos
        if size < hlen:
            return
        yield typ, pos, hlen, size
        pos += size


def set_mp4_date(path, ts):
    end = os.path.getsize(path)
    with open(path, "r+b") as f:
        for typ, pos, hlen, size in _boxes(f, 0, end):
            if typ != b"moov":
                continue
            for t2, p2, h2, s2 in _boxes(f, pos + hlen, pos + size):
                if t2 != b"mvhd":
                    continue
                f.seek(p2 + h2)
                version = f.read(1)[0]
                f.seek(p2 + h2 + 4)
                fmt = ">Q" if version == 1 else ">I"
                cur = struct.unpack(fmt, f.read(8 if version == 1 else 4))[0]
                # empty, or later than the message was sent (impossible, so wrong)
                if cur == 0 or cur - MAC_EPOCH_OFFSET > ts + 86400:
                    f.seek(p2 + h2 + 4)
                    val = ts + MAC_EPOCH_OFFSET
                    f.write(struct.pack(fmt, val) * 2)  # creation + modification
                return
