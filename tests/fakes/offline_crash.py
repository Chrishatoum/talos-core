"""Leave committed synthetic WAL state behind without orderly database closure."""

import os
import sys
from pathlib import Path

from talos.memory.recovery import open_memory
from tests.memory_world import make_goal

if __name__ == "__main__":
    memory = open_memory(Path(sys.argv[1]))
    memory.records.create_goal(make_goal(), b"synthetic goal committed only in WAL")
    os._exit(0)
