"""Storage configuration, secrets, and address validation."""

from __future__ import annotations

import os
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .errors import ConfigError, ValidationError

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10 fallback for the simple template
    tomllib = None  # type: ignore[assignment]

DEFAULT_CONFIG_PATH = "~/.config/internetmarke/config.toml"
DEFAULT_DATA_DIR = "~/.local/share/internetmarke"
DEFAULT_OUTPUT_DIR = "~/Documents/Briefmarken"
DEFAULT_BASE_URL = "https://api-eu.dhl.com/post/de/shipping/im/v1"
DEFAULT_PRODUCT_CODE = 21
DEFAULT_PRODUCT_NAME = "Großbrief"
DEFAULT_UNIT_PRICE_CENTS = 180
DEFAULT_MAX_PURCHASE_EUR = 30.0
DEFAULT_COLUMNS = 2
DEFAULT_ROWS = 5

SKILL_DIR = Path(__file__).resolve().parents[2]
TEMPLATE_DIR = SKILL_DIR / "templates"


@dataclass(frozen=True)
class Secrets:
    client_id: str = ""
    client_secret: str = ""
    username: str = ""
    password: str = ""
    live_ack: str = ""

    @classmethod
    def from_env(cls) -> "Secrets":
        return cls(
            client_id=os.environ.get("INTERNETMARKE_CLIENT_ID", "").strip(),
            client_secret=os.environ.get("INTERNETMARKE_CLIENT_SECRET", "").strip(),
            username=os.environ.get("INTERNETMARKE_USERNAME", "").strip(),
            password=os.environ.get("INTERNETMARKE_PASSWORD", "").strip(),
            live_ack=os.environ.get("INTERNETMARKE_LIVE_PURCHASE_ACK", "").strip(),
        )

    def credentials_ready(self) -> bool:
        return bool(self.client_id and self.client_secret and self.username and self.password)

    def live_ack_ready(self) -> bool:
        return self.live_ack.upper() == "YES"


@dataclass(frozen=True)
class InternetmarkeSettings:
    mode: str = "live"
    base_url: str = DEFAULT_BASE_URL
    timeout_seconds: int = 30
    product_code: int = DEFAULT_PRODUCT_CODE
    product_name: str = DEFAULT_PRODUCT_NAME
    unit_price_cents: int = DEFAULT_UNIT_PRICE_CENTS
    max_purchase_eur: float = DEFAULT_MAX_PURCHASE_EUR


@dataclass(frozen=True)
class Address:
    name: str = ""
    street: str = ""
    postal_code: str = ""
    city: str = ""
    country: str = "DEU"

    def as_api(self) -> dict[str, str]:
        return {
            "name": self.name,
            "addressLine1": self.street,
            "postalCode": self.postal_code,
            "city": self.city,
            "country": self.country,
        }


@dataclass(frozen=True)
class AppConfig:
    internetmarke: InternetmarkeSettings
    data_dir: Path
    output_dir: Path
    secrets: Secrets
    config_path: Path
    root: Path

    @property
    def mode(self) -> str:
        return self.internetmarke.mode


def _parse_simple_toml(text: str) -> dict[str, Any]:
    """Parse the flat tables and scalar values used by the storage template."""
    result: dict[str, Any] = {}
    table = result
    for number, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("[") and line.endswith("]"):
            name = line[1:-1].strip()
            if not name:
                raise ConfigError(f"Leerer Tabellenname in Zeile {number}")
            table = result.setdefault(name, {})
            if not isinstance(table, dict):
                raise ConfigError(f"Tabellenname kollidiert in Zeile {number}")
            continue
        if "=" not in line:
            raise ConfigError(f"Ungültige Konfigurationszeile {number}")
        key, raw_value = line.split("=", 1)
        table[key.strip()] = _parse_scalar(raw_value.strip(), number)
    return result


def _parse_scalar(raw: str, number: int) -> Any:
    if not raw:
        return ""
    if raw[0] in ("'", '"'):
        quote = raw[0]
        if len(raw) < 2 or raw[-1] != quote:
            raise ConfigError(f"Nicht geschlossener String in Zeile {number}")
        return raw[1:-1]
    lowered = raw.lower()
    if lowered in ("true", "false"):
        return lowered == "true"
    try:
        return int(raw)
    except ValueError:
        try:
            return float(raw)
        except ValueError:
            return raw


def _load_toml(text: str) -> dict[str, Any]:
    if tomllib is not None:
        try:
            data = tomllib.loads(text)
        except tomllib.TOMLDecodeError as exc:
            raise ConfigError(f"Konfiguration kann nicht gelesen werden: {exc}") from exc
        return data if isinstance(data, dict) else {}
    return _parse_simple_toml(text)


def resolve_config_path(path: Path | str | None = None) -> Path:
    raw = str(path or os.environ.get("INTERNETMARKE_CONFIG") or DEFAULT_CONFIG_PATH)
    return Path(raw).expanduser().resolve()


def _load_dotenv(path: Path) -> None:
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def bootstrap_files(path: Path | str | None = None) -> dict[str, str]:
    """Create config.toml, a private .env and the job example without overwriting."""
    config_path = resolve_config_path(path)
    env_path = config_path.parent / ".env"
    sources = (
        (TEMPLATE_DIR / "config.toml", config_path),
        (TEMPLATE_DIR / ".env.example", env_path),
        (TEMPLATE_DIR / "job.example.json", config_path.parent / "job.example.json"),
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


def force_mock() -> bool:
    """True when the caller demands a rehearsal that can never buy.

    The eBay workflow sets INTERNETMARKE_FORCE_MOCK=1 for its --simulate mode.
    It switches the mode to mock and makes the live API client refuse to start.
    """
    return os.environ.get("INTERNETMARKE_FORCE_MOCK", "").strip().lower() in {
        "1",
        "true",
        "yes",
    }


def load_config(
    path: Path | str | None = None,
    data_dir: Path | None = None,
) -> AppConfig:
    config_path = resolve_config_path(path)
    root = config_path.parent
    _load_dotenv(root / ".env")
    if not config_path.is_file():
        raise ConfigError(
            f"Konfigurationsdatei nicht gefunden: {config_path}; "
            "mit setup anlegen"
        )
    try:
        raw = _load_toml(config_path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ConfigError(f"Konfiguration kann nicht gelesen werden: {exc}") from exc
    storage = raw.get("storage", {})
    if not isinstance(storage, dict):
        raise ConfigError("Konfiguration enthält eine ungültige [storage]-Tabelle")
    raw_data_dir = data_dir or Path(
        os.environ.get("INTERNETMARKE_DATA_DIR", "").strip()
        or str(storage.get("data_dir", DEFAULT_DATA_DIR))
    ).expanduser()
    raw_output_dir = Path(
        os.environ.get("INTERNETMARKE_OUTPUT_DIR", "").strip()
        or str(storage.get("output_dir", DEFAULT_OUTPUT_DIR))
    ).expanduser()
    return AppConfig(
        internetmarke=InternetmarkeSettings(
            base_url=os.environ.get("INTERNETMARKE_BASE_URL", DEFAULT_BASE_URL).rstrip("/"),
            mode="mock" if force_mock() else "live",
        ),
        data_dir=Path(raw_data_dir).expanduser(),
        output_dir=Path(raw_output_dir).expanduser(),
        secrets=Secrets.from_env(),
        config_path=config_path,
        root=root,
    )


def validate_config(
    config: AppConfig, *, require_purchase_ack: bool = True
) -> list[str]:
    issues: list[str] = []
    if config.mode == "live" and not config.secrets.credentials_ready():
        issues.append(
            "Internetmarke-Zugangsdaten fehlen; INTERNETMARKE_CLIENT_ID, "
            "INTERNETMARKE_CLIENT_SECRET, INTERNETMARKE_USERNAME und "
            "INTERNETMARKE_PASSWORD in .env eintragen"
        )
    if (
        require_purchase_ack
        and config.mode == "live"
        and not config.secrets.live_ack_ready()
    ):
        issues.append(
            "Live-Postkauf ist nicht freigegeben; INTERNETMARKE_LIVE_PURCHASE_ACK=YES "
            "nach dem Setup-Test setzen"
        )
    try:
        config.data_dir.mkdir(parents=True, exist_ok=True)
        probe = config.data_dir / ".write-test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
    except OSError as exc:
        issues.append(f"storage.data_dir ist nicht beschreibbar: {exc}")
    try:
        config.output_dir.mkdir(parents=True, exist_ok=True)
        probe = config.output_dir / ".write-test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
    except OSError as exc:
        issues.append(f"storage.output_dir ist nicht beschreibbar: {exc}")
    return issues


def _normalize_address(
    *,
    name: str,
    street: str,
    postal_code: str,
    city: str,
    country: str,
    name_flag: str,
    street_flag: str,
    postal_flag: str,
    city_flag: str,
    country_flag: str,
) -> Address:
    country_code = (country or "DEU").strip().upper()
    if country_code == "DE":
        country_code = "DEU"
    address = Address(
        name=" ".join(name.split()),
        street=" ".join(street.split()),
        postal_code=postal_code.strip(),
        city=" ".join(city.split()),
        country=country_code,
    )
    if not address.name:
        raise ValidationError(f"{name_flag} fehlt")
    if len(address.name) > 50:
        raise ValidationError(f"{name_flag} ist länger als 50 Zeichen")
    if not address.street:
        raise ValidationError(f"{street_flag} fehlt")
    if len(address.street) > 50:
        raise ValidationError(f"{street_flag} ist länger als 50 Zeichen")
    if not (len(address.postal_code) == 5 and address.postal_code.isdigit()):
        raise ValidationError(f"{postal_flag} muss aus fünf Ziffern bestehen")
    if not address.city:
        raise ValidationError(f"{city_flag} fehlt")
    if len(address.city) > 40:
        raise ValidationError(f"{city_flag} ist länger als 40 Zeichen")
    if address.country != "DEU":
        raise ValidationError(
            f"Dieses Produkt ist ein nationaler Großbrief; {country_flag} muss DEU sein"
        )
    return address


def normalize_recipient(
    name: str,
    street: str,
    postal_code: str,
    city: str,
    country: str = "DEU",
) -> Address:
    return _normalize_address(
        name=name,
        street=street,
        postal_code=postal_code,
        city=city,
        country=country,
        name_flag="recipients[].name",
        street_flag="recipients[].street",
        postal_flag="recipients[].postal_code",
        city_flag="recipients[].city",
        country_flag="recipients[].country",
    )


def normalize_sender(
    name: str,
    street: str,
    postal_code: str,
    city: str,
    country: str = "DEU",
) -> Address:
    return _normalize_address(
        name=name,
        street=street,
        postal_code=postal_code,
        city=city,
        country=country,
        name_flag="sender.name",
        street_flag="sender.street",
        postal_flag="sender.postal_code",
        city_flag="sender.city",
        country_flag="sender.country",
    )
