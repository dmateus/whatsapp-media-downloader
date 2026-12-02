"""Reads a local iPhone backup (made by Finder) and indexes WhatsApp photos/videos.

Unencrypted backups are read in place (nothing is copied). Encrypted backups are
decrypted into data/media (only photos and videos).
"""
import hashlib
import os
import plistlib
import shutil
import sqlite3
import threading
import time
import urllib.parse

from .db import DATA_DIR, connect, reset_library

BACKUP_ROOT = os.environ.get("WA_BACKUP_ROOT") or os.path.expanduser("~/Library/Application Support/MobileSync/Backup")
WA_DOMAIN = "AppDomainGroup-group.net.whatsapp.WhatsApp.shared"
APPLE_EPOCH = 978307200

IMAGE_EXT = {"jpg", "jpeg", "png", "heic", "heif", "gif"}
VIDEO_EXT = {"mp4", "mov", "m4v", "3gp"}

STATUS = {"state": "idle", "message": "", "done": 0, "total": 0, "error": None}
_lock = threading.Lock()


def _set(**kw):
    with _lock:
        STATUS.update(kw)


def kind_for(path):
    ext = path.rsplit(".", 1)[-1].lower() if "." in path else ""
    if ext in IMAGE_EXT:
        return "image"
    if ext in VIDEO_EXT:
        return "video"
    return None


# ---------------------------------------------------------------- discovery

def list_backups(root=BACKUP_ROOT):
    """Returns (backups, error). error is 'permission' or 'missing' or None."""
    try:
        entries = os.listdir(root)
    except PermissionError:
        return [], "permission"
    except FileNotFoundError:
        return [], "missing"
    out = []
    for name in entries:
        d = os.path.join(root, name)
        b = describe_backup(d)
        if b:
            out.append(b)
    out.sort(key=lambda b: b.get("date") or "", reverse=True)
    return out, None


def describe_backup(d):
    if not os.path.isfile(os.path.join(d, "Manifest.plist")):
        return None
    info = {}
    try:
        with open(os.path.join(d, "Info.plist"), "rb") as f:
            info = plistlib.load(f)
    except Exception:
        pass
    encrypted = False
    try:
        with open(os.path.join(d, "Manifest.plist"), "rb") as f:
            encrypted = bool(plistlib.load(f).get("IsEncrypted"))
    except Exception:
        pass
    date = info.get("Last Backup Date")
    return {
        "path": d,
        "device": info.get("Device Name") or info.get("Display Name") or "iPhone",
        "product": info.get("Product Type", ""),
        "ios": info.get("Product Version", ""),
        "date": date.isoformat() if date else None,
        "encrypted": encrypted,
    }


# ---------------------------------------------------------------- import

def start_import(backup_dir, password=None):
    with _lock:
        if STATUS["state"] == "running":
            return False
        STATUS.update(state="running", message="Starting…", done=0, total=0, error=None)
    t = threading.Thread(target=_run_import, args=(backup_dir, password), daemon=True)
    t.start()
    return True


def _run_import(backup_dir, password):
    try:
        info = describe_backup(backup_dir)
        if not info:
            raise RuntimeError("That folder is not an iPhone backup.")
        os.makedirs(DATA_DIR, exist_ok=True)
        chat_db = os.path.join(DATA_DIR, "ChatStorage.sqlite")
        for suffix in ("", "-wal", "-shm"):
            if os.path.exists(chat_db + suffix):
                os.remove(chat_db + suffix)

        if info["encrypted"]:
            files = _extract_encrypted(backup_dir, password, chat_db)
        else:
            files = _map_unencrypted(backup_dir, chat_db)

        if not os.path.exists(chat_db):
            raise RuntimeError("WhatsApp data not found in this backup. Is WhatsApp installed on this iPhone?")

        _build_index(files, chat_db, backup_dir, info["encrypted"])
        _set(state="done", message="Import complete")
    except Exception as e:  # surfaced in the UI
        msg = str(e) or e.__class__.__name__
        if "passphrase" in msg.lower() or "decrypt" in msg.lower() or "keybag" in msg.lower():
            msg = "Wrong backup password (or the backup could not be decrypted)."
        _set(state="error", error=msg, message="")


def _map_unencrypted(backup_dir, chat_db):
    """Map relativePath -> absolute file path inside the backup. Copies ChatStorage."""
    _set(message="Reading backup manifest…")
    # Read-only URI; the path must be percent-encoded ("Application Support" has a space).
    man_uri = "file:" + urllib.parse.quote(os.path.join(backup_dir, "Manifest.db")) + "?mode=ro"
    man = sqlite3.connect(man_uri, uri=True)
    rows = man.execute(
        "SELECT fileID, relativePath FROM Files WHERE domain=? AND flags=1 "
        "AND (relativePath LIKE 'Message/Media/%' OR relativePath LIKE 'ChatStorage.sqlite%')",
        (WA_DOMAIN,),
    ).fetchall()
    man.close()
    files = {}
    for file_id, rel in rows:
        src = os.path.join(backup_dir, file_id[:2], file_id)
        if rel.startswith("ChatStorage.sqlite"):
            if os.path.exists(src):
                shutil.copyfile(src, os.path.join(DATA_DIR, rel))
            continue
        if kind_for(rel):
            files[rel] = src
    return files


def _extract_encrypted(backup_dir, password, chat_db):
    try:
        from iphone_backup_decrypt import EncryptedBackup
    except ImportError:
        raise RuntimeError("Encrypted backup support missing. Run ./run.sh again (it installs it).")
    if not password:
        raise RuntimeError("This backup is encrypted. Enter the backup password.")
    _set(message="Unlocking encrypted backup (this takes a few seconds)…")
    backup = EncryptedBackup(backup_directory=backup_dir, passphrase=password)
    backup.test_decryption()

    for suffix in ("", "-wal"):
        try:
            backup.extract_file(relative_path="ChatStorage.sqlite" + suffix,
                                domain_like=WA_DOMAIN, output_filename=chat_db + suffix)
        except Exception:
            if suffix == "":
                raise RuntimeError("WhatsApp chat database not found in this backup.")

    out = os.path.join(DATA_DIR, "media")
    os.makedirs(out, exist_ok=True)

    def cb(*, n, total_files, relative_path, **kw):
        if n % 25 == 0 or n == total_files:
            _set(message="Decrypting photos & videos…", done=n, total=total_files)
        return bool(kind_for(relative_path))

    backup.extract_files(relative_paths_like="Message/Media/%", domain_like=WA_DOMAIN,
                         output_folder=out, preserve_folders=True, incremental=True,
                         filter_callback=cb)
    files = {}
    for dirpath, _, names in os.walk(out):
        for n in names:
            p = os.path.join(dirpath, n)
            rel = os.path.relpath(p, out)
            if kind_for(rel):
                files[rel] = p
    return files


def quick_hash(path, size):
    """Content fingerprint: size + first/last 64KB. Groups forwarded duplicates."""
    h = hashlib.sha1(str(size).encode())
    with open(path, "rb") as f:
        h.update(f.read(65536))
        if size > 131072:
            f.seek(-65536, 2)
            h.update(f.read(65536))
    return h.hexdigest()


def _cols(con, table):
    try:
        return {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
    except sqlite3.Error:
        return set()


def _build_index(files, chat_db, backup_dir, encrypted):
    _set(message="Reading WhatsApp chats…", done=0, total=len(files))
    wa = sqlite3.connect(chat_db)

    chats = {}  # jid -> name
    for jid, name in wa.execute("SELECT ZCONTACTJID, ZPARTNERNAME FROM ZWACHATSESSION"):
        if jid:
            chats[jid] = name or jid.split("@")[0]

    push = {}
    if _cols(wa, "ZWAPROFILEPUSHNAME"):
        for jid, name in wa.execute("SELECT ZJID, ZPUSHNAME FROM ZWAPROFILEPUSHNAME"):
            push[jid] = name

    gm_cols = _cols(wa, "ZWAGROUPMEMBER")
    sender_sql = "NULL"
    join = ""
    if {"ZMEMBERJID"} <= gm_cols:
        name_col = "gm.ZCONTACTNAME" if "ZCONTACTNAME" in gm_cols else "NULL"
        sender_sql = f"COALESCE({name_col}, gm.ZMEMBERJID)"
        join = "LEFT JOIN ZWAGROUPMEMBER gm ON gm.Z_PK = m.ZGROUPMEMBER"

    mi_cols = _cols(wa, "ZWAMEDIAITEM")
    dur = "mi.ZMOVIEDURATION" if "ZMOVIEDURATION" in mi_cols else "NULL"
    caption = "mi.ZTITLE" if "ZTITLE" in mi_cols else "NULL"

    meta = {}  # normalized relative path -> info
    sender_jid = "gm.ZMEMBERJID" if join else "NULL"
    q = f"""
        SELECT mi.ZMEDIALOCALPATH, m.ZMESSAGEDATE, m.ZISFROMME, {dur}, {caption},
               cs.ZCONTACTJID, {sender_sql}, {sender_jid}
        FROM ZWAMEDIAITEM mi
        JOIN ZWAMESSAGE m ON m.Z_PK = mi.ZMESSAGE
        LEFT JOIN ZWACHATSESSION cs ON cs.Z_PK = m.ZCHATSESSION
        {join}
        WHERE mi.ZMEDIALOCALPATH IS NOT NULL
    """
    for path, mdate, from_me, duration, title, jid, sender, sender_jid in wa.execute(q):
        rel = path.lstrip("/")
        if not rel.startswith("Message/"):
            rel = "Message/" + rel
        if sender_jid and push.get(sender_jid) and (not sender or "@" in str(sender)):
            sender = push[sender_jid]
        if sender and "@" in str(sender):
            sender = "+" + str(sender).split("@")[0]
        meta[rel] = {
            "date": int((mdate or 0) + APPLE_EPOCH) if mdate else None,
            "from_me": 1 if from_me else 0,
            "duration": float(duration) if duration else None,
            "caption": title,
            "jid": jid,
            "sender": "You" if from_me else sender,
        }
    wa.close()

    reset_library()
    con = connect()
    con.execute("INSERT OR REPLACE INTO meta VALUES ('backup_dir', ?)", (backup_dir,))
    con.execute("INSERT OR REPLACE INTO meta VALUES ('encrypted', ?)", ("1" if encrypted else "0",))
    con.execute("INSERT OR REPLACE INTO meta VALUES ('imported_at', ?)", (str(int(time.time())),))

    chat_ids = {}

    def chat_id(jid):
        if jid not in chat_ids:
            name = chats.get(jid) or (jid.split("@")[0] if jid else "Unknown chat")
            is_group = 1 if jid and jid.endswith("@g.us") else 0
            cur = con.execute("INSERT INTO chats (jid, name, is_group) VALUES (?,?,?)", (jid, name, is_group))
            chat_ids[jid] = cur.lastrowid
        return chat_ids[jid]

    _set(message="Indexing photos & videos…")
    rows = []
    for i, (rel, abspath) in enumerate(files.items()):
        if i % 200 == 0:
            _set(done=i)
        try:
            size = os.path.getsize(abspath)
        except OSError:
            continue
        if size == 0:
            continue
        m = meta.get(rel, {})
        jid = m.get("jid")
        if not jid:  # fall back to folder name: Message/Media/<jid>/...
            parts = rel.split("/")
            jid = parts[2] if len(parts) > 3 else None
        date = m.get("date") or int(os.path.getmtime(abspath))
        rows.append((
            chat_id(jid), rel, abspath, kind_for(rel), size, date, m.get("duration"),
            m.get("from_me", 0), m.get("sender"), m.get("caption"), quick_hash(abspath, size),
        ))
    con.executemany(
        "INSERT INTO media (chat_id, rel_path, file_path, kind, size, date, duration, from_me, sender, caption, hash) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?)", rows)
    con.commit()
    con.close()
    _set(done=len(files))
