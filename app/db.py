import os
import sqlite3

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.environ.get("WA_DATA_DIR") or os.path.join(ROOT, "data")
LIB_DB = os.path.join(DATA_DIR, "library.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS chats (
    id INTEGER PRIMARY KEY, jid TEXT, name TEXT, is_group INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS media (
    id INTEGER PRIMARY KEY, chat_id INTEGER, rel_path TEXT, file_path TEXT,
    kind TEXT, size INTEGER, date INTEGER, duration REAL, from_me INTEGER,
    sender TEXT, caption TEXT, hash TEXT
);
CREATE INDEX IF NOT EXISTS media_chat ON media(chat_id);
CREATE INDEX IF NOT EXISTS media_hash ON media(hash);
-- Decisions are per content hash, so a meme forwarded to 5 chats is decided once.
-- They live in the same file but survive re-imports.
CREATE TABLE IF NOT EXISTS decisions (
    hash TEXT PRIMARY KEY, decision TEXT NOT NULL, batch INTEGER, decided_at INTEGER
);
"""


def connect():
    os.makedirs(DATA_DIR, exist_ok=True)
    con = sqlite3.connect(LIB_DB, timeout=30, check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.executescript(SCHEMA)
    return con


def reset_library():
    """Drops the index (chats/media) but keeps decisions."""
    con = connect()
    con.executescript("DELETE FROM media; DELETE FROM chats; DELETE FROM meta;")
    con.commit()
    con.close()
