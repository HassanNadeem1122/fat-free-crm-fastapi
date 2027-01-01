# Fat Free CRM on FastAPI

[![CI](https://github.com/HassanNadeem1122/fat-free-crm-fastapi/actions/workflows/ci.yml/badge.svg)](https://github.com/HassanNadeem1122/fat-free-crm-fastapi/actions/workflows/ci.yml)
[![Dependency audit](https://github.com/HassanNadeem1122/fat-free-crm-fastapi/actions/workflows/audit.yml/badge.svg)](https://github.com/HassanNadeem1122/fat-free-crm-fastapi/actions/workflows/audit.yml)
[![MIT licence](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

[Live demo](https://fat-free-crm-fastapi.vercel.app/api/docs) | [Reference](docs/REFERENCE.md) | [Case study](docs/CASE_STUDY.md) | [Changelog](CHANGELOG.md) | [Original project](https://github.com/fatfreecrm/fat_free_crm)

<picture>
  <source media="(prefers-reduced-motion: reduce)" srcset="docs/images/tests-still.png">
  <img src="docs/images/tests.gif" alt="The tests at six commits. 43 of the first 44 fail. At the end 142 pass and none fail." width="100%">
</picture>

Each square is a test. My first version said it was tested, but on a fresh install 43 of the 44 tests failed. I went back and fixed it, and the [case study](docs/CASE_STUDY.md) shows what was wrong.

## What is this?

A CRM keeps track of the people a business sells to. [Fat Free CRM](https://github.com/fatfreecrm/fat_free_crm) is one written in Ruby on Rails. This is the backend of four of its modules in Python, with FastAPI, async SQLAlchemy 2 and Pydantic 2.

It's useful if you want a small CRM API to build on, or if you know Rails and want to see how the same thing looks in FastAPI.

## Getting started

You can click around in the [live demo](https://fat-free-crm-fastapi.vercel.app/api/docs). It forgets everything now and then, so don't put real details in it. Codespaces gives you a copy of your own.

[![Open in GitHub Codespaces](https://github.com/codespaces/badge.svg)](https://codespaces.new/HassanNadeem1122/fat-free-crm-fastapi)

To run it on your own machine you need Python 3.11 or 3.12.

```bash
git clone https://github.com/HassanNadeem1122/fat-free-crm-fastapi
cd fat-free-crm-fastapi
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
uvicorn main:app --reload
```

Then open <http://localhost:8000/api/docs> and try the API from the page. Your data goes into a local SQLite file. The [reference](docs/REFERENCE.md) covers PostgreSQL, the settings, the endpoints and an example for the terminal.

## Features

- Accounts, contacts, leads and opportunities, with search and restore
- Leads that turn into a contact, an account and a deal in one call
- A pipeline dashboard for opportunities
- vCard export for contacts and leads
- Records that are public or private, checked on every request

## If you know Rails

| Rails | Here |
|---|---|
| ActiveRecord | SQLAlchemy 2 with async sessions |
| Devise | JWT and bcrypt |
| Strong params and validations | Pydantic schemas |
| CanCan | One SQL condition |
| Counter caches | Recounted after each change |
| Migrations | Alembic |
| RSpec and FactoryBot | pytest and httpx |

Most files have comments that name the Rails code they replace, so you can read the two next to each other.

## Requirements

| | |
|---|---|
| Python | 3.11 or 3.12 |
| Database | SQLite works out of the box. CI also checks PostgreSQL 16 |
| For real use | Set `JWT_SECRET`, or everyone is logged out at each restart. [The settings](docs/REFERENCE.md#configuration) explain it |

## Before you use it

- Campaigns, tasks, emails, comments, tags and the admin area aren't ported. [Here's the full list](docs/REFERENCE.md#what-is-not-ported).
- Anyone can sign up, and login has no rate limit.
- Logging out doesn't cancel the token. It lasts 24 hours.
- The tests run on SQLite. On PostgreSQL, CI runs the migrations and a smoke test.
- I matched Fat Free CRM by reading its code and never ran the two side by side.

## Documentation

| | |
|---|---|
| [API docs](https://fat-free-crm-fastapi.vercel.app/api/docs) | Every endpoint, and you can try them from the page |
| [Reference](docs/REFERENCE.md) | Settings, PostgreSQL, who can see what, and what isn't ported |
| [Case study](docs/CASE_STUDY.md) | What was wrong with the first version and how it was fixed |

## Contributing

Issues and pull requests are welcome, and a few [open issues](https://github.com/HassanNadeem1122/fat-free-crm-fastapi/issues) are good ones to start with. Setup is in [CONTRIBUTING.md](CONTRIBUTING.md). Please follow the [code of conduct](CODE_OF_CONDUCT.md).

Found a security problem? [SECURITY.md](SECURITY.md) says where to write.

## License

[MIT](LICENSE). The data model, default lists and much of the behaviour come from [Fat Free CRM](https://github.com/fatfreecrm/fat_free_crm), which belongs to its authors. Some comments quote its code, so its notice is in [NOTICE](NOTICE).

I did the review and the fixes with Claude Code.
