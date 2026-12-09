"""eBay OAuth: token store, validity check, and one-time authorization."""

from __future__ import annotations

import base64
import json
import os
import secrets
import shutil
import ssl
import subprocess
import time
import urllib.parse
import webbrowser
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any, Callable

from .config import AppConfig
from .errors import AuthenticationError, ProviderHttpError, TransientProviderError
from .http import form_encode, request

SCOPE = "https://api.ebay.com/oauth/api_scope/sell.fulfillment"
AUTH_BASE = {
    "production": "https://auth.ebay.com/oauth2/authorize",
    "sandbox": "https://auth.sandbox.ebay.com/oauth2/authorize",
}
TOKEN_BASE = {
    "production": "https://api.ebay.com/identity/v1/oauth2/token",
    "sandbox": "https://api.sandbox.ebay.com/identity/v1/oauth2/token",
}
DEFAULT_PORT = 8765
DEFAULT_TIMEOUT = 300


def token_store_path(config: AppConfig) -> Path:
    # A rehearsal with a sandbox --data-dir keeps using the real token cache
    # instead of copying credentials into the sandbox.
    override = os.environ.get("EBAY_INVOICE_EXPORT_TOKEN_STORE", "").strip()
    if override:
        return Path(override).expanduser()
    return config.data_dir / ".tokens" / "ebay.json"


def read_store(config: AppConfig) -> dict[str, Any]:
    path = token_store_path(config)
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def write_store(config: AppConfig, values: dict[str, Any]) -> Path:
    path = token_store_path(config)
    data = read_store(config)
    data.update(values)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(data, separators=(",", ":")), encoding="utf-8")
    os.replace(temp, path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return path


def stored_refresh_token(config: AppConfig) -> str:
    return str(read_store(config).get("refresh_token") or "")


def _basic_auth(config: AppConfig) -> str:
    raw = f"{config.secrets.ebay_client_id}:{config.secrets.ebay_client_secret}".encode()
    return "Basic " + base64.b64encode(raw).decode("ascii")


def refresh_access_token(config: AppConfig) -> str:
    """Exchange the refresh token for an access token and cache the result."""
    if not config.secrets.ebay_ready():
        raise AuthenticationError(
            "eBay-Zugangsdaten fehlen (EBAY_CLIENT_ID, EBAY_CLIENT_SECRET, "
            "EBAY_REFRESH_TOKEN); für die Erstautorisierung: --login"
        )
    try:
        response = request(
            "POST",
            TOKEN_BASE[config.ebay.environment if config.ebay.environment in TOKEN_BASE else "production"],
            headers={
                "Authorization": _basic_auth(config),
                "Content-Type": "application/x-www-form-urlencoded",
            },
            data=form_encode(
                {
                    "grant_type": "refresh_token",
                    "refresh_token": config.secrets.ebay_refresh_token,
                }
            ),
            timeout=config.ebay.timeout_seconds,
        )
    except ProviderHttpError as exc:
        if exc.status in {400, 401, 403}:
            raise AuthenticationError(
                "eBay hat den Refresh-Token abgelehnt; neu autorisieren mit --login"
            ) from exc
        raise
    data = response.json()
    if "access_token" not in data:
        raise AuthenticationError("eBay-Token-Antwort enthält kein access_token")
    expires = datetime.now(timezone.utc) + timedelta(
        seconds=int(data.get("expires_in", 7200))
    )
    write_store(
        config,
        {"access_token": data["access_token"], "expires_at": expires.isoformat()},
    )
    return str(data["access_token"])


def authorization_url(config: AppConfig, state: str | None = None) -> str:
    if not config.secrets.ebay_runame:
        raise AuthenticationError(
            "EBAY_RUNAME fehlt; der RuName aus dem Developer Portal wird als "
            "redirect_uri benötigt"
        )
    if not config.secrets.ebay_client_id:
        raise AuthenticationError("EBAY_CLIENT_ID fehlt")
    base = AUTH_BASE["sandbox" if config.ebay.environment == "sandbox" else "production"]
    query = urllib.parse.urlencode(
        {
            "client_id": config.secrets.ebay_client_id,
            "response_type": "code",
            "redirect_uri": config.secrets.ebay_runame,
            "scope": SCOPE,
            "state": state or secrets.token_urlsafe(16),
        }
    )
    return f"{base}?{query}"


def exchange_code(config: AppConfig, code: str) -> str:
    url = TOKEN_BASE["sandbox" if config.ebay.environment == "sandbox" else "production"]
    body = form_encode(
        {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": config.secrets.ebay_runame,
        }
    )
    try:
        response = request(
            "POST",
            url,
            headers={
                "Authorization": _basic_auth(config),
                "Content-Type": "application/x-www-form-urlencoded",
            },
            data=body,
            timeout=config.ebay.timeout_seconds,
        )
    except ProviderHttpError as exc:
        if exc.status in {400, 401, 403}:
            raise AuthenticationError(
                "eBay hat den Autorisierungscode abgelehnt; der Code ist abgelaufen "
                "oder gehört zu einem anderen RuName"
            ) from exc
        raise
    data = response.json()
    token = str(data.get("refresh_token") or "")
    if not token:
        raise AuthenticationError("Antwort enthält keinen refresh_token")
    _remember(config, data)
    return token


def _remember(config: AppConfig, data: dict[str, Any]) -> None:
    values: dict[str, Any] = {"refresh_token": data["refresh_token"]}
    if "access_token" in data:
        expires = datetime.now(timezone.utc) + timedelta(
            seconds=int(data.get("expires_in", 7200))
        )
        values["access_token"] = data["access_token"]
        values["expires_at"] = expires.isoformat()
    write_store(config, values)


def status(config: AppConfig) -> dict[str, Any]:
    """Report whether a refresh token exists and whether eBay accepts it."""
    if not config.secrets.ebay_client_id or not config.secrets.ebay_client_secret:
        return {"state": "missing_credentials"}
    if not config.secrets.ebay_refresh_token:
        return {"state": "missing"}
    try:
        refresh_access_token(config)
    except AuthenticationError as exc:
        return {"state": "invalid", "detail": str(exc)}
    except TransientProviderError as exc:
        return {"state": "unverified", "detail": str(exc)}
    return {"state": "ok"}


def _loopback_certificate(directory: Path) -> tuple[Path, Path] | None:
    """Return a self-signed certificate for 127.0.0.1, creating it once."""
    cert = directory / "loopback-cert.pem"
    key = directory / "loopback-key.pem"
    if cert.is_file() and key.is_file():
        return cert, key
    openssl = shutil.which("openssl")
    if not openssl:
        return None
    try:
        directory.mkdir(parents=True, exist_ok=True)
    except OSError:
        return None
    command = [
        openssl,
        "req",
        "-x509",
        "-newkey",
        "rsa:2048",
        "-nodes",
        "-days",
        "3650",
        "-keyout",
        str(key),
        "-out",
        str(cert),
        "-subj",
        "/CN=127.0.0.1",
        "-addext",
        "subjectAltName=IP:127.0.0.1",
    ]
    try:
        subprocess.run(command, check=True, capture_output=True, timeout=120)
    except (OSError, subprocess.SubprocessError):
        return None
    try:
        os.chmod(key, 0o600)
    except OSError:
        pass
    if not (cert.is_file() and key.is_file()):
        return None
    return cert, key


class _CallbackHandler(BaseHTTPRequestHandler):
    result: dict[str, str] = {}

    def do_GET(self) -> None:  # noqa: N802 - http.server API
        parsed = urllib.parse.urlsplit(self.path)
        params = urllib.parse.parse_qs(parsed.query)
        body = (
            "<html><body><h1>eBay-Autorisierung</h1>"
            "<p>Du kannst dieses Fenster schließen und zum Terminal zurückkehren.</p>"
            "</body></html>"
        )
        self.send_response(200 if "code" in params else 400)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(body.encode("utf-8"))
        for key in ("code", "state", "error", "error_description"):
            if key in params:
                self.result[key] = params[key][0]

    def log_message(self, *args: Any) -> None:  # silence request logging
        return


def run_authorization(
    config: AppConfig,
    *,
    port: int = DEFAULT_PORT,
    timeout: int = DEFAULT_TIMEOUT,
    open_browser: bool = True,
    tls: bool = True,
    echo: Callable[[str], None] = print,
) -> dict[str, Any]:
    """Run the authorization-code flow against a loopback callback."""
    state = secrets.token_urlsafe(16)
    url = authorization_url(config, state)
    callback = f"{'https' if tls else 'http'}://127.0.0.1:{port}/callback"
    _CallbackHandler.result = {}
    try:
        server = HTTPServer(("127.0.0.1", port), _CallbackHandler)
    except OSError as exc:
        raise AuthenticationError(
            f"Port {port} ist belegt; der RuName muss auf {callback} zeigen"
        ) from exc
    if tls:
        cert = _loopback_certificate(token_store_path(config).parent)
        if cert is None:
            server.server_close()
            raise AuthenticationError(
                "Für https://127.0.0.1 wird ein selbstsigniertes Zertifikat "
                "benötigt; openssl fehlt. Nutze --login-http und einen RuName "
                "auf " + f"http://127.0.0.1:{port}/callback"
            )
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(certfile=str(cert[0]), keyfile=str(cert[1]))
        server.socket = context.wrap_socket(server.socket, server_side=True)
    server.timeout = 1
    echo("Autorisierung erforderlich.")
    echo(f"RuName-Rücksprung muss auf {callback} zeigen.")
    echo("Öffne diese URL im Browser und melde dich mit dem Verkäuferkonto an:")
    echo(url)
    if tls:
        echo(
            "Zeigt der Browser eine Zertifikatswarnung, einmal 'Erweitert' und "
            "'Trotzdem fortfahren' wählen."
        )
    if open_browser:
        webbrowser.open(url)
    deadline = time.monotonic() + timeout
    try:
        while time.monotonic() < deadline and not _CallbackHandler.result:
            try:
                server.handle_request()
            except ssl.SSLError:
                continue
    finally:
        server.server_close()
    result = _CallbackHandler.result
    if not result:
        raise AuthenticationError(
            "Kein Rücksprung erhalten. Prüfe, ob der RuName auf "
            f"{callback} zeigt, oder übergib die Rücksprung-URL mit --code"
        )
    if "error" in result:
        raise AuthenticationError(
            f"eBay-Zustimmung abgelehnt: {result['error']}"
            + (f" ({result['error_description']})" if result.get("error_description") else "")
        )
    if result.get("state") != state:
        raise AuthenticationError("state-Parameter passt nicht zur Anfrage")
    if "code" not in result:
        raise AuthenticationError("Rücksprung enthält keinen code")
    token = exchange_code(config, result["code"])
    return {
        "authorized": True,
        "state": "ok",
        "token_store": str(token_store_path(config)),
        "refresh_token": _mask(token),
    }


def extract_code(value: str) -> str:
    text = value.strip()
    if not text:
        raise AuthenticationError("Kein Code übergeben")
    if "?" in text or "=" in text:
        parsed = urllib.parse.urlsplit(text)
        params = urllib.parse.parse_qs(parsed.query)
        if not params and "=" in text:
            params = urllib.parse.parse_qs(text)
        if "error" in params:
            raise AuthenticationError(f"eBay-Zustimmung abgelehnt: {params['error'][0]}")
        if "code" not in params:
            raise AuthenticationError("In der URL fehlt der Parameter code")
        return params["code"][0]
    return urllib.parse.unquote(text)


def _mask(value: str) -> str:
    return f"{value[:4]}…{value[-4:]}" if len(value) > 8 else "…"
