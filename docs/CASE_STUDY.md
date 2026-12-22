# Case study: reviewing my own port

I published this project as a migration showcase. Its README said "Full test suite. Zero shortcuts." When I later installed it from a fresh clone and ran the tests, 1 passed and 43 failed.

Here is what the review found, what I changed, the evidence for each change, and what is still open. Every number came from a command I ran, and the last section lists what I could not check.

I did the review and the fixes working with Claude Code. The commits carry its co-author line.

## Summary

| | Before (`main`, commit `f8fea12`) | After (branch `portfolio-hardening`) |
|---|---|---|
| Test suite | 43 failed, 1 passed | 121 passed |
| Number of tests | 44 | 121 |
| Access rules tested with two users | no | yes |
| SQL statements per list request | 8 to 18 | 5 or 6 |
| Migrations | none, although the README named Alembic | one Alembic revision, checked by a test |
| Fresh clone runs | only with PostgreSQL set up | yes, on a local SQLite file |
| Known advisories in pinned dependencies | 27 in 4 packages | unchanged, see "Dependencies" |

## Why the suite failed

Three separate problems sat on top of each other. Fixing one only exposed the next.

1. The test fixture signed a login token for user 1, but nothing created that user. Every authenticated request came back 401.
2. Primary keys were declared `BigInteger`. PostgreSQL numbers those automatically. SQLite only does that for `INTEGER PRIMARY KEY`, so every insert in the SQLite test database failed with `NOT NULL constraint failed`.
3. Each test ran inside a transaction that was rolled back afterwards. The routes commit, and a commit ends that transaction, so rows leaked from one test into the next.

The new harness gives each test its own in-memory database, turns on foreign-key enforcement, and talks to the app through the same session-per-request pattern the app uses in production. With only that fixed, the original 44 tests gave 41 passed and 3 failed. Those three were real bugs in the application.

## How I reviewed it

I read every file against the upstream Rails models, controllers and `db/schema.rb` (upstream commit `6ac8d4f`). For each defect I wrote a test that failed, committed the tests, and then fixed the code. The branch keeps that order, so you can check out any step and see the count for yourself.

I also ran an independent automated code-health scan (CoalMine's rot-canary) over the original code. It confirmed 48 findings, most of them by running the code, and they matched the list I had built by hand.

## What was wrong and what changed

### Access control

These are the ones I would least want a client to find.

- **Restore ignored ownership.** `PUT /contacts/{id}/restore` looked the record up by id alone. Any logged-in user could restore another user's Private record and read it in the response. Restore now applies the same rule as a normal read.
- **Linked ids were never checked.** `account_id`, `contact_id` and `lead_id` on create, update, link and convert were accepted as given. A user could attach their own contact to someone else's Private account and read that account's name back. Every linked record must now be visible to the caller.
- **Embedded records leaked.** An account response lists its contacts and opportunities. That list was not filtered, so Private and soft-deleted records showed up inside a Public parent. Embedded records now follow the same rule.
- **Unlinking had no check at all.** `DELETE /accounts/{id}/contacts/{contact_id}` worked on any account.
- **The token signing key had a public default.** With `JWT_SECRET` unset, the app signed tokens with the string `CHANGE_ME_IN_PRODUCTION`, so anyone who read the source could forge a login. An unset key now means a random key per process. A short or placeholder key stops the app from starting.
- **Registration accepted an empty password.** Passwords now need 8 characters and may not exceed bcrypt's 72-byte limit.
- **CORS allowed every origin with credentials.** Origins now come from `CORS_ORIGINS` and default to none.

Tests: `tests/test_authorization.py` and `tests/test_auth.py`.

### Requests that returned a 500

- Creating a contact with a business address. The code imported a module that did not exist.
- Reading any account that had an opportunity with a close date. The schema typed the date as text.
- `GET /contacts/{id}/opportunities`, which hit a recursion error serializing raw ORM objects.
- Moving a contact or opportunity back to an account it had belonged to before.
- Changing a contact's account after it had been linked to two accounts.
- vCard export for a name outside Latin-1, such as "Łukasz". vCard values were also not escaped.
- Assigning a record to a user id that does not exist, or linking an unknown account or contact.
- Values longer than their column, such as a website that grew past the limit once `https://` was added.

Each of these now returns a 4xx with a message, or works. The contact and lead email columns went from 64 to 254 characters to match upstream.

### Wrong results

- The `state` and `stage` filters replaced the whole query, which silently dropped the text search. Filters now combine.
- PATCH ignored `null`, so no field could ever be cleared.
- A discount was only compared with the amount if both arrived in the same request.
- Unlinking a contact from an account never deleted the link, because the delete was an un-awaited coroutine, but it still lowered the counter.
- `contacts_count` and `opportunities_count` drifted on delete, restore and convert. They are now recounted from the join tables instead of nudged up and down.
- Searching for `%` matched every row.
- `comment_body` on a lead was accepted and thrown away. Comments are not ported, so the API now refuses the field instead of pretending.

Tests: `tests/test_regressions.py`, one test per defect.

### Queries

Every list endpoint triggered lazy loads. The count did not grow with the data, so this was not the classic N+1, but each request ran far more statements than it needed.

| Request | Statements before | Statements after |
|---|---|---|
| `GET /accounts` | 17 (and the request crashed) | 5 |
| `GET /contacts` | 18 | 6 |
| `GET /leads` | 8 | 5 |
| `GET /opportunities` | 17 | 5 |

I measured the "before" column on the original code with the repaired harness, at 3 and at 12 accounts, and got the same counts both times. `tests/test_query_counts.py` now fails if a count changes or starts to grow with the data.

These are statement counts. I have not measured response times and make no claim about speed.

All relationships are now `lazy="raise"` and loaded explicitly, so a forgotten load raises an error instead of running a hidden query.

### Setup and structure

- **No migrations existed.** The README named Alembic and `requirements.txt` installed it, but the only way to get a schema was `create_all` at startup. There is now an initial revision, and `tests/test_migrations.py` upgrades an empty database, runs `alembic check` to confirm the models and migrations agree, and downgrades again.
- **A fresh clone needed PostgreSQL.** With `DATABASE_URL` unset the app now uses a local SQLite file and logs a warning.
- **Four routers repeated the same logic.** The visibility rule, loaders, linking and vCard helpers now live in `routers/common.py`.
- **Errors had three shapes.** Every error is now `{"error": ...}`, with `"errors"` added for field messages.
- **passlib** has had no release since 2020, and its version check fails against bcrypt 4.1 and later. The code now calls bcrypt directly. I checked that a hash written by passlib still verifies.
- **Unused packages.** `passlib` and `pydantic-settings` were installed and never imported. Both are gone from `requirements.txt`, and test tools moved to `requirements-dev.txt`.
- **Apple Silicon install.** SQLAlchemy 2.0 only installs `greenlet` automatically on some CPU types, and its list leaves out `arm64`. The async engine cannot start without it. `requirements.txt` now asks for `sqlalchemy[asyncio]`. I confirmed the gap by reading SQLAlchemy's package metadata. I do not have a Mac to reproduce the failure on.

## Evidence

### The commit ladder

Check out a commit, install its requirements and run `pytest tests/ -q`.

| Commit | What it adds | Result |
|---|---|---|
| `f8fea12` (`main`) | the first version | 43 failed, 1 passed |
| `987ad2e` | working test harness | 3 failed, 41 passed |
| `bc3ab4e` | 75 new tests, no fixes yet | 63 failed, 56 passed |
| `59a23ca` | the fixes | 119 passed |
| `47fa2b2` | migrations and their tests | 121 passed |
| branch head | CI, smoke test, requirements cleanup, docs | 121 passed |

All runs: Python 3.12 on Windows 11, pinned dependencies, SQLite.

### Other checks

- **Clean install.** I built a new virtual environment from `requirements-dev.txt` alone and ran the suite in it: 121 passed.
- **Live server.** I started the app with uvicorn and no configuration, then registered, created an account and a lead, converted the lead, and read the dashboard and a vCard over HTTP.
- **Smoke script.** `scripts/smoke_test.py` makes 39 checks through the API after `alembic upgrade head`. It passes on SQLite, twice in a row against the same database.
- **Migrations.** Upgrade, `alembic check` and downgrade run clean on SQLite. For PostgreSQL I rendered the migration to SQL offline and read it (`BIGSERIAL` keys, `TIMESTAMP WITH TIME ZONE` columns).
- **Static checks.** pyflakes reports nothing unexpected in the application code.

### Dependencies

`pip-audit` on the pinned versions reports 27 distinct advisories in 4 packages (run on 22 December 2026):

| Package | Pinned | Advisories | Fixed in |
|---|---|---|---|
| PyJWT | 2.8.0 | 15 | 2.15.0 |
| Starlette (via FastAPI 0.111.0) | 0.37.2 | 7 | 1.3.1 |
| orjson (via FastAPI 0.111.0) | 3.13.0 | 4 | no fixed release listed |
| pytest | 8.2.0 | 1 | 9.0.3 |

I have not worked out which of these this application can actually reach.

I also installed the current release of every dependency into a separate environment (FastAPI 0.168, Starlette 1.11, SQLAlchemy 2.1, Pydantic 2.14, PyJWT 2.15 and the rest). The same 121 tests pass there without code changes, and `pip-audit` reports no known vulnerabilities for that set. FastAPI no longer pulls in orjson.

The upgrade is not applied on this branch. Moving FastAPI across 57 minor releases and Starlette across a major version is a decision of its own, and I want it reviewed separately from the bug fixes.

## What is not done or not verified

- **PostgreSQL.** Nothing here has run against a PostgreSQL server. The machine I worked on has neither PostgreSQL nor Docker. The CI workflow (`.github/workflows/ci.yml`) applies the migrations to PostgreSQL 16, runs `alembic check`, runs the smoke script and rolls back. That job had not run when I wrote this. The scan flagged two things that only PostgreSQL can settle. Foreign-key columns are `INTEGER` while the keys they point at are `BIGINT`, which mirrors upstream's schema but has not been exercised here. And values that overflow a column may fail differently than on SQLite.
- **The pytest suite itself only runs on SQLite.** Its fixtures insert users with fixed ids, which would collide with PostgreSQL sequences. The smoke script is the PostgreSQL check.
- **Python 3.11.** The CI matrix includes it. I only ran 3.12 locally.
- **Dependency upgrade.** Tested, not applied. See above.
- **Parity with Rails.** I matched behaviour by reading the Rails source. I did not run Fat Free CRM next to this port and compare responses, so there is no differential test.
- **Response headers under a real server.** The vCard filename is sanitized and tested through the ASGI test client. I did not test how uvicorn treats a CR or LF in that header.
- **Speed.** Not measured.
- **Shared access** behaves like Private, because the permissions table is not ported.
- **Sessions.** Tokens last 24 hours. Logout does not revoke them, there are no refresh tokens, and login has no rate limit.
- **Not ported:** campaigns, tasks, emails, comments, the activity timeline, the admin area, tags, custom fields, the stage-change email, six newer social columns on contacts and leads, and the `role` column on the contact-opportunity link.
- **No licence file.** The repository does not yet say how others may use it.
