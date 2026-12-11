# Phase 5 design: owner-controlled independent review

Status: **revised after owner review, 2026-12-11.** No code has been written. The owner set the
direction and four choices on 2026-12-10 (D-039 to D-043). On 2026-12-11 the owner approved
the review levels and the two-round revision limit, and asked for four rules to be made
explicit (D-045 to D-048). SAFETY.md stays normative, and the isolation gate still blocks live
providers and personal data. Fake workers only.

## Intent
After a task produces a draft, TALOS checks it as deeply as the owner asked: not at all,
with automatic checks, or with a review by a different AI provider. A draft that fails review
goes back to its writer with the reviewer's corrections, at most twice. Results say exactly
what was checked, and a draft is shown as verified only when an independent review of that
exact version passed every criterion.

## Scope
**In:**
- Review levels on goals and tasks.
- Structure checks.
- Review tasks run by a vendor that contributed nothing to the draft.
- Structured verdicts with one result per stable criterion id.
- Up to two automatic revision rounds, started only by a recorded failure.
- Verification records bound to the exact draft version and digest.
- Dependents waiting for an accepted draft.
- Escalation to the owner.
- Status and preview updates.

**Out:**
- Owner approval of drafts, the review inbox, version diffs and Git checkpoints (Phase 6).
  The `independent_and_owner` level ends in "Verified · awaiting your approval" until
  Phase 6, and its dependents keep waiting.
- Running code tests (they execute code, so they need the isolation gate).
- Real providers.

**Anti-goals.** The phase has failed, even with passing tests, if any of these happens:
- A draft is shown as verified without a passing independent review of that exact version.
- A vendor reviews a draft it contributed to, directly or through an upstream draft or a
  correction.
- A pass is recorded while any criterion has no result, or a result other than pass.
- Model output changes a review level, a verdict's meaning or a permission.
- A failing check is overruled by a favourable verdict.
- A changed draft keeps an old verdict, or a late verdict lands on a newer version.
- A dependent starts before the draft it depends on is accepted.
- A revision round runs beyond the second, or one verdict starts two revisions.
- A timeout, interruption or malformed reply spends a revision round.
- Reviewer text reaches the database or a log.
- A reviewer sees data without its own disclosure grant for the review purpose.

## Owner decisions
| # | Decision |
|---|---|
| D-039 | The owner controls the review level per goal and per task: `none`, `checks`, `independent`, `independent_and_owner`. Only the owner's plan sets it; model output never lowers it. |
| D-040 | A failed review sends the draft back to its writer automatically, at most 2 rounds. Each round is a new attempt with its own disclosure check. After that, or on an inconclusive verdict, the task waits for the owner. |
| D-041 | Review runs as its own task in the plan, through the existing scheduler, router, grants and history. |
| D-042 | Automatic checks are structure checks only. Running code tests waits for the isolation gate. |
| D-043 | Default level when none is set: `none`. Review is switched on per goal or task. |
| D-045 | Reviewer independence follows the draft's lineage: every vendor that contributed to the draft, including through upstream drafts it used, is excluded. |
| D-046 | A pass must cover every acceptance criterion: stable criterion ids, exactly one result per id, and a verdict bound to the exact draft version and digest. |
| D-047 | Dependents wait for acceptance. Under `independent_and_owner` a passing review shows "Verified · awaiting your approval" and dependents keep waiting until Phase 6 approval. |
| D-048 | Only a recorded failure starts an automatic revision: a failed structure check or a valid failing verdict. A timeout, interruption or malformed reply waits for the owner without spending a round. Restarts keep the two-round cap, and one verdict starts at most one revision. |

D-040 does not contradict D-030. D-030 forbids retrying an attempt whose outcome is unclear.
A revision follows a finished attempt with a recorded failure (D-048).

## Approaches
| Approach | Trade-off | Outcome |
|---|---|---|
| A. Review tasks created by TALOS in the plan graph | Reuses scheduling, routing, grants, cancellation, restart and the preview | **Chosen** (D-041) |
| B. Review as a step inside the writing task | Fewer tasks, but needs its own waiting, cancellation and restart logic | Rejected |

## Levels and what "done" means
| Level | After the draft exists | Accepted when | Shown as | Dependents |
|---|---|---|---|---|
| `none` | nothing | at once | Draft ready · not reviewed | may start |
| `checks` | structure checks | the checks pass | Checks passed · not reviewed | may start |
| `independent` | checks, then a review task | the checks and the review pass | Verified | may start |
| `independent_and_owner` | as `independent` | Phase 6 owner approval | Verified · awaiting your approval | **keep waiting** |

- A task's level is its own setting, else the goal's, else `none` (D-043).
- A task the owner marks `consequential` is raised to `independent_and_owner`. A model cannot
  lower that.
- **Dependents start only on an accepted draft (D-047).** A new waiting reason,
  `dependency_unverified`, covers a dependency with a draft that is not accepted: still under
  checks or review, revising, failed review, or awaiting the owner. A passing review under
  `independent_and_owner` records the verdict but does not accept the draft.

## Structure checks
They are declared by the owner in the plan per task. They are deterministic, run locally on
the exact draft bytes, and send nothing to any provider.
- Non-empty.
- Valid UTF-8.
- At most N bytes.
- Required headings: lines starting with given markdown headings.
- Required JSON fields, when the draft is declared JSON.

The check specification is stored as a content file named by digest, so heading and field
names never reach the database. A failing check rejects the draft. A favourable review cannot
overrule it, and a failing check does not wait for the review: it is a recorded failure and
starts a revision round directly (D-048).

## Criteria (D-046)
- The owner's plan lists a task's acceptance criteria as separate items. TALOS gives each a
  stable id by position, `c1` to `cN`, when the plan is stored. Plans are immutable once
  stored, so the ids never change.
- The criteria are stored as one content file holding the ids and texts; the database holds
  only their count.
- A task at `independent` or above must have at least one criterion. Plan validation refuses
  it otherwise, because a pass would cover nothing.

## Review tasks
When a writer task's draft passes its checks and its level is `independent` or higher, TALOS
creates a review task in the same goal.
- **Role** `reviewer`; **purpose** `review`. A reviewer needs grants for the review purpose,
  separate from the writer's execution grants.
- **Bound to one version.** A review task names the exact draft version it reviews (the
  writer's attempt id) and that draft's digest. Two versions with identical bytes are still
  different versions.
- **What it receives:** a fixed review instruction from TALOS, the writer's requirements, the
  criteria with their ids, the exact draft, and the input drafts the writer was sent for that
  version. Labels are kept. Nothing else is sent.
- **Its effective label** comes from those items, as in Phase 4. A restricted draft is
  therefore reviewed only by a local reviewer.

### Independence follows lineage (D-045)
- **What each attempt records.** When an attempt begins, in the same transaction as its
  disclosure decision, TALOS records the attempt's vendor and the exact sources it was sent:
  input drafts and the previous draft by attempt id, corrections by verification id.
- **A draft's contributors** are its own attempt's vendor plus, recursively, the contributors
  of every recorded source. This covers earlier versions of the same task (a revision is sent
  its previous draft), upstream drafts at any depth, and the reviewer whose corrections a
  revision was sent.
- **The router excludes every contributor** when it routes a review task. If no other
  eligible reviewer exists, the review task waits with `no_destination`, shown as "Awaiting
  reviewer". It never self-verifies.
- **Checked twice.** Contributors are checked again when the verdict is saved. A verdict from
  a contributor is refused and recorded as incomplete.
- **Unknown lineage fails closed.** A draft whose sources or vendor are not recorded, such as
  one from before Phase 5, cannot be independently reviewed: its review task waits for a
  reviewer.
- **Corrections count (builder's call, fail closed).** A reviewer whose corrections fed a
  revision is a contributor to the revised draft, because corrections can carry text that
  the writer copies. With only two vendors, this means the second round's draft has no
  eligible reviewer and waits for the owner. The alternative is to let the same reviewer
  re-check its own requested changes; that is the owner's choice.

### Reply format (D-046)
The reviewer replies with strict JSON:
`{"verdict": "pass" | "fail" | "inconclusive", "criteria": [{"id": "c1", "result": "pass" | "fail" | "unclear"}], "corrections": "..."}`.
- The reply is untrusted data, validated by Pydantic with no extra fields.
- `criteria` must hold exactly one result for every criterion id, and nothing else. A missing,
  duplicate or unknown id makes the reply **malformed**.
- Any other invalid reply is also **malformed**.
- A `pass` with any failed or unclear criterion counts as `fail`.
- The corrections text is stored only as a content file (with a label derived from the review
  inputs), never in the database.

## Verdicts, revisions and invalidation
**Binding.** A verdict is saved against the review task's version: the writer's attempt id and
the draft digest. It is accepted only if that version is still the writer task's current draft
and no verdict is already saved for it. A late reply for an older version is recorded as
stale and changes nothing, even when both versions hold identical bytes.

**What each outcome does:**

| Outcome | Writer task becomes | Spends a revision round |
|---|---|---|
| Valid `pass`, level `independent` | Accepted, shown "Verified"; dependents may start | no |
| Valid `pass`, level `independent_and_owner` | "Verified · awaiting your approval"; dependents keep waiting (D-047) | no |
| Failed structure check, or valid `fail`, rounds left | Pending again for the next round | **yes** |
| Failed structure check, or valid `fail`, after round 2 | `review_failed`, waits for the owner | no |
| Valid `inconclusive` | `review_inconclusive`, waits for the owner | no |
| Review attempt timed out, interrupted, failed, or replied with malformed JSON, or the verdict came from a contributor | `review_incomplete`, waits for the owner | no (D-048) |

**A revision round:**
- The writer task returns to `pending` with one more round.
- Its next attempt receives the requirements, the criteria, the previous draft and the
  reviewer's corrections (when there are any), each with its stored label.
- A new draft gets new checks and, if needed, a new review task.
- Each round is a new attempt with a fresh disclosure check, and the attempt budget is raised
  by one for it.

**Restarts and repeats (D-048).** Checks, verdict handling and revision starts run as one
idempotent step at the start of every scheduling cycle, over drafts that have no recorded
result yet. Each result and the change it causes commit in one transaction. The database
enforces the rest:
- one verification per draft version;
- one review task per draft version;
- one revision per failing verification;
- at most 2 automatic rounds per task.

A crash at any point therefore leaves either nothing done, to be redone, or everything done,
never half. Nothing is retried except the planned revision rounds.

**Owner decisions while waiting:**
- `review_incomplete`: retry the review task (Phase 4 retry), which never spends a writer
  round, or abandon.
- `review_failed` or `review_inconclusive`: retry the writer, which starts one more revision
  recorded as the owner's decision, never counted as automatic, or abandon.
- From Phase 6: accept.

**Invalidation.** A new version of a writer's draft invalidates every earlier verification
for that task. Only the current draft can be accepted.

## Data (migration 0004)
| Change | Holds |
|---|---|
| `goals` | `review_default` (closed set) |
| `tasks` | `kind` (`work` or `review`), `reviews_execution` (the draft version a review task checks), `review_level` (NULL means inherit), `consequential`, `checks_digest` (content), `criteria_count`, `revision_round` 0..2 (CHECK), `acceptance` (`drafting`, `checking`, `under_review`, `accepted`, `awaiting_owner`, `review_failed`, `review_inconclusive`, `review_incomplete`, `not_applicable`) |
| `executions` | `vendor` (recorded when the attempt begins; NULL for older rows means unknown) |
| `attempt_sources` | attempt id, position, kind (`input`, `previous_draft`, `corrections`), source attempt id or verification id |
| `verifications` | id, writer task, draft version (attempt id), draft digest, level, check result (`passed`/`failed`/`skipped`), review task and its execution (NULL for `none` and `checks`), reviewer vendor, verdict (`pass`/`fail`/`inconclusive`, NULL until a valid reply), criteria passed, failed and unclear counts, corrections digest (content, NULL), round, decided time, invalidated time. UNIQUE on draft version. |
| `review_replies` | each processed reviewer attempt (UNIQUE), its verification, outcome (`valid`, `malformed`, `stale`, `contributor`), decided time; a reply is handled once |
| `revisions` | failing verification id (UNIQUE), writer task, round, started time, started by (`automatic` or `owner`) |

Rows hold ids, closed values, digests, counts and times only, as before.

## Status
- A writer task with a draft reads one of:
  - "Draft ready · not reviewed";
  - "Checks passed · not reviewed";
  - "Awaiting reviewer";
  - "Under review";
  - "Revising (round n of 2)";
  - "Verified";
  - "Verified · awaiting your approval";
  - "Review failed: your decision";
  - "Review inconclusive: your decision";
  - "Review incomplete: your decision".
- A review task reads like any task.
- A dependent waiting on an unaccepted draft reads "Pending: dependency_unverified".
- The preview gains a scenario covering a pass, a fail with one revision, and an unavailable
  reviewer.

## Risks and limits
- **Checks are structural only.** A well-formed but wrong draft passes `checks`.
- **A review is another model's opinion, not proof.** "Verified" means an independent review
  passed every criterion.
- **Lineage exclusion may leave no reviewer**, especially after a revision with few vendors.
  The task waits, and the owner can lower the level for it.
- **Drafts are unchecked by default** (D-043). They are marked "not reviewed" until the owner
  switches review on.
- **Corrections are untrusted text sent to the writer.** They are labelled content like any
  other input, and Sentinel still judges them.
- **`independent_and_owner` cannot finish until Phase 6**, and its dependents wait until then.

## Testing
Fake writers and reviewers only.

| Area | Cases |
|---|---|
| Levels | each level's path and status; task over goal over default; `consequential` raises the level; model text cannot change it |
| Criteria | ids `c1..cN` stable across restart; review level without criteria refused at plan time |
| Checks | each check kind; check failure starts a revision without review; spec stored as content |
| Independence | the writer's vendor is never chosen; **a vendor that wrote an upstream input draft is never chosen, at any depth**; a vendor that wrote an earlier version is never chosen; a reviewer whose corrections fed a revision is never chosen for it; no other vendor means "Awaiting reviewer"; contributors rechecked at save; unknown lineage waits |
| Verdicts | pass, fail, inconclusive; missing, duplicate or unknown criterion id is malformed; extra field is malformed; pass with a failed or unclear criterion is fail |
| Binding | a late verdict for an older version is stale and changes nothing, **including when both versions have identical bytes**; a second verdict for one version is refused |
| Revisions | corrections and previous draft sent with labels; exactly two automatic rounds; then waits for the owner; new draft invalidates old verdicts; owner retry is recorded as the owner's |
| No round spent | reviewer timeout, interruption, provider failure and malformed reply each end `review_incomplete` with the round count unchanged |
| Dependents | wait `dependency_unverified` until accepted; never start on a failed, stale or unaccepted draft; **never start under `independent_and_owner` after a pass** |
| Grants | reviewer needs a review-purpose grant; a writer grant does not serve it |
| Privacy | no reviewer text in the database or logs; restricted draft reviewed only locally |
| Restart | crash before and after each step (check, verdict, revision start); recomputed; the cap holds; **one verdict never starts two revisions**; nothing retried except planned rounds |

## Acceptance
| PHASES.md criterion | Evidence |
|---|---|
| Same-provider review rejected | Independence tests, including lineage through upstream drafts |
| Failing tests block completion | Failing structure checks block acceptance and are not overruled |
| Changed artifact invalidates verdict | Binding and invalidation tests |
| No reviewer available results in waiting state | "Awaiting reviewer" tests |
