@echo off
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" scripts\launch_app.py --demo
) else (
    uv run python scripts\launch_app.py --demo
)
