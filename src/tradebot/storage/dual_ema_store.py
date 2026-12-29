from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from pydantic import BaseModel, Field, model_validator

from tradebot.broker.models import AssetClass
from tradebot.indicators.ema import SizingMode
from tradebot.storage.db import VALID_TIMEFRAMES


class DualEmaRuleCreate(BaseModel):
    name: str = Field(default="", max_length=80)
    symbol: str = Field(..., min_length=1, max_length=20)
    asset_class: AssetClass | None = None
    timeframe: str = Field(default="30Min")
    fast_ema_period: int = Field(default=21, ge=2, le=200)
    slow_ema_period: int = Field(default=89, ge=5, le=400)
    slope_lookback: int = Field(default=3, ge=1, le=30)
    tolerance_pct: float = Field(default=0.15, ge=0.0, le=10.0)
    stop_points: float = Field(default=20.0, ge=0.0)
    sizing_mode: SizingMode = SizingMode.NOTIONAL
    order_amount: float = Field(default=500.0, gt=0.0)
    allow_short: bool = False
    cooldown_bars: int = Field(default=2, ge=1, le=100)
    on_candle_close: bool = True
    dry_run: bool = True
    enabled: bool = False

    @model_validator(mode="after")
    def _normalize(self) -> DualEmaRuleCreate:
        self.symbol = self.symbol.strip().upper()
        if self.asset_class is None:
            self.asset_class = AssetClass.CRYPTO if "/" in self.symbol else AssetClass.STOCK
        if self.timeframe not in VALID_TIMEFRAMES:
            raise ValueError(f"Unsupported timeframe '{self.timeframe}'.")
        if self.fast_ema_period >= self.slow_ema_period:
            raise ValueError("Fast EMA period must be smaller than Slow EMA period.")
        if not self.name.strip():
            self.name = (
                f"{self.symbol} {self.timeframe} "
                f"{self.fast_ema_period}/{self.slow_ema_period} EMA"
            )
        return self


class DualEmaRuleUpdate(BaseModel):
    name: str | None = Field(default=None, max_length=80)
    symbol: str | None = Field(default=None, min_length=1, max_length=20)
    asset_class: AssetClass | None = None
    timeframe: str | None = None
    fast_ema_period: int | None = Field(default=None, ge=2, le=200)
    slow_ema_period: int | None = Field(default=None, ge=5, le=400)
    slope_lookback: int | None = Field(default=None, ge=1, le=30)
    tolerance_pct: float | None = Field(default=None, ge=0.0, le=10.0)
    stop_points: float | None = Field(default=None, ge=0.0)
    sizing_mode: SizingMode | None = None
    order_amount: float | None = Field(default=None, gt=0.0)
    allow_short: bool | None = None
    cooldown_bars: int | None = Field(default=None, ge=1, le=100)
    on_candle_close: bool | None = None
    dry_run: bool | None = None
    enabled: bool | None = None


class DualEmaRule(DualEmaRuleCreate):
    id: str
    asset_class: AssetClass
    created_at: datetime
    updated_at: datetime


class DualEmaStore:
    """Dedicated SQLite table for 21/89 EMA Pullback rules (isolated from generic rules)."""

    def __init__(self, db_path: str = "data/tradebot.db", *, seed_defaults: bool = True) -> None:
        if db_path != ":memory:":
            Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()
        if seed_defaults and not self.list_rules():
            self.create_rule(
                DualEmaRuleCreate(
                    name="GLD · 30m 21/89 EMA (20pt stop)",
                    symbol="GLD",
                    asset_class=AssetClass.STOCK,
                    timeframe="30Min",
                    fast_ema_period=21,
                    slow_ema_period=89,
                    slope_lookback=3,
                    tolerance_pct=0.15,
                    stop_points=20.0,
                    sizing_mode=SizingMode.NOTIONAL,
                    order_amount=500.0,
                    allow_short=False,
                    cooldown_bars=2,
                    on_candle_close=True,
                    dry_run=True,
                    enabled=False,
                )
            )

    def close(self) -> None:
        self._conn.close()

    def _init_schema(self) -> None:
        with self._conn:
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS dual_ema_rules (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    asset_class TEXT NOT NULL,
                    timeframe TEXT NOT NULL,
                    fast_ema_period INTEGER NOT NULL,
                    slow_ema_period INTEGER NOT NULL,
                    slope_lookback INTEGER NOT NULL,
                    tolerance_pct REAL NOT NULL,
                    stop_points REAL NOT NULL,
                    sizing_mode TEXT NOT NULL,
                    order_amount REAL NOT NULL,
                    allow_short INTEGER NOT NULL,
                    cooldown_bars INTEGER NOT NULL,
                    on_candle_close INTEGER NOT NULL,
                    dry_run INTEGER NOT NULL,
                    enabled INTEGER NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )

    @staticmethod
    def _row_to_rule(row: sqlite3.Row) -> DualEmaRule:
        return DualEmaRule(
            id=row["id"],
            name=row["name"],
            symbol=row["symbol"],
            asset_class=AssetClass(row["asset_class"]),
            timeframe=row["timeframe"],
            fast_ema_period=row["fast_ema_period"],
            slow_ema_period=row["slow_ema_period"],
            slope_lookback=row["slope_lookback"],
            tolerance_pct=row["tolerance_pct"],
            stop_points=row["stop_points"],
            sizing_mode=SizingMode(row["sizing_mode"]),
            order_amount=row["order_amount"],
            allow_short=bool(row["allow_short"]),
            cooldown_bars=row["cooldown_bars"],
            on_candle_close=bool(row["on_candle_close"]),
            dry_run=bool(row["dry_run"]),
            enabled=bool(row["enabled"]),
            created_at=datetime.fromisoformat(row["created_at"]),
            updated_at=datetime.fromisoformat(row["updated_at"]),
        )

    def list_rules(self) -> list[DualEmaRule]:
        rows = self._conn.execute(
            "SELECT * FROM dual_ema_rules ORDER BY created_at ASC"
        ).fetchall()
        return [self._row_to_rule(r) for r in rows]

    def get_rule(self, rule_id: str) -> DualEmaRule | None:
        row = self._conn.execute(
            "SELECT * FROM dual_ema_rules WHERE id = ?",
            (rule_id,),
        ).fetchone()
        return self._row_to_rule(row) if row else None

    def create_rule(self, data: DualEmaRuleCreate) -> DualEmaRule:
        now = datetime.now(UTC)
        rule_id = uuid4().hex[:12]
        assert data.asset_class is not None
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO dual_ema_rules (
                    id, name, symbol, asset_class, timeframe,
                    fast_ema_period, slow_ema_period, slope_lookback,
                    tolerance_pct, stop_points, sizing_mode, order_amount,
                    allow_short, cooldown_bars, on_candle_close, dry_run,
                    enabled, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    rule_id,
                    data.name,
                    data.symbol,
                    data.asset_class.value,
                    data.timeframe,
                    data.fast_ema_period,
                    data.slow_ema_period,
                    data.slope_lookback,
                    data.tolerance_pct,
                    data.stop_points,
                    data.sizing_mode.value,
                    data.order_amount,
                    int(data.allow_short),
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

    def update_rule(self, rule_id: str, patch: DualEmaRuleUpdate) -> DualEmaRule | None:
        existing = self.get_rule(rule_id)
        if existing is None:
            return None
        merged = existing.model_dump()
        merged.update(patch.model_dump(exclude_unset=True))
        validated = DualEmaRuleCreate.model_validate(merged)
        now = datetime.now(UTC)
        assert validated.asset_class is not None
        with self._conn:
            self._conn.execute(
                """
                UPDATE dual_ema_rules SET
                    name=?, symbol=?, asset_class=?, timeframe=?,
                    fast_ema_period=?, slow_ema_period=?, slope_lookback=?,
                    tolerance_pct=?, stop_points=?, sizing_mode=?, order_amount=?,
                    allow_short=?, cooldown_bars=?, on_candle_close=?, dry_run=?,
                    enabled=?, updated_at=?
                WHERE id=?
                """,
                (
                    validated.name,
                    validated.symbol,
                    validated.asset_class.value,
                    validated.timeframe,
                    validated.fast_ema_period,
                    validated.slow_ema_period,
                    validated.slope_lookback,
                    validated.tolerance_pct,
                    validated.stop_points,
                    validated.sizing_mode.value,
                    validated.order_amount,
                    int(validated.allow_short),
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
            cur = self._conn.execute("DELETE FROM dual_ema_rules WHERE id = ?", (rule_id,))
        return cur.rowcount > 0
