from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta

from pydantic import BaseModel

from tradebot.broker.models import BarInfo
from tradebot.indicators.ema import SignalPoint, SizingMode, evaluate_ema_signals
from tradebot.storage.db import StrategyRule

TIMEFRAME_MINUTES: dict[str, int] = {
    "1Min": 1,
    "5Min": 5,
    "15Min": 15,
    "30Min": 30,
    "1Hour": 60,
    "4Hour": 240,
    "1Day": 1440,
}

SYMBOL_BASE_PRICES: dict[str, float] = {
    "GLD": 242.50,
    "SPY": 592.00,
    "QQQ": 518.00,
    "AAPL": 235.00,
    "NVDA": 142.00,
    "MSFT": 438.00,
    "BTC/USD": 48300.00,
    "ETH/USD": 2650.00,
}


class SimulatedTrade(BaseModel):
    entry_time: datetime
    exit_time: datetime
    entry_price: float
    exit_price: float
    qty: float
    pnl: float
    pnl_pct: float
    exit_reason: str


class SimulationResult(BaseModel):
    rule_id: str | None = None
    symbol: str
    timeframe: str
    ema_period: int
    data_source: str  # "alpaca" | "synthetic"
    bars_tested: int
    initial_equity: float
    final_equity: float
    total_pnl: float
    return_pct: float
    max_drawdown_pct: float
    total_trades: int
    winning_trades: int
    win_rate_pct: float
    trades: list[SimulatedTrade]
    signals: list[SignalPoint]


def generate_synthetic_bars(
    symbol: str,
    timeframe: str = "30Min",
    count: int = 120,
    *,
    seed_offset: int = 0,
    end_time: datetime | None = None,
) -> list[BarInfo]:
    """Generate deterministic oscillating OHLCV candles for offline/sandbox testing."""
    sym = symbol.strip().upper()
    base = SYMBOL_BASE_PRICES.get(sym)
    if base is None:
        base = 50.0 + (sum(ord(ch) for ch in sym) % 350)

    minutes = TIMEFRAME_MINUTES.get(timeframe, 30)
    end = (end_time or datetime.now(UTC)).replace(second=0, microsecond=0)
    start = end - timedelta(minutes=minutes * count)

    state = (sum(ord(c) * (idx + 7) for idx, c in enumerate(sym)) + seed_offset * 31 + minutes) % 2147483647
    if state <= 0:
        state = 12345

    def next_rand() -> float:
        nonlocal state
        state = (state * 16807) % 2147483647
        return (state - 1) / 2147483646.0

    vol = base * (0.0035 if minutes <= 30 else 0.007)
    price = base
    bars: list[BarInfo] = []
    for i in range(count):
        ts = start + timedelta(minutes=minutes * (i + 1))
        cycle = math.sin(i / 6.0) * vol * 1.15 + math.cos(i / 17.0) * vol * 0.5
        noise = (next_rand() - 0.49) * vol * 1.5
        open_p = price
        close_p = max(base * 0.5, open_p + cycle * 0.45 + noise)
        high_p = max(open_p, close_p) + next_rand() * vol * 0.65
        low_p = min(open_p, close_p) - next_rand() * vol * 0.65
        volume = round(1500.0 + next_rand() * 8500.0, 2)
        bars.append(
            BarInfo(
                timestamp=ts,
                open=round(open_p, 4),
                high=round(high_p, 4),
                low=round(low_p, 4),
                close=round(close_p, 4),
                volume=volume,
                vwap=round((high_p + low_p + close_p) / 3.0, 4),
            )
        )
        price = close_p
    return bars


def run_backtest(
    rule: StrategyRule,
    bars: list[BarInfo],
    *,
    initial_equity: float = 100_000.0,
    data_source: str = "alpaca",
) -> SimulationResult:
    """Replay a StrategyRule bar-by-bar over historical or synthetic candles."""
    _, signals = evaluate_ema_signals(
        bars,
        period=rule.ema_period,
        trigger=rule.trigger_rule,
        action=rule.action_mode,
        tolerance_pct=rule.tolerance_pct,
        cooldown_bars=rule.cooldown_bars,
    )
    signal_by_idx = {s.index: s for s in signals}

    equity = initial_equity
    peak_equity = initial_equity
    max_dd = 0.0
    trades: list[SimulatedTrade] = []

    pos_qty = 0.0
    entry_price = 0.0
    entry_time: datetime | None = None

    for i, bar in enumerate(bars):
        # 1) Check stop-loss / take-profit while holding a position
        if pos_qty > 0.0 and entry_time is not None:
            sl_hit = rule.stop_loss_pct > 0 and bar.low <= entry_price * (1.0 - rule.stop_loss_pct / 100.0)
            tp_hit = rule.take_profit_pct > 0 and bar.high >= entry_price * (1.0 + rule.take_profit_pct / 100.0)
            if sl_hit or tp_hit:
                exit_price = (
                    entry_price * (1.0 - rule.stop_loss_pct / 100.0)
                    if sl_hit
                    else entry_price * (1.0 + rule.take_profit_pct / 100.0)
                )
                pnl = (exit_price - entry_price) * pos_qty
                equity += pnl
                trades.append(
                    SimulatedTrade(
                        entry_time=entry_time,
                        exit_time=bar.timestamp,
                        entry_price=round(entry_price, 4),
                        exit_price=round(exit_price, 4),
                        qty=round(pos_qty, 6),
                        pnl=round(pnl, 2),
                        pnl_pct=round(((exit_price / entry_price) - 1.0) * 100.0, 2),
                        exit_reason="stop_loss" if sl_hit else "take_profit",
                    )
                )
                pos_qty = 0.0
                entry_price = 0.0
                entry_time = None

        # 2) Process EMA signal on this bar
        sig = signal_by_idx.get(i)
        if sig is not None:
            if sig.side == "buy" and pos_qty == 0.0 and bar.close > 0:
                if rule.sizing_mode == SizingMode.QTY:
                    qty = rule.order_amount
                elif rule.sizing_mode == SizingMode.PCT_EQUITY:
                    notional = equity * (rule.order_amount / 100.0)
                    qty = notional / bar.close
                else:
                    qty = rule.order_amount / bar.close
                if qty > 0:
                    pos_qty = qty
                    entry_price = bar.close
                    entry_time = bar.timestamp
            elif sig.side == "sell" and pos_qty > 0.0 and entry_time is not None:
                exit_price = bar.close
                pnl = (exit_price - entry_price) * pos_qty
                equity += pnl
                trades.append(
                    SimulatedTrade(
                        entry_time=entry_time,
                        exit_time=bar.timestamp,
                        entry_price=round(entry_price, 4),
                        exit_price=round(exit_price, 4),
                        qty=round(pos_qty, 6),
                        pnl=round(pnl, 2),
                        pnl_pct=round(((exit_price / entry_price) - 1.0) * 100.0, 2),
                        exit_reason="ema_sell_signal",
                    )
                )
                pos_qty = 0.0
                entry_price = 0.0
                entry_time = None

        mark_equity = equity + ((bar.close - entry_price) * pos_qty if pos_qty > 0 else 0.0)
        peak_equity = max(peak_equity, mark_equity)
        if peak_equity > 0:
            max_dd = max(max_dd, ((peak_equity - mark_equity) / peak_equity) * 100.0)

    # Mark-to-market any open position at final bar
    if pos_qty > 0.0 and bars and entry_time is not None:
        last = bars[-1]
        pnl = (last.close - entry_price) * pos_qty
        equity += pnl
        trades.append(
            SimulatedTrade(
                entry_time=entry_time,
                exit_time=last.timestamp,
                entry_price=round(entry_price, 4),
                exit_price=round(last.close, 4),
                qty=round(pos_qty, 6),
                pnl=round(pnl, 2),
                pnl_pct=round(((last.close / entry_price) - 1.0) * 100.0, 2),
                exit_reason="end_of_window",
            )
        )

    total_pnl = equity - initial_equity
    winning = sum(1 for t in trades if t.pnl > 0)
    win_rate = (winning / len(trades) * 100.0) if trades else 0.0

    return SimulationResult(
        rule_id=rule.id,
        symbol=rule.symbol,
        timeframe=rule.timeframe,
        ema_period=rule.ema_period,
        data_source=data_source,
        bars_tested=len(bars),
        initial_equity=round(initial_equity, 2),
        final_equity=round(equity, 2),
        total_pnl=round(total_pnl, 2),
        return_pct=round((total_pnl / initial_equity) * 100.0, 2) if initial_equity else 0.0,
        max_drawdown_pct=round(max_dd, 2),
        total_trades=len(trades),
        winning_trades=winning,
        win_rate_pct=round(win_rate, 1),
        trades=trades,
        signals=signals,
    )
