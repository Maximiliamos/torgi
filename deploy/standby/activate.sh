set -eu
case "$1" in *[!a-f0-9]*|'') exit 2;; esac
test "${#1}" = 32
exec 9>activate.lock
flock -n 9
dir=$PWD/$1
test -s "$dir/active.db"
mv "$dir/api.env" "$dir.env"
chown 65534:65534 "$dir" "$dir/active.db"
chmod 700 "$dir"
chmod 600 "$dir/active.db"
name=standby-$1
docker run -d --name "$name" --network bankrotai --memory 430m --cpus 0.8 \
 --read-only --tmpfs /tmp:rw,noexec,nosuid,size=48m --cap-drop ALL --security-opt no-new-privileges \
 --restart unless-stopped --env-file "$dir.env" --log-opt max-size=5m --log-opt max-file=2 \
 --mount type=bind,src="$dir",dst=/db --mount type=bind,src="$PWD/reserve.py",dst=/app/reserve.py,readonly \
 --health-cmd 'python -c "import urllib.request;urllib.request.urlopen(\"http://127.0.0.1:8000/health/ready\",timeout=5)"' \
 --health-interval 30s --health-retries 3 bankrotai-standby:1
check() {
 docker exec "$1" python -c 'import urllib.request,json; r=urllib.request.urlopen("http://127.0.0.1:8000/health/ready",timeout=5);assert r.headers["X-BankrotAI-Mode"]=="standby" and json.load(r)["status"]=="ready"'
}
ok=no
for n in $(seq 1 15); do
 if check "$name" 2>/dev/null; then ok=yes; break; fi
 sleep 2
done
if [ "$ok" != yes ]; then
 echo "Standby readiness failed"
 docker rm -f "$name"
 exit 1
fi
old=$(cat current 2>/dev/null || true)
if [ -n "$old" ]; then
 test "$(docker inspect -f '{{.Id}}' bankrotai-standby)" = "$(cat current.id)"
 docker rename bankrotai-standby "standby-$old"
fi
if ! docker rename "$name" bankrotai-standby; then
 if [ -n "$old" ]; then docker rename "standby-$old" bankrotai-standby; fi
 exit 1
fi
echo "$1" > current
docker inspect -f '{{.Id}}' bankrotai-standby > current.id
if [ -n "$old" ]; then
 docker stop -t 20 "standby-$old"
 docker rm "standby-$old"
fi
python3 - <<'PY'
import re,pathlib
p=pathlib.Path
for f in p('.').iterdir():
 if not re.fullmatch('[0-9a-f]{32}', f.name) or f.name==p('current').read_text().strip(): continue
 if not f.is_dir() or f.is_symlink(): continue
 if f.stat().st_mtime > __import__('time').time()-900:continue
 for part in ('active.db','active.db-shm','active.db-wal','api.env'):
  (f/part).unlink(missing_ok=True)
 f.with_suffix('.env').unlink(missing_ok=True)
 if not list(f.iterdir()):f.rmdir()
PY
