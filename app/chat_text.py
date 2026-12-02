"""Writes every chat's text messages to chats/<chat name>.txt (no media).

Reads the copy of WhatsApp's ChatStorage.sqlite made during import.
"""
import os
import sqlite3
from datetime import datetime

from .db import DATA_DIR, ROOT
from .exporter import _safe
from .importer import APPLE_EPOCH, _cols

CHATS_DIR = os.path.join(ROOT, "chats")
TEXT_TYPES = (0, 7)  # 0 = text, 7 = text with a link


def _who(jid, push):
    if not jid:
        return None
    return push.get(jid) or "+" + jid.split("@")[0]


def export_chats():
    chat_db = os.path.join(DATA_DIR, "ChatStorage.sqlite")
    if not os.path.exists(chat_db):
        raise RuntimeError("Import a backup first.")
    wa = sqlite3.connect(f"file:{chat_db}?mode=ro", uri=True)

    push = {}
    if _cols(wa, "ZWAPROFILEPUSHNAME"):
        push = {j: n for j, n in wa.execute("SELECT ZJID, ZPUSHNAME FROM ZWAPROFILEPUSHNAME") if j and n}

    members = {}  # group member Z_PK -> name
    gm_cols = _cols(wa, "ZWAGROUPMEMBER")
    if "ZMEMBERJID" in gm_cols:
        name_col = "ZCONTACTNAME" if "ZCONTACTNAME" in gm_cols else "NULL"
        for pk, name, jid in wa.execute(f"SELECT Z_PK, {name_col}, ZMEMBERJID FROM ZWAGROUPMEMBER"):
            members[pk] = name or _who(jid, push)

    sessions = wa.execute("""
        SELECT Z_PK, ZCONTACTJID, ZPARTNERNAME FROM ZWACHATSESSION
        WHERE ZCONTACTJID IS NOT NULL AND ZCONTACTJID NOT LIKE '%status%'
    """).fetchall()

    os.makedirs(CHATS_DIR, exist_ok=True)
    used, n_chats, n_msgs = set(), 0, 0
    for pk, jid, name in sessions:
        rows = wa.execute(f"""
            SELECT ZMESSAGEDATE, ZISFROMME, ZGROUPMEMBER, ZPUSHNAME, ZFROMJID, ZTEXT
            FROM ZWAMESSAGE
            WHERE ZCHATSESSION = ? AND ZMESSAGETYPE IN {TEXT_TYPES}
              AND ZTEXT IS NOT NULL AND TRIM(ZTEXT) != ''
            ORDER BY ZMESSAGEDATE, Z_PK
        """, (pk,)).fetchall()
        if not rows:
            continue
        title = name or _who(jid, push)
        is_group = jid.endswith("@g.us")

        lines, last_day = [f"{title}", f"{len(rows):,} messages", ""], None
        for mdate, from_me, gm, pushname, from_jid, text in rows:
            when = datetime.fromtimestamp((mdate or 0) + APPLE_EPOCH)
            day = when.strftime("%A, %d %B %Y")
            if day != last_day:
                lines += ["", f"—— {day} ——"]
                last_day = day
            if from_me:
                who = "You"
            elif is_group:
                who = members.get(gm) or pushname or _who(from_jid, push) or "Unknown"
            else:
                who = title
            body = text.strip().replace("\r\n", "\n").replace("\n", "\n       ")
            lines.append(f"{when:%H:%M}  {who}: {body}")

        base = _safe(title)
        fname, i = base, 2
        while fname.lower() in used:
            fname, i = f"{base} ({i})", i + 1
        used.add(fname.lower())
        path = os.path.join(CHATS_DIR, fname + ".txt")
        with open(path, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
        last = (rows[-1][0] or 0) + APPLE_EPOCH
        os.utime(path, (last, last))
        n_chats += 1
        n_msgs += len(rows)

    wa.close()
    return {"chats": n_chats, "messages": n_msgs, "path": CHATS_DIR}
