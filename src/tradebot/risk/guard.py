from __future__ import annotations

from pydantic import BaseModel

from tradebot.broker.exceptions import RiskRejectedError
from tradebot.broker.models import OrderRequest
from tradebot.config import Settings


class RiskStatus(BaseModel):
    kill_switch_active: bool
    kill_switch_reason: str | None = None
    max_order_notional: float
    max_order_qty: float
    allowed_symbols: list[str]
    blocked_symbols: list[str]


class RiskGuard:
    """Pre-trade risk checks enforced before any order is sent to Alpaca."""

    def __init__(self, settings: Settings) -> None:
        self._max_notional = settings.risk_max_order_notional
        self._max_qty = settings.risk_max_order_qty
        self._allowed = settings.allowed_symbols_set
        self._blocked = settings.blocked_symbols_set
        self._kill_switch_active = False
        self._kill_switch_reason: str | None = None

    @property
    def kill_switch_active(self) -> bool:
        return self._kill_switch_active

    def set_kill_switch(self, active: bool, reason: str | None = None) -> RiskStatus:
        self._kill_switch_active = active
        self._kill_switch_reason = reason if active else None
        return self.status()

    def status(self) -> RiskStatus:
        return RiskStatus(
            kill_switch_active=self._kill_switch_active,
            kill_switch_reason=self._kill_switch_reason,
            max_order_notional=self._max_notional,
            max_order_qty=self._max_qty,
            allowed_symbols=sorted(self._allowed),
            blocked_symbols=sorted(self._blocked),
        )

    def validate_order(self, order: OrderRequest, reference_price: float | None = None) -> None:
        if self._kill_switch_active:
            detail = f" ({self._kill_switch_reason})" if self._kill_switch_reason else ""
            raise RiskRejectedError(f"Kill switch is active{detail}. New orders are blocked.")

        symbol = order.symbol.upper()
        if symbol in self._blocked:
            raise RiskRejectedError(f"Symbol '{symbol}' is on the blocked list.")

        if self._allowed and symbol not in self._allowed:
            raise RiskRejectedError(f"Symbol '{symbol}' is not on the allowed symbols list.")

        if order.qty is not None and order.qty > self._max_qty:
            raise RiskRejectedError(
                f"Order qty {order.qty} exceeds max allowed qty {self._max_qty}."
            )

        if order.notional is not None and order.notional > self._max_notional:
            raise RiskRejectedError(
                f"Order notional ${order.notional:.2f} exceeds max allowed ${self._max_notional:.2f}."
            )

        price = order.limit_price or order.stop_price or reference_price
        if order.qty is not None and price is not None:
            est_notional = order.qty * price
            if est_notional > self._max_notional:
                raise RiskRejectedError(
                    f"Estimated order notional ${est_notional:.2f} exceeds max allowed "
                    f"${self._max_notional:.2f}."
                )
