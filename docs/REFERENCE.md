# Reference

The [README](../README.md) has the quick start. With the server running, every query parameter, status code and field is documented at `/api/docs` (Swagger UI), `/api/redoc` and `/api/openapi.json`.

## Configuration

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

## Who can see what

Fat Free CRM marks each record Public, Private or Shared. This port applies one rule everywhere: you can see a record if it is Public, if you created it, or if it is assigned to you. Anything else answers 404, so the API does not reveal that the record exists. The same rule covers editing, deleting, restoring, linking, and the related records embedded in a response.

Shared records behave like Private ones here, because the per-user and per-group permissions table is not ported.

## Endpoints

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

The review changed the API in ways that would break a client written for the first version. The [case study](CASE_STUDY.md#changes-that-break-a-client-of-the-first-version) lists them.

## Rails scopes and callbacks

A scope becomes a class method. Nothing calls this one yet. It is there to show the mapping:

```python
# Rails: scope :created_by, ->(user) { where(user_id: user.id) }

@classmethod
def scope_created_by(cls, user_id: int):
    return cls.scope_active().where(cls.user_id == user_id)
```

Callbacks became SQLAlchemy events. There is one hook per entity, and it writes a column nothing reads yet.

## What is not ported

Campaigns, tasks, emails, comments, the activity timeline, the admin area, tags and custom fields are not here. Neither are Shared-record permissions, the assignment notification email, rejecting a lead, subscribing to a record, validation of account categories, or the newer social columns upstream added to contacts and leads.

Some behaviour differs from upstream:

- An administrator sees every record upstream. Here an administrator follows the same rule as everyone else.
- Upstream sets probability to 100 or 0 and adjusts campaign revenue when an opportunity is won or lost. This port does neither.
- An opportunity with no amount or no probability has a weighted amount of `null` here. Upstream gives 0.
- Upstream ships with sign-up turned off. Here anyone can register.

Logout only tells the client to drop its token. Tokens last 24 hours and there are no refresh tokens or server-side revocation. There is no rate limit on login.

I have not run this port side by side with the Rails app. I matched its behaviour by reading the upstream source, and the tests here pin down what I understood that behaviour to be.

Soft delete and restore are this port's own. Upstream deletes rows outright and has no restore.

Upstream here means Fat Free CRM at commit `6ac8d4f`. Table and column names follow its `db/schema.rb`.
