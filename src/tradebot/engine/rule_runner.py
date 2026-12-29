from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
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
from tradebot.engine.base import BotEngine, Strategy
from tradebot.indicators.ema import SignalPoint, SizingMode, evaluate_ema_signals
from tradebot.storage.db import Store, StrategyRule

if TYPE_CHECKING:
    from tradebot.api.ws import UpdateHub

logger = logging.getLogger(__name__)

LOOKBACK_DAYS_BY_TF: dict[str, int] = {
    "1Min": 7,
    "5Min": 14,
    "15Min": 25,
    "30Min": 45,
    "1Hour": 90,
    "4Hour": 220,
    "1Day": 450,
}


class EvaluationResult(BaseModel):
    rule_id: str
    symbol: str
    timeframe: str
    ema_period: int
    evaluated_at: datetime
    bar_timestamp: datetime | None = None
    last_price: float | None = None
    ema_value: float | None = None
    distance_pct: float | None = None
    signal: SignalPoint | None = None
    action_taken: str
    order_id: str | None = None
    dry_run: bool
    message: str


async def fetch_recent_bars(
    broker: AlpacaBrokerClient,
    *,
    symbol: str,
    timeframe: str,
    limit: int,
    asset_class: AssetClass | None = None,
) -> list[BarInfo]:
    """Fetch the most recent N bars in chronological (oldest -> newest) order."""
    days = LOOKBACK_DAYS_BY_TF.get(timeframe, 45)
    start = datetime.now(UTC) - timedelta(days=days)
    resp = await broker.get_bars(
        symbol,
        timeframe=timeframe,
        limit=min(1000, max(10, limit)),
        start=start,
        sort="desc",
        asset_class=asset_class,
    )
    return sorted(resp.bars, key=lambda b: b.timestamp)


class MultiRuleEmaStrategy(Strategy):
    """Evaluates all enabled StrategyRules stored in SQLite on each tick."""

    name = "ema_rules"
    symbols = ()
    interval_seconds = 15.0

    def __init__(self, store: Store, hub: UpdateHub) -> None:
        self._store = store
        self._hub = hub
        self._last_acted_bar: dict[str, datetime] = {}

    async def on_tick(self, engine: BotEngine) -> None:
        rules = [r for r in self._store.list_rules() if r.enabled]
        if not rules:
            return
        for rule in rules:
            try:
                await self.evaluate_rule(engine, rule)
            except Exception as exc:  # noqa: BLE001
                logger.warning("Rule '%s' (%s) evaluation error: %s", rule.name, rule.symbol, exc)
                await self._log(
                    event_type="error",
                    level="error",
                    rule_id=rule.id,
                    symbol=rule.symbol,
                    message=f"Evaluation error for {rule.symbol}: {exc}",
                )

    async def evaluate_rule(
        self,
        engine: BotEngine,
        rule: StrategyRule,
        *,
        manual_trigger: bool = False,
    ) -> EvaluationResult:
        now = datetime.now(UTC)
        fetch_count = min(1000, max(80, rule.ema_period * 4))
        bars = await fetch_recent_bars(
            engine.broker,
            symbol=rule.symbol,
            timeframe=rule.timeframe,
            limit=fetch_count,
            asset_class=rule.asset_class,
        )
        if len(bars) < rule.ema_period + 2:
            msg = f"Not enough bars ({len(bars)}) to compute EMA({rule.ema_period}) for {rule.symbol}."
            await self._log(
                event_type="eval",
                level="warning",
                rule_id=rule.id,
                symbol=rule.symbol,
                message=msg,
            )
            return EvaluationResult(
                rule_id=rule.id,
                symbol=rule.symbol,
                timeframe=rule.timeframe,
                ema_period=rule.ema_period,
                evaluated_at=now,
                action_taken="skipped",
                dry_run=rule.dry_run,
                message=msg,
            )

        # If on_candle_close is set, evaluate up to the most recently completed candle when live
        eval_bars = bars[:-1] if (rule.on_candle_close and len(bars) > rule.ema_period + 2) else bars
        ema_series, signals = evaluate_ema_signals(
            eval_bars,
            period=rule.ema_period,
            trigger=rule.trigger_rule,
            action=rule.action_mode,
            tolerance_pct=rule.tolerance_pct,
            cooldown_bars=rule.cooldown_bars,
        )
        last_bar = eval_bars[-1]
        last_ema = ema_series[-1]
        dist_pct = ((last_bar.close - last_ema) / last_ema * 100.0) if last_ema else None
        latest_sig = signals[-1] if (signals and signals[-1].index == len(eval_bars) - 1) else None

        # Check open position for SL / TP protection first
        position = await self._get_open_position(engine.broker, rule.symbol)
        if position is not None and position.avg_entry_price > 0:
            pnl_pct = ((last_bar.close / position.avg_entry_price) - 1.0) * 100.0
            sl_hit = rule.stop_loss_pct > 0 and pnl_pct <= -rule.stop_loss_pct
            tp_hit = rule.take_profit_pct > 0 and pnl_pct >= rule.take_profit_pct
            if sl_hit or tp_hit:
                tag = "STOP-LOSS" if sl_hit else "TAKE-PROFIT"
                return await self._execute_exit(
                    engine,
                    rule,
                    position=position,
                    bar=last_bar,
                    ema_val=last_ema,
                    dist_pct=dist_pct,
                    reason=f"{tag} triggered ({pnl_pct:+.2f}%)",
                    now=now,
                )

        if latest_sig is None:
            msg = (
                f"{rule.symbol} ({rule.timeframe}) Close ${last_bar.close:.2f} vs "
                f"EMA({rule.ema_period}) ${last_ema:.2f} ({dist_pct:+.2f}%) — no trigger."
                if last_ema is not None and dist_pct is not None
                else f"{rule.symbol} evaluated — no trigger."
            )
            if manual_trigger:
                await self._log(
                    event_type="eval",
                    rule_id=rule.id,
                    symbol=rule.symbol,
                    message=msg,
                )
            return EvaluationResult(
                rule_id=rule.id,
                symbol=rule.symbol,
                timeframe=rule.timeframe,
                ema_period=rule.ema_period,
                evaluated_at=now,
                bar_timestamp=last_bar.timestamp,
                last_price=last_bar.close,
                ema_value=last_ema,
                distance_pct=round(dist_pct, 3) if dist_pct is not None else None,
                signal=None,
                action_taken="hold",
                dry_run=rule.dry_run,
                message=msg,
            )

        # Avoid duplicate order submission on the exact same candle
        if not manual_trigger and self._last_acted_bar.get(rule.id) == last_bar.timestamp:
            return EvaluationResult(
                rule_id=rule.id,
                symbol=rule.symbol,
                timeframe=rule.timeframe,
                ema_period=rule.ema_period,
                evaluated_at=now,
                bar_timestamp=last_bar.timestamp,
                last_price=last_bar.close,
                ema_value=last_ema,
                distance_pct=round(dist_pct, 3) if dist_pct is not None else None,
                signal=latest_sig,
                action_taken="already_acted",
                dry_run=rule.dry_run,
                message=f"Already acted on candle {last_bar.timestamp.isoformat()}.",
            )

        self._last_acted_bar[rule.id] = last_bar.timestamp

        # Avoid pyramiding into an existing long on BUY, or selling flat on SELL
        if latest_sig.side == "buy" and position is not None and position.qty > 0:
            msg = f"BUY signal ignored for {rule.symbol}: already holding {position.qty} qty."
            await self._log(event_type="signal", rule_id=rule.id, symbol=rule.symbol, message=msg)
            return EvaluationResult(
                rule_id=rule.id,
                symbol=rule.symbol,
                timeframe=rule.timeframe,
                ema_period=rule.ema_period,
                evaluated_at=now,
                bar_timestamp=last_bar.timestamp,
                last_price=last_bar.close,
                ema_value=last_ema,
                distance_pct=round(dist_pct, 3) if dist_pct is not None else None,
                signal=latest_sig,
                action_taken="skipped_existing_position",
                dry_run=rule.dry_run,
                message=msg,
            )

        if latest_sig.side == "sell" and (position is None or position.qty <= 0):
            msg = f"SELL signal ignored for {rule.symbol}: no open position to close."
            await self._log(event_type="signal", rule_id=rule.id, symbol=rule.symbol, message=msg)
            return EvaluationResult(
                rule_id=rule.id,
                symbol=rule.symbol,
                timeframe=rule.timeframe,
                ema_period=rule.ema_period,
                evaluated_at=now,
                bar_timestamp=last_bar.timestamp,
                last_price=last_bar.close,
                ema_value=last_ema,
                distance_pct=round(dist_pct, 3) if dist_pct is not None else None,
                signal=latest_sig,
                action_taken="skipped_no_position",
                dry_run=rule.dry_run,
                message=msg,
            )

        if rule.dry_run:
            msg = f"[DRY-RUN] {latest_sig.side.upper()} {rule.symbol}: {latest_sig.reason}"
            await self._log(
                event_type="signal_dry_run",
                level="info",
                rule_id=rule.id,
                symbol=rule.symbol,
                message=msg,
                details={"signal": latest_sig.model_dump(mode="json")},
            )
            return EvaluationResult(
                rule_id=rule.id,
                symbol=rule.symbol,
                timeframe=rule.timeframe,
                ema_period=rule.ema_period,
                evaluated_at=now,
                bar_timestamp=last_bar.timestamp,
                last_price=last_bar.close,
                ema_value=last_ema,
                distance_pct=round(dist_pct, 3) if dist_pct is not None else None,
                signal=latest_sig,
                action_taken="dry_run_signal",
                dry_run=True,
                message=msg,
            )

        # Submit guarded order
        if latest_sig.side == "sell" and position is not None:
            return await self._execute_exit(
                engine,
                rule,
                position=position,
                bar=last_bar,
                ema_val=last_ema,
                dist_pct=dist_pct,
                reason=latest_sig.reason,
                now=now,
                signal=latest_sig,
            )

        order_req = await self._build_buy_order(engine.broker, rule, last_bar.close)
        try:
            order = await engine.submit_guarded_order(order_req, reference_price=last_bar.close)
        except (RiskRejectedError, BrokerError) as exc:
            msg = f"Order blocked for {rule.symbol}: {exc}"
            await self._log(event_type="order_rejected", level="warning", rule_id=rule.id, symbol=rule.symbol, message=msg)
            return EvaluationResult(
                rule_id=rule.id,
                symbol=rule.symbol,
                timeframe=rule.timeframe,
                ema_period=rule.ema_period,
                evaluated_at=now,
                bar_timestamp=last_bar.timestamp,
                last_price=last_bar.close,
                ema_value=last_ema,
                distance_pct=round(dist_pct, 3) if dist_pct is not None else None,
                signal=latest_sig,
                action_taken="rejected",
                dry_run=False,
                message=msg,
            )

        msg = f"Submitted BUY {rule.symbol} (order {order.id}): {latest_sig.reason}"
        await self._log(
            event_type="order_submitted",
            level="info",
            rule_id=rule.id,
            symbol=rule.symbol,
            message=msg,
            details={"order_id": order.id, "side": "buy"},
        )
        return EvaluationResult(
            rule_id=rule.id,
            symbol=rule.symbol,
            timeframe=rule.timeframe,
            ema_period=rule.ema_period,
            evaluated_at=now,
            bar_timestamp=last_bar.timestamp,
            last_price=last_bar.close,
            ema_value=last_ema,
            distance_pct=round(dist_pct, 3) if dist_pct is not None else None,
            signal=latest_sig,
            action_taken="order_submitted",
            order_id=order.id,
            dry_run=False,
            message=msg,
        )

    async def _execute_exit(
        self,
        engine: BotEngine,
        rule: StrategyRule,
        *,
        position: PositionInfo,
        bar: BarInfo,
        ema_val: float | None,
        dist_pct: float | None,
        reason: str,
        now: datetime,
        signal: SignalPoint | None = None,
    ) -> EvaluationResult:
        if rule.dry_run:
            msg = f"[DRY-RUN] SELL {rule.symbol} ({position.qty} qty): {reason}"
            await self._log(event_type="signal_dry_run", rule_id=rule.id, symbol=rule.symbol, message=msg)
            return EvaluationResult(
                rule_id=rule.id,
                symbol=rule.symbol,
                timeframe=rule.timeframe,
                ema_period=rule.ema_period,
                evaluated_at=now,
                bar_timestamp=bar.timestamp,
                last_price=bar.close,
                ema_value=ema_val,
                distance_pct=round(dist_pct, 3) if dist_pct is not None else None,
                signal=signal,
                action_taken="dry_run_exit",
                dry_run=True,
                message=msg,
            )

        tif = TimeInForce.GTC if rule.asset_class == AssetClass.CRYPTO else TimeInForce.DAY
        order_req = OrderRequest(
            symbol=rule.symbol,
            side=OrderSide.SELL,
            type=OrderType.MARKET,
            time_in_force=tif,
            qty=abs(position.qty),
        )
        try:
            order = await engine.submit_guarded_order(order_req, reference_price=bar.close)
        except (RiskRejectedError, BrokerError) as exc:
            msg = f"Exit order blocked for {rule.symbol}: {exc}"
            await self._log(event_type="order_rejected", level="warning", rule_id=rule.id, symbol=rule.symbol, message=msg)
            return EvaluationResult(
                rule_id=rule.id,
                symbol=rule.symbol,
                timeframe=rule.timeframe,
                ema_period=rule.ema_period,
                evaluated_at=now,
                bar_timestamp=bar.timestamp,
                last_price=bar.close,
                ema_value=ema_val,
                distance_pct=round(dist_pct, 3) if dist_pct is not None else None,
                signal=signal,
                action_taken="rejected",
                dry_run=False,
                message=msg,
            )

        msg = f"Submitted SELL {rule.symbol} ({position.qty} qty, order {order.id}): {reason}"
        await self._log(
            event_type="order_submitted",
            rule_id=rule.id,
            symbol=rule.symbol,
            message=msg,
            details={"order_id": order.id, "side": "sell"},
        )
        return EvaluationResult(
            rule_id=rule.id,
            symbol=rule.symbol,
            timeframe=rule.timeframe,
            ema_period=rule.ema_period,
            evaluated_at=now,
            bar_timestamp=bar.timestamp,
            last_price=bar.close,
            ema_value=ema_val,
            distance_pct=round(dist_pct, 3) if dist_pct is not None else None,
            signal=signal,
            action_taken="order_submitted",
            order_id=order.id,
            dry_run=False,
            message=msg,
        )

    async def _build_buy_order(
        self,
        broker: AlpacaBrokerClient,
        rule: StrategyRule,
        price: float,
    ) -> OrderRequest:
        tif = TimeInForce.GTC if rule.asset_class == AssetClass.CRYPTO else TimeInForce.DAY
        if rule.sizing_mode == SizingMode.QTY:
            return OrderRequest(
                symbol=rule.symbol,
                side=OrderSide.BUY,
                type=OrderType.MARKET,
                time_in_force=tif,
                qty=rule.order_amount,
            )
        if rule.sizing_mode == SizingMode.PCT_EQUITY:
            account = await broker.get_account()
            notional = max(1.0, round(account.equity * (rule.order_amount / 100.0), 2))
            return OrderRequest(
                symbol=rule.symbol,
                side=OrderSide.BUY,
                type=OrderType.MARKET,
                time_in_force=tif,
                notional=notional,
            )
        return OrderRequest(
            symbol=rule.symbol,
            side=OrderSide.BUY,
            type=OrderType.MARKET,
            time_in_force=tif,
            notional=round(rule.order_amount, 2),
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
        entry = self._store.add_log(
            event_type=event_type,
            message=message,
            level=level,
            rule_id=rule_id,
            symbol=symbol,
            details=details,
        )
        await self._hub.broadcast("activity_log", entry.model_dump(mode="json"))
