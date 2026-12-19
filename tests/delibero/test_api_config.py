"""Settings for the Delibero Topics HTTP process."""

from __future__ import annotations

import pytest
from delibero.api.settings import ApiSettings
from delibero.config import ConfigurationError


def _environment(**overrides: str) -> dict[str, str]:
    values = {
        "DELIBERO_DATABASE_URL": "postgresql://delibero:secret@db/delibero",
        "DELIBERO_QDRANT_URL": "http://qdrant:6333",
        "DELIBERO_TENANT_ID": "1",
        "DELIBERO_CEHO_URL": "http://ceho:8000",
    }
    values.update(overrides)
    return values


def test_api_settings_default_host_and_port() -> None:
    settings = ApiSettings.from_environment(_environment())

    assert settings.host == "127.0.0.1"
    assert settings.port == 8001
    assert settings.ceho_url == "http://ceho:8000"


def test_missing_ceho_url_fails_clearly() -> None:
    environment = _environment()
    del environment["DELIBERO_CEHO_URL"]

    with pytest.raises(ConfigurationError, match="DELIBERO_CEHO_URL must be configured"):
        ApiSettings.from_environment(environment)


def test_invalid_ceho_url_fails_clearly() -> None:
    with pytest.raises(ConfigurationError, match="DELIBERO_CEHO_URL must be an absolute http URL"):
        ApiSettings.from_environment(_environment(DELIBERO_CEHO_URL="ceho:8000"))
