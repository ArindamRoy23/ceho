"""Delibero's own logger: one level, one stderr JSON line, no hot-path import."""

from __future__ import annotations

import json
import logging
import re

import pytest
from delibero.logging import (
    INVALID_LOG_LEVEL,
    LoggingConfigurationError,
    configure,
    get_logger,
    reset_logging,
)

_TS = r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$"


def _lines(err: str) -> list[dict[str, object]]:
    parsed: list[dict[str, object]] = []
    for line in err.splitlines():
        if line.strip():
            parsed.append(json.loads(line))
    return parsed


def _line(err: str, msg: str) -> dict[str, object]:
    matches = [line for line in _lines(err) if line.get("msg") == msg]
    assert matches, err
    return matches[-1]


class _Unrendered:
    def __repr__(self) -> str:
        raise AssertionError("silenced log formatted a field")


def test_default_level_is_info(capsys: pytest.CaptureFixture[str]) -> None:
    configure({})
    get_logger("delibero.demo").debug("hidden detail", detail=_Unrendered())
    get_logger("delibero.demo").info("process started")

    line = _line(capsys.readouterr().err, "process started")
    assert line["level"] == "INFO"
    assert line["logger"] == "delibero.demo"
    assert list(line)[:4] == ["ts", "level", "logger", "msg"]
    assert isinstance(line["ts"], str)
    assert re.fullmatch(_TS, line["ts"])


def test_configure_uses_the_argument_not_the_process_environment(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("LOG_LEVEL", "DEBUG")
    monkeypatch.setenv("CEHO_LOG_LEVEL", "DEBUG")
    configure({})
    get_logger("delibero.demo").debug("hidden detail", detail=_Unrendered())

    assert capsys.readouterr().err == ""


def test_omitted_mapping_reads_the_process_level(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("LOG_LEVEL", "DEBUG")
    configure()
    get_logger("delibero.demo").debug("frame accepted", source_id="mic")

    line = _line(capsys.readouterr().err, "frame accepted")
    assert line["level"] == "DEBUG"
    assert line["source_id"] == "mic"


def test_configure_does_not_load_dotenv(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail() -> bool:
        raise AssertionError("configure loaded .env")

    monkeypatch.setattr("delibero.config.load_dotenv", fail)
    configure({})


@pytest.mark.parametrize("level", ["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"])
def test_configured_level_emits_that_call(
    level: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure({"LOG_LEVEL": f" {level} "})
    getattr(get_logger("delibero.demo"), level.lower())("level marker")

    line = _line(capsys.readouterr().err, "level marker")
    assert line["level"] == level


@pytest.mark.parametrize("value", ["", " ", "debug", "TRACE", "verbose"])
def test_unknown_log_level_fails_clearly(
    value: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    reset_logging()
    with pytest.raises(LoggingConfigurationError, match=f"^{INVALID_LOG_LEVEL}$"):
        configure({"LOG_LEVEL": value})
    get_logger("delibero.demo").info("should stay quiet")

    assert capsys.readouterr().err == INVALID_LOG_LEVEL + "\n"


def test_json_line_sorts_fields_and_puts_exc_last(capsys: pytest.CaptureFixture[str]) -> None:
    configure({})
    try:
        raise RuntimeError("bus down")
    except RuntimeError:
        get_logger("delibero.pipeline.worker").exception(
            "step failed",
            bus_msg_id=7,
            event_id="evt-1",
        )

    line = _line(capsys.readouterr().err, "step failed")
    assert list(line) == ["ts", "level", "logger", "msg", "bus_msg_id", "event_id", "exc"]
    assert line["level"] == "ERROR"
    assert line["logger"] == "delibero.pipeline.worker"
    assert line["bus_msg_id"] == 7
    exc = line["exc"]
    assert isinstance(exc, dict)
    assert exc["type"] == "RuntimeError"
    assert exc["msg"] == "bus down"
    assert "RuntimeError" in str(exc["trace"])


def test_child_logger_propagates_to_delibero(capsys: pytest.CaptureFixture[str]) -> None:
    configure({})
    logging.getLogger("delibero.main").info("process ready")

    line = _line(capsys.readouterr().err, "process ready")
    assert line["logger"] == "delibero.main"
    assert line["level"] == "INFO"


def test_library_loggers_use_the_same_line(capsys: pytest.CaptureFixture[str]) -> None:
    configure({})
    logging.getLogger("sqlalchemy.engine").info("sql ready")
    logging.getLogger("LiteLLM").info("embed ready")

    err = capsys.readouterr().err
    for msg in ("sql ready", "embed ready"):
        line = _line(err, msg)
        assert list(line)[:4] == ["ts", "level", "logger", "msg"]
        assert line["level"] == "INFO"
        assert isinstance(line["ts"], str)
        assert re.fullmatch(_TS, line["ts"])
    assert _line(err, "sql ready")["logger"] == "sqlalchemy.engine"
    assert _line(err, "embed ready")["logger"] == "LiteLLM"


def test_hot_configure_does_not_format_delibero_logs(capsys: pytest.CaptureFixture[str]) -> None:
    from ceho.logging import configure as configure_hot

    reset_logging()
    configure_hot({"CEHO_LOG_LEVEL": "INFO"})
    logging.getLogger("delibero.cold").info("cold line")

    assert "cold line" not in capsys.readouterr().err


def test_reset_logging_removes_the_handler(capsys: pytest.CaptureFixture[str]) -> None:
    configure({})
    reset_logging()
    get_logger("delibero.demo").info("after reset")

    assert capsys.readouterr().err == ""
