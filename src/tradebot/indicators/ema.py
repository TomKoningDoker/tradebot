from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel

from tradebot.broker.models import BarInfo


class TriggerRule(StrEnum):
    TOUCH = "touch"
    CROSS = "cross"
    TOUCH_REVERSE = "touch_reverse"


class ActionMode(StrEnum):
    BOTH = "both"
    BUY_ONLY = "buy_only"
    SELL_ONLY = "sell_only"


class SizingMode(StrEnum):
    NOTIONAL = "notional"
    QTY = "qty"
    PCT_EQUITY = "pct_equity"


class SignalPoint(BaseModel):
    index: int
    timestamp: datetime
    side: str  # "buy" | "sell"
    price: float
    ema: float
    reason: str


def compute_ema(values: list[float], period: int) -> list[float | None]:
    """Compute standard SMA-seeded Exponential Moving Average."""
    if period < 1:
        raise ValueError("EMA period must be >= 1.")
    n = len(values)
    if n == 0:
        return []
    if n < period:
        return [None] * n

    result: list[float | None] = [None] * (period - 1)
    sma = sum(values[:period]) / period
    result.append(sma)
    k = 2.0 / (period + 1)
    ema = sma
    for price in values[period:]:
        ema = (price - ema) * k + ema
        result.append(ema)
    return result


def evaluate_ema_signals(
    bars: list[BarInfo],
    *,
    period: int = 21,
    trigger: TriggerRule = TriggerRule.TOUCH,
    action: ActionMode = ActionMode.BOTH,
    tolerance_pct: float = 0.15,
    cooldown_bars: int = 1,
) -> tuple[list[float | None], list[SignalPoint]]:
    """Evaluate EMA buy/sell signals across bars. Shared by live engine, chart & backtester."""
    closes = [b.close for b in bars]
    ema_series = compute_ema(closes, period)
    signals: list[SignalPoint] = []
    tol = max(0.0, tolerance_pct) / 100.0
    last_signal_idx = -10_000

    for i in range(1, len(bars)):
        ema_val = ema_series[i]
        prev_ema = ema_series[i - 1]
        if ema_val is None or prev_ema is None:
            continue
        if i - last_signal_idx < max(1, cooldown_bars):
            continue

        bar = bars[i]
        prev = bars[i - 1]
        side: str | None = None
        reason = ""

        if trigger == TriggerRule.CROSS:
            if prev.close <= prev_ema and bar.close > ema_val:
                side = "buy"
                reason = f"Close {bar.close:.2f} crossed above EMA({period}) {ema_val:.2f}"
            elif prev.close >= prev_ema and bar.close < ema_val:
                side = "sell"
                reason = f"Close {bar.close:.2f} crossed below EMA({period}) {ema_val:.2f}"
        else:
            upper = ema_val * (1.0 + tol)
            lower = ema_val * (1.0 - tol)
            touched = bar.low <= upper and bar.high >= lower
            if touched:
                if trigger == TriggerRule.TOUCH:
                    if bar.close >= ema_val and bar.close >= prev.close:
                        side = "buy"
                        reason = (
                            f"Price hit EMA({period}) {ema_val:.2f} and held bullish "
                            f"(close {bar.close:.2f})"
                        )
                    elif bar.close < ema_val and bar.close <= prev.close:
                        side = "sell"
                        reason = (
                            f"Price hit EMA({period}) {ema_val:.2f} and broke lower "
                            f"(close {bar.close:.2f})"
                        )
                elif trigger == TriggerRule.TOUCH_REVERSE:
                    if prev.close > ema_val and bar.low <= upper:
                        side = "buy"
                        reason = (
                            f"Pullback touched EMA({period}) {ema_val:.2f} support "
                            f"(low {bar.low:.2f})"
                        )
                    elif prev.close < ema_val and bar.high >= lower:
                        side = "sell"
                        reason = (
                            f"Rally touched EMA({period}) {ema_val:.2f} resistance "
                            f"(high {bar.high:.2f})"
                        )

        if side == "buy" and action == ActionMode.SELL_ONLY or side == "sell" and action == ActionMode.BUY_ONLY:
            side = None

        if side is not None:
            last_signal_idx = i
            signals.append(
                SignalPoint(
                    index=i,
                    timestamp=bar.timestamp,
                    side=side,
                    price=bar.close,
                    ema=ema_val,
                    reason=reason,
                )
            )

    return ema_series, signals
