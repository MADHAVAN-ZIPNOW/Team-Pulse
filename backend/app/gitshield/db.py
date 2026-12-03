"""Database access for GIT SHIELD.

DATABASE_URL (the team's free Postgres, e.g. Neon) is used when set, so history survives restarts and
redeploys on Render's disk-less free plan. Without it a local SQLite file under the data folder is used
(fine for development; on a disk-less host it is lost on restart and the app says so at start-up).
The schema is created/updated by Alembic migrations that run automatically when the app starts.
"""
from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.orm import Session, sessionmaker

logger = logging.getLogger("pr_assistant.gitshield.db")

MIGRATIONS = Path(__file__).parent / "migrations"


def normalize_url(url: str) -> str:
    """Neon/Render give postgres:// or postgresql://; SQLAlchemy needs the psycopg (v3) driver name."""
    for prefix in ("postgres://", "postgresql://"):
        if url.startswith(prefix):
            return "postgresql+psycopg://" + url[len(prefix):]
    return url


def resolve_url(database_url: str, data_dir: Path) -> str:
    if database_url.strip().startswith(("postgres://", "postgresql://", "postgresql+psycopg://")):
        return normalize_url(database_url.strip())
    data_dir.mkdir(parents=True, exist_ok=True)
    return f"sqlite:///{(data_dir / 'gitshield.db').as_posix()}"


def make_engine(url: str) -> Engine:
    engine = create_engine(url, pool_pre_ping=True, future=True)
    if engine.dialect.name == "sqlite":
        @event.listens_for(engine, "connect")
        def _fk_on(dbapi_conn, _):  # type: ignore[no-untyped-def]
            dbapi_conn.execute("PRAGMA foreign_keys=ON")   # cascades and constraints behave like Postgres
    return engine


def migrate(engine: Engine) -> None:
    from alembic import command
    from alembic.config import Config

    cfg = Config()
    cfg.set_main_option("script_location", str(MIGRATIONS))
    with engine.begin() as conn:
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, "head")


class GitShieldDB:
    def __init__(self, url: str) -> None:
        self.url = url
        self.engine = make_engine(url)
        self.kind = self.engine.dialect.name           # "postgresql" | "sqlite"
        self._sessions = sessionmaker(bind=self.engine, expire_on_commit=False)

    def init(self) -> None:
        migrate(self.engine)

    @contextmanager
    def session(self) -> Iterator[Session]:
        with self._sessions() as s:
            try:
                yield s
                s.commit()
            except Exception:
                s.rollback()
                raise

    def dispose(self) -> None:
        self.engine.dispose()
