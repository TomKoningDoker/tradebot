@echo off
setlocal
cd /d "%~dp0"

echo === TradeBot Windows Setup ===

where uv >nul 2>nul
if %errorlevel%==0 (
    echo Using uv to install dependencies...
    uv sync --python-preference only-system
    if errorlevel 1 (
        echo uv sync failed; trying standard python venv fallback...
        goto :pip_fallback
    )
    goto :env_setup
)

:pip_fallback
where python >nul 2>nul
if errorlevel 1 (
    echo ERROR: Python 3.12+ is required. Install from https://www.python.org/downloads/
    pause
    exit /b 1
)
echo Creating .venv with system Python...
python -m venv .venv
".venv\Scripts\python.exe" -m pip install --upgrade pip
".venv\Scripts\python.exe" -m pip install -e . pytest pytest-asyncio ruff
if errorlevel 1 (
    echo ERROR: Dependency installation failed.
    pause
    exit /b 1
)

:env_setup
if not exist ".env" (
    copy ".env.example" ".env" >nul
    echo Created .env from .env.example — add your Alpaca Paper API keys there.
)

echo Running tests to verify setup...
".venv\Scripts\python.exe" -m pytest -q
if errorlevel 1 (
    echo WARNING: Some tests failed. Check output above.
    pause
    exit /b 1
)

echo.
echo Setup complete!
echo  - Double-click TradeBot_TestSandbox.vbs to test immediately (no keys needed)
echo  - Add Alpaca Paper keys to .env, then double-click TradeBot.vbs
echo  - Run scripts\create_shortcuts.ps1 to add Desktop/Start Menu shortcuts
pause
