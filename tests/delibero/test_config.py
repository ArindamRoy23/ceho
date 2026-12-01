"""Startup settings for the Delibero process."""

from __future__ import annotations

import pytest
from delibero.config import INVALID_LOG_LEVEL, ConfigurationError, Settings, log_level


def test_settings_read_only_the_delibero_database_url() -> None:
    settings = Settings.from_environment(
        {
            "DELIBERO_DATABASE_URL": "postgresql://delibero:secret@db/delibero",
            "DATABASE_URL": "postgresql://ceho:ceho@db/ceho",
        }
    )

    assert settings.database_url == "postgresql://delibero:secret@db/delibero"
    assert not hasattr(settings, "producer_database_url")
    assert "database_url" in Settings.__dataclass_fields__
    assert len(Settings.__dataclass_fields__) == 1


@pytest.mark.parametrize("value", ["", "   ", "\n"])
def test_missing_database_url_names_the_setting(value: str) -> None:
    with pytest.raises(ConfigurationError, match="DELIBERO_DATABASE_URL must be configured"):
        Settings.from_environment({"DELIBERO_DATABASE_URL": value})


def test_sqlalchemy_postgresql_url_is_accepted() -> None:
    settings = Settings.from_environment(
        {"DELIBERO_DATABASE_URL": "postgresql+psycopg://delibero:secret@db/delibero"}
    )

    assert settings.database_url.startswith("postgresql+psycopg://")


def test_database_url_must_be_a_postgresql_uri() -> None:
    with pytest.raises(
        ConfigurationError,
        match="DELIBERO_DATABASE_URL must be an absolute postgresql URI",
    ):
        Settings.from_environment({"DELIBERO_DATABASE_URL": "localhost/delibero"})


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
