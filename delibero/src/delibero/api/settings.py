"""Settings for the Delibero Topics HTTP process."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from urllib.parse import urlparse

from delibero.config import (
    ConfigurationError,
    _database_url,
    _qdrant_url,
    _required,
    process_environment,
)

DEFAULT_API_HOST = "127.0.0.1"
DEFAULT_API_PORT = 8001


@dataclass(frozen=True)
class ApiSettings:
    """Database, Qdrant, tenant, and CEHO URL for the Topics listener."""

    database_url: str
    qdrant_url: str
    tenant_id: str
    ceho_url: str
    host: str = DEFAULT_API_HOST
    port: int = DEFAULT_API_PORT

    @classmethod
    def from_environment(cls, environment: Mapping[str, str] | None = None) -> ApiSettings:
        source = process_environment(environment)
        return cls(
            database_url=_database_url(source),
            qdrant_url=_qdrant_url(source),
            tenant_id=_required(source, "DELIBERO_TENANT_ID"),
            ceho_url=_http_url(source, "DELIBERO_CEHO_URL"),
            host=source.get("DELIBERO_API_HOST", DEFAULT_API_HOST).strip() or DEFAULT_API_HOST,
            port=_port(source),
        )


def _http_url(environment: Mapping[str, str], name: str) -> str:
    value = _required(environment, name)
    parsed = urlparse(value)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ConfigurationError(f"{name} must be an absolute http URL")
    return value.rstrip("/")


def _port(environment: Mapping[str, str]) -> int:
    raw = environment.get("DELIBERO_API_PORT")
    if raw is None or not raw.strip():
        return DEFAULT_API_PORT
    try:
        port = int(raw.strip())
    except ValueError as error:
        raise ConfigurationError("DELIBERO_API_PORT must be a positive integer") from error
    if port < 1:
        raise ConfigurationError("DELIBERO_API_PORT must be a positive integer")
    return port
