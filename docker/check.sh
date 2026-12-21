#!/usr/bin/env bash
# Start an image the way a person would, set it up through its web interface, throw the
# container away and check that a new one remembers. Needs Docker, curl and python3.
#
#   bash docker/check.sh riparr:latest
set -euo pipefail

IMAGE="${1:?which image?}"
NAME="riparr-check-$$"
DIR=$(mktemp -d)
URL=""

fail() { echo "FAIL  $*"; docker logs --tail 40 "$NAME" 2>&1 || true; exit 1; }
ok() { echo "ok    $*"; }
clean() {
  docker rm -f "$NAME" >/dev/null 2>&1 || true
  # What the container wrote belongs to its own account.
  docker run --rm --entrypoint sh -v "$DIR:/w" "$IMAGE" -c 'rm -rf /w/*' >/dev/null 2>&1 || true
  rm -rf "$DIR"
}
trap clean EXIT

start() {
  docker run -d --name "$NAME" -p 127.0.0.1::9797 -e PUID=1234 -e PGID=2345 \
    -v "$DIR/config:/config" -v "$DIR/media:/library" "$IMAGE" >/dev/null
  URL="http://$(docker port "$NAME" 9797/tcp | head -1)"
  for _ in $(seq 60); do
    curl -fs "$URL/api/setup/state" >/dev/null 2>&1 && return
    sleep 0.5
  done
  fail "it never answered"
}
call() {   # method path [json]; prints the body, whatever the status
  curl -s -b "$DIR/jar" -c "$DIR/jar" -X "$1" "$URL$2" \
    -H 'Content-Type: application/json' ${3:+-d "$3"}
}
want() {   # name, python expression over the answer `r`, answer
  python3 -c 'import json, sys; r = json.loads(sys.argv[2]); sys.exit(not eval(sys.argv[1]))' \
    "$2" "$3" && ok "$1" || fail "$1: $3"
}

mkdir "$DIR/config" "$DIR/media"
docker run --rm --entrypoint chown -v "$DIR:/w" "$IMAGE" 1234:2345 /w/config /w/media

start
want "it knows it is a container" 'r["container"]["library_mapped"]' "$(call GET /api/setup/state)"
who=$(docker exec "$NAME" sh -c 'stat -c %u:%g /proc/$(pgrep -f "uvicorn riparr" | head -1)')
[ "$who" = 1234:2345 ] && ok "the web service runs as PUID:PGID" || fail "it runs as $who"

want "an account" 'r["ok"]' "$(call POST /api/setup/user '{"username":"check","password":"check-the-image"}')"
want "a mapped folder as the library" 'r["ok"]' \
  "$(call POST /api/shares '{"host":"local","share":"library","path":""}')"
want "setup finishes" 'r["ok"]' "$(call POST /api/setup/complete)"
want "status answers" 'r["container"] and r["library"]["mounted"] and r["drives"] == []' \
  "$(call GET /api/status)"
want "restart is left to Docker" '"container" in r["detail"]' \
  "$(call POST /api/system/power '{"action":"reboot"}')"
want "so are updates" 'not r["ok"] and "container image" in r["message"]' \
  "$(call POST /api/update/install)"

t=$SECONDS
docker stop -t 30 "$NAME" >/dev/null
[ $((SECONDS - t)) -lt 15 ] && ok "it stops when asked" || fail "stopping took $((SECONDS - t)) s"
[ "$(docker inspect -f '{{.State.ExitCode}}' "$NAME")" = 0 ] && ok "and calls that a success" \
  || fail "exit code"
docker rm "$NAME" >/dev/null

start
want "a new container remembers the setup" 'r["has_users"] and r["complete"] and r["share"]' \
  "$(call GET /api/setup/state)"
want "and the sign-in" 'r["setup_complete"]' "$(call GET /api/status)"
echo "all good"
