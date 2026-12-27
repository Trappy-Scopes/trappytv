#!/bin/sh
# Start the Panel server. Settings come from the environment (compose.yaml / .env).
# The cookie secret is read from PANEL_COOKIE_SECRET by Panel itself, so it never
# appears on the command line.
set -eu
# PUBLIC_ORIGIN may list several host:port values, comma-separated.
origins=""
for o in $(echo "${PUBLIC_ORIGIN}" | tr "," " "); do origins="$origins --allow-websocket-origin $o"; done
# LOGIN=off serves the page without a sign-in: everyone who can reach it can open the atlases.
auth="--basic-auth /secrets/credentials.json"
if [ "${LOGIN:-on}" = "off" ]; then auth=""; fi
# shellcheck disable=SC2086
exec panel serve /app/main.py --setup /app/server_setup.py \
  --port 5006 --address 0.0.0.0 \
  $auth \
  $origins \
  --use-xheaders \
  --num-procs 1 \
  --check-unused-sessions 10000 \
  --unused-session-lifetime 600000 \
  --liveness
