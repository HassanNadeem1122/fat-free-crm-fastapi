# Security

## Reporting a problem

Please don't open an issue for it. Write to me through [my site](https://scribemigrations.pages.dev/contact) and say what you did and what happened. One person looks after this, so a reply may take a few days.

Only the newest version on `main` gets fixes.

The most useful reports are about one user seeing or changing another user's private records.

## Known gaps

You don't need to report these. They're also good things to work on.

- Anyone can sign up.
- The limit on failed logins is kept in memory. It starts again with the process, and if you run several workers each has its own. Somebody with many addresses gets ten guesses from each.
- Logging out doesn't cancel the token. It works for 24 hours.

## Running it safely

- Set `JWT_SECRET` to a long random string. The app won't start with one shorter than 32 characters.
- Put it behind HTTPS. If that's a proxy on another machine, [tell uvicorn its address](https://uvicorn.dev/settings/) with `--forwarded-allow-ips`. Otherwise all visitors look like one address to the login limit.
- List only your own sites in `CORS_ORIGINS`.
- Don't put real people's details into the [live demo](https://fat-free-crm-fastapi.vercel.app/api/docs). Everyone who visits shares it.
