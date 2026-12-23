# Fat Free CRM on FastAPI

A Python rewrite of the core of [Fat Free CRM](https://github.com/fatfreecrm/fat_free_crm), an open-source Ruby on Rails CRM. It ports four modules (accounts, contacts, leads and opportunities) plus login to FastAPI, async SQLAlchemy 2.0 and Pydantic v2.

This repository is my own code. It is not a fork and contains no Rails code that runs. I wrote it by reading the upstream models, controllers and `db/schema.rb` at upstream commit `6ac8d4f`. Comments quote short upstream snippets, table and column names follow upstream's schema, and most ported patterns carry a comment naming the Rails code they stand in for.

I did the review and the fixes described below working with Claude Code. The [case study](docs/CASE_STUDY.md) says what was checked and how.

[![CI](https://github.com/HassanNadeem1122/fat-free-crm-fastapi/actions/workflows/ci.yml/badge.svg)](https://github.com/HassanNadeem1122/fat-free-crm-fastapi/actions/workflows/ci.yml)
[![Dependency audit](https://github.com/HassanNadeem1122/fat-free-crm-fastapi/actions/workflows/audit.yml/badge.svg)](https://github.com/HassanNadeem1122/fat-free-crm-fastapi/actions/workflows/audit.yml)

## Where it stands

After publishing the first version I went back and reviewed it properly. The test suite did not pass: 43 of 44 tests failed on a clean install. Behind that were access-control holes, requests that returned a 500, and results that were wrong. [docs/CASE_STUDY.md](docs/CASE_STUDY.md) covers what I found, what I changed and how each fix is tested.

| | First version | Now |
|---|---|---|
| Test suite | 43 failed, 1 passed | 142 passed |
| Tests | 44 | 142 |
| Line coverage | not measurable | 94%, with a 90% floor in CI |
| SQL statements per list request | 8 to 18 | 5 or 6 |
| Database migrations | none | Alembic, checked against the models by a test |
| Runs from a fresh clone | needs PostgreSQL | yes, on a local SQLite file |
| Checked on PostgreSQL | no | migrations and a 39-step smoke test, in CI |
| Known advisories in installed dependencies | 27 | none on 23 December 2026, rechecked weekly in CI |

One limit you should know about before relying on it:

- **PostgreSQL is checked by CI, through a smoke script.** The pytest suite runs on SQLite. On every pull request and every push to `main`, CI also applies the migrations to PostgreSQL 16, confirms they match the models, walks the main flow through the API (39 checks) and rolls back. That job passes. It is a smoke test, so behaviour it does not touch is unproven on PostgreSQL.

## Run it

Tested on Python 3.11 and 3.12. I developed on 3.12, and CI runs the suite on both.

```bash
git clone https://github.com/HassanNadeem1122/fat-free-crm-fastapi
cd fat-free-crm-fastapi

python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt

uvicorn main:app --reload
```

With no configuration the app stores data in `./crm_dev.db` (SQLite), creates the tables at startup, and signs tokens with a random key that changes on every restart. That is fine for trying it out. Interactive API docs are at `http://localhost:8000/api/docs`, with ReDoc at `/api/redoc` and the OpenAPI schema at `/api/openapi.json`. Query parameters, status codes and field lists are documented there, not in this README.

Register a user, then send the token with every accounts, contacts, leads and opportunities request:

```bash
curl -X POST localhost:8000/api/v1/auth/register \
  -H 'Content-Type: application/json' \
  -d '{"email": "me@example.com", "password": "a-long-password"}'

curl localhost:8000/api/v1/accounts -H 'Authorization: Bearer <access_token>'
```

### Configuration

| Variable | Default | Purpose |
|---|---|---|
| `DATABASE_URL` | `sqlite+aiosqlite:///./crm_dev.db` | Use `postgresql+asyncpg://user:pass@host/dbname` for PostgreSQL. |
| `JWT_SECRET` | random per process | Signing key for login tokens. Must be at least 32 characters. The app refuses to start with a shorter key or a known placeholder. |
| `CORS_ORIGINS` | none | Comma-separated list of browser origins allowed to call the API. |
| `AUTO_CREATE_TABLES` | on for SQLite, off otherwise | Set to `1` or `0` to override. On PostgreSQL, use the migrations. |

The app reads these from the environment. It does not load a `.env` file by itself; `.env.example` lists the four variables for whatever tool you use to set them.

The SQLite development database is built straight from the models, without Alembic, and existing tables are never altered. Delete `crm_dev.db` after you change a model.

### PostgreSQL

```bash
export DATABASE_URL=postgresql+asyncpg://user:pass@localhost/crm
export JWT_SECRET=$(python -c "import secrets; print(secrets.token_urlsafe(48))")

alembic upgrade head
uvicorn main:app
```

## Tests

```bash
pip install -r requirements-dev.txt
pytest tests/ -q
```

The suite needs no database server. Each test gets its own in-memory SQLite database with foreign keys enforced.

CI runs the same suite under coverage and fails if the application code drops below 90%:

```bash
coverage run -m pytest tests/ -q
coverage report
```

The settings are in `.coveragerc`. A deprecation warning from any dependency fails the suite (`pytest.ini`).

| File | What it covers |
|---|---|
| `test_accounts.py`, `test_contacts.py`, `test_leads.py`, `test_opportunities.py` | Create, read, update, delete, restore and search for each module, plus lead conversion and the pipeline dashboard |
| `test_auth.py` | Registration, login, token checks, signing-key rules, CORS |
| `test_authorization.py` | Two real users: who can see, change, link and restore what |
| `test_regressions.py` | One test per defect found in the review |
| `test_coverage_gaps.py` | Routes and list filters that no earlier test reached |
| `test_query_counts.py` | SQL statements per request, and that the count does not grow with the data |
| `test_migrations.py` | The migrations build the schema the models describe, and roll back cleanly |

`scripts/smoke_test.py` is a separate end-to-end check. It runs the main flow (register, create, convert a lead, dashboard, delete and restore) against whatever `DATABASE_URL` points at, after `alembic upgrade head`. Use it to check a real database. It needs `httpx`, which is in `requirements-dev.txt`.

## What is in it

| Module | Features |
|---|---|
| Accounts | CRUD, soft delete and restore, link and unlink contacts, contact and opportunity counters |
| Contacts | CRUD, soft delete and restore, business address, vCard export, text search |
| Leads | CRUD, soft delete and restore, vCard export, conversion to a contact with an optional account and opportunity |
| Opportunities | CRUD, soft delete and restore, stage filters, pipeline dashboard with weighted totals |
| Auth | Register, login and logout with JWT bearer tokens and bcrypt password hashes |

Soft delete and restore are this port's own. Upstream deletes rows outright and has no restore.

### Who can see what

Fat Free CRM marks each record Public, Private or Shared. This port applies one rule everywhere: you can see a record if it is Public, if you created it, or if it is assigned to you. Anything else answers 404, so the API does not reveal that the record exists. The same rule covers editing, deleting, restoring, linking, and the related records embedded in a response.

Shared records behave like Private ones here, because the per-user and per-group permissions table is not ported.

### Endpoints

35 under `/api/v1`, plus `GET /health`.

```
POST   /auth/register
POST   /auth/login
POST   /auth/logout

GET    /accounts
POST   /accounts
GET    /accounts/{id}
PATCH  /accounts/{id}
DELETE /accounts/{id}
PUT    /accounts/{id}/restore
POST   /accounts/{id}/contacts/{contact_id}
DELETE /accounts/{id}/contacts/{contact_id}

GET    /contacts
POST   /contacts
GET    /contacts/{id}
PATCH  /contacts/{id}
DELETE /contacts/{id}
PUT    /contacts/{id}/restore
GET    /contacts/{id}/vcard
GET    /contacts/{id}/opportunities

GET    /leads
POST   /leads
GET    /leads/{id}
PATCH  /leads/{id}
DELETE /leads/{id}
PUT    /leads/{id}/restore
GET    /leads/{id}/vcard
POST   /leads/{id}/convert

GET    /opportunities
POST   /opportunities
GET    /opportunities/dashboard
GET    /opportunities/settings/stages
GET    /opportunities/{id}
PATCH  /opportunities/{id}
DELETE /opportunities/{id}
PUT    /opportunities/{id}/restore
```

Errors always have the same shape: `{"error": "..."}`, with an added `"errors"` object of field messages when validation fails.

Lead status, lead source and opportunity stage accept the default lists from Fat Free CRM's `config/settings.default.yml`. Fat Free CRM lets an administrator change those lists. Here they are fixed in code.

The review changed the API in ways that would break a client written for the first version. The case study lists them.

## How Rails patterns translate

| Rails | Here |
|---|---|
| ActiveRecord models | SQLAlchemy 2.0 models, async sessions |
| Devise sessions | JWT bearer tokens, bcrypt |
| Strong parameters and model validations | Pydantic v2 schemas |
| Scopes | Class methods (kept for reference; the routers build their filters inline) |
| Callbacks | SQLAlchemy events (one hook per entity, writing a column nothing reads yet) |
| Counter caches | Recounted from the join tables after each change |
| `db/schema.rb` and migrations | Alembic |
| RSpec and FactoryBot | pytest, httpx and payload helpers |

A scope becomes a class method. Nothing calls this one yet. It is there to show the mapping:

```python
# Rails: scope :created_by, ->(user) { where(user_id: user.id) }

@classmethod
def scope_created_by(cls, user_id: int):
    return cls.scope_active().where(cls.user_id == user_id)
```

The access rule is one SQL condition, shared by every router:

```python
def visible_to(model, user_id: int):
    """SQL condition: this user may see (and so change) rows of `model`."""
    return or_(
        model.access == "Public",
        model.user_id == user_id,
        model.assigned_to == user_id,
    )
```

Every relationship is declared `lazy="raise"`, so code that touches a relationship it did not load raises an error instead of running an extra query.

## Layout

```
main.py                 app, CORS, request ids, error handlers
auth.py                 password hashing and JWT helpers
database.py             engine, session, shared column helpers
models/                 users, accounts, contacts, leads, opportunities, addresses
schemas/                request and response models
routers/                one router per module, shared rules in common.py
migrations/             Alembic environment and revisions
scripts/smoke_test.py   end-to-end check against a real database
tests/                  142 tests
docs/CASE_STUDY.md      the review, the fixes and the evidence
```

## What is not ported

Campaigns, tasks, emails, comments, the activity timeline, the admin area, tags and custom fields are not here. Neither are Shared-record permissions, the assignment notification email, rejecting a lead, subscribing to a record, validation of account categories, or the newer social columns upstream added to contacts and leads.

Some behaviour differs from upstream:

- An administrator sees every record upstream. Here an administrator follows the same rule as everyone else.
- Upstream sets probability to 100 or 0 and adjusts campaign revenue when an opportunity is won or lost. This port does neither.
- The weighted amount here is amount × probability ÷ 100. Upstream subtracts the discount from the amount first.
- The dashboard also lists opportunities you created and assigned to someone else. Upstream's does not.
- Upstream ships with sign-up turned off. Here anyone can register.

Logout only tells the client to drop its token. Tokens last 24 hours and there are no refresh tokens or server-side revocation. There is no rate limit on login.

I have not run this port side by side with the Rails app. I matched its behaviour by reading the upstream source, and the tests here pin down what I understood that behaviour to be.

## Credits

[Fat Free CRM](https://github.com/fatfreecrm/fat_free_crm) is the work of its authors and contributors. This project borrows its data model, its default lists and much of its behaviour. None of its code runs here, though comments quote a few short snippets of it.

Fat Free CRM is MIT-licensed. Its copyright and permission notice is reproduced in [NOTICE](NOTICE), along with a list of what this project takes from it.

## Licence

[MIT](LICENSE).

## Contact

I migrate legacy Rails, PHP and .NET codebases to modern stacks, and I write up what I verified and what I did not.

Find me on GitHub: [HassanNadeem1122](https://github.com/HassanNadeem1122).
