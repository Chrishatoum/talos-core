"""Command line entry point: ``check-config``, ``runs``, ``state`` and ``grants``."""

import argparse
import os
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path

from talos.config import Installation, load_installation
from talos.errors import LedgerError, TalosError
from talos.forge.ledger import RunLedger, RunRecord
from talos.forge.processes import probe_group
from talos.memory.content import ContentStore
from talos.memory.database import Database
from talos.memory.recovery import damaged_content, open_memory
from talos.memory.retention import purge
from talos.sentinel.authorizer import utc_now

_PACKAGE_DIR = Path(__file__).resolve().parent


def main(
    argv: Sequence[str] | None = None,
    *,
    env: Mapping[str, str] | None = None,
    package_dir: Path = _PACKAGE_DIR,
) -> int:
    parser = argparse.ArgumentParser(prog="python -m talos", description="TALOS")
    commands = parser.add_subparsers(dest="command", required=True)
    check = commands.add_parser("check-config", help="validate configuration and storage roots")
    check.add_argument("path", nargs="?", help="config file (default: $TALOS_CONFIG)")
    runs = commands.add_parser("runs", help="held runs; stop TALOS first")
    actions = runs.add_subparsers(dest="action", required=True)
    listing = actions.add_parser("list", help="show held runs and their process groups")
    release = actions.add_parser("release", help="release a run whose process groups are gone")
    release.add_argument("run_id")
    for action in (listing, release):
        action.add_argument("--config", dest="path", help="config file (default: $TALOS_CONFIG)")
    state = commands.add_parser("state", help="durable state; stop TALOS first")
    state_actions = state.add_subparsers(dest="action", required=True)
    for name, text in (
        ("check", "check integrity and schema; changes nothing"),
        ("list", "unfinished and interrupted work, ids only"),
        ("purge", "remove expired content and history"),
    ):
        state_actions.add_parser(name, help=text).add_argument(
            "--config", dest="path", help="config file (default: $TALOS_CONFIG)"
        )
    grants = commands.add_parser("grants", help="disclosure grants; stop TALOS first")
    grants.add_subparsers(dest="action", required=True).add_parser(
        "revoke-all", help="revoke every usable grant"
    ).add_argument("--config", dest="path", help="config file (default: $TALOS_CONFIG)")
    args = parser.parse_args(argv)

    path = args.path or (os.environ if env is None else env).get("TALOS_CONFIG")
    if not path:
        print("error: pass a config path or set TALOS_CONFIG", file=sys.stderr)
        return 1
    try:
        installation = load_installation(Path(path), package_dir=package_dir)
        if args.command == "runs":
            return _runs(installation, args.action, getattr(args, "run_id", ""))
        if args.command == "state":
            return _state(installation, args.action)
        if args.command == "grants":
            return _revoke_all(installation)
    except TalosError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    print("configuration OK (layout check only; this is not process isolation)")
    return 0


def _runs(installation: Installation, action: str, run_id: str) -> int:
    ledger = RunLedger.open(installation.roots.state)
    try:
        if action == "release":
            ledger.release(run_id)
            print(f"released {run_id}: every recorded process group is gone")
            return 0
        for record in ledger.records():
            print(_describe(record))
        if ledger.unreadable:
            raise LedgerError("some run records could not be read, so every destination is held")
        if not ledger.records():
            print("no held runs")
        return 0
    finally:
        ledger.close()


def _state(installation: Installation, action: str) -> int:
    root = installation.roots.state
    if action == "check":
        database = Database.open(root, migrate=False)
        try:
            damaged = damaged_content(database, ContentStore(root / "memory" / "content"))
            problems = database.problems()
            print(f"schema version {database.version}")
            print(f"pending migrations {database.pending}")
            print("problems " + ("; ".join(problems) if problems else "none"))
            for digest in damaged:
                print(f"damaged {digest}")
            return 1 if problems or damaged else 0
        finally:
            database.close()
    memory = open_memory(root)
    try:
        if action == "list":
            work = memory.records.unfinished()
            for item in work:
                print(f"task {item.task_id}  goal {item.goal_id}  {item.state.value}")
            if not work:
                print("no unfinished work")
            return 0
        report = purge(memory.database, memory.content, utc_now())
        print(f"content files removed {report.content_removed}")
        print(f"goals removed {report.goals_removed}")
        return 0
    finally:
        memory.close()


def _revoke_all(installation: Installation) -> int:
    memory = open_memory(installation.roots.state)
    try:
        print(f"revoked {memory.grants.revoke_all()}")
        return 0
    finally:
        memory.close()


def _describe(record: RunRecord) -> str:
    lines = [
        f"{record.run_id}  destination {record.destination_id}  {record.phase.value}  "
        f"created {record.created_at.isoformat()}"
    ]
    groups = (("supervisor", record.supervisor_pid), ("program", record.worker_pgid))
    for name, pgid in groups:
        if pgid is None:
            lines.append(f"  {name}: not recorded")
            continue
        try:
            state = probe_group(pgid).value
        except ValueError:
            state = "unknown"
        lines.append(f"  {name} {pgid}: {state}")
    return "\n".join(lines)


if __name__ == "__main__":
    raise SystemExit(main())
