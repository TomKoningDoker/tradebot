from __future__ import annotations


class BrokerError(Exception):
    """Base error raised by the broker layer."""

    def __init__(self, message: str, status_code: int = 502, code: int | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.code = code


class BrokerNotConfiguredError(BrokerError):
    """Raised when Alpaca credentials are missing."""

    def __init__(self) -> None:
        super().__init__(
            "Alpaca API credentials are not configured. Set ALPACA_API_KEY and "
            "ALPACA_SECRET_KEY in .env.",
            status_code=503,
        )


class BrokerAuthError(BrokerError):
    """Raised when Alpaca rejects the provided API credentials."""

    def __init__(self, message: str = "Invalid Alpaca API credentials.") -> None:
        super().__init__(message, status_code=401)


class BrokerNotFoundError(BrokerError):
    """Raised when an order, position, or symbol is not found on Alpaca."""

    def __init__(self, message: str) -> None:
        super().__init__(message, status_code=404)


class RiskRejectedError(Exception):
    """Raised when a pre-trade risk guardrail rejects an order."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason
