#!/bin/bash
# Puts what is pushed live: pulls into the live copy, updates its dependencies,
# rebuilds the UI for /atlas and restarts. Migrations run on start
set -e
LIVE="${ATLAS_LIVE:-$HOME/atlas-live}"
HERE="$(cd "$(dirname "$0")" && pwd)"
cd "$LIVE/app"
unset VIRTUAL_ENV
export PATH="/opt/homebrew/opt/node@22/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"
git pull --ff-only
uv sync --locked --extra local
(cd web && npm ci --no-audit --no-fund)
make web BASE=/atlas/
"$HERE/stop.sh"
"$HERE/start.sh"
