#!/bin/bash
# Starts Atlas for a public site from a live copy: its database, the server and
# the tunnel. The live copy is a clone in $ATLAS_LIVE/app, settings are in
# $ATLAS_LIVE/live.env and logs go to $ATLAS_LIVE/*.log. stop.sh stops it all.
set -e
LIVE="${ATLAS_LIVE:-$HOME/atlas-live}"
cd "$LIVE/app"
unset VIRTUAL_ENV

# by pid file. matching command text would also match any shell that mentions it
running() { [ -f "$LIVE/$1.pid" ] && kill -0 "$(cat "$LIVE/$1.pid")" 2>/dev/null; }
if running server || running tunnel || curl -s -o /dev/null http://127.0.0.1:8000/; then
  echo "already running. run stop.sh first"; exit 1
fi

# live settings: demo mode, the secret and the live database. they override
# app/.env, which only adds the API key
set -a; . "$LIVE/live.env"; set +a

open -ga Docker
until docker info >/dev/null 2>&1; do sleep 2; done
make up >/dev/null
make migrate >/dev/null

# caffeinate keeps the Mac from sleeping while the server runs. closing the lid still does
nohup caffeinate -is uv run atlas serve >> "$LIVE/server.log" 2>&1 &
echo $! > "$LIVE/server.pid"
until curl -s -o /dev/null http://127.0.0.1:8000/; do sleep 1; done

nohup cloudflared tunnel run atlas >> "$LIVE/tunnel.log" 2>&1 &
echo $! > "$LIVE/tunnel.pid"

echo "Atlas is running"
