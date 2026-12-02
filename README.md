# MySchedule (ProShifts)

Workforce scheduling for hourly teams: schedules, time tracking, shift swaps,
time off and team messaging.

| Part | Path | Stack |
| --- | --- | --- |
| API | `backend/` | Flask 3, PostgreSQL, Redis, Celery, Socket.IO |
| Manager web app | `frontend/myschedule-web/` | Next.js 16, Tailwind v4 |
| Staff mobile app | `frontend/myscheduleapp/` | Expo React Native |

## Run everything with Docker

```bash
cp .env.example .env          # set POSTGRES_PASSWORD and JWT_SECRET_KEY
docker compose up -d --build
```

| Service | What it does |
| --- | --- |
| `caddy` | The only public entry point. HTTPS for real domains; routes the web app, `/socket.io` and the API |
| `web` | Next.js manager app |
| `api` | Flask API on gunicorn + eventlet |
| `worker` | Celery jobs (AI schedule generation, staffing prediction) |
| `migrate` | Applies Alembic migrations, then exits; `api` and `worker` wait for it |
| `postgres`, `redis` | Data stores with persistent volumes, internal only |

With the example settings, the web app is on http://localhost and the API (for the mobile
app) on http://localhost:8080. Point the mobile app at it with
`EXPO_PUBLIC_API_URL=http://<your-computer's-LAN-IP>:8080` in `frontend/myscheduleapp/.env.local`
(git-ignored), then restart Expo with `npx expo start -c`.

The first owner account is created from the mobile app's sign-up flow.

**A fresh database has no accounts.** Docker starts with an empty Postgres volume, so nobody can
log in until an owner signs up (mobile app → Login → *Create one*). New accounts must verify their
email before they can log in, and phones/tablets that were signed in to an older server need to
sign in again.

**Verification links, password-reset codes and email.** Email is off by default
(`EMAIL_SENDING_ENABLED=false`), so nothing can be mailed. Until you set
`EMAIL_SENDING_ENABLED=true` and the `MAIL_*` values in `.env`, the verification link and the
6-digit reset code are written to the API log instead. The app still answers "if that email
exists, a code has been sent" (it never reveals which emails have accounts — so no account, no
code). Read them with:

```bash
docker compose logs --tail 100 api | grep -E "verification link|Password reset OTP"
# PowerShell: docker compose logs --tail 100 api | Select-String "verification link|Password reset OTP"
```

Open the verification link in a browser on any device that can reach the API address.

Anyone who can read the API log can see those codes, so turn email on before real use. After
editing `.env`, apply it with `docker compose up -d`.

**AI assistant (free).** Get a free key from one provider and put two lines in `.env`:

| Provider | Key from | `.env` |
|---|---|---|
| Google Gemini | [aistudio.google.com/apikey](https://aistudio.google.com/apikey) | `AI_PROVIDER=gemini` + `AI_API_KEY=...` |
| Groq | [console.groq.com/keys](https://console.groq.com/keys) | `AI_PROVIDER=groq` + `AI_API_KEY=...` |
| NVIDIA | [build.nvidia.com](https://build.nvidia.com) | `NVIDIA_API_KEY=...` (as before) |

Then run `docker compose up -d`. `AI_MODEL=` picks a different model from the provider's list. Without it the AI
screens say "AI isn't configured on this server". AI answers can take 10–60 s.

**Publish later and auto-schedule.** On the Schedule screen (web and phone) a manager can
publish a week now or pick a day and time, and turn on auto-schedule per store: every week at
the chosen day and time, next week is published by itself (copied from this week with the same
people when it is empty). The Docker `worker` runs the every-minute timer (`celery ... worker -B`).
Outside Docker, run it next to the API from `backend/`:
`celery -A workers.celery_app:celery worker -B --loglevel=info` (on Windows add `--pool=solo`).

**Starting over with demo data (development only).** `backend/scripts/dev_data.py` erases the
database and loads a clearly labelled demo business, so every screen has something in it:

```bash
docker compose build api                                  # once after pulling, so the image has the script
docker compose run --rm api python -m scripts.dev_data fresh
```

It shows what the database holds, then continues only if you type the database name. It then asks
for your email (it becomes the owner account, so you can try *Forgot password* with a real
address) and a password, typed at a hidden prompt and used for every demo account; the password is
never printed or stored in clear. You get "Demo Cafe" in New York time with 8 staff (Manager,
Supervisor, Barista, Cashier, Cook; addresses like `riley.chen@example.test`, a reserved domain
that can't be a real mailbox), their availability, three weeks of published shifts, worked time
for shifts that have already ended and people clocked in right now. It is built with the app's own
sign-up and scheduling code, so it behaves like data entered by hand. Use `reset` instead of
`fresh` to erase and sign up yourself, or `seed` to load demo data into an already-empty database
(it refuses a database that has any data). Never run it against a server with real data.
To try multi-location features, run `docker compose run --rm api python -m scripts.dev_data add-store`
afterwards: it adds "Demo Cafe - Harbour Road" (Chicago time, one hour behind) with 6 more staff
and its own schedule under the same owner, and Riley Chen also works Saturdays there. It only
works when the database holds exactly one company, and adds nothing if that store already exists.
Phones that were signed in to the erased accounts are signed out the next time they call the API.

## Deploying to a server

1. Point two DNS records at the server, e.g. `app.example.com` and `api.example.com`.
2. In `.env` set:
   ```
   WEB_ADDRESS=app.example.com
   API_ADDRESS=api.example.com
   WEB_ORIGIN=https://app.example.com
   ```
   and remove `COOKIE_SECURE=false`.
3. Open ports 80 and 443, then `docker compose up -d --build`. Caddy obtains and renews
   the TLS certificates itself.
4. Build the mobile app with `EXPO_PUBLIC_API_URL=https://api.example.com`.

Updating: `git pull && docker compose up -d --build`. Migrations run automatically.

### Operations

- **Health:** `GET /health` on the API returns 200 only when PostgreSQL and Redis both
  respond. Compose uses it to start `web` and `caddy` only once the API is ready, and
  `docker compose ps` shows it. Crashed containers restart (`restart: unless-stopped`);
  point your uptime monitor at `https://api.example.com/health`.
- **Logs:** `docker compose logs -f api worker web caddy`.
- **Backups:** the data lives in the `postgres-data` volume. For example, nightly:
  `docker compose exec -T postgres pg_dump -U myschedule myschedule | gzip > backup-$(date +%F).sql.gz`.
- **Scaling:** `docker compose up -d --scale api=3` adds API containers. Socket.IO events
  fan out through Redis, and both clients use the WebSocket transport only, so no sticky
  sessions are needed. Keep one gunicorn worker per container.
- **Rate limits:** per user when signed in, per client IP otherwise; login, sign-up and
  password reset have stricter limits. Tune the default with `RATELIMIT_DEFAULT`.

## Development without Docker

See [`backend/README.md`](backend/README.md) and
[`frontend/myschedule-web/README.md`](frontend/myschedule-web/README.md).

## CI

`.github/workflows/ci.yml` runs on every push and pull request: backend tests against
PostgreSQL and Redis, a migration run on an empty database, web lint/type-check/build,
both Docker image builds and a `docker compose config` check.
