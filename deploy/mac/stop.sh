#!/bin/bash
# Stops the tunnel, the server and the live database. A dev database is left alone
LIVE="${ATLAS_LIVE:-$HOME/atlas-live}"
# the server runs as caffeinate -> uv -> python, so stop the whole tree
stop_tree() {
  local child
  for child in $(pgrep -P "$1"); do stop_tree "$child"; done
  kill "$1" 2>/dev/null
}
for p in tunnel server; do
  [ -f "$LIVE/$p.pid" ] && stop_tree "$(cat "$LIVE/$p.pid")"
  rm -f "$LIVE/$p.pid"
done
cd "$LIVE/app" && set -a && . "$LIVE/live.env" && set +a && make down >/dev/null 2>&1
echo "Atlas is stopped"
