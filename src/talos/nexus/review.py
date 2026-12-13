"""The review step: one idempotent pass from finished drafts to acceptance (D-040 to D-049).

The scheduler runs it at the start of every cycle. Each draft and each ended review is handled
by one store call that commits its result and the change it causes together, so a crash leaves
either nothing done, to be redone, or everything done. Reviewer replies are untrusted data:
only the strict parser reads them, and no reply changes a level or a permission.
"""

from talos.council.checks import decode_checks, run_checks
from talos.council.criteria import criterion_ids
from talos.council.decisions import Next, after_checks, after_reply
from talos.council.levels import ReviewLevel
from talos.council.verdict import Outcome, parse_verdict
from talos.errors import StateError
from talos.memory.scheduling import SchedulingStore
from talos.memory.verification import Draft, EndedReview, VerificationStore


class ReviewStep:
    def __init__(self, verification: VerificationStore, scheduling: SchedulingStore) -> None:
        self._verification = verification
        self._scheduling = scheduling

    def advance(self) -> None:
        self._verification.reopen_reviews()
        for draft in self._verification.drafts_to_verify():
            self._verify(draft)
        for review in self._verification.reviews_to_settle():
            self._settle(review)

    def _verify(self, draft: Draft) -> None:
        store = self._verification
        owner = draft.origin == "owner"
        if draft.level is ReviewLevel.NONE:
            if owner:
                store.await_owner(draft, "skipped")  # an edit is never approved by being made
            else:
                store.accept(draft, "skipped")
            return
        content = store.content
        if not content.intact(draft.digest) or (
            draft.checks_digest is not None and not content.intact(draft.checks_digest)
        ):
            store.damaged(draft.task_id)
            return
        try:
            spec = (
                None
                if draft.checks_digest is None
                else decode_checks(content.read(draft.checks_digest))
            )
        except StateError:
            store.damaged(draft.task_id)  # an unreadable specification stops only this task
            return
        passed = run_checks(spec, content.read(draft.digest))
        step = after_checks(draft.level, passed, draft.round, draft.budget, owner_version=owner)
        if step is Next.ACCEPT:
            store.accept(draft, "passed")
        elif step is Next.AWAIT_OWNER:
            store.await_owner(draft, "passed")
        elif step is Next.REVIEW:
            store.open_review(draft, "passed", store.review_label(draft))
        elif step is Next.REVISE:
            store.fail_checks(draft, "revise")
        else:
            store.fail_checks(draft, "review_failed")

    def _settle(self, review: EndedReview) -> None:
        store = self._verification
        if review.execution_id is None or not review.has_reply:
            store.settle_review(review, None, None, self._then(review, None))
            return
        if not store.is_current(review):
            store.settle_review(review, "stale", None, None)
            return
        contributors = store.contributors(review.writer_execution)
        if contributors is None or review.vendor is None or review.vendor in contributors:
            store.settle_review(review, "contributor", None, self._then(review, None))
            return
        reply = store.reply_if_intact(review)
        verdict = (
            None if reply is None else parse_verdict(reply, criterion_ids(review.criteria_count))
        )
        if verdict is None or verdict.outcome is Outcome.MALFORMED:
            store.settle_review(review, "malformed", None, self._then(review, None))
            return
        store.settle_review(review, "valid", verdict, self._then(review, verdict.outcome))

    @staticmethod
    def _then(review: EndedReview, outcome: Outcome | None) -> Next:
        return after_reply(
            review.level, outcome, review.round, review.budget, owner_version=review.owner_version
        )


def retry_task(scheduling: SchedulingStore, verification: VerificationStore, task_id: str) -> None:
    """The owner's ``retry``, wherever a task waits for the owner:
    a writer whose review failed or was inconclusive, or whose draft the owner rejected, gets
    one owner revision; a review whose
    reply was unusable runs again; anything else is the Phase 4 retry. No writer round is
    spent by any of them."""
    facts = scheduling.facts(task_id)
    if facts.kind == "work" and (
        facts.acceptance in ("review_failed", "review_inconclusive")
        or facts.owner_decision == "rejected"
    ):
        verification.owner_revision(task_id)
    elif facts.kind == "review" and verification.can_rerun_review(task_id):
        scheduling.retry(task_id, finished_review=True)
    else:
        scheduling.retry(task_id)
