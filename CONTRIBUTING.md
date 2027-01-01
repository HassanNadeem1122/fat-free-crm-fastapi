# Contributing

Bug reports and pull requests are welcome. If you find a difference from Fat Free CRM that [the reference](docs/REFERENCE.md#what-is-not-ported) doesn't mention, please open an issue.

## Setup

```bash
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
```

## Tests

```bash
pytest tests/ -q
```

You don't need a database server. Each test gets its own in-memory SQLite database with foreign keys on.

CI runs the same tests under coverage and fails below 90%.

```bash
coverage run -m pytest tests/ -q
coverage report
```

Deprecation warnings also fail the suite. That's set in `pytest.ini`.

| File | What it covers |
|---|---|
| `test_accounts.py`, `test_contacts.py`, `test_leads.py`, `test_opportunities.py` | Create, read, update, delete, restore and search for each module, plus lead conversion and the pipeline dashboard |
| `test_tasks.py` | Who sees a task, due dates, completing, and the records a task is about |
| `test_auth.py` | Registration, login, token checks, signing-key rules, CORS |
| `test_authorization.py` | Two real users: who can see, change, link and restore what |
| `test_regressions.py` | One test per defect found in the review |
| `test_coverage_gaps.py` | Routes and list filters that no earlier test reached |
| `test_query_counts.py` | SQL statements per request, and that the count does not grow with the data |
| `test_migrations.py` | The migrations build the schema the models describe, and roll back cleanly |

To check a real database, set `DATABASE_URL`, run `alembic upgrade head` and then `python scripts/smoke_test.py`. It walks through the main flow from sign-up to deleting and restoring records.

## Layout

```
main.py                 app, CORS, request ids, error handlers
auth.py                 password hashing and JWT helpers
throttle.py             limit on failed logins
database.py             engine, session, shared column helpers
models/                 users, accounts, contacts, leads, opportunities, tasks, addresses
schemas/                request and response models
routers/                one router per module, shared rules in common.py
migrations/             Alembic environment and revisions
scripts/                smoke test
tests/                  229 tests
docs/                   case study, reference and images
```

## Pull requests

- Add a test that fails without your change.
- If you change a model, add an Alembic revision. `tests/test_migrations.py` fails until the two agree.
- If you port something from Rails, name the upstream file in a comment.
- CI runs the suite on Python 3.11 and 3.12, plus the migrations and smoke test on PostgreSQL 16.
- If people will notice the change, add a line to [CHANGELOG.md](CHANGELOG.md).

One person looks after this, so a review can take a few days. Everyone here follows the [code of conduct](CODE_OF_CONDUCT.md). Your contribution is published under the [MIT license](LICENSE).
