# tests/conftest.py
# ---------------------------------------------------------------------------
# Shared pytest fixtures for the CRM FastAPI test suite.
# Rails equivalent: spec/support/ + spec/rails_helper.rb + FactoryBot factories
#
# Pattern changes:
#   Rails: RSpec + FactoryBot + DatabaseCleaner
#   Python: pytest + pytest-asyncio + httpx AsyncClient + SQLite in-memory
# ---------------------------------------------------------------------------

from typing import AsyncGenerator

import bcrypt
import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from auth import create_access_token
from database import Base, get_db
from main import app

# ---------------------------------------------------------------------------
# Use an in-memory SQLite database for tests
# Rails: config/database.yml test: adapter: sqlite3, database: :memory:
# ---------------------------------------------------------------------------
TEST_DATABASE_URL = "sqlite+aiosqlite:///:memory:"

# One real bcrypt hash of "password", computed once per test run at the
# cheapest cost bcrypt allows. Hashing at the production cost for every test
# added about half a second per test and told us nothing new.
TEST_PASSWORD = "password"
TEST_PASSWORD_HASH = bcrypt.hashpw(
    TEST_PASSWORD.encode(), bcrypt.gensalt(rounds=4)
).decode()


@pytest_asyncio.fixture
async def test_engine():
    """
    Rails: DatabaseCleaner — every test starts from an empty database.

    Each test gets its own in-memory SQLite database. The routes commit for
    real (as they do in production), so wrapping a test in a transaction and
    rolling it back does not isolate anything: the commit inside the route
    ends that transaction. Building a fresh schema per test costs a few
    milliseconds and cannot leak rows between tests.
    """
    engine = create_async_engine(
        TEST_DATABASE_URL,
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,  # one shared connection = one in-memory database
        echo=False,
    )

    # PostgreSQL always enforces foreign keys; make SQLite do the same so a
    # dangling reference fails in tests the way it would in production.
    @event.listens_for(engine.sync_engine, "connect")
    def _enable_foreign_keys(dbapi_connection, _record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    async with engine.begin() as conn:
        # Import all models to register with Base
        from models.account import Account, AccountContact, AccountOpportunity  # noqa
        from models.contact import Contact, ContactOpportunity  # noqa
        from models.lead import Lead  # noqa
        from models.opportunity import Opportunity  # noqa
        from models.user import User  # noqa
        await conn.run_sync(Base.metadata.create_all)

    yield engine

    await engine.dispose()


@pytest.fixture
def session_factory(test_engine):
    """Session factory bound to this test's database (mirrors database.py)."""
    return async_sessionmaker(
        bind=test_engine,
        class_=AsyncSession,
        expire_on_commit=False,
        autoflush=False,
    )


@pytest_asyncio.fixture
async def db_session(session_factory) -> AsyncGenerator[AsyncSession, None]:
    """
    A session for arranging data and checking results directly in a test.
    It is separate from the sessions the app uses, so call
    `await db_session.commit()` after adding rows the API should see.
    """
    async with session_factory() as session:
        yield session


@pytest_asyncio.fixture
async def client(session_factory) -> AsyncGenerator[AsyncClient, None]:
    """
    Rails: spec/support/request_helpers.rb — configures request helpers.
    Provides an httpx AsyncClient connected to the test app.

    The override below is the production `get_db` with the test database
    swapped in: one session per request, commit on success, rollback on error.
    """

    async def override_get_db():
        async with session_factory() as session:
            try:
                yield session
                await session.commit()
            except Exception:
                await session.rollback()
                raise

    app.dependency_overrides[get_db] = override_get_db

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac

    app.dependency_overrides.clear()


async def _create_user(session_factory, **fields):
    from models.user import User

    async with session_factory() as session:
        user = User(hashed_password=TEST_PASSWORD_HASH, active=True, **fields)
        session.add(user)
        await session.commit()
        return user


@pytest_asyncio.fixture
async def test_user(session_factory):
    """
    Rails: FactoryBot.create(:user) — creates a real user in DB for auth tests.
    Required because get_current_user verifies the user exists in the DB.
    """
    return await _create_user(
        session_factory,
        id=1,
        email="test@example.com",
        first_name="Test",
        last_name="User",
        admin=False,
    )


@pytest_asyncio.fixture
async def other_user(session_factory):
    """A second ordinary user, for testing who can see and change what."""
    return await _create_user(
        session_factory,
        id=2,
        email="other@example.com",
        first_name="Other",
        last_name="User",
        admin=False,
    )


@pytest_asyncio.fixture
async def admin_user(session_factory):
    """Rails: FactoryBot.create(:admin_user)"""
    return await _create_user(
        session_factory,
        id=99,
        email="admin@example.com",
        first_name="Admin",
        last_name="User",
        admin=True,
    )


@pytest.fixture
def auth_headers(test_user) -> dict:
    """
    Rails: Devise test helpers (sign_in user) / request.headers["Authorization"].
    Returns JWT Bearer headers for the test user. Depending on `test_user`
    matters: a token for a user that is not in the database is rejected.
    """
    token = create_access_token(user_id=test_user.id, email=test_user.email, is_admin=False)
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def other_headers(other_user) -> dict:
    """Bearer headers for the second user."""
    token = create_access_token(user_id=other_user.id, email=other_user.email, is_admin=False)
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def admin_headers(admin_user) -> dict:
    """Rails: sign_in admin_user"""
    token = create_access_token(user_id=admin_user.id, email=admin_user.email, is_admin=True)
    return {"Authorization": f"Bearer {token}"}


# ---------------------------------------------------------------------------
# Factory helpers (Rails: FactoryBot factories)
# ---------------------------------------------------------------------------

def make_account_payload(**kwargs) -> dict:
    """Rails: FactoryBot.build(:account)"""
    defaults = {
        "name": "Test Corp",
        "access": "Public",
        "phone": "555-0100",
        "email": "info@testcorp.example.com",
        "rating": 3,
        "category": "Technology",
    }
    defaults.update(kwargs)
    return defaults


def make_contact_payload(**kwargs) -> dict:
    """Rails: FactoryBot.build(:contact)"""
    defaults = {
        "first_name": "Jane",
        "last_name": "Doe",
        "access": "Public",
        "email": "jane.doe@example.com",
        "phone": "555-0101",
        "do_not_call": False,
    }
    defaults.update(kwargs)
    return defaults


def make_lead_payload(**kwargs) -> dict:
    """Rails: FactoryBot.build(:lead)"""
    defaults = {
        "first_name": "John",
        "last_name": "Smith",
        "company": "Prospect Inc",
        "email": "john.smith@prospect.example.com",
        "access": "Public",
        "rating": 2,
        "do_not_call": False,
        "status": "new",
    }
    defaults.update(kwargs)
    return defaults


def make_opportunity_payload(**kwargs) -> dict:
    """Rails: FactoryBot.build(:opportunity)"""
    defaults = {
        "name": "Q4 Deal",
        "stage": "prospecting",
        "probability": 25,
        "amount": "50000.00",
        "closes_on": "2025-12-31",
        "access": "Public",
    }
    defaults.update(kwargs)
    return defaults
