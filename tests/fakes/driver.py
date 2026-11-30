"""A TALOS process that runs one hanging fake program, so that a test can kill it."""

import asyncio
import sys
from pathlib import Path

from talos.forge.capacity import CapacityLimiter
from talos.forge.executor import Executor
from talos.forge.ledger import RunLedger
from tests.process_world import fake_spec


async def main(state: Path, pid_dir: Path) -> None:
    ledger = RunLedger.open(state)
    executor = Executor(ledger, CapacityLimiter(ledger))
    await executor.execute(fake_spec("hang", pid_dir), b"", 1024, lambda size: None)


if __name__ == "__main__":
    asyncio.run(main(Path(sys.argv[1]), Path(sys.argv[2])))
