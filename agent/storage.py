import sqlite3
import time
from contextlib import contextmanager

from .config import DATA, MODE, MIN_SEND_INTERVAL


class Store:
    def __init__(self) -> None:
        DATA.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS chats (
                    id INTEGER PRIMARY KEY,
                    ref TEXT NOT NULL UNIQUE,
                    label TEXT NOT NULL,
                    style TEXT NOT NULL DEFAULT '',
                    behavior TEXT NOT NULL DEFAULT 'general',
                    enabled INTEGER NOT NULL DEFAULT 1,
                    reviewed_at REAL,
                    sent_at REAL
                );
                CREATE TABLE IF NOT EXISTS actions (
                    id TEXT PRIMARY KEY,
                    chat_id INTEGER NOT NULL REFERENCES chats(id),
                    kind TEXT NOT NULL,
                    status TEXT NOT NULL,
                    at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS telegram_limit (
                    slot INTEGER PRIMARY KEY CHECK (slot = 1),
                    until REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS current_run (
                    slot INTEGER PRIMARY KEY CHECK (slot = 1),
                    id TEXT NOT NULL
                );
            """)
            columns = {row["name"] for row in db.execute("PRAGMA table_info(chats)")}
            if "enabled" not in columns:
                db.execute("ALTER TABLE chats ADD COLUMN enabled INTEGER NOT NULL DEFAULT 1")
            if "behavior" not in columns:
                db.execute("ALTER TABLE chats ADD COLUMN behavior TEXT NOT NULL DEFAULT 'general'")
            if MODE == "demo":
                db.executemany("INSERT OR IGNORE INTO chats(ref, label) VALUES (?, ?)", [
                    ("demo:dev", "Инженерный чат"),
                    ("demo:coffee", "Пост про кофейни"),
                    ("demo:city", "Городское обсуждение"),
                ])

    @contextmanager
    def connect(self):
        db = sqlite3.connect(DATA / f"{MODE}-agent.sqlite3")
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        try:
            with db:
                yield db
        finally:
            db.close()

    def chats(self) -> list[dict]:
        with self.connect() as db:
            rows = db.execute("""
                SELECT id, ref, label, style, behavior, reviewed_at, sent_at FROM chats WHERE enabled=1
                ORDER BY sent_at IS NOT NULL, sent_at, reviewed_at IS NOT NULL, reviewed_at, id
            """)
            return [dict(row) for row in rows]

    def add_chat(self, ref: str, label: str, style: str, behavior: str = "general") -> None:
        with self.connect() as db:
            db.execute("""
                INSERT INTO chats(ref, label, style, behavior) VALUES (?, ?, ?, ?)
                ON CONFLICT(ref) DO UPDATE SET label=excluded.label, style=excluded.style,
                    behavior=excluded.behavior, enabled=1
            """, (ref, label, style, behavior))

    def remove_chat(self, chat_id: int) -> None:
        with self.connect() as db:
            db.execute("UPDATE chats SET enabled=0 WHERE id=?", (chat_id,))

    def current(self) -> str | None:
        with self.connect() as db:
            row = db.execute("SELECT id FROM current_run WHERE slot=1").fetchone()
            return row["id"] if row else None

    def set_current(self, run_id: str) -> None:
        with self.connect() as db:
            db.execute("INSERT OR REPLACE INTO current_run(slot, id) VALUES (1, ?)", (run_id,))

    def mark_reviewed(self, chat_id: int) -> None:
        with self.connect() as db:
            db.execute("UPDATE chats SET reviewed_at=? WHERE id=?", (time.time(), chat_id))

    def telegram_wait(self) -> int:
        with self.connect() as db:
            row = db.execute("SELECT until FROM telegram_limit WHERE slot=1").fetchone()
        return max(0, int((row["until"] if row else 0) - time.time() + 0.999))

    def defer(self, seconds: int) -> None:
        with self.connect() as db:
            db.execute("""INSERT INTO telegram_limit(slot, until) VALUES (1, ?)
                          ON CONFLICT(slot) DO UPDATE SET until=MAX(until, excluded.until)""",
                       (time.time() + seconds,))

    def cooldown(self) -> int:
        if MODE == "demo":
            return 0
        with self.connect() as db:
            row = db.execute("SELECT MAX(at) AS last FROM actions").fetchone()
        last = row["last"] or 0
        return max(self.telegram_wait(), int(last + MIN_SEND_INTERVAL - time.time() + 0.999))

    def claim(self, draft: dict) -> bool:
        with self.connect() as db:
            result = db.execute("""
                INSERT OR IGNORE INTO actions(id, chat_id, kind, status, at)
                VALUES (?, ?, ?, 'sending', ?)
            """, (draft["id"], draft["chat_id"], draft["kind"], time.time()))
            return result.rowcount == 1

    def finish(self, draft: dict, status: str) -> None:
        now = time.time()
        with self.connect() as db:
            db.execute("UPDATE actions SET status=?, at=? WHERE id=?", (status, now, draft["id"]))
            if status == "sent":
                db.execute("UPDATE chats SET sent_at=? WHERE id=?", (now, draft["chat_id"]))
