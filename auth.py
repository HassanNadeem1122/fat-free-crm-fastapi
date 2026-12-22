# auth.py
# ---------------------------------------------------------------------------
# Authentication utilities.
# Rails equivalent: Devise password encryption + session management
#
# Rails → FastAPI:
#   Devise BCrypt password hashing → bcrypt
#   Devise session cookie          → JWT Bearer token
#   current_user helper            → Depends(get_current_user) in routers
# ---------------------------------------------------------------------------

import logging
import os
import secrets
from datetime import datetime, timedelta, timezone
from typing import Mapping, Optional

import bcrypt
import jwt as pyjwt

logger = logging.getLogger("crm_fastapi.auth")

# ---------------------------------------------------------------------------
# Password hashing
# Rails: Devise uses BCrypt with cost factor 12 by default
#
# This calls the bcrypt library directly. The first version went through
# passlib, which has had no release since 2020 and breaks its own version
# check against bcrypt 4.1+. Hashes written by passlib ($2b$12$...) are plain
# bcrypt hashes and still verify here.
# ---------------------------------------------------------------------------
BCRYPT_ROUNDS = 12

# bcrypt only reads the first 72 bytes of a password. Longer passwords are
# rejected at registration instead of being silently cut short.
MAX_PASSWORD_BYTES = 72
MIN_PASSWORD_LENGTH = 8


def hash_password(plain: str) -> str:
    """Rails: Devise.stretches = 12 (BCrypt cost)"""
    return bcrypt.hashpw(plain.encode("utf-8"), bcrypt.gensalt(rounds=BCRYPT_ROUNDS)).decode("ascii")


def verify_password(plain: str, hashed: str) -> bool:
    """Rails: user.valid_password?(password)"""
    try:
        return bcrypt.checkpw(plain.encode("utf-8"), hashed.encode("utf-8"))
    except ValueError:
        # Not a bcrypt hash, or a password bcrypt refuses to handle.
        return False


# A real hash of a random password nobody knows. Login checks a wrong email
# against this so that "no such user" takes as long as "wrong password".
DUMMY_PASSWORD_HASH = hash_password(secrets.token_urlsafe(16))


# ---------------------------------------------------------------------------
# JWT config
# Rails: Devise.secret_key → ENV["SECRET_KEY_BASE"]
# ---------------------------------------------------------------------------
MIN_SECRET_LENGTH = 32
_PLACEHOLDER_SECRETS = {"CHANGE_ME_IN_PRODUCTION", "your-random-secret-key"}


def resolve_jwt_secret(env: Mapping[str, str]) -> str:
    """
    Pick the key used to sign login tokens.

    The first version fell back to the constant "CHANGE_ME_IN_PRODUCTION"
    when JWT_SECRET was unset. That string is in the public source, so any
    deployment that forgot the variable accepted tokens forged by anyone.

    Now:
      - JWT_SECRET set and strong → use it.
      - JWT_SECRET set but short or a known placeholder → refuse to start.
      - JWT_SECRET unset → use a random key for this process. Local
        development works with no setup; tokens stop working on restart and
        are not shared between worker processes, so production must set it.
    """
    secret = env.get("JWT_SECRET")
    if not secret:
        logger.warning(
            "JWT_SECRET is not set. Using a random signing key for this process: "
            "tokens will not survive a restart or work across workers. "
            "Set JWT_SECRET (32+ random characters) in production."
        )
        return secrets.token_urlsafe(48)
    if secret in _PLACEHOLDER_SECRETS or len(secret) < MIN_SECRET_LENGTH:
        raise RuntimeError(
            f"JWT_SECRET must be at least {MIN_SECRET_LENGTH} characters and not a "
            'placeholder. Generate one with: python -c "import secrets; '
            'print(secrets.token_urlsafe(48))"'
        )
    return secret


JWT_SECRET: str = resolve_jwt_secret(os.environ)
JWT_ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE_HOURS = 24


def create_access_token(user_id: int, email: str, is_admin: bool = False) -> str:
    """
    Rails: Devise generates a session token stored in cookie.
    FastAPI: We issue a stateless JWT Bearer token instead.

    The email and admin claims are informational. Every request looks the
    user up again (routers/dependencies.py), so a token cannot grant admin
    rights or outlive a deactivated account.
    """
    now = datetime.now(timezone.utc)
    payload = {
        "sub": str(user_id),
        "email": email,
        "admin": is_admin,
        "iat": now,
        "exp": now + timedelta(hours=ACCESS_TOKEN_EXPIRE_HOURS),
    }
    return pyjwt.encode(payload, JWT_SECRET, algorithm=JWT_ALGORITHM)


def decode_access_token(token: str) -> Optional[dict]:
    """Decode and validate JWT. Returns payload or None."""
    try:
        return pyjwt.decode(
            token,
            JWT_SECRET,
            algorithms=[JWT_ALGORITHM],
            options={"require": ["exp", "sub"]},
        )
    except pyjwt.PyJWTError:
        return None
