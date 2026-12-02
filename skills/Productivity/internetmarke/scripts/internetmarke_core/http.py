"""Small stdlib HTTP client with bounded retries and no secret logging."""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any

from .errors import ProviderError, TransientError

RETRY_STATUSES = (429, 500, 502, 503, 504)


@dataclass(frozen=True)
class Response:
    status: int
    headers: dict[str, str]
    body: bytes
    url: str

    def json(self) -> Any:
        try:
            return json.loads(self.body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ProviderError(
                self.status,
                f"Antwort von {urllib.parse.urlsplit(self.url).path} ist kein gültiges JSON",
                body=self.body.decode("utf-8", errors="replace"),
            ) from exc

    @property
    def text(self) -> str:
        return self.body.decode("utf-8", errors="replace")


def request(
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    data: bytes | None = None,
    timeout: float = 30,
    retries: int = 3,
) -> Response:
    last_error: Exception | None = None
    for attempt in range(retries + 1):
        req = urllib.request.Request(url, data=data, method=method)
        for key, value in (headers or {}).items():
            req.add_header(key, value)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as response:
                body = response.read()
                return Response(
                    status=int(response.status),
                    headers={key.lower(): value for key, value in response.headers.items()},
                    body=body,
                    url=url,
                )
        except urllib.error.HTTPError as exc:
            body = exc.read() if exc.fp is not None else b""
            text = body.decode("utf-8", errors="replace")
            if exc.code in RETRY_STATUSES and attempt < retries:
                time.sleep(min(2**attempt, 8))
                continue
            raise ProviderError(
                exc.code,
                f"HTTP {exc.code} bei {urllib.parse.urlsplit(url).path}",
                body=text,
            ) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last_error = exc
            if attempt < retries:
                time.sleep(min(2**attempt, 8))
                continue
    raise TransientError(f"Netzwerkfehler bei {urllib.parse.urlsplit(url).path}: {last_error}")


def form_encode(fields: dict[str, str]) -> bytes:
    return urllib.parse.urlencode(fields).encode("utf-8")


def json_bytes(payload: Any) -> bytes:
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def download_pdf(url: str, *, timeout: float = 30, retries: int = 2) -> bytes:
    response = request("GET", url, timeout=timeout, retries=retries)
    if not response.body.startswith(b"%PDF"):
        raise ProviderError(
            response.status,
            "Der Internetmarke-Link lieferte kein PDF",
            body=response.body[:400].decode("utf-8", errors="replace"),
        )
    return response.body
