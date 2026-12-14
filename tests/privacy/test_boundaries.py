"""Source checks that keep the delivery route narrow.

They catch mistakes in review. They do not stop trusted code from doing anything.
"""

import ast
import sys
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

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
    # The dispatcher runs providers; the gate workspace runs the system git (D-053, owner
    # decision 5) with a fixed argument list and no shell; `talos serve` runs the scheduler,
    # the outbox sender and its own event loop (D-059).
    assert callers == {
        SRC / "forge" / "dispatcher.py",
        SRC / "gate" / "workspace.py",
        SRC / "serve.py",
    }


def test_vault_cannot_deliver() -> None:
    assert not hasattr(gateway, "ContextGateway")
    assert not hasattr(gateway, "Recipient")


# Process boundaries. Each rule returns the names of offending files, and each is also run
# against a deliberate violation so that a rule that stops matching is noticed.

Sources = list[tuple[str, ast.Module]]
STANDARD_LIBRARY_ONLY = {
    "supervisor.py",
    "launcher.py",
    "protocol.py",
    "processes.py",
    "watch.py",
}
OWN_MODULES = {
    "talos.errors",
    "talos.forge.processes",
    "talos.forge.protocol",
    "talos.forge.watch",
}


def imports(tree: ast.Module) -> Iterator[str]:
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            yield from (alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            yield node.module


def names(tree: ast.Module) -> Iterator[str]:
    """Every attribute, bare name and imported name used in a module."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute):
            yield node.attr
        elif isinstance(node, ast.Name):
            yield node.id
        elif isinstance(node, ast.ImportFrom):
            yield from (alias.name for alias in node.names)


def using(sources: Sources, wanted: Callable[[str], bool], allowed: set[str]) -> set[str]:
    return {name for name, tree in sources if name not in allowed and any(map(wanted, names(tree)))}


def subprocess_importers(sources: Sources) -> set[str]:
    allowed = {"supervisor.py", "executor.py", "workspace.py"}  # workspace.py: Git (D-053)
    return {n for n, t in sources if n not in allowed and "subprocess" in imports(t)}


def sqlite_importers(sources: Sources) -> set[str]:
    return {n for n, t in sources if n != "database.py" and "sqlite3" in imports(t)}


PROCESS_STARTERS = {"fork", "forkpty", "popen", "posix_spawn", "posix_spawnp", "system"}


def program_replacers(sources: Sources) -> set[str]:
    def starts(name: str) -> bool:
        return name in PROCESS_STARTERS or name.startswith(
            ("execl", "execv", "spawnl", "spawnv", "create_subprocess")
        )

    # Only the launcher may replace itself, and only with ``execve``.
    return using(sources, lambda n: starts(n) and n != "execve", set()) | using(
        sources, lambda n: n == "execve", {"launcher.py"}
    )


def group_signallers(sources: Sources) -> set[str]:
    return using(sources, lambda n: n == "killpg", {"processes.py"}) | using(
        sources, lambda n: n == "signal_group", {"processes.py", "supervisor.py"}
    )


def process_signallers(sources: Sources) -> set[str]:
    banned = {"kill", "pidfd_send_signal", "raise_signal", "send_signal", "terminate"}
    return using(sources, banned.__contains__, set())


def shell_users(sources: Sources) -> set[str]:
    return {
        name
        for name, tree in sources
        for node in ast.walk(tree)
        if isinstance(node, ast.keyword) and node.arg == "shell"
    }


def specification_declarers(sources: Sources) -> set[str]:
    return {
        name
        for name, tree in sources
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and getattr(node.func, "attr", getattr(node.func, "id", "")) == "CommandSpec"
    }


def third_party_in_standalone(sources: Sources) -> set[str]:
    return {
        name
        for name, tree in sources
        if name in STANDARD_LIBRARY_ONLY
        for module in imports(tree)
        if module not in OWN_MODULES and module.split(".")[0] not in sys.stdlib_module_names
    }


Rule = Callable[[Sources], set[str]]
VIOLATIONS: list[tuple[Rule, str, str]] = [
    (subprocess_importers, "ledger.py", "import subprocess"),
    (sqlite_importers, "records.py", "import sqlite3"),
    (sqlite_importers, "ledger.py", "from sqlite3 import connect"),
    (program_replacers, "ledger.py", "import os\nos.execv('/x', [])"),
    (program_replacers, "executor.py", "import os\nos.execve('/x', [], {})"),
    (program_replacers, "supervisor.py", "import os\nos.fork()"),
    (program_replacers, "executor.py", "asyncio.create_subprocess_exec('x')"),
    (program_replacers, "ledger.py", "import os\nos.system('x')"),
    (group_signallers, "executor.py", "import os\nos.killpg(5, 9)"),
    (group_signallers, "executor.py", "from talos.forge.processes import signal_group"),
    (process_signallers, "executor.py", "process.kill()"),
    (process_signallers, "executor.py", "process.terminate()"),
    (process_signallers, "supervisor.py", "import os\nos.kill(5, 9)"),
    (shell_users, "executor.py", "subprocess.Popen('x', shell=True)"),
    (specification_declarers, "service.py", "CommandSpec(destination_id='a')"),
    (third_party_in_standalone, "launcher.py", "import pydantic"),
    (third_party_in_standalone, "supervisor.py", "from talos.forge.ledger import RunLedger"),
]
RULES: list[Rule] = list(dict.fromkeys(rule for rule, _, _ in VIOLATIONS))


@pytest.mark.parametrize("rule", RULES, ids=lambda rule: rule.__name__)
def test_application_respects_process_boundaries(rule: Rule) -> None:
    sources = [(path.name, tree) for path, tree in trees(SRC)]
    assert rule(sources) == set()


@pytest.mark.parametrize(
    ("rule", "name", "source"),
    VIOLATIONS,
    ids=[f"{rule.__name__}-{name}-{i}" for i, (rule, name, _) in enumerate(VIOLATIONS)],
)
def test_boundary_rule_detects_a_violation(rule: Rule, name: str, source: str) -> None:
    assert rule([(name, ast.parse(source))]) == {name}


def test_sentinel_and_forge_do_not_import_memory() -> None:
    for package in ("sentinel", "forge"):
        for path, tree in trees(SRC / package):
            assert not any(
                m == "talos.memory" or m.startswith("talos.memory.") for m in imports(tree)
            ), path


# Phase 4: planning and scheduling stay above the delivery route, and nothing starts the
# scheduler (D-033).


def importers_of(sources: Sources, prefixes: tuple[str, ...]) -> set[str]:
    return {
        name
        for name, tree in sources
        if any(m == p or m.startswith(p + ".") for m in imports(tree) for p in prefixes)
    }


def scheduler_builders(sources: Sources) -> set[str]:
    return {
        name
        for name, tree in sources
        if name != "scheduler.py"
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and getattr(node.func, "attr", getattr(node.func, "id", "")) == "Scheduler"
    }


def package(name: str) -> Sources:
    return [(path.name, tree) for path, tree in trees(SRC / name)]


def test_atlas_imports_neither_memory_nor_nexus() -> None:
    assert importers_of(package("atlas"), ("talos.memory", "talos.nexus")) == set()


@pytest.mark.parametrize("name", ["forge", "sentinel"])
def test_delivery_route_imports_neither_atlas_nor_nexus(name: str) -> None:
    assert importers_of(package(name), ("talos.atlas", "talos.nexus")) == set()


def test_only_talos_serve_starts_a_scheduler() -> None:
    """D-033 held until Phase 7; D-059 makes `talos serve` the single place that builds one."""
    builders = {path for path, tree in trees(SRC) if scheduler_builders([(path.name, tree)])}
    assert builders == {SRC / "serve.py"}


@pytest.mark.parametrize(
    ("rule", "source"),
    [
        (lambda s: importers_of(s, ("talos.nexus",)), "from talos.nexus.router import route"),
        (lambda s: importers_of(s, ("talos.memory",)), "import talos.memory.records"),
        (scheduler_builders, "Scheduler(dispatcher, store)"),
        (scheduler_builders, "from talos.nexus import scheduler\nscheduler.Scheduler()"),
    ],
)
def test_phase_4_rules_detect_a_violation(rule: Rule, source: str) -> None:
    assert rule([("service.py", ast.parse(source))]) == {"service.py"}


# Phase 5: council is pure review logic. It sees models and errors only, and nothing on the
# delivery route depends on it.


def council_violations(sources: Sources) -> set[str]:
    allowed = ("talos.models", "talos.errors", "talos.council")
    return {
        name
        for name, tree in sources
        for m in imports(tree)
        if m.startswith("talos") and not any(m == a or m.startswith(a + ".") for a in allowed)
    }


def test_council_imports_only_models_errors_and_itself() -> None:
    assert council_violations(package("council")) == set()


@pytest.mark.parametrize("name", ["forge", "sentinel"])
def test_delivery_route_does_not_import_council(name: str) -> None:
    assert importers_of(package(name), ("talos.council",)) == set()


@pytest.mark.parametrize("name", ["sentinel", "forge", "council"])
def test_gate_is_not_imported_by_delivery_or_review(name: str) -> None:
    assert importers_of(package(name), ("talos.gate",)) == set()


def test_memory_does_not_import_gate() -> None:
    assert importers_of(package("memory"), ("talos.gate",)) == set()


@pytest.mark.parametrize(
    "source", ["from talos.memory.records import Records", "import talos.nexus.router"]
)
def test_council_rule_detects_a_violation(source: str) -> None:
    assert council_violations([("levels.py", ast.parse(source))]) == {"levels.py"}


def test_only_the_bot_api_transport_imports_telegram() -> None:
    """Phase 7: python-telegram-bot is an HTTP client behind one adapter (D-063)."""
    sources = [(path.name, tree) for path, tree in trees(SRC)]
    assert importers_of(sources, ("telegram",)) == {"botapi.py"}


def test_the_test_guard_still_refuses_network_sockets() -> None:
    import socket

    import pytest

    for family in (socket.AF_INET, socket.AF_INET6):
        connection = socket.socket(family, socket.SOCK_STREAM)
        try:
            with pytest.raises(RuntimeError, match="network access is disabled"):
                connection.connect(("127.0.0.1", 9) if family == socket.AF_INET else ("::1", 9))
        finally:
            connection.close()
