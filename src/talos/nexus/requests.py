"""Build a dispatch from stored content only: the task's own text, its declared input drafts
and, for a revision or a review, the recorded drafts and corrections, each with its stored
label and recorded as a source of the attempt (D-045, D-050). Nothing comes from the caller."""

from talos.forge.dispatcher import MAX_INPUT_BYTES, MAX_ITEMS, DispatchRequest
from talos.forge.journal import AttemptSource
from talos.memory.records import Records
from talos.memory.scheduling import SchedulingStore, TaskFacts, WaitReason
from talos.memory.verification import SourceItem, VerificationStore
from talos.models import ContentItem, Purpose, TaskScope


def build_request(
    facts: TaskFacts,
    destination_id: str,
    store: SchedulingStore,
    records: Records,
    verification: VerificationStore,
) -> DispatchRequest | WaitReason:
    """The request for this task's next attempt, or why it cannot be built.

    Damaged content is checked first and reported as a waiting reason. Any error while
    reading afterwards is a fault and propagates (D-038).
    """
    if facts.kind == "review":
        return _review_request(facts, destination_id, records, verification)
    if not facts.own_content_intact or any(d.digest is None or not d.intact for d in facts.inputs):
        return WaitReason.CONTENT_DAMAGED
    extra = verification.revision_items(facts.task_id)
    if not _intact(verification, extra):
        return WaitReason.CONTENT_DAMAGED
    if 2 + len(facts.inputs) + len(extra) > MAX_ITEMS:
        return WaitReason.INPUT_TOO_LARGE
    requirements, criteria = records.task_texts(facts.task_id)
    inputs = store.input_content(facts.task_id)
    added = _read(verification, extra)
    total = len(requirements) + len(criteria) + sum(len(i.content) for i in (*inputs, *added))
    if total > MAX_INPUT_BYTES:
        return WaitReason.INPUT_TOO_LARGE
    sources = tuple(
        AttemptSource(kind="input", reference=draft.execution_id)
        for draft in facts.inputs
        if draft.execution_id is not None
    )
    return DispatchRequest(
        task_id=facts.task_id,
        destination_id=destination_id,
        purpose=Purpose.EXECUTION,
        scope=TaskScope(domains=facts.scope),
        instruction=ContentItem(label=facts.label, content=requirements),
        context=(ContentItem(label=facts.label, content=criteria), *inputs, *added),
        sources=(*sources, *_sources(extra)),
    )


def _review_request(
    facts: TaskFacts, destination_id: str, records: Records, verification: VerificationStore
) -> DispatchRequest | WaitReason:
    """The fixed review instruction, then the writer's requirements and criteria, the exact
    draft under review and the inputs that version was sent."""
    if facts.reviews_execution is None:
        raise ValueError("a review task names the draft it reviews")
    writer, writer_label, items = verification.review_sources(facts.reviews_execution)
    if not facts.own_content_intact or not _intact(verification, items):
        return WaitReason.CONTENT_DAMAGED
    if 3 + len(items) > MAX_ITEMS:
        return WaitReason.INPUT_TOO_LARGE
    instruction, criteria = records.task_texts(facts.task_id)
    requirements, _ = records.task_texts(writer)
    drafts = _read(verification, items)
    total = len(instruction) + len(requirements) + len(criteria)
    if total + sum(len(d.content) for d in drafts) > MAX_INPUT_BYTES:
        return WaitReason.INPUT_TOO_LARGE
    return DispatchRequest(
        task_id=facts.task_id,
        destination_id=destination_id,
        purpose=Purpose.REVIEW,
        scope=TaskScope(domains=facts.scope),
        instruction=ContentItem(label=facts.label, content=instruction),
        context=(
            ContentItem(label=writer_label, content=requirements),
            ContentItem(label=writer_label, content=criteria),
            *drafts,
        ),
        sources=_sources(items),
    )


def _intact(verification: VerificationStore, items: tuple[SourceItem, ...]) -> bool:
    return all(verification.content.intact(item.digest) for item in items)


def _read(
    verification: VerificationStore, items: tuple[SourceItem, ...]
) -> tuple[ContentItem, ...]:
    return tuple(
        ContentItem(label=item.label, content=verification.content.read(item.digest))
        for item in items
    )


def _sources(items: tuple[SourceItem, ...]) -> tuple[AttemptSource, ...]:
    return tuple(AttemptSource(kind=item.kind, reference=item.reference) for item in items)
