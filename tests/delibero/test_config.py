"""Startup settings for the Delibero process."""

from __future__ import annotations

import pytest
from delibero.config import INVALID_LOG_LEVEL, ConfigurationError, Settings, log_level


def test_settings_read_only_the_delibero_database_url() -> None:
    settings = Settings.from_environment(_environment())

    assert settings.database_url == "postgresql://delibero:secret@db/delibero"
    assert settings.embedding_model_id == "text-model"
    assert settings.llm_model == "openrouter/test-model"
    assert settings.openrouter_api_key == "test-key"
    assert settings.prompt_version == "prompt-1"
    assert not hasattr(settings, "producer_database_url")
    assert not hasattr(settings, "sparse_encoder_id")
    assert set(Settings.__dataclass_fields__) == {
        "database_url",
        "embedding_model_id",
        "llm_model",
        "openrouter_api_key",
        "prompt_version",
    }


@pytest.mark.parametrize("value", ["", "   ", "\n"])
def test_missing_database_url_names_the_setting(value: str) -> None:
    with pytest.raises(ConfigurationError, match="DELIBERO_DATABASE_URL must be configured"):
        Settings.from_environment({"DELIBERO_DATABASE_URL": value})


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
        ("DELIBERO_LLM_MODEL", "DELIBERO_LLM_MODEL must be configured"),
        ("OPENROUTER_API_KEY", "OPENROUTER_API_KEY must be configured"),
        ("DELIBERO_PROMPT_VERSION", "DELIBERO_PROMPT_VERSION must be configured"),
    ],
)
@pytest.mark.parametrize("value", ["", "   "])
def test_missing_model_setting_names_the_setting(name: str, message: str, value: str) -> None:
    with pytest.raises(ConfigurationError, match=f"^{message}$"):
        Settings.from_environment(_environment(**{name: value}))


def test_llm_model_alias_is_used_when_the_delibero_name_is_absent() -> None:
    settings = Settings.from_environment(
        _environment(DELIBERO_LLM_MODEL="", LLM_MODEL="openrouter/alias")
    )

    assert settings.llm_model == "openrouter/alias"


def test_delibero_llm_model_wins_over_the_alias() -> None:
    settings = Settings.from_environment(
        _environment(DELIBERO_LLM_MODEL="openrouter/named", LLM_MODEL="openrouter/alias")
    )

    assert settings.llm_model == "openrouter/named"


def test_explicit_mapping_does_not_load_dotenv(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail() -> bool:
        raise AssertionError("explicit mapping loaded .env")

    monkeypatch.setattr("delibero.config.load_dotenv", fail)

    with pytest.raises(ConfigurationError, match="DELIBERO_DATABASE_URL must be configured"):
        Settings.from_environment({})


def test_log_level_defaults_to_info() -> None:
    assert log_level({}) == "INFO"


@pytest.mark.parametrize("value", ["debug", "TRACE", ""])
def test_unknown_log_level_names_the_allowed_set(value: str) -> None:
    with pytest.raises(ConfigurationError, match=f"^{INVALID_LOG_LEVEL}$"):
        log_level({"LOG_LEVEL": value})


def _environment(**overrides: str) -> dict[str, str]:
    values = {
        "DELIBERO_DATABASE_URL": "postgresql://delibero:secret@db/delibero",
        "DATABASE_URL": "postgresql://ceho:ceho@db/ceho",
        "DELIBERO_EMBEDDING_MODEL_ID": "text-model",
        "DELIBERO_LLM_MODEL": "openrouter/test-model",
        "OPENROUTER_API_KEY": "test-key",
        "DELIBERO_PROMPT_VERSION": "prompt-1",
    }
    values.update(overrides)
    return values
