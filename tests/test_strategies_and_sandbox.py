from __future__ import annotations

from fastapi.testclient import TestClient

from tradebot.config import Settings
from tradebot.engine.simulator import generate_synthetic_bars, run_backtest
from tradebot.indicators.ema import ActionMode, TriggerRule, compute_ema, evaluate_ema_signals
from tradebot.main import create_app
from tradebot.storage.db import Store, StrategyRuleCreate, StrategyRuleUpdate


def test_compute_ema_and_signal_evaluation() -> None:
    ema = compute_ema([10.0, 12.0, 14.0, 16.0, 18.0], period=3)
    assert ema[0] is None
    assert ema[1] is None
    assert ema[2] == 12.0  # SMA(10, 12, 14)
    assert ema[3] == 14.0  # k = 0.5 => 12 + 0.5*(16-12)
    assert ema[4] == 16.0

    bars = generate_synthetic_bars("GLD", "30Min", count=140)
    ema_vals, signals = evaluate_ema_signals(
        bars,
        period=21,
        trigger=TriggerRule.TOUCH,
        action=ActionMode.BOTH,
        tolerance_pct=0.25,
        cooldown_bars=2,
    )
    assert len(ema_vals) == len(bars)
    assert ema_vals[19] is None
    assert ema_vals[20] is not None
    assert len(signals) > 0

    _, buy_only = evaluate_ema_signals(
        bars,
        period=21,
        trigger=TriggerRule.CROSS,
        action=ActionMode.BUY_ONLY,
    )
    assert all(s.side == "buy" for s in buy_only)


def test_store_crud_and_backtest_simulator() -> None:
    store = Store(":memory:", seed_defaults=True)
    try:
        rules = store.list_rules()
        assert len(rules) == 2
        gld = next(r for r in rules if r.symbol == "GLD")
        assert gld.timeframe == "30Min"
        assert gld.ema_period == 21

        updated = store.update_rule(gld.id, StrategyRuleUpdate(ema_period=9, order_amount=750.0))
        assert updated is not None
        assert updated.ema_period == 9
        assert updated.order_amount == 750.0

        bars = generate_synthetic_bars("GLD", "30Min", count=200)
        sim = run_backtest(updated, bars, initial_equity=100_000.0, data_source="synthetic")
        assert sim.bars_tested == 200
        assert sim.total_trades > 0
        assert sim.final_equity > 0

        custom = store.create_rule(StrategyRuleCreate(symbol="ETH/USD", timeframe="15Min", ema_period=14))
        assert custom.asset_class.value == "crypto"
        assert store.delete_rule(custom.id) is True
    finally:
        store.close()


def test_sandbox_end_to_end_ui_strategies_and_ticking() -> None:
    cfg = Settings(_env_file=None, demo_mode=True, risk_max_order_notional=5000.0)
    store = Store(":memory:", seed_defaults=True)
    app = create_app(settings=cfg, store=store, enable_stream=False, sandbox_mode=True)

    with TestClient(app) as client:
        # Serves standalone HTML UI
        ui_res = client.get("/")
        assert ui_res.status_code == 200
        assert "TradeBot" in ui_res.text

        # Health shows sandbox_mode=True
        health = client.get("/health").json()
        assert health["sandbox_mode"] is True

        # Seeded GLD 30m 21 EMA strategy exists
        rules = client.get("/api/v1/strategies").json()
        gld = next(r for r in rules if r["symbol"] == "GLD")
        assert gld["timeframe"] == "30Min"
        assert gld["ema_period"] == 21

        # Chart indicators endpoint returns bars + warmed-up EMA + signals
        ind = client.get(
            "/api/v1/market/indicators/GLD",
            params={"timeframe": "30Min", "ema_period": 21, "limit": 80},
        )
        assert ind.status_code == 200
        ind_data = ind.json()
        assert len(ind_data["bars"]) == 80
        assert len(ind_data["ema"]) == 80
        assert ind_data["ema"][-1] is not None

        # Run backtest simulator on GLD rule
        sim = client.post(
            f"/api/v1/strategies/{gld['id']}/simulate",
            json={"bars": 160, "use_synthetic": True},
        )
        assert sim.status_code == 200
        assert sim.json()["bars_tested"] >= 160

        # Evaluate rule immediately
        ev = client.post(f"/api/v1/strategies/{gld['id']}/evaluate")
        assert ev.status_code == 200
        assert ev.json()["ema_value"] is not None

        # Enable rule with auto-orders and advance sandbox ticks + submit manual sandbox order
        patch = client.patch(
            f"/api/v1/strategies/{gld['id']}",
            json={"enabled": True, "dry_run": False},
        )
        assert patch.status_code == 200

        tick = client.post("/api/v1/sandbox/tick", json={"steps": 3, "evaluate_enabled": True})
        assert tick.status_code == 200
        assert tick.json()["step"] == 3

        # Manual market buy in sandbox fills immediately and shows up in positions
        buy = client.post(
            "/api/v1/orders",
            json={"symbol": "GLD", "side": "buy", "notional": 500.0, "time_in_force": "day"},
        )
        assert buy.status_code == 201
        assert buy.json()["status"] == "filled"

        positions = client.get("/api/v1/positions").json()
        assert any(p["symbol"] == "GLD" for p in positions)

        # Asset / ticker search endpoint
        gold_hits = client.get("/api/v1/market/assets", params={"q": "gold"}).json()
        assert any(a["symbol"] == "GLD" for a in gold_hits)
        pop_hits = client.get("/api/v1/market/assets").json()
        assert len(pop_hits) >= 5

        # Create, enable, pause, and delete a brand-new rule via HTTP API
        created = client.post(
            "/api/v1/strategies",
            json={"name": "Test NVDA", "symbol": "NVDA", "timeframe": "15Min", "ema_period": 21},
        )
        assert created.status_code == 201
        new_id = created.json()["id"]
        assert client.patch(f"/api/v1/strategies/{new_id}", json={"enabled": True}).json()["enabled"] is True
        assert client.patch(f"/api/v1/strategies/{new_id}", json={"enabled": False}).json()["enabled"] is False
        assert client.delete(f"/api/v1/strategies/{new_id}").status_code == 204
        assert client.get(f"/api/v1/strategies/{new_id}").status_code == 404

        # Logs recorded
        logs = client.get("/api/v1/logs").json()
        assert len(logs) >= 1
    store.close()
