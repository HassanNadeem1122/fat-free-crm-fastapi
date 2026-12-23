<h1 align="center">Fat Free CRM on FastAPI</h1>

<p align="center">
  An open-source CRM API in Python, ported from Ruby on Rails to FastAPI, async SQLAlchemy 2 and Pydantic 2.
</p>

<p align="center">
  <a href="https://github.com/HassanNadeem1122/fat-free-crm-fastapi/actions/workflows/ci.yml"><img src="https://github.com/HassanNadeem1122/fat-free-crm-fastapi/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="https://github.com/HassanNadeem1122/fat-free-crm-fastapi/actions/workflows/audit.yml"><img src="https://github.com/HassanNadeem1122/fat-free-crm-fastapi/actions/workflows/audit.yml/badge.svg" alt="Dependency audit"></a>
  <img src="https://img.shields.io/badge/python-3.11%20%7C%203.12-3776AB?logo=python&logoColor=white" alt="Python 3.11 and 3.12">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue" alt="MIT licence"></a>
</p>

<p align="center">
  <a href="#quick-start">Quick start</a> ·
  <a href="#rails-to-fastapi-how-the-patterns-map">Rails to FastAPI</a> ·
  <a href="docs/REFERENCE.md">API reference</a> ·
  <a href="docs/CASE_STUDY.md">Case study</a>
</p>

<p align="center">
  <img src="docs/images/banner.png" alt="The weighted_amount method from Fat Free CRM in Ruby, next to the same method in this repository in Python" width="100%">
</p>

## Why this exists

What does a real Rails app look like once it moves to FastAPI? This repository is one answer. It takes four modules of [Fat Free CRM](https://github.com/fatfreecrm/fat_free_crm), a Rails CRM with over 3,600 GitHub stars, and rebuilds them as an async Python API. Comments name the Rails code that most pieces stand in for, so you can read the two side by side.

The first version looked finished and wasn't. Its README promised a full test suite, but on a clean install 43 of the 44 tests failed. Behind them were access-control holes, crashes and wrong results. I went back, wrote a failing test for each defect in the first round, and fixed them in commits you can check out one by one. The [case study](docs/CASE_STUDY.md) tells that story with the evidence.

It is useful if you are:

- moving a Rails app to Python and want a worked example bigger than a to-do list;
- looking for async SQLAlchemy 2 code with explicit loading, per-record access rules and tested migrations;
- starting a CRM backend and want something to build on. Read [the limits](#status-and-limits) first.

## Quick start

You need Python 3.11 or 3.12. There is no database to install: it starts on a local SQLite file.

```bash
git clone https://github.com/HassanNadeem1122/fat-free-crm-fastapi
cd fat-free-crm-fastapi

python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt

uvicorn main:app --reload
```

Open <http://localhost:8000/api/docs> and try it in the browser:

<p align="center">
  <img src="docs/images/api-docs.png" alt="Interactive API documentation listing the auth and accounts endpoints" width="85%">
</p>

Or from a second terminal, turn a lead into a contact, an account and a deal in one request:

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

The reply, with the empty fields left out:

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

For PostgreSQL and the other settings, see [Configuration](docs/REFERENCE.md#configuration).

## What is in it

Accounts, contacts, leads and opportunities each have create, read, update, delete, restore and text search. On top of that:

| Module | Also does |
|---|---|
| Accounts | Links contacts, and counts its contacts and opportunities |
| Contacts | Business address and vCard export |
| Leads | vCard export, and conversion to a contact, account and opportunity |
| Opportunities | Stage filters, and a pipeline dashboard with weighted totals |
| Auth | Register, login and logout with JWT bearer tokens and bcrypt password hashes |

You can see a record if it is Public, if you created it, or if it is assigned to you. Anything else answers 404, so the API never confirms that a hidden record exists.

Built with FastAPI, SQLAlchemy 2 (async), Pydantic 2, Alembic, PostgreSQL or SQLite, PyJWT, bcrypt and pytest.

## Rails to FastAPI: how the patterns map

| Rails | Here |
|---|---|
| ActiveRecord models | SQLAlchemy 2 models with async sessions |
| Devise sessions | JWT bearer tokens and bcrypt |
| Strong parameters and model validations | Pydantic 2 schemas |
| CanCan abilities | One SQL condition, shared by every router |
| Counter caches | Counts taken from the join tables after each change |
| `db/schema.rb` and migrations | Alembic |
| RSpec and FactoryBot | pytest, httpx and payload helpers |

The access rule is the clearest example. In Rails it is three `can :manage` lines in `ability.rb`. Here it is one function that all four routers use:

```python
def visible_to(model, user_id: int):
    """SQL condition: this user may see (and so change) rows of `model`."""
    return or_(
        model.access == "Public",
        model.user_id == user_id,
        model.assigned_to == user_id,
    )
```

Relationships are declared `lazy="raise"`. Code that touches a relationship it did not load gets an error, not a hidden extra query.

## How it is tested

| | First version | Now |
|---|---|---|
| Test suite | 43 failed, 1 passed | 142 passed |
| Line coverage | not measurable | 94%, and CI fails below 90% |
| SQL statements per list request | 8 to 18 | 5 or 6 |
| Migrations | none | Alembic, checked against the models by a test |
| PostgreSQL | never run | migrations and a 39-step smoke test in CI |
| Known advisories in dependencies | 27 | none on 23 December 2026, rechecked weekly |

CI does not reproduce the "First version" column. The case study says [how each number was measured](docs/CASE_STUDY.md#which-numbers-ci-reproduces).

## Status and limits

This is a worked port of four modules, not a full replacement for Fat Free CRM.

- **Not ported:** campaigns, tasks, emails, comments, tags, custom fields, the admin area and Shared-record permissions. The [full list](docs/REFERENCE.md#what-is-not-ported) includes behaviour that differs from upstream.
- **PostgreSQL gets a smoke test only.** The full test suite runs on SQLite.
- **Sign-up is open to anyone, and login has no rate limit.** Logging out does not revoke a token. Tokens last 24 hours.
- **It has not been run side by side with the Rails app.** I matched behaviour by reading the upstream source.

## Documentation

- [Case study](docs/CASE_STUDY.md): what was wrong, what changed, the evidence and what is still open
- [Reference](docs/REFERENCE.md): configuration, endpoints, access rules and differences from upstream
- [Contributing](CONTRIBUTING.md): setup, tests and code layout

## Credits

[Fat Free CRM](https://github.com/fatfreecrm/fat_free_crm) is the work of its authors and contributors. This is a separate project and not a fork. It borrows their data model, default lists and much of the behaviour. None of their code runs here, though comments and the banner quote short snippets of it. Their MIT notice is in [NOTICE](NOTICE).

I did the review and the fixes working with Claude Code.

## Licence

[MIT](LICENSE)

## Contact

I'm Hassan Nadeem. I move legacy Rails, PHP and .NET applications to modern stacks, and I write up what I checked and what I didn't.

[hassannadeem0103@gmail.com](mailto:hassannadeem0103@gmail.com) · [GitHub](https://github.com/HassanNadeem1122)
