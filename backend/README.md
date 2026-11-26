# ProShifts API

Flask 3 · PostgreSQL · SQLAlchemy 2 · Alembic · Flask-JWT-Extended · Flask-SocketIO (eventlet + Redis) · REST and GraphQL.

Requests flow `routes/` → `controllers/` → `services/` → `models.py`. Location-scoped
authorization helpers live in `services/rbac_service.py`; use them for any endpoint that
takes a `location_id`.

## Setup

Requires Python 3.12, PostgreSQL 14+ and Redis.

```bash
cd backend
python -m venv venv && source venv/bin/activate      # Windows: venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env                                 # then fill in real values
createdb myschedule
flask --app app.py db upgrade -d migrations
python app.py                                        # http://localhost:5000
```

No Redis installed? One container is enough for `python app.py` (the compose stack's own
Redis is internal to Docker and is not reachable from the host):

```bash
docker run -d --name proshifts-redis -p 127.0.0.1:6379:6379 redis:7-alpine
```

Run the server with `python app.py`, not `flask run`: the entrypoint applies the eventlet
monkey-patch that Socket.IO needs to talk to Redis. In production (and in Docker) use
gunicorn, whose eventlet worker patches for you:

```bash
gunicorn --worker-class eventlet --workers 1 --bind 0.0.0.0:5000 app:app
celery -A workers.celery_app:celery worker --loglevel=info     # AI jobs
```

For the full stack (PostgreSQL, Redis, API, worker, web app, HTTPS) see the root
README's Docker section.

### Configuration

All settings come from environment variables (see `.env.example`). In production
(`FLASK_ENV=production`) the app refuses to start unless `JWT_SECRET_KEY` is a random
value of at least 32 characters and `CORS_ORIGINS` lists your web origin(s) rather than `*`.
Native mobile clients are allowed to open sockets regardless of `CORS_ORIGINS`.

| Variable | Default | Purpose |
| --- | --- | --- |
| `TRUSTED_PROXY_COUNT` | `0` | Proxy hops allowed to set `X-Forwarded-For`. Set to `1` behind Caddy/nginx; leave `0` if Flask is exposed directly, or clients could spoof their IP |
| `RATELIMIT_DEFAULT` | `3000 per hour;300 per minute` | Per signed-in user, or per IP when anonymous |
| `AUTO_CREATE_TABLES` | `true` | Run `db.create_all()` at startup. `false` in Docker, where migrations own the schema |

### Redis addresses: which one is the server using?

At startup the server logs one line saying which Redis each part uses and where the value
came from, for example:

```
Redis: rate limits and token blocklist 127.0.0.1:6379/0 [.env]; Socket.IO queue 127.0.0.1:6379/0 [.env];
Celery broker 127.0.0.1:6379/1 [.env], results 127.0.0.1:6379/2 [.env]. .env file: C:\Dev\ProShifts\backend\.env
```

`[default]` is the built-in value in `config.py`, `[.env]` is `backend/.env`, and
`[OS environment]` is a variable set in Windows itself, which always beats `.env`. Only the
host, port and database number are shown, never credentials.

**HTTP 500 with `Error 11001 connecting to localhost:6379. No address found`** — Redis is
fine; the server was told to reach it as `localhost`, and eventlet's own name lookup cannot
resolve `localhost` on Windows. `python app.py` now uses the Windows name lookup instead, so
this should no longer happen, but the local value should still be the loopback address. A
`backend/.env` copied from an older `.env.example` keeps `redis://localhost:6379/...` (the
file is not tracked by git, so pulling never updates it). Change the three Redis lines to
`127.0.0.1`, or delete them to use the built-in defaults, and restart. Docker is unaffected:
the compose file sets `redis://redis:6379/...` itself.

### Roles, stores and loans

Role levels (`utils/roles.py`): **Owner > General Manager > Manager > Supervisor > team member**
(Staff and every custom role such as Barista, Cashier, Cook). Anyone can be scheduled for a shift
of their own level or below, never above; team members may cover each other's roles (the
schedule warns). A **General Manager** has Owner powers (billing, pay, every store), except that
only an Owner can make someone a General Manager or change an Owner/GM. Owners and General
Managers automatically get access at every store of the company
(`services/rbac_service.sync_owner_level_access`).

Only Owners and General Managers see other stores' staff. They can **borrow** someone for one
shift (assign them from another store; they stay on their own store's team, are costed at their
own rate and can clock in there) or **move** someone permanently
(`POST /admin/staff/<id>/transfer`; without `confirm` it returns a preview, including how many
upcoming shifts at the old store are released). `GET /admin/analytics/employees` gives hours and
cost per employee for one store and week.

### Demo data for local testing

`python -m scripts.dev_data fresh` (run from `backend/` with the server's `.env`; in Docker see the
root README) erases the database after you type its name, then loads a demo business through the
app's own services. `reset` only erases; `seed` only loads, into an empty database. `add-store`
adds a second store under the same owner, for multi-location testing. It never runs
on its own, and the demo password is typed at a hidden prompt, never printed.

### Timezones

Each location's `timezone` (an IANA name such as `America/Toronto`, editable via
`PUT /admin/locations/<id>` or the web app's top bar) defines its calendar day: "today",
week boundaries, Today's Team, late detection and analytics. Shift and clock times are
stored as absolute instants; a naive time sent by a client means wall-clock time at the
shift's location. All of this lives in `utils/timezones.py`; never compute day boundaries
with UTC midnight or compare naive datetimes against `timestamptz` columns.

### AI (NVIDIA Nemotron)

AI features call NVIDIA's OpenAI-compatible API from the backend only; the key never
reaches the web or mobile apps. Set in `backend/.env`:

| Variable | Default | |
|---|---|---|
| `NVIDIA_API_KEY` | — | From [build.nvidia.com](https://build.nvidia.com). Without it AI endpoints return `503 AI_NOT_CONFIGURED` and everything else works. |
| `NVIDIA_NEMOTRON_MODEL` | `nvidia/nemotron-3-super-120b-a12b` | Any Nemotron model with tool calling. |
| `NVIDIA_BASE_URL` | `https://integrate.api.nvidia.com/v1` | Point at a self-hosted NIM if needed. |
| `NVIDIA_TIMEOUT_SECONDS` | `60` | |
| `NVIDIA_NEMOTRON_REASONING` | `false` | Turn on Nemotron's thinking mode (slower). |
| `OVERTIME_WEEKLY_HOURS` | `40` | Weekly overtime threshold for your jurisdiction. |

The model is never the source of truth (`ai/`):

- **Assistant** (`POST /ai/assistant`) answers by calling read-only tools (`ai/tools.py`) that
  query the caller's location. IDs the model sends back are re-checked against that location.
- **Schedule Copilot** (`POST /ai/schedule/generate`) gets structured recommendations,
  validates each one in `ai/validators.py` (availability, approved time off, overlaps, role,
  weekly max hours, overtime, shift length, company/location) and computes coverage and cost
  itself. Nothing is saved. `POST /ai/schedule/apply` re-validates and creates **draft** shifts
  through `ShiftService`; publishing stays the normal publish flow.
- **Insights** (`GET /ai/insights`) are computed facts; `&ai=1` adds Nemotron's suggestions,
  kept separate from the facts.

Every AI endpoint requires a manager role at the requested location. Logs (`proshifts.ai`)
record feature, model, latency and outcome — never keys, prompts or employee data.

### Migrations

Alembic owns the schema. `db.create_all()` still runs when the app starts (it only creates
missing tables) but is skipped during `flask db …` commands.

```bash
flask --app app.py db migrate -d migrations -m "describe the change"
flask --app app.py db upgrade -d migrations
```

## Clock-in PINs and the punch-in tablet

Staff choose a personal 4-digit PIN in the app; a manager turns a browser at the store
into the punch-in tablet (web: Settings → Punch-in tablets).

```text
KIOSK_PIN_SECRET  →  key for HMAC-SHA256 of each PIN  →  only the keyed hash is stored
```

- **Required for PINs.** Put a random value of 32+ characters in `backend/.env`, different
  from `JWT_SECRET_KEY`:
  `python -c "import secrets; print(secrets.token_urlsafe(48))"`.
  Without it (or with the `.env.example` placeholder, a short value, or the JWT secret)
  the app still runs, logs a warning at startup, and the PIN endpoints answer
  `503 KIOSK_NOT_CONFIGURED` saying what to set. The value is never logged or returned.
- **Independent of the JWT secret.** Rotating `JWT_SECRET_KEY` (signs everyone out) does
  not affect PINs, and a copy of the database plus the JWT secret doesn't reveal PINs.
- **Changing `KIOSK_PIN_SECRET`** makes every existing PIN stop matching: staff set a new
  PIN in the app (Me → Clock-in PIN). Only change it if it may have leaked.
- Never commit `backend/.env`. `.env.example` holds a placeholder only.

## Tests

The suite runs against real PostgreSQL and Redis. Use throwaway instances — every table is
truncated between tests.

```bash
createdb myschedule_test
TEST_DATABASE_URL=postgresql://postgres@localhost:5432/myschedule_test \
TEST_REDIS_URL=redis://127.0.0.1:6379/15 \
python -m pytest
```

Tests cover auth (login, unverified email, refresh/logout revocation, password reset),
scheduling (overnight shifts, overlap and time-off conflicts, publish, labor cost),
cross-tenant authorization for every manager endpoint the web app uses, location timezones,
and the AI layer (`tests/test_ai.py`: only the HTTP call to NVIDIA is stubbed; data, tools,
validation and endpoints are real).
