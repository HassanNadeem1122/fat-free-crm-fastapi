# Changelog

Version numbers follow [semantic versioning](https://semver.org).

## Unreleased

- **Added:** A [live demo](https://fat-free-crm-fastapi.vercel.app/api/docs), and a button that opens your own copy in GitHub Codespaces.
- **Added:** A security policy and a code of conduct.
- **Added:** Tasks. You can give one to somebody, say when it's due, and point it at an account, contact, lead or opportunity. An existing PostgreSQL database needs `alembic upgrade head`.
- **Added:** A limit on failed logins. After ten in five minutes from one address on one email the answer is a 429.
- **Changed:** Shorter docs in plainer words.

## 1.0.0 (23 December 2026)

First release. It has accounts, contacts, leads and opportunities, lead conversion, a pipeline dashboard, vCard export and logins.

Before this there was a version without a number, and 43 of its 44 tests failed on a clean install. If you wrote a program for that one, [some of it will break](docs/CASE_STUDY.md#changes-that-break-a-client-of-the-first-version).

[1.0.0 on GitHub](https://github.com/HassanNadeem1122/fat-free-crm-fastapi/releases/tag/v1.0.0)
