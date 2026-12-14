"""The private local control socket and the owner commands it carries (D-059).

``talos serve`` listens on ``<state>/runtime/control.sock``: a Unix domain socket, never a
network listener, in a 0700 directory, with mode 0600, accepting only peers with this
process's user id. A connection carries one JSON request of a fixed type with validated
fields and gets one JSON response. The same ``owner_command`` runs these commands directly on
the database when TALOS is stopped, so both paths print the same thing.
"""

import asyncio
import contextlib
import json
import os
import re
import socket
import stat
import struct
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol

from talos.errors import ConflictError, StateError, TalosError
from talos.gate.requests import DEFAULT_GRANT_HOURS, MAX_GRANT_HOURS
from talos.gate.service import GateService
from talos.memory.scheduling import CancelOutcome, SchedulingStore
from talos.memory.verification import VerificationStore
from talos.nexus.review import retry_task
from talos.nexus.scheduler import Scheduler, Wake
from talos.state_guard import require_active_state

SOCKET_NAME = "control.sock"
MAX_REQUEST = 8 * 1024
MAX_RESPONSE = 4 * 1024 * 1024
MAX_SOCKET_PATH = 100
_ID = re.compile(r"^[0-9a-f]{32}$")
_CODE = re.compile(r"^[0-9a-f]{12}$")
_FIELDS: dict[str, frozenset[str]] = {
    "draft_show": frozenset({"task", "version"}),
    "draft_confirm": frozenset({"request"}),
    "draft_diff": frozenset({"task", "from", "to"}),
    "draft_approve": frozenset({"request", "code", "override"}),
    "draft_reject": frozenset({"request", "code"}),
    "disclosure_show": frozenset({"task", "grant_hours"}),
    "disclosure_approve": frozenset({"request", "code"}),
    "disclosure_reject": frozenset({"request", "code"}),
    "review_inbox": frozenset(),
    "draft_card": frozenset({"task"}),
    "review_cards": frozenset(),
    "sharing_card": frozenset({"task", "grant_hours"}),
    "task_cancel": frozenset({"task"}),
    "task_retry": frozenset({"task"}),
    "task_abandon": frozenset({"task"}),
}


class OwnerActions(Protocol):
    """Task decisions, and the wake-ups a running scheduler needs after a decision."""

    def cancel(self, task_id: str) -> CancelOutcome: ...

    def retry(self, task_id: str) -> None: ...

    def abandon(self, task_id: str) -> CancelOutcome: ...

    def granted(self) -> None: ...

    def decided(self) -> None: ...


class StoppedActions:
    """TALOS is stopped: decisions go straight to the database."""

    def __init__(self, store: SchedulingStore, verification: VerificationStore) -> None:
        self._store = store
        self._verification = verification

    def cancel(self, task_id: str) -> CancelOutcome:
        return self._store.request_cancel(task_id)

    def retry(self, task_id: str) -> None:
        retry_task(self._store, self._verification, task_id)

    def abandon(self, task_id: str) -> CancelOutcome:
        return self._store.abandon(task_id)

    def granted(self) -> None:
        return None

    def decided(self) -> None:
        return None


class RunningActions(StoppedActions):
    """TALOS runs: also stop workers and wake the scheduler."""

    def __init__(
        self, store: SchedulingStore, verification: VerificationStore, scheduler: Scheduler
    ) -> None:
        super().__init__(store, verification)
        self._scheduler = scheduler

    def cancel(self, task_id: str) -> CancelOutcome:
        outcome = super().cancel(task_id)
        self._scheduler.stop_workers(outcome.cancelled + outcome.cancelling)
        return outcome

    def retry(self, task_id: str) -> None:
        self._scheduler.retry(task_id)

    def abandon(self, task_id: str) -> CancelOutcome:
        outcome = super().abandon(task_id)
        self._scheduler.stop_workers(outcome.cancelled + outcome.cancelling)
        return outcome

    def granted(self) -> None:
        self._scheduler.wake(Wake.GRANTS)

    def decided(self) -> None:
        self._scheduler.wake_owner()


# -- requests ----------------------------------------------------------------------------------


def _version(value: object) -> int | None:
    if value is None:
        return None
    if type(value) is not int or not 1 <= value <= 10_000:
        raise ConflictError("a version is a number from 1")
    return value


def validate(request: object) -> dict[str, Any]:
    """A request of a known type whose fields are exactly the expected, well-formed ones."""
    if not isinstance(request, dict) or not isinstance(request.get("type"), str):
        raise ConflictError("unknown request")
    kind = request["type"]
    expected = _FIELDS.get(kind)
    if expected is None:
        raise ConflictError("unknown request")
    fields = {key: value for key, value in request.items() if key != "type"}
    if not set(fields) <= expected:
        raise ConflictError("the request has unexpected fields")
    for key in ("task", "request"):
        if key in expected and (
            not isinstance(fields.get(key), str) or not _ID.fullmatch(fields[key])
        ):
            raise ConflictError(f"the {key} id must be 32 lowercase hex characters")
    if "code" in expected and (
        not isinstance(fields.get("code"), str) or not _CODE.fullmatch(fields["code"])
    ):
        raise ConflictError("the confirmation code must be 12 hex characters")
    for key in ("version", "from", "to"):
        if key in expected:
            fields[key] = _version(fields.get(key))
    if "override" in expected:
        override = fields.get("override", False)
        if type(override) is not bool:
            raise ConflictError("override is true or false")
        fields["override"] = override
    if "grant_hours" in expected:
        hours = fields.get("grant_hours", DEFAULT_GRANT_HOURS)
        if type(hours) is not int or not 1 <= hours <= MAX_GRANT_HOURS:
            raise ConflictError("grant hours must be from 1 to 720")
        fields["grant_hours"] = hours
    return {"type": kind, **fields}


# -- the commands ------------------------------------------------------------------------------


def owner_command(
    gate: GateService, actions: OwnerActions, request: dict[str, Any]
) -> dict[str, Any]:
    """Run one validated request. Returns ``text`` to print and, for a show that presented a
    draft, the ``request_id`` to confirm once the text is written out."""
    kind = request["type"]
    if kind == "draft_show":
        text, request_id = gate.present(request["task"], request.get("version"))
        return {"text": text, "request_id": request_id}
    if kind == "draft_confirm":
        gate.confirm_presented(request["request"])
        return {"text": ""}
    if kind == "draft_diff":
        return {"text": gate.diff(request["task"], request.get("from"), request.get("to"))}
    if kind == "draft_approve":
        status = gate.approve(
            request["request"], request["code"], override_review=request["override"]
        )
        actions.decided()
        return {"text": f"approved {request['request']}: {status}"}
    if kind == "draft_reject":
        gate.reject(request["request"], request["code"])
        return {"text": f"rejected {request['request']}: the draft keeps waiting for your decision"}
    if kind == "disclosure_show":
        return {"text": gate.show_disclosure(request["task"], request["grant_hours"])}
    if kind == "disclosure_approve":
        issued = gate.approve_disclosure(request["request"], request["code"])
        actions.granted()
        lines = [f"approved {request['request']}: issued {len(issued)} grants"]
        lines += [f"grant {grant_id}" for grant_id in issued]
        return {"text": "\n".join(lines)}
    if kind == "disclosure_reject":
        gate.reject_disclosure(request["request"], request["code"])
        return {"text": f"rejected {request['request']}: the task keeps waiting"}
    if kind == "draft_card":
        text, request_id, code, override = gate.draft_card(request["task"])
        return {"text": text, "request_id": request_id, "code": code, "override": override}
    if kind == "review_cards":
        return {
            "entries": [
                {"task": e.task_id, "kind": e.kind, "status": e.status} for e in gate.inbox()
            ]
        }
    if kind == "sharing_card":
        text, request_id, code = gate.present_disclosure(request["task"], request["grant_hours"])
        return {"text": text, "request_id": request_id, "code": code}
    if kind == "review_inbox":
        return {"text": _inbox(gate)}
    if kind == "task_retry":
        actions.retry(request["task"])
        return {"text": f"retried {request['task']}"}
    outcome = (
        actions.abandon(request["task"])
        if kind == "task_abandon"
        else actions.cancel(request["task"])
    )
    lines = [f"abandoned {request['task']}"] if kind == "task_abandon" else []
    lines += [f"cancelled {task_id}" for task_id in outcome.cancelled]
    lines += [f"cancel requested {task_id} (it was running)" for task_id in outcome.cancelling]
    return {"text": "\n".join(lines)}


def _inbox(gate: GateService) -> str:
    lines = []
    for entry in gate.inbox():
        request = (
            ""
            if entry.request_id is None or entry.expires_at is None
            else f"  request {entry.request_id} until"
            f" {entry.expires_at.astimezone().strftime('%Y-%m-%d %H:%M %Z')}"
        )
        lines.append(
            f"{entry.kind}  goal {entry.goal_id}  task {entry.task_id}  {entry.status}{request}"
        )
    return "\n".join(lines) if lines else "nothing waits for you"


# -- the socket --------------------------------------------------------------------------------


def socket_path(state_root: Path) -> Path:
    return state_root / "runtime" / SOCKET_NAME


def peer_uid(connection: socket.socket) -> int | None:
    """The connecting process's user id, from the kernel. ``None`` if it cannot be read."""
    try:
        if sys.platform == "darwin":
            raw = connection.getsockopt(0, socket.LOCAL_PEERCRED, struct.calcsize("IIh16I"))
            return int(struct.unpack_from("II", raw)[1])
        raw = connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("iII"))
        return int(struct.unpack("iII", raw)[1])
    except (OSError, AttributeError, struct.error):
        return None


Handler = Callable[[dict[str, Any]], dict[str, Any]]


class ControlServer:
    def __init__(self, state_root: Path, handle: Handler) -> None:
        self._root = state_root
        self._path = socket_path(state_root)
        self._handle = handle
        self._server: asyncio.base_events.Server | None = None

    async def start(self) -> None:
        require_active_state(self._root)
        if len(os.fsencode(self._path)) > MAX_SOCKET_PATH:
            raise StateError("the state path is too long for the control socket")
        directory = self._path.parent
        info = directory.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise StateError("the runtime directory must be private")
        # The state locks are held, so a socket left here belongs to a stopped TALOS.
        with contextlib.suppress(FileNotFoundError):
            if stat.S_ISSOCK(self._path.lstat().st_mode):
                self._path.unlink()
        old = os.umask(0o177)
        try:
            self._server = await asyncio.start_unix_server(self._serve, path=str(self._path))
        finally:
            os.umask(old)
        self._path.chmod(0o600)

    async def close(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None
        with contextlib.suppress(FileNotFoundError):
            self._path.unlink()

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            connection = writer.get_extra_info("socket")
            if connection is None or peer_uid(connection) != os.getuid():
                return
            try:
                line = await asyncio.wait_for(reader.readline(), 5)
            except (TimeoutError, ValueError):
                return
            response = self._respond(line)
            writer.write(json.dumps(response).encode() + b"\n")
            await writer.drain()
        except (ConnectionError, OSError):
            return
        finally:
            writer.close()
            with contextlib.suppress(ConnectionError, OSError):
                await writer.wait_closed()

    def _respond(self, line: bytes) -> dict[str, Any]:
        if not line or len(line) > MAX_REQUEST:
            return {"ok": False, "error": "the request is empty or too large"}
        try:
            require_active_state(self._root)
            request = validate(json.loads(line))
            return {"ok": True, **self._handle(request)}
        except (ValueError, TypeError):
            return {"ok": False, "error": "the request is not valid JSON"}
        except TalosError as error:
            return {"ok": False, "error": str(error)}


def request(
    state_root: Path, payload: dict[str, Any], timeout: float = 30.0
) -> dict[str, Any] | None:
    """Send one request to the running service. ``None`` when no service listens."""
    require_active_state(state_root)
    path = socket_path(state_root)
    if len(os.fsencode(path)) > MAX_SOCKET_PATH:
        return None
    connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        connection.settimeout(timeout)
        try:
            connection.connect(str(path))
        except (FileNotFoundError, ConnectionRefusedError):
            return None
        connection.sendall(json.dumps(payload).encode() + b"\n")
        chunks: list[bytes] = []
        size = 0
        while chunk := connection.recv(65536):
            chunks.append(chunk)
            size += len(chunk)
            if size > MAX_RESPONSE:
                raise StateError("the service's answer is too large")
    except OSError:
        raise StateError("the running TALOS service could not be reached") from None
    finally:
        connection.close()
    try:
        response = json.loads(b"".join(chunks))
    except ValueError:
        raise StateError("the running TALOS service gave no valid answer") from None
    if not isinstance(response, dict):
        raise StateError("the running TALOS service gave no valid answer")
    return response
