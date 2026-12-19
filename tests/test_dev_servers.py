"""Contracts for the local development server launcher."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / ".devcontainer" / "dev-servers"


@pytest.fixture
def launcher(tmp_path: Path) -> tuple[Path, dict[str, str]]:
    root = tmp_path / "checkout"
    root.joinpath(".devcontainer").mkdir(parents=True)
    root.joinpath("frontend").mkdir()
    root.joinpath(".env").touch()
    script = root / ".devcontainer" / "dev-servers"
    if SCRIPT.exists():
        script.write_text(SCRIPT.read_text())
    else:
        script.write_text("")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    tmux = bin_dir / "tmux"
    tmux.write_text(
        "#!/usr/bin/python3\n"
        "import os, pathlib, sys\n"
        "state=pathlib.Path(os.environ['FAKE_TMUX_STATE'])\n"
        "with state.with_suffix('.log').open('a') as log: "
        "log.write(' '.join(sys.argv[1:])+'\\n')\n"
        "cmd=sys.argv[1]\n"
        "if cmd=='has-session': sys.exit(0 if state.exists() else 1)\n"
        "if cmd=='new-session': state.touch()\n"
        "if cmd=='kill-session': state.unlink(missing_ok=True)\n"
    )
    tmux.chmod(0o755)
    for name in ("uv", "npm"):
        executable = bin_dir / name
        executable.write_text("#!/bin/sh\nexit 0\n")
        executable.chmod(0o755)
    environment = dict(
        os.environ, PATH=f"{bin_dir}:/usr/bin:/bin", FAKE_TMUX_STATE=str(tmp_path / "state")
    )
    return script, environment


def _run(launcher: tuple[Path, dict[str, str]], *args: str) -> subprocess.CompletedProcess[str]:
    script, environment = launcher
    return subprocess.run(
        ["bash", str(script), *args], env=environment, text=True, capture_output=True, check=False
    )


def test_start_creates_three_named_windows(launcher: tuple[Path, dict[str, str]]) -> None:
    result = _run(launcher, "start")
    log = Path(launcher[1]["FAKE_TMUX_STATE"]).with_suffix(".log").read_text()
    assert result.returncode == 0
    assert "new-session" in log and "hot" in log
    assert "new-window" in log and "delibero" in log and "frontend" in log


def test_start_again_does_not_restart_existing_session(
    launcher: tuple[Path, dict[str, str]],
) -> None:
    Path(launcher[1]["FAKE_TMUX_STATE"]).touch()
    result = _run(launcher, "start")
    log = Path(launcher[1]["FAKE_TMUX_STATE"]).with_suffix(".log").read_text()
    assert result.returncode == 0
    assert "new-session" not in log and "kill-session" not in log


def test_restart_replaces_only_the_managed_session(launcher: tuple[Path, dict[str, str]]) -> None:
    Path(launcher[1]["FAKE_TMUX_STATE"]).touch()
    result = _run(launcher, "restart")
    log = Path(launcher[1]["FAKE_TMUX_STATE"]).with_suffix(".log").read_text()
    assert result.returncode == 0
    assert "kill-session -t =ceho-dev" in log and "new-session" in log


def test_stop_without_session_succeeds(launcher: tuple[Path, dict[str, str]]) -> None:
    assert _run(launcher, "stop").returncode == 0


def test_missing_environment_fails_clearly(launcher: tuple[Path, dict[str, str]]) -> None:
    launcher[0].parents[1].joinpath(".env").unlink()
    result = _run(launcher, "start")
    assert result.returncode != 0
    assert ".env" in result.stderr


def test_unknown_command_fails_with_usage(launcher: tuple[Path, dict[str, str]]) -> None:
    result = _run(launcher, "unknown")
    assert result.returncode != 0
    assert "usage" in result.stderr.lower()
