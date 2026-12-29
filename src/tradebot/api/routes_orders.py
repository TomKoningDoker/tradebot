from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Query, Response, status

from tradebot.api.deps import BrokerDep, EngineDep
from tradebot.broker.models import OrderInfo, OrderRequest, OrderStatusFilter

router = APIRouter(prefix="/orders", tags=["orders"])


@router.get("", response_model=list[OrderInfo])
async def list_orders(
    broker: BrokerDep,
    order_status: Annotated[OrderStatusFilter, Query(alias="status")] = OrderStatusFilter.OPEN,
    limit: Annotated[int, Query(ge=1, le=500)] = 50,
    symbols: Annotated[str | None, Query(description="Comma-separated symbols filter")] = None,
) -> list[OrderInfo]:
    symbol_list = [s.strip() for s in symbols.split(",") if s.strip()] if symbols else None
    return await broker.list_orders(status=order_status, limit=limit, symbols=symbol_list)


@router.post("", response_model=OrderInfo, status_code=status.HTTP_201_CREATED)
async def create_order(
    order: OrderRequest,
    engine: EngineDep,
) -> OrderInfo:
    return await engine.submit_guarded_order(order)


@router.get("/{order_id}", response_model=OrderInfo)
async def get_order(
    order_id: str,
    broker: BrokerDep,
) -> OrderInfo:
    return await broker.get_order(order_id)


@router.delete("/{order_id}", status_code=status.HTTP_204_NO_CONTENT)
async def cancel_order(
    order_id: str,
    broker: BrokerDep,
) -> Response:
    await broker.cancel_order(order_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.delete("")
async def cancel_all_orders(broker: BrokerDep) -> list[dict[str, Any]]:
    return await broker.cancel_all_orders()
