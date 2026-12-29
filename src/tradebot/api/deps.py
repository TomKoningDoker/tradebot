from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, Request

from tradebot.api.ws import UpdateHub
from tradebot.broker.client import AlpacaBrokerClient
from tradebot.broker.stream import AlpacaTradeStream
from tradebot.config import Settings
from tradebot.engine.base import BotEngine
from tradebot.engine.dual_ema_runner import DualEmaRunner
from tradebot.engine.rule_runner import MultiRuleEmaStrategy
from tradebot.risk.guard import RiskGuard
from tradebot.storage.db import Store
from tradebot.storage.dual_ema_store import DualEmaStore


@dataclass
class AppContainer:
    settings: Settings
    broker: AlpacaBrokerClient
    risk: RiskGuard
    engine: BotEngine
    hub: UpdateHub
    stream: AlpacaTradeStream
    store: Store
    rule_runner: MultiRuleEmaStrategy
    dual_ema_store: DualEmaStore
    dual_ema_runner: DualEmaRunner
    sandbox_mode: bool = False


def get_container(request: Request) -> AppContainer:
    return request.app.state.container


def get_broker(request: Request) -> AlpacaBrokerClient:
    return get_container(request).broker


def get_engine(request: Request) -> BotEngine:
    return get_container(request).engine


def get_risk(request: Request) -> RiskGuard:
    return get_container(request).risk


ContainerDep = Annotated[AppContainer, Depends(get_container)]
BrokerDep = Annotated[AlpacaBrokerClient, Depends(get_broker)]
EngineDep = Annotated[BotEngine, Depends(get_engine)]
RiskDep = Annotated[RiskGuard, Depends(get_risk)]
