"""Startup settings for the Delibero process."""

from __future__ import annotations

from pathlib import Path

import pytest
from delibero.config import (
    DEFAULT_POLL_INTERVAL_SECONDS,
    DEFAULT_TOPIC_INPUT_CHAR_BUDGET,
    DEFAULT_TOPIC_QUIET_SECONDS,
    ConfigurationError,
    Settings,
    process_environment,
)


def test_settings_read_only_the_delibero_database_url() -> None:
    settings = Settings.from_environment(_environment())

    assert settings.database_url == "postgresql://delibero:secret@db/delibero"
    assert settings.embedding_model_id == "text-model"
    assert settings.prompt_version == "prompt-1"
    assert settings.tenant_id == "tenant-1"
    assert settings.bus_url == "pgmq://ceho"
    assert settings.qdrant_url == "http://qdrant:6333"
    assert settings.llm_model_id == "openrouter/anthropic/claude-3.5-sonnet"
    assert settings.poll_interval_seconds == DEFAULT_POLL_INTERVAL_SECONDS
    assert settings.topic_quiet_seconds == DEFAULT_TOPIC_QUIET_SECONDS
    assert settings.topic_input_char_budget == DEFAULT_TOPIC_INPUT_CHAR_BUDGET
    assert not hasattr(settings, "producer_database_url")
    assert not hasattr(settings, "sparse_encoder_id")
    assert not hasattr(settings, "openrouter_api_key")
    assert set(Settings.__dataclass_fields__) == {
        "database_url",
        "embedding_model_id",
        "prompt_version",
        "tenant_id",
        "bus_url",
        "qdrant_url",
        "llm_model_id",
        "poll_interval_seconds",
        "topic_quiet_seconds",
        "topic_input_char_budget",
    }


@pytest.mark.parametrize("value", ["", "   ", "\n"])
def test_missing_database_url_names_the_setting(value: str) -> None:
    with pytest.raises(ConfigurationError, match="DELIBERO_DATABASE_URL must be configured"):
        Settings.from_environment({"DELIBERO_DATABASE_URL": value})


def test_qdrant_url_must_be_absolute_http() -> None:
    with pytest.raises(
        ConfigurationError,
        match="DELIBERO_QDRANT_URL must be an absolute http URL",
    ):
        Settings.from_environment(_environment(DELIBERO_QDRANT_URL="qdrant:6333"))


def test_qdrant_url_accepts_https() -> None:
    settings = Settings.from_environment(
        _environment(DELIBERO_QDRANT_URL="https://qdrant.example/")
    )

    assert settings.qdrant_url == "https://qdrant.example"


def test_qdrant_url_drops_a_trailing_slash() -> None:
    settings = Settings.from_environment(_environment(DELIBERO_QDRANT_URL="http://qdrant:6333/"))

    assert settings.qdrant_url == "http://qdrant:6333"


def test_sqlalchemy_postgresql_url_is_accepted() -> None:
    settings = Settings.from_environment(
        _environment(DELIBERO_DATABASE_URL="postgresql+psycopg://delibero:secret@db/delibero")
    )

    assert settings.database_url.startswith("postgresql+psycopg://")


def test_database_url_must_be_a_postgresql_uri() -> None:
    with pytest.raises(
        ConfigurationError,
        match="DELIBERO_DATABASE_URL must be an absolute postgresql URI",
    ):
        Settings.from_environment(_environment(DELIBERO_DATABASE_URL="localhost/delibero"))


@pytest.mark.parametrize(
    ("name", "message"),
    [
        ("DELIBERO_EMBEDDING_MODEL_ID", "DELIBERO_EMBEDDING_MODEL_ID must be configured"),
        ("DELIBERO_PROMPT_VERSION", "DELIBERO_PROMPT_VERSION must be configured"),
        ("DELIBERO_TENANT_ID", "DELIBERO_TENANT_ID must be configured"),
        ("DELIBERO_BUS_URL", "DELIBERO_BUS_URL must be configured"),
        ("DELIBERO_QDRANT_URL", "DELIBERO_QDRANT_URL must be configured"),
        ("DELIBERO_LLM_MODEL", "DELIBERO_LLM_MODEL must be configured"),
    ],
)
@pytest.mark.parametrize("value", ["", "   "])
def test_missing_model_setting_names_the_setting(name: str, message: str, value: str) -> None:
    with pytest.raises(ConfigurationError, match=f"^{message}$"):
        Settings.from_environment(_environment(**{name: value}))


@pytest.mark.parametrize("value", ["0", "-1", "abc", "nan", "inf"])
def test_invalid_poll_interval_names_the_setting(value: str) -> None:
    with pytest.raises(
        ConfigurationError,
        match="DELIBERO_POLL_INTERVAL_SECONDS must be a positive number",
    ):
        Settings.from_environment(_environment(DELIBERO_POLL_INTERVAL_SECONDS=value))


def test_poll_interval_defaults_when_unset() -> None:
    settings = Settings.from_environment(_environment())
    assert settings.poll_interval_seconds == DEFAULT_POLL_INTERVAL_SECONDS


@pytest.mark.parametrize("value", ["0", "-1", "abc", "nan", "inf"])
def test_invalid_topic_quiet_seconds_names_the_setting(value: str) -> None:
    with pytest.raises(
        ConfigurationError,
        match="DELIBERO_TOPIC_QUIET_SECONDS must be a positive number",
    ):
        Settings.from_environment(_environment(DELIBERO_TOPIC_QUIET_SECONDS=value))


def test_topic_quiet_seconds_defaults_to_60() -> None:
    settings = Settings.from_environment(_environment())
    assert settings.topic_quiet_seconds == 60


@pytest.mark.parametrize("value", ["0", "-1", "abc", "1.5"])
def test_invalid_topic_char_budget_names_the_setting(value: str) -> None:
    with pytest.raises(
        ConfigurationError,
        match="DELIBERO_TOPIC_INPUT_CHAR_BUDGET must be a positive number",
    ):
        Settings.from_environment(_environment(DELIBERO_TOPIC_INPUT_CHAR_BUDGET=value))


def test_topic_char_budget_defaults_to_100000() -> None:
    settings = Settings.from_environment(_environment())
    assert settings.topic_input_char_budget == DEFAULT_TOPIC_INPUT_CHAR_BUDGET


def test_dotenv_is_loaded_from_config_only() -> None:
    package = Path(__file__).resolve().parents[2] / "delibero" / "src" / "delibero"
    found: list[str] = []
    for path in sorted(package.rglob("*.py")):
        for lineno, line in enumerate(path.read_text().splitlines(), start=1):
            if "load_dotenv(" in line:
                found.append(f"{path.relative_to(package.parents[2])}:{lineno}")
    assert len(found) == 1
    assert found[0].startswith("delibero/src/delibero/config.py:")


def test_missing_mapping_loads_dotenv_once(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = 0

    def load() -> bool:
        nonlocal calls
        calls += 1
        return True

    monkeypatch.setattr("delibero.config.load_dotenv", load)
    monkeypatch.delenv("DELIBERO_DATABASE_URL", raising=False)

    with pytest.raises(ConfigurationError, match="DELIBERO_DATABASE_URL must be configured"):
        Settings.from_environment()

    assert calls == 1


def test_explicit_process_environment_does_not_load_dotenv(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail() -> bool:
        raise AssertionError("explicit mapping loaded .env")

    monkeypatch.setattr("delibero.config.load_dotenv", fail)
    mapping = {"DELIBERO_DATABASE_URL": "postgresql://delibero:secret@db/delibero"}

    assert process_environment(mapping) is mapping


def test_explicit_mapping_does_not_load_dotenv(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail() -> bool:
        raise AssertionError("explicit mapping loaded .env")

    monkeypatch.setattr("delibero.config.load_dotenv", fail)

    with pytest.raises(ConfigurationError, match="DELIBERO_DATABASE_URL must be configured"):
        Settings.from_environment({})


def _environment(**overrides: str) -> dict[str, str]:
    values = {
        "DELIBERO_DATABASE_URL": "postgresql://delibero:secret@db/delibero",
        "DATABASE_URL": "postgresql://ceho:ceho@db/ceho",
        "DELIBERO_EMBEDDING_MODEL_ID": "text-model",
        "DELIBERO_PROMPT_VERSION": "prompt-1",
        "DELIBERO_TENANT_ID": "tenant-1",
        "DELIBERO_BUS_URL": "pgmq://ceho",
        "DELIBERO_QDRANT_URL": "http://qdrant:6333",
        "DELIBERO_LLM_MODEL": "openrouter/anthropic/claude-3.5-sonnet",
    }
    values.update(overrides)
    return values
