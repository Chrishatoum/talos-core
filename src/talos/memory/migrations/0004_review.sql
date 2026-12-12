-- talos: foreign-keys-off
-- Phase 5 review schema (D-039 to D-050). The tasks table is rebuilt to add review columns and
-- a waiting reason, so this migration runs with foreign-key enforcement off and is checked
-- before it commits. Rows hold ids, closed values, digests, counts and times only.

CREATE TABLE tasks_new (
    task_id TEXT NOT NULL CHECK (length(task_id) = 32 AND task_id NOT GLOB '*[^0-9a-f]*') PRIMARY KEY,
    goal_id TEXT NOT NULL CHECK (length(goal_id) = 32 AND goal_id NOT GLOB '*[^0-9a-f]*') REFERENCES goals (goal_id) ON DELETE CASCADE,
    role TEXT NOT NULL CHECK (length(role) BETWEEN 1 AND 64 AND role NOT GLOB '*[^a-z0-9_-]*'),
    classification TEXT CHECK (classification IS NULL OR classification IN ('public', 'internal', 'confidential', 'restricted')),
    domains TEXT NOT NULL CHECK (length(domains) BETWEEN 1 AND 1024 AND domains NOT GLOB '*[^a-z0-9_,-]*'),
    categories TEXT NOT NULL CHECK (length(categories) BETWEEN 1 AND 1024 AND categories NOT GLOB '*[^a-z0-9_,-]*'),
    requirements_digest TEXT NOT NULL CHECK (length(requirements_digest) = 64 AND requirements_digest NOT GLOB '*[^0-9a-f]*') REFERENCES content (digest),
    criteria_digest TEXT NOT NULL CHECK (length(criteria_digest) = 64 AND criteria_digest NOT GLOB '*[^0-9a-f]*') REFERENCES content (digest),
    state TEXT NOT NULL CHECK (state IN ('pending', 'running', 'draft_ready', 'failed', 'interrupted', 'cancelled', 'abandoned')),
    attempt_budget INTEGER NOT NULL CHECK (attempt_budget >= 1 AND attempt_budget <= 10),
    created_at TEXT NOT NULL CHECK (length(created_at) BETWEEN 20 AND 40),
    ended_at TEXT CHECK (ended_at IS NULL OR (length(ended_at) BETWEEN 20 AND 40)),
    wait_reason TEXT CHECK (wait_reason IS NULL OR wait_reason IN ('dependencies', 'dependency_unresolved', 'dependency_unverified', 'content_damaged', 'awaiting_approval', 'policy_blocked', 'input_too_large', 'no_destination', 'destination_paused', 'capacity')),
    wait_destination TEXT CHECK (wait_destination IS NULL OR (length(wait_destination) BETWEEN 1 AND 64 AND wait_destination NOT GLOB '*[^a-z0-9_-]*')),
    ready_since TEXT CHECK (ready_since IS NULL OR (length(ready_since) BETWEEN 20 AND 40)),
    cancel_requested_at TEXT CHECK (cancel_requested_at IS NULL OR (length(cancel_requested_at) BETWEEN 20 AND 40)),
    kind TEXT NOT NULL DEFAULT 'work' CHECK (kind IN ('work', 'review')),
    reviews_execution TEXT UNIQUE CHECK (reviews_execution IS NULL OR (length(reviews_execution) = 32 AND reviews_execution NOT GLOB '*[^0-9a-f]*')) REFERENCES executions (execution_id),
    review_level TEXT CHECK (review_level IS NULL OR review_level IN ('none', 'checks', 'independent', 'independent_and_owner')),
    consequential INTEGER NOT NULL DEFAULT 0 CHECK (consequential IN (0, 1)),
    checks_digest TEXT CHECK (checks_digest IS NULL OR (length(checks_digest) = 64 AND checks_digest NOT GLOB '*[^0-9a-f]*')) REFERENCES content (digest),
    criteria_count INTEGER CHECK (criteria_count IS NULL OR (criteria_count >= 0 AND criteria_count <= 50)),
    revision_round INTEGER NOT NULL DEFAULT 0 CHECK (revision_round >= 0 AND revision_round <= 2),
    acceptance TEXT NOT NULL DEFAULT 'drafting' CHECK (acceptance IN ('drafting', 'checking', 'under_review', 'accepted', 'awaiting_owner', 'review_failed', 'review_inconclusive', 'review_incomplete', 'not_applicable')),
    CHECK ((state IN ('pending', 'running', 'interrupted')) = (ended_at IS NULL)),
    CHECK (wait_reason IS NULL OR state = 'pending'),
    CHECK ((coalesce(wait_reason, '') IN ('awaiting_approval', 'destination_paused', 'capacity')) = (wait_destination IS NOT NULL)),
    CHECK ((kind = 'review') = (reviews_execution IS NOT NULL)),
    CHECK ((kind = 'review') = (acceptance = 'not_applicable'))
) STRICT;

INSERT INTO tasks_new (task_id, goal_id, role, classification, domains, categories, requirements_digest, criteria_digest, state, attempt_budget, created_at, ended_at, wait_reason, wait_destination, ready_since, cancel_requested_at) SELECT task_id, goal_id, role, classification, domains, categories, requirements_digest, criteria_digest, state, attempt_budget, created_at, ended_at, wait_reason, wait_destination, ready_since, cancel_requested_at FROM tasks;

DROP TABLE tasks;

ALTER TABLE tasks_new RENAME TO tasks;

ALTER TABLE goals ADD COLUMN review_default TEXT CHECK (review_default IS NULL OR review_default IN ('none', 'checks', 'independent', 'independent_and_owner'));

ALTER TABLE executions ADD COLUMN vendor TEXT CHECK (vendor IS NULL OR (length(vendor) BETWEEN 1 AND 64 AND vendor NOT GLOB '*[^a-z0-9_-]*'));

CREATE TABLE verifications (
    verification_id TEXT NOT NULL CHECK (length(verification_id) = 32 AND verification_id NOT GLOB '*[^0-9a-f]*') PRIMARY KEY,
    task_id TEXT NOT NULL CHECK (length(task_id) = 32 AND task_id NOT GLOB '*[^0-9a-f]*') REFERENCES tasks (task_id) ON DELETE CASCADE,
    execution_id TEXT NOT NULL UNIQUE CHECK (length(execution_id) = 32 AND execution_id NOT GLOB '*[^0-9a-f]*') REFERENCES executions (execution_id) ON DELETE CASCADE,
    digest TEXT NOT NULL CHECK (length(digest) = 64 AND digest NOT GLOB '*[^0-9a-f]*'),
    level TEXT NOT NULL CHECK (level IN ('none', 'checks', 'independent', 'independent_and_owner')),
    round INTEGER NOT NULL CHECK (round >= 0 AND round <= 2),
    checks TEXT NOT NULL CHECK (checks IN ('passed', 'failed', 'skipped')),
    review_task TEXT UNIQUE CHECK (review_task IS NULL OR (length(review_task) = 32 AND review_task NOT GLOB '*[^0-9a-f]*')) REFERENCES tasks (task_id) ON DELETE CASCADE,
    verdict TEXT CHECK (verdict IS NULL OR verdict IN ('pass', 'fail', 'inconclusive')),
    reviewer_execution TEXT CHECK (reviewer_execution IS NULL OR (length(reviewer_execution) = 32 AND reviewer_execution NOT GLOB '*[^0-9a-f]*')) REFERENCES executions (execution_id) ON DELETE CASCADE,
    reviewer_vendor TEXT CHECK (reviewer_vendor IS NULL OR (length(reviewer_vendor) BETWEEN 1 AND 64 AND reviewer_vendor NOT GLOB '*[^a-z0-9_-]*')),
    criteria_passed INTEGER CHECK (criteria_passed IS NULL OR criteria_passed >= 0),
    criteria_failed INTEGER CHECK (criteria_failed IS NULL OR criteria_failed >= 0),
    criteria_unclear INTEGER CHECK (criteria_unclear IS NULL OR criteria_unclear >= 0),
    corrections_digest TEXT CHECK (corrections_digest IS NULL OR (length(corrections_digest) = 64 AND corrections_digest NOT GLOB '*[^0-9a-f]*')) REFERENCES content (digest),
    decided_at TEXT CHECK (decided_at IS NULL OR (length(decided_at) BETWEEN 20 AND 40)),
    invalidated_at TEXT CHECK (invalidated_at IS NULL OR (length(invalidated_at) BETWEEN 20 AND 40)),
    created_at TEXT NOT NULL CHECK (length(created_at) BETWEEN 20 AND 40),
    CHECK ((verdict IS NULL) = (reviewer_execution IS NULL)),
    CHECK ((verdict IS NULL) = (reviewer_vendor IS NULL)),
    CHECK ((verdict IS NULL) = (criteria_passed IS NULL)),
    CHECK ((verdict IS NULL) = (criteria_failed IS NULL)),
    CHECK ((verdict IS NULL) = (criteria_unclear IS NULL)),
    CHECK ((verdict IS NULL) = (decided_at IS NULL)),
    CHECK (verdict IS NULL OR review_task IS NOT NULL),
    CHECK (corrections_digest IS NULL OR verdict IS NOT NULL)
) STRICT;

CREATE TABLE attempt_sources (
    execution_id TEXT NOT NULL CHECK (length(execution_id) = 32 AND execution_id NOT GLOB '*[^0-9a-f]*') REFERENCES executions (execution_id) ON DELETE CASCADE,
    position INTEGER NOT NULL CHECK (position >= 0 AND position < 32),
    kind TEXT NOT NULL CHECK (kind IN ('input', 'previous_draft', 'corrections', 'reviewed_draft')),
    source_execution TEXT CHECK (source_execution IS NULL OR (length(source_execution) = 32 AND source_execution NOT GLOB '*[^0-9a-f]*')) REFERENCES executions (execution_id) ON DELETE CASCADE,
    source_verification TEXT CHECK (source_verification IS NULL OR (length(source_verification) = 32 AND source_verification NOT GLOB '*[^0-9a-f]*')) REFERENCES verifications (verification_id) ON DELETE CASCADE,
    PRIMARY KEY (execution_id, position),
    CHECK ((source_execution IS NULL) <> (source_verification IS NULL)),
    CHECK ((kind = 'corrections') = (source_verification IS NOT NULL))
) STRICT;

CREATE TABLE review_replies (
    review_execution TEXT NOT NULL CHECK (length(review_execution) = 32 AND review_execution NOT GLOB '*[^0-9a-f]*') PRIMARY KEY REFERENCES executions (execution_id) ON DELETE CASCADE,
    verification_id TEXT NOT NULL CHECK (length(verification_id) = 32 AND verification_id NOT GLOB '*[^0-9a-f]*') REFERENCES verifications (verification_id) ON DELETE CASCADE,
    outcome TEXT NOT NULL CHECK (outcome IN ('valid', 'malformed', 'stale', 'contributor', 'no_reply')),
    decided_at TEXT NOT NULL CHECK (length(decided_at) BETWEEN 20 AND 40)
) STRICT;

CREATE TABLE revisions (
    verification_id TEXT NOT NULL CHECK (length(verification_id) = 32 AND verification_id NOT GLOB '*[^0-9a-f]*') PRIMARY KEY REFERENCES verifications (verification_id) ON DELETE CASCADE,
    task_id TEXT NOT NULL CHECK (length(task_id) = 32 AND task_id NOT GLOB '*[^0-9a-f]*') REFERENCES tasks (task_id) ON DELETE CASCADE,
    started_by TEXT NOT NULL CHECK (started_by IN ('automatic', 'owner')),
    round INTEGER CHECK (round IS NULL OR (round >= 1 AND round <= 2)),
    started_at TEXT NOT NULL CHECK (length(started_at) BETWEEN 20 AND 40),
    UNIQUE (task_id, round),
    CHECK ((started_by = 'automatic') = (round IS NOT NULL))
) STRICT;
