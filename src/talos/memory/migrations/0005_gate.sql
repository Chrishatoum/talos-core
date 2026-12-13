-- talos: foreign-keys-off
-- Phase 6 owner approval and draft workspace (D-051 to D-058). The executions table is rebuilt
-- so an owner version can be an attempt of origin 'owner' with no disclosure decision. This
-- migration runs with foreign-key enforcement off and is checked before it commits. Rows hold
-- ids, closed values, digests, counts and times only.

CREATE TABLE executions_new (
    execution_id TEXT NOT NULL CHECK (length(execution_id) = 32 AND execution_id NOT GLOB '*[^0-9a-f]*') PRIMARY KEY,
    task_id TEXT NOT NULL CHECK (length(task_id) = 32 AND task_id NOT GLOB '*[^0-9a-f]*') REFERENCES tasks (task_id) ON DELETE CASCADE,
    attempt INTEGER NOT NULL CHECK (attempt >= 1),
    destination_id TEXT NOT NULL CHECK (length(destination_id) BETWEEN 1 AND 64 AND destination_id NOT GLOB '*[^a-z0-9_-]*'),
    decision_id INTEGER REFERENCES decisions (decision_id) DEFERRABLE INITIALLY DEFERRED,
    state TEXT NOT NULL CHECK (state IN ('calling', 'finished', 'interrupted')),
    status TEXT CHECK (status IS NULL OR (length(status) BETWEEN 1 AND 64 AND status NOT GLOB '*[^a-z0-9_-]*')),
    dropped_events INTEGER NOT NULL CHECK (dropped_events >= 0),
    started_at TEXT NOT NULL CHECK (length(started_at) BETWEEN 20 AND 40),
    ended_at TEXT CHECK (ended_at IS NULL OR (length(ended_at) BETWEEN 20 AND 40)),
    vendor TEXT CHECK (vendor IS NULL OR (length(vendor) BETWEEN 1 AND 64 AND vendor NOT GLOB '*[^a-z0-9_-]*')),
    origin TEXT NOT NULL DEFAULT 'provider' CHECK (origin IN ('provider', 'owner')),
    UNIQUE (task_id, attempt),
    CHECK ((state = 'finished') = (status IS NOT NULL)),
    CHECK ((state = 'calling') = (ended_at IS NULL)),
    CHECK ((origin = 'owner') = (decision_id IS NULL)),
    CHECK (origin = 'provider' OR (destination_id = 'owner' AND vendor = 'owner'
        AND state = 'finished' AND status = 'success')),
    CHECK (origin = 'owner' OR destination_id <> 'owner')
) STRICT;

INSERT INTO executions_new (execution_id, task_id, attempt, destination_id, decision_id, state, status, dropped_events, started_at, ended_at, vendor, origin)
SELECT execution_id, task_id, attempt, destination_id, decision_id, state, status, dropped_events, started_at, ended_at, vendor, 'provider' FROM executions;

DROP TABLE executions;

ALTER TABLE executions_new RENAME TO executions;

CREATE UNIQUE INDEX one_open_execution_per_task ON executions (task_id) WHERE state = 'calling';

CREATE TABLE review_requests (
    request_id TEXT NOT NULL CHECK (length(request_id) = 32 AND request_id NOT GLOB '*[^0-9a-f]*') PRIMARY KEY,
    task_id TEXT NOT NULL CHECK (length(task_id) = 32 AND task_id NOT GLOB '*[^0-9a-f]*') REFERENCES tasks (task_id) ON DELETE CASCADE,
    execution_id TEXT NOT NULL CHECK (length(execution_id) = 32 AND execution_id NOT GLOB '*[^0-9a-f]*') REFERENCES executions (execution_id) ON DELETE CASCADE,
    digest TEXT NOT NULL CHECK (length(digest) = 64 AND digest NOT GLOB '*[^0-9a-f]*'),
    presented_at TEXT NOT NULL CHECK (length(presented_at) BETWEEN 20 AND 40),
    expires_at TEXT NOT NULL CHECK (length(expires_at) BETWEEN 20 AND 40),
    state TEXT NOT NULL CHECK (state IN ('open', 'approved', 'rejected', 'expired', 'superseded')),
    decided_at TEXT CHECK (decided_at IS NULL OR (length(decided_at) BETWEEN 20 AND 40)),
    decided_by TEXT CHECK (decided_by IS NULL OR (length(decided_by) BETWEEN 1 AND 64 AND decided_by NOT GLOB '*[^a-z0-9_-]*')),
    override_reason TEXT CHECK (override_reason IS NULL OR override_reason IN ('review_failed', 'review_inconclusive', 'review_incomplete')),
    CHECK ((state IN ('approved', 'rejected')) = (decided_by IS NOT NULL)),
    CHECK ((state = 'open') = (decided_at IS NULL)),
    CHECK (override_reason IS NULL OR state = 'approved')
) STRICT;

CREATE UNIQUE INDEX one_open_review_request_per_task ON review_requests (task_id) WHERE state = 'open';

CREATE TABLE disclosure_requests (
    request_id TEXT NOT NULL CHECK (length(request_id) = 32 AND request_id NOT GLOB '*[^0-9a-f]*') PRIMARY KEY,
    task_id TEXT NOT NULL CHECK (length(task_id) = 32 AND task_id NOT GLOB '*[^0-9a-f]*') REFERENCES tasks (task_id) ON DELETE CASCADE,
    destination_id TEXT NOT NULL CHECK (length(destination_id) BETWEEN 1 AND 64 AND destination_id NOT GLOB '*[^a-z0-9_-]*'),
    purpose TEXT NOT NULL CHECK (purpose IN ('execution', 'review')),
    presentation_digest TEXT NOT NULL CHECK (length(presentation_digest) = 64 AND presentation_digest NOT GLOB '*[^0-9a-f]*'),
    grant_expires_at TEXT NOT NULL CHECK (length(grant_expires_at) BETWEEN 20 AND 40),
    presented_at TEXT NOT NULL CHECK (length(presented_at) BETWEEN 20 AND 40),
    expires_at TEXT NOT NULL CHECK (length(expires_at) BETWEEN 20 AND 40),
    state TEXT NOT NULL CHECK (state IN ('open', 'approved', 'rejected', 'expired', 'superseded')),
    decided_at TEXT CHECK (decided_at IS NULL OR (length(decided_at) BETWEEN 20 AND 40)),
    decided_by TEXT CHECK (decided_by IS NULL OR (length(decided_by) BETWEEN 1 AND 64 AND decided_by NOT GLOB '*[^a-z0-9_-]*')),
    CHECK ((state IN ('approved', 'rejected')) = (decided_by IS NOT NULL)),
    CHECK ((state = 'open') = (decided_at IS NULL))
) STRICT;

CREATE UNIQUE INDEX one_open_disclosure_request_per_task ON disclosure_requests (task_id) WHERE state = 'open';

CREATE TABLE disclosure_request_items (
    request_id TEXT NOT NULL CHECK (length(request_id) = 32 AND request_id NOT GLOB '*[^0-9a-f]*') REFERENCES disclosure_requests (request_id) ON DELETE CASCADE,
    position INTEGER NOT NULL CHECK (position >= 0 AND position < 32),
    digest TEXT NOT NULL CHECK (length(digest) = 64 AND digest NOT GLOB '*[^0-9a-f]*'),
    classification TEXT CHECK (classification IS NULL OR classification IN ('public', 'internal', 'confidential', 'restricted')),
    domains TEXT NOT NULL CHECK (length(domains) BETWEEN 1 AND 1024 AND domains NOT GLOB '*[^a-z0-9_,-]*'),
    categories TEXT NOT NULL CHECK (length(categories) BETWEEN 1 AND 1024 AND categories NOT GLOB '*[^a-z0-9_,-]*'),
    needs TEXT NOT NULL CHECK (needs IN ('none', 'standing', 'exact')),
    PRIMARY KEY (request_id, position)
) STRICT;

CREATE TABLE disclosure_grants (
    request_id TEXT NOT NULL CHECK (length(request_id) = 32 AND request_id NOT GLOB '*[^0-9a-f]*') REFERENCES disclosure_requests (request_id) ON DELETE CASCADE,
    grant_id TEXT NOT NULL CHECK (length(grant_id) BETWEEN 1 AND 64 AND grant_id NOT GLOB '*[^a-z0-9_-]*') REFERENCES grants (grant_id),
    PRIMARY KEY (request_id, grant_id)
) STRICT;

CREATE TABLE workspace_goals (
    goal_id TEXT NOT NULL CHECK (length(goal_id) = 32 AND goal_id NOT GLOB '*[^0-9a-f]*') PRIMARY KEY REFERENCES goals (goal_id) ON DELETE CASCADE,
    checkpoints INTEGER NOT NULL CHECK (checkpoints IN (0, 1)),
    changed_at TEXT NOT NULL CHECK (length(changed_at) BETWEEN 20 AND 40),
    changed_by TEXT NOT NULL CHECK (length(changed_by) BETWEEN 1 AND 64 AND changed_by NOT GLOB '*[^a-z0-9_-]*')
) STRICT;

CREATE TABLE workspace_checkouts (
    task_id TEXT NOT NULL CHECK (length(task_id) = 32 AND task_id NOT GLOB '*[^0-9a-f]*') PRIMARY KEY REFERENCES tasks (task_id) ON DELETE CASCADE,
    execution_id TEXT NOT NULL CHECK (length(execution_id) = 32 AND execution_id NOT GLOB '*[^0-9a-f]*') REFERENCES executions (execution_id) ON DELETE CASCADE,
    digest TEXT NOT NULL CHECK (length(digest) = 64 AND digest NOT GLOB '*[^0-9a-f]*'),
    written_digest TEXT NOT NULL CHECK (length(written_digest) = 64 AND written_digest NOT GLOB '*[^0-9a-f]*'),
    checked_out_at TEXT NOT NULL CHECK (length(checked_out_at) BETWEEN 20 AND 40)
) STRICT;

CREATE TABLE workspace_commits (
    execution_id TEXT NOT NULL CHECK (length(execution_id) = 32 AND execution_id NOT GLOB '*[^0-9a-f]*') PRIMARY KEY REFERENCES executions (execution_id) ON DELETE CASCADE,
    goal_id TEXT NOT NULL CHECK (length(goal_id) = 32 AND goal_id NOT GLOB '*[^0-9a-f]*') REFERENCES goals (goal_id) ON DELETE CASCADE,
    commit_id TEXT NOT NULL CHECK (length(commit_id) = 40 AND commit_id NOT GLOB '*[^0-9a-f]*'),
    committed_at TEXT NOT NULL CHECK (length(committed_at) BETWEEN 20 AND 40)
) STRICT;

-- No foreign key: the goal row may already be gone when its directory still has to be removed.
CREATE TABLE workspace_cleanups (
    goal_id TEXT NOT NULL CHECK (length(goal_id) = 32 AND goal_id NOT GLOB '*[^0-9a-f]*') PRIMARY KEY,
    requested_at TEXT NOT NULL CHECK (length(requested_at) BETWEEN 20 AND 40)
) STRICT;
