-- Owner clearances of destination pauses: who cleared one, when, and what it was (I-041).

CREATE TABLE destination_clearances (
    destination_id TEXT NOT NULL CHECK (length(destination_id) BETWEEN 1 AND 64 AND destination_id NOT GLOB '*[^a-z0-9_-]*'),
    sequence INTEGER NOT NULL CHECK (sequence >= 0),
    cleared_at TEXT NOT NULL CHECK (length(cleared_at) BETWEEN 20 AND 40),
    cleared_by TEXT NOT NULL CHECK (length(cleared_by) BETWEEN 1 AND 64 AND cleared_by NOT GLOB '*[^a-z0-9_-]*'),
    paused_state TEXT NOT NULL CHECK (paused_state IN ('cooling', 'paused')),
    paused_reason TEXT NOT NULL CHECK (paused_reason IN ('unavailable', 'rate_limited', 'auth_error')),
    paused_at TEXT NOT NULL CHECK (length(paused_at) BETWEEN 20 AND 40),
    PRIMARY KEY (destination_id, sequence)
) STRICT;
