#!/usr/bin/env bash
# Continuously snapshot + diff Grubhub availability.
# Usage: ./gh_watch.sh [interval_seconds]   default=600 (10 min)
set -e
cd "$(dirname "$0")"
INTERVAL="${1:-600}"
echo "gh_watch: interval ${INTERVAL}s.  Ctrl-C to stop."
while true; do
    python3 grubhub_snapshot.py
    python3 grubhub_diff.py
    sleep "$INTERVAL"
done
