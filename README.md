# Fat Free CRM on FastAPI

[![CI](https://github.com/HassanNadeem1122/fat-free-crm-fastapi/actions/workflows/ci.yml/badge.svg)](https://github.com/HassanNadeem1122/fat-free-crm-fastapi/actions/workflows/ci.yml)
[![Dependency audit](https://github.com/HassanNadeem1122/fat-free-crm-fastapi/actions/workflows/audit.yml/badge.svg)](https://github.com/HassanNadeem1122/fat-free-crm-fastapi/actions/workflows/audit.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)
[![MIT licence](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

This is a CRM backend in Python. I took four modules of [Fat Free CRM](https://github.com/fatfreecrm/fat_free_crm), a Rails app with over 3,600 stars, and rewrote them with FastAPI, async SQLAlchemy 2 and Pydantic 2.

My first version claimed a full test suite. When I installed it fresh, 43 of its 44 tests failed. I went back and fixed it, and this is how that went.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/tests-dark.svg">
  <img src="docs/images/tests-light.svg" alt="Tests at each commit. The first version had 1 passing and 43 failing. The latest has 142 passing and none failing." width="100%">
</picture>

Each square is a test. The [case study](docs/CASE_STUDY.md) explains what broke and how I fixed it, and you can check out any of those commits and count for yourself.

## Run it

To try it without installing anything, [![Open in GitHub Codespaces](https://github.com/codespaces/badge.svg)](https://codespaces.new/HassanNadeem1122/fat-free-crm-fastapi)

You need a GitHub account. When the terminal prints a link to the API docs, click it.

To run it on your own machine instead:

You need Python 3.11 or 3.12. It uses a local SQLite file unless you point it at PostgreSQL.

```bash
git clone https://github.com/HassanNadeem1122/fat-free-crm-fastapi
cd fat-free-crm-fastapi

python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt

uvicorn main:app --reload
```

There is a [live demo](https://fat-free-crm-fastapi.vercel.app/api/docs). It uses a temporary database, so your data will disappear and logins can stop working. Don't put real details in it. When you run it yourself, the API docs are at <http://localhost:8000/api/docs>. If you'd rather use a terminal, this signs you up, adds a lead and converts it into a contact with an account and a deal.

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

[docs/REFERENCE.md](docs/REFERENCE.md) covers PostgreSQL, the settings and every endpoint.

## What it does

Accounts, contacts, leads and opportunities can be created, edited, searched, deleted and restored. Leads convert to contacts. Opportunities have a pipeline dashboard. Contacts and leads export as vCards. Login uses JWT and bcrypt.

You can only see a record if it's public, you created it or it's assigned to you. Anything else is a 404, so nobody can tell it exists.

## If you're coming from Rails

| Rails | Here |
|---|---|
| ActiveRecord | SQLAlchemy 2 with async sessions |
| Devise | JWT and bcrypt |
| Strong params and validations | Pydantic schemas |
| CanCan | One SQL condition |
| Counter caches | Recounted after each change |
| Migrations | Alembic |
| RSpec and FactoryBot | pytest and httpx |

Most files have comments naming the Rails code they replace. The access rule is a good place to start. It's three lines in Fat Free CRM's `ability.rb`, and here it's one function that every router shares.

```python
def visible_to(model, user_id: int):
    """SQL condition: this user may see (and so change) rows of `model`."""
    return or_(
        model.access == "Public",
        model.user_id == user_id,
        model.assigned_to == user_id,
    )
```

Nothing lazy loads. If a query forgets to load a relationship you get an error right away. That also cut the SQL for every list.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/queries-dark.svg">
  <img src="docs/images/queries-light.svg" alt="SQL statements to list one page. Contacts went from 18 to 6, accounts from 17 to 5, opportunities from 17 to 5 and leads from 8 to 5." width="100%">
</picture>

I counted statements. I haven't measured speed.

## Before you use it

- It covers four modules. Campaigns, tasks, emails, comments, tags, custom fields, the admin area and shared permissions aren't ported. [Here's the full list](docs/REFERENCE.md#what-is-not-ported).
- The tests run on SQLite. PostgreSQL gets the migrations and a smoke test in CI.
- Anyone can sign up, and login has no rate limit.
- Logging out doesn't revoke the token. Tokens last 24 hours.
- I matched Fat Free CRM by reading its source. I haven't run the two side by side.

## Contributing

Issues and pull requests are welcome. [CONTRIBUTING.md](CONTRIBUTING.md) has the setup.

## Credits

[Fat Free CRM](https://github.com/fatfreecrm/fat_free_crm) belongs to its authors and contributors. This is a separate project that borrows their data model, default lists and much of the behaviour. None of their code runs here, but comments quote short pieces of it, so their MIT notice is in [NOTICE](NOTICE).

I did the review and the fixes with Claude Code.

[MIT licence](LICENSE)

## Contact

I'm Hassan Nadeem and I move old Rails, PHP and .NET apps to newer stacks. Email me at [hassannadeem0103@gmail.com](mailto:hassannadeem0103@gmail.com).
