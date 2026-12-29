from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel

from tradebot.broker.models import BarInfo
from tradebot.indicators.ema import compute_ema


class SlopeDirection(StrEnum):
    UP = "up"
    DOWN = "down"
    FLAT = "flat"


class DualEmaSignal(BaseModel):
    index: int
    timestamp: datetime
    side: str  # "buy" | "sell"
    price: float
    fast_ema: float
    slow_ema: float
    slow_slope: float
    slope_direction: SlopeDirection
    stop_price: float | None = None
    reason: str


def evaluate_dual_ema_signals(
    bars: list[BarInfo],
    *,
    fast_period: int = 21,
    slow_period: int = 89,
    slope_lookback: int = 3,
    tolerance_pct: float = 0.15,
    stop_points: float = 20.0,
    cooldown_bars: int = 2,
) -> tuple[list[float | None], list[float | None], SlopeDirection, float, list[DualEmaSignal]]:
    """
    21/89 EMA pullback strategy:
      - When slow EMA (89) is sloped UP  -> BUY when price hits fast EMA (21), stop = price - stop_points.
      - When slow EMA (89) is sloped DOWN -> SELL when price hits fast EMA (21), stop = price + stop_points.
    """
    closes = [b.close for b in bars]
    fast_ema = compute_ema(closes, fast_period)
    slow_ema = compute_ema(closes, slow_period)
    signals: list[DualEmaSignal] = []

    tol = max(0.0, tolerance_pct) / 100.0
    lb = max(1, slope_lookback)
    last_signal_idx = -10_000

    latest_dir = SlopeDirection.FLAT
    latest_slope = 0.0

    for i in range(lb, len(bars)):
        f_val = fast_ema[i]
        s_now = slow_ema[i]
        s_prev = slow_ema[i - lb]
        if f_val is None or s_now is None or s_prev is None:
            continue

        slope = s_now - s_prev
        if slope > 0:
            direction = SlopeDirection.UP
        elif slope < 0:
            direction = SlopeDirection.DOWN
        else:
            direction = SlopeDirection.FLAT

        latest_dir = direction
        latest_slope = slope

        if i - last_signal_idx < max(1, cooldown_bars):
            continue

        bar = bars[i]
        upper = f_val * (1.0 + tol)
        lower = f_val * (1.0 - tol)
        hit_fast = bar.low <= upper and bar.high >= lower
        if not hit_fast or direction == SlopeDirection.FLAT:
            continue

        if direction == SlopeDirection.UP:
            stop_px = max(0.01, round(bar.close - stop_points, 4)) if stop_points > 0 else None
            signals.append(
                DualEmaSignal(
                    index=i,
                    timestamp=bar.timestamp,
                    side="buy",
                    price=bar.close,
                    fast_ema=f_val,
                    slow_ema=s_now,
                    slow_slope=round(slope, 4),
                    slope_direction=direction,
                    stop_price=stop_px,
                    reason=(
                        f"EMA({slow_period}) sloped UP ({slope:+.3f}) & price hit "
                        f"EMA({fast_period}) {f_val:.2f} -> BUY (stop {stop_points:g} pts)"
                    ),
                )
            )
            last_signal_idx = i
        elif direction == SlopeDirection.DOWN:
            stop_px = round(bar.close + stop_points, 4) if stop_points > 0 else None
            signals.append(
                DualEmaSignal(
                    index=i,
                    timestamp=bar.timestamp,
                    side="sell",
                    price=bar.close,
                    fast_ema=f_val,
                    slow_ema=s_now,
                    slow_slope=round(slope, 4),
                    slope_direction=direction,
                    stop_price=stop_px,
                    reason=(
                        f"EMA({slow_period}) sloped DOWN ({slope:+.3f}) & price hit "
                        f"EMA({fast_period}) {f_val:.2f} -> SELL"
                    ),
                )
            )
            last_signal_idx = i

    return fast_ema, slow_ema, latest_dir, round(latest_slope, 4), signals
