set -eu
cd /opt/bankrotai/standby
id=$(cat current)
tmp=$(mktemp -d "$PWD/check.XXXXXX")
net=standby-check-$$
docker network create --internal "$net" >/dev/null
trap 'docker rm -f "$net-api" "$net-edge" >/dev/null 2>&1 || :;docker network rm "$net" >/dev/null;rm -f "$tmp"/active.db{,-wal,-shm} "$tmp"/test.env; rmdir "$tmp"' EXIT
cp --reflink=auto "$id/active.db" "$tmp/active.db"
umask 077
for key in BANKROTAI_API_KEY AUTH_SESSION_SECRET TEST_PASSWORD; do echo "$key=$(openssl rand -hex 32)" >> "$tmp/test.env"; done
chown 65534:65534 "$tmp" "$tmp/active.db"
docker run --rm -i --network none --env-file "$tmp/test.env" -v "$tmp:/db" bankrotai-standby:1 python - <<'PY'
import os
from bankrotai.auth import upsert_user
from bankrotai.db import session_scope
with session_scope() as s:
 upsert_user(s,"snapshot-test",os.environ["TEST_PASSWORD"])
PY
docker run -d --name "$net-api" --network "$net" --network-alias bankrotai-standby --env-file "$tmp/test.env" -v "$tmp:/db" -v "$PWD/reserve.py:/app/reserve.py:ro" bankrotai-standby:1
docker run -d --name "$net-edge" --network "$net" --network-alias standby-check -v "$PWD/standby.caddy:/etc/caddy/authorities/standby.caddy:ro" -v "$PWD/outage.caddy:/etc/caddy/Caddyfile:ro" caddy:2-alpine
sleep 25
docker exec -i "$net-api" python - < verify.py || { docker logs --tail 8 "$net-api";docker logs --tail 3 "$net-edge";exit 1; }

