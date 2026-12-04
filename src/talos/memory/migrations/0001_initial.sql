-- Phase 3 schema. Typed columns with checks on closed values; no free-text column.

CREATE TABLE content (
    digest TEXT NOT NULL CHECK (length(digest) = 64 AND digest NOT GLOB '*[^0-9a-f]*') PRIMARY KEY,
    size INTEGER NOT NULL CHECK (size >= 0),
    removed_at TEXT CHECK (removed_at IS NULL OR (length(removed_at) BETWEEN 20 AND 40))
) STRICT;

CREATE TABLE goals (
    goal_id TEXT NOT NULL CHECK (length(goal_id) = 32 AND goal_id NOT GLOB '*[^0-9a-f]*') PRIMARY KEY,
    owner_id TEXT NOT NULL CHECK (length(owner_id) BETWEEN 1 AND 64 AND owner_id NOT GLOB '*[^a-z0-9_-]*'),
    domain TEXT NOT NULL CHECK (length(domain) BETWEEN 1 AND 64 AND domain NOT GLOB '*[^a-z0-9_-]*'),
    priority INTEGER NOT NULL CHECK (priority >= 0 AND priority <= 9),
    classification TEXT CHECK (classification IS NULL OR classification IN ('public', 'internal', 'confidential', 'restricted')),
    domains TEXT NOT NULL CHECK (length(domains) BETWEEN 1 AND 1024 AND domains NOT GLOB '*[^a-z0-9_,-]*'),
    categories TEXT NOT NULL CHECK (length(categories) BETWEEN 1 AND 1024 AND categories NOT GLOB '*[^a-z0-9_,-]*'),
    text_digest TEXT NOT NULL CHECK (length(text_digest) = 64 AND text_digest NOT GLOB '*[^0-9a-f]*') REFERENCES content (digest),
    created_at TEXT NOT NULL CHECK (length(created_at) BETWEEN 20 AND 40)
) STRICT;

CREATE TABLE tasks (
    task_id TEXT NOT NULL CHECK (length(task_id) = 32 AND task_id NOT GLOB '*[^0-9a-f]*') PRIMARY KEY,
    goal_id TEXT NOT NULL CHECK (length(goal_id) = 32 AND goal_id NOT GLOB '*[^0-9a-f]*') REFERENCES goals (goal_id) ON DELETE CASCADE,
    role TEXT NOT NULL CHECK (length(role) BETWEEN 1 AND 64 AND role NOT GLOB '*[^a-z0-9_-]*'),
    classification TEXT CHECK (classification IS NULL OR classification IN ('public', 'internal', 'confidential', 'restricted')),
    domains TEXT NOT NULL CHECK (length(domains) BETWEEN 1 AND 1024 AND domains NOT GLOB '*[^a-z0-9_,-]*'),
    categories TEXT NOT NULL CHECK (length(categories) BETWEEN 1 AND 1024 AND categories NOT GLOB '*[^a-z0-9_,-]*'),
    requirements_digest TEXT NOT NULL CHECK (length(requirements_digest) = 64 AND requirements_digest NOT GLOB '*[^0-9a-f]*') REFERENCES content (digest),
    criteria_digest TEXT NOT NULL CHECK (length(criteria_digest) = 64 AND criteria_digest NOT GLOB '*[^0-9a-f]*') REFERENCES content (digest),
    state TEXT NOT NULL CHECK (state IN ('pending', 'running', 'draft_ready', 'failed', 'interrupted', 'cancelled')),
    attempt_budget INTEGER NOT NULL CHECK (attempt_budget >= 1 AND attempt_budget <= 10),
    created_at TEXT NOT NULL CHECK (length(created_at) BETWEEN 20 AND 40),
    ended_at TEXT CHECK (ended_at IS NULL OR (length(ended_at) BETWEEN 20 AND 40)),
    CHECK ((state IN ('pending', 'running', 'interrupted')) = (ended_at IS NULL))
) STRICT;

CREATE TABLE dependencies (
    task_id TEXT NOT NULL CHECK (length(task_id) = 32 AND task_id NOT GLOB '*[^0-9a-f]*') REFERENCES tasks (task_id) ON DELETE CASCADE,
    depends_on TEXT NOT NULL CHECK (length(depends_on) = 32 AND depends_on NOT GLOB '*[^0-9a-f]*') REFERENCES tasks (task_id) ON DELETE CASCADE,
    PRIMARY KEY (task_id, depends_on),
    CHECK (task_id <> depends_on)
) STRICT;

CREATE TABLE grants (
    grant_id TEXT NOT NULL CHECK (length(grant_id) BETWEEN 1 AND 64 AND grant_id NOT GLOB '*[^a-z0-9_-]*') PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind IN ('standing', 'exact')),
    domain TEXT NOT NULL CHECK (length(domain) BETWEEN 1 AND 64 AND domain NOT GLOB '*[^a-z0-9_-]*'),
    category TEXT NOT NULL CHECK (length(category) BETWEEN 1 AND 64 AND category NOT GLOB '*[^a-z0-9_-]*'),
    purpose TEXT NOT NULL CHECK (purpose IN ('planning', 'execution', 'review', 'notification')),
    destination_id TEXT NOT NULL CHECK (length(destination_id) BETWEEN 1 AND 64 AND destination_id NOT GLOB '*[^a-z0-9_-]*'),
    expires_at TEXT NOT NULL CHECK (length(expires_at) BETWEEN 20 AND 40),
    content_digest TEXT CHECK (content_digest IS NULL OR (length(content_digest) = 64 AND content_digest NOT GLOB '*[^0-9a-f]*')),
    state TEXT NOT NULL CHECK (state IN ('usable', 'spent', 'revoked')),
    changed_at TEXT NOT NULL CHECK (length(changed_at) BETWEEN 20 AND 40),
    CHECK ((kind = 'exact') = (content_digest IS NOT NULL))
) STRICT;

CREATE TABLE decisions (
    decision_id INTEGER PRIMARY KEY,
    task_id TEXT NOT NULL CHECK (length(task_id) = 32 AND task_id NOT GLOB '*[^0-9a-f]*') REFERENCES tasks (task_id) ON DELETE CASCADE,
    allowed INTEGER NOT NULL CHECK (allowed IN (0, 1)),
    reason TEXT NOT NULL CHECK (reason IN ('allowed', 'invalid_request', 'unknown_destination', 'destination_disabled', 'unknown_classification', 'unknown_domain', 'unknown_category', 'domain_out_of_scope', 'secret_never_disclosed', 'local_only', 'telegram_public_only', 'standing_grant_required', 'exact_grant_required')),
    destination_id TEXT CHECK (destination_id IS NULL OR (length(destination_id) BETWEEN 1 AND 64 AND destination_id NOT GLOB '*[^a-z0-9_-]*')),
    purpose TEXT CHECK (purpose IS NULL OR purpose IN ('planning', 'execution', 'review', 'notification')),
    decided_at TEXT NOT NULL CHECK (length(decided_at) BETWEEN 20 AND 40),
    CHECK ((allowed = 1) = (reason = 'allowed'))
) STRICT;

CREATE TABLE decision_digests (
    decision_id INTEGER NOT NULL REFERENCES decisions (decision_id) ON DELETE CASCADE,
    position INTEGER NOT NULL CHECK (position >= 0),
    digest TEXT NOT NULL CHECK (length(digest) = 64 AND digest NOT GLOB '*[^0-9a-f]*'),
    PRIMARY KEY (decision_id, position)
) STRICT;

CREATE TABLE decision_grants (
    decision_id INTEGER NOT NULL REFERENCES decisions (decision_id) ON DELETE CASCADE,
    grant_id TEXT NOT NULL CHECK (length(grant_id) BETWEEN 1 AND 64 AND grant_id NOT GLOB '*[^a-z0-9_-]*') REFERENCES grants (grant_id),
    consumed INTEGER NOT NULL CHECK (consumed IN (0, 1)),
    PRIMARY KEY (decision_id, grant_id)
) STRICT;

CREATE TABLE executions (
    execution_id TEXT NOT NULL CHECK (length(execution_id) = 32 AND execution_id NOT GLOB '*[^0-9a-f]*') PRIMARY KEY,
    task_id TEXT NOT NULL CHECK (length(task_id) = 32 AND task_id NOT GLOB '*[^0-9a-f]*') REFERENCES tasks (task_id) ON DELETE CASCADE,
    attempt INTEGER NOT NULL CHECK (attempt >= 1),
    destination_id TEXT NOT NULL CHECK (length(destination_id) BETWEEN 1 AND 64 AND destination_id NOT GLOB '*[^a-z0-9_-]*'),
    decision_id INTEGER NOT NULL REFERENCES decisions (decision_id) DEFERRABLE INITIALLY DEFERRED,
    state TEXT NOT NULL CHECK (state IN ('calling', 'finished', 'interrupted')),
    status TEXT CHECK (status IS NULL OR (length(status) BETWEEN 1 AND 64 AND status NOT GLOB '*[^a-z0-9_-]*')),
    dropped_events INTEGER NOT NULL CHECK (dropped_events >= 0),
    started_at TEXT NOT NULL CHECK (length(started_at) BETWEEN 20 AND 40),
    ended_at TEXT CHECK (ended_at IS NULL OR (length(ended_at) BETWEEN 20 AND 40)),
    UNIQUE (task_id, attempt),
    CHECK ((state = 'finished') = (status IS NOT NULL)),
    CHECK ((state = 'calling') = (ended_at IS NULL))
) STRICT;

CREATE UNIQUE INDEX one_open_execution_per_task ON executions (task_id) WHERE state = 'calling';

CREATE TABLE execution_events (
    execution_id TEXT NOT NULL CHECK (length(execution_id) = 32 AND execution_id NOT GLOB '*[^0-9a-f]*') REFERENCES executions (execution_id) ON DELETE CASCADE,
    sequence INTEGER NOT NULL CHECK (sequence >= 0),
    kind TEXT NOT NULL CHECK (kind IN ('started', 'output', 'finished')),
    output_bytes INTEGER CHECK (output_bytes IS NULL OR (output_bytes >= 0)),
    PRIMARY KEY (execution_id, sequence)
) STRICT;

CREATE TABLE artifacts (
    execution_id TEXT NOT NULL CHECK (length(execution_id) = 32 AND execution_id NOT GLOB '*[^0-9a-f]*') PRIMARY KEY REFERENCES executions (execution_id) ON DELETE CASCADE,
    digest TEXT NOT NULL CHECK (length(digest) = 64 AND digest NOT GLOB '*[^0-9a-f]*') REFERENCES content (digest),
    classification TEXT CHECK (classification IS NULL OR classification IN ('public', 'internal', 'confidential', 'restricted')),
    domains TEXT NOT NULL CHECK (length(domains) BETWEEN 1 AND 1024 AND domains NOT GLOB '*[^a-z0-9_,-]*'),
    categories TEXT NOT NULL CHECK (length(categories) BETWEEN 1 AND 1024 AND categories NOT GLOB '*[^a-z0-9_,-]*'),
    created_at TEXT NOT NULL CHECK (length(created_at) BETWEEN 20 AND 40)
) STRICT;

CREATE TABLE artifact_inputs (
    execution_id TEXT NOT NULL CHECK (length(execution_id) = 32 AND execution_id NOT GLOB '*[^0-9a-f]*') REFERENCES artifacts (execution_id) ON DELETE CASCADE,
    position INTEGER NOT NULL CHECK (position >= 0),
    digest TEXT NOT NULL CHECK (length(digest) = 64 AND digest NOT GLOB '*[^0-9a-f]*'),
    PRIMARY KEY (execution_id, position)
) STRICT;

CREATE TABLE observations (
    execution_id TEXT NOT NULL CHECK (length(execution_id) = 32 AND execution_id NOT GLOB '*[^0-9a-f]*') PRIMARY KEY REFERENCES executions (execution_id) ON DELETE CASCADE,
    destination_id TEXT NOT NULL CHECK (length(destination_id) BETWEEN 1 AND 64 AND destination_id NOT GLOB '*[^a-z0-9_-]*'),
    observed_at TEXT NOT NULL CHECK (length(observed_at) BETWEEN 20 AND 40),
    input_tokens INTEGER CHECK (input_tokens IS NULL OR (input_tokens >= 0)),
    output_tokens INTEGER CHECK (output_tokens IS NULL OR (output_tokens >= 0)),
    retry_after_seconds INTEGER CHECK (retry_after_seconds IS NULL OR (retry_after_seconds >= 0))
) STRICT;
