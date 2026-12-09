"""Where the Problem Radar keeps its reports and its settings.

With DATABASE_URL (a free Postgres such as Neon) they live in the database, so a restart, a sleep or a new deploy of this server
(Render's free plan has no disk) never loses them. That is what keeps the radar from running and e-mailing the same slot twice,
and what keeps the control settings "until the next time someone changes them". Without a database, small JSON files in a folder are used.
Everything here is public technology and news research plus the team's own radar settings: nothing personal.
"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from pathlib import Path
from typing import Any

logger = logging.getLogger("pr_assistant.radar.store")


class FileStore:
    kind = "files"

    def __init__(self, directory: str | Path) -> None:
        self.dir = Path(directory)
        self.dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()

    def _p(self, key: str) -> Path:
        p = (self.dir / f"{key}.json").resolve()
        if self.dir.resolve() not in p.parents:
            raise KeyError(key)
        return p

    def get(self, key: str) -> dict[str, Any] | None:
        with self._lock:
            try:
                p = self._p(key)
                return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else None
            except (OSError, ValueError):
                return None

    def put(self, key: str, data: dict[str, Any]) -> None:
        with self._lock:
            p = self._p(key)
            tmp = p.with_name(f"{p.name}.{threading.get_ident()}.tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            tmp.replace(p)

    def delete(self, key: str) -> None:
        with self._lock:
            self._p(key).unlink(missing_ok=True)

    def keys(self) -> list[str]:
        with self._lock:
            return [p.name[: -len(".json")] for p in self.dir.glob("*.json")]


class PgStore:
    """One small table; ONE connection kept open and reused, reconnecting by itself after the database slept."""

    kind = "database"

    def __init__(self, url: str, table: str = "radar_blobs") -> None:
        if not re.fullmatch(r"[a-z_][a-z0-9_]{0,40}", table):
            raise ValueError("bad table name")
        self.url, self.table = url, table
        self._lock = threading.Lock()
        self._conn: Any = None
        self._cache: dict[str, str] = {}   # this server is the only writer: reading every job from the remote database on each poll blocked it past Render's health check
        self._run(lambda c: c.execute(f"CREATE TABLE IF NOT EXISTS {table} (key text PRIMARY KEY, data text NOT NULL, updated double precision NOT NULL)"))

    def _run(self, fn: Any) -> Any:
        import psycopg

        with self._lock:
            for attempt in (1, 2):
                try:
                    if self._conn is None or self._conn.closed:
                        self._conn = psycopg.connect(self.url, autocommit=True, connect_timeout=15)
                    return fn(self._conn)
                except Exception:  # noqa: BLE001 - a dropped connection: reconnect once, then give up
                    try:
                        if self._conn is not None:
                            self._conn.close()
                    except Exception:  # noqa: BLE001
                        pass
                    self._conn = None
                    if attempt == 2:
                        raise

    def get(self, key: str) -> dict[str, Any] | None:
        text = self._cache.get(key)
        if text is None:
            row = self._run(lambda c: c.execute(f"SELECT data FROM {self.table} WHERE key = %s", (key,)).fetchone())
            if not row:
                return None
            text = row[0]
            self._cache[key] = text
        try:
            return json.loads(text)   # a fresh copy every time: callers change what they read
        except ValueError:
            return None

    def put(self, key: str, data: dict[str, Any]) -> None:
        text = json.dumps(data, ensure_ascii=False)
        self._run(lambda c: c.execute(
            f"INSERT INTO {self.table} (key, data, updated) VALUES (%s, %s, %s) ON CONFLICT (key) DO UPDATE SET data = EXCLUDED.data, updated = EXCLUDED.updated",
            (key, text, time.time())))
        self._cache[key] = text

    def delete(self, key: str) -> None:
        self._run(lambda c: c.execute(f"DELETE FROM {self.table} WHERE key = %s", (key,)))
        self._cache.pop(key, None)

    def keys(self) -> list[str]:
        return self._run(lambda c: [r[0] for r in c.execute(f"SELECT key FROM {self.table}").fetchall()])


def make_store(directory: str | Path, database_url: str | None = None, table: str = "radar_blobs") -> FileStore | PgStore:
    """The database when DATABASE_URL is set and reachable, otherwise files in `directory`."""
    url = (os.getenv("DATABASE_URL", "") if database_url is None else database_url).strip()
    if url.startswith(("postgres://", "postgresql://")):
        try:
            return PgStore(url, table)
        except Exception as exc:  # noqa: BLE001 - never stop the whole app because the database is asleep
            logger.error("Cannot use the database for the radar (%s). Using files: they are lost when this server has no disk.", type(exc).__name__)
    return FileStore(directory)
