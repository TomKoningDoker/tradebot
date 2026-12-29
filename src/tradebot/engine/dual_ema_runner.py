from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel

from tradebot.broker.client import AlpacaBrokerClient, normalize_position_symbol
from tradebot.broker.exceptions import BrokerError, BrokerNotFoundError, RiskRejectedError
from tradebot.broker.models import (
    AssetClass,
    BarInfo,
    OrderRequest,
    OrderSide,
    OrderType,
    PositionInfo,
    TimeInForce,
)
from tradebot.engine.base import BotEngine
from tradebot.engine.rule_runner import fetch_recent_bars
from tradebot.engine.simulator import SimulatedTrade
from tradebot.indicators.dual_ema import (
    DualEmaSignal,
    SlopeDirection,
    evaluate_dual_ema_signals,
)
from tradebot.indicators.ema import SizingMode
from tradebot.storage.db import Store
from tradebot.storage.dual_ema_store import DualEmaRule, DualEmaStore

if TYPE_CHECKING:
    from tradebot.api.ws import UpdateHub

logger = logging.getLogger(__name__)


class DualEmaEvaluation(BaseModel):
    rule_id: str
    symbol: str
    timeframe: str
    fast_ema_period: int
    slow_ema_period: int
    evaluated_at: datetime
    bar_timestamp: datetime | None = None
    last_price: float | None = None
    fast_ema_value: float | None = None
    slow_ema_value: float | None = None
    slope_direction: SlopeDirection = SlopeDirection.FLAT
    slow_slope: float = 0.0
    stop_price: float | None = None
    signal: DualEmaSignal | None = None
    action_taken: str
    order_id: str | None = None
    dry_run: bool
    message: str


class DualEmaSimResult(BaseModel):
    rule_id: str | None = None
    symbol: str
    timeframe: str
    fast_ema_period: int
    slow_ema_period: int
    stop_points: float
    data_source: str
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
    signals: list[DualEmaSignal]


def run_dual_ema_backtest(
    rule: DualEmaRule,
    bars: list[BarInfo],
    *,
    initial_equity: float = 100_000.0,
    data_source: str = "alpaca",
) -> DualEmaSimResult:
    """Replay the 21/89 EMA slope + point-stop rule bar-by-bar."""
    _, _, _, _, signals = evaluate_dual_ema_signals(
        bars,
        fast_period=rule.fast_ema_period,
        slow_period=rule.slow_ema_period,
        slope_lookback=rule.slope_lookback,
        tolerance_pct=rule.tolerance_pct,
        stop_points=rule.stop_points,
        cooldown_bars=rule.cooldown_bars,
    )
    sig_by_idx = {s.index: s for s in signals}

    equity = initial_equity
    peak = initial_equity
    max_dd = 0.0
    trades: list[SimulatedTrade] = []

    pos_side: str | None = None  # "long" | "short"
    pos_qty = 0.0
    entry_price = 0.0
    entry_time: datetime | None = None

    def _size_qty(price: float) -> float:
        if price <= 0:
            return 0.0
        if rule.sizing_mode == SizingMode.QTY:
            return rule.order_amount
        if rule.sizing_mode == SizingMode.PCT_EQUITY:
            return (equity * (rule.order_amount / 100.0)) / price
        return rule.order_amount / price

    def _close_pos(exit_price: float, exit_time: datetime, reason: str) -> None:
        nonlocal equity, pos_side, pos_qty, entry_price, entry_time
        if pos_side is None or pos_qty <= 0 or entry_time is None:
            return
        pnl = (
            (exit_price - entry_price) * pos_qty
            if pos_side == "long"
            else (entry_price - exit_price) * pos_qty
        )
        pnl_pct = (
            ((exit_price / entry_price) - 1.0) * 100.0
            if pos_side == "long"
            else ((entry_price / exit_price) - 1.0) * 100.0
        )
        equity += pnl
        trades.append(
            SimulatedTrade(
                entry_time=entry_time,
                exit_time=exit_time,
                entry_price=round(entry_price, 4),
                exit_price=round(exit_price, 4),
                qty=round(pos_qty, 6),
                pnl=round(pnl, 2),
                pnl_pct=round(pnl_pct, 2),
                exit_reason=reason,
            )
        )
        pos_side = None
        pos_qty = 0.0
        entry_price = 0.0
        entry_time = None

    for i, bar in enumerate(bars):
        # 1) Check fixed point stop-loss while in a position
        if pos_side == "long" and rule.stop_points > 0:
            stop_px = entry_price - rule.stop_points
            if bar.low <= stop_px:
                _close_pos(max(0.01, stop_px), bar.timestamp, f"stop_loss_{rule.stop_points:g}pt")
        elif pos_side == "short" and rule.stop_points > 0:
            stop_px = entry_price + rule.stop_points
            if bar.high >= stop_px:
                _close_pos(stop_px, bar.timestamp, f"short_stop_{rule.stop_points:g}pt")

        # 2) Process 21/89 EMA signal
        sig = sig_by_idx.get(i)
        if sig is not None:
            if sig.side == "buy":
                if pos_side == "short":
                    _close_pos(bar.close, bar.timestamp, "ema_buy_cover")
                if pos_side is None:
                    qty = _size_qty(bar.close)
                    if qty > 0:
                        pos_side = "long"
                        pos_qty = qty
                        entry_price = bar.close
                        entry_time = bar.timestamp
            elif sig.side == "sell":
                if pos_side == "long":
                    _close_pos(bar.close, bar.timestamp, "ema89_down_ema21_hit")
                if pos_side is None and rule.allow_short:
                    qty = _size_qty(bar.close)
                    if qty > 0:
                        pos_side = "short"
                        pos_qty = qty
                        entry_price = bar.close
                        entry_time = bar.timestamp

        unrealized = 0.0
        if pos_side == "long":
            unrealized = (bar.close - entry_price) * pos_qty
        elif pos_side == "short":
            unrealized = (entry_price - bar.close) * pos_qty
        mark = equity + unrealized
        peak = max(peak, mark)
        if peak > 0:
            max_dd = max(max_dd, ((peak - mark) / peak) * 100.0)

    if pos_side is not None and bars:
        _close_pos(bars[-1].close, bars[-1].timestamp, "end_of_window")

    total_pnl = equity - initial_equity
    winning = sum(1 for t in trades if t.pnl > 0)
    win_rate = (winning / len(trades) * 100.0) if trades else 0.0
    return DualEmaSimResult(
        rule_id=rule.id,
        symbol=rule.symbol,
        timeframe=rule.timeframe,
        fast_ema_period=rule.fast_ema_period,
        slow_ema_period=rule.slow_ema_period,
        stop_points=rule.stop_points,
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


class DualEmaRunner:
    """Independent background runner for 21/89 EMA Pullback rules."""

    def __init__(
        self,
        *,
        engine: BotEngine,
        dual_store: DualEmaStore,
        log_store: Store,
        hub: UpdateHub,
        interval_seconds: float = 15.0,
    ) -> None:
        self._engine = engine
        self._dual_store = dual_store
        self._log_store = log_store
        self._hub = hub
        self._interval = interval_seconds
        self._stop_event = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self._last_acted_bar: dict[str, datetime] = {}

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    def ensure_running_if_needed(self) -> None:
        any_enabled = any(r.enabled for r in self._dual_store.list_rules())
        if any_enabled and not self.running:
            self._stop_event.clear()
            self._task = asyncio.create_task(self._loop(), name="dual-ema-runner")

    async def stop(self) -> None:
        self._stop_event.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    async def _loop(self) -> None:
        while not self._stop_event.is_set():
            rules = [r for r in self._dual_store.list_rules() if r.enabled]
            if not rules:
                break
            for rule in rules:
                try:
                    await self.evaluate_rule(rule)
                except Exception as exc:  # noqa: BLE001
                    logger.warning("21/89 EMA rule '%s' error: %s", rule.name, exc)
                    await self._log(
                        event_type="dual_ema_error",
                        level="error",
                        rule_id=rule.id,
                        symbol=rule.symbol,
                        message=f"21/89 EMA error for {rule.symbol}: {exc}",
                    )
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=self._interval)
            except TimeoutError:
                pass

    async def evaluate_rule(
        self,
        rule: DualEmaRule,
        *,
        manual_trigger: bool = False,
    ) -> DualEmaEvaluation:
        now = datetime.now(UTC)
        fetch_count = min(1000, max(260, rule.slow_ema_period * 3 + 40))
        bars = await fetch_recent_bars(
            self._engine.broker,
            symbol=rule.symbol,
            timeframe=rule.timeframe,
            limit=fetch_count,
            asset_class=rule.asset_class,
        )
        min_bars = rule.slow_ema_period + rule.slope_lookback + 2
        if len(bars) < min_bars:
            msg = f"Need at least {min_bars} bars for EMA({rule.slow_ema_period}); got {len(bars)}."
            await self._log(
                event_type="dual_ema_eval",
                level="warning",
                rule_id=rule.id,
                symbol=rule.symbol,
                message=msg,
            )
            return DualEmaEvaluation(
                rule_id=rule.id,
                symbol=rule.symbol,
                timeframe=rule.timeframe,
                fast_ema_period=rule.fast_ema_period,
                slow_ema_period=rule.slow_ema_period,
                evaluated_at=now,
                action_taken="skipped",
                dry_run=rule.dry_run,
                message=msg,
            )

        eval_bars = bars[:-1] if (rule.on_candle_close and len(bars) > min_bars) else bars
        fast_series, slow_series, slope_dir, slow_slope, signals = evaluate_dual_ema_signals(
            eval_bars,
            fast_period=rule.fast_ema_period,
            slow_period=rule.slow_ema_period,
            slope_lookback=rule.slope_lookback,
            tolerance_pct=rule.tolerance_pct,
            stop_points=rule.stop_points,
            cooldown_bars=rule.cooldown_bars,
        )
        last_bar = eval_bars[-1]
        last_fast = fast_series[-1]
        last_slow = slow_series[-1]
        latest_sig = signals[-1] if (signals and signals[-1].index == len(eval_bars) - 1) else None
        computed_stop = (
            max(0.01, round(last_bar.close - rule.stop_points, 4))
            if (slope_dir == SlopeDirection.UP and rule.stop_points > 0)
            else (
                round(last_bar.close + rule.stop_points, 4)
                if (slope_dir == SlopeDirection.DOWN and rule.stop_points > 0)
                else None
            )
        )

        # 1) Check fixed point stop-loss on open position
        position = await self._get_open_position(self._engine.broker, rule.symbol)
        if position is not None and rule.stop_points > 0 and position.avg_entry_price > 0:
            is_long = position.qty > 0
            stop_hit = (
                (last_bar.close <= position.avg_entry_price - rule.stop_points)
                if is_long
                else (last_bar.close >= position.avg_entry_price + rule.stop_points)
            )
            if stop_hit:
                reason = (
                    f"{rule.stop_points:g}-point stop hit "
                    f"(entry {position.avg_entry_price:.2f}, close {last_bar.close:.2f})"
                )
                return await self._exit_position(
                    rule,
                    position=position,
                    bar=last_bar,
                    fast_val=last_fast,
                    slow_val=last_slow,
                    slope_dir=slope_dir,
                    slow_slope=slow_slope,
                    stop_price=computed_stop,
                    reason=reason,
                    now=now,
                )

        if latest_sig is None:
            msg = (
                f"{rule.symbol} ({rule.timeframe}) Close ${last_bar.close:.2f} | "
                f"EMA({rule.fast_ema_period}) ${last_fast:.2f} | "
                f"EMA({rule.slow_ema_period}) ${last_slow:.2f} ({slope_dir.value.upper()} {slow_slope:+.3f}) — no hit."
                if last_fast is not None and last_slow is not None
                else f"{rule.symbol} evaluated — no trigger."
            )
            if manual_trigger:
                await self._log(
                    event_type="dual_ema_eval",
                    rule_id=rule.id,
                    symbol=rule.symbol,
                    message=msg,
                )
            return DualEmaEvaluation(
                rule_id=rule.id,
                symbol=rule.symbol,
                timeframe=rule.timeframe,
                fast_ema_period=rule.fast_ema_period,
                slow_ema_period=rule.slow_ema_period,
                evaluated_at=now,
                bar_timestamp=last_bar.timestamp,
                last_price=last_bar.close,
                fast_ema_value=last_fast,
                slow_ema_value=last_slow,
                slope_direction=slope_dir,
                slow_slope=slow_slope,
                stop_price=computed_stop,
                signal=None,
                action_taken="hold",
                dry_run=rule.dry_run,
                message=msg,
            )

        if not manual_trigger and self._last_acted_bar.get(rule.id) == last_bar.timestamp:
            return DualEmaEvaluation(
                rule_id=rule.id,
                symbol=rule.symbol,
                timeframe=rule.timeframe,
                fast_ema_period=rule.fast_ema_period,
                slow_ema_period=rule.slow_ema_period,
                evaluated_at=now,
                bar_timestamp=last_bar.timestamp,
                last_price=last_bar.close,
                fast_ema_value=last_fast,
                slow_ema_value=last_slow,
                slope_direction=slope_dir,
                slow_slope=slow_slope,
                stop_price=latest_sig.stop_price,
                signal=latest_sig,
                action_taken="already_acted",
                dry_run=rule.dry_run,
                message=f"Already acted on candle {last_bar.timestamp.isoformat()}.",
            )
        self._last_acted_bar[rule.id] = last_bar.timestamp

        if rule.dry_run:
            msg = f"[DRY-RUN 21/89] {latest_sig.side.upper()} {rule.symbol}: {latest_sig.reason}"
            await self._log(
                event_type="dual_ema_dry_run",
                rule_id=rule.id,
                symbol=rule.symbol,
                message=msg,
                details={"signal": latest_sig.model_dump(mode="json")},
            )
            return DualEmaEvaluation(
                rule_id=rule.id,
                symbol=rule.symbol,
                timeframe=rule.timeframe,
                fast_ema_period=rule.fast_ema_period,
                slow_ema_period=rule.slow_ema_period,
                evaluated_at=now,
                bar_timestamp=last_bar.timestamp,
                last_price=last_bar.close,
                fast_ema_value=last_fast,
                slow_ema_value=last_slow,
                slope_direction=slope_dir,
                slow_slope=slow_slope,
                stop_price=latest_sig.stop_price,
                signal=latest_sig,
                action_taken="dry_run_signal",
                dry_run=True,
                message=msg,
            )

        if latest_sig.side == "buy":
            if position is not None and position.qty > 0:
                msg = f"BUY ignored for {rule.symbol}: already holding {position.qty} qty."
                await self._log(event_type="dual_ema_signal", rule_id=rule.id, symbol=rule.symbol, message=msg)
                return DualEmaEvaluation(
                    rule_id=rule.id,
                    symbol=rule.symbol,
                    timeframe=rule.timeframe,
                    fast_ema_period=rule.fast_ema_period,
                    slow_ema_period=rule.slow_ema_period,
                    evaluated_at=now,
                    bar_timestamp=last_bar.timestamp,
                    last_price=last_bar.close,
                    fast_ema_value=last_fast,
                    slow_ema_value=last_slow,
                    slope_direction=slope_dir,
                    slow_slope=slow_slope,
                    stop_price=latest_sig.stop_price,
                    signal=latest_sig,
                    action_taken="skipped_existing_position",
                    dry_run=False,
                    message=msg,
                )
            order_req = await self._build_order(rule, OrderSide.BUY)
            return await self._submit(
                rule,
                order_req=order_req,
                bar=last_bar,
                fast_val=last_fast,
                slow_val=last_slow,
                slope_dir=slope_dir,
                slow_slope=slow_slope,
                sig=latest_sig,
                now=now,
            )

        # SELL signal when 89 EMA sloped DOWN & 21 EMA hit
        if position is not None and position.qty > 0:
            return await self._exit_position(
                rule,
                position=position,
                bar=last_bar,
                fast_val=last_fast,
                slow_val=last_slow,
                slope_dir=slope_dir,
                slow_slope=slow_slope,
                stop_price=latest_sig.stop_price,
                reason=latest_sig.reason,
                now=now,
                sig=latest_sig,
            )

        if rule.allow_short and rule.asset_class == AssetClass.STOCK:
            order_req = await self._build_order(rule, OrderSide.SELL)
            return await self._submit(
                rule,
                order_req=order_req,
                bar=last_bar,
                fast_val=last_fast,
                slow_val=last_slow,
                slope_dir=slope_dir,
                slow_slope=slow_slope,
                sig=latest_sig,
                now=now,
            )

        msg = f"SELL signal on {rule.symbol} ignored: no open long position (shorting disabled)."
        await self._log(event_type="dual_ema_signal", rule_id=rule.id, symbol=rule.symbol, message=msg)
        return DualEmaEvaluation(
            rule_id=rule.id,
            symbol=rule.symbol,
            timeframe=rule.timeframe,
            fast_ema_period=rule.fast_ema_period,
            slow_ema_period=rule.slow_ema_period,
            evaluated_at=now,
            bar_timestamp=last_bar.timestamp,
            last_price=last_bar.close,
            fast_ema_value=last_fast,
            slow_ema_value=last_slow,
            slope_direction=slope_dir,
            slow_slope=slow_slope,
            stop_price=latest_sig.stop_price,
            signal=latest_sig,
            action_taken="skipped_no_position",
            dry_run=False,
            message=msg,
        )

    async def _build_order(self, rule: DualEmaRule, side: OrderSide) -> OrderRequest:
        tif = TimeInForce.GTC if rule.asset_class == AssetClass.CRYPTO else TimeInForce.DAY
        if rule.sizing_mode == SizingMode.QTY:
            return OrderRequest(
                symbol=rule.symbol,
                side=side,
                type=OrderType.MARKET,
                time_in_force=tif,
                qty=rule.order_amount,
            )
        if rule.sizing_mode == SizingMode.PCT_EQUITY:
            acc = await self._engine.broker.get_account()
            notional = max(1.0, round(acc.equity * (rule.order_amount / 100.0), 2))
            return OrderRequest(
                symbol=rule.symbol,
                side=side,
                type=OrderType.MARKET,
                time_in_force=tif,
                notional=notional,
            )
        return OrderRequest(
            symbol=rule.symbol,
            side=side,
            type=OrderType.MARKET,
            time_in_force=tif,
            notional=round(rule.order_amount, 2),
        )

    async def _submit(
        self,
        rule: DualEmaRule,
        *,
        order_req: OrderRequest,
        bar: BarInfo,
        fast_val: float | None,
        slow_val: float | None,
        slope_dir: SlopeDirection,
        slow_slope: float,
        sig: DualEmaSignal,
        now: datetime,
    ) -> DualEmaEvaluation:
        try:
            order = await self._engine.submit_guarded_order(order_req, reference_price=bar.close)
        except (RiskRejectedError, BrokerError) as exc:
            msg = f"21/89 order blocked for {rule.symbol}: {exc}"
            await self._log(event_type="dual_ema_rejected", level="warning", rule_id=rule.id, symbol=rule.symbol, message=msg)
            return DualEmaEvaluation(
                rule_id=rule.id,
                symbol=rule.symbol,
                timeframe=rule.timeframe,
                fast_ema_period=rule.fast_ema_period,
                slow_ema_period=rule.slow_ema_period,
                evaluated_at=now,
                bar_timestamp=bar.timestamp,
                last_price=bar.close,
                fast_ema_value=fast_val,
                slow_ema_value=slow_val,
                slope_direction=slope_dir,
                slow_slope=slow_slope,
                stop_price=sig.stop_price,
                signal=sig,
                action_taken="rejected",
                dry_run=False,
                message=msg,
            )
        msg = f"21/89 Submitted {order_req.side.value.upper()} {rule.symbol} (order {order.id}): {sig.reason}"
        await self._log(
            event_type="dual_ema_order",
            rule_id=rule.id,
            symbol=rule.symbol,
            message=msg,
            details={"order_id": order.id, "stop_price": sig.stop_price},
        )
        return DualEmaEvaluation(
            rule_id=rule.id,
            symbol=rule.symbol,
            timeframe=rule.timeframe,
            fast_ema_period=rule.fast_ema_period,
            slow_ema_period=rule.slow_ema_period,
            evaluated_at=now,
            bar_timestamp=bar.timestamp,
            last_price=bar.close,
            fast_ema_value=fast_val,
            slow_ema_value=slow_val,
            slope_direction=slope_dir,
            slow_slope=slow_slope,
            stop_price=sig.stop_price,
            signal=sig,
            action_taken="order_submitted",
            order_id=order.id,
            dry_run=False,
            message=msg,
        )

    async def _exit_position(
        self,
        rule: DualEmaRule,
        *,
        position: PositionInfo,
        bar: BarInfo,
        fast_val: float | None,
        slow_val: float | None,
        slope_dir: SlopeDirection,
        slow_slope: float,
        stop_price: float | None,
        reason: str,
        now: datetime,
        sig: DualEmaSignal | None = None,
    ) -> DualEmaEvaluation:
        if rule.dry_run:
            msg = f"[DRY-RUN 21/89] EXIT {rule.symbol} ({position.qty} qty): {reason}"
            await self._log(event_type="dual_ema_dry_run", rule_id=rule.id, symbol=rule.symbol, message=msg)
            return DualEmaEvaluation(
                rule_id=rule.id,
                symbol=rule.symbol,
                timeframe=rule.timeframe,
                fast_ema_period=rule.fast_ema_period,
                slow_ema_period=rule.slow_ema_period,
                evaluated_at=now,
                bar_timestamp=bar.timestamp,
                last_price=bar.close,
                fast_ema_value=fast_val,
                slow_ema_value=slow_val,
                slope_direction=slope_dir,
                slow_slope=slow_slope,
                stop_price=stop_price,
                signal=sig,
                action_taken="dry_run_exit",
                dry_run=True,
                message=msg,
            )

        tif = TimeInForce.GTC if rule.asset_class == AssetClass.CRYPTO else TimeInForce.DAY
        side = OrderSide.SELL if position.qty > 0 else OrderSide.BUY
        order_req = OrderRequest(
            symbol=rule.symbol,
            side=side,
            type=OrderType.MARKET,
            time_in_force=tif,
            qty=abs(position.qty),
        )
        try:
            order = await self._engine.submit_guarded_order(order_req, reference_price=bar.close)
        except (RiskRejectedError, BrokerError) as exc:
            msg = f"21/89 exit blocked for {rule.symbol}: {exc}"
            await self._log(event_type="dual_ema_rejected", level="warning", rule_id=rule.id, symbol=rule.symbol, message=msg)
            return DualEmaEvaluation(
                rule_id=rule.id,
                symbol=rule.symbol,
                timeframe=rule.timeframe,
                fast_ema_period=rule.fast_ema_period,
                slow_ema_period=rule.slow_ema_period,
                evaluated_at=now,
                bar_timestamp=bar.timestamp,
                last_price=bar.close,
                fast_ema_value=fast_val,
                slow_ema_value=slow_val,
                slope_direction=slope_dir,
                slow_slope=slow_slope,
                stop_price=stop_price,
                signal=sig,
                action_taken="rejected",
                dry_run=False,
                message=msg,
            )
        msg = f"21/89 Submitted EXIT {side.value.upper()} {rule.symbol} (order {order.id}): {reason}"
        await self._log(event_type="dual_ema_order", rule_id=rule.id, symbol=rule.symbol, message=msg)
        return DualEmaEvaluation(
            rule_id=rule.id,
            symbol=rule.symbol,
            timeframe=rule.timeframe,
            fast_ema_period=rule.fast_ema_period,
            slow_ema_period=rule.slow_ema_period,
            evaluated_at=now,
            bar_timestamp=bar.timestamp,
            last_price=bar.close,
            fast_ema_value=fast_val,
            slow_ema_value=slow_val,
            slope_direction=slope_dir,
            slow_slope=slow_slope,
            stop_price=stop_price,
            signal=sig,
            action_taken="order_submitted",
            order_id=order.id,
            dry_run=False,
            message=msg,
        )

    async def _get_open_position(
        self,
        broker: AlpacaBrokerClient,
        symbol: str,
    ) -> PositionInfo | None:
        if not broker.is_configured:
            return None
        try:
            return await broker.get_position(normalize_position_symbol(symbol))
        except BrokerNotFoundError:
            return None

    async def _log(
        self,
        *,
        event_type: str,
        message: str,
        level: str = "info",
        rule_id: str | None = None,
        symbol: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        entry = self._log_store.add_log(
            event_type=event_type,
            message=message,
            level=level,
            rule_id=rule_id,
            symbol=symbol,
            details=details,
        )
        await self._hub.broadcast("activity_log", entry.model_dump(mode="json"))
