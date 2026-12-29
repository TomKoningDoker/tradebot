# CLAUDE.md — TradeBot Project Guide

This is a local **Alpaca brokerage trading bot** (Stocks/ETFs + Crypto) with a FastAPI backend, SQLite persistence, and a standalone desktop web UI (launched in Brave/Edge/Chrome `--app` mode — no Node.js required).

## Key Design Decisions
- **Pure-Python + Async HTTP/WS (no `alpaca-py`, `numpy`, or `pandas`)**: `AlpacaBrokerClient` calls Alpaca Trading v2, Stock Data v2, Crypto Data v1beta3, and Trade Updates WebSocket directly via `httpx` + `websockets`. This avoids Windows Application Control blocking unsigned `numpy` DLLs and keeps FastAPI non-blocking.
- **No Node.js build step**: Frontend is self-contained vanilla HTML/CSS/JS (`src/tradebot/ui/`) served directly by FastAPI at `/` and `/static`. Edit files and refresh (bump `?v=` query strings in `index.html` if cached).
- **Safety defaults**:
  - `ALPACA_PAPER=true` and `ALLOW_LIVE_TRADING=false` by default (`config.py` blocks live trading unless both are explicitly changed).
  - All automated and manual orders pass through `RiskGuard` (`src/tradebot/risk/guard.py`) enforcing max notional, max qty, symbol allow/block lists, and Kill Switch.
  - Rules default to `dry_run=true` and `enabled=false`.
  - Never commit `.env` or `data/*.db`.

## Project Layout
```text
src/tradebot/
├── main.py                    # FastAPI app factory, lifespan, CORS, error handlers, UI static mount
├── config.py                  # Pydantic Settings (.env), safety guards, APP_BROWSER setting
├── broker/
│   ├── client.py              # Async Alpaca REST client (account, clock, positions, orders, quotes, bars, cached asset search)
│   ├── stream.py              # Alpaca trade_updates WebSocket listener with reconnect backoff
│   ├── sandbox.py             # In-memory simulated broker for 24/7 Test Sandbox (--demo)
│   ├── models.py              # Pydantic schemas (stocks + crypto)
│   └── exceptions.py          # BrokerError / Auth / NotFound / NotConfigured / RiskRejectedError
├── risk/guard.py              # Pre-trade RiskGuard & Kill Switch
├── indicators/
│   ├── ema.py                 # Pure-Python SMA-seeded EMA + generic Touch/Cross/Bounce signals
│   └── dual_ema.py            # Dedicated 21/89 EMA slope-filter + fixed point-stop signal engine
├── storage/
│   ├── db.py                  # SQLite store for generic strategy_rules + activity_logs
│   └── dual_ema_store.py      # Isolated SQLite table (dual_ema_rules) for 21/89 strategy
├── engine/
│   ├── base.py                # Strategy ABC + BotEngine lifecycle + guarded order submission
│   ├── rule_runner.py         # MultiRuleEmaStrategy + chronological bar fetcher
│   ├── dual_ema_runner.py     # Independent runner + point-stop backtester for 21/89 EMA tab
│   └── simulator.py           # Historical/synthetic bar generator + generic EMA backtester
├── api/
│   ├── deps.py                # AppContainer DI
│   ├── routes_account.py      # GET /api/v1/account, /clock
│   ├── routes_positions.py    # GET/DELETE /api/v1/positions
│   ├── routes_orders.py       # GET/POST/DELETE /api/v1/orders
│   ├── routes_market.py       # GET /api/v1/market/assets, /quote/{sym}, /bars/{sym}, /indicators/{sym}
│   ├── routes_bot.py          # Bot start/stop/status + Risk status & Kill Switch
│   ├── routes_strategies.py   # Generic EMA rules CRUD, evaluate, simulate, logs, sandbox/tick
│   ├── routes_dual_ema.py     # Separate /api/v1/dual-ema/* routes (rules, chart, evaluate, simulate)
│   └── ws.py                  # WebSocket UpdateHub (/api/v1/ws/updates)
└── ui/
    ├── index.html             # Top view switcher: "Dashboard" vs "21/89 EMA Strategy"
    ├── styles.css             # Dark/light themed desktop layout
    ├── app.js                 # Dashboard logic (generic rules, orders, positions, backtest, WS)
    └── dual_ema.js            # Isolated logic for the 21/89 EMA Strategy tab
scripts/
├── launch_app.py              # Starts uvicorn + opens Brave/Edge/Chrome in --app standalone window
├── check_alpaca.py            # Live Alpaca paper API connectivity smoke test
└── create_shortcuts.ps1       # Creates Desktop & Start Menu shortcuts on Windows
tests/                         # pytest suite (100% runnable without API keys)
```

## Common Commands (Windows)
Prefer `python -m ...` over `.venv\Scripts\*.exe` shims if Windows Application Control is enabled:
```powershell
# Install / sync environment (or run setup.bat)
uv sync --python-preference only-system

# Run tests & linter
.venv\Scripts\python.exe -m pytest -v
uv run ruff check src tests scripts

# Run standalone app (Brave preferred via APP_BROWSER=auto)
.venv\Scripts\python.exe scripts\launch_app.py           # Live Alpaca Paper
.venv\Scripts\python.exe scripts\launch_app.py --demo    # 24/7 Local Test Sandbox

# Dev server with auto-reload (headless, open http://127.0.0.1:8000 in Brave)
.venv\Scripts\python.exe -m uvicorn tradebot.main:app --reload

# Verify Alpaca credentials in .env
.venv\Scripts\python.exe scripts\check_alpaca.py
```

## Extending the App
- **New strategy tab**: Follow the isolated pattern used by `21/89 EMA Strategy` (`indicators/dual_ema.py`, `storage/dual_ema_store.py`, `engine/dual_ema_runner.py`, `api/routes_dual_ema.py`, `ui/dual_ema.js`) so existing tabs remain unaffected.
- **Crypto vs Stocks**: Crypto symbols contain `/` (e.g. `BTC/USD`). `OrderRequest` requires `gtc` or `ioc` for crypto, and `normalize_position_symbol()` strips `/` for Alpaca's `/v2/positions/{symbol}` endpoint.
- **Testing changes**: Always run `.venv\Scripts\python.exe -m pytest -v` and `ruff check` after edits.
