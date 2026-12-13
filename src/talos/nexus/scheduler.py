"""The scheduler: one asyncio loop that runs ready tasks through the dispatcher.

Task state, waiting reasons and routing decisions live in the database (D-034). Worker
handles, timers and wake-up signals live here, in memory. Nothing is retried automatically
(D-030). A database or state error is a fault: the scheduler stops, cancels its in-flight
work, waits for it, and raises the error to its caller (D-038).
"""

import asyncio
import contextlib
import math
from collections import Counter
from collections.abc import Callable
from datetime import datetime, timedelta
from enum import StrEnum

from talos.forge.capacity import CapacityLimiter
from talos.forge.contract import ProviderStatus
from talos.forge.dispatcher import Dispatcher, DispatchRequest
from talos.memory.records import Records
from talos.memory.scheduling import NAMES_DESTINATION, SchedulingStore, TaskFacts, WaitReason
from talos.memory.verification import VerificationStore
from talos.nexus.quota import Allowance, Budget, QuotaReport
from talos.nexus.readiness import effective_label, readiness
from talos.nexus.requests import build_request
from talos.nexus.review import ReviewStep, retry_task
from talos.nexus.router import RoutingTable, route
from talos.sentinel.authorizer import Clock, DisclosureDeniedError
from talos.sentinel.policy import ReasonCode
from talos.sentinel.registry import PolicyRegistry

AGING = timedelta(minutes=10)
MAX_PRIORITY = 9
UNAVAILABLE_COOLDOWN = timedelta(minutes=5)
_GRANT_RESOLVABLE = frozenset({ReasonCode.STANDING_GRANT_REQUIRED, ReasonCode.EXACT_GRANT_REQUIRED})
_ROUTE_REASONS = {
    "no_destination": WaitReason.NO_DESTINATION,
    "destination_paused": WaitReason.DESTINATION_PAUSED,
    "policy_blocked": WaitReason.POLICY_BLOCKED,
}


class Wake(StrEnum):
    STARTED = "started"
    ATTEMPT_ENDED = "attempt_ended"
    CANCEL = "cancel"
    OWNER = "owner"
    GRANTS = "grants"
    CAPACITY = "capacity"
    TIMER = "timer"


def effective_priority(facts: TaskFacts, now: datetime) -> int:
    """Goal priority plus one point per 10 minutes ready, capped at 9. A clock that steps
    backwards never lowers it below the goal priority."""
    if facts.ready_since is None:
        return min(MAX_PRIORITY, facts.priority)
    waited = max(timedelta(0), now - facts.ready_since)
    return min(MAX_PRIORITY, facts.priority + math.floor(waited / AGING))


class Scheduler:
    def __init__(
        self,
        dispatcher: Dispatcher,
        store: SchedulingStore,
        records: Records,
        registry: PolicyRegistry,
        table: RoutingTable,
        capacity: CapacityLimiter,
        clock: Clock,
        verification: VerificationStore,
    ) -> None:
        self._dispatcher = dispatcher
        self._verification = verification
        self._review = ReviewStep(verification, store)
        self._store = store
        self._records = records
        self._registry = registry
        self._table = table
        self._budgets: dict[str, Budget] = {}
        self._last_completion: dict[str, datetime] = {}
        self._charges: dict[str, tuple[Budget, Allowance]] = {}
        self._capacity = capacity
        self._clock = clock
        self._causes: set[Wake] = set()
        self._signal: asyncio.Event | None = None
        self._in_flight: dict[str, asyncio.Task[None]] = {}
        self._launching: Counter[str] = Counter()
        self._started: set[asyncio.Task[None]] = set()
        """Launched attempts that have not yet reserved their slot, per destination."""
        self._fault: BaseException | None = None
        self._stopping = False
        self._paused: Callable[[], bool] = lambda: False
        capacity.on_release = lambda destination: self.wake(Wake.CAPACITY)

    def set_pause_source(self, paused: Callable[[], bool]) -> None:
        """While ``paused()`` is true nothing new launches; in-flight attempts finish."""
        self._paused = paused

    def wake_owner(self) -> None:
        self.wake(Wake.OWNER)

    def stop_workers(self, task_ids: tuple[str, ...]) -> None:
        """Stop the workers of tasks whose cancellation is already recorded."""
        self._stop_workers(task_ids)

    # -- wake-ups and running -------------------------------------------------------------

    def report_quota(self, destination: str, report: QuotaReport) -> None:
        """Install a fresh trusted snapshot on the scheduler loop, then reconsider waits."""
        previous = self._budgets.get(destination)
        if destination not in self._table.quotas or report.observed > self._clock():
            raise ValueError("unknown quota destination or future report")
        if previous and report.observed <= previous.report.observed:
            return
        # A delayed report taken before completion could restore a spent estimate.
        completed = self._last_completion.get(destination)
        if completed is not None and report.observed <= completed:
            return
        budget = Budget(report)
        # A refresh cannot free estimates for attempts still in flight.
        for task, (old, cost) in self._charges.items():
            if old is previous:
                budget.charge(cost)
                self._charges[task] = budget, cost
        self._budgets[destination] = budget
        self.wake(Wake.OWNER)

    def _refund(self, task_id: str) -> None:
        charge = self._charges.pop(task_id, None)
        if charge:
            charge[0].release(charge[1])

    def _has_room(self, destination: str) -> bool:
        return self._capacity.has_room(
            destination,
            pending_here=self._launching[destination],
            pending_total=self._launching.total(),
        )

    def wake(self, cause: Wake) -> None:
        self._causes.add(cause)
        if self._signal is not None:
            self._signal.set()

    def in_flight(self) -> frozenset[str]:
        return frozenset(self._in_flight)

    async def run_until_idle(self) -> None:
        """Run until nothing ready can start and nothing is in flight. Timers are not
        waited for: tests advance the clock and wake the scheduler themselves."""
        await self._loop(until_idle=True)

    async def run(self) -> None:
        """Run until ``stop``. A timer wakes the loop at the earliest cooldown end."""
        await self._loop(until_idle=False)

    async def stop(self) -> None:
        """Cancel in-flight work and wait for its cleanup. Phase 2 holds still apply."""
        self._stopping = True
        self.wake(Wake.OWNER)
        await self._cancel_all()

    async def _loop(self, *, until_idle: bool) -> None:
        try:
            await self._run_loop(until_idle=until_idle)
        except BaseException:
            # Cancelled, faulted or stopped by an error: never leave a worker running.
            await self._cancel_all()
            raise

    async def _run_loop(self, *, until_idle: bool) -> None:
        self._signal = asyncio.Event()
        self._causes.add(Wake.STARTED)
        self._stopping = False
        while not self._stopping:
            await self._raise_fault()
            if self._causes:
                causes, self._causes = self._causes, set()
                self._signal.clear()
                try:
                    self._cycle(causes)
                except BaseException:
                    await self._cancel_all()
                    raise
                continue
            if until_idle and not self._in_flight:
                return
            timeout = None if until_idle else self._next_timer()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._signal.wait(), timeout)
            if timeout is not None and not self._signal.is_set():
                self._causes.add(Wake.TIMER)
            self._signal.clear()
        await self._raise_fault()

    async def _raise_fault(self) -> None:
        if self._fault is not None:
            fault, self._fault = self._fault, None
            await self._cancel_all()
            raise fault

    async def _cancel_all(self) -> None:
        tasks = list(self._in_flight.values())
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    def _next_timer(self) -> float | None:
        now = self._clock()
        ends = [s.until for s in self._store.destination_states().values() if s.until]
        if not ends:
            return None
        return max(0.0, (min(ends) - now).total_seconds())

    # -- one cycle --------------------------------------------------------------------------

    def _cycle(self, causes: set[Wake]) -> None:
        if Wake.GRANTS in causes:
            for facts in self._store.pending():
                if facts.wait_reason is WaitReason.AWAITING_APPROVAL:
                    self._store.set_waiting(facts.task_id, None, None)
        self._store.expire_cooldowns()
        self._review.advance()  # checks, verdicts and revisions before readiness (D-049)
        now = self._clock()
        ready: list[TaskFacts] = []
        for facts in self._store.pending():
            if facts.task_id in self._in_flight:
                continue
            reason = readiness(facts)
            if reason is None:
                self._store.mark_ready(facts.task_id)
                ready.append(self._store.facts(facts.task_id))
                continue
            kept = facts.wait_destination if reason is WaitReason.AWAITING_APPROVAL else None
            self._wait(facts.task_id, reason, kept)
        if self._paused():
            return
        ready.sort(key=lambda f: (-effective_priority(f, now), f.ready_since or now, f.task_id))
        states = self._store.destination_states()
        for facts in ready:
            excluded: frozenset[str] | None = frozenset()
            if facts.kind == "review" and facts.reviews_execution is not None:
                excluded = self._verification.contributors(facts.reviews_execution)
            chosen = route(
                facts,
                effective_label(facts),
                self._registry,
                self._table,
                states,
                now,
                excluded_vendors=excluded,
                budgets=self._budgets,
                busy=frozenset(
                    d
                    for d in self._table.capabilities
                    if self._table.quotas and not self._has_room(d)
                ),
            )
            if chosen.reason != "chosen" or chosen.destination_id is None:
                reason = _ROUTE_REASONS[chosen.reason]
                destination = chosen.destination_id if reason in NAMES_DESTINATION else None
                self._wait(facts.task_id, reason, destination)
                self._store.record_route(facts.task_id, destination, chosen.reason)
                continue
            destination_id = chosen.destination_id
            if not self._has_room(destination_id):
                self._wait(facts.task_id, WaitReason.CAPACITY, destination_id)
                self._store.record_route(facts.task_id, destination_id, "capacity")
                continue
            request = build_request(
                facts, destination_id, self._store, self._records, self._verification
            )
            if isinstance(request, WaitReason):
                self._wait(facts.task_id, request, None)
                self._store.record_route(facts.task_id, None, request.value)
                continue
            self._store.set_waiting(facts.task_id, None, None)
            self._store.record_route(facts.task_id, destination_id, "chosen")
            if policy := self._table.quotas.get(destination_id):
                budget = self._budgets[destination_id]
                cost = policy.estimates[facts.role]
                budget.charge(cost)
                self._charges[facts.task_id] = budget, cost
            self._launch(facts.task_id, destination_id, request)

    def _wait(self, task_id: str, reason: WaitReason, destination: str | None) -> None:
        self._store.set_waiting(task_id, reason, destination)

    def _launch(self, task_id: str, destination_id: str, request: DispatchRequest) -> None:
        # Recorded before the coroutine can run: a second cycle skips this task.
        self._launching[destination_id] += 1
        task = asyncio.get_running_loop().create_task(
            self._attempt(task_id, destination_id, request)
        )
        self._in_flight[task_id] = task
        task.add_done_callback(lambda done: self._done(task_id, destination_id, done))

    def _done(self, task_id: str, destination_id: str, task: "asyncio.Task[None]") -> None:
        """The single place an attempt is forgotten, keyed by the asyncio task itself.

        It runs only once the task has completed, so the next cycle cannot see a stale
        entry, and a relaunch of the same task id is never mistaken for this one.
        """
        if task in self._started:
            self._started.discard(task)
            if self._charges.pop(task_id, None):
                self._last_completion[destination_id] = self._clock()
        else:  # cancelled before its first step: its provisional count is dropped here
            self._refund(task_id)
            self._launching[destination_id] -= 1
        if self._in_flight.get(task_id) is task:
            del self._in_flight[task_id]
        self.wake(Wake.ATTEMPT_ENDED)

    # -- one attempt ------------------------------------------------------------------------

    async def _attempt(self, task_id: str, destination_id: str, request: DispatchRequest) -> None:
        # The dispatcher reserves its slot before its first suspension point, so the
        # provisional count can be dropped as the call starts.
        current = asyncio.current_task()
        assert current is not None  # noqa: S101 - a coroutine always runs inside a task
        self._launching[destination_id] -= 1
        self._started.add(current)
        try:
            try:
                result = await self._dispatcher.dispatch(request)
            except DisclosureDeniedError as denied:
                self._refund(task_id)
                self._denied(task_id, destination_id, denied.decision.reason)
            else:
                self._after(task_id, destination_id, result.status, result.retry_after_seconds)
        except asyncio.CancelledError:
            # The journal has saved the attempt interrupted, if it began. A cancellation
            # request settles the task as cancelled; a stop leaves it for the owner. A
            # failure to settle is a fault, never skipped (D-038).
            try:
                self._store.settle_cancelled(task_id)
            except Exception as error:
                self._fault = self._fault or error
            raise
        except Exception as error:  # every other failure, bookkeeping included, is a fault
            self._fault = self._fault or error

    def _denied(self, task_id: str, destination_id: str, reason: ReasonCode) -> None:
        if reason in _GRANT_RESOLVABLE:
            self._store.set_waiting(task_id, WaitReason.AWAITING_APPROVAL, destination_id)
            self._store.record_route(task_id, destination_id, "awaiting_approval")
        else:
            self._store.set_waiting(task_id, WaitReason.POLICY_BLOCKED, None)
            self._store.record_route(task_id, None, "policy_blocked")

    def _after(
        self,
        task_id: str,
        destination_id: str,
        status: ProviderStatus,
        retry_after: int | None,
    ) -> None:
        if status is ProviderStatus.BUSY:
            self._refund(task_id)
            self._store.set_waiting(task_id, WaitReason.CAPACITY, destination_id)
            self._store.record_route(task_id, destination_id, "capacity")
            return
        now = self._clock()
        if status is ProviderStatus.RATE_LIMITED:
            if retry_after is None:
                self._store.pause(destination_id, "rate_limited")
            else:
                self._store.cool(
                    destination_id, now + timedelta(seconds=retry_after), "rate_limited"
                )
        elif status is ProviderStatus.UNAVAILABLE:
            self._store.cool(destination_id, now + UNAVAILABLE_COOLDOWN, "unavailable")
        elif status is ProviderStatus.AUTH_ERROR:
            self._store.pause(destination_id, "auth_error")
        # An outcome that committed before a cancellation keeps its result.
        self._store.settle_cancelled(task_id)

    # -- owner decisions --------------------------------------------------------------------

    def cancel_task(self, task_id: str) -> None:
        """Record the request first, then stop any worker still running for it, including
        an attempt launched but not yet started for a task now cancelled."""
        outcome = self._store.request_cancel(task_id)
        self._stop_workers(outcome.cancelled + outcome.cancelling)

    def cancel_goal(self, goal_id: str) -> None:
        outcome = self._store.cancel_goal(goal_id)
        self._stop_workers(outcome.cancelled + outcome.cancelling)

    def _stop_workers(self, task_ids: tuple[str, ...]) -> None:
        for task_id in task_ids:
            task = self._in_flight.get(task_id)  # also launched tasks that have not started
            if task is not None:
                task.cancel()
        self.wake(Wake.CANCEL)

    def retry(self, task_id: str) -> None:
        retry_task(self._store, self._verification, task_id)
        self.wake(Wake.OWNER)

    def abandon(self, task_id: str) -> None:
        outcome = self._store.abandon(task_id)
        self._stop_workers(outcome.cancelled + outcome.cancelling)

    def clear_destination(self, destination_id: str, cleared_by: str = "owner") -> None:
        self._store.clear_destination(destination_id, cleared_by)
        self.wake(Wake.OWNER)
