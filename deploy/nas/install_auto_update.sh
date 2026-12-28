#!/bin/sh
# Install or refresh the updater: sudo sh install_auto_update.sh <atlas> [<atlas> ...]
# The atlases are the ones the test opens before each switch. AI-written (Claude, 2026-12-27).
set -eu
[ "$(id -u)" = 0 ] || { echo "run this with sudo"; exit 1; }
[ $# -gt 0 ] || { echo "name at least one atlas for the test"; exit 1; }
cd "$(dirname "$0")"; PROJECT="$(pwd)"; TO="$(dirname "$PROJECT")/trappytv-updater"
case "$PROJECT $*" in *[!A-Za-z0-9_./\ -]*) echo "unusual characters in a path"; exit 1;; esac
[ -f .env ] || { echo "no .env here"; exit 1; }
CACHE="$(sed -n 's/^CACHE_DIR=//p' .env)"; [ -d "$CACHE" ] || { echo "CACHE_DIR in .env is not a folder"; exit 1; }
case "$CACHE" in *[!A-Za-z0-9_./-]*) echo "unusual characters in CACHE_DIR"; exit 1;; esac
mkdir -p "$TO"; chown root:root "$TO"; chmod 700 "$TO"
for f in auto_update.sh compose.yaml Dockerfile; do cp "$f" "$TO/$f"; chown root:root "$TO/$f"; chmod 600 "$TO/$f"; done
printf 'PROJECT="%s"\nTEST_ATLASES="%s"\nCACHE="%s"\n' "$PROJECT" "$*" "$CACHE" > "$TO/settings"; chmod 600 "$TO/settings"
echo "Installed. Schedule as root, every minute: sh $TO/auto_update.sh"
