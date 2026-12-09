"""Build a dispatch from stored content only: the task's own text and its declared input
drafts, each with its stored label. Nothing comes from the caller."""

from talos.forge.dispatcher import MAX_INPUT_BYTES, MAX_ITEMS, DispatchRequest
from talos.memory.records import Records
from talos.memory.scheduling import SchedulingStore, TaskFacts, WaitReason
from talos.models import ContentItem, Purpose, TaskScope


def build_request(
    facts: TaskFacts, destination_id: str, store: SchedulingStore, records: Records
) -> DispatchRequest | WaitReason:
    """The request for this task's next attempt, or why it cannot be built.

    Damaged content is checked first and reported as a waiting reason. Any error while
    reading afterwards is a fault and propagates (D-038).
    """
    if not facts.own_content_intact or any(d.digest is None or not d.intact for d in facts.inputs):
        return WaitReason.CONTENT_DAMAGED
    if 2 + len(facts.inputs) > MAX_ITEMS:
        return WaitReason.INPUT_TOO_LARGE
    requirements, criteria = records.task_texts(facts.task_id)
    inputs = store.input_content(facts.task_id)
    if len(requirements) + len(criteria) + sum(len(i.content) for i in inputs) > MAX_INPUT_BYTES:
        return WaitReason.INPUT_TOO_LARGE
    return DispatchRequest(
        task_id=facts.task_id,
        destination_id=destination_id,
        purpose=Purpose.EXECUTION,
        scope=TaskScope(domains=facts.scope),
        instruction=ContentItem(label=facts.label, content=requirements),
        context=(ContentItem(label=facts.label, content=criteria), *inputs),
    )
