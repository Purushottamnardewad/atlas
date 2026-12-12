#!/bin/bash
# A copy of the live database, kept for a week. local.atlas.backup.plist runs it
# each night. Restore steps are in deploy/README.md
set -euo pipefail
LIVE="${ATLAS_LIVE:-$HOME/atlas-live}"
OUT="$LIVE/backups"
KEEP=7
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
# only you can read the copies
umask 077
mkdir -p "$OUT"
cd "$LIVE/app"
file="$OUT/atlas-$(date +%Y-%m-%d).dump"
# written beside the real name first, so a failed dump never replaces a good one
trap 'rm -f "$file.part"' EXIT
docker compose -p atlas-live exec -T db pg_dump -U atlas -Fc atlas > "$file.part"
mv "$file.part" "$file"
# the newest KEEP stay
ls -1t "$OUT"/atlas-*.dump | tail -n +$((KEEP + 1)) | while read -r old; do rm -f "$old"; done
echo "$(date '+%Y-%m-%d %H:%M') kept $(basename "$file"), $(du -h "$file" | cut -f1)"
