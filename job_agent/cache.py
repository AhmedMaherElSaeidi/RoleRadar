import asyncio
import sqlite3
import threading
import time
from pathlib import Path

from .models import Job


class JobCache:
    """Remembers fully scraped postings so a posting that was already opened is never opened again."""

    def __init__(self, path: str):
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._lock = threading.Lock()
        with self._lock:
            if path != ":memory:":
                self._db.execute("PRAGMA journal_mode=WAL")
            self._db.execute(
                "CREATE TABLE IF NOT EXISTS jobs (key TEXT PRIMARY KEY, data TEXT NOT NULL, fetched_at REAL NOT NULL)"
            )
            self._db.commit()

    def _get(self, key: str, max_age: float) -> Job | None:
        with self._lock:
            row = self._db.execute("SELECT data, fetched_at FROM jobs WHERE key = ?", (key,)).fetchone()
        if not row or time.time() - row[1] > max_age:
            return None
        return Job.model_validate_json(row[0])

    def _put(self, job: Job) -> None:
        with self._lock:
            self._db.execute(
                "INSERT OR REPLACE INTO jobs (key, data, fetched_at) VALUES (?, ?, ?)",
                (job.id, job.model_dump_json(), time.time()),
            )
            self._db.commit()

    def _purge(self, max_age: float) -> int:
        with self._lock:
            cur = self._db.execute("DELETE FROM jobs WHERE fetched_at < ?", (time.time() - max_age,))
            self._db.commit()
            return cur.rowcount

    def _count(self) -> int:
        with self._lock:
            return self._db.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]

    async def get(self, key: str, max_age: float) -> Job | None:
        return await asyncio.to_thread(self._get, key, max_age)

    async def put(self, job: Job) -> None:
        await asyncio.to_thread(self._put, job)

    async def purge(self, max_age: float) -> int:
        return await asyncio.to_thread(self._purge, max_age)

    async def count(self) -> int:
        return await asyncio.to_thread(self._count)

    def close(self) -> None:
        with self._lock:
            self._db.close()
