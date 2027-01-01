# Reference

Start with the [README](../README.md) to get it running. The server documents every parameter, field and status code at `/api/docs`. There's also `/api/redoc` and the raw schema at `/api/openapi.json`.

## Try it from a terminal

With the server running, this signs you up, adds a lead and converts it into a contact with an account and a deal.

```bash
API=http://localhost:8000/api/v1

TOKEN=$(curl -s $API/auth/register -H 'Content-Type: application/json' \
  -d '{"email": "sam@example.com", "password": "a-long-password"}' \
  | python -c "import sys, json; print(json.load(sys.stdin)['access_token'])")

curl -s $API/leads -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"first_name": "Ada", "last_name": "Park", "company": "Northwind"}'

curl -s $API/leads/1/convert -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"account": {"name": "Northwind"},
       "opportunity": {"name": "Annual plan", "amount": "12000", "probability": 40}}'
```

You get this back, plus the empty fields I cut here.

```json
{
  "id": 1,
  "lead_id": 1,
  "full_name": "Ada Park",
  "access": "Public",
  "account": {"id": 1, "name": "Northwind"},
  "opportunities": [
    {"id": 1, "name": "Annual plan", "stage": "prospecting", "amount": "12000.00"}
  ]
}
```

## Configuration

| Variable | Default | Purpose |
|---|---|---|
| `DATABASE_URL` | `sqlite+aiosqlite:///./crm_dev.db` | Use `postgresql+asyncpg://user:pass@host/dbname` for PostgreSQL. |
| `JWT_SECRET` | random per process | Signing key for login tokens. Must be at least 32 characters. The app refuses to start with a shorter key or a known placeholder. |
| `CORS_ORIGINS` | none | Comma-separated list of browser origins allowed to call the API. |
| `AUTO_CREATE_TABLES` | on for SQLite, off otherwise | Set to `1` or `0` to override. On PostgreSQL, use the migrations. |

The app reads these from the environment. It doesn't load a `.env` file for you, but `.env.example` lists all four if your tooling does.

The SQLite file is built from the models without Alembic, and existing tables never change. If you edit a model, delete `crm_dev.db`.

### PostgreSQL

```bash
export DATABASE_URL=postgresql+asyncpg://user:pass@localhost/crm
export JWT_SECRET=$(python -c "import secrets; print(secrets.token_urlsafe(48))")

alembic upgrade head
uvicorn main:app
```

## Who can see what

Every record is Public, Private or Shared. You can see it if it's Public, you created it or it's assigned to you. Anything else is a 404, so the API never gives away that a record exists. Editing, deleting, restoring and linking follow the same rule, and so do related records inside a response.

Tasks have no such setting. Only the person who made a task and the person it's assigned to can see it. To point a task at a record, you have to be able to see that record.

Shared works like Private here because the table of per-user and per-group permissions isn't ported.

## Endpoints

There are 44 under `/api/v1`, and `GET /health`.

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

GET    /tasks
POST   /tasks
GET    /tasks/totals
GET    /tasks/{id}
PATCH  /tasks/{id}
DELETE /tasks/{id}
PUT    /tasks/{id}/restore
PUT    /tasks/{id}/complete
PUT    /tasks/{id}/uncomplete
```

Errors always look like `{"error": "..."}`. Validation errors add an `"errors"` object with a message per field.

Lead status, lead source, opportunity stage and task category use the default lists from Fat Free CRM's `config/settings.default.yml`. An admin can change those lists there. Here they're fixed in code.

### Tasks

`GET /tasks` has three views. `pending` is what you have to do, `assigned` is what you gave to others, and `completed` is what you've done. `GET /tasks/totals` counts each view by bucket, and `?bucket=` lists one bucket.

You say when a task is due with one of eight buckets, from `overdue` and `due_asap` to `due_later`. `specific_time` also needs a `due_at`. The answer has a `current_bucket` too, because a task for today is overdue tomorrow.

Days and weeks are counted in UTC, and a week starts on Monday.

If you wrote a client for the first version, some of it will break. The [case study](CASE_STUDY.md#changes-that-break-a-client-of-the-first-version) lists what changed.

## Rails scopes and callbacks

A scope becomes a class method. Nothing calls this one yet, it's only there to show the mapping.

```python
# Rails: scope :created_by, ->(user) { where(user_id: user.id) }

@classmethod
def scope_created_by(cls, user_id: int):
    return cls.scope_active().where(cls.user_id == user_id)
```

Callbacks became SQLAlchemy events. Each entity has one hook, and it fills a column nothing reads yet.

## What is not ported

These parts of Fat Free CRM aren't here.

- Campaigns, emails and comments
- The activity timeline and the admin area
- Tags and custom fields
- Permissions for Shared records
- The email you get when a record is assigned to you
- Rejecting a lead or subscribing to a record
- Validation of account categories
- The newer social columns on contacts and leads

A few things also behave differently. Upstream means Fat Free CRM at commit `6ac8d4f`.

- Upstream admins see every record. Here they follow the same rule as everyone else.
- Delete keeps the row and you can restore it. Upstream removes the row for good.
- Upstream sets probability to 100 or 0 and adjusts campaign revenue when an opportunity is won or lost. This port does neither.
- An opportunity with no amount or no probability has a weighted amount of `null` here. Upstream gives 0.
- Upstream can list a task in two buckets at once, for example "tomorrow" and "next week" on a Sunday. Here it's always in one.
- Renaming or reopening a task keeps its due date. Upstream works the date out again, and won't reopen a task with a specific time.
- Deleting an account, contact, lead or opportunity keeps its tasks, because you can restore it. Upstream deletes them.
- Upstream ships with sign-up turned off. Here anyone can register.

Logout just tells the client to drop its token. Tokens last 24 hours, with no refresh tokens and no way to revoke one.

After 10 failed logins in five minutes from one address on one email, or 100 on any emails, login answers 429 with a `Retry-After` header. Upstream doesn't turn on Devise's lock. Here an account is never locked for everybody, so nobody can keep somebody else out.

I matched upstream by reading its source, and the tests pin down how I understood it. I haven't run the two apps side by side. Table and column names follow upstream's `db/schema.rb`.
