"""Typed errors with stable meanings for the CLI."""

from __future__ import annotations


class SkillError(Exception):
    """Base error shown to the operator."""


class ConfigError(SkillError):
    """Configuration or setup problem."""


class ValidationError(SkillError):
    """Invalid recipient, reference, or request."""


class AuthenticationError(SkillError):
    """DHL or Portokasse rejected the credentials."""


class ProviderError(SkillError):
    """The provider answered with an error."""

    def __init__(self, status: int, message: str, *, body: str = ""):
        super().__init__(message)
        self.status = status
        self.body = body[:1200]


class TransientError(SkillError):
    """Network or temporary provider failure."""


class PurchaseUnknownError(SkillError):
    """The purchase may have reached DHL but has no confirmed result."""


class PendingPurchaseError(SkillError):
    """A previous purchase must be resolved before another one starts."""
