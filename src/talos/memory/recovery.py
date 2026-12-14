"""Open the state, tidy what a crash left behind and report what was interrupted.

Nothing here runs work again, returns a grant or marks anything successful. An attempt that
was ``calling`` when TALOS stopped may or may not have run and read its input.
"""

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from talos.memory.content import ContentStore
from talos.memory.database import Database
from talos.memory.grants import SqliteGrantStore
from talos.memory.journal import SqliteJournal
from talos.memory.records import Records, timestamp
from talos.sentinel.authorizer import Clock, utc_now


@dataclass(frozen=True)
class Memory:
    database: Database
    content: ContentStore
    records: Records
    grants: SqliteGrantStore
    journal: SqliteJournal

    def close(self) -> None:
        self.database.close()


def open_memory(
    state_root: Path,
    clock: Clock = utc_now,
    *,
    cleanup: Callable[[str], None] | None = None,
) -> Memory:
    """Open the database, remove unfinished and unreferenced content files, then reconcile."""
    database = Database.open(state_root)
    try:
        content = ContentStore(state_root / "memory" / "content")
        if cleanup is not None:
            for (goal_id,) in database.query(
                "SELECT goal_id FROM workspace_cleanups ORDER BY goal_id"
            ):
                cleanup(str(goal_id))
                with database.transaction():
                    database.execute(
                        "DELETE FROM workspace_cleanups WHERE goal_id = ?", (str(goal_id),)
                    )
        content.remove_unfinished()
        present = {
            str(row[0])
            for row in database.query("SELECT digest FROM content WHERE removed_at IS NULL")
        }
        for digest in content.digests():
            if digest not in present:
                content.remove(digest)
        reconcile(database, clock)
        return Memory(
            database,
            content,
            Records(database, content, clock),
            SqliteGrantStore(database, clock),
            SqliteJournal(database, content, clock),
        )
    except BaseException:
        database.close()
        raise


def reconcile(database: Database, clock: Clock) -> int:
    """Mark every unfinished attempt and its task interrupted. Returns the attempts marked.

    One transaction, and repeating it changes nothing.
    """
    with database.transaction():
        marked = database.execute(
            "UPDATE executions SET state = 'interrupted', ended_at = ? WHERE state = 'calling'",
            (timestamp(clock),),
        )
        # The owner already asked to cancel these, so they settle as cancelled. The attempt
        # record stays interrupted: it may have reached the worker.
        database.execute(
            "UPDATE tasks SET state = 'cancelled', ended_at = ?, ready_since = NULL"
            " WHERE state = 'running' AND cancel_requested_at IS NOT NULL",
            (timestamp(clock),),
        )
        database.execute("UPDATE tasks SET state = 'interrupted' WHERE state = 'running'")
        return marked


def damaged_content(database: Database, content: ContentStore) -> tuple[str, ...]:
    """Digests of stored content that is missing or no longer matches. Never deletes."""
    rows = database.query("SELECT digest FROM content WHERE removed_at IS NULL ORDER BY digest")
    return tuple(str(row[0]) for row in rows if not content.intact(str(row[0])))
