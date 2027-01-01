# tests/test_migrations.py
# ---------------------------------------------------------------------------
# The Alembic migrations and the SQLAlchemy models must describe the same
# schema. Rails equivalent: `rails db:migrate` followed by checking that
# db/schema.rb did not change.
#
# Alembic runs in a child process because it reads DATABASE_URL when
# `database` is imported, and this process has already imported it.
# ---------------------------------------------------------------------------

import os
import sqlite3
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

EXPECTED_TABLES = {
    "account_contacts",
    "account_opportunities",
    "accounts",
    "addresses",
    "contact_opportunities",
    "contacts",
    "leads",
    "opportunities",
    "tasks",
    "users",
}


def _alembic(database_url: str, *args: str) -> subprocess.CompletedProcess:
    env = {**os.environ, "DATABASE_URL": database_url}
    return subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )


def _tables(db_file: Path) -> set[str]:
    with sqlite3.connect(db_file) as conn:
        rows = conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
    return {name for (name,) in rows} - {"alembic_version"}


def test_migrations_build_the_schema_the_models_describe(tmp_path: Path):
    db_file = tmp_path / "migrated.db"
    url = f"sqlite+aiosqlite:///{db_file.as_posix()}"

    upgrade = _alembic(url, "upgrade", "head")
    assert upgrade.returncode == 0, upgrade.stderr
    assert _tables(db_file) == EXPECTED_TABLES

    # `alembic check` exits non-zero if a model changed without a migration.
    check = _alembic(url, "check")
    assert check.returncode == 0, check.stdout + check.stderr

    downgrade = _alembic(url, "downgrade", "base")
    assert downgrade.returncode == 0, downgrade.stderr
    assert _tables(db_file) == set()


def test_models_and_metadata_agree_on_tables():
    import models  # noqa: F401
    from database import Base

    assert set(Base.metadata.tables) == EXPECTED_TABLES
