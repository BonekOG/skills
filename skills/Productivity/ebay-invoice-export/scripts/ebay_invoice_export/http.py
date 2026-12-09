"""Minimal stdlib HTTP helpers with bounded retries and no secret logging."""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any

from .errors import ProviderHttpError, TransientProviderError


@dataclass
class HttpResponse:
    status: int
    headers: dict[str, str]
    body: bytes

    def json(self) -> Any:
        return json.loads(self.body.decode("utf-8"))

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
    retry_statuses: tuple[int, ...] = (429, 500, 502, 503, 504),
) -> HttpResponse:
    last_error: Exception | None = None
    for attempt in range(retries + 1):
        req = urllib.request.Request(url, data=data, method=method)
        for key, value in (headers or {}).items():
            req.add_header(key, value)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as response:
                return HttpResponse(
                    status=int(response.status),
                    headers={key.lower(): value for key, value in response.headers.items()},
                    body=response.read(),
                )
        except urllib.error.HTTPError as exc:
            if exc.code in retry_statuses and attempt < retries:
                time.sleep(2**attempt)
                continue
            try:
                body = exc.read(16384).decode("utf-8", errors="replace")
            except Exception:  # noqa: BLE001 - the body is diagnostic only
                body = ""
            server_date = ""
            if exc.headers is not None:
                server_date = str(exc.headers.get("Date") or "")
            raise ProviderHttpError(
                f"HTTP {exc.code} bei {urllib.parse.urlsplit(url).path}",
                exc.code,
                body,
                server_date,
            ) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last_error = exc
            if attempt < retries:
                time.sleep(2**attempt)
                continue
    raise TransientProviderError(f"Netzwerkfehler: {last_error}") from last_error


def form_encode(fields: dict[str, str]) -> bytes:
    return urllib.parse.urlencode(fields).encode("utf-8")
