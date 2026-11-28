"""Typed errors with stable, user-facing messages."""


class ShopError(Exception):
    """Base class for expected errors."""


class ConfigError(ShopError):
    """Configuration is missing or invalid."""


class ValidationError(ShopError):
    """An order cannot be turned into an invoice."""

    def __init__(self, message: str, issues: list[str] | None = None):
        super().__init__(message)
        self.issues = issues or []


class AuthenticationError(ShopError):
    """The seller account is not authorized."""


class TransientProviderError(ShopError):
    """eBay did not answer in time; retrying may work."""


class ProviderHttpError(ShopError):
    """eBay answered with an error status."""

    def __init__(self, message: str, status: int, body: str = ""):
        super().__init__(message)
        self.status = status
        self.body = body
