"""Tiny SQLite key-value cache, so repeat scans don't hit Airbnb or the routing server again."""

import json
import sqlite3
import threading
import time
from pathlib import Path

DEFAULT_PATH = Path(__file__).resolve().parent.parent / "data" / "cache.db"


class Cache:
    def __init__(self, path=DEFAULT_PATH):
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._db = sqlite3.connect(str(path), check_same_thread=False)
        self._db.execute("CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, ts REAL, value TEXT)")
        self._db.commit()

    def get(self, key: str, max_age: float | None = None):
        with self._lock:
            row = self._db.execute("SELECT ts, value FROM kv WHERE key = ?", (key,)).fetchone()
        if row is None or (max_age is not None and time.time() - row[0] > max_age):
            return None
        return json.loads(row[1])

    def put(self, key: str, value) -> None:
        self.put_many({key: value})

    def put_many(self, items: dict) -> None:
        now = time.time()
        with self._lock:
            self._db.executemany(
                "INSERT OR REPLACE INTO kv VALUES (?, ?, ?)",
                [(k, now, json.dumps(v)) for k, v in items.items()],
            )
            self._db.commit()
