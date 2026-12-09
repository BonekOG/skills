"""Configuration and credentials for the eBay invoice export."""

from __future__ import annotations

import json
import os
import shutil
import tomllib
from dataclasses import dataclass, replace
from pathlib import Path

from .errors import ConfigError

DEFAULT_CONFIG_PATH = "~/.config/ebay-invoice-export/config.toml"
DEFAULT_DATA_DIR = "~/.local/share/ebay-invoice-export"
DEFAULT_OUTPUT_ROOT = "~/Documents/eBay-Rechnungen"
TEMPLATE_DIR = Path(__file__).resolve().parents[2] / "templates"

ENDPOINTS = {
    "production": {
        "api": "https://api.ebay.com",
        "auth": "https://auth.ebay.com/oauth2/authorize",
        "token": "https://api.ebay.com/identity/v1/oauth2/token",
    },
    "sandbox": {
        "api": "https://api.sandbox.ebay.com",
        "auth": "https://auth.sandbox.ebay.com/oauth2/authorize",
        "token": "https://api.sandbox.ebay.com/identity/v1/oauth2/token",
    },
}


def resolve_config_path(path: Path | str | None = None) -> Path:
    raw = str(path or os.environ.get("EBAY_INVOICE_CONFIG") or DEFAULT_CONFIG_PATH)
    return Path(raw).expanduser().resolve()


def bootstrap_files(path: Path | str | None = None) -> dict[str, str]:
    """Create the configuration and .env from the bundled templates."""
    config_path = resolve_config_path(path)
    env_path = config_path.parent / ".env"
    sources = (
        (TEMPLATE_DIR / "config.toml", config_path),
        (TEMPLATE_DIR / ".env.example", env_path),
    )
    created: dict[str, str] = {}
    try:
        config_path.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ConfigError(f"Konfigurationsverzeichnis nicht anlegbar: {exc}") from exc
    for source, target in sources:
        if target.exists():
            continue
        if not source.is_file():
            raise ConfigError(f"Vorlage fehlt: {source}")
        try:
            shutil.copyfile(source, target)
            if target.name == ".env":
                os.chmod(target, 0o600)
        except OSError as exc:
            raise ConfigError(f"{target} nicht anlegbar: {exc}") from exc
        created[target.name] = str(target)
    return created


def _load_dotenv(path: Path) -> None:
    """Load a simple KEY=VALUE .env without overriding existing variables."""
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def stored_refresh_token(data_dir: Path) -> str:
    # Same override as auth.token_store_path (sandbox rehearsals).
    override = os.environ.get("EBAY_INVOICE_EXPORT_TOKEN_STORE", "").strip()
    path = Path(override).expanduser() if override else Path(data_dir) / ".tokens" / "ebay.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return ""
    return str(data.get("refresh_token") or "") if isinstance(data, dict) else ""


@dataclass(frozen=True)
class Secrets:
    ebay_client_id: str = ""
    ebay_client_secret: str = ""
    ebay_refresh_token: str = ""
    ebay_runame: str = ""

    @classmethod
    def from_env(cls) -> "Secrets":
        return cls(
            ebay_client_id=os.environ.get("EBAY_CLIENT_ID", "").strip(),
            ebay_client_secret=os.environ.get("EBAY_CLIENT_SECRET", "").strip(),
            ebay_refresh_token=os.environ.get("EBAY_REFRESH_TOKEN", "").strip(),
            ebay_runame=os.environ.get("EBAY_RUNAME", "").strip(),
        )

    def ebay_ready(self) -> bool:
        return bool(self.ebay_client_id and self.ebay_client_secret)


@dataclass(frozen=True)
class Seller:
    name: str = ""
    street: str = ""
    postal_code: str = ""
    city: str = ""
    country: str = "DE"
    email: str = ""
    phone: str = ""
    tax_id: str = ""
    vat_id: str = ""
    bank_name: str = ""
    iban: str = ""
    bic: str = ""

    def tax_identifier(self) -> str:
        if self.vat_id:
            return f"USt-IdNr. {self.vat_id}"
        if self.tax_id:
            return f"Steuernummer {self.tax_id}"
        return ""

    def bank_line(self) -> str:
        parts = [self.bank_name, self.iban, self.bic]
        return " \u00b7 ".join(part for part in parts if part)


@dataclass(frozen=True)
class InvoiceSettings:
    small_business: bool = True
    tax_rate_bp: int = 1900
    start_number: int = 1


@dataclass(frozen=True)
class EbaySettings:
    environment: str = "production"
    marketplace_id: str = "EBAY_DE"
    lookback_days: int = 14
    timeout_seconds: int = 30

    @property
    def api_base(self) -> str:
        return ENDPOINTS.get(self.environment, ENDPOINTS["production"])["api"]


@dataclass(frozen=True)
class AppConfig:
    seller: Seller
    invoice: InvoiceSettings
    ebay: EbaySettings
    data_dir: Path
    output_root: Path
    secrets: Secrets
    config_path: Path | None = None
    root: Path = Path(".")


def _get(table: dict, key: str, default):
    value = table.get(key, default)
    return default if value is None else value


def load_config(
    path: Path | str | None = None,
    data_dir: Path | None = None,
    output_root: Path | None = None,
) -> AppConfig:
    config_path = resolve_config_path(path)
    root = config_path.parent
    _load_dotenv(root / ".env")
    _load_dotenv(Path.cwd() / ".env")
    if not config_path.is_file():
        raise ConfigError(
            f"Konfigurationsdatei nicht gefunden: {config_path}; "
            "mit --init-config aus der Vorlage anlegen"
        )
    try:
        raw = tomllib.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ConfigError(f"Konfiguration kann nicht gelesen werden: {exc}") from exc

    shop = raw.get("shop", {})
    invoice_raw = raw.get("invoice", {})
    ebay_raw = raw.get("ebay", {})
    storage = raw.get("storage", {})

    seller = Seller(
        name=str(_get(shop, "name", "")).strip(),
        street=str(_get(shop, "street", "")).strip(),
        postal_code=str(_get(shop, "postal_code", "")).strip(),
        city=str(_get(shop, "city", "")).strip(),
        country=str(_get(shop, "country", "DE")).strip().upper() or "DE",
        email=str(_get(shop, "email", "")).strip(),
        phone=str(_get(shop, "phone", "")).strip(),
        tax_id=str(_get(shop, "tax_id", "")).strip(),
        vat_id=str(_get(shop, "vat_id", "")).strip(),
        bank_name=str(_get(shop, "bank_name", "")).strip(),
        iban=str(_get(shop, "iban", "")).strip(),
        bic=str(_get(shop, "bic", "")).strip(),
    )
    invoice = InvoiceSettings(
        small_business=bool(
            _get(invoice_raw, "small_business", _get(shop, "small_business", True))
        ),
        tax_rate_bp=int(round(float(_get(invoice_raw, "tax_rate", 19)) * 100)),
        start_number=int(
            _get(invoice_raw, "start_number", _get(invoice_raw, "number_start", 1))
        ),
    )
    environment = str(_get(ebay_raw, "environment", "production")).strip().lower()
    if environment not in ENDPOINTS:
        environment = "production"
    ebay = EbaySettings(
        environment=environment,
        marketplace_id=str(_get(ebay_raw, "marketplace_id", "EBAY_DE")).strip(),
        lookback_days=int(_get(ebay_raw, "lookback_days", 14)),
    )

    raw_data_dir = data_dir or Path(
        str(_get(storage, "data_dir", DEFAULT_DATA_DIR))
    ).expanduser()
    raw_output = output_root or Path(
        str(_get(storage, "output_root", DEFAULT_OUTPUT_ROOT))
    ).expanduser()
    secrets = Secrets.from_env()
    if not secrets.ebay_refresh_token:
        stored = stored_refresh_token(Path(raw_data_dir).expanduser())
        if stored:
            secrets = replace(secrets, ebay_refresh_token=stored)
    return AppConfig(
        seller=seller,
        invoice=invoice,
        ebay=ebay,
        data_dir=Path(raw_data_dir).expanduser(),
        output_root=Path(raw_output).expanduser(),
        secrets=secrets,
        config_path=config_path,
        root=root,
    )


def validate_config(config: AppConfig) -> list[str]:
    issues: list[str] = []
    if not config.seller.name:
        issues.append("shop.name fehlt")
    if not config.seller.street:
        issues.append("shop.street fehlt")
    if not config.seller.postal_code:
        issues.append("shop.postal_code fehlt")
    if not config.seller.city:
        issues.append("shop.city fehlt")
    if not (config.seller.tax_id or config.seller.vat_id):
        issues.append("shop.tax_id oder shop.vat_id fehlt")
    if not config.secrets.ebay_client_id or not config.secrets.ebay_client_secret:
        issues.append("EBAY_CLIENT_ID oder EBAY_CLIENT_SECRET fehlt")
    if config.invoice.start_number < 1:
        issues.append("invoice.start_number muss mindestens 1 sein")
    if not config.invoice.small_business and not 0 < config.invoice.tax_rate_bp <= 10000:
        issues.append("invoice.tax_rate muss zwischen 0 und 100 liegen")
    if config.ebay.lookback_days < 1:
        issues.append("ebay.lookback_days muss mindestens 1 sein")
    return issues


def redact(message: str, secrets: Secrets | None = None) -> str:
    text = str(message)
    if secrets is None:
        return text
    for value in (
        secrets.ebay_client_secret,
        secrets.ebay_refresh_token,
        secrets.ebay_client_id,
    ):
        if value:
            text = text.replace(value, "***")
    return text
