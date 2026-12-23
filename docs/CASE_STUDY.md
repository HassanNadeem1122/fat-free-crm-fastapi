# Case study: reviewing my own port

I published this project as a migration showcase. Its README said "Full test suite. Zero shortcuts." Later I installed it from a fresh clone and ran the tests. 43 failed and 1 passed.

This is what I found, what I changed, how I checked it and what's still open. I did the review and the fixes with Claude Code, and the commits say so.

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

Three problems were stacked, so fixing one only showed the next.

1. The tests signed a login token for user 1, but no test asked for the fixture that creates that user. Every logged-in request got a 401.
2. Primary keys were `BigInteger`. PostgreSQL numbers those for you. SQLite only does it for `INTEGER PRIMARY KEY`, so inserts into the entity and join tables failed with `NOT NULL constraint failed`. The `users` table had a plain integer key and was fine.
3. Each test ran in a transaction that got rolled back at the end. The routes commit, which ends that transaction, so rows leaked into the next test.

Now each test gets its own in-memory database with foreign keys on, and talks to the app the way production does. With only that fixed, the original 44 tests gave 41 passed and 3 failed. Those 3 were real bugs in the app.

## How I reviewed it

I read every file against Fat Free CRM's models, controllers and `db/schema.rb` at commit `6ac8d4f`. In the first pass I wrote a failing test for each defect and committed those as `bc3ab4e`, then fixed the code in `59a23ca`. You can check out either one and count. The second pass has its tests and fixes together in `809ce63`.

I also ran a scanner over the original code. It's called rot-canary and comes with the CoalMine plugin for Claude Code, so it's an AI tool and not an outside reviewer. It confirmed 48 findings, mostly by running the code, and they matched the list I already had. The report isn't in the repo.

After the fixes I ran three more scans from the same plugin. They looked for work that grows with the data, for drift from upstream and from the first version's API, and for code with no tests. That's the second pass below.

## What was wrong and what changed

### Access control

These are the ones I'd least want a client to find.

- Restore only looked at the id. Any logged-in user could restore someone else's Private record and read it. It now follows the same rule as a normal read.
- `account_id`, `contact_id` and `lead_id` were never checked. You could attach your contact to someone else's Private account and read the account's name back. You now have to be able to see any record you link to.
- An account response lists its contacts and opportunities, and that list wasn't filtered. Private and deleted records showed up inside a Public account. They don't any more.
- `DELETE /accounts/{id}/contacts/{contact_id}` worked on any account.
- With `JWT_SECRET` unset, tokens were signed with `CHANGE_ME_IN_PRODUCTION`. Anyone who read the source could forge a login. Now an unset key means a random one per process, and a short or placeholder key stops the app from starting.
- You could register with an empty password. The minimum is now 8 characters, and the maximum is bcrypt's 72 bytes.
- CORS allowed every origin with credentials. Origins now come from `CORS_ORIGINS`, and there are none by default.

The tests are in `tests/test_authorization.py` and `tests/test_auth.py`.

### Requests that returned a 500

- Creating a contact with a business address, because the code imported a module that didn't exist.
- Reading an account that had an opportunity with a close date. The schema had the date as text.
- `GET /contacts/{id}/opportunities`, which hit a recursion error on raw ORM objects.
- Moving a contact or opportunity back to an account it used to belong to.
- Changing a contact's account after it had been linked to two.
- Exporting a vCard for a name like "Łukasz". The values weren't escaped either.
- Assigning a record to a user who doesn't exist, or linking an unknown account or contact.
- Values too long for their column, like a website that went over the limit once `https://` was added.

They all work now or return a 4xx with a message. I also widened the contact and lead email columns from 64 to 254 characters to match upstream.

### Wrong results

- The `state` and `stage` filters threw away the text search. They now combine.
- PATCH ignored `null`, so you could never clear a field.
- A discount was only checked against the amount if you sent both together.
- Unlinking a contact never deleted the link because the delete wasn't awaited. The counter still went down.
- `contacts_count` and `opportunities_count` drifted after deletes, restores and conversions. They're now recounted from the join tables.
- Searching for `%` matched every row.
- `comment_body` on a lead was accepted and thrown away. Comments aren't ported, so the API now refuses it.

`tests/test_regressions.py` has a test for each.

### Queries

Every relationship was `lazy="selectin"`, so each list loaded every related record and then their relations too. The count didn't grow with the data, so it wasn't the usual N+1, but it was far more than needed.

| Request | Statements before | Statements after |
|---|---|---|
| `GET /accounts` | 17 (and the request crashed) | 5 |
| `GET /contacts` | 18 | 6 |
| `GET /leads` | 8 | 5 |
| `GET /opportunities` | 17 | 5 |

I measured the old numbers on the original code with the repaired tests, once with 3 accounts and once with 12, and got the same counts. That script was a throwaway and isn't in the repo. CI checks the new numbers through `tests/test_query_counts.py`.

These are statement counts. I'm not claiming anything about speed.

Relationships are now `lazy="raise"` and loaded on purpose. If you forget one you get an error.

### Setup and structure

- The README mentioned Alembic but there were no migrations. There's one now, and a test upgrades an empty database, runs `alembic check` and downgrades again.
- A fresh clone needed PostgreSQL. It now falls back to a local SQLite file and logs a warning.
- Four routers repeated the same logic. It lives in `routers/common.py` now.
- Errors came in three shapes. They're all `{"error": ...}` now, and validation adds `"errors"`.
- passlib hasn't had a release since 2020 and its version check fails on bcrypt 4.1 and later. The code calls bcrypt directly. I checked that an old passlib hash still works.
- `pydantic-settings` was installed and never used, so it's gone. passlib went too once nothing needed it. Test tools moved to `requirements-dev.txt`.
- SQLAlchemy 2.0 doesn't install `greenlet` on Apple Silicon, and the async engine needs it. `requirements.txt` now asks for `sqlalchemy[asyncio]`. I found this in the package metadata and don't have a Mac to test it on.

### Second pass

The later scans found things I'd missed.

- Login and registration ran bcrypt on the event loop. It's slow on purpose, so every other request waited, and neither route needs a token. Both now hash in a worker thread. The tests hold the hash open and check that `/health` still answers.
- The lead status, lead source and opportunity stage lists weren't upstream's, even though a comment said they were. Lead status had `assigned`, `in_process`, `recycled` and `dead` where upstream has `contacted` and `rejected`. You couldn't store a lead that Fat Free CRM calls "contacted". The lists now match `config/settings.default.yml` and a test pins them. I found this by accident when a new test used an upstream value and the API refused it.
- `q` had no length limit, and each word in it adds another `LIKE` pattern. It's now capped at 100 characters.
- Updating a lead, most list filters, logout, the stage list and Shared records had no tests. `tests/test_coverage_gaps.py` adds 13. They all passed the first time, so the code worked but nothing was guarding it.

### After a fact-check of these docs

Checking these docs against upstream's source turned up two places where the port said it matched and didn't. The tests had the wrong behaviour too. Both are fixed.

- The weighted amount ignored the discount. Upstream uses (amount - discount) × probability ÷ 100. A deal of 1,000 with a 100 discount at 20% came out as 200 and is now 180. The dashboard total uses the same formula.
- The dashboard listed too much. Upstream shows open deals assigned to you, or created by you and assigned to nobody. The port also listed deals you'd handed to someone else and deals with no stage.

## Changes that break a client of the first version

- Errors are `{"error": ...}`. Most used to be `{"detail": ...}`.
- `null` in a PATCH now clears the field. It used to do nothing. On a required field it's a 422.
- `GET /opportunities/settings/stages` needs a token.
- The dashboard dropped `won_this_month` and `lost_this_month`, which were always empty. `pipeline` stops at 50 rows. It leaves out deals you created and assigned to someone else, and deals with no stage.
- `weighted_amount` and `total_weighted_value` subtract the discount.
- Opportunity amounts inside a contact are strings like `"1000.00"`, the same as every other money field. They were numbers.
- Restoring a record that isn't deleted is a 404. It used to return the record.
- Linking a contact to an account moves it out of any other account.
- Lead status, lead source and opportunity stage only take upstream's values. The `stage` filter takes `won`, `lost` or `pipeline`.
- Validation is stricter on password length, money with more than 2 decimals, coordinates, and ids for assigned users and linked records.
- CORS allows no origins until you set `CORS_ORIGINS`.
- Tokens signed with the old default key stop working. A `JWT_SECRET` under 32 characters stops the app from starting.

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

I ran these on my machine with Python 3.12 on Windows 11, SQLite and the original dependency versions. There was no CI yet, so the only way to check a row is to run it again. CI first ran on `8b3850d`, on Linux with Python 3.11 and 3.12, and got 142 passed on both.

### Other checks

I ran these by hand unless it says CI.

- In a new virtual environment with only `requirements-dev.txt`, `e271f3a` gave 121 passed. With the second pass in, it gives 142.
- Coverage is 94%, which is 1,794 statements with 112 not run. Every router is at 95% or more. Most of what's missed is model scope methods that nothing calls. coverage.py says 82% unless you turn on its greenlet setting, because it loses track when SQLAlchemy switches greenlets. CI now measures this on every run and fails below 90%.
- I started a real server with no settings, signed up, made an account and a lead, converted the lead and read the dashboard and a vCard over HTTP.
- `scripts/smoke_test.py` makes 39 checks after `alembic upgrade head`. It passes on SQLite, and passes again on the same database.
- The migration goes up, matches the models and comes back down on SQLite.
- In CI on `8b3850d`, the migration and all 39 smoke checks passed on PostgreSQL 16. That was the first time this code had touched PostgreSQL.
- pyflakes found nothing unexpected.

### Dependencies

The first version used releases from 2023 and 2024. On 22 December 2026 `pip-audit` found 27 advisories in 4 of the packages it installed.

| Package | Installed | Advisories | Fixed in |
|---|---|---|---|
| PyJWT | 2.8.0 | 15 | 2.15.0 |
| Starlette (via FastAPI 0.111.0) | 0.37.2 | 7 | 1.3.1 |
| orjson (via FastAPI 0.111.0) | 3.13.0 | 4 | no fixed release listed |
| pytest | 8.2.0 | 1 | 9.0.3 |

FastAPI brought in Starlette and orjson, which weren't pinned, and those two had 11 of the 27. I didn't work out which ones the app could actually hit. The audit output isn't in the repo, and a rerun may give a different number because the databases change.

I kept the upgrade out of the bug fixes. FastAPI moved 57 minor releases and Starlette crossed a major version, so it got its own pull request, #2.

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

The app code didn't change. Besides the versions I added one line of pytest config, and a filter on one test that signs a token with a short key on purpose.

I checked it in a new virtual environment with only `requirements-dev.txt`.

- 142 passed with no warnings. Deprecation warnings now count as errors in CI.
- The migration and the 39 smoke checks passed on SQLite.
- A live server handled health, docs, sign-up, create and list.
- On 23 December 2026 `pip-audit` found nothing in the 35 packages installed on Windows. orjson is gone because FastAPI doesn't need it now.

An audit only covers the day you run it, so `.github/workflows/audit.yml` runs it again every Monday and whenever a requirements file changes. It's separate from the tests, so a new advisory doesn't look like a broken build.

### Which numbers CI reproduces

These run on every pull request and every push to `main`.

- 142 tests on Python 3.11 and 3.12, with deprecation warnings as errors
- Coverage, with a 90% floor
- The new statement counts
- The migration and the 39 smoke checks on PostgreSQL 16

The dependency audit runs weekly and when the requirements change.

CI doesn't cover these, and there's no file for them in the repo.

- Test counts for commits before `8b3850d`, though you can check them out and run them
- The old statement counts
- The 27 advisories
- What the scanners found, including the count of 48 and the test with 400 rows
- The clean install, the live server, pyflakes and anything else I ran on Windows

## What is not done or not verified

- PostgreSQL only runs in CI, and only for the migration and the smoke checks. I don't have it or Docker on my machine. Foreign keys are `INTEGER` and point at `BIGINT` ids, which is how upstream does it. It works in the smoke test, but ids above 2,147,483,647 are untested. Values too long for a column may also fail differently than on SQLite.
- The pytest suite only runs on SQLite. Its fixtures use fixed user ids that would clash with PostgreSQL sequences.
- I've run it on Windows and Linux. I haven't tried macOS.
- I matched Rails by reading the code. I never ran the two apps side by side.
- vCard filenames are cleaned up and tested, but I didn't check how uvicorn treats a line break in that header.
- I haven't timed anything against the Rails app.
- Shared works like Private because the permissions table isn't ported.
- Tokens last 24 hours. Logout doesn't revoke them, there are no refresh tokens and login has no rate limit.
- [The reference](REFERENCE.md#what-is-not-ported) lists what isn't ported and what behaves differently. The `role` column on the contact-opportunity link isn't ported either.

### Found by the scans and left as they are

I haven't fixed any of these. Several need a schema change or a design decision, which didn't belong with bug fixes.

- An account comes back with all of its contacts and opportunities. With 400 of each, `GET /accounts?per_page=1` returned all 800 in one 57 KB response. Update and delete load the same lists first.
- Accounts sort by name, contacts and leads by last and first name, and opportunities by id. No index starts with a name, or with `deleted_at`, `access`, `status` or `stage`, which the lists filter on. Text search is `LIKE '%term%'`, which a normal index can't help. Adding indexes means a second migration.
- Every list counts all matching rows to fill in `total`, and `page` has no upper limit.
- Counters are recounted on every link change, so accounts with more links cost more.
- Required columns like `access` and `rating` have no default in the database. The app fills them in, but an insert from anywhere else would fail on PostgreSQL. Upstream has defaults.
- The `users` table is a small stand-in for Devise's. It has 10 columns with no username, sign-in tracking or password reset. Its key is 32-bit and the other tables use 64-bit.
- Each pair in a join table is unique here and not upstream, so imported data with duplicates wouldn't load.
- Upstream has a unique index on owner, name and `deleted_at` for contacts, leads and opportunities. Only the accounts one is ported.
- Lists an admin can edit upstream are fixed in code. So are the pool size and token lifetime.
- The database URL, signing key and CORS origins are read at import and can't change after that. That's why the migration test runs Alembic in a separate process.
- Converting a lead is one 125-line route handler that you can only test over HTTP.
- `subscribed_users` is written on every insert and nothing reads it. Nothing calls `get_admin_user`, or any model scope method except one.
- The migration test doesn't compare database defaults, which is the one part of the migration I edited by hand.
