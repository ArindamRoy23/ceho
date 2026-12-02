"""Settings for the Delibero process.

The process reads ``DELIBERO_DATABASE_URL``, the LiteLLM model ids, the
OpenRouter key, the prompt version, and ``LOG_LEVEL``. It has no setting
that selects the producer's database, a sparse encoder, or object storage.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from urllib.parse import urlparse

from dotenv import load_dotenv

LOG_LEVELS = frozenset({"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"})
INVALID_LOG_LEVEL = "LOG_LEVEL must be DEBUG, INFO, WARNING, ERROR, or CRITICAL"


class ConfigurationError(ValueError):
    """Raised when required Delibero configuration is absent or invalid."""


@dataclass(frozen=True)
class Settings:
    """The database and the model ids this process is configured with.

    Object storage credentials are not settings of the text path. The audio
    reader is supplied to the audio stage by the caller.
    """

    database_url: str
    embedding_model_id: str
    llm_model: str
    openrouter_api_key: str
    prompt_version: str

    @classmethod
    def from_environment(cls, environment: Mapping[str, str] | None = None) -> Settings:
        """Build settings from an explicit mapping or the process environment.

        An explicit mapping is used as given and does not load ``.env``.
        """
        if environment is None:
            load_dotenv()
            source: Mapping[str, str] = os.environ
        else:
            source = environment
        return cls(
            database_url=_database_url(source),
            embedding_model_id=_required(source, "DELIBERO_EMBEDDING_MODEL_ID"),
            llm_model=_llm_model(source),
            openrouter_api_key=_required(source, "OPENROUTER_API_KEY"),
            prompt_version=_required(source, "DELIBERO_PROMPT_VERSION"),
        )


def log_level(environment: Mapping[str, str]) -> str:
    """Return a standard level name, defaulting to INFO when unset."""
    name = environment.get("LOG_LEVEL", "INFO").strip()
    if name not in LOG_LEVELS:
        raise ConfigurationError(INVALID_LOG_LEVEL)
    return name


def _llm_model(environment: Mapping[str, str]) -> str:
    """The chat model. ``DELIBERO_LLM_MODEL`` wins over ``LLM_MODEL``."""
    named = environment.get("DELIBERO_LLM_MODEL", "").strip()
    if named:
        return named
    alias = environment.get("LLM_MODEL", "").strip()
    if alias:
        return alias
    raise ConfigurationError("DELIBERO_LLM_MODEL must be configured")


def _required(environment: Mapping[str, str], name: str) -> str:
    value = environment.get(name, "").strip()
    if not value:
        raise ConfigurationError(f"{name} must be configured")
    return value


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
