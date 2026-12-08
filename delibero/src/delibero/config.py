"""Settings for the Delibero process.

The process reads ``DELIBERO_DATABASE_URL``, the embedding model id, the
prompt version, the LLM model id, the tenant id, the bus URL, and
``LOG_LEVEL``. It has no setting that selects the producer's database, a
sparse encoder, or object storage.
"""

from __future__ import annotations

import math
import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from urllib.parse import urlparse

from dotenv import load_dotenv

LOG_LEVELS = frozenset({"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"})
INVALID_LOG_LEVEL = "LOG_LEVEL must be DEBUG, INFO, WARNING, ERROR, or CRITICAL"
DEFAULT_POLL_INTERVAL_SECONDS = 1.0


def process_environment(environment: Mapping[str, str] | None = None) -> Mapping[str, str]:
    """Return an explicit mapping, or the process environment after loading ``.env``.

    This is the only ``load_dotenv`` call in the package. An explicit mapping
    is used as given and does not load ``.env``. Names already set in the
    process stay in place.
    """
    if environment is not None:
        return environment
    load_dotenv()
    return os.environ


class ConfigurationError(ValueError):
    """Raised when required Delibero configuration is absent or invalid."""


@dataclass(frozen=True)
class Settings:
    """The database, tenant, bus, and model ids this process is configured with.

    Provider credentials (such as ``OPENROUTER_API_KEY``) are resolved directly
    by LiteLLM from the process environment for the configured model. Object
    storage credentials are not settings of the text path. The audio reader is
    supplied to the audio stage by the caller.
    """

    database_url: str
    embedding_model_id: str
    prompt_version: str
    tenant_id: str
    bus_url: str = field(repr=False)
    qdrant_url: str
    llm_model_id: str
    poll_interval_seconds: float = DEFAULT_POLL_INTERVAL_SECONDS

    @classmethod
    def from_environment(cls, environment: Mapping[str, str] | None = None) -> Settings:
        """Build settings from an explicit mapping or the process environment.

        An explicit mapping is used as given and does not load ``.env``.
        With no mapping, :func:`process_environment` loads ``.env`` once for
        this call.
        """
        source = process_environment(environment)
        return cls(
            database_url=_database_url(source),
            embedding_model_id=_required(source, "DELIBERO_EMBEDDING_MODEL_ID"),
            prompt_version=_required(source, "DELIBERO_PROMPT_VERSION"),
            tenant_id=_required(source, "DELIBERO_TENANT_ID"),
            bus_url=_required(source, "DELIBERO_BUS_URL"),
            qdrant_url=_qdrant_url(source),
            llm_model_id=_required(source, "DELIBERO_LLM_MODEL"),
            poll_interval_seconds=_poll_interval(source),
        )


def log_level(environment: Mapping[str, str]) -> str:
    """Return a standard level name, defaulting to INFO when unset."""
    name = environment.get("LOG_LEVEL", "INFO").strip()
    if name not in LOG_LEVELS:
        raise ConfigurationError(INVALID_LOG_LEVEL)
    return name


def _required(environment: Mapping[str, str], name: str) -> str:
    value = environment.get(name, "").strip()
    if not value:
        raise ConfigurationError(f"{name} must be configured")
    return value


def _poll_interval(environment: Mapping[str, str]) -> float:
    raw = environment.get("DELIBERO_POLL_INTERVAL_SECONDS")
    if raw is None:
        return DEFAULT_POLL_INTERVAL_SECONDS
    stripped = raw.strip()
    if not stripped:
        raise ConfigurationError("DELIBERO_POLL_INTERVAL_SECONDS must be a positive number")
    try:
        parsed = float(stripped)
    except ValueError as error:
        raise ConfigurationError(
            "DELIBERO_POLL_INTERVAL_SECONDS must be a positive number"
        ) from error
    if not math.isfinite(parsed) or parsed <= 0:
        raise ConfigurationError("DELIBERO_POLL_INTERVAL_SECONDS must be a positive number")
    return parsed


def _qdrant_url(environment: Mapping[str, str]) -> str:
    value = _required(environment, "DELIBERO_QDRANT_URL")
    parsed = urlparse(value)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ConfigurationError("DELIBERO_QDRANT_URL must be an absolute http URL")
    return value.rstrip("/")


def _database_url(environment: Mapping[str, str]) -> str:
    value = environment.get("DELIBERO_DATABASE_URL", "").strip()
    if not value:
        raise ConfigurationError("DELIBERO_DATABASE_URL must be configured")
    parsed = urlparse(value)
    scheme = parsed.scheme
    postgresql = scheme in {"postgres", "postgresql"} or scheme.startswith("postgresql+")
    if not postgresql or not parsed.netloc:
        raise ConfigurationError("DELIBERO_DATABASE_URL must be an absolute postgresql URI")
    return value
