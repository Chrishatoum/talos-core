"""Command line entry point: ``check-config``, and ``runs`` for held runs."""

import argparse
import os
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path

from talos.config import Installation, load_installation
from talos.errors import LedgerError, TalosError
from talos.forge.ledger import RunLedger, RunRecord
from talos.forge.processes import probe_group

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
    args = parser.parse_args(argv)

    path = args.path or (os.environ if env is None else env).get("TALOS_CONFIG")
    if not path:
        print("error: pass a config path or set TALOS_CONFIG", file=sys.stderr)
        return 1
    try:
        installation = load_installation(Path(path), package_dir=package_dir)
        if args.command == "runs":
            return _runs(installation, args.action, getattr(args, "run_id", ""))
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
