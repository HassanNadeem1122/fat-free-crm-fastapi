# database.py
# ---------------------------------------------------------------------------
# Rails equivalent: config/database.yml + db/schema.rb + ApplicationRecord
#
# Key pattern changes:
#   - Rails uses ActiveRecord with synchronous I/O.
#     Here we use SQLAlchemy 2.0 with an async driver (asyncpg for
#     PostgreSQL, aiosqlite for the local development and test database).
#   - Rails connection pool is configured in database.yml.
#     Here pool_size, max_overflow are set on create_async_engine().
#   - Rails auto-timestamp (created_at/updated_at) via ActiveRecord::Base
#     is replicated via SQLAlchemy's func.now() server_default + onupdate.
#   - Soft delete (deleted_at) is this port's own: upstream has the column but
#     deletes rows outright
#     as a nullable DateTime column; filtering is done at query time.
# ---------------------------------------------------------------------------

import logging
import os
from datetime import datetime, timezone
from typing import AsyncGenerator

from sqlalchemy import BigInteger, Integer, event
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase

logger = logging.getLogger("crm_fastapi.database")

# ---------------------------------------------------------------------------
# Primary key type
# Rails: bigint primary keys (the Rails 5.1+ default).
# PostgreSQL turns a BigInteger primary key into BIGSERIAL and numbers rows
# itself. SQLite only auto-numbers a column declared exactly "INTEGER PRIMARY
# KEY", so a plain BigInteger key gets no value there and every INSERT fails
# with "NOT NULL constraint failed: <table>.id". The variant keeps BIGINT on
# PostgreSQL and uses INTEGER on SQLite (which is 64-bit anyway).
# ---------------------------------------------------------------------------
BigIntPK = BigInteger().with_variant(Integer, "sqlite")

def utcnow() -> datetime:
    """
    Rails: Time.now.utc / Time.current.
    Timezone-aware, unlike datetime.utcnow(), which returns a naive value
    that PostgreSQL would read in the session's time zone.
    """
    return datetime.now(timezone.utc)


LIKE_ESCAPE = "\\"


def like_contains(term: str) -> str:
    """
    Build a "contains" pattern for LIKE/ILIKE with the user's text taken
    literally. Without the escaping, a search for "%" matched every row and
    "_" matched any single character. Use with `.ilike(pattern, escape=LIKE_ESCAPE)`.
    """
    escaped = (
        term.replace(LIKE_ESCAPE, LIKE_ESCAPE * 2)
        .replace("%", LIKE_ESCAPE + "%")
        .replace("_", LIKE_ESCAPE + "_")
    )
    return f"%{escaped}%"


# ---------------------------------------------------------------------------
# Database URL
# Rails: DATABASE_URL or config/database.yml
#
# Production is PostgreSQL through asyncpg:
#   DATABASE_URL=postgresql+asyncpg://user:password@host:5432/dbname
#
# With no DATABASE_URL the app uses a local SQLite file, so a fresh clone
# runs with no database to install. That default is for development only and
# says so in the log. (The first version defaulted to a PostgreSQL URL with
# the password "postgres" written into the source.)
# ---------------------------------------------------------------------------
DEV_DATABASE_URL = "sqlite+aiosqlite:///./crm_dev.db"

DATABASE_URL: str = os.getenv("DATABASE_URL") or DEV_DATABASE_URL

if DATABASE_URL == DEV_DATABASE_URL:
    logger.warning(
        "DATABASE_URL is not set. Using the local SQLite file ./crm_dev.db, "
        "which is meant for development only."
    )


def is_sqlite(url: str) -> bool:
    return make_url(url).get_backend_name() == "sqlite"


def enable_sqlite_foreign_keys(async_engine: AsyncEngine) -> None:
    """
    SQLite ignores foreign keys unless each connection asks for them.
    PostgreSQL always enforces them, so SQLite is told to do the same and a
    dangling reference fails the same way in development as in production.
    """

    @event.listens_for(async_engine.sync_engine, "connect")
    def _set_pragma(dbapi_connection, _record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()


# ---------------------------------------------------------------------------
# Async engine
# Rails: ActiveRecord connection pool (pool: 5 in database.yml)
# ---------------------------------------------------------------------------
def build_engine(url: str) -> AsyncEngine:
    if is_sqlite(url):
        sqlite_engine = create_async_engine(url, echo=False)
        enable_sqlite_foreign_keys(sqlite_engine)
        return sqlite_engine
    return create_async_engine(
        url,
        pool_size=10,          # Rails default pool: 5 — we double for API concurrency
        max_overflow=20,
        pool_pre_ping=True,    # Check connection health before use
        echo=False,            # Set True for SQL debug output (Rails: config.log_level)
    )


engine = build_engine(DATABASE_URL)

# ---------------------------------------------------------------------------
# Session factory
# Rails: ApplicationRecord inherits ActiveRecord::Base which manages sessions.
# FastAPI: We create a new async session per request via dependency injection.
# ---------------------------------------------------------------------------
AsyncSessionLocal = async_sessionmaker(
    bind=engine,
    class_=AsyncSession,
    expire_on_commit=False,   # Prevent "DetachedInstanceError" after commit
    autoflush=False,
    autocommit=False,
)


# ---------------------------------------------------------------------------
# Declarative base
# Rails: class MyModel < ApplicationRecord
# SQLAlchemy: class MyModel(Base)
# ---------------------------------------------------------------------------
class Base(DeclarativeBase):
    """
    Shared base for all ORM models.
    Mirrors Rails ApplicationRecord < ActiveRecord::Base.
    """
    pass


# ---------------------------------------------------------------------------
# FastAPI dependency: yields a DB session per request, auto-closes on done.
# Rails equivalent: ActiveRecord connection checkout from the pool per request.
# ---------------------------------------------------------------------------
async def get_db() -> AsyncGenerator[AsyncSession, None]:
    """
    Dependency injected into every FastAPI route that needs DB access.

    Usage:
        @router.get("/contacts")
        async def list_contacts(db: AsyncSession = Depends(get_db)):
            ...
    """
    async with AsyncSessionLocal() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()
