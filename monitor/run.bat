@echo off
REM Daily monitor: scrape all stores, compute diff, open report.
cd /d "%~dp0"
python scrape.py
python diff.py
start "" "%~dp0reports\report.html"
