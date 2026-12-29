# TradeBot — Alpaca Trading Desk (Stocks, ETFs & Crypto)

Standalone Windows desktop application and FastAPI backend for paper/automated trading on **Alpaca**, with two isolated workspaces:
1. **Dashboard**: Generic parameterized EMA rules (Touch / Cross / Bounce), manual order ticket, positions, orders, live WebSocket log, and historical/synthetic backtester.
2. **21/89 EMA Strategy**: Focused strategy tab — buys when 89 EMA slopes up and price hits 21 EMA (with a configurable fixed point stop, default 20 pts), sells when 89 EMA slopes down and price hits 21 EMA.

## Quick Start (Windows)
1. **Prerequisite**: [Python 3.12+](https://www.python.org/downloads/) *(check "Add Python to PATH")*. Optional: [uv](https://docs.astral.sh/uv/) for faster installs.
2. **Unzip** the project folder anywhere on your PC (e.g. `C:\Users\<you>\Documents\TradeBot`).
3. **Run setup**: Double-click `setup.bat` — creates `.venv`, installs dependencies, copies `.env.example` → `.env`, and runs the test suite.
4. **Launch immediately in 24/7 Test Sandbox** *(no API keys needed)*:
   - Double-click **`TradeBot_TestSandbox.vbs`** — opens in a standalone **Brave** window (falls back to Edge/Chrome if Brave isn't found).
5. **Connect your own Alpaca Paper account**:
   - Create/log in at https://app.alpaca.markets → **Paper Trading** → **API Keys** → Generate New Keys.
   - Open `.env` in any text editor and paste your `ALPACA_API_KEY` and `ALPACA_SECRET_KEY`.
   - Verify: `.venv\Scripts\python.exe scripts\check_alpaca.py`
   - Double-click **`TradeBot.vbs`** to open connected to your Paper account.
6. **Optional Desktop / Start Menu shortcuts**:
   ```powershell
   powershell -ExecutionPolicy Bypass -File scripts\create_shortcuts.ps1
   ```

## Making Changes with Claude
Everything in this folder is plain, editable source code (no compiled binaries or Node build tools needed):
- Open this folder in **Claude Code** (or VS Code / Cursor with Claude). Claude automatically reads **`CLAUDE.md`** for full project context, architecture, and commands.
- **UI changes** (`src/tradebot/ui/`): Edit HTML/CSS/JS and refresh the window.
- **Backend changes** (`src/tradebot/`): Run `.venv\Scripts\python.exe -m uvicorn tradebot.main:app --reload` while developing (open `http://127.0.0.1:8000` in Brave) so Python edits reload automatically.
- **Verify changes**:
  ```powershell
  .venv\Scripts\python.exe -m pytest -v
  ```
- **Tip for collaborating**: Initialize git (`git init`) and push to a private GitHub repo if you want to sync changes back and forth easily (`.env` and local `.db` files are already in `.gitignore`).

## Safety Defaults
- Paper trading is ON by default (`ALPACA_PAPER=true`).
- All new rules start **Paused** and in **Dry-Run** mode (logs signals without sending orders) until you explicitly uncheck Dry-Run and enable them.
- Pre-trade risk limits (`RISK_MAX_ORDER_NOTIONAL`, `RISK_MAX_ORDER_QTY`) and an emergency **Kill Switch** protect all orders.
