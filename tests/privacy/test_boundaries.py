"""Source checks that keep the delivery route narrow.

They catch mistakes in review. They do not stop trusted code from doing anything.
"""

import ast
from collections.abc import Iterator
from pathlib import Path

from talos.vault import gateway

SRC = Path(__file__).parents[2] / "src" / "talos"
BANNED_IN_FORGE = {"subprocess", "socket", "http", "urllib", "ssl", "multiprocessing"}


def trees(root: Path) -> Iterator[tuple[Path, ast.Module]]:
    paths = sorted(root.rglob("*.py"))
    assert paths, "the source check found nothing to inspect"
    for path in paths:
        yield path, ast.parse(path.read_text(encoding="utf-8"))


MAY_START_PROCESSES = {"executor.py", "supervisor.py"}


def test_forge_imports_no_process_or_network_module() -> None:
    seen: set[str] = set()
    for path, tree in trees(SRC / "forge"):
        imported: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported |= {alias.name.split(".")[0] for alias in node.names}
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".")[0])
        seen |= imported
        allowed = {"subprocess"} if path.name in MAY_START_PROCESSES else set()
        assert imported.isdisjoint(BANNED_IN_FORGE - allowed), path.name
    assert "talos" in seen


def test_forge_starts_no_subprocess() -> None:
    for _, tree in trees(SRC / "forge"):
        for node in ast.walk(tree):
            name = getattr(node, "attr", getattr(node, "id", ""))
            assert not str(name).startswith("create_subprocess")


def test_only_the_dispatcher_calls_run() -> None:
    callers = {
        path
        for path, tree in trees(SRC)
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "run"
    }
    assert callers == {SRC / "forge" / "dispatcher.py"}


def test_vault_cannot_deliver() -> None:
    assert not hasattr(gateway, "ContextGateway")
    assert not hasattr(gateway, "Recipient")
