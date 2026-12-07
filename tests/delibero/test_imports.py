"""The Delibero package does not import the live session runtime."""

from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PACKAGE = ROOT / "delibero" / "src" / "delibero"
FORBIDDEN = ("ceho.hot", "ceho.models")


def test_package_source_does_not_import_hot_modules() -> None:
    offenders: list[str] = []
    for path in sorted(PACKAGE.rglob("*.py")):
        tree = ast.parse(path.read_text(), filename=str(path))
        for node in ast.walk(tree):
            module = _imported_module(node)
            if module is not None and _forbidden(module):
                line = getattr(node, "lineno", 0)
                offenders.append(f"{path.relative_to(ROOT)}:{line}:{module}")
    assert offenders == []


def test_utils_does_not_import_pipeline_main_or_config() -> None:
    forbidden = ("delibero.pipeline", "delibero.main", "delibero.config")
    offenders: list[str] = []
    for path in sorted((PACKAGE / "utils").rglob("*.py")):
        tree = ast.parse(path.read_text(), filename=str(path))
        for node in ast.walk(tree):
            module = _imported_module(node)
            if module is not None and any(
                module == name or module.startswith(name + ".") for name in forbidden
            ):
                line = getattr(node, "lineno", 0)
                offenders.append(f"{path.relative_to(ROOT)}:{line}:{module}")
    assert offenders == []


def test_worker_does_not_import_step_implementations() -> None:
    forbidden = (
        "delibero.pipeline.vectorize",
        "delibero.pipeline.memory",
        "delibero.pipeline.finalize",
    )
    path = PACKAGE / "pipeline" / "worker.py"
    tree = ast.parse(path.read_text(), filename=str(path))
    offenders: list[str] = []
    for node in ast.walk(tree):
        module = _imported_module(node)
        if module is not None and any(
            module == name or module.startswith(name + ".") for name in forbidden
        ):
            line = getattr(node, "lineno", 0)
            offenders.append(f"{path.relative_to(ROOT)}:{line}:{module}")
    assert offenders == []


def test_importing_the_package_does_not_load_hot() -> None:
    completed = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import delibero.main, sys\n"
                "names = [name for name in sys.modules if name == 'ceho.hot' "
                "or name.startswith('ceho.hot.') or name == 'ceho.models']\n"
                "print(names)\n"
                "raise SystemExit(0 if not names else 1)\n"
            ),
        ],
        check=False,
        capture_output=True,
        text=True,
        cwd=ROOT,
    )
    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.strip() == "[]"


def _imported_module(node: ast.AST) -> str | None:
    if isinstance(node, ast.Import):
        return node.names[0].name if node.names else None
    if isinstance(node, ast.ImportFrom) and node.module is not None:
        return node.module
    if isinstance(node, ast.Call):
        return _import_call(node)
    return None


def _import_call(node: ast.Call) -> str | None:
    func = node.func
    name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
    if name not in {"import_module", "__import__"} or not node.args:
        return None
    argument = node.args[0]
    if isinstance(argument, ast.Constant) and isinstance(argument.value, str):
        return argument.value
    return None


def _forbidden(module: str) -> bool:
    return any(module == name or module.startswith(name + ".") for name in FORBIDDEN)
