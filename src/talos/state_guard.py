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
