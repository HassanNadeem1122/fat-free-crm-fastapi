# Contributing

Bug reports and pull requests are welcome. If something behaves differently from Fat Free CRM and [the reference](docs/REFERENCE.md#what-is-not-ported) doesn't mention it, please open an issue.

## Setup

```bash
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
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
docs/                   case study, reference and images
```

## Pull requests

- Add a test that fails without your change.
- If you change a model, add an Alembic revision. `tests/test_migrations.py` fails until the two agree.
- If you port something from Rails, name the upstream file in a comment.
- CI runs the suite on Python 3.11 and 3.12, plus the migrations and smoke test on PostgreSQL 16.
