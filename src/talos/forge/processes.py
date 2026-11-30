"""Probe and signal process groups. The only module that calls ``os.killpg``.

Standard library only. Signalling is for the supervisor, and only while it has not
collected the group leader: after that the id may be reused.
"""

import contextlib
import os
import time
from enum import StrEnum

_POLL_SECONDS = 0.01


class GroupState(StrEnum):
    GONE = "gone"
    PRESENT = "present"
    UNKNOWN = "unknown"


def _refuse_dangerous(pgid: int) -> None:
    # 0 means the caller's own group and 1 belongs to the operating system.
    if pgid <= 1 or pgid == os.getpgrp():
        raise ValueError("refusing to act on this process group")


def probe_group(pgid: int) -> GroupState:
    """Only ``GONE`` is evidence that no process remains in the group."""
    _refuse_dangerous(pgid)
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return GroupState.GONE
    except OSError:
        return GroupState.UNKNOWN
    return GroupState.PRESENT


def signal_group(pgid: int, signum: int) -> None:
    """Failures are ignored: only ``probe_group`` decides whether the group is gone."""
    _refuse_dangerous(pgid)
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(pgid, signum)


def wait_until_gone(pgid: int, timeout_seconds: float) -> bool:
    deadline = time.monotonic() + timeout_seconds
    while probe_group(pgid) is not GroupState.GONE:
        if time.monotonic() >= deadline:
            return False
        time.sleep(_POLL_SECONDS)
    return True
