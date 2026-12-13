CREATE TABLE telegram_updates (
    update_id INTEGER NOT NULL PRIMARY KEY CHECK (update_id >= 0),
    user_id INTEGER NOT NULL CHECK (user_id >= 0),
    chat_id INTEGER NOT NULL CHECK (chat_id != 0),
    kind TEXT NOT NULL CHECK (kind IN ('message', 'callback')),
    received_at TEXT NOT NULL CHECK (length(received_at) BETWEEN 20 AND 40)
) STRICT;
