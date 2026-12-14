"""Interactive browser demo with disposable, synthetic Phase 7 state."""

import asyncio
import contextlib
import sys
import threading
import webbrowser

from talos.command.inbox import PrivateInbox
from tests.serve_world import installation, query, running, short_layout


async def demo() -> None:
    if not sys.stdout.isatty():
        raise SystemExit("Open this demo in a private terminal.")
    with short_layout() as layout, PrivateInbox(layout.state, port=0) as server:
        async with running(installation(layout)) as run:
            run.transport.type_message("/task Plan a practice week for two sample exams")
            await run.until(
                lambda: bool(
                    query(run, "SELECT 1 FROM tasks WHERE wait_reason='awaiting_approval'")
                )
            )
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                url = f"http://{server.host}/"
                print("TALOS · Offline practice inbox", url)
                print("Paste this temporary key into the page", server.key)
                print("Press Ctrl+C to close the demo. All sample changes are temporary.")
                webbrowser.open(url)
                await asyncio.Event().wait()
            finally:
                await asyncio.to_thread(server.shutdown)
                thread.join()


if __name__ == "__main__":
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(demo())
