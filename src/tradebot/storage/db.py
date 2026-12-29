from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, Field, model_validator

from tradebot.broker.models import AssetClass
from tradebot.indicators.ema import ActionMode, SizingMode, TriggerRule

VALID_TIMEFRAMES = {"1Min", "5Min", "15Min", "30Min", "1Hour", "4Hour", "1Day"}


class StrategyRuleCreate(BaseModel):
    name: str = Field(default="", max_length=80)
    symbol: str = Field(..., min_length=1, max_length=20)
    asset_class: AssetClass | None = None
    timeframe: str = Field(default="30Min")
    ema_period: int = Field(default=21, ge=2, le=300)
    trigger_rule: TriggerRule = TriggerRule.TOUCH
    action_mode: ActionMode = ActionMode.BOTH
    tolerance_pct: float = Field(default=0.15, ge=0.0, le=10.0)
    sizing_mode: SizingMode = SizingMode.NOTIONAL
    order_amount: float = Field(default=500.0, gt=0.0)
    stop_loss_pct: float = Field(default=1.5, ge=0.0, le=50.0)
    take_profit_pct: float = Field(default=3.0, ge=0.0, le=200.0)
    cooldown_bars: int = Field(default=2, ge=1, le=100)
    on_candle_close: bool = True
    dry_run: bool = True
    enabled: bool = False

    @model_validator(mode="after")
    def _normalize(self) -> StrategyRuleCreate:
        self.symbol = self.symbol.strip().upper()
        if self.asset_class is None:
            self.asset_class = AssetClass.CRYPTO if "/" in self.symbol else AssetClass.STOCK
        if self.timeframe not in VALID_TIMEFRAMES:
            raise ValueError(f"Unsupported timeframe '{self.timeframe}'. Use one of {sorted(VALID_TIMEFRAMES)}.")
        if not self.name.strip():
            self.name = f"{self.symbol} {self.timeframe} EMA({self.ema_period})"
        return self


class StrategyRuleUpdate(BaseModel):
    name: str | None = Field(default=None, max_length=80)
    symbol: str | None = Field(default=None, min_length=1, max_length=20)
    asset_class: AssetClass | None = None
    timeframe: str | None = None
    ema_period: int | None = Field(default=None, ge=2, le=300)
    trigger_rule: TriggerRule | None = None
    action_mode: ActionMode | None = None
    tolerance_pct: float | None = Field(default=None, ge=0.0, le=10.0)
    sizing_mode: SizingMode | None = None
    order_amount: float | None = Field(default=None, gt=0.0)
    stop_loss_pct: float | None = Field(default=None, ge=0.0, le=50.0)
    take_profit_pct: float | None = Field(default=None, ge=0.0, le=200.0)
    cooldown_bars: int | None = Field(default=None, ge=1, le=100)
    on_candle_close: bool | None = None
    dry_run: bool | None = None
    enabled: bool | None = None


class StrategyRule(StrategyRuleCreate):
    id: str
    asset_class: AssetClass
    created_at: datetime
    updated_at: datetime


class ActivityLogEntry(BaseModel):
    id: int
    timestamp: datetime
    rule_id: str | None = None
    symbol: str | None = None
    level: str = "info"
    event_type: str
    message: str
    details: dict[str, Any] = Field(default_factory=dict)


class Store:
    """Lightweight SQLite store for saved strategy rules and live activity logs."""

    def __init__(self, db_path: str = "data/tradebot.db", *, seed_defaults: bool = True) -> None:
        self._db_path = db_path
        if db_path != ":memory:":
            Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()
        if seed_defaults and not self.list_rules():
            self._seed_default_rules()

    def close(self) -> None:
        self._conn.close()

    def _init_schema(self) -> None:
        with self._conn:
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS strategy_rules (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    asset_class TEXT NOT NULL,
                    timeframe TEXT NOT NULL,
                    ema_period INTEGER NOT NULL,
                    trigger_rule TEXT NOT NULL,
                    action_mode TEXT NOT NULL,
                    tolerance_pct REAL NOT NULL,
                    sizing_mode TEXT NOT NULL,
                    order_amount REAL NOT NULL,
                    stop_loss_pct REAL NOT NULL,
                    take_profit_pct REAL NOT NULL,
                    cooldown_bars INTEGER NOT NULL,
                    on_candle_close INTEGER NOT NULL,
                    dry_run INTEGER NOT NULL,
                    enabled INTEGER NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS activity_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL,
                    rule_id TEXT,
                    symbol TEXT,
                    level TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    message TEXT NOT NULL,
                    details_json TEXT NOT NULL
                )
                """
            )

    def _seed_default_rules(self) -> None:
        self.create_rule(
            StrategyRuleCreate(
                name="Gold ETF · 30m 21 EMA",
                symbol="GLD",
                asset_class=AssetClass.STOCK,
                timeframe="30Min",
                ema_period=21,
                trigger_rule=TriggerRule.TOUCH,
                action_mode=ActionMode.BOTH,
                tolerance_pct=0.15,
                sizing_mode=SizingMode.NOTIONAL,
                order_amount=500.0,
                stop_loss_pct=1.5,
                take_profit_pct=3.0,
                cooldown_bars=2,
                on_candle_close=True,
                dry_run=True,
                enabled=False,
            )
        )
        self.create_rule(
            StrategyRuleCreate(
                name="Bitcoin · 30m 21 EMA",
                symbol="BTC/USD",
                asset_class=AssetClass.CRYPTO,
                timeframe="30Min",
                ema_period=21,
                trigger_rule=TriggerRule.CROSS,
                action_mode=ActionMode.BOTH,
                tolerance_pct=0.20,
                sizing_mode=SizingMode.NOTIONAL,
                order_amount=400.0,
                stop_loss_pct=2.0,
                take_profit_pct=4.0,
                cooldown_bars=2,
                on_candle_close=True,
                dry_run=True,
                enabled=False,
            )
        )

    @staticmethod
    def _row_to_rule(row: sqlite3.Row) -> StrategyRule:
        return StrategyRule(
            id=row["id"],
            name=row["name"],
            symbol=row["symbol"],
            asset_class=AssetClass(row["asset_class"]),
            timeframe=row["timeframe"],
            ema_period=row["ema_period"],
            trigger_rule=TriggerRule(row["trigger_rule"]),
            action_mode=ActionMode(row["action_mode"]),
            tolerance_pct=row["tolerance_pct"],
            sizing_mode=SizingMode(row["sizing_mode"]),
            order_amount=row["order_amount"],
            stop_loss_pct=row["stop_loss_pct"],
            take_profit_pct=row["take_profit_pct"],
            cooldown_bars=row["cooldown_bars"],
            on_candle_close=bool(row["on_candle_close"]),
            dry_run=bool(row["dry_run"]),
            enabled=bool(row["enabled"]),
            created_at=datetime.fromisoformat(row["created_at"]),
            updated_at=datetime.fromisoformat(row["updated_at"]),
        )

    def list_rules(self) -> list[StrategyRule]:
        rows = self._conn.execute(
            "SELECT * FROM strategy_rules ORDER BY created_at ASC"
        ).fetchall()
        return [self._row_to_rule(r) for r in rows]

    def get_rule(self, rule_id: str) -> StrategyRule | None:
        row = self._conn.execute(
            "SELECT * FROM strategy_rules WHERE id = ?",
            (rule_id,),
        ).fetchone()
        return self._row_to_rule(row) if row else None

    def create_rule(self, data: StrategyRuleCreate) -> StrategyRule:
        now = datetime.now(UTC)
        rule_id = uuid4().hex[:12]
        assert data.asset_class is not None
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO strategy_rules (
                    id, name, symbol, asset_class, timeframe, ema_period,
                    trigger_rule, action_mode, tolerance_pct, sizing_mode,
                    order_amount, stop_loss_pct, take_profit_pct, cooldown_bars,
                    on_candle_close, dry_run, enabled, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    rule_id,
                    data.name,
                    data.symbol,
                    data.asset_class.value,
                    data.timeframe,
                    data.ema_period,
                    data.trigger_rule.value,
                    data.action_mode.value,
                    data.tolerance_pct,
                    data.sizing_mode.value,
                    data.order_amount,
                    data.stop_loss_pct,
                    data.take_profit_pct,
                    data.cooldown_bars,
                    int(data.on_candle_close),
                    int(data.dry_run),
                    int(data.enabled),
                    now.isoformat(),
                    now.isoformat(),
                ),
            )
        rule = self.get_rule(rule_id)
        assert rule is not None
        return rule

    def update_rule(self, rule_id: str, patch: StrategyRuleUpdate) -> StrategyRule | None:
        existing = self.get_rule(rule_id)
        if existing is None:
            return None
        merged = existing.model_dump()
        updates = patch.model_dump(exclude_unset=True)
        merged.update(updates)
        validated = StrategyRuleCreate.model_validate(merged)
        now = datetime.now(UTC)
        assert validated.asset_class is not None
        with self._conn:
            self._conn.execute(
                """
                UPDATE strategy_rules SET
                    name=?, symbol=?, asset_class=?, timeframe=?, ema_period=?,
                    trigger_rule=?, action_mode=?, tolerance_pct=?, sizing_mode=?,
                    order_amount=?, stop_loss_pct=?, take_profit_pct=?, cooldown_bars=?,
                    on_candle_close=?, dry_run=?, enabled=?, updated_at=?
                WHERE id=?
                """,
                (
                    validated.name,
                    validated.symbol,
                    validated.asset_class.value,
                    validated.timeframe,
                    validated.ema_period,
                    validated.trigger_rule.value,
                    validated.action_mode.value,
                    validated.tolerance_pct,
                    validated.sizing_mode.value,
                    validated.order_amount,
                    validated.stop_loss_pct,
                    validated.take_profit_pct,
                    validated.cooldown_bars,
                    int(validated.on_candle_close),
                    int(validated.dry_run),
                    int(validated.enabled),
                    now.isoformat(),
                    rule_id,
                ),
            )
        return self.get_rule(rule_id)

    def delete_rule(self, rule_id: str) -> bool:
        with self._conn:
            cur = self._conn.execute("DELETE FROM strategy_rules WHERE id = ?", (rule_id,))
        return cur.rowcount > 0

    def add_log(
        self,
        *,
        event_type: str,
        message: str,
        level: str = "info",
        rule_id: str | None = None,
        symbol: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> ActivityLogEntry:
        now = datetime.now(UTC)
        payload = json.dumps(details or {})
        with self._conn:
            cur = self._conn.execute(
                """
                INSERT INTO activity_logs (
                    timestamp, rule_id, symbol, level, event_type, message, details_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (now.isoformat(), rule_id, symbol, level, event_type, message, payload),
            )
            log_id = int(cur.lastrowid or 0)
        return ActivityLogEntry(
            id=log_id,
            timestamp=now,
            rule_id=rule_id,
            symbol=symbol,
            level=level,
            event_type=event_type,
            message=message,
            details=details or {},
        )

    def list_logs(self, limit: int = 100) -> list[ActivityLogEntry]:
        rows = self._conn.execute(
            "SELECT * FROM activity_logs ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [
            ActivityLogEntry(
                id=r["id"],
                timestamp=datetime.fromisoformat(r["timestamp"]),
                rule_id=r["rule_id"],
                symbol=r["symbol"],
                level=r["level"],
                event_type=r["event_type"],
                message=r["message"],
                details=json.loads(r["details_json"]),
            )
            for r in rows
        ]
