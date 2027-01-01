# Security

## Reporting a problem

Please don't open an issue for it. Write to me through [my site](https://scribemigrations.pages.dev/contact) and say what you did and what happened. One person looks after this, so a reply may take a few days.

Only the newest version on `main` gets fixes.

The most useful reports are about one user seeing or changing another user's private records.

## Known gaps

You don't need to report these. They're also good things to work on.

- Anyone can sign up.
- Login has no rate limit, so someone can keep guessing passwords. There's an [open issue](https://github.com/HassanNadeem1122/fat-free-crm-fastapi/issues/10) for it.
- Logging out doesn't cancel the token. It works for 24 hours.

## Running it safely

- Set `JWT_SECRET` to a long random string. The app won't start with one shorter than 32 characters.
- Put it behind HTTPS, and behind a proxy that limits logins.
- List only your own sites in `CORS_ORIGINS`.
- Don't put real people's details into the [live demo](https://fat-free-crm-fastapi.vercel.app/api/docs). Everyone who visits shares it.
