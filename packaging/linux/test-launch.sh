#!/usr/bin/env bash
# Start the packaged Linux Preparer on a system that did not build it, and make it prove
# its window opened. Run as root inside a clean container; release.yml does, for each
# distribution the download is meant for.
#
#   test-launch.sh <riparr-preparer-linux-*.tar.gz>
#
# Only the package the README tells people to install goes on, plus a virtual display.
set -euo pipefail

install() {
  if command -v apt-get >/dev/null; then
    export DEBIAN_FRONTEND=noninteractive
    apt-get update -qq
    apt-get install -y -qq --no-install-recommends gir1.2-webkit2-4.1 xvfb xauth
  else
    dnf install -y -q webkit2gtk4.1 xorg-x11-server-Xvfb
  fi
}
install >/tmp/install.log 2>&1 || { cat /tmp/install.log; exit 1; }
. /etc/os-release
echo "on $PRETTY_NAME ($(uname -m))"

mkdir /tmp/app
tar xzf "$1" -C /tmp/app
cd "/tmp/app/Riparr Preparer"

# Launching only loads what the first screen needs. A library that is missing for the
# card write would show up on somebody's desk, so ask about every one of them.
bad=$(find . -name "*.so*" | while read -r f; do
  LD_LIBRARY_PATH="$PWD/_internal" ldd "$f" 2>&1 | grep "not found" | sed "s|^|$f: |"
done || true)
[ -z "$bad" ] || { echo "$bad"; exit 1; }
echo "ok  every library resolves"

# The version in the sidebar is painted from the first answer the page gets from Python,
# so it proves the web view, the page and the bridge between them.
want=$(sed -n 's/^VERSION = "\(.*\)"/\1/p' /src/tools/preparer/bridge.py)
rc=0
timeout -k 5 120 xvfb-run -a "./Riparr Preparer" --assets /tmp/build \
  --eval "'window says ' + document.querySelector('#ver').textContent" || rc=$?
cat /tmp/build/preparer-log.txt || true
[ "$rc" = 0 ] || { echo "the app exited with $rc"; exit 1; }
! grep -q "Traceback" /tmp/build/preparer-log.txt || exit 1
grep -qF "window says $want" /tmp/build/preparer-log.txt \
  || { echo "the window never showed its version"; exit 1; }
echo "ok  the window opened"
