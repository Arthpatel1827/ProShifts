#!/usr/bin/env bash
# Disposable end-to-end check of the Docker Compose stack: build, start, migrate, smoke-test,
# restart with the same volumes, then tear everything down (volumes included).
#
#   deploy/compose-smoke.sh          # from the repository root, on a machine with Docker
#
# It writes a throwaway .env with freshly generated secrets that are never printed, and refuses
# to run if a .env already exists, so it can't touch a real installation's settings or data.
# CI runs it on every pull request. Synthetic demo data only.
set -euo pipefail
cd "$(dirname "$0")/.."
export COMPOSE_PROJECT_NAME=proshifts-smoke
# Spare host ports (deploy/compose.smoke.yml): 18080 = web, 18081 = API.
export COMPOSE_FILE=docker-compose.yml:deploy/compose.smoke.yml
WEB=http://localhost:18080
export API=http://localhost:18081

if [ -e .env ]; then
  echo "A .env already exists here. Run this in a clean checkout, never next to a real installation." >&2
  exit 2
fi
cleanup() {
  status=$?
  if [ $status -ne 0 ]; then
    docker compose ps -a || true
    docker compose logs --no-color --tail 80 migrate api worker web caddy || true
  fi
  docker compose down -v --remove-orphans >/dev/null 2>&1 || true
  rm -f .env
  exit $status
}
trap cleanup EXIT

python3 - <<'EOF'
import secrets
pairs = {
    "WEB_ADDRESS": ":80", "API_ADDRESS": ":8080", "WEB_ORIGIN": "http://localhost:18080", "COOKIE_SECURE": "false",
    "POSTGRES_PASSWORD": secrets.token_urlsafe(32), "JWT_SECRET_KEY": secrets.token_urlsafe(48),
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

step "1. Build and start every service; wait until all report healthy"
docker compose up -d --build --wait --wait-timeout 420
docker compose ps -a --format 'table {{.Service}}\t{{.State}}\t{{.Health}}\t{{.ExitCode}}'

step "2. Migrations: the migrate service exited 0 and the database is at the latest revision"
test "$(docker inspect -f '{{.State.ExitCode}}' "$(docker compose ps -aq migrate)")" = 0
current=$(docker compose exec -T api flask --app app.py db current -d migrations 2>/dev/null | grep -oE '^[0-9a-z]+' | tail -1)
heads=$(docker compose exec -T api flask --app app.py db heads -d migrations 2>/dev/null | grep -oE '^[0-9a-z]+' | tail -1)
echo "current=$current heads=$heads"
test -n "$current" && test "$current" = "$heads"

step "3. API health through Caddy (database and Redis both answer)"
curl -fsS $API/health | tee /dev/stderr | json 'd["database"] and d["redis"]' | grep -qx True

step "4. Web app through Caddy"
test "$(curl -s -o /dev/null -w '%{http_code}' $WEB/login)" = 200
echo "/login 200"

step "5. Demo data, then sign in and read the owner's pay periods"
docker compose exec -T -e DEMO_PW api python - <<EOF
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
loc=$(curl -fsS -H "Authorization: Bearer $TOKEN" $API/auth/me | json 'd["user"].get("location_id") or d["user"].get("primary_location_id") or ""')
echo "signed in; location ${loc:-not in /auth/me}"
if [ -z "$loc" ]; then
  loc=$(docker compose exec -T api python -c "from app import app
from models import Location
with app.app_context(): print(Location.query.order_by(Location.loc_id).first().loc_id)" | tail -1)
fi
curl -fsS -H "Authorization: Bearer $TOKEN" "$API/compliance/pay-periods?location_id=$loc" \
  | json '"pay periods: " + str(len(d["periods"]))'
curl -fsS -H "Authorization: Bearer $TOKEN" "$API/compliance/holidays/outstanding?location_id=$loc" \
  | json '"outstanding holiday obligations endpoint: " + str(len(d["outstanding"])) + " rows"'

step "6. Background worker is running its timers"
docker compose exec -T worker python -c "import os,time,sys; p='/tmp/proshifts-worker-heartbeat'; a=time.time()-os.path.getmtime(p); print(f'heartbeat {a:.0f}s ago'); sys.exit(a >= 180)"

step "7. Stop and start again with the same volumes: data survives, migrations are a no-op"
docker compose down
docker compose up -d --wait --wait-timeout 420
test "$(docker inspect -f '{{.State.ExitCode}}' "$(docker compose ps -aq migrate)")" = 0
TOKEN=$(login)
curl -fsS -H "Authorization: Bearer $TOKEN" $API/auth/me >/dev/null
echo "demo owner still signs in after the restart"

step "All Compose smoke checks passed"
