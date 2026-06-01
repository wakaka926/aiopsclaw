"""SQLite engine + session factory for the users database.

Design notes (see docs/实施计划.md Phase 1.0):

- Synchronous SQLAlchemy over the stdlib ``sqlite3`` driver. Async callers
  wrap operations with :func:`run_in_thread`; SQLite's single-file nature
  means an async driver would not buy us meaningful concurrency.
- WAL journal mode + busy_timeout so multiple worker processes can write
  concurrently without ``database is locked`` errors.
- ``create_all`` handles first-time schema creation. Later migrations will
  land via Alembic; we ``alembic stamp head`` after the initial bootstrap.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, TypeVar

from loguru import logger
from sqlalchemy import Engine, create_engine, event
from sqlalchemy.orm import Session, sessionmaker

from sagentclaw.users.models import Base

T = TypeVar("T")


_PRAGMAS = {
    "journal_mode": "WAL",
    "busy_timeout": "5000",
    "foreign_keys": "ON",
    "synchronous": "NORMAL",
}


def _apply_pragmas(dbapi_connection: Any, _connection_record: Any) -> None:
    cursor = dbapi_connection.cursor()
    try:
        for key, value in _PRAGMAS.items():
            cursor.execute(f"PRAGMA {key}={value}")
    finally:
        cursor.close()


def _migrate(engine: Engine) -> None:
    """Apply additive schema migrations that create_all cannot handle."""
    with engine.connect() as conn:
        existing = {row[1] for row in conn.exec_driver_sql("PRAGMA table_info(users)")}
        if "is_admin" not in existing:
            conn.exec_driver_sql("ALTER TABLE users ADD COLUMN is_admin BOOLEAN NOT NULL DEFAULT 0")
            conn.commit()
            logger.info("migration: added users.is_admin column")


def create_users_engine(db_path: Path) -> Engine:
    """Create and initialise the SQLite engine backing the users DB.

    The parent directory is created if missing. PRAGMAs are installed on
    every connection so they survive the pool's connection recycling.
    """
    db_path.parent.mkdir(parents=True, exist_ok=True)
    url = f"sqlite:///{db_path}"
    engine = create_engine(url, future=True)
    event.listen(engine, "connect", _apply_pragmas)
    Base.metadata.create_all(engine)
    _migrate(engine)
    logger.debug("users DB ready at {}", db_path)
    return engine


def make_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, expire_on_commit=False, future=True)


@contextmanager
def session_scope(factory: sessionmaker[Session]) -> Iterator[Session]:
    """Commit on clean exit, rollback on exception, always close."""
    session = factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


async def run_in_thread(fn: Callable[..., T], /, *args: Any, **kwargs: Any) -> T:
    """Run a blocking DB callable on a worker thread.

    Usage from async code::

        user = await run_in_thread(registry.get_or_create, user_id)
    """
    return await asyncio.to_thread(fn, *args, **kwargs)
