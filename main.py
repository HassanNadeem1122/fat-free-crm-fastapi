# main.py
# ---------------------------------------------------------------------------
# FastAPI application entry point.
# Rails equivalent: config/application.rb + config/routes.rb + config/initializers/
#
# Rails → FastAPI mapping:
#   Rails.application.configure         → FastAPI() constructor
#   config/routes.rb resources :contacts → router.include_router(contacts_router)
#   config/initializers/devise.rb       → JWT config in auth.py
#   before_action :authenticate_user!   → Depends(get_current_user) on routers
#   config/middleware.rb                → FastAPI middleware stack
#   Rack::Cors                         → CORSMiddleware
#   ActionDispatch::RequestId          → X-Request-ID middleware
#   Rails.logger                       → Python logging
#   rescue_from ...                    → one HTTPException handler
#   db/migrate                         → Alembic (migrations/)
# ---------------------------------------------------------------------------

import logging
import os
import re
import time
import uuid
from contextlib import asynccontextmanager
from typing import Optional

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

# ---------------------------------------------------------------------------
# Logging
# Rails: config.log_level = :info
# Configured before the application modules are imported, because database.py
# and auth.py log a warning at import time when DATABASE_URL or JWT_SECRET is
# missing, and those warnings should carry a timestamp and level too.
# ---------------------------------------------------------------------------
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("crm_fastapi")

import models  # noqa: E402,F401  (registers every table on Base.metadata)
from database import DATABASE_URL, Base, engine, is_sqlite  # noqa: E402
from routers import (  # noqa: E402
    accounts_router,
    auth_router,
    contacts_router,
    leads_router,
    opportunities_router,
    tasks_router,
)


# ---------------------------------------------------------------------------
# Lifespan: startup + shutdown
# Rails: config/initializers/ run at startup; after_initialize hooks
# ---------------------------------------------------------------------------
def should_create_tables(database_url: str, env: Optional[str]) -> bool:
    """
    Decide whether to create missing tables at startup.

    AUTO_CREATE_TABLES=1 / 0 forces it either way. Left unset, tables are
    created only for SQLite, which is the zero-setup development database.
    PostgreSQL gets its schema from Alembic (`alembic upgrade head`), so a
    production start never changes the schema as a side effect.
    """
    if env is not None and env.strip() != "":
        return env.strip().lower() in {"1", "true", "yes", "on"}
    return is_sqlite(database_url)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """
    Rails: config/initializers/* — runs code at application startup.
    """
    logger.info("CRM FastAPI starting up...")

    if should_create_tables(DATABASE_URL, os.getenv("AUTO_CREATE_TABLES")):
        # Rails: `rails db:schema:load`, for development convenience.
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        logger.info("Database tables verified/created.")

    yield

    # Shutdown
    logger.info("CRM FastAPI shutting down...")
    await engine.dispose()


# ---------------------------------------------------------------------------
# Application
# Rails: class Application < Rails::Application
# ---------------------------------------------------------------------------
app = FastAPI(
    title="Fat Free CRM on FastAPI",
    description=(
        "API for five Fat Free CRM modules (accounts, contacts, leads, "
        "opportunities and tasks), rewritten from Ruby on Rails in FastAPI. "
        "The README lists what is not ported."
    ),
    version="1.0.0",
    docs_url="/api/docs",       # Rails: /rails/info/routes
    redoc_url="/api/redoc",
    openapi_url="/api/openapi.json",
    lifespan=lifespan,
)


# ---------------------------------------------------------------------------
# CORS Middleware
# Rails: config/initializers/cors.rb (rack-cors gem)
#
# Browsers on other origins are refused unless the origin is listed in
# CORS_ORIGINS (comma-separated). The first version allowed every origin
# together with credentials, which makes the browser's same-origin rule
# meaningless for this API. Login is a Bearer token in a header, not a
# cookie, so credentials mode is not needed at all.
# ---------------------------------------------------------------------------
def parse_cors_origins(value: Optional[str]) -> list[str]:
    """CORS_ORIGINS="https://a.example, https://b.example" → list of origins."""
    if not value:
        return []
    return [origin.strip() for origin in value.split(",") if origin.strip()]


app.add_middleware(
    CORSMiddleware,
    allow_origins=parse_cors_origins(os.getenv("CORS_ORIGINS")),
    allow_credentials=False,
    allow_methods=["GET", "POST", "PATCH", "PUT", "DELETE"],
    allow_headers=["Authorization", "Content-Type", "X-Request-ID"],
    expose_headers=["X-Request-ID"],
)


# ---------------------------------------------------------------------------
# Request ID + timing middleware
# Rails: ActionDispatch::RequestId + Lograge request timing
# ---------------------------------------------------------------------------
# Rails accepts a client request id only if it is short and plain
# (ActionDispatch::RequestId strips everything but [\w\-@] and caps the
# length at 255). Same idea: anything else is replaced, so a client cannot
# write arbitrary text into the logs or the response header.
_REQUEST_ID = re.compile(r"^[A-Za-z0-9_@.-]{1,128}$")


@app.middleware("http")
async def request_id_and_timing(request: Request, call_next):
    """
    Rails: ActionDispatch::RequestId — generates X-Request-ID header.
    Also logs request duration (Rails: Lograge log format).
    """
    request_id = request.headers.get("X-Request-ID", "")
    if not _REQUEST_ID.match(request_id):
        request_id = str(uuid.uuid4())
    start = time.monotonic()

    response = await call_next(request)

    duration_ms = (time.monotonic() - start) * 1000
    response.headers["X-Request-ID"] = request_id
    logger.info(
        "method=%s path=%s status=%s duration=%.1fms request_id=%s",
        request.method, request.url.path, response.status_code, duration_ms, request_id,
    )
    return response


# ---------------------------------------------------------------------------
# Exception Handlers
# Rails: rescue_from in ApplicationController
#
# One shape for every error:
#   {"error": "<message>"}                          any HTTP error
#   {"error": "Validation failed", "errors": {...}}  422, per-field messages
#
# The first version registered blanket handlers for 404 and 403 that
# replaced every message with a fixed string, and left the other statuses
# in FastAPI's default {"detail": ...} shape, so clients had two formats.
# ---------------------------------------------------------------------------

@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    """
    Rails: rescue_from ActiveModel::ValidationError { render json: errors, status: :unprocessable_entity }
    Returns 422 with structured field errors matching Rails error format.
    Rules that involve several fields are reported under "base", as in Rails.
    """
    errors: dict[str, list[str]] = {}
    for error in exc.errors():
        field = " → ".join(str(loc) for loc in error["loc"] if loc != "body") or "base"
        errors.setdefault(field, []).append(error["msg"])

    return JSONResponse(
        status_code=422,
        content={
            "error": "Validation failed",
            "errors": errors,          # Rails: { errors: { field: [messages] } }
        },
    )


@app.exception_handler(StarletteHTTPException)
async def http_exception_handler(request: Request, exc: StarletteHTTPException):
    """
    Rails: rescue_from ActiveRecord::RecordNotFound, CanCan::AccessDenied, ...
    Keeps the message the route raised, and any headers (WWW-Authenticate).
    """
    if isinstance(exc.detail, dict) and "errors" in exc.detail:
        content = {"error": "Validation failed", "errors": exc.detail["errors"]}
    else:
        content = {"error": exc.detail}
    return JSONResponse(status_code=exc.status_code, content=content, headers=exc.headers)


# ---------------------------------------------------------------------------
# Routers
# Rails: config/routes.rb
#   resources :contacts
#   resources :leads do
#     member { post :convert }
#   end
#   resources :accounts
#   resources :opportunities
#   resources :tasks do
#     member { put :complete; put :uncomplete }
#   end
# ---------------------------------------------------------------------------
API_PREFIX = "/api/v1"

app.include_router(auth_router, prefix=API_PREFIX)
app.include_router(accounts_router, prefix=API_PREFIX)
app.include_router(contacts_router, prefix=API_PREFIX)
app.include_router(leads_router, prefix=API_PREFIX)
app.include_router(opportunities_router, prefix=API_PREFIX)
app.include_router(tasks_router, prefix=API_PREFIX)


# ---------------------------------------------------------------------------
# Health check
# Rails: Rails::HealthController (added in Rails 7.1)
# ---------------------------------------------------------------------------
@app.get("/health", tags=["health"])
async def health_check():
    """
    Rails: GET /up (Rails 7.1+ health controller).
    Simple liveness probe for load balancers and Kubernetes.
    """
    return {"status": "ok", "service": "crm-fastapi"}




# ---------------------------------------------------------------------------
# Dev server entry point
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    import uvicorn

    # Rails: rails server -b 0.0.0.0 -p 3000
    uvicorn.run(
        "main:app",
        host="0.0.0.0",
        port=8000,
        reload=True,          # Rails: --reload via spring/listen
        log_level="info",
    )
