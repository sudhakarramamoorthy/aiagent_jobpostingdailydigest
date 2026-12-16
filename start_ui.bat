@echo off
cd /d "%~dp0"
echo Starting Job Digest Configuration Studio on http://127.0.0.1:8765 ...
start "" "http://127.0.0.1:8765"
".\.venv\Scripts\python.exe" web_app.py
pause
