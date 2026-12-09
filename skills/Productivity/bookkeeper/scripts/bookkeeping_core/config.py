"""Central bookkeeping configuration loaded from the existing invoice profile."""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from .db import BookkeepingError


DEFAULT_CONFIG_PATH = "~/.config/ebay-invoice-export/config.toml"
DEFAULT_DATABASE_PATH = "~/.local/share/bookkeeper/bookkeeping.sqlite3"


@dataclass(frozen=True)
class BookkeepingConfig:
    path: Path
    database: Path
    company_name: str
    street: str
    postal_code: str
    city: str
    country: str
    tax_id: str
    vat_id: str
    fiscal_year: int
    small_business: bool


def resolve_config_path(value: str | Path | None = None) -> Path:
    raw = str(value or os.environ.get("BOOKKEEPING_CONFIG") or DEFAULT_CONFIG_PATH)
    return Path(raw).expanduser().resolve()


def _text(table: dict, key: str) -> str:
    value = table.get(key, "")
    return str(value).strip() if isinstance(value, str) else ""


def _boolean(value: object, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"1", "true", "yes", "ja"}:
            return True
        if lowered in {"0", "false", "no", "nein"}:
            return False
    return default


def _fiscal_year(value: object) -> int:
    if value is None or value == "":
        return datetime.now(timezone.utc).year
    try:
        year = int(value)
    except (TypeError, ValueError) as exc:
        raise BookkeepingError("config_invalid_fiscal_year", 2) from exc
    if year < 1000 or year > 9999:
        raise BookkeepingError("config_invalid_fiscal_year", 2)
    return year


def load_config(
    path: str | Path | None = None,
    *,
    database_override: str | Path | None = None,
) -> BookkeepingConfig:
    """Read bookkeeping settings and reuse the invoice profile's company data."""

    config_path = resolve_config_path(path)
    try:
        with config_path.open("rb") as handle:
            data = tomllib.load(handle)
    except FileNotFoundError as exc:
        raise BookkeepingError("config_not_found", 2) from exc
    except PermissionError as exc:
        raise BookkeepingError("config_unreadable", 2) from exc
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise BookkeepingError("config_invalid", 2) from exc
    if not isinstance(data, dict):
        raise BookkeepingError("config_invalid", 2)

    shop = data.get("shop")
    invoice = data.get("invoice")
    bookkeeping = data.get("bookkeeping")
    if not isinstance(shop, dict):
        raise BookkeepingError("config_shop_missing", 2)
    invoice = invoice if isinstance(invoice, dict) else {}
    bookkeeping = bookkeeping if isinstance(bookkeeping, dict) else {}

    company_name = _text(shop, "name")
    street = _text(shop, "street")
    postal_code = _text(shop, "postal_code")
    city = _text(shop, "city")
    country = (_text(shop, "country") or "DE").upper()
    tax_id = _text(shop, "tax_id")
    vat_id = _text(shop, "vat_id")
    if not company_name or not street or not postal_code or not city:
        raise BookkeepingError("config_company_incomplete", 2)
    if not tax_id and not vat_id:
        raise BookkeepingError("config_tax_id_missing", 2)
    if len(country) != 2:
        raise BookkeepingError("config_country_invalid", 2)

    default_small_business = _boolean(invoice.get("small_business"), False)
    small_business = _boolean(
        bookkeeping.get("small_business"), default_small_business
    )
    database_value = database_override or bookkeeping.get("database") or DEFAULT_DATABASE_PATH
    database = Path(str(database_value)).expanduser()
    if not database.is_absolute():
        database = config_path.parent / database
    database = database.resolve()

    return BookkeepingConfig(
        path=config_path,
        database=database,
        company_name=company_name,
        street=street,
        postal_code=postal_code,
        city=city,
        country=country,
        tax_id=tax_id,
        vat_id=vat_id,
        fiscal_year=_fiscal_year(bookkeeping.get("fiscal_year")),
        small_business=small_business,
    )
