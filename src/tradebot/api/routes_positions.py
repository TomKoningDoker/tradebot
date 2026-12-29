from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Query

from tradebot.api.deps import BrokerDep
from tradebot.broker.models import OrderInfo, PositionInfo

router = APIRouter(prefix="/positions", tags=["positions"])


@router.get("", response_model=list[PositionInfo])
async def list_positions(broker: BrokerDep) -> list[PositionInfo]:
    return await broker.list_positions()


@router.delete("")
async def close_all_positions(
    broker: BrokerDep,
    cancel_orders: Annotated[bool, Query()] = True,
) -> list[dict[str, Any]]:
    return await broker.close_all_positions(cancel_orders=cancel_orders)


@router.get("/{symbol:path}", response_model=PositionInfo)
async def get_position(
    symbol: str,
    broker: BrokerDep,
) -> PositionInfo:
    return await broker.get_position(symbol)


@router.delete("/{symbol:path}", response_model=OrderInfo)
async def close_position(
    symbol: str,
    broker: BrokerDep,
    qty: Annotated[float | None, Query(gt=0)] = None,
    percentage: Annotated[float | None, Query(gt=0, le=100)] = None,
) -> OrderInfo:
    return await broker.close_position(symbol, qty=qty, percentage=percentage)
