# Case study: reviewing my own port

I published this project as a migration showcase. Its README said "Full test suite. Zero shortcuts." When I later installed it from a fresh clone and ran the tests, 1 passed and 43 failed.

Here is what the review found, what I changed, the evidence for each change, and what is still open. The numbers came from commands run during the review. CI reproduces some of them on every push, and "Which numbers CI reproduces" below says which. The last section lists what I could not check.

I did the review and the fixes working with Claude Code. The commits carry its co-author line.

## Summary

| | Before (commit `f8fea12`) | After (`main`, pull requests #1 and #2) |
|---|---|---|
| Test suite | 43 failed, 1 passed | 142 passed |
| Number of tests | 44 | 142 |
| Line coverage of the application code | not measurable, the suite did not pass | 94% (CI fails below 90%) |
| Access rules tested with two users | no | yes |
| SQL statements per list request | 8 to 18 | 5 or 6 |
| Migrations | none, although the README named Alembic | one Alembic revision, checked by a test |
| Fresh clone runs | only with PostgreSQL set up | yes, on a local SQLite file |
| Checked on PostgreSQL | no | migration and a 39-step smoke test, in CI |
| Known advisories in installed dependencies | 27 in 4 packages on 22 December 2026 | none on 23 December 2026, rechecked weekly in CI |

## Why the suite failed

Three separate problems sat on top of each other. Fixing one only exposed the next.

1. The test fixture signed a login token for user 1, but the fixture that creates that user was never requested by any test. Every authenticated request came back 401.
2. Primary keys were declared `BigInteger`. PostgreSQL numbers those automatically. SQLite only does that for `INTEGER PRIMARY KEY`, so every insert into the entity and join tables failed with `NOT NULL constraint failed`. (`users` had a plain integer key and was not affected.)
3. Each test ran inside a transaction that was rolled back afterwards. The routes commit, and a commit ends that transaction, so rows leaked from one test into the next.

The new harness gives each test its own in-memory database, turns on foreign-key enforcement, and talks to the app through the same session-per-request pattern the app uses in production. With only that fixed, the original 44 tests gave 41 passed and 3 failed. Those three were real bugs in the application.

## How I reviewed it

I read every file against the upstream Rails models, controllers and `db/schema.rb` (upstream commit `6ac8d4f`). For each defect in the first pass I wrote a test that failed, committed the tests (`bc3ab4e`), and then fixed the code (`59a23ca`), so you can check out either step and see the count for yourself. The second-pass commit `809ce63` holds its tests and fixes together.

I also had a code-health scanner go over the original code as a second pass, separate from my own reading. The scanner is rot-canary, from the CoalMine plugin for Claude Code. It is automated and AI-driven, not an outside human reviewer. It reported 48 confirmed findings, most of them reproduced by running the code, and they matched the list I had built by hand. Its report is not in the repository.

Once the fixes were in, I ran three more scans from the same plugin over the finished code: one for work that grows with the data, one for drift between the models, the migration, upstream's schema and the first version's API, and one for code that is hard to test or has no test. "Second pass" below covers what they found. A dependency audit with `pip-audit` is under "Dependencies".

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

Every relationship was `lazy="selectin"`, so each list request eagerly loaded every related record, and those records' relationships in turn. The count did not grow with the data, so this was not the classic N+1, but each request ran far more statements than it needed.

| Request | Statements before | Statements after |
|---|---|---|
| `GET /accounts` | 17 (and the request crashed) | 5 |
| `GET /contacts` | 18 | 6 |
| `GET /leads` | 8 | 5 |
| `GET /opportunities` | 17 | 5 |

I measured the "before" column on the original code with the repaired harness, at 3 and at 12 accounts, and got the same counts both times. I used a throwaway script that counted statements the way the test does. That script is not in the repository, so you cannot rerun the "before" column from here. The "after" column is checked on every CI run: `tests/test_query_counts.py` fails if a count changes or starts to grow with the data.

These are statement counts, not response times. This document makes no claim about speed.

All relationships are now `lazy="raise"` and loaded explicitly, so a forgotten load raises an error instead of running a hidden query.

### Setup and structure

- **No migrations existed.** The README named Alembic and `requirements.txt` installed it, but the only way to get a schema was `create_all` at startup. There is now an initial revision, and `tests/test_migrations.py` upgrades an empty database, runs `alembic check` to confirm the models and migrations agree, and downgrades again.
- **A fresh clone needed PostgreSQL.** With `DATABASE_URL` unset the app now uses a local SQLite file and logs a warning.
- **Four routers repeated the same logic.** The visibility rule, loaders, linking and vCard helpers now live in `routers/common.py`.
- **Errors had three shapes.** Every error is now `{"error": ...}`, with `"errors"` added for field messages.
- **passlib** has had no release since 2020, and its version check fails against bcrypt 4.1 and later. The code now calls bcrypt directly. I checked that a hash written by passlib still verifies.
- **Unused packages.** `pydantic-settings` was installed and never imported, and `passlib` became unused once the code called bcrypt directly. Both are gone from `requirements.txt`, and test tools moved to `requirements-dev.txt`.
- **Apple Silicon install.** SQLAlchemy 2.0 only installs `greenlet` automatically on some CPU types, and its list leaves out `arm64`. The async engine cannot start without it. `requirements.txt` now asks for `sqlalchemy[asyncio]`. I confirmed the gap by reading SQLAlchemy's package metadata. I do not have a Mac to reproduce the failure on.

### Second pass

The three later scans found problems my first review missed.

- **Password hashing blocked the server.** Login and registration ran bcrypt on the event loop. bcrypt is slow on purpose, so every other request waited while one password was hashed, and neither endpoint needs a token. Both now hash in a worker thread. The tests hold the hash function open and check that `/health` still answers.
- **The status, source and stage lists were not upstream's.** The code said it used Fat Free CRM's defaults, but the lists were different. Lead status offered `assigned`, `in_process`, `recycled` and `dead`, where upstream has `contacted` and `rejected`, and the lead source and opportunity stage lists were different too. A lead that Fat Free CRM calls "contacted" could not be stored. The lists now match `config/settings.default.yml` at upstream commit `6ac8d4f`, and a test pins them. I found this one by accident, when a new test used an upstream value and the API refused it.
- **The search term had no upper bound.** `q` is now capped at 100 characters. Each word in it becomes another `LIKE` pattern.
- **Whole routes had no test.** Updating a lead, most list filters, logout, the stage list and records marked Shared were never exercised. `tests/test_coverage_gaps.py` adds 13 tests for them. All 13 passed the first time, so these paths worked but nothing guarded them.

What the scans found that I have not fixed is listed at the end.

### After a fact-check of these docs

A later check of the docs and comments against upstream's source found two places where the port claimed upstream's behaviour and did something else. Both are fixed, and the tests that had pinned the wrong behaviour now pin upstream's.

- **The weighted amount ignored the discount.** Upstream computes (amount - discount) × probability ÷ 100. A deal of 1,000 with a 100 discount at 20% was reported as 200 and is now 180. The dashboard's weighted total uses the same formula.
- **The dashboard listed too much.** Upstream shows open deals that are assigned to you, or that you created and nobody is assigned to. The port also listed deals you had handed to someone else, and deals with no stage.

## Changes that break a client of the first version

Some fixes change what the API accepts or returns.

- Errors are `{"error": ...}` where most were `{"detail": ...}`.
- In a PATCH, `null` now clears a field. It used to mean "leave it alone". Sending `null` for a required field is a 422.
- `GET /opportunities/settings/stages` needs a token.
- The dashboard no longer returns `won_this_month` and `lost_this_month`, which were always empty. Its `pipeline` list stops at 50 rows, and it leaves out deals you created but assigned to someone else, and deals with no stage.
- `weighted_amount` and the dashboard's `total_weighted_value` subtract the discount first.
- Opportunity amounts inside a contact response are strings such as `"1000.00"`, like every other money field. They were JSON numbers.
- Restoring a record that is not deleted returns 404. It used to return the record.
- Linking a contact to an account moves it out of any other account.
- Lead status, lead source and opportunity stage accept upstream's values only. The `stage` filter accepts `won`, `lost` or `pipeline`.
- Validation is stricter: password length, money with at most 2 decimals, coordinates in range, known ids for assigned users and linked records.
- CORS allows no origins until `CORS_ORIGINS` is set.
- Tokens signed with the old default key are refused, and a `JWT_SECRET` under 32 characters stops the app from starting.

## Evidence

### The commit ladder

Check out a commit, install its requirements and run `pytest tests/ -q`.

| Commit | What it adds | Result |
|---|---|---|
| `f8fea12` | the first version | 43 failed, 1 passed |
| `987ad2e` | working test harness | 3 failed, 41 passed |
| `bc3ab4e` | 75 new tests, no fixes yet | 63 failed, 56 passed |
| `59a23ca` | the fixes | 119 passed |
| `47fa2b2` | migrations and their tests | 121 passed |
| `e271f3a` | CI, smoke test, requirements cleanup | 121 passed |
| `809ce63` | second-pass fixes and 21 more tests | 142 passed |

These are local runs: Python 3.12 on Windows 11, the original dependency versions (releases from 2023 and 2024), SQLite. No CI existed for the early commits, so the only way to check a row is to repeat it. CI first ran on `8b3850d`, on Linux with Python 3.11 and 3.12: 142 passed on each.

### Other checks

I ran these by hand during the review, except where the line says CI.

- **Clean install.** I built a new virtual environment from `requirements-dev.txt` alone and ran the suite in it at `e271f3a`: 121 passed. The same environment gives 142 passed once the second-pass commits are in.
- **Coverage.** The suite runs 94% of the application's lines (1,794 statements, 112 not run), and 95% or more of every router. Most of the lines it misses are model scope methods that nothing calls. I measured this with coverage.py and its greenlet setting turned on. Without that setting it reports 82%, because it loses track of lines that run after SQLAlchemy switches greenlets. Those figures are from a local run. CI now measures coverage on every run with the settings in `.coveragerc`, prints the table in its log and fails below 90%.
- **Live server.** I started the app with uvicorn and no configuration, then registered, created an account and a lead, converted the lead, and read the dashboard and a vCard over HTTP.
- **Smoke script.** `scripts/smoke_test.py` makes 39 checks through the API after `alembic upgrade head`. It passes on SQLite, twice in a row against the same database.
- **Migrations.** Upgrade, `alembic check` and downgrade run clean on SQLite locally.
- **PostgreSQL, in CI.** On commit `8b3850d` the CI job applied the migration to PostgreSQL 16, `alembic check` reported no difference from the models, the smoke script passed all 39 checks over `postgresql+asyncpg`, and the downgrade ran. It passed on its first run. That was the first time this code met PostgreSQL.
- **Static checks.** pyflakes reports nothing unexpected in the application code.

### Dependencies

The first version pinned its dependencies to releases from 2023 and 2024. `pip-audit` on what those pins installed reported 27 distinct advisories in 4 packages (run on 22 December 2026):

| Package | Installed | Advisories | Fixed in |
|---|---|---|---|
| PyJWT | 2.8.0 | 15 | 2.15.0 |
| Starlette (via FastAPI 0.111.0) | 0.37.2 | 7 | 1.3.1 |
| orjson (via FastAPI 0.111.0) | 3.13.0 | 4 | no fixed release listed |
| pytest | 8.2.0 | 1 | 9.0.3 |

Starlette and orjson were not pinned in `requirements.txt`. FastAPI installed them, and they carried 11 of the 27 advisories. I did not work out which of the 27 the application could actually reach. The audit output is not in the repository, and advisory databases change, so a rerun against the old pins may give a different count.

I kept the upgrade out of the bug-fix branch. Moving FastAPI across 57 minor releases and Starlette across a major version deserved its own review, so it went in as pull request #2, after the fixes were merged.

| Package | Before | After |
|---|---|---|
| FastAPI | 0.111.0 | 0.168.4 |
| Starlette (installed by FastAPI) | 0.37.2 | 1.11.2 |
| Uvicorn | 0.29.0 | 0.58.0 |
| SQLAlchemy | 2.0.30 | 2.1.10 |
| asyncpg | 0.29.0 | 0.32.0 |
| aiosqlite | 0.20.0 | 0.22.1 |
| Alembic | 1.13.1 | 1.20.1 |
| Pydantic | 2.7.1 | 2.14.4 |
| email-validator | 2.1.1 | 2.4.0 |
| PyJWT | 2.8.0 | 2.15.1 |
| bcrypt | 4.1.3 | 5.1.0 |
| pytest | 8.2.0 | 9.2.0 |
| pytest-asyncio | 0.23.6 | 1.5.0 |
| httpx | 0.27.0 | 0.29.0 |

The application code did not change for the upgrade. The only edits besides the version numbers are one line of pytest configuration and a filter on one test that signs a token with a deliberately short key, which newer PyJWT warns about.

What I checked, in a new virtual environment built from `requirements-dev.txt` alone:

- The suite: 142 passed, with no warnings. `pytest.ini` now turns deprecation warnings into errors, so every CI run checks that too.
- Migrations up, `alembic check`, the 39 smoke checks and the downgrade, on SQLite.
- A live uvicorn server: health, API docs, register, create and list over HTTP.
- `pip-audit` on every installed package (35 on Windows): no known vulnerabilities (run on 23 December 2026). FastAPI no longer installs orjson.

CI repeats the suite on Python 3.11 and 3.12 and the PostgreSQL job against the new versions on every pull request, so the asyncpg and SQLAlchemy upgrades are exercised on PostgreSQL there and not on my machine.

An audit is a snapshot, and new advisories will be published against these versions too. The `Dependency audit` workflow (`.github/workflows/audit.yml`) reruns `pip-audit` every Monday and whenever a requirements file changes. It is separate from the test workflow, so a new advisory shows up there and not as a failed test run.

### Which numbers CI reproduces

On every pull request and every push to `main`:

- 142 tests passing, on Python 3.11 and 3.12, with deprecation warnings as errors.
- Line coverage of the application code, with a 90% floor.
- The "after" statement counts per request.
- The migration, `alembic check`, the 39 smoke checks and the downgrade on PostgreSQL 16.
- The dependency audit, also weekly.

Not reproduced by CI, and not backed by a file in the repository:

- The test counts for commits before `8b3850d`. You can repeat them by checking out the commit.
- The "before" statement counts.
- The 27 advisories at the old pins.
- The scanner findings, including the count of 48 and the 400-row response test.
- The clean install, the live uvicorn check, pyflakes and everything else run on my Windows machine.

## What is not done or not verified

- **PostgreSQL beyond the smoke test.** The machine I worked on has neither PostgreSQL nor Docker, so PostgreSQL runs only in CI, and only the migration and the 39 smoke checks run there. Two things the scans flagged are still open. Foreign-key columns are `INTEGER` while the keys they point at are `BIGINT`, which mirrors upstream's schema and works in the smoke test, but an id above 2,147,483,647 is untested. And values that overflow a column may fail differently than on SQLite.
- **The pytest suite itself only runs on SQLite.** Its fixtures insert users with fixed ids, which would collide with PostgreSQL sequences. The smoke script is the PostgreSQL check.
- **Platforms.** Run on Windows locally and on Linux in CI. Not run on macOS.
- **Parity with Rails.** I matched behaviour by reading the Rails source. I did not run Fat Free CRM next to this port and compare responses, so there is no differential test.
- **Response headers under a real server.** The vCard filename is sanitized and tested through the ASGI test client. I did not test how uvicorn treats a CR or LF in that header.
- **Speed.** This document makes no speed claim, and nothing was timed against the Rails app.
- **Shared access** behaves like Private, because the permissions table is not ported.
- **Sessions.** Tokens last 24 hours. Logout does not revoke them, there are no refresh tokens, and login has no rate limit.
- **Not ported:** campaigns, tasks, emails, comments, the activity timeline, the admin area, tags, custom fields, the assignment notification email, rejecting a lead, subscribing to a record, validation of account categories, six newer social columns on contacts and leads, and the `role` column on the contact-opportunity link.
- **Behaviour that differs from upstream.** Delete is a soft delete here and restore exists; upstream deletes the row and has no restore. An administrator sees every record upstream and gets no special treatment here. Upstream sets probability to 100 or 0 and adjusts campaign revenue when an opportunity is won or lost; this port does neither. An opportunity with no amount or no probability has a weighted amount of `null` here and 0 upstream. Upstream ships with sign-up turned off; here anyone can register.

### Found by the scans and left as they are

None of these is fixed. Several need a schema change or a design decision, and I did not want to make those inside a bug-fix branch.

- **Embedded lists are unbounded.** An account response carries all of its contacts and opportunities. In a test with 400 of each, `GET /accounts?per_page=1` returned all 800 in one 57 KB response. `per_page` limits accounts, not what each account embeds. Update and delete load the same lists before they do their work.
- **No index serves the name sorts or most filters.** Accounts sort by name, contacts and leads by last and first name, and opportunities by id. Lists filter on `deleted_at`, `access`, `status` and `stage`. No index leads with a name column or with any of those filter columns. Text search is `LIKE '%term%'`, which no ordinary index can serve. Adding indexes means a second migration.
- **Every list request counts the whole filtered set** to report `total`, and `page` has no upper limit.
- **Counters are recounted on every link change,** so the cost grows with the number of links on that account.
- **The migration sets no database defaults** for required columns such as `access` and `rating`. The application supplies them. An insert made outside the application would fail on PostgreSQL. Upstream's schema has those defaults.
- **`users` is a small stand-in for Devise's table,** not a port of it: 10 columns, no username, no sign-in tracking, no password reset. Its key is a 32-bit integer where the other tables use 64-bit.
- **Join tables are stricter than upstream.** Each pair is unique here. Upstream's index on each pair is not unique, so duplicate pairs in imported data would not load.
- **Unique indexes on contacts, leads and opportunities are missing.** Upstream has one per table on owner, name and `deleted_at`. Only the accounts one is ported.
- **Lists that an administrator can edit upstream are fixed in code,** as are the pool size and the token lifetime.
- **Configuration is read when a module is imported.** The database URL, the signing key and the CORS origins cannot be changed afterwards, which is why the migration test runs Alembic in a child process.
- **Lead conversion is one 125-line route handler.** It can only be tested through HTTP.
- **`subscribed_users` is written on every insert and read by nothing.** `get_admin_user` and all but one of the model scope methods have no caller.
- **The migration test does not compare database defaults,** the one part of the migration I edited by hand.
