from __future__ import annotations

import pytest
from pydantic import ValidationError

from tradebot.broker.exceptions import RiskRejectedError
from tradebot.broker.models import OrderRequest, OrderSide, OrderType, TimeInForce
from tradebot.config import Settings
from tradebot.risk.guard import RiskGuard


def test_live_trading_requires_explicit_opt_in() -> None:
    with pytest.raises(ValidationError, match="ALLOW_LIVE_TRADING"):
        Settings(_env_file=None, alpaca_paper=False, allow_live_trading=False)

    cfg = Settings(_env_file=None, alpaca_paper=False, allow_live_trading=True)
    assert cfg.alpaca_paper is False


def test_order_request_validation() -> None:
    with pytest.raises(ValidationError, match="exactly one"):
        OrderRequest(symbol="AAPL", side=OrderSide.BUY)

    with pytest.raises(ValidationError, match="limit_price"):
        OrderRequest(symbol="AAPL", side=OrderSide.BUY, type=OrderType.LIMIT, qty=1)

    with pytest.raises(ValidationError, match="Crypto orders require"):
        OrderRequest(
            symbol="BTC/USD",
            side=OrderSide.BUY,
            qty=0.01,
            time_in_force=TimeInForce.DAY,
        )

    crypto_order = OrderRequest(
        symbol="btc/usd",
        side=OrderSide.BUY,
        notional=50.0,
        time_in_force=TimeInForce.GTC,
    )
    assert crypto_order.symbol == "BTC/USD"


def test_risk_guard_checks() -> None:
    cfg = Settings(
        _env_file=None,
        risk_max_order_notional=500.0,
        risk_max_order_qty=10.0,
        risk_allowed_symbols="AAPL,BTC/USD",
        risk_blocked_symbols="GME",
    )
    guard = RiskGuard(cfg)

    # Valid order passes
    guard.validate_order(OrderRequest(symbol="AAPL", side=OrderSide.BUY, qty=2, type=OrderType.LIMIT, limit_price=150.0))

    # Not on allowlist
    with pytest.raises(RiskRejectedError, match="allowed"):
        guard.validate_order(OrderRequest(symbol="MSFT", side=OrderSide.BUY, qty=1))

    # On blocklist
    with pytest.raises(RiskRejectedError, match="blocked"):
        guard.validate_order(OrderRequest(symbol="GME", side=OrderSide.BUY, qty=1))

    # Exceeds max qty
    with pytest.raises(RiskRejectedError, match="qty"):
        guard.validate_order(OrderRequest(symbol="AAPL", side=OrderSide.BUY, qty=20))

    # Exceeds max notional
    with pytest.raises(RiskRejectedError, match="notional"):
        guard.validate_order(
            OrderRequest(symbol="BTC/USD", side=OrderSide.BUY, notional=600.0, time_in_force=TimeInForce.GTC)
        )

    # Estimated limit notional exceeds max
    with pytest.raises(RiskRejectedError, match="Estimated"):
        guard.validate_order(
            OrderRequest(symbol="AAPL", side=OrderSide.BUY, qty=4, type=OrderType.LIMIT, limit_price=200.0)
        )

    # Kill switch blocks everything
    guard.set_kill_switch(True, reason="manual halt")
    with pytest.raises(RiskRejectedError, match="Kill switch"):
        guard.validate_order(OrderRequest(symbol="AAPL", side=OrderSide.BUY, qty=1))
