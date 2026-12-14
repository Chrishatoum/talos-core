"""Disclosure approval: the exact request the scheduler would send, to whom, for what and until
when, and exactly the grants that would allow it (R4, D-056, F5).

Approving issues exactly the presented grants. It is a data disclosure grant, never a review
of a recommendation and never an authorization of an external action (SAFETY.md).
"""

import hashlib
import json
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Literal

from talos.errors import ConfigError, ConflictError
from talos.gate.display import sanitize
from talos.gate.requests import MAX_GRANT_HOURS, REQUEST_TTL, code_matches
from talos.memory.approvals import DisclosureItem, DisclosureRow, DisclosureStore
from talos.memory.records import new_identifier, parse_time
from talos.memory.recovery import Memory
from talos.memory.scheduling import SchedulingStore, TaskFacts, WaitReason
from talos.memory.verification import VerificationStore
from talos.models import Classification, DestinationKind, DisclosureRequest
from talos.nexus.requests import build_request
from talos.sentinel.authorizer import Clock
from talos.sentinel.grants import DisclosureGrant, ExactGrant
from talos.sentinel.registry import PolicyRegistry
from talos.sentinel.required import required_grants

Need = Literal["none", "standing", "exact"]
_KINDS = {
    "input": "input",
    "previous_draft": "previous draft",
    "corrections": "corrections",
    "reviewed_draft": "draft under review",
}


def local(moment: datetime) -> str:
    return moment.astimezone().strftime("%Y-%m-%d %H:%M %Z")


class Presentation:
    """One rebuilt disclosure: the request, what each item is, the grants it needs and the
    digest that binds them."""

    def __init__(
        self,
        request: DisclosureRequest,
        kinds: tuple[str, ...],
        grants: tuple[DisclosureGrant, ...],
        grant_expires_at: datetime,
    ) -> None:
        self.request = request
        self.kinds = kinds
        self.grants = grants
        self.grant_expires_at = grant_expires_at
        canonical = {
            "destination": request.destination_id,
            "purpose": request.purpose.value,
            "items": [
                [
                    item.digest,
                    None if item.label.classification is None else item.label.classification.value,
                    sorted(item.label.domains),
                    sorted(item.label.categories),
                ]
                for item in request.items
            ],
            "grants": [grant.model_dump(mode="json") for grant in grants],
            "grant_expires_at": grant_expires_at.isoformat(),
        }
        self.digest = hashlib.sha256(
            json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()


class DisclosureGate:
    def __init__(
        self,
        memory: Memory,
        clock: Clock,
        owner_id: str,
        registry: PolicyRegistry | None,
        owns: Callable[[str], None],
    ) -> None:
        self._memory = memory
        self._clock = clock
        self._owner = owner_id
        self._registry = registry
        self._owns = owns
        self._store = DisclosureStore(memory.database, clock)
        self._scheduling = SchedulingStore(memory.database, memory.content, clock)
        self._verification = VerificationStore(memory.database, memory.content, clock)

    def show(self, task_id: str, grant_hours: int = 24) -> str:
        return self.present(task_id, grant_hours)[0]

    def present(self, task_id: str, grant_hours: int) -> tuple[str, str, str]:
        if not 1 <= grant_hours <= MAX_GRANT_HOURS:
            raise ConflictError(f"grants last from 1 to {MAX_GRANT_HOURS} hours")
        self._owns(task_id)
        facts = self._waiting(task_id)
        assert facts.wait_destination is not None  # noqa: S101 - checked by _waiting
        now = self._clock()
        request_id = new_identifier()
        shown = self._present(facts, facts.wait_destination, now + timedelta(hours=grant_hours),
                              request_id, now)  # fmt: skip
        needs = self._needs(shown)
        self._store.open(
            DisclosureRow(
                request_id=request_id,
                task_id=task_id,
                destination_id=shown.request.destination_id,
                purpose=shown.request.purpose.value,
                presentation_digest=shown.digest,
                grant_expires_at=shown.grant_expires_at.isoformat(),
                expires_at=(now + REQUEST_TTL).isoformat(),
                state="open",
            ),
            tuple(
                DisclosureItem(position=i, digest=item.digest, label=item.label, needs=need)
                for i, (item, need) in enumerate(zip(shown.request.items, needs, strict=True))
            ),
        )
        return (
            self._describe(task_id, facts, shown, needs, request_id, now + REQUEST_TTL),
            request_id,
            shown.digest[:12],
        )

    def approve(self, request_id: str, code: str) -> tuple[str, ...]:
        row = self._checked(request_id, code)
        facts = self._waiting(row.task_id, row.destination_id, request_id)
        shown = self._present(
            facts, row.destination_id, parse_time(row.grant_expires_at), request_id, self._clock()
        )
        if shown.digest != row.presentation_digest:
            self._store.close(request_id, "superseded")
            raise ConflictError("the disclosure changed since it was presented: show it again")
        database = self._memory.database
        with database.transaction():
            self._store.decide(request_id, "approved", self._owner)
            for grant in shown.grants:
                self._memory.grants.add(grant)
                self._store.link(request_id, grant.grant_id)
            self._scheduling.set_waiting(row.task_id, None, None)
        return tuple(grant.grant_id for grant in shown.grants)

    def reject(self, request_id: str, code: str) -> None:
        """Recorded; the task keeps waiting for the destination."""
        row = self._checked(request_id, code)
        self._waiting(row.task_id, row.destination_id, request_id)
        self._store.decide(request_id, "rejected", self._owner)

    # -- helpers --------------------------------------------------------------------------

    def _checked(self, request_id: str, code: str) -> DisclosureRow:
        row = self._store.load(request_id)
        if row.state != "open":
            raise ConflictError(f"the disclosure request is {row.state}")
        now = self._clock()
        if now >= parse_time(row.expires_at):
            self._store.close(request_id, "expired")
            raise ConflictError("the disclosure request expired: show it again")
        if now >= parse_time(row.grant_expires_at):
            raise ConflictError("the proposed grants have expired: show the disclosure again")
        if not code_matches(row.presentation_digest, code):
            raise ConflictError("the confirmation code does not match")
        self._owns(row.task_id)
        return row

    def _waiting(
        self, task_id: str, destination: str | None = None, request_id: str | None = None
    ) -> TaskFacts:
        facts = self._scheduling.facts(task_id)
        if facts.wait_reason is not WaitReason.AWAITING_APPROVAL or facts.wait_destination is None:
            if request_id is not None:
                self._store.close(request_id, "superseded")
            raise ConflictError("the task does not wait for a disclosure approval")
        if destination is not None and facts.wait_destination != destination:
            if request_id is not None:
                self._store.close(request_id, "superseded")
            raise ConflictError("the task now waits for another destination")
        return facts

    def _present(
        self,
        facts: TaskFacts,
        destination_id: str,
        grant_expires_at: datetime,
        request_id: str,
        now: datetime,
    ) -> Presentation:
        if self._registry is None:
            raise ConfigError("disclosure commands need configured destinations")
        built = build_request(
            facts, destination_id, self._scheduling, self._memory.records, self._verification
        )
        if isinstance(built, WaitReason):
            raise ConflictError(f"the request cannot be built: {built.value}")
        if built.vault_paths:
            raise ConflictError("a request that reads the vault cannot be shown here")
        request = DisclosureRequest(
            items=(built.instruction, *built.context),
            destination_id=built.destination_id,
            purpose=built.purpose,
            scope=built.scope,
        )
        grants = required_grants(
            request, self._registry, self._memory.grants.usable(), now, grant_expires_at,
            f"d{request_id}",
        )  # fmt: skip
        return Presentation(request, self._kinds(facts), grants, grant_expires_at)

    def _kinds(self, facts: TaskFacts) -> tuple[str, ...]:
        if facts.kind == "review":
            assert facts.reviews_execution is not None  # noqa: S101 - every review names one
            _, _, items = self._verification.review_sources(facts.reviews_execution)
            head: tuple[str, ...] = ("review instruction", "requirements", "criteria")
        else:
            items = self._verification.revision_items(facts.task_id)
            head = ("instruction", "criteria", *("input" for _ in facts.inputs))
        return (*head, *(_KINDS[item.kind] for item in items))

    def _needs(self, shown: Presentation) -> tuple[Need, ...]:
        assert self._registry is not None  # noqa: S101 - _present checked it
        destination = self._registry.destination(shown.request.destination_id)
        cloud = destination is not None and destination.kind is DestinationKind.CLOUD_PROVIDER
        needs: list[Need] = []
        for item in shown.request.items:
            level = item.label.classification
            if cloud and level is Classification.INTERNAL:
                needs.append("standing")
            elif cloud and level is Classification.CONFIDENTIAL:
                needs.append("exact")
            else:
                needs.append("none")
        return tuple(needs)

    def _describe(
        self,
        task_id: str,
        facts: TaskFacts,
        shown: Presentation,
        needs: tuple[Need, ...],
        request_id: str,
        expires: datetime,
    ) -> str:
        assert self._registry is not None  # noqa: S101 - _present checked it
        destination = self._registry.destination(shown.request.destination_id)
        assert destination is not None  # noqa: S101 - build_request routed to it
        lines = [
            f"task {task_id}  goal {facts.goal_id}",
            f"destination {destination.destination_id}  kind {destination.kind.value}"
            f"  vendor {destination.vendor}",
            f"purpose {shown.request.purpose.value}",
            f"items {len(shown.request.items)}",
        ]
        for position, (item, kind, need) in enumerate(
            zip(shown.request.items, shown.kinds, needs, strict=True)
        ):
            classification = (
                "unclassified" if item.label.classification is None
                else item.label.classification.value
            )  # fmt: skip
            lines.append(
                f"--- item {position}: {kind}  label {classification}"
                f" {','.join(sorted(item.label.domains))} {','.join(sorted(item.label.categories))}"
                f"  digest {item.digest}  needs {need} ---"
            )
            lines.append(sanitize(item.content))
        lines.append("grants this approval would issue:")
        for grant in shown.grants:
            pair = f"{grant.domain}/{grant.category}"
            target = f"to {grant.destination_id} for {grant.purpose.value}"
            if isinstance(grant, ExactGrant):
                lines.append(
                    f"  {grant.grant_id}: {pair} {target}, for the exact bytes"
                    f" {grant.content_digest[:12]}: single use until {local(grant.expires_at)}"
                )
            else:
                lines.append(
                    f"  {grant.grant_id}: every {pair} item {target}:"
                    f" reusable until {local(grant.expires_at)}"
                )
        if not shown.grants:
            lines.append("  none: existing grants already allow it")
        lines.append(
            f"disclosure request {request_id}  code {shown.digest[:12]}  expires {local(expires)}"
        )
        return "\n".join(lines)
