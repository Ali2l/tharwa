"""Shared availability error, independent of order types and trading clients."""

class BrokerUnavailableError(Exception):
    """Broker state could not be fetched safely."""

    def __init__(self, message: str, *, cause_code: str | None = None,
                 details: dict | None = None) -> None:
        super().__init__(message)
        self.cause_code = cause_code
        self.details = details or {}
