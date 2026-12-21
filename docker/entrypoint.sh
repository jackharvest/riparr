#!/bin/bash
# PID 1 in the container: does what systemd and install.sh do on the box.
#
#   - gives the web service the account it was asked for (PUID, PGID, UMASK) and the
#     groups that own the drive, and runs it without root;
#   - answers the install requests the service leaves in /run/riparr, as root, one at a
#     time. The service can ask; what runs is fixed here;
#   - puts back the tools those installs built, which live in /config because everything
#     else in the container is thrown away at the next update.
set -uo pipefail

PUID="${PUID:-1000}"
PGID="${PGID:-1000}"
UMASK="${UMASK:-022}"
PORT="${RIPARR_PORT:-9797}"
RUN=/run/riparr
KEEP=/config/tools

say() { echo "riparr: $*"; }

[ "$(id -u)" = 0 ] || {
  say "start the container as root and set PUID and PGID instead of using --user."
  say "Riparr itself doesn't run as root; only the part that installs MakeMKV does."
  exit 1; }
[[ "$PUID" =~ ^[0-9]+$ && "$PGID" =~ ^[0-9]+$ && "$UMASK" =~ ^[0-7]{3,4}$ ]] || {
  say "PUID and PGID have to be numbers and UMASK something like 022."; exit 1; }

# ── the account ──
sed -i "s|^riparr:.*|riparr:x:$PUID:$PGID::/config:/usr/sbin/nologin|" /etc/passwd
sed -i "s|^riparr:.*|riparr:x:$PGID:|" /etc/group

# --device keeps the numbers the host gave the drive, and "cdrom" is not the same number
# everywhere, so take the groups from the devices themselves.
GROUPS_ARG=(--clear-groups)
gids=""
for dev in /dev/sr* /dev/sg*; do
  [ -b "$dev" ] || [ -c "$dev" ] || continue
  gid=$(stat -c %g "$dev")
  [[ ",$gids," == *",$gid,"* ]] || gids="${gids:+$gids,}$gid"
  say "found $dev (group $gid)"
done
[ -n "$gids" ] && GROUPS_ARG=(--groups "$gids")
[ -n "$gids" ] || say "no drive was passed to the container; see docs/guide/09-docker.md"

as_user() { setpriv --reuid "$PUID" --regid "$PGID" "${GROUPS_ARG[@]}" --no-new-privs "$@"; }

# ── the folders ──
own() { [ "$(stat -c %u:%g "$1")" = "$PUID:$PGID" ] || chown "${@:2}" "$PUID:$PGID" "$1" \
        || say "could not give $1 to user $PUID"; }
# Emptied: an install cut short by a restart would otherwise look as if it were running.
rm -rf "$RUN"
mkdir -p "$RUN" /srv
own "$RUN"
mountpoint -q /config || say "nothing is mapped to /config: settings will be lost with this container"
mountpoint -q /library || say "nothing is mapped to /library"
own /config -R
# Without its own mapping staging goes beside the settings. Left inside the container it
# would fill Docker's own disk, which on Unraid is a small fixed file.
STAGING=/config/staging
if mountpoint -q /staging; then STAGING=/staging; own /staging; else as_user mkdir -p "$STAGING"; fi
ln -sfn "$STAGING" /srv/staging

# The same line install.sh writes: MakeMKV otherwise calls home before reading a disc.
as_user sh -c 'mkdir -p /config/.MakeMKV; f=/config/.MakeMKV/settings.conf
  [ -f "$f" ] || printf "app_UpdateEnabled = \"0\"\n" > "$f"'

# Home Assistant knows a box by this. A container has none of its own, and falling back to
# the hostname would make it a new device after every update.
as_user sh -c '[ -s /config/machine-id ] || tr -d - < /proc/sys/kernel/random/uuid > /config/machine-id'
cat /config/machine-id > /etc/machine-id

# ── tools that outlive the container ──
# Exactly these, by name. The copies belong to the service account, so they are linked
# rather than copied back over the system: only that account ever runs them.
MAKEMKV=(usr/bin/makemkvcon usr/bin/sdftool usr/bin/mmccextr usr/bin/mmgplsrv
         usr/lib/libmakemkv.so.1 usr/lib/libdriveio.so.0 usr/lib/libmmbd.so.0
         usr/share/MakeMKV/appdata.tar usr/share/MakeMKV/blues.jar
         usr/share/MakeMKV/blues.policy
         usr/local/lib/riparr/makemkv.version usr/local/lib/riparr/makemkv.eula)
DVDCSS=(usr/local/lib/libdvdcss.so.2)

keep() {
  local f
  for f in "$@"; do
    [ -e "/$f" ] || continue
    as_user mkdir -p "$KEEP/$(dirname "$f")" \
      && as_user cp -L "/$f" "$KEEP/$f.new" && as_user mv -f "$KEEP/$f.new" "$KEEP/$f" \
      || say "could not keep /$f in $KEEP"
  done
}

put_back() {
  local f
  for f in "$@"; do
    # A restarted container still has the originals.
    [ -f "$KEEP/$f" ] && { [ -L "/$f" ] || [ ! -e "/$f" ]; } || continue
    mkdir -p "/$(dirname "$f")"
    ln -sfn "$KEEP/$f" "/$f"
  done
  ldconfig
}

drop() { local f; for f in "$@"; do [ -L "/$f" ] && rm -f "/$f"; done; ldconfig; }

loads() { local out; out=$(as_user ldd "$1" 2>&1) && [[ "$out" != *"not found"* ]]; }

put_back "${MAKEMKV[@]}" "${DVDCSS[@]}"
if [ -e /usr/bin/makemkvcon ] && ! { loads /usr/lib/libmakemkv.so.1 && loads /usr/bin/makemkvcon; }; then
  # A newer image can carry newer libraries than the ones this was built against. The
  # licence was accepted when it was installed, so build it again rather than ask.
  say "MakeMKV was built for an older image; building it again"
  drop "${MAKEMKV[@]}"
  as_user touch "$RUN/makemkv.request"
fi
if [ -L /usr/local/lib/libdvdcss.so.2 ] && ! loads /usr/local/lib/libdvdcss.so.2; then
  drop "${DVDCSS[@]}"           # the service asks for a new one by itself
fi

# ── the requests ──
JOBS=$(nproc); [ "$JOBS" -gt 4 ] && JOBS=4
export RIPARR_MAKEMKV_JOBS=$JOBS
TOOLCHAIN=(build-essential pkg-config libssl-dev libexpat1-dev zlib1g-dev libavcodec-dev
           libavutil-dev libavformat-dev time meson ninja-build xz-utils)

serve() {
  export HOME=/root DEBIAN_FRONTEND=noninteractive
  local idle=0
  while sleep 1; do
    idle=$((idle + 1))
    if [ -e "$RUN/makemkv.request" ]; then
      rm -f "$RUN/makemkv.request"
      say "installing MakeMKV"
      if nice /usr/local/lib/riparr/makemkv-run.sh; then
        keep "${MAKEMKV[@]}"; rm -rf /root/makemkv; say "MakeMKV is installed"
      else
        say "MakeMKV did not install:"; tail -n 20 "$RUN/makemkv.log"
      fi
      idle=0
    fi
    if [ -e "$RUN/dvdtools.request" ]; then
      rm -f "$RUN/dvdtools.request"
      say "installing the DVD backup tools"
      nice /usr/local/lib/riparr/dvdtools-install.sh && keep "${DVDCSS[@]}" \
        || say "the DVD backup tools did not install; Settings > Ripping says why"
      idle=0
    fi
    if [ -e "$RUN/cdtools.request" ] || [ -e "$RUN/cdtools-ffmpeg.request" ]; then
      mv -f "$RUN/cdtools-ffmpeg.request" "$RUN/cdtools-ffmpeg.wanted" 2>/dev/null
      rm -f "$RUN/cdtools.request"
      say "installing the music CD tools"
      nice /usr/local/lib/riparr/cdtools-install.sh
      idle=0
    fi
    # The compiler takes half a gigabyte of Docker's disk. Give it back once nothing has
    # needed it for ten minutes.
    if [ "$idle" = 600 ] && dpkg -s build-essential >/dev/null 2>&1; then
      apt-mark auto "${TOOLCHAIN[@]}" >/dev/null 2>&1
      apt-get autoremove --purge -y -qq >/dev/null 2>&1
      rm -rf /var/lib/apt/lists/* /var/cache/apt/archives/*.deb
      say "removed the build tools"
    fi
  done
}

# ── go ──
APP=""
STOPPING=0
stop() { STOPPING=1; [ -n "$APP" ] && kill -TERM "$APP" 2>/dev/null; }
trap stop TERM INT

serve &
# No access log: the page asks for its status every second while a disc is in, and
# Docker keeps every line.
cd /opt/riparr/server
( umask "$UMASK"
  exec setpriv --reuid "$PUID" --regid "$PGID" "${GROUPS_ARG[@]}" --no-new-privs \
    env HOME=/config /opt/riparr/.venv/bin/python -m uvicorn riparr.main:app \
    --host 0.0.0.0 --port "$PORT" --no-access-log --timeout-graceful-shutdown 4 ) &
APP=$!
say "web interface on port $PORT, running as $PUID:$PGID"

# wait returns early when the trap runs, so ask again until the service is really gone.
rc=0
while kill -0 "$APP" 2>/dev/null; do wait "$APP"; rc=$?; done
[ "$STOPPING" = 1 ] && exit 0
exit "$rc"
