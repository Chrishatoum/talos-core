# Workflow and verification contract

## Example goal
"Using my supplied ETH deadlines, prepare a revision plan and draft a message to my teammates."

1. Record goal. Classify risk, inputs and permissions before planning.
2. Planner proposes a bounded DAG with task descriptions, dependencies, acceptance criteria and verification requirements. Validate schema; reject cycles, missing references, unknown roles and out-of-scope requests.
3. Retrieve supplied deadlines and project notes. Independent branches may execute concurrently.
4. Produce schedule and teammate message as separate local drafts.
5. Check dates, overlaps and required fields deterministically. A different provider compares each draft with the original goal and supplied source material.
6. Return corrections for bounded revision (at most two rounds). Rerun relevant checks on every new artifact version.
7. Return verified drafts and remaining uncertainty. Do not send messages to teammates. If a recommendation is consequential, request explicit human review first.

```mermaid
flowchart TD
  A["Bounded validated plan"] --> B["Build artifact"]
  A --> C["Independent test design"]
  B --> D["Run approved checks"]
  C --> D
  D --> E["Different-provider review"]
  E --> F{"Pass?"}
  F -->|Yes| G["Human review if required"]
  F -->|No| H["Bounded revision or escalate"]
```

## Verification requirements
- **The owner controls the review level (D-039).** Each goal or task has one of: `none` (the
  draft is returned as is and marked not reviewed), `checks` (deterministic checks only),
  `independent` (checks plus a different-vendor semantic review) or
  `independent_and_owner` (as `independent`, then the owner approves the exact version). The
  level comes only from the owner's plan or configuration; model output can never lower it.
  The default is `none` (D-043): review is switched on per goal or task.
  The result states the level actually applied and never reads as verified unless an
  independent review passed. Consequential work keeps the human review required below
  whatever the level.
- Process exit status is not correctness.
- Structural validation: Pydantic, required fields, size limits, correct types.
- Functional tests: deterministic checks where possible; for ordinary software development, independent tests from the specification, run only in a controlled environment. Test failures cannot be overruled by favorable AI verdicts.
- Semantic review, when the level asks for it: original requirements, exact artifact, source evidence, criterion-by-criterion findings and uncertainties. Different vendor from every builder whose output is under review.
- If the level asks for an independent review and no qualified reviewer is available, mark awaiting review; never silently self-verify.
- Review result is structured: PASS, FAIL or INCONCLUSIVE, criterion results, evidence, severity, required corrections.
- A revision invalidates verification and approval for older content.
- The system distinguishes VERIFIED from COMPLETED and HUMAN_REVIEW_REQUIRED from EXTERNAL_ACTION_AUTHORIZED.

## Human review
Low-risk read/draft tasks may finish after required checks. Important personal decisions, financial recommendations, legally consequential material or sensitive judgments require human review. External communication, remote changes, irreversible deletion and other consequential mutations require separate explicit authorization for the exact action. In the PoC, these actions are not implemented: deliver the proposed action as a draft.

## Telegram interaction
Allowlisted user only; natural-language message or /task. Commands: /status, /tasks, /limits, /cancel, /approvals, /help. Use short progress summaries and inline approval/reject controls for review. Bind callback to owner, task, immutable artifact version and expiration. Deduplicate updates. Never interpret free-form model text as approval. Show what was checked and what remains uncertain.
