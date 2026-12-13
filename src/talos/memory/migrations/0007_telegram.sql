-- Phase 7: messaging rows hold ids, closed values, counts and times only.

-- Replies and notifications: a template from a closed set (checked in Python) and its
-- parameters. Text is rendered when the row is delivered and is never stored.
CREATE TABLE telegram_outbox (
    outbox_id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id INTEGER NOT NULL CHECK (chat_id != 0),
    template TEXT NOT NULL CHECK (length(template) BETWEEN 1 AND 40 AND template NOT GLOB '*[^a-z_]*'),
    params TEXT NOT NULL CHECK (length(params) <= 4096 AND json_valid(params)),
    created_at TEXT NOT NULL CHECK (length(created_at) BETWEEN 20 AND 40),
    sent_at TEXT CHECK (sent_at IS NULL OR length(sent_at) BETWEEN 20 AND 40),
    failed_at TEXT CHECK (failed_at IS NULL OR length(failed_at) BETWEEN 20 AND 40),
    attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    CHECK (sent_at IS NULL OR failed_at IS NULL)
) STRICT;

CREATE INDEX telegram_outbox_pending ON telegram_outbox (outbox_id)
    WHERE sent_at IS NULL AND failed_at IS NULL;

CREATE TABLE telegram_updates_v7 (
    update_id INTEGER NOT NULL PRIMARY KEY CHECK (update_id >= 0),
    kind TEXT NOT NULL CHECK (kind IN ('message', 'callback', 'ignored')),
    outcome TEXT NOT NULL CHECK (outcome IN ('handled', 'refused', 'error', 'ignored')),
    reply_id INTEGER REFERENCES telegram_outbox (outbox_id) ON DELETE SET NULL,
    received_at TEXT NOT NULL CHECK (length(received_at) BETWEEN 20 AND 40)
) STRICT;

INSERT INTO telegram_updates_v7 (update_id, kind, outcome, received_at)
    SELECT update_id, kind, 'handled', received_at FROM telegram_updates;

DROP TABLE telegram_updates;
ALTER TABLE telegram_updates_v7 RENAME TO telegram_updates;

CREATE TABLE telegram_state (
    singleton INTEGER NOT NULL PRIMARY KEY CHECK (singleton = 1),
    next_offset INTEGER NOT NULL DEFAULT 0 CHECK (next_offset >= 0),
    paused INTEGER NOT NULL DEFAULT 0 CHECK (paused IN (0, 1)),
    paused_at TEXT CHECK (paused_at IS NULL OR length(paused_at) BETWEEN 20 AND 40),
    paused_by TEXT CHECK (paused_by IS NULL OR paused_by IN ('telegram', 'local')),
    restored_notice INTEGER NOT NULL DEFAULT 0 CHECK (restored_notice IN (0, 1)),
    CHECK ((paused = 1) = (paused_at IS NOT NULL)),
    CHECK ((paused = 1) = (paused_by IS NOT NULL))
) STRICT;

INSERT INTO telegram_state (singleton) VALUES (1);

CREATE TABLE telegram_notified (
    task_id TEXT NOT NULL PRIMARY KEY CHECK (length(task_id) = 32 AND task_id NOT GLOB '*[^0-9a-f]*')
        REFERENCES tasks (task_id) ON DELETE CASCADE,
    status TEXT NOT NULL CHECK (length(status) BETWEEN 1 AND 40 AND status NOT GLOB '*[^a-z_]*'),
    notified_at TEXT NOT NULL CHECK (length(notified_at) BETWEEN 20 AND 40)
) STRICT;

ALTER TABLE review_requests ADD COLUMN presented_locally_at TEXT
    CHECK (presented_locally_at IS NULL OR length(presented_locally_at) BETWEEN 20 AND 40);
