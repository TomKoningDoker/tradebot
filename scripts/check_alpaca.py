"""Quick live connectivity check once Alpaca paper API keys are set in .env."""

from __future__ import annotations

import asyncio

from tradebot.broker.client import AlpacaBrokerClient
from tradebot.config import get_settings


async def main() -> None:
    settings = get_settings()
    broker = AlpacaBrokerClient(settings)
    try:
        quote = await broker.get_latest_quote("BTC/USD")
        print(f"Crypto quote OK: BTC/USD bid={quote.bid_price} ask={quote.ask_price}")

        if not broker.is_configured:
            print("Set ALPACA_API_KEY and ALPACA_SECRET_KEY in .env to test account endpoints.")
            return

        account = await broker.get_account()
        clock = await broker.get_clock()
        mode = "PAPER" if account.paper else "LIVE"
        print(
            f"Account OK ({mode}): status={account.status} "
            f"equity=${account.equity:,.2f} buying_power=${account.buying_power:,.2f}"
        )
        print(f"Market clock OK: is_open={clock.is_open}")
    finally:
        await broker.aclose()


if __name__ == "__main__":
    asyncio.run(main())
