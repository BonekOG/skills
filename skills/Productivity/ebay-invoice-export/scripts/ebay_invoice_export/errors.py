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

    def __init__(
        self,
        message: str,
        status: int,
        body: str = "",
        server_date: str = "",
    ):
        super().__init__(message)
        self.status = status
        self.body = body
        self.server_date = server_date

    def error_ids(self) -> list[int]:
        """Return eBay's numeric error IDs from the JSON body, nothing else."""
        import json

        try:
            data = json.loads(self.body)
        except (TypeError, ValueError):
            return []
        errors = data.get("errors") if isinstance(data, dict) else None
        if not isinstance(errors, list):
            return []
        ids: list[int] = []
        for item in errors:
            if isinstance(item, dict):
                try:
                    ids.append(int(item.get("errorId")))
                except (TypeError, ValueError):
                    continue
        return ids

    @property
    def error_code(self) -> str:
        ids = self.error_ids()
        suffix = "_" + "_".join(str(item) for item in ids) if ids else ""
        return f"ebay_http_{self.status}{suffix}"
