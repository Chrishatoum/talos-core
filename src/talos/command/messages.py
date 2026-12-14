"""Structured Telegram replies and their rendering (D-064).

A reply is stored as a template name from a closed set and JSON parameters holding ids,
closed values, counts and times. Text is rendered only when the reply is delivered, so no
message text is ever stored. Rendered text is plain, at most 4,096 characters, and never
holds draft content, goal text, corrections, criteria text, paths or grant ids.
"""

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from talos.errors import TalosError

MAX_MESSAGE_CHARS = 4096
LIST_LIMIT = 10
_SAFE = re.compile(r"^[\x20-\x7e·…]{0,200}$")
_MAX_ITEMS = 50


class Template(StrEnum):
    START = "start"
    HELP = "help"
    SUBMITTED = "submitted"
    REFUSED = "refused"
    STATUS = "status"
    TASKS = "tasks"
    HISTORY = "history"
    WORKERS = "workers"
    LIMITS = "limits"
    APPROVALS = "approvals"
    CANCELLED = "cancelled"
    PAUSED = "paused"
    RESUMED = "resumed"
    DECIDED = "decided"
    UNKNOWN = "unknown"
    ERROR = "error"
    EVENTS = "events"
    SUMMARY = "summary"
    RESTORED = "restored"


@dataclass(frozen=True)
class Rendered:
    text: str
    buttons: tuple[tuple[str, str], ...] = ()


# -- parameters ------------------------------------------------------------------------------


def _check(value: Any, depth: int = 0) -> None:
    if depth > 3:
        raise ValueError("parameters nest too deeply")
    if value is None or type(value) in (bool, int):
        return
    if type(value) is str:
        if not _SAFE.fullmatch(value):
            raise ValueError("a parameter is not a short plain value")
        return
    if type(value) is list:
        if len(value) > _MAX_ITEMS:
            raise ValueError("a parameter list is too long")
        for entry in value:
            _check(entry, depth + 1)
        return
    if type(value) is dict:
        for key, entry in value.items():
            if not re.fullmatch(r"[a-z_]{1,24}", key):
                raise ValueError("a parameter name is not allowed")
            _check(entry, depth + 1)
        return
    raise ValueError("a parameter has an unsupported type")


def encode(template: Template, params: dict[str, Any]) -> str:
    """Validate and serialize the parameters; rendering them must succeed."""
    _check(params)
    data = json.dumps(params, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    render(template.value, data)
    return data


# -- rendering ---------------------------------------------------------------------------------


def short(identifier: str) -> str:
    return identifier[:8]


def _when(value: str | None) -> str:
    if not value:
        return "unknown"
    moment = datetime.fromisoformat(value)
    return moment.astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC")


def _more(more: int) -> list[str]:
    return [f"… and {more} more"] if more else []


_LEVELS = {
    "none": "no review",
    "checks": "checks only",
    "independent": "independent review",
    "independent_and_owner": "independent review and your approval",
}

_REASONS = {
    "prefix": "Name a task by at least 8 characters of its id.",
    "no_task": "No single task has that id.",
    "cannot_cancel": "That task cannot be cancelled now.",
    "restricted": "Restricted and secret work cannot be submitted through Telegram.",
    "lower": "A message cannot lower the configured classification.",
    "empty": "The task text is empty. Use: /task <what to do>",
    "too_long": "The task text is longer than 4096 bytes.",
    "not_configured": "Task submission is not configured: set [telegram.submission] locally.",
    "not_presented": "Show the draft locally first (talos draft show), then decide here.",
    "needs_local": "This decision needs an override: decide it locally with talos draft approve.",
    "disclosure_local": "Disclosure approvals are local only: use talos disclosure show.",
    "expired": "The request expired. Show the draft locally again.",
    "closed": "The request is no longer open.",
    "code": "The confirmation code does not match.",
    "changed": "The draft changed since it was presented.",
    "not_waiting": "The draft is not waiting for your decision.",
    "no_request": "There is no such request.",
    "malformed": "That button is not recognised.",
    "usage_cancel": "Use: /cancel <task>",
    "refused": "That was refused.",
}

HELP_TEXT = "\n".join(
    [
        "Commands",
        "/task <text> - submit work (prefix confidential: to raise the label)",
        "/status - overall status",
        "/tasks - active and waiting tasks",
        "/workers - workers and what they run",
        "/limits - provider usage, when known",
        "/approvals - decisions waiting for you",
        "/cancel <task> - cancel a task (8+ characters of its id)",
        "/pause - stop starting new work",
        "/resume - start new work again",
        "/history - recently finished tasks",
        "/help - this list",
    ]
)


_MENU = (
    ("My tasks", "menu:tasks"),
    ("Review inbox", "menu:approvals"),
    ("Status", "menu:status"),
    ("History", "menu:history"),
    ("Workers", "menu:workers"),
    ("Usage", "menu:limits"),
)


def _start(p: dict[str, Any]) -> Rendered:
    return Rendered(
        "TALOS · Simulated workers\n\n"
        "Try /task Plan a practice exam\n"
        "Use sample text only. Open your private inbox to read drafts and review sharing.",
        _MENU,
    )


def _plain_status(status: str) -> str:
    if "awaiting_approval" in status:
        return "Sharing permission needed · open your private inbox"
    if "awaiting your approval" in status:
        return status + " · open your private inbox"
    return status


def _submitted(p: dict[str, Any]) -> Rendered:
    return Rendered(
        "📋 Task submitted\n"
        f"Task {short(p['task_id'])} · simulated workers\n"
        f"{p['classification']} · {_LEVELS[p['level']]}",
        _MENU[:2],
    )


def _status(p: dict[str, Any]) -> Rendered:
    lines = ["TALOS status"]
    if p["paused"]:
        lines.append("⏸ Dispatch paused: /resume to continue")
    lines += [
        f"Running {p['running']} · Pending {p['pending']}",
        f"Waiting for you {p['waiting_for_owner']}",
        f"Accepted {p['accepted']} · Stopped {p['ended']}",
    ]
    return Rendered("\n".join(lines))


def _task_lines(p: dict[str, Any]) -> list[str]:
    return [f"• {short(e['task_id'])} {_plain_status(e['status'])}" for e in p["entries"]] + _more(
        p["more"]
    )


def _tasks(p: dict[str, Any]) -> Rendered:
    if not p["entries"]:
        return Rendered("No active tasks.")
    return Rendered("\n".join(["Active and waiting tasks", *_task_lines(p)]))


def _history(p: dict[str, Any]) -> Rendered:
    if not p["entries"]:
        return Rendered("No finished tasks yet.")
    return Rendered("\n".join(["Recently finished", *_task_lines(p)]))


def _workers(p: dict[str, Any]) -> Rendered:
    lines = ["Workers"]
    for e in p["entries"]:
        state = "held" if e["held"] else ("busy" if e["in_use"] else "idle")
        tasks = ", ".join(short(t) for t in e["task_ids"])
        lines.append(
            f"• {e['destination_id']} ({e['kind']}, {e['vendor']}) {state}"
            + (f": {tasks}" if tasks else "")
        )
    return Rendered("\n".join(lines))


def _limits(p: dict[str, Any]) -> Rendered:
    lines = ["Provider limits"]
    for e in p["entries"]:
        if e["session"] is None:
            lines.append(f"• {e['destination_id']}: unknown")
        else:
            lines.append(
                f"• {e['destination_id']}: session {e['session']}% left (resets"
                f" {_when(e['session_reset'])}), week {e['weekly']}% left (resets"
                f" {_when(e['weekly_reset'])}), reported {e['age_minutes']} min ago"
            )
    return Rendered("\n".join(lines))


def approval_buttons(request_id: str, code: str) -> tuple[tuple[str, str], ...]:
    """Callback data is ``a:``/``r:``, the request id and its code: 47 bytes (limit 64)."""
    return ((f"Approve {code[:6]}", f"a:{request_id}:{code}"), ("Reject", f"r:{request_id}:{code}"))


def _decision_buttons(e: dict[str, Any], count: int) -> tuple[tuple[str, str], ...]:
    pair = approval_buttons(e["request_id"], e["code"])
    if count == 1:
        return pair
    return tuple((f"{label.split()[0]} {short(e['task_id'])}", data) for label, data in pair)


def _approvals(p: dict[str, Any]) -> Rendered:
    if not p["entries"]:
        return Rendered("Nothing waits for you.")
    lines = ["Waiting for you"]
    buttons: list[tuple[str, str]] = []
    for e in p["entries"]:
        lines.append(f"• {short(e['task_id'])} {_plain_status(e['status'])}")
        if e["kind"] == "disclosure":
            lines.append("  Review sharing in your private inbox.")
        elif e["remote"]:
            lines.append(f"  presented locally, expires {_when(e['expires_at'])}")
            buttons.extend(_decision_buttons(e, len(p["entries"])))
        else:
            lines.append("  Read in your private inbox or use talos draft show.")
    return Rendered("\n".join(lines + _more(p["more"])), tuple(buttons))


def _cancelled(p: dict[str, Any]) -> Rendered:
    state = "Cancelled" if p["cancelled"] else "Cancelling"
    return Rendered(f"{state}: task {short(p['task_id'])}")


def _decided(p: dict[str, Any]) -> Rendered:
    verb = "Approved" if p["approved"] else "Rejected"
    return Rendered(f"✅ {verb}: task {short(p['task_id'])}\nStatus: {p['status']}")


_EVENT_ICONS = {
    "started": "▶️",
    "completed": "✅",
    "approval": "🟡",
    "failed": "❌",
    "blocked": "⛔",
    "revising": "🔁",
}


def _events(p: dict[str, Any]) -> Rendered:
    lines = [f"Goal {short(p['goal_id'])}"]
    buttons: list[tuple[str, str]] = []
    for e in p["entries"]:
        lines.append(
            f"{_EVENT_ICONS[e['event']]} {short(e['task_id'])} {_plain_status(e['status'])}"
        )
        if e.get("criteria"):
            lines.append(f"   Verification: {e['criteria']}")
        if e.get("request_id") and e.get("code"):
            buttons.extend(_decision_buttons(e, len(p["entries"])))
    return Rendered("\n".join(lines + _more(p.get("more", 0))), tuple(buttons))


def _summary(p: dict[str, Any]) -> Rendered:
    return Rendered(
        f"Summary of the last hour: {p['events']} updates held back to avoid spam.\n"
        f"Waiting for you {p['waiting_for_owner']} · Running {p['running']} ·"
        f" Failed {p['failed']}\nUse /tasks or /approvals for details."
    )


_RENDERERS: dict[Template, Callable[[dict[str, Any]], Rendered]] = {
    Template.START: _start,
    Template.HELP: lambda p: Rendered(HELP_TEXT),
    Template.SUBMITTED: _submitted,
    Template.REFUSED: lambda p: Rendered(_REASONS[p["reason"]]),
    Template.STATUS: _status,
    Template.TASKS: _tasks,
    Template.HISTORY: _history,
    Template.WORKERS: _workers,
    Template.LIMITS: _limits,
    Template.APPROVALS: _approvals,
    Template.CANCELLED: _cancelled,
    Template.PAUSED: lambda p: Rendered("⏸ New work paused. Running work finishes. /resume"),
    Template.RESUMED: lambda p: Rendered("▶️ Dispatch resumed."),
    Template.DECIDED: _decided,
    Template.UNKNOWN: lambda p: Rendered("I only understand commands. Send /help."),
    Template.ERROR: lambda p: Rendered("Something went wrong; nothing was changed. Try again."),
    Template.EVENTS: _events,
    Template.SUMMARY: _summary,
    Template.RESTORED: lambda p: Rendered(
        "TALOS state was restored from a backup. Commands sent shortly before the backup"
        " may need repeating."
    ),
}


def render(template: str, params: str) -> Rendered:
    rendered = _RENDERERS[Template(template)](json.loads(params))
    text = rendered.text
    if len(text) > MAX_MESSAGE_CHARS:
        text = text[: MAX_MESSAGE_CHARS - 2] + "\n…"
    if rendered.buttons:
        return Rendered(text, rendered.buttons)
    if template == Template.STATUS:
        return Rendered(text, _MENU)
    if template == Template.APPROVALS and json.loads(params)["entries"]:
        return Rendered(text)
    return Rendered(text, (("Home", "menu:start"), ("Review inbox", "menu:approvals")))


# -- refusals ----------------------------------------------------------------------------------

_MATCHES = (
    ("at least 8 characters", "prefix"),
    ("no single task", "no_task"),
    ("cannot be cancelled", "cannot_cancel"),
    ("restricted and secret", "restricted"),
    ("cannot lower", "lower"),
    ("is empty", "empty"),
    ("longer than", "too_long"),
    ("telegram.submission", "not_configured"),
    ("not presented locally", "not_presented"),
    ("needs an override", "needs_local"),
    ("expired", "expired"),
    ("no longer open", "closed"),
    ("the review request is", "closed"),
    ("confirmation code", "code"),
    ("draft changed", "changed"),
    ("not waiting", "not_waiting"),
    ("no such review request", "no_request"),
)


def reason_of(error: TalosError) -> str:
    """A closed reason code for an expected refusal. The message itself is never stored."""
    message = str(error)
    for fragment, reason in _MATCHES:
        if fragment in message:
            return reason
    return "refused"
