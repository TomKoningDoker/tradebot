from __future__ import annotations

from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient

from tradebot.broker.models import BarInfo
from tradebot.config import Settings
from tradebot.engine.dual_ema_runner import run_dual_ema_backtest
from tradebot.indicators.dual_ema import SlopeDirection, evaluate_dual_ema_signals
from tradebot.main import create_app
from tradebot.storage.db import Store
from tradebot.storage.dual_ema_store import DualEmaRuleCreate, DualEmaStore


def _make_trend_bars(start_price: float, step: float, count: int, dip_index: int | None = None) -> list[BarInfo]:
    now = datetime(2026, 12, 1, tzinfo=UTC)
    bars: list[BarInfo] = []
    price = start_price
    for i in range(count):
        price += step
        low = price - 0.3
        high = price + 0.3
        close = price
        if dip_index is not None and i == dip_index:
            # Make candle range wide enough to touch the 21 EMA
            low = price - abs(step) * 20
            high = price + abs(step) * 20
        bars.append(
            BarInfo(
                timestamp=now + timedelta(minutes=30 * i),
                open=price,
                high=high,
                low=low,
                close=close,
                volume=1000.0,
            )
        )
    return bars


def test_dual_ema_up_slope_buys_with_20pt_stop_and_down_slope_sells() -> None:
    up_bars = _make_trend_bars(start_price=200.0, step=0.5, count=120, dip_index=110)
    fast, slow, direction, slope, signals = evaluate_dual_ema_signals(
        up_bars,
        fast_period=21,
        slow_period=89,
        slope_lookback=3,
        tolerance_pct=0.2,
        stop_points=20.0,
    )
    assert direction == SlopeDirection.UP
    assert slope > 0
    assert fast[-1] is not None and slow[-1] is not None
    assert any(s.side == "buy" and s.stop_price == round(s.price - 20.0, 4) for s in signals)

    down_bars = _make_trend_bars(start_price=400.0, step=-0.5, count=120, dip_index=110)
    _, _, down_dir, down_slope, down_sigs = evaluate_dual_ema_signals(
        down_bars,
        fast_period=21,
        slow_period=89,
        slope_lookback=3,
        tolerance_pct=0.2,
        stop_points=20.0,
    )
    assert down_dir == SlopeDirection.DOWN
    assert down_slope < 0
    assert any(s.side == "sell" for s in down_sigs)


def test_dual_ema_20pt_stop_triggers_in_backtest() -> None:
    bars = _make_trend_bars(start_price=200.0, step=0.5, count=115, dip_index=105)
    # Crash sharply by 30 points after the buy at index 105
    crash_bar = BarInfo(
        timestamp=bars[-1].timestamp + timedelta(minutes=30),
        open=bars[-1].close,
        high=bars[-1].close,
        low=bars[105].close - 30.0,
        close=bars[105].close - 28.0,
        volume=5000.0,
    )
    bars.append(crash_bar)

    store = DualEmaStore(":memory:", seed_defaults=False)
    try:
        rule = store.create_rule(
            DualEmaRuleCreate(symbol="GLD", timeframe="30Min", fast_ema_period=21, slow_ema_period=89, stop_points=20.0)
        )
        res = run_dual_ema_backtest(rule, bars, data_source="synthetic")
        assert any(t.exit_reason == "stop_loss_20pt" for t in res.trades)
    finally:
        store.close()


def test_dual_ema_api_endpoints_isolated_from_generic_rules() -> None:
    cfg = Settings(_env_file=None, demo_mode=True)
    store = Store(":memory:", seed_defaults=True)
    app = create_app(settings=cfg, store=store, enable_stream=False, sandbox_mode=True)

    with TestClient(app) as client:
        # Generic rules untouched
        generic_before = client.get("/api/v1/strategies").json()
        assert len(generic_before) == 2

        # Seeded 21/89 rule exists
        dual_rules = client.get("/api/v1/dual-ema/rules").json()
        assert len(dual_rules) == 1
        gld = dual_rules[0]
        assert gld["symbol"] == "GLD"
        assert gld["fast_ema_period"] == 21
        assert gld["slow_ema_period"] == 89
        assert gld["stop_points"] == 20.0

        # Chart endpoint returns both EMAs and slope direction
        chart = client.get("/api/v1/dual-ema/chart/GLD", params={"timeframe": "30Min", "limit": 80})
        assert chart.status_code == 200
        cdata = chart.json()
        assert len(cdata["fast_ema"]) == 80
        assert len(cdata["slow_ema"]) == 80
        assert cdata["slow_ema"][-1] is not None
        assert cdata["slope_direction"] in ("up", "down", "flat")

        # Evaluate & simulate
        ev = client.post(f"/api/v1/dual-ema/rules/{gld['id']}/evaluate")
        assert ev.status_code == 200
        assert ev.json()["slow_ema_value"] is not None

        sim = client.post(f"/api/v1/dual-ema/rules/{gld['id']}/simulate", json={"bars": 260, "use_synthetic": True})
        assert sim.status_code == 200
        assert sim.json()["stop_points"] == 20.0

        # Create, toggle, delete a custom 21/89 rule without affecting generic rules
        created = client.post(
            "/api/v1/dual-ema/rules",
            json={"symbol": "SPY", "timeframe": "30Min", "stop_points": 20.0},
        )
        assert created.status_code == 201
        cid = created.json()["id"]
        assert client.patch(f"/api/v1/dual-ema/rules/{cid}", json={"enabled": True}).json()["enabled"] is True
        assert client.patch(f"/api/v1/dual-ema/rules/{cid}", json={"enabled": False}).json()["enabled"] is False
        assert client.delete(f"/api/v1/dual-ema/rules/{cid}").status_code == 204
        assert len(client.get("/api/v1/strategies").json()) == len(generic_before)
    store.close()
