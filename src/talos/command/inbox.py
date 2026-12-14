"""Optional private review UI. Loopback only, with a separate ephemeral access key."""

import argparse
import hmac
import json
import secrets
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

from talos.command import control
from talos.config import load_installation
from talos.errors import ConflictError, StateError, TalosError

ADDRESS = "127.0.0.1"
_ALLOWED = frozenset(
    {
        "review_cards",
        "draft_card",
        "sharing_card",
        "draft_confirm",
        "draft_approve",
        "draft_reject",
        "disclosure_approve",
        "disclosure_reject",
    }
)


def perform(state: Path, data: object) -> dict[str, Any]:
    request = control.validate(data)
    if request["type"] not in _ALLOWED or request.get("override"):
        raise ConflictError("action unavailable")
    try:
        response = control.request(state, request)
    except StateError:
        raise ConflictError("private inbox unavailable") from None
    if not response or not response.get("ok"):
        raise ConflictError("refresh the private inbox")
    return response


class PrivateInbox(HTTPServer):
    def __init__(self, state: Path, port: int = 8765) -> None:
        self.state = state
        self.key = secrets.token_urlsafe(24)
        super().__init__((ADDRESS, port), Handler)
        self.host = f"{ADDRESS}:{self.server_port}"

    def handle_error(self, request: object, client_address: object) -> None:
        # Never include the request or authorization headers in logs.
        print("A local review connection ended unexpectedly.", file=sys.stderr)


class Handler(BaseHTTPRequestHandler):
    server: PrivateInbox

    def setup(self) -> None:
        self.request.settimeout(5)
        super().setup()

    def log_message(self, format: str, *args: object) -> None:
        pass

    def _send(self, status: int, body: bytes = b"", *, page: bool = False) -> None:
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8" if page else "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
            "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
        )
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        if self.headers.get("Host") != self.server.host or self.path != "/":
            self._send(404)
            return
        self._send(200, Path(__file__).with_name("inbox.html").read_bytes(), page=True)

    def do_POST(self) -> None:
        if (
            self.path != "/review"
            or self.headers.get("Host") != self.server.host
            or self.headers.get("Origin") != "http://" + self.server.host
            or self.headers.get("Content-Type") != "application/json"
            or not hmac.compare_digest(
                self.headers.get("Authorization", "").encode(),
                ("Bearer " + self.server.key).encode(),
            )
        ):
            self._send(403)
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= control.MAX_REQUEST:
                raise ValueError
            reply = perform(self.server.state, json.loads(self.rfile.read(size)))
        except (ValueError, RecursionError, TalosError, OSError):
            self._send(409)
            return
        self._send(200, json.dumps(reply).encode())


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    args = parser.parse_args()
    if not sys.stdout.isatty():
        parser.error("Open in a private terminal.")
    try:
        installation = load_installation(
            args.config, package_dir=Path(__file__).resolve().parents[1]
        )
        state = installation.roots.state
        if not installation.config.owner_id:
            parser.error("Set an owner first.")
        perform(state, {"type": "review_cards"})
        with PrivateInbox(state) as server:
            print(f"Open http://{server.host} in a private browser window.")
            print("Private access key (never send to Telegram)", server.key)
            print("Press Ctrl+C to close the inbox and invalidate this key.")
            server.serve_forever()
    except KeyboardInterrupt:
        return
    except (OSError, TalosError):
        parser.error("Start the updated TALOS service first and check local port 8765 is free.")


if __name__ == "__main__":
    main()
