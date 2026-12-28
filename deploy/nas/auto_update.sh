#!/bin/sh
# Deploy the newest commit of a GitHub branch. Runs on the NAS as root, from the
# DSM Task Scheduler (see README.md). AI-written (Claude, 2026-12-27).
#
# GitHub supplies the app only: app/, trappytv/, analysis/, requirements.* and
# smoke_test.py. This script, compose.yaml and Dockerfile are root-owned copies in
# this folder, so a push cannot change what the container may access. After editing
# those three in the repository, run install_auto_update.sh again.
#
# Scheduled every minute. It looks at GitHub every 5 minutes, or at once when the
# page's Update button has left a request in the cache folder; progress goes back
# to the page through the same folder.
#
# The new version is built and tested first; if either fails the running one stays.
set -u
umask 022
PATH="/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin:$PATH"
HERE="$(cd "$(dirname "$0")" && pwd)" || exit 1
REPO="Trappy-Scopes/trappytv"; BRANCH="nas-server"; TRIES=3
IMAGE="trappytv-server"; PROJECT=""; TEST_ATLASES=""; CACHE=""
. "$HERE/settings"                       # PROJECT (folder with .env), CACHE, TEST_ATLASES
LOG="$HERE/update.log"; STATE="$HERE/state"; WORK="$HERE/work"
mkdir -p "$STATE"; touch "$LOG"

say() { echo "$(date '+%Y-%m-%d %H:%M:%S') $*" | tee -a "$LOG"; }
# For the page: "<time> <busy|done> <text>". Renamed into place, because the container
# can write in that folder and root must not write through a link it left there.
tell() {
  echo "$(date +%s) $*" > "$STATE/status.new" && chmod 644 "$STATE/status.new" &&
    mv -fT "$STATE/status.new" "$CACHE/update-status"
}
compose() { docker-compose --project-directory "$PROJECT" -f "$HERE/compose.yaml" "$@"; }

exec 9> "$STATE/lock"
flock -n 9 || exit 0                     # the previous run is still busy

asked=""
if [ -e "$CACHE/update-request" ] || [ -L "$CACHE/update-request" ]; then
  asked=1; rm -f "$CACHE/update-request"; rm -f "$STATE/failed"
  tell busy "Checking GitHub"
elif [ -n "$(find "$STATE/checked" -mmin -4 2>/dev/null)" ]; then
  exit 0
fi
touch "$STATE/checked"
[ -e "$CACHE/update-status" ] || tell done "The updater is ready"

# The newest commit, from the address git itself uses (the API allows few requests).
sha="$(curl -fsS -m 30 --proto '=https' "https://github.com/$REPO.git/info/refs?service=git-upload-pack" 2>/dev/null |
  tr -d '\000' | sed -n "s#^[0-9a-f]\{4\}\([0-9a-f]\{40\}\) refs/heads/$BRANCH\$#\1#p")"
if [ -z "$sha" ]; then
  [ -e "$STATE/offline" ] || say "cannot read $BRANCH from GitHub; trying again every run"
  touch "$STATE/offline"; [ -n "$asked" ] && tell done "GitHub could not be reached"; exit 1
fi
rm -f "$STATE/offline"
if [ "$sha" = "$(cat "$STATE/done" 2>/dev/null)" ]; then
  [ -n "$asked" ] && tell done "Already the newest version"
  exit 0
fi
[ "$sha" = "$(cut -d' ' -f1 "$STATE/failed" 2>/dev/null)" ] || echo "$sha 0" > "$STATE/failed"
n="$(cut -d' ' -f2 "$STATE/failed")"
[ "$n" -ge "$TRIES" ] && exit 1          # wait for a new commit
n=$((n + 1)); echo "$sha $n" > "$STATE/failed"

[ "$(wc -l < "$LOG")" -gt 2000 ] && tail -n 1000 "$LOG" > "$LOG.new" && mv "$LOG.new" "$LOG"
short="$(echo "$sha" | cut -c1-7)"
say "$short: new commit, try $n of $TRIES"
fail() { say "$short: NOT DEPLOYED, $1; the running version stays"; tell done "Version $short was not installed: $1. The current version keeps running"; rm -rf "$WORK"; exit 1; }

tell busy "Downloading version $short"
rm -rf "$WORK"; mkdir -p "$WORK/src" "$WORK/build"
curl -fsSL -m 600 --proto '=https' -o "$WORK/src.tgz" "https://codeload.github.com/$REPO/tar.gz/$sha" || fail "download failed"
tar -xzf "$WORK/src.tgz" -C "$WORK/src" --strip-components=1 --no-same-owner || fail "bad archive"
S="$WORK/src"; B="$WORK/build"
mv "$S/deploy/nas/app" "$S/deploy/nas/requirements.txt" "$S/deploy/nas/requirements.lock" \
   "$S/deploy/nas/smoke_test.py" "$S/trappytv" "$S/analysis" "$B/" || fail "files missing"
[ -z "$(find "$B" -type l)" ] || fail "links are not allowed in the app files"
chmod -R a+rX "$B"
cp "$HERE/Dockerfile" "$B/Dockerfile"
for f in Dockerfile compose.yaml auto_update.sh; do
  cmp -s "$S/deploy/nas/$f" "$HERE/$f" || say "$short: note, $f differs from GitHub (the NAS's own copy is used)"
done

# A commit that changes only notes or docs needs no restart.
sum="$(cd "$B" && find . -type f -exec sha256sum {} + | sort -k2 | sha256sum | cut -d' ' -f1)"
if [ "$sum" = "$(cat "$STATE/content" 2>/dev/null)" ]; then
  say "$short: the app has not changed"; tell done "Already the newest version"; echo "$sha" > "$STATE/done"; rm -rf "$WORK"; exit 0
fi
echo "$short" > "$B/app/VERSION"         # shown on the page

tell busy "Building version $short"
docker build -t "$IMAGE:candidate" "$B" > "$HERE/build.log" 2>&1 || fail "the build failed (build.log)"
current="$(docker image inspect -f '{{.Id}}' "$IMAGE:latest" 2>/dev/null)"
oldest="$(docker image inspect -f '{{.Id}}' "$IMAGE:previous" 2>/dev/null)"
back() { [ -n "$current" ] && docker tag "$current" "$IMAGE:latest"; }
docker tag "$IMAGE:candidate" "$IMAGE:latest" || fail "could not tag the new version"
tell busy "Testing version $short"
# shellcheck disable=SC2086
if ! compose run --rm -T -v "$B/smoke_test.py:/smoke_test.py:ro" trappytv-server \
     python /smoke_test.py $TEST_ATLASES > "$HERE/test.log" 2>&1 || ! grep -q '^SMOKE-OK' "$HERE/test.log"; then
  back; fail "the test failed (test.log)"
fi

tell busy "Restarting with version $short"
compose up -d --no-build >> "$LOG" 2>&1
ok=""; for _ in 1 2 3 4 5 6 7 8 9 10 11 12; do
  sleep 5
  docker exec trappytv-server python -c "import urllib.request as u; u.urlopen('http://127.0.0.1:5006/liveness', timeout=4)" 2>/dev/null && ok=1 && break
done
if [ -z "$ok" ]; then
  back; compose up -d --no-build >> "$LOG" 2>&1
  say "$short: did not start, went back to the version before"; tell done "Version $short did not start; went back to the version before"; rm -rf "$WORK"; exit 1
fi
[ -n "$current" ] && docker tag "$current" "$IMAGE:previous"
docker rmi "$IMAGE:candidate" > /dev/null 2>&1
[ -n "$oldest" ] && [ "$oldest" != "$current" ] && docker rmi "$oldest" > /dev/null 2>&1
echo "$sum" > "$STATE/content"; echo "$sha" > "$STATE/done"; rm -f "$STATE/failed"
rm -rf "$WORK"
say "$short: DEPLOYED"; tell done "Version $short is installed"
