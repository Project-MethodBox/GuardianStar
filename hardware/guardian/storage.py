"""Durable device outbox and local settings cache."""

from contextlib import contextmanager
import json
from pathlib import Path
import sqlite3

from .common import now_ms


def dumps(data):
    return json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


class Store:
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with self.db() as con:
            con.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS outbox(
                event_id TEXT PRIMARY KEY, kind TEXT NOT NULL, timestamp_ms INTEGER NOT NULL,
                data TEXT NOT NULL, sent INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS active_alerts(id TEXT PRIMARY KEY);
            CREATE TABLE IF NOT EXISTS delivered_calls(id TEXT PRIMARY KEY);
            """)

    @contextmanager
    def db(self):
        con = sqlite3.connect(self.path, timeout=10)
        try:
            with con:
                yield con
        finally:
            con.close()

    def enqueue(self, event_id, kind, data, timestamp_ms=None, *, persistent_alarm=False):
        with self.db() as con:
            row = con.execute(
                "INSERT OR IGNORE INTO outbox(event_id, kind, timestamp_ms, data) VALUES(?,?,?,?)",
                (event_id, kind, now_ms() if timestamp_ms is None else timestamp_ms, dumps(data)),
            )
            if row.rowcount and persistent_alarm:
                con.execute("INSERT OR IGNORE INTO active_alerts(id) VALUES(?)", (event_id,))
            return bool(row.rowcount)

    def replace_pending_scene(self, alert_id, picture, timestamp_ms):
        with self.db() as con:
            con.execute("DELETE FROM outbox WHERE kind='scene'")
            con.execute("INSERT INTO outbox(event_id,kind,timestamp_ms,data) VALUES(?,?,?,?)",
                        (f"{alert_id}-scene-{timestamp_ms}", "scene", timestamp_ms,
                         dumps({"alert_id": alert_id, "photo_base64": picture})))

    def pending(self, limit=100):
        with self.db() as con:
            rows = con.execute(
                "SELECT event_id,kind,timestamp_ms,data FROM outbox WHERE sent=0 ORDER BY CASE kind WHEN 'alert' THEN 0 WHEN 'obstacle' THEN 1 ELSE 2 END,timestamp_ms,rowid LIMIT ?", (limit,),
            ).fetchall()
        return [{"event_id": key, "kind": kind, "timestamp_ms": ts, "data": json.loads(body)} for key, kind, ts, body in rows]

    def sent(self, event_ids):
        with self.db() as con:
            con.executemany("UPDATE outbox SET sent=1 WHERE event_id=?", [(key,) for key in event_ids])

    def active_alerts(self):
        with self.db() as con:
            return {row[0] for row in con.execute("SELECT id FROM active_alerts")}

    def acknowledge(self, ids):
        with self.db() as con:
            con.executemany("DELETE FROM active_alerts WHERE id=?", [(key,) for key in ids])

    def get(self, key, default=None):
        with self.db() as con:
            row = con.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def set(self, key, value):
        with self.db() as con:
            con.execute(
                "INSERT INTO settings VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, dumps(value)),
            )

    def handled(self, key):
        with self.db() as con:
            return con.execute("SELECT 1 FROM delivered_calls WHERE id=?", (key,)).fetchone() is not None

    def mark_handled(self, key):
        with self.db() as con:
            con.execute("INSERT OR IGNORE INTO delivered_calls VALUES(?)", (key,))
