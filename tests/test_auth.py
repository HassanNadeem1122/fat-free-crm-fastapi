# tests/test_auth.py
# ---------------------------------------------------------------------------
# Login, registration and token checks.
# Rails equivalent: spec/controllers/sessions_controller_spec.rb (Devise).
# The original suite had no tests for the auth router at all.
# ---------------------------------------------------------------------------

import asyncio
import threading
from datetime import datetime, timedelta, timezone

import jwt as pyjwt
import pytest
from httpx import AsyncClient

import auth
from tests.conftest import TEST_PASSWORD

AUTH = "/api/v1/auth"
ACCOUNTS = "/api/v1/accounts"


class TestRegister:

    async def test_register_then_use_token(self, client: AsyncClient):
        resp = await client.post(
            f"{AUTH}/register",
            json={"email": "New.User@Example.com", "password": "correct horse battery"},
        )
        assert resp.status_code == 201
        token = resp.json()["access_token"]
        assert resp.json()["token_type"] == "bearer"

        listing = await client.get(ACCOUNTS, headers={"Authorization": f"Bearer {token}"})
        assert listing.status_code == 200

        # Email is stored lower-case, so login is case-insensitive.
        login = await client.post(
            f"{AUTH}/login",
            json={"email": "new.user@example.com", "password": "correct horse battery"},
        )
        assert login.status_code == 200

    async def test_register_never_creates_an_admin(self, client: AsyncClient, db_session):
        from sqlalchemy import select
        from models.user import User

        resp = await client.post(
            f"{AUTH}/register",
            json={"email": "sneaky@example.com", "password": "correct horse battery", "admin": True},
        )
        assert resp.status_code == 201
        user = (await db_session.execute(select(User))).scalar_one()
        assert user.admin is False

    async def test_duplicate_email_rejected(self, client: AsyncClient, test_user):
        resp = await client.post(
            f"{AUTH}/register",
            json={"email": "TEST@example.com", "password": "correct horse battery"},
        )
        assert resp.status_code == 422
        assert "already been taken" in resp.text

    @pytest.mark.parametrize("password", ["", "short", "1234567"])
    async def test_weak_password_rejected(self, client: AsyncClient, password: str):
        """An empty password used to be accepted."""
        resp = await client.post(
            f"{AUTH}/register", json={"email": "weak@example.com", "password": password}
        )
        assert resp.status_code == 422

    async def test_password_longer_than_bcrypt_limit_rejected(self, client: AsyncClient):
        """bcrypt only reads the first 72 bytes; refuse rather than truncate silently."""
        resp = await client.post(
            f"{AUTH}/register", json={"email": "long@example.com", "password": "x" * 73}
        )
        assert resp.status_code == 422

        # Multi-byte characters count by bytes, not characters.
        resp = await client.post(
            f"{AUTH}/register", json={"email": "long@example.com", "password": "é" * 37}
        )
        assert resp.status_code == 422

        resp = await client.post(
            f"{AUTH}/register", json={"email": "long@example.com", "password": "x" * 72}
        )
        assert resp.status_code == 201

    async def test_overlong_name_rejected(self, client: AsyncClient):
        resp = await client.post(
            f"{AUTH}/register",
            json={"email": "n@example.com", "password": "correct horse battery", "first_name": "x" * 65},
        )
        assert resp.status_code == 422


class TestLogin:

    async def test_login_success(self, client: AsyncClient, test_user):
        resp = await client.post(
            f"{AUTH}/login", json={"email": test_user.email, "password": TEST_PASSWORD}
        )
        assert resp.status_code == 200
        payload = auth.decode_access_token(resp.json()["access_token"])
        assert payload["sub"] == str(test_user.id)

    async def test_wrong_password_and_unknown_user_look_the_same(self, client: AsyncClient, test_user):
        wrong = await client.post(
            f"{AUTH}/login", json={"email": test_user.email, "password": "not the password"}
        )
        unknown = await client.post(
            f"{AUTH}/login", json={"email": "nobody@example.com", "password": TEST_PASSWORD}
        )
        assert wrong.status_code == unknown.status_code == 401
        assert wrong.json() == unknown.json()

    async def test_inactive_user_cannot_log_in(self, client: AsyncClient, session_factory, test_user):
        from models.user import User

        async with session_factory() as session:
            user = await session.get(User, test_user.id)
            user.active = False
            await session.commit()

        resp = await client.post(
            f"{AUTH}/login", json={"email": test_user.email, "password": TEST_PASSWORD}
        )
        assert resp.status_code == 401


class TestTokenChecks:

    async def test_missing_and_garbage_tokens(self, client: AsyncClient):
        assert (await client.get(ACCOUNTS)).status_code == 401
        resp = await client.get(ACCOUNTS, headers={"Authorization": "Bearer not.a.token"})
        assert resp.status_code == 401
        assert resp.json() == {"error": "Invalid or expired token"}

    async def test_token_for_unknown_user_rejected(self, client: AsyncClient):
        token = auth.create_access_token(user_id=4242, email="ghost@example.com")
        resp = await client.get(ACCOUNTS, headers={"Authorization": f"Bearer {token}"})
        assert resp.status_code == 401

    async def test_token_for_deactivated_user_rejected(
        self, client: AsyncClient, session_factory, test_user, auth_headers: dict
    ):
        from models.user import User

        assert (await client.get(ACCOUNTS, headers=auth_headers)).status_code == 200
        async with session_factory() as session:
            user = await session.get(User, test_user.id)
            user.active = False
            await session.commit()
        assert (await client.get(ACCOUNTS, headers=auth_headers)).status_code == 401

    async def test_expired_token_rejected(self, client: AsyncClient, test_user):
        past = datetime.now(timezone.utc) - timedelta(hours=1)
        token = pyjwt.encode(
            {"sub": str(test_user.id), "iat": past - timedelta(hours=1), "exp": past},
            auth.JWT_SECRET,
            algorithm=auth.JWT_ALGORITHM,
        )
        resp = await client.get(ACCOUNTS, headers={"Authorization": f"Bearer {token}"})
        assert resp.status_code == 401

    # PyJWT 2.10+ warns when asked to sign with a key under 32 bytes. The old
    # default was 23 bytes, and forging with it is the point of this test.
    @pytest.mark.filterwarnings("ignore:The HMAC key is")
    async def test_token_signed_with_the_old_default_secret_rejected(
        self, client: AsyncClient, test_user
    ):
        """
        The signing key used to default to the string "CHANGE_ME_IN_PRODUCTION".
        Anyone who read the source could mint a token for any user.
        """
        future = datetime.now(timezone.utc) + timedelta(hours=1)
        forged = pyjwt.encode(
            {"sub": str(test_user.id), "exp": future},
            "CHANGE_ME_IN_PRODUCTION",
            algorithm="HS256",
        )
        resp = await client.get(ACCOUNTS, headers={"Authorization": f"Bearer {forged}"})
        assert resp.status_code == 401

    async def test_token_without_numeric_subject_rejected(self, client: AsyncClient, test_user):
        future = datetime.now(timezone.utc) + timedelta(hours=1)
        for claims in ({"exp": future}, {"sub": "abc", "exp": future}):
            token = pyjwt.encode(claims, auth.JWT_SECRET, algorithm=auth.JWT_ALGORITHM)
            resp = await client.get(ACCOUNTS, headers={"Authorization": f"Bearer {token}"})
            assert resp.status_code == 401


class TestSecretResolution:
    """auth.resolve_jwt_secret() decides which signing key the app uses."""

    def test_no_secret_means_a_random_one(self):
        first = auth.resolve_jwt_secret({})
        second = auth.resolve_jwt_secret({})
        assert first != second
        assert len(first) >= 32
        assert first != "CHANGE_ME_IN_PRODUCTION"

    def test_configured_secret_is_used(self):
        secret = "s" * 40
        assert auth.resolve_jwt_secret({"JWT_SECRET": secret}) == secret

    @pytest.mark.parametrize("secret", ["short", "CHANGE_ME_IN_PRODUCTION", "x" * 31])
    def test_weak_secret_refused(self, secret: str):
        with pytest.raises(RuntimeError):
            auth.resolve_jwt_secret({"JWT_SECRET": secret})

    def test_password_hash_roundtrip(self):
        hashed = auth.hash_password("correct horse battery")
        assert hashed.startswith("$2")
        assert auth.verify_password("correct horse battery", hashed)
        assert not auth.verify_password("wrong", hashed)
        assert not auth.verify_password("anything", "not-a-bcrypt-hash")


class TestCors:

    async def test_unknown_origin_gets_no_cors_headers(self, client: AsyncClient):
        """allow_origins=["*"] with credentials used to echo any origin back."""
        resp = await client.get("/health", headers={"Origin": "https://evil.example"})
        assert resp.status_code == 200
        assert "access-control-allow-origin" not in resp.headers
        assert "access-control-allow-credentials" not in resp.headers

    def test_origins_come_from_the_environment(self):
        from main import parse_cors_origins

        assert parse_cors_origins(None) == []
        assert parse_cors_origins("") == []
        assert parse_cors_origins("https://a.example, https://b.example") == [
            "https://a.example",
            "https://b.example",
        ]


class TestHashingDoesNotBlockTheServer:
    """
    bcrypt at cost 12 takes a noticeable fraction of a second. Run on the
    event loop it stalls every other request for that long, and login and
    register need no token, so anyone could do it on purpose.

    The stand-ins below wait until the test releases them. The test can only
    do that, and serve another request meanwhile, if the event loop is free
    while they wait. On a blocked loop the wait times out instead.
    """

    @staticmethod
    def _gate():
        started, release, outcome = threading.Event(), threading.Event(), {}

        def wait_for_release() -> None:
            started.set()
            outcome["released_by_test"] = release.wait(timeout=2)

        return started, release, outcome, wait_for_release

    @staticmethod
    async def _serve_health_while_hashing(client: AsyncClient, started, release, slow_call):
        pending = asyncio.create_task(slow_call)
        for _ in range(300):
            if started.is_set():
                break
            await asyncio.sleep(0.01)
        health = await client.get("/health")
        release.set()
        resp = await pending
        assert health.status_code == 200
        return resp

    async def test_login_checks_the_password_off_the_event_loop(
        self, client: AsyncClient, test_user, monkeypatch
    ):
        started, release, outcome, wait_for_release = self._gate()

        def slow_verify(plain: str, hashed: str) -> bool:
            wait_for_release()
            return True

        monkeypatch.setattr("routers.auth.verify_password", slow_verify)
        resp = await self._serve_health_while_hashing(
            client, started, release,
            client.post(f"{AUTH}/login", json={"email": test_user.email, "password": "anything"}),
        )
        assert resp.status_code == 200
        assert outcome["released_by_test"], "the event loop was blocked during the password check"

    async def test_register_hashes_the_password_off_the_event_loop(
        self, client: AsyncClient, monkeypatch
    ):
        started, release, outcome, wait_for_release = self._gate()
        real_hash = auth.hash_password

        def slow_hash(plain: str) -> str:
            wait_for_release()
            return real_hash(plain)

        monkeypatch.setattr("routers.auth.hash_password", slow_hash)
        resp = await self._serve_health_while_hashing(
            client, started, release,
            client.post(
                f"{AUTH}/register",
                json={"email": "slow@example.com", "password": "long enough password"},
            ),
        )
        assert resp.status_code == 201
        assert outcome["released_by_test"], "the event loop was blocked while the password was hashed"
