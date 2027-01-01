#!/usr/bin/env bash
# Disposable end-to-end check of the Docker Compose stack: build, start, migrate, smoke-test,
# restart with the same volumes, then tear down ONLY what this run created.
#
#   deploy/compose-smoke.sh          # from a clean checkout, on a machine with Docker
#
# Isolation (independent review Jan 1, 2027, P10). It refuses, before any Docker call, when:
#   - a .env already exists here (never run next to a real installation);
#   - the environment carries settings a real installation would use (DATABASE_URL, POSTGRES_*,
#     JWT_SECRET_KEY, KIOSK_PIN_SECRET, REDIS_URL, COMPOSE_PROJECT_NAME, COMPOSE_FILE, DOCKER_HOST);
#   - the Docker context isn't the local default (set SMOKE_ALLOW_DOCKER_CONTEXT=1 to override).
# Each run gets its own Compose project name (proshifts-smoke-<run id>), a database named
# proshifts_smoke, and freshly generated secrets that are never printed: failure output has them
# redacted. Cleanup removes only containers, networks and volumes labelled with this run's project.
#
# Checks (P11): every service healthy, the migrate job exited 0, the database revision set equals
# the migration head set (exactly one head), health through Caddy, the real login page, demo data,
# sign-in, pay periods, a seeded overdue holiday obligation visible in the outstanding list, a
# round trip through the Celery worker, a downgrade and upgrade of the newest migration on the
# populated database, and the same obligation and sign-in after a restart with the same volumes.
# CI runs it on every pull request. Synthetic demo data only.
set -euo pipefail
cd "$(dirname "$0")/.."

for v in DATABASE_URL POSTGRES_PASSWORD POSTGRES_USER POSTGRES_DB JWT_SECRET_KEY KIOSK_PIN_SECRET REDIS_URL \
         COMPOSE_PROJECT_NAME COMPOSE_FILE DOCKER_HOST; do
  if [ -n "${!v:-}" ]; then
    echo "Refusing: $v is set in this environment. Run the smoke test from a clean shell, never with a real installation's settings." >&2
    exit 3
  fi
done
if [ -e .env ]; then
  echo "Refusing: a .env already exists here. Run this in a clean checkout, never next to a real installation." >&2
  exit 2
fi
if [ -z "${SMOKE_ALLOW_DOCKER_CONTEXT:-}" ]; then
  ctx=$(docker context show 2>/dev/null || echo default)
  if [ "$ctx" != "default" ]; then
    echo "Refusing: Docker context is '$ctx', not the local default. Set SMOKE_ALLOW_DOCKER_CONTEXT=1 if that is a disposable machine." >&2
    exit 4
  fi
fi

RUN_ID="$(date +%s)-$$-$RANDOM"
export COMPOSE_PROJECT_NAME="proshifts-smoke-$RUN_ID"
# Spare host ports (deploy/compose.smoke.yml): 18080 = web, 18081 = API.
export COMPOSE_FILE=docker-compose.yml:deploy/compose.smoke.yml
WEB=http://localhost:18080
export API=http://localhost:18081
DB_NAME=proshifts_smoke
echo "Compose project for this run: $COMPOSE_PROJECT_NAME"

redact() {
  # Replace every generated secret with [redacted] in anything printed on failure.
  python3 -c '
import sys
vals = [l.split("=", 1)[1].strip() for l in open(".env") if l.split("=", 1)[0] in
        ("POSTGRES_PASSWORD", "JWT_SECRET_KEY", "KIOSK_PIN_SECRET")] if __import__("os").path.exists(".env") else []
import os
vals += [os.environ.get("DEMO_PW", "")]
for line in sys.stdin:
    for v in vals:
        if v:
            line = line.replace(v, "[redacted]")
    sys.stdout.write(line)'
}
cleanup() {
  status=$?
  if [ $status -ne 0 ]; then
    { docker compose ps -a || true; docker compose logs --no-color --tail 80 migrate api worker web caddy || true; } 2>&1 | redact
  fi
  # Only this run's project: compose down with its unique name removes its own containers,
  # networks and named volumes. Then confirm nothing labelled with it is left behind.
  docker compose down -v --remove-orphans >/dev/null 2>&1 || echo "warning: compose down reported an error" >&2
  left=$(docker volume ls -q --filter "label=com.docker.compose.project=$COMPOSE_PROJECT_NAME" | wc -l)
  [ "$left" = 0 ] || echo "warning: $left volume(s) of $COMPOSE_PROJECT_NAME remain" >&2
  rm -f .env
  exit $status
}
trap cleanup EXIT

python3 - <<EOF
import secrets
pairs = {
    "WEB_ADDRESS": ":80", "API_ADDRESS": ":8080", "WEB_ORIGIN": "http://localhost:18080", "COOKIE_SECURE": "false",
    "POSTGRES_DB": "$DB_NAME", "POSTGRES_PASSWORD": secrets.token_urlsafe(32), "JWT_SECRET_KEY": secrets.token_urlsafe(48),
    "KIOSK_PIN_SECRET": secrets.token_urlsafe(48), "EMAIL_SENDING_ENABLED": "false",
}
with open(".env", "w") as f:
    f.write("".join(f"{k}={v}\n" for k, v in pairs.items()))
EOF
chmod 600 .env
DEMO_PW="$(python3 -c 'import secrets; print(secrets.token_urlsafe(24))')"
export DEMO_PW
OWNER=owner.smoke@example.org

step() { echo; echo "== $*"; }
json() { python3 -c "import json,sys; d=json.load(sys.stdin); print($1)"; }
fail() { echo "FAILED: $*" >&2; exit 1; }
api_py() { docker compose exec -T -e DEMO_PW -e PROSHIFTS_DISPOSABLE_DB="$DB_NAME" api python "$@"; }

step "1. Build and start every service; wait until all report healthy"
docker compose up -d --build --wait --wait-timeout 420
docker compose ps -a --format 'table {{.Service}}\t{{.State}}\t{{.Health}}\t{{.ExitCode}}'
for svc in postgres redis api worker web; do
  h=$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$(docker compose ps -q $svc)")
  [ "$h" = healthy ] || fail "$svc health is '$h'"
done
[ "$(docker inspect -f '{{.State.Status}}' "$(docker compose ps -q caddy)")" = running ] || fail "caddy not running"
echo "postgres, redis, api, worker, web healthy; caddy running (it has no health check)"

revisions() {   # the full set of revision ids printed by a flask db command, sorted
  docker compose exec -T api flask --app app.py db "$1" -d migrations 2>/dev/null | grep -oE '^[0-9a-z]{12}' | sort -u
}
step "2. Migrations: migrate exited 0; current revision set == head set, exactly one head"
[ "$(docker inspect -f '{{.State.ExitCode}}' "$(docker compose ps -aq migrate)")" = 0 ] || fail "migrate did not exit 0"
current=$(revisions current); heads=$(revisions heads)
echo "current: $(echo $current)"; echo "heads:   $(echo $heads)"
[ "$(echo "$heads" | grep -c .)" = 1 ] || fail "expected exactly one migration head"
[ "$current" = "$heads" ] || fail "database revision set differs from the head set"

step "3. API health through Caddy (database and Redis both answer)"
curl -fsS $API/health | json 'd["database"] is True and d["redis"] is True and d["status"] == "ok"' | grep -qx True \
  || fail "health check"
echo "health ok"

step "4. Web login page through Caddy renders the app (not just HTTP 200)"
page=$(curl -fsS $WEB/login)
echo "$page" | grep -q "ProShifts" || fail "login page does not contain ProShifts"
echo "$page" | grep -qiE "sign in|log in|password" || fail "login page has no sign-in form text"
echo "login page rendered"

step "5. Demo data, sign-in and pay periods"
api_py - <<EOF
import os
from app import app
from scripts.dev_data import seed_demo
with app.app_context():
    seed_demo("$OWNER", os.environ["DEMO_PW"])
print("demo business created")
EOF
login() {
  python3 - <<'EOF'
import json, os, urllib.request
req = urllib.request.Request(os.environ["API"] + "/auth/login", method="POST",
    data=json.dumps({"email": "owner.smoke@example.org", "password": os.environ["DEMO_PW"]}).encode(),
    headers={"Content-Type": "application/json"})
print(json.load(urllib.request.urlopen(req))["access_token"])
EOF
}
TOKEN=$(login)
me_email=$(curl -fsS -H "Authorization: Bearer $TOKEN" $API/auth/me | json 'd["user"].get("user_email") or d["user"].get("email")')
[ "$me_email" = "$OWNER" ] || fail "/auth/me returned another user"
loc=$(api_py -c "from app import app
from models import Location
with app.app_context(): print(Location.query.filter_by(loc_name='Demo Cafe - Main Street').one().loc_id)" | tail -1)
n=$(curl -fsS -H "Authorization: Bearer $TOKEN" "$API/compliance/pay-periods?location_id=$loc" | json 'len(d["periods"])')
[ "$n" -ge 1 ] || fail "no pay periods"
echo "signed in as the demo owner; $n pay periods at store $loc"

step "6. A seeded overdue holiday obligation is in the outstanding list"
seeded=$(api_py -m scripts.demo_evidence | tail -1)
echo "fixture: $seeded"
oid=$(python3 -c "import ast,sys; print(ast.literal_eval(sys.argv[1])['obligation_id'])" "$seeded")
obligation() {
  curl -fsS -H "Authorization: Bearer $TOKEN" "$API/compliance/holidays/outstanding?location_id=$loc" \
    | python3 -c "import json,sys; d=json.load(sys.stdin); r=[x for x in d['outstanding'] if x['obligation_id']=='$oid']; print(json.dumps([(x['lifecycle'], x['amount'], x['overdue']) for x in r]))"
}
before=$(obligation)
echo "obligation $oid: $before"
[ "$before" = '[["owed", "171.25", true]]' ] || fail "seeded obligation not listed as owed and overdue"

step "7. The Celery worker consumes a real task and returns its result"
api_py -c "from workers.celery_app import celery
r = celery.send_task('workers.tasks.run_attendance_sweep')
print('worker result:', r.get(timeout=120))" || fail "worker did not return a task result"

step "8. Newest migration down and up again on the populated database"
newest=$(echo "$heads" | head -1)
prev=$(docker compose exec -T api flask --app app.py db show "$newest" -d migrations 2>/dev/null | grep -oE 'Parent: [0-9a-z]{12}' | grep -oE '[0-9a-z]{12}')
[ -n "$prev" ] || fail "could not find the parent of $newest"
docker compose exec -T api flask --app app.py db downgrade "$prev" -d migrations >/dev/null
docker compose exec -T api flask --app app.py db upgrade -d migrations >/dev/null
[ "$(revisions current)" = "$heads" ] || fail "not back at head after downgrade/upgrade"
echo "downgraded to $prev and upgraded to $newest with data in place"

step "9. Stop and start again with the same volumes: data and the obligation survive"
docker compose down
docker compose up -d --wait --wait-timeout 420
[ "$(docker inspect -f '{{.State.ExitCode}}' "$(docker compose ps -aq migrate)")" = 0 ] || fail "migrate after restart"
[ "$(revisions current)" = "$heads" ] || fail "revision changed after restart"
TOKEN=$(login)
after=$(obligation)
echo "obligation $oid after restart: $after"
[ "$after" = "$before" ] || fail "the obligation changed across the restart"

step "All Compose smoke checks passed"
