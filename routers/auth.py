# routers/auth.py
# ---------------------------------------------------------------------------
# Auth router — login + register
# Rails equivalent: Devise::SessionsController + Devise::RegistrationsController
#
# Rails → FastAPI:
#   POST /users/sign_in     → POST /api/v1/auth/login   (returns JWT)
#   POST /users             → POST /api/v1/auth/register
#   DELETE /users/sign_out  → POST /api/v1/auth/logout  (client deletes token)
# ---------------------------------------------------------------------------

import asyncio

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator
from sqlalchemy.exc import IntegrityError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from auth import (
    DUMMY_PASSWORD_HASH,
    MAX_PASSWORD_BYTES,
    MIN_PASSWORD_LENGTH,
    create_access_token,
    hash_password,
    verify_password,
)
from database import get_db
from models.user import User
from throttle import login_throttle

router = APIRouter(prefix="/auth", tags=["auth"])


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------

class LoginRequest(BaseModel):
    """
    Rails: params.require(:user).permit(:email, :password)
    Sent as JSON body — NOT query params (passwords never go in URLs).
    """
    email: EmailStr
    password: str


class RegisterRequest(BaseModel):
    """
    Rails: params.require(:user).permit(:email, :password, ...)
    Only these four fields are read. `admin` and `active` cannot be set here.
    """
    model_config = ConfigDict(extra="ignore")

    email: EmailStr = Field(..., max_length=254)
    # Rails: Devise config.password_length = 8..128 (bcrypt reads 72 bytes at most)
    password: str = Field(..., min_length=MIN_PASSWORD_LENGTH)
    first_name: str | None = Field(None, max_length=64)
    last_name: str | None = Field(None, max_length=64)

    @field_validator("password")
    @classmethod
    def password_fits_bcrypt(cls, v: str) -> str:
        if len(v.encode("utf-8")) > MAX_PASSWORD_BYTES:
            raise ValueError(f"Password must be at most {MAX_PASSWORD_BYTES} bytes")
        return v


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"


# ---------------------------------------------------------------------------
# POST /api/v1/auth/login
# Rails: Devise::SessionsController#create
# ---------------------------------------------------------------------------
@router.post("/login", response_model=TokenResponse)
async def login(body: LoginRequest, request: Request, db: AsyncSession = Depends(get_db)):
    """
    Rails: POST /users/sign_in
    Authenticates with email + password, returns JWT.
    Password is sent in JSON body — never in URL query params.
    Too many failed logins get a 429, see throttle.py.
    """
    address = request.client.host if request.client else "unknown"
    email = body.email.lower()
    # Before the lookup, so the answer is the same whether or not the user exists.
    wait = login_throttle.begin(address, email)
    if wait is not None:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many failed logins. Try again later.",
            headers={"Retry-After": str(wait)},
        )

    # Rails: User.find_by(email: params[:user][:email])
    result = await db.execute(
        select(User).where(
            User.email == email,
            User.active.is_(True),
            User.deleted_at.is_(None),
        )
    )
    user = result.scalar_one_or_none()

    # Rails: user&.valid_password?(params[:user][:password])
    # Always run one bcrypt check, so an unknown email takes as long to
    # reject as a wrong password and cannot be told apart by timing.
    # bcrypt is slow on purpose. It runs in a worker thread so the event loop
    # keeps serving other requests while it works.
    password_ok = await asyncio.to_thread(
        verify_password,
        body.password,
        user.hashed_password if user else DUMMY_PASSWORD_HASH,
    )
    if not user or not password_ok:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password",
            headers={"WWW-Authenticate": "Bearer"},
        )
    login_throttle.succeeded(address, email)

    token = create_access_token(
        user_id=user.id,
        email=user.email,
        is_admin=user.admin,
    )
    return TokenResponse(access_token=token)


# ---------------------------------------------------------------------------
# POST /api/v1/auth/register
# Rails: Devise::RegistrationsController#create
# ---------------------------------------------------------------------------
@router.post("/register", response_model=TokenResponse, status_code=status.HTTP_201_CREATED)
async def register(body: RegisterRequest, db: AsyncSession = Depends(get_db)):
    """
    Rails: POST /users (Devise registration)
    Creates a new user and returns JWT immediately.
    """
    # Check email uniqueness — Rails: validates :email, uniqueness: true
    existing = await db.execute(
        select(User).where(User.email == body.email.lower())
    )
    if existing.scalar_one_or_none():
        raise HTTPException(
            status_code=422,
            detail={"errors": {"email": ["has already been taken"]}},
        )

    # Hashed in a worker thread for the same reason as the check in login.
    hashed_password = await asyncio.to_thread(hash_password, body.password)

    user = User(
        email=body.email.lower(),
        hashed_password=hashed_password,
        first_name=body.first_name,
        last_name=body.last_name,
    )
    db.add(user)
    try:
        await db.flush()  # Get user.id before commit
    except IntegrityError:
        # Two registrations for the same email at the same moment: the
        # check above passed for both, the unique index stops the second.
        await db.rollback()
        raise HTTPException(
            status_code=422,
            detail={"errors": {"email": ["has already been taken"]}},
        )

    token = create_access_token(
        user_id=user.id,
        email=user.email,
        is_admin=user.admin,
    )
    return TokenResponse(access_token=token)


# ---------------------------------------------------------------------------
# POST /api/v1/auth/logout
# Rails: Devise::SessionsController#destroy (DELETE /users/sign_out)
# JWT is stateless — client just discards the token. The token itself stays
# valid until it expires (24 hours); there is no server-side denylist.
# ---------------------------------------------------------------------------
@router.post("/logout")
async def logout():
    """
    Rails: DELETE /users/sign_out
    JWT is stateless — instruct client to delete the token.
    """
    return {"message": "Logged out. Delete your token on the client side."}
