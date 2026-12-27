set -eu
cd /opt/bankrotai
test "$(docker inspect --format '{{.State.Health.Status}}' bankrotai-standby)" = healthy
if grep -q 'standby\*.caddy' Caddyfile; then exit 0; fi
test "$(grep -c 'reverse_proxy bankrotai-wstunnel:18080 {' Caddyfile)" = 2
cp -p Caddyfile standby/before-standby.caddy
install -m 644 standby/standby.caddy certs/standby.caddy
sed '/reverse_proxy bankrotai-wstunnel:18080 {/a\      import /etc/caddy/authorities/standby*.caddy' Caddyfile > certs/candidate.conf
docker exec bankrotai-caddy caddy validate --config /etc/caddy/authorities/candidate.conf --adapter caddyfile 2>&1 |tail -2
docker exec bankrotai-caddy caddy reload --config /etc/caddy/authorities/candidate.conf --adapter caddyfile
cat certs/candidate.conf > Caddyfile
rm certs/candidate.conf
sleep 5
docker exec bankrotai-caddy wget -qO- http://bankrotai-standby:8000/health/ready
docker exec bankrotai-caddy wget -qO- http://bankrotai-wstunnel:18080/health/ready

