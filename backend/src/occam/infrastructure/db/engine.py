"""Engine and session management.

Two backends with genuinely different semantics (ADR-009), so the differences
are handled here once rather than leaking into every query.

The SQLite configuration is the subtle part. `aiosqlite` defaults to Python's
legacy transaction handling, which opens transactions implicitly and -- most
dangerously -- commits them at unexpected points. The effect is that a
savepointed write can survive the rollback of its enclosing unit of work, so a
service that fails half way leaves a partial write committed. Setting
`isolation_level = None` hands transaction control to SQLAlchemy, and issuing
`BEGIN IMMEDIATE` takes the write lock up front so concurrent workers queue
instead of colliding with SQLITE_BUSY part-way through.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

from ...core.config import Settings, get_settings
from ...core.logging import get_logger
from .models import Base

logger = get_logger(__name__)

_engine: AsyncEngine | None = None
_session_factory: async_sessionmaker[AsyncSession] | None = None


def _configure_sqlite(engine: AsyncEngine) -> None:
    @event.listens_for(engine.sync_engine, "connect")
    def _on_connect(dbapi_connection, _record):
        # Hand transaction control to SQLAlchemy. Without this the driver
        # commits at points we did not ask it to, and a rollback no longer
        # unwinds everything the unit of work did.
        dbapi_connection.isolation_level = None

        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        # WAL lets readers proceed while a writer holds the lock, which is what
        # makes the concurrent-worker tests meaningful rather than serialised.
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA synchronous=NORMAL")
        cursor.execute("PRAGMA busy_timeout=5000")
        cursor.close()

    @event.listens_for(engine.sync_engine, "begin")
    def _begin_immediate(connection):
        # Take the write lock at the start of the transaction rather than on
        # first write. Deferred acquisition is how two workers both get part
        # way through and one dies with SQLITE_BUSY.
        connection.exec_driver_sql("BEGIN IMMEDIATE")


def create_engine(settings: Settings | None = None) -> AsyncEngine:
    settings = settings or get_settings()

    if settings.uses_sqlite:
        engine = create_async_engine(
            settings.database_url,
            echo=settings.db_echo,
            # NullPool for SQLite: pooled connections to a file database buy
            # nothing and make the per-connection PRAGMAs above harder to
            # reason about.
            poolclass=NullPool,
        )
        _configure_sqlite(engine)
        return engine

    connect_args: dict = {}
    if settings.uses_postgres:
        # Managed providers front PostgreSQL with a transaction-mode pooler
        # (Neon's pooled endpoint is PgBouncer). asyncpg's prepared statements
        # collide across pooled connections unless caching is off and the
        # names are unique per connection.
        connect_args = {
            "statement_cache_size": 0,
            "prepared_statement_cache_size": 0,
            "ssl": "prefer",
        }

    return create_async_engine(
        settings.database_url,
        echo=settings.db_echo,
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        pool_timeout=settings.db_pool_timeout_seconds,
        # Recycle before a typical cloud idle timeout, so the first query after
        # a quiet period does not fail on a connection the provider closed.
        pool_recycle=1800,
        pool_pre_ping=True,
        connect_args=connect_args,
    )


def get_engine(settings: Settings | None = None) -> AsyncEngine:
    global _engine
    if _engine is None:
        _engine = create_engine(settings)
    return _engine


def get_session_factory(settings: Settings | None = None) -> async_sessionmaker[AsyncSession]:
    global _session_factory
    if _session_factory is None:
        _session_factory = async_sessionmaker(
            get_engine(settings),
            class_=AsyncSession,
            # Objects stay usable after commit. Without this, reading an
            # attribute post-commit triggers a lazy refresh on a closed
            # session and raises somewhere far from the cause.
            expire_on_commit=False,
            autoflush=False,
        )
    return _session_factory


@asynccontextmanager
async def session_scope(settings: Settings | None = None) -> AsyncIterator[AsyncSession]:
    """A transactional session: commit on success, roll back on anything else."""
    factory = get_session_factory(settings)
    session = factory()
    try:
        yield session
        await session.commit()
    except Exception:
        await session.rollback()
        raise
    finally:
        await session.close()


async def create_all(settings: Settings | None = None) -> None:
    """Create the schema directly, without migrations.

    For tests and local development only. Production applies Alembic
    migrations as a separate step -- N replicas racing to run the same DDL on
    startup is a reliable way to corrupt a deploy.
    """
    engine = get_engine(settings)
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)


async def drop_all(settings: Settings | None = None) -> None:
    engine = get_engine(settings)
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.drop_all)


async def check_connection(settings: Settings | None = None) -> bool:
    """Whether the database answers. Used by `/ready`, never by `/health`."""
    try:
        engine = get_engine(settings)
        async with engine.connect() as connection:
            await connection.execute(text("SELECT 1"))
        return True
    except Exception as exc:  # reported, not raised: readiness is a status
        logger.warning("database readiness check failed", extra={"detail": str(exc)})
        return False


async def dispose_engine() -> None:
    """Close the pool and forget it. Called on shutdown and between tests."""
    global _engine, _session_factory
    if _engine is not None:
        await _engine.dispose()
    _engine = None
    _session_factory = None
