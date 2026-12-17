"""Settings for the Delibero process.

The process reads ``DELIBERO_DATABASE_URL``, the embedding model id, the
prompt version, the LLM model id, the tenant id, and the bus URL. ``LOG_LEVEL``
is read by ``delibero.logging``. This module has no setting that selects the
producer's database, a sparse encoder, or object storage.
"""

from __future__ import annotations

import math
import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from urllib.parse import urlparse

from dotenv import load_dotenv

DEFAULT_POLL_INTERVAL_SECONDS = 1.0
DEFAULT_TOPIC_QUIET_SECONDS = 60.0
DEFAULT_TOPIC_INPUT_CHAR_BUDGET = 100_000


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
    topic_quiet_seconds: float = DEFAULT_TOPIC_QUIET_SECONDS
    topic_input_char_budget: int = DEFAULT_TOPIC_INPUT_CHAR_BUDGET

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
            poll_interval_seconds=_positive_number(
                source,
                "DELIBERO_POLL_INTERVAL_SECONDS",
                DEFAULT_POLL_INTERVAL_SECONDS,
            ),
            topic_quiet_seconds=_positive_number(
                source,
                "DELIBERO_TOPIC_QUIET_SECONDS",
                DEFAULT_TOPIC_QUIET_SECONDS,
            ),
            topic_input_char_budget=_char_budget(source),
        )


def _required(environment: Mapping[str, str], name: str) -> str:
    value = environment.get(name, "").strip()
    if not value:
        raise ConfigurationError(f"{name} must be configured")
    return value


def _positive_number(environment: Mapping[str, str], name: str, default: float) -> float:
    raw = environment.get(name)
    if raw is None:
        return default
    stripped = raw.strip()
    if not stripped:
        raise ConfigurationError(f"{name} must be a positive number")
    try:
        parsed = float(stripped)
    except ValueError as error:
        raise ConfigurationError(f"{name} must be a positive number") from error
    if not math.isfinite(parsed) or parsed <= 0:
        raise ConfigurationError(f"{name} must be a positive number")
    return parsed


def _char_budget(environment: Mapping[str, str]) -> int:
    parsed = _positive_number(
        environment,
        "DELIBERO_TOPIC_INPUT_CHAR_BUDGET",
        float(DEFAULT_TOPIC_INPUT_CHAR_BUDGET),
    )
    if parsed != math.floor(parsed):
        raise ConfigurationError("DELIBERO_TOPIC_INPUT_CHAR_BUDGET must be a positive number")
    return int(parsed)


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
