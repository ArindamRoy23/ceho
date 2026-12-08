"""HTTP client for the local Qdrant service.

This module sends JSON and reports acknowledgement. Collection bodies live in
``delibero.utils.qdrant.store``. The URL is not logged. This module does not
embed text, open PostgreSQL, or import a point type.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from delibero.logging import get_logger
from delibero.utils.qdrant.store import StoreError

logger = get_logger(__name__)

_TIMEOUT_SECONDS = 10


@dataclass(frozen=True)
class QdrantHttpResponse:
    """One Qdrant HTTP result."""

    status_code: int
    acknowledged: bool
    detail: str
    body: Mapping[str, object] | None


class QdrantHttpTransport:
    """``urllib`` calls against ``DELIBERO_QDRANT_URL``. The URL is not logged."""

    def __init__(self, base_url: str, *, timeout_seconds: float = _TIMEOUT_SECONDS) -> None:
        self._base = base_url.rstrip("/")
        self._timeout = timeout_seconds

    def request(self, method: str, path: str, body: Mapping[str, object]) -> QdrantHttpResponse:
        """Send one JSON request. A transport failure raises ``StoreError``."""
        logger.debug("qdrant request", method=method, path=path)
        payload = json.dumps(body).encode()
        request = Request(
            self._base + path,
            data=payload,
            method=method,
            headers={"Content-Type": "application/json"},
        )
        try:
            with urlopen(request, timeout=self._timeout) as response:
                raw = response.read()
                status = int(response.status)
        except HTTPError as error:
            raw = error.read()
            status = int(error.code)
        except URLError as error:
            logger.error(
                "qdrant request failed",
                method=method,
                path=path,
                error=type(error).__name__,
            )
            raise StoreError("qdrant request failed") from error
        parsed = _json_object(raw)
        detail = _detail(parsed)
        acknowledged = status < 300 and _status_ok(parsed)
        if status >= 300 and "already exists" not in detail.lower():
            logger.error(
                "qdrant request rejected",
                method=method,
                path=path,
                status_code=status,
            )
        else:
            logger.debug(
                "qdrant request acknowledged",
                method=method,
                path=path,
                status_code=status,
            )
        return QdrantHttpResponse(
            status_code=status,
            acknowledged=acknowledged,
            detail=detail,
            body=parsed,
        )


def _json_object(raw: bytes) -> Mapping[str, object] | None:
    if not raw:
        return None
    try:
        parsed = json.loads(raw.decode())
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    if isinstance(parsed, Mapping):
        return parsed
    return None


def _status_ok(parsed: Mapping[str, object] | None) -> bool:
    if parsed is None:
        return True
    status = parsed.get("status")
    if status is None:
        return True
    return status == "ok"


def _detail(parsed: Mapping[str, object] | None) -> str:
    if parsed is None:
        return ""
    status = parsed.get("status")
    if isinstance(status, Mapping):
        error = status.get("error")
        if isinstance(error, str):
            return error
    result = parsed.get("result")
    if isinstance(result, str):
        return result
    return ""
