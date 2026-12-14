"""Command line entry point: ``check-config``, ``runs``, ``state``, ``grants``, the owner's
task, goal and destination decisions, and the gate (``draft`` and ``review``)."""

import argparse
import os
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

from talos.command import control
from talos.command.control import StoppedActions, owner_command, validate
from talos.command.setup import setup_telegram
from talos.config import Installation, load_installation
from talos.errors import ConfigError, LedgerError, StateError, TalosError
from talos.forge.capacity import CapacityLimiter
from talos.forge.ledger import RunLedger, RunRecord
from talos.forge.processes import probe_group
from talos.forge.simulated import simulated_registry
from talos.gate.service import GateService
from talos.gate.workspace import GitRunner, Workspace, find_git
from talos.memory.content import ContentStore
from talos.memory.database import Database
from talos.memory.recovery import Memory, damaged_content, open_memory
from talos.memory.retention import purge
from talos.memory.scheduling import SchedulingStore
from talos.memory.verification import VerificationStore
from talos.models import Classification
from talos.nexus.review import retry_task
from talos.nexus.status import task_status
from talos.sentinel.authorizer import utc_now
from talos.sentinel.registry import PolicyRegistry
from talos.serve import read_health, run_serve

_PACKAGE_DIR = Path(__file__).resolve().parent
_CONFIGURED = object()
"""Use the destinations of the configured runtime: the simulated ones in Phase 7 (D-060)."""


def main(
    argv: Sequence[str] | None = None,
    *,
    env: Mapping[str, str] | None = None,
    package_dir: Path = _PACKAGE_DIR,
    registry: PolicyRegistry | object | None = _CONFIGURED,
) -> int:
    """``registry`` names the destinations disclosure commands judge against. The
    configuration has none until live providers are enabled, so disclosure commands refuse."""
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
    for group, actions_ in (
        ("task", ("retry", "abandon", "cancel")),
        ("goal", ("cancel", "show")),
        ("destination", ("clear",)),
    ):
        reach = "also while TALOS runs" if group == "task" else "stop TALOS first"
        sub = commands.add_parser(group, help=f"owner decisions for a {group}; {reach}")
        sub_actions = sub.add_subparsers(dest="action", required=True)
        for name in actions_:
            entry = sub_actions.add_parser(name)
            entry.add_argument("target", help=f"{group} id")
            entry.add_argument("--config", dest="path", help="config file (default: $TALOS_CONFIG)")
    _gate_parsers(commands)
    _serve_parsers(commands)
    args = parser.parse_args(argv)

    path = args.path or (os.environ if env is None else env).get("TALOS_CONFIG")
    if not path:
        print("error: pass a config path or set TALOS_CONFIG", file=sys.stderr)
        return 1
    try:
        installation = load_installation(Path(path), package_dir=package_dir)
        config = installation.config
        chosen = (
            simulated_registry(config.domains, config.categories)
            if registry is _CONFIGURED
            else registry
        )
        if not (chosen is None or isinstance(chosen, PolicyRegistry)):
            raise ConfigError("the registry must be a policy registry")
        payload = _payload(args)
        if payload is not None:
            return _owner(installation, payload, chosen)
        if args.command == "runs":
            return _runs(installation, args.action, getattr(args, "run_id", ""))
        if args.command == "state":
            return _state(installation, args.action)
        if args.command == "grants":
            return _revoke_all(installation)
        if args.command in ("task", "goal", "destination"):
            return _decide(installation, args.command, args.action, args.target)
        if args.command in ("draft", "review", "workspace", "disclosure"):
            return _gate(installation, args, chosen)
        if args.command == "serve":
            return run_serve(installation, console=args.console, live=args.live_telegram)
        if args.command == "health":
            return _health(installation)
        if args.command == "telegram":
            return _telegram_setup(installation, replace=args.replace)
    except ConfigError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2 if args.command == "serve" else 1
    except TalosError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    print("configuration OK (layout check only; this is not process isolation)")
    return 0


def _gate_parsers(commands: "argparse._SubParsersAction[argparse.ArgumentParser]") -> None:
    draft = commands.add_parser(
        "draft", help="see and decide drafts; show, diff, approve and reject also while TALOS runs"
    )
    actions = draft.add_subparsers(dest="action", required=True)
    show = actions.add_parser("show", help="a draft, its changes, and a review request")
    show.add_argument("target", help="task id")
    show.add_argument("--version", type=int, help="version number (default: current)")
    show.add_argument("--output", type=Path, help="write the exact bytes to a new file")
    diff = actions.add_parser("diff", help="changes between two versions")
    diff.add_argument("target", help="task id")
    diff.add_argument("--from", dest="from_", type=int, help="default: the previous version")
    diff.add_argument("--to", type=int, help="default: the current version")
    checkout = actions.add_parser("checkout", help="write the current version to your folder")
    checkout.add_argument("target", help="task id")
    checkout.add_argument("--discard-edits", action="store_true", help="replace a file you changed")
    imported = actions.add_parser("import", help="record your edited file as a new version")
    imported.add_argument("target", help="task id")
    imported.add_argument(
        "--classification",
        type=Classification,
        choices=[c for c in Classification if c is not Classification.SECRET],
        help="raise the label's classification (never lower it)",
    )
    approve = actions.add_parser("approve", help="approve the presented version")
    reject = actions.add_parser("reject", help="reject the presented version")
    for decision in (approve, reject):
        decision.add_argument("request", help="review request id")
        decision.add_argument("code", help="confirmation code")
    approve.add_argument(
        "--override-review",
        action="store_true",
        help="approve although the review failed, was inconclusive or incomplete",
    )
    disclosure = commands.add_parser(
        "disclosure", help="approve sending data to a destination; also while TALOS runs"
    )
    disclosure_actions = disclosure.add_subparsers(dest="action", required=True)
    shown = disclosure_actions.add_parser("show", help="exactly what would be sent, and grants")
    shown.add_argument("target", help="task id")
    shown.add_argument("--grant-hours", type=int, default=24, help="1 to 720, default 24")
    disclosure_entries = [shown]
    for name in ("approve", "reject"):
        entry = disclosure_actions.add_parser(name)
        entry.add_argument("request", help="disclosure request id")
        entry.add_argument("code", help="confirmation code")
        disclosure_entries.append(entry)
    review = commands.add_parser("review", help="what waits for you; also while TALOS runs")
    inbox = review.add_subparsers(dest="action", required=True).add_parser("inbox")
    space = commands.add_parser("workspace", help="Git checkpoints per goal; stop TALOS first")
    space_actions = space.add_subparsers(dest="action", required=True)
    goal_entries = []
    for name, text in (
        ("authorize", "make the goal's folder a private Git repository"),
        ("revoke", "stop checkpoints; history stays"),
        ("sync", "commit versions that have no checkpoint yet"),
        ("delete", "delete the goal workspace and checkpoint history"),
        ("repair", "make an older goal workspace owner-only; history is kept"),
    ):
        entry = space_actions.add_parser(name, help=text)
        entry.add_argument("target", help="goal id")
        if name == "delete":
            entry.add_argument("--confirm", required=True, help="repeat the goal id")
        goal_entries.append(entry)
    for entry in (
        show,
        diff,
        checkout,
        imported,
        approve,
        reject,
        inbox,
        *goal_entries,
        *disclosure_entries,
    ):
        entry.add_argument("--config", dest="path", help="config file (default: $TALOS_CONFIG)")


def _serve_parsers(commands: "argparse._SubParsersAction[argparse.ArgumentParser]") -> None:
    serve = commands.add_parser("serve", help="run TALOS with simulated workers")
    serve.add_argument(
        "--console", action="store_true", help="type owner messages here (simulated Telegram)"
    )
    serve.add_argument(
        "--live-telegram",
        action="store_true",
        help='connect to Telegram; needs transport = "bot-api" and your authorization',
    )
    health = commands.add_parser("health", help="whether talos serve is running and healthy")
    telegram = commands.add_parser("telegram", help="Telegram credentials")
    setup = telegram.add_subparsers(dest="action", required=True).add_parser(
        "setup", help="store the bot token privately (hidden prompt; contacts nothing)"
    )
    setup.add_argument("--replace", action="store_true", help="overwrite an existing token file")
    for entry in (serve, health, setup):
        entry.add_argument("--config", dest="path", help="config file (default: $TALOS_CONFIG)")


def _health(installation: Installation) -> int:
    ok, fields = read_health(installation.roots.state, utc_now())
    if not fields:
        print("not running: no health file")
        return 1
    for key in sorted(fields):
        print(f"{key} {fields[key]}")
    print("healthy" if ok else "not healthy")
    return 0 if ok else 1


def _telegram_setup(installation: Installation, *, replace: bool) -> int:
    result = setup_telegram(installation.roots.config, replace=replace)
    print(f"wrote {result.token_file} (mode 0600); Telegram was not contacted")
    print("Add this to your configuration; keep transport simulated until you authorize live use:")
    print(result.config_block)
    return 0


def _payload(args: argparse.Namespace) -> dict[str, object] | None:
    """Owner commands that also reach a running TALOS through its control socket."""
    command, action = args.command, getattr(args, "action", None)
    if command == "draft" and action == "show" and args.output is None:
        return {"type": "draft_show", "task": args.target, "version": args.version}
    if command == "draft" and action == "diff":
        return {"type": "draft_diff", "task": args.target, "from": args.from_, "to": args.to}
    if command == "draft" and action == "approve":
        return {
            "type": "draft_approve",
            "request": args.request,
            "code": args.code,
            "override": args.override_review,
        }
    if command in ("draft", "disclosure") and action == "reject":
        return {"type": f"{command}_reject", "request": args.request, "code": args.code}
    if command == "disclosure" and action == "show":
        return {"type": "disclosure_show", "task": args.target, "grant_hours": args.grant_hours}
    if command == "disclosure" and action == "approve":
        return {"type": "disclosure_approve", "request": args.request, "code": args.code}
    if command == "review":
        return {"type": "review_inbox"}
    if command == "task":
        return {"type": f"task_{action}", "task": args.target}
    return None


def _owner(
    installation: Installation, payload: dict[str, object], registry: PolicyRegistry | None
) -> int:
    """Through the running service when there is one; otherwise straight to the database.
    A presented draft is confirmed only after its text was written out in full (D-065)."""
    request = validate(payload)
    owner = installation.config.owner_id
    if owner is None and not str(request["type"]).startswith("task_"):
        raise ConfigError("gate commands need owner_id in the configuration")
    state = installation.roots.state
    response = control.request(state, request)
    if response is not None:
        if not response.get("ok"):
            raise StateError(str(response.get("error", "the running TALOS refused the request")))

        def confirm_remote(request_id: str) -> None:
            answer = control.request(state, {"type": "draft_confirm", "request": request_id})
            if answer is None or not answer.get("ok"):
                raise StateError("the presentation could not be confirmed")

        return _emit(request, response, confirm_remote)
    git = find_git()
    space = Workspace(state / "workspace", None if git is None else GitRunner(git))
    memory = open_memory(state, cleanup=space.remove_goal_dir)
    try:
        # Task decisions do not use the gate, so they work without an owner configured.
        gate = GateService(memory, utc_now, owner or "unset", space, registry)
        actions = StoppedActions(
            SchedulingStore(memory.database, memory.content, utc_now),
            VerificationStore(memory.database, memory.content, utc_now),
        )
        return _emit(request, owner_command(gate, actions, request), gate.confirm_presented)
    finally:
        memory.close()


def _emit(
    request: dict[str, object], result: dict[str, object], confirm: Callable[[str], None]
) -> int:
    text = str(result.get("text", ""))
    try:
        print(text, end="" if request["type"] == "draft_diff" else "\n")
        sys.stdout.flush()
    except OSError:
        return 1  # interrupted output: the presentation stays unconfirmed
    request_id = result.get("request_id")
    if isinstance(request_id, str):
        confirm(request_id)
    return 0


def _gate(
    installation: Installation, args: argparse.Namespace, registry: PolicyRegistry | None
) -> int:
    owner = installation.config.owner_id
    if owner is None:
        raise ConfigError("gate commands need owner_id in the configuration")
    git = find_git()
    space = Workspace(
        installation.roots.state / "workspace", None if git is None else GitRunner(git)
    )
    memory = open_memory(installation.roots.state, cleanup=space.remove_goal_dir)
    try:
        gate = GateService(memory, utc_now, owner, space, registry)
        if args.command == "disclosure":
            if args.action == "show":
                print(gate.show_disclosure(args.target, args.grant_hours))
            elif args.action == "approve":
                issued = gate.approve_disclosure(args.request, args.code)
                print(f"approved {args.request}: issued {len(issued)} grants")
                for grant_id in issued:
                    print(f"grant {grant_id}")
            else:
                gate.reject_disclosure(args.request, args.code)
                print(f"rejected {args.request}: the task keeps waiting")
            return 0
        if args.command == "workspace":
            if args.action == "authorize":
                gate.authorize(args.target)
                print(f"checkpoints on for {args.target}")
            elif args.action == "revoke":
                gate.revoke(args.target)
                print(f"checkpoints off for {args.target}; history kept")
            elif args.action == "delete":
                gate.delete_workspace(args.target, args.confirm)
                print(f"deleted workspace {args.target}")
            elif args.action == "repair":
                changed = gate.repair_workspace(args.target)
                print(
                    f"made {changed} entries owner-only in {args.target}; contents and history kept"
                )
            else:
                print(f"committed {gate.sync(args.target)}")
        elif args.command == "review":
            entries = gate.inbox()
            for entry in entries:
                request = (
                    ""
                    if entry.request_id is None or entry.expires_at is None
                    else f"  request {entry.request_id} until"
                    f" {entry.expires_at.astimezone().strftime('%Y-%m-%d %H:%M %Z')}"
                )
                print(
                    f"{entry.kind}  goal {entry.goal_id}  task {entry.task_id}  "
                    f"{entry.status}{request}"
                )
            if not entries:
                print("nothing waits for you")
        elif args.action == "show" and args.output is not None:
            gate.write_exact(args.target, args.version, args.output)
            print(f"wrote {args.output}")
        elif args.action == "show":
            print(gate.show(args.target, args.version))
        elif args.action == "import":
            execution = gate.import_draft(args.target, args.classification)
            print(f"imported {args.target} as your version {execution}; nothing is approved")
            goal = memory.database.query(
                "SELECT goal_id FROM tasks WHERE task_id = ?", (args.target,)
            )[0][0]
            if gate.pending_checkpoints(str(goal)):
                print("checkpoint pending: run workspace sync")
        elif args.action == "checkout":
            print(f"wrote {gate.checkout(args.target, discard_edits=args.discard_edits)}")
        elif args.action == "diff":
            print(gate.diff(args.target, args.from_, args.to), end="")
        elif args.action == "approve":
            status = gate.approve(args.request, args.code, override_review=args.override_review)
            print(f"approved {args.request}: {status}")
        else:
            gate.reject(args.request, args.code)
            print(f"rejected {args.request}: the draft keeps waiting for your decision")
        return 0
    finally:
        memory.close()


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


def _workspace_cleanup(root: Path) -> Callable[[str], None]:
    space = Workspace(root / "workspace", None)

    def remove(goal_id: str) -> None:
        space.remove_goal_dir(goal_id)

    return remove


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
    memory = open_memory(root, cleanup=_workspace_cleanup(root))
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
        print(f"messaging records removed {report.messages_removed}")
        return 0
    finally:
        memory.close()


def _decide(installation: Installation, group: str, action: str, target: str) -> int:
    root = installation.roots.state
    memory = open_memory(root, cleanup=_workspace_cleanup(root))
    try:
        store = SchedulingStore(memory.database, memory.content, utc_now)
        if group == "destination":
            store.clear_destination(target)
            print(f"cleared {target}")
        elif group == "goal" and action == "show":
            _show_goal(root, memory, store, target)
        elif action == "retry":
            verification = VerificationStore(memory.database, memory.content, utc_now)
            retry_task(store, verification, target)
            print(f"retried {target}")
        else:
            if action == "abandon":
                outcome = store.abandon(target)
                print(f"abandoned {target}")
            elif group == "goal":
                outcome = store.cancel_goal(target)
            else:
                outcome = store.request_cancel(target)
            for task_id in outcome.cancelled:
                print(f"cancelled {task_id}")
            for task_id in outcome.cancelling:
                print(f"cancel requested {task_id} (it was running)")
        return 0
    finally:
        memory.close()


def _show_goal(root: Path, memory: Memory, store: SchedulingStore, goal_id: str) -> None:
    rows = memory.database.query(
        "SELECT task_id FROM tasks WHERE goal_id = ? ORDER BY created_at, task_id", (goal_id,)
    )
    if not rows:
        raise StateError("the goal does not exist or has no tasks")
    ledger = RunLedger.open(root)
    try:
        held = CapacityLimiter(ledger).is_held
        for (task_id,) in rows:
            facts = store.facts(str(task_id))
            text = task_status(facts, held, store.last_destination(facts.task_id))
            print(f"{facts.task_id}  {facts.role}  {text}")
    finally:
        ledger.close()


def _revoke_all(installation: Installation) -> int:
    root = installation.roots.state
    memory = open_memory(root, cleanup=_workspace_cleanup(root))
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
