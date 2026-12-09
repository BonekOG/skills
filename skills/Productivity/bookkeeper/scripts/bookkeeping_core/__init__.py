"""Core accounting support for the bookkeeper skill."""

from .cli import main
from .config import BookkeepingConfig, load_config
from .db import BookkeepingError, connect_database, initialize_database, validate_schema

__all__ = [
    "BookkeepingError",
    "BookkeepingConfig",
    "connect_database",
    "initialize_database",
    "load_config",
    "main",
    "validate_schema",
]

__version__ = "0.1.0"
