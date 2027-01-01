# tests/test_login_limit.py
# ---------------------------------------------------------------------------
# Too many failed logins are refused for a while.
# Rails equivalent: none, upstream does not turn on Devise :lockable.
# ---------------------------------------------------------------------------

import asyncio

import pytest
from httpx import ASGITransport, AsyncClient

import throttle
from main import app
from tests.conftest import TEST_PASSWORD
from throttle import PER_ADDRESS, PER_EMAIL, WINDOW_SECONDS, LoginThrottle, login_throttle

LOGIN = "/api/v1/auth/login"
EMAIL = "test@example.com"


@pytest.fixture
def clock(monkeypatch):
    """Time that only moves when a test says so."""
    now = [1000.0]
    monkeypatch.setattr(login_throttle, "clock", lambda: now[0])
    return now


async def log_in(client: AsyncClient, password: str = "wrong", email: str = EMAIL):
    return await client.post(LOGIN, json={"email": email, "password": password})


class TestLoginRoute:

    async def test_guessing_is_stopped_even_with_the_right_password(self, client, test_user, clock):
        for _ in range(PER_EMAIL):
            assert (await log_in(client)).status_code == 401

        for password in ("wrong", TEST_PASSWORD):
            resp = await log_in(client, password)
            assert resp.status_code == 429
            assert resp.headers["Retry-After"] == str(WINDOW_SECONDS)

        clock[0] += WINDOW_SECONDS
        assert (await log_in(client, TEST_PASSWORD)).status_code == 200

    async def test_capitals_do_not_give_more_guesses(self, client, test_user, clock):
        for _ in range(PER_EMAIL):
            await log_in(client)
        assert (await log_in(client, email="TEST@example.com")).status_code == 429

    async def test_unknown_email_is_limited_the_same_way(self, client, clock):
        codes = [(await log_in(client, email="nobody@example.com")).status_code for _ in range(PER_EMAIL + 1)]
        assert codes == [401] * PER_EMAIL + [429]

    async def test_a_good_login_starts_the_count_again(self, client, test_user, clock):
        for _ in range(2):
            for _ in range(PER_EMAIL - 1):
                assert (await log_in(client)).status_code == 401
            assert (await log_in(client, TEST_PASSWORD)).status_code == 200

    async def test_many_guesses_at_once_do_not_slip_through(self, client, test_user, clock):
        answers = await asyncio.gather(*(log_in(client) for _ in range(PER_EMAIL * 3)))
        codes = sorted(a.status_code for a in answers)
        assert codes == [401] * PER_EMAIL + [429] * PER_EMAIL * 2

    async def test_a_stranger_cannot_lock_somebody_out(self, client, test_user, clock):
        for _ in range(PER_EMAIL + 1):
            await log_in(client)
        transport = ASGITransport(app=app, client=("203.0.113.7", 1234))
        async with AsyncClient(transport=transport, base_url="http://test") as owner:
            assert (await log_in(owner, TEST_PASSWORD)).status_code == 200


class TestCounts:

    def test_one_address_cannot_go_through_many_emails(self, clock):
        for n in range(PER_ADDRESS):
            assert login_throttle.begin("203.0.113.7", f"{n}@example.com") is None
        assert login_throttle.begin("203.0.113.7", "new@example.com") == WINDOW_SECONDS
        assert login_throttle.begin("203.0.113.8", "new@example.com") is None

    def test_good_logins_do_not_use_up_the_address(self, clock):
        for n in range(PER_ADDRESS * 2):
            assert login_throttle.begin("203.0.113.7", f"{n}@example.com") is None
            login_throttle.succeeded("203.0.113.7", f"{n}@example.com")

    def test_waiting_helps_while_somebody_keeps_trying(self, clock):
        for _ in range(PER_EMAIL):
            login_throttle.begin("203.0.113.7", EMAIL)
        clock[0] += WINDOW_SECONDS - 0.5
        assert login_throttle.begin("203.0.113.7", EMAIL) == 1
        clock[0] += 0.5
        assert login_throttle.begin("203.0.113.7", EMAIL) is None

    @pytest.mark.parametrize("first, second, same", [
        ("2001:db8::1", "2001:db8::ffff", True),
        ("2001:db8::1", "2001:db8:0:1::1", False),
        ("::ffff:203.0.113.7", "203.0.113.7", True),
        ("testclient", "testclient", True),
    ])
    def test_what_counts_as_one_address(self, first, second, same):
        assert (throttle.network_of(first) == throttle.network_of(second)) is same

    def test_memory_stays_small(self, monkeypatch):
        monkeypatch.setattr(throttle, "MOST_KEYS", 50)
        counts = LoginThrottle()
        for n in range(500):
            counts.begin(f"198.51.100.{n % 250}", f"{n}@example.com")
        assert len(counts._attempts) == 50
