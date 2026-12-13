"""Synthetic foreground lifecycle harness. Does not start TALOS or a scheduler."""

import asyncio
import os
import signal
from pathlib import Path

from talos.errors import TalosError
from talos.forge.ledger import RunLedger
from talos.memory.database import Database
from talos.operations.parser import SafeParser
from talos.operations.paths import directory


async def rehearse(root: Path, stop: asyncio.Event) -> None:
    directory(root)
    database = Database.open(root, migrate=False)
    try:
        if database.pending:
            raise ValueError("maintenance required")
        ledger = RunLedger.open(root)
        try:
            print("rehearsal_ready", flush=True)
            await stop.wait()
            print("rehearsal_stopped", flush=True)
        finally:
            ledger.close()
    finally:
        database.close()


def main() -> int:
    parser = SafeParser(description=__doc__)
    parser.add_argument("state", type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    with asyncio.Runner() as runner:
        stop = asyncio.Event()
        loop = runner.get_loop()
        for number in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(number, stop.set)
        try:
            loop.run_until_complete(rehearse(args.state, stop))
        except (TalosError, OSError, ValueError):
            print("rehearsal_blocked", flush=True)
            return 78
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
