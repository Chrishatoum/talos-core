"""Fail-closed gates shared by every durable state opener.

These protect cooperative application paths, not against the administrator or
another process with the same uid. Quarantine also contains no runnable state.
"""

import os
from pathlib import Path

from talos.errors import StateError

MAINTENANCE = ".talos-maintenance"
QUARANTINE = ".talos-quarantine"


def require_active_state(root: Path) -> None:
    """Check before and after obtaining each existing exclusive state lock."""
    try:
        physical = Path(os.path.realpath(root))
        for parent in (root, *root.parents, physical, *physical.parents):
            for name in (MAINTENANCE, QUARANTINE):
                try:
                    (parent / name).lstat()
                except FileNotFoundError:
                    continue
                raise StateError("state is inhibited or quarantined")
    except OSError:
        raise StateError("state inhibition could not be checked") from None


def require_no_nested_mounts(root: Path) -> None:
    """Include Linux bind mounts which can have the same device as their parent."""
    import sys

    if sys.platform != "linux":
        return
    try:
        lines = Path("/proc/self/mountinfo").read_bytes().splitlines()
    except OSError:
        raise StateError("mount inventory is unavailable") from None
    if not lines:
        raise StateError("mount inventory is empty")
    for line in lines:
        fields = line.split()
        if len(fields) < 6:
            raise StateError("mount inventory is invalid")
        mount = os.fsdecode(fields[4])
        for escaped, decoded in ((r"\040", " "), (r"\011", "\t"), (r"\012", "\n"), (r"\134", "\\")):
            mount = mount.replace(escaped, decoded)
        point = Path(mount)
        if point != root and point.is_relative_to(root):
            raise StateError("state tree contains a mount")
