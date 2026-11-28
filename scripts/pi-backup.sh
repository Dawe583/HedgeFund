#!/bin/bash
# Pi database backup — runs on the Pi, on hedgefund-backup.timer (every 15
# minutes, design docs/design/deployment-and-access.md §7).
#
# What it does, in order:
#   1. Copies the live database through SQLite's online backup API
#      (python -m app.backup — the _sqlite_copy mechanism, never plain cp).
#   2. Rotates: hourly-for-a-day, daily-for-a-month. The newest copy is always
#      15 minutes or younger; older copies collapse to one per hour, and past
#      a day to one per day. Pre-migration .bak copies next to data.db are
#      exempt — they are not in this directory at all, and database.py's
#      never-delete rule is theirs alone.
#   3. Pushes the rotated copies off the Pi to the owner's Mac with rsync,
#      whenever the Mac answers SSH. The Mac sleeps; the requirement is a
#      recent copy, not a continuous one, so an unreachable Mac is a logged
#      skip, not a failure. The destination is user@host:path read from
#      HEDGEFUND_BACKUP_DEST in backend/.env (the same env file everything
#      else reads, §6).
#
# Everything lands in ~/hedgefund-backups/:
#   hourly/    data-<UTC date>-<UTC hour-minute>.db, one per hour past the first
#   daily/     data-<UTC date>.db, hard-linked from the first hourly of the day
#   stamp      epoch of the last copy — the ops check reads freshness from it
#   off-pi-stamp  epoch of the last successful push — same reason
#
# Copies are hard links where rotation permits: one inode, several names, so
# a day of hourlies costs one database of disk, not 24 (measured: data.db is
# ~6 MB, so even without links the card would not notice; links are simply free).
#
# Failure discipline: a failed local copy exits non-zero so the systemd unit
# shows failed and the ops check can say so. A failed off-Pi push exits zero —
# the copy that matters is already local, and a sleeping Mac must not mark the
# unit failed every fifteen minutes; the ops check watches off-pi-stamp instead.

set -euo pipefail
export PATH="$HOME/.local/bin:/usr/local/bin:/usr/bin:/bin"

REPO="$HOME/HedgeFund"
BACKEND="$REPO/backend"
ROOT="$HOME/hedgefund-backups"
HOURLY="$ROOT/hourly"
DAILY="$ROOT/daily"
mkdir -p "$HOURLY" "$DAILY"

log() { echo "$(date -u '+%Y-%m-%d %H:%M:%SZ') $*"; }

# --- 1. the copy -----------------------------------------------------------
# Named by UTC: the Pi's clock is the one every other Pi-side stamp uses.
now=$(date -u '+%Y%m%d-%H%M')
day=$(date -u '+%Y%m%d')
copy="$HOURLY/data-$now.db"

cd "$BACKEND"
if [ -f "$BACKEND/.env" ]; then
  # HEDGEFUND_BACKUP_DEST lives with every other secret/config in §6's file.
  set -a; . "$BACKEND/.env"; set +a
fi

if uv run --no-sync python -m app.backup "$copy"; then
  date -u +%s > "$ROOT/stamp"
  log "copied -> $copy ($(stat -c %s "$copy" 2>/dev/null || stat -f %z "$copy") bytes)"
else
  log "ERROR: the backup copy failed — local backup did not happen"
  exit 1
fi

# --- 2. rotation ------------------------------------------------------------
# Collapse the past hours to one copy each: within the current hour every
# 15-minute copy stays (the loss window), then the first copy of each older
# hour survives and the rest are removed. Deletion is unlinking one name of a
# hard-linked inode where a daily exists — the bytes survive in daily/.
current_hour=$(date -u '+%Y%m%d-%H')
declare -A kept_hour=()
for f in $(ls "$HOURLY"/data-*.db 2>/dev/null | sort); do
  name=$(basename "$f")
  hour=${name:5:11}   # data-YYYYMMDD-HHMM.db -> YYYYMMDD-HH
  if [ "$hour" = "$current_hour" ]; then
    continue          # inside the loss window: everything stays
  fi
  if [ -z "${kept_hour[$hour]:-}" ]; then
    kept_hour[$hour]=1
  else
    rm -f "$f"
  fi
done

# The first hourly of each UTC day becomes the daily (a hard link — the bytes
# are already there). Hourlies older than a day are then pruned, dailies older
# than a month as well.
for f in "$HOURLY"/data-*.db; do
  [ -e "$f" ] || continue
  name=$(basename "$f")
  fday=${name:5:8}
  if [ ! -e "$DAILY/data-$fday.db" ]; then
    ln "$f" "$DAILY/data-$fday.db" 2>/dev/null || cp --reflink=auto "$f" "$DAILY/data-$fday.db" 2>/dev/null || cp "$f" "$DAILY/data-$fday.db"
  fi
done
find "$HOURLY" -name 'data-*.db' -mmin +1440 -delete 2>/dev/null || true
find "$DAILY"  -name 'data-*.db' -mtime +31  -delete 2>/dev/null || true

# --- 3. off-Pi push ----------------------------------------------------------
# HEDGEFUND_BACKUP_DEST is rsync's remote target, e.g.
#   dawe@macbook.local:HedgeFund-backups/
# (or the Mac's tailnet name — the design's one-path rule applies here too:
# tailnet name canonical, LAN IP never written down).
dest="${HEDGEFUND_BACKUP_DEST:-}"
if [ -z "$dest" ]; then
  log "off-Pi push skipped: HEDGEFUND_BACKUP_DEST is not set in backend/.env"
  exit 0
fi
mac_ssh="${dest%%:*}"   # user@host ahead of the colon — the ssh target
if timeout 15 ssh -o BatchMode=yes -o ConnectTimeout=8 "$mac_ssh" true 2>/dev/null; then
  # The whole backup tree in one run, hourly/ and daily/ structure mirrored.
  # No --delete: the Pi prunes its own copies, and the Mac keeping more
  # history costs nothing while a prune-then-crash race would cost bytes.
  if rsync -az --timeout=60 -e "ssh -o BatchMode=yes" \
      --exclude='stamp' --exclude='off-pi-stamp' \
      "$ROOT/" "$dest" 2>/dev/null; then
    date -u +%s > "$ROOT/off-pi-stamp"
    log "off-Pi push done -> $dest"
  else
    log "WARN: rsync to $dest failed — copies are local only this round"
  fi
else
  log "off-Pi push skipped: $mac_ssh does not answer SSH (the Mac sleeps; next round tries again)"
fi
exit 0
