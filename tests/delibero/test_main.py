"""Process startup: logging first, Delibero's database only, no listen socket."""

from __future__ import annotations

import ast
import json
import threading
from pathlib import Path

import pytest
from delibero.logging import INVALID_LOG_LEVEL
from delibero.main import run

ROOT = Path(__file__).resolve().parents[2]
MAIN = ROOT / "delibero" / "src" / "delibero" / "main.py"
_READY = {
    "LOG_LEVEL": "INFO",
    "DELIBERO_DATABASE_URL": "postgresql://delibero:secret@db/delibero",
    "DELIBERO_EMBEDDING_MODEL_ID": "text-model",
    "DELIBERO_PROMPT_VERSION": "prompt-1",
    "DELIBERO_TENANT_ID": "tenant-1",
    "DELIBERO_BUS_URL": "pgmq://ceho",
    "DELIBERO_QDRANT_URL": "http://qdrant:6333",
    "DELIBERO_LLM_MODEL": "openrouter/anthropic/claude-3.5-sonnet",
}


def test_startup_loads_dotenv_once(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = 0

    def load() -> bool:
        nonlocal calls
        calls += 1
        return True

    for name in (
        "LOG_LEVEL",
        "DELIBERO_DATABASE_URL",
        "DELIBERO_EMBEDDING_MODEL_ID",
        "DELIBERO_PROMPT_VERSION",
        "DELIBERO_TENANT_ID",
        "DELIBERO_BUS_URL",
        "DELIBERO_QDRANT_URL",
        "DELIBERO_LLM_MODEL",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr("delibero.config.load_dotenv", load)
    monkeypatch.setattr("delibero.main.configure", lambda level: None)
    monkeypatch.setattr(
        "delibero.main.create_database_engine",
        lambda database_url: (_ for _ in ()).throw(AssertionError("engine opened")),
    )

    assert run() == 1
    assert calls == 1


def test_explicit_environment_does_not_load_dotenv(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail() -> bool:
        raise AssertionError("explicit environment loaded .env")

    monkeypatch.setattr("delibero.config.load_dotenv", fail)
    monkeypatch.setattr("delibero.main.configure", lambda level: None)
    monkeypatch.setattr("delibero.main.create_database_engine", lambda database_url: _Engine())
    monkeypatch.setattr("delibero.main.database_reachable", lambda engine: True)
    monkeypatch.setattr("delibero.main.reset_stale_claims", lambda connection: 0)
    monkeypatch.setattr("delibero.main.run_iteration", lambda *args, **kwargs: False)

    assert run(_READY, bus=_EmptyBus(), max_iterations=1) == 0


def test_valid_settings_configure_logging_before_opening_the_database(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    order: list[str] = []

    def configure(environment: object) -> None:
        order.append(f"configure:{environment}")

    def create_database_engine(database_url: str) -> _Engine:
        order.append(f"engine:{database_url}")
        return _Engine()

    def fake_iteration(*args: object, **kwargs: object) -> bool:
        order.append("iteration")
        return False

    monkeypatch.setattr("delibero.main.configure", configure)
    monkeypatch.setattr("delibero.main.create_database_engine", create_database_engine)
    monkeypatch.setattr("delibero.main.database_reachable", lambda engine: True)
    monkeypatch.setattr("delibero.main.reset_stale_claims", lambda connection: 0)
    monkeypatch.setattr("delibero.main.run_iteration", fake_iteration)

    assert run(_READY, bus=_EmptyBus(), max_iterations=1) == 0
    assert order == [
        f"configure:{_READY}",
        "engine:postgresql://delibero:secret@db/delibero",
        "iteration",
    ]


def test_startup_does_not_create_tables_or_listen(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    created = False

    def create_all(*args: object, **kwargs: object) -> None:
        nonlocal created
        created = True

    class Socket:
        def __init__(self, *args: object, **kwargs: object) -> None:
            raise AssertionError("startup opened a socket")

    monkeypatch.setattr("delibero.pipeline.models.Base.metadata.create_all", create_all)
    monkeypatch.setattr("socket.socket", Socket)
    monkeypatch.setattr("delibero.main.configure", lambda environment: None)
    monkeypatch.setattr("delibero.main.create_database_engine", lambda database_url: _Engine())
    monkeypatch.setattr("delibero.main.database_reachable", lambda engine: True)
    monkeypatch.setattr("delibero.main.reset_stale_claims", lambda connection: 0)
    monkeypatch.setattr("delibero.main.run_iteration", lambda *args, **kwargs: False)

    assert run(_READY, bus=_EmptyBus(), max_iterations=1) == 0
    assert created is False
    source = MAIN.read_text()
    tree = ast.parse(source)
    called = {
        node.func.attr
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
    }
    assert "create_all" not in called
    assert "listen" not in called
    assert "bind" not in called


def test_stop_during_ingest_skips_the_topic_poll(monkeypatch: pytest.MonkeyPatch) -> None:
    def iteration(*args: object, **kwargs: object) -> bool:
        stop_event = kwargs["stop_event"]
        assert isinstance(stop_event, threading.Event)
        stop_event.set()
        return False

    def poll(*args: object, **kwargs: object) -> None:
        raise AssertionError("topic poll started after stop")

    monkeypatch.setattr("delibero.main.configure", lambda environment: None)
    monkeypatch.setattr("delibero.main.create_database_engine", lambda database_url: _Engine())
    monkeypatch.setattr("delibero.main.database_reachable", lambda engine: True)
    monkeypatch.setattr("delibero.main.reset_stale_claims", lambda connection: 0)
    monkeypatch.setattr("delibero.main.run_iteration", iteration)
    monkeypatch.setattr("delibero.main.poll_tenant", poll)

    assert run(_READY, bus=_EmptyBus(), max_iterations=1) == 0


@pytest.mark.parametrize("value", ["", "   "])
def test_missing_database_url_exits_before_a_socket(
    value: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    class Socket:
        def __init__(self, *args: object, **kwargs: object) -> None:
            raise AssertionError("startup opened a socket")

    monkeypatch.setattr("socket.socket", Socket)
    monkeypatch.setattr(
        "delibero.main.create_database_engine",
        lambda database_url: (_ for _ in ()).throw(AssertionError("engine opened")),
    )

    assert run({"LOG_LEVEL": "INFO", "DELIBERO_DATABASE_URL": value}) == 1
    error = _line(capsys.readouterr().err, "process exiting")
    assert error["level"] == "CRITICAL"
    assert "DELIBERO_DATABASE_URL" in str(error["error"])


@pytest.mark.parametrize("value", ["debug", "TRACE", ""])
def test_unknown_log_level_exits_before_the_database(
    value: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def fail(*args: object, **kwargs: object) -> None:
        raise AssertionError("startup continued after a bad log level")

    monkeypatch.setattr("delibero.main.create_database_engine", fail)

    assert run({"LOG_LEVEL": value, "DELIBERO_DATABASE_URL": _READY["DELIBERO_DATABASE_URL"]}) == 1
    assert capsys.readouterr().err == INVALID_LOG_LEVEL + "\n"


def test_unreachable_database_exits_without_logging_the_password(
    capsys: pytest.CaptureFixture[str],
) -> None:
    code = run(
        {
            "LOG_LEVEL": "INFO",
            "DELIBERO_DATABASE_URL": "postgresql://delibero:super-secret@127.0.0.1:1/delibero",
            "DELIBERO_EMBEDDING_MODEL_ID": "text-model",
            "DELIBERO_PROMPT_VERSION": "prompt-1",
            "DELIBERO_TENANT_ID": "tenant-1",
            "DELIBERO_BUS_URL": "postgresql://bus:bus-secret@127.0.0.1:1/bus",
            "DELIBERO_QDRANT_URL": "http://qdrant:6333",
            "DELIBERO_LLM_MODEL": "openrouter/anthropic/claude-3.5-sonnet",
        }
    )

    assert code == 1
    err = capsys.readouterr().err
    assert "super-secret" not in err
    assert "bus-secret" not in err
    error = _line(err, "process exiting")
    assert error["level"] == "CRITICAL"
    assert error["error"] == "database unreachable"
    failed = _line(err, "database check failed")
    assert failed["level"] == "ERROR"
    assert "super-secret" not in str(failed["error"])


def test_ready_log_follows_a_successful_check(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr("delibero.main.create_database_engine", lambda database_url: _Engine())
    monkeypatch.setattr("delibero.main.database_reachable", lambda engine: True)
    monkeypatch.setattr("delibero.main.reset_stale_claims", lambda connection: 0)
    monkeypatch.setattr("delibero.main.run_iteration", lambda *args, **kwargs: False)

    stop = threading.Event()
    stop.set()
    assert run(_READY, bus=_EmptyBus(), stop_event=stop) == 0
    line = _line(capsys.readouterr().err, "process ready")
    assert line["level"] == "INFO"
    assert line["logger"] == "delibero.main"


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("DELIBERO_TENANT_ID", ""),
        ("DELIBERO_TENANT_ID", "   "),
        ("DELIBERO_BUS_URL", ""),
        ("DELIBERO_BUS_URL", "   "),
    ],
)
def test_missing_worker_setting_exits_before_loop(
    name: str,
    value: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    entered = False

    def fail_loop(*args: object, **kwargs: object) -> bool:
        nonlocal entered
        entered = True
        return False

    monkeypatch.setattr("delibero.main.run_iteration", fail_loop)
    env = dict(_READY)
    env[name] = value

    assert run(env) == 1
    assert entered is False
    error = _line(capsys.readouterr().err, "process exiting")
    assert error["level"] == "CRITICAL"
    assert name in str(error["error"])


class _EmptyBus:
    def read_one(self) -> None:
        return None

    def fetch(self, bus_msg_id: int) -> None:
        """No stored message exists in this double."""
        return None

    def mark_recorded(self, bus_msg_id: int) -> None:
        """No queue row exists in this double."""


class _Engine:
    def connect(self) -> _ConnCtx:
        return _ConnCtx()

    def dispose(self) -> None:
        """The startup path always disposes the engine it opened."""


class _ConnCtx:
    def __enter__(self) -> object:
        return object()

    def __exit__(self, *args: object) -> None:
        return None


def _line(err: str, msg: str) -> dict[str, object]:
    matches = [json.loads(line) for line in err.splitlines() if line.strip()]
    found = [line for line in matches if line.get("msg") == msg]
    assert found, err
    return found[-1]
