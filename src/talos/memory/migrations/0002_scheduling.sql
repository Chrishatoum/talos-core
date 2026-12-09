-- talos: foreign-keys-off
-- Phase 4 scheduling schema. The tasks table is rebuilt to add a state, so this migration
-- runs with foreign-key enforcement off and is checked before it commits.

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
    wait_reason TEXT CHECK (wait_reason IS NULL OR wait_reason IN ('dependencies', 'dependency_unresolved', 'content_damaged', 'awaiting_approval', 'policy_blocked', 'input_too_large', 'no_destination', 'destination_paused', 'capacity')),
    wait_destination TEXT CHECK (wait_destination IS NULL OR (length(wait_destination) BETWEEN 1 AND 64 AND wait_destination NOT GLOB '*[^a-z0-9_-]*')),
    ready_since TEXT CHECK (ready_since IS NULL OR (length(ready_since) BETWEEN 20 AND 40)),
    cancel_requested_at TEXT CHECK (cancel_requested_at IS NULL OR (length(cancel_requested_at) BETWEEN 20 AND 40)),
    CHECK ((state IN ('pending', 'running', 'interrupted')) = (ended_at IS NULL)),
    CHECK (wait_reason IS NULL OR state = 'pending'),
    CHECK ((coalesce(wait_reason, '') IN ('awaiting_approval', 'destination_paused', 'capacity')) = (wait_destination IS NOT NULL))
) STRICT;

INSERT INTO tasks_new (task_id, goal_id, role, classification, domains, categories, requirements_digest, criteria_digest, state, attempt_budget, created_at, ended_at) SELECT task_id, goal_id, role, classification, domains, categories, requirements_digest, criteria_digest, state, attempt_budget, created_at, ended_at FROM tasks;

DROP TABLE tasks;

ALTER TABLE tasks_new RENAME TO tasks;

ALTER TABLE goals ADD COLUMN scope TEXT NOT NULL DEFAULT '' CHECK (scope = '' OR (length(scope) BETWEEN 1 AND 1024 AND scope NOT GLOB '*[^a-z0-9_,-]*'));

CREATE TABLE task_inputs (
    task_id TEXT NOT NULL CHECK (length(task_id) = 32 AND task_id NOT GLOB '*[^0-9a-f]*') REFERENCES tasks (task_id) ON DELETE CASCADE,
    depends_on TEXT NOT NULL CHECK (length(depends_on) = 32 AND depends_on NOT GLOB '*[^0-9a-f]*') REFERENCES tasks (task_id) ON DELETE CASCADE,
    position INTEGER NOT NULL CHECK (position >= 0 AND position < 30),
    PRIMARY KEY (task_id, position),
    UNIQUE (task_id, depends_on),
    CHECK (task_id <> depends_on)
) STRICT;

CREATE TABLE route_decisions (
    task_id TEXT NOT NULL CHECK (length(task_id) = 32 AND task_id NOT GLOB '*[^0-9a-f]*') REFERENCES tasks (task_id) ON DELETE CASCADE,
    sequence INTEGER NOT NULL CHECK (sequence >= 0),
    decided_at TEXT NOT NULL CHECK (length(decided_at) BETWEEN 20 AND 40),
    destination_id TEXT CHECK (destination_id IS NULL OR (length(destination_id) BETWEEN 1 AND 64 AND destination_id NOT GLOB '*[^a-z0-9_-]*')),
    reason TEXT NOT NULL CHECK (reason IN ('chosen', 'no_destination', 'destination_paused', 'capacity', 'awaiting_approval', 'policy_blocked', 'input_too_large', 'content_damaged')),
    PRIMARY KEY (task_id, sequence)
) STRICT;

CREATE TABLE destination_states (
    destination_id TEXT NOT NULL CHECK (length(destination_id) BETWEEN 1 AND 64 AND destination_id NOT GLOB '*[^a-z0-9_-]*') PRIMARY KEY,
    state TEXT NOT NULL CHECK (state IN ('cooling', 'paused')),
    until TEXT CHECK (until IS NULL OR (length(until) BETWEEN 20 AND 40)),
    reason TEXT NOT NULL CHECK (reason IN ('unavailable', 'rate_limited', 'auth_error')),
    changed_at TEXT NOT NULL CHECK (length(changed_at) BETWEEN 20 AND 40),
    CHECK ((state = 'cooling') = (until IS NOT NULL))
) STRICT;

CREATE TABLE task_events (
    task_id TEXT NOT NULL CHECK (length(task_id) = 32 AND task_id NOT GLOB '*[^0-9a-f]*') REFERENCES tasks (task_id) ON DELETE CASCADE,
    sequence INTEGER NOT NULL CHECK (sequence >= 0),
    at TEXT NOT NULL CHECK (length(at) BETWEEN 20 AND 40),
    kind TEXT NOT NULL CHECK (kind IN ('cancel_requested', 'cancelled_by_dependency', 'cancel_after_completion', 'retried', 'abandoned')),
    PRIMARY KEY (task_id, sequence)
) STRICT;
