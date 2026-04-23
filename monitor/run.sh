#!/usr/bin/env bash
# Daily monitor: scrape all stores, compute diff, open report.
# macOS / Linux counterpart to run.bat
set -e
cd "$(dirname "$0")"
python3 scrape.py
python3 diff.py
# Open the report in the default browser (open on macOS, xdg-open on Linux)
if command -v open >/dev/null 2>&1; then
    open reports/report.html
elif command -v xdg-open >/dev/null 2>&1; then
    xdg-open reports/report.html
fi
