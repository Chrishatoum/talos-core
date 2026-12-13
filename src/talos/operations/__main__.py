"""Explicit local offline commands; no service activation or network operations."""

import os
import sys
from pathlib import Path

from talos.config import load_installation
from talos.errors import TalosError
from talos.memory.content import ContentStore
from talos.memory.database import Database
from talos.memory.recovery import damaged_content
from talos.operations.backup import backup, generate_key, quarantine
from talos.operations.parser import SafeParser
from talos.operations.paths import directory


def main(argv: list[str] | None = None) -> int:
    parser = SafeParser(description="TALOS offline maintenance (synthetic use only)")
    parser.add_argument("command", choices=("check", "keygen", "backup", "quarantine"))
    parser.add_argument("config", type=Path)
    parser.add_argument("--key", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--source", type=Path)
    parser.add_argument("--release")
    args = parser.parse_args(argv)
    try:
        installation = load_installation(args.config, package_dir=Path(__file__).parents[1])
        roots = installation.roots
        if args.command == "check":
            directory(roots.state)
            database = Database.open(roots.state, migrate=False)
            try:
                if database.pending or damaged_content(
                    database, ContentStore(roots.state / "memory" / "content")
                ):
                    print("maintenance_required")
                    return 1
                print("state_valid; service_readiness_unknown; host_verification_required")
            finally:
                database.close()
            return 0
        if args.key is None or not args.key.is_relative_to(roots.config):
            parser.error("--key must name a private file in the configuration root")
        if args.command == "keygen":
            generate_key(args.key)
        else:
            if args.output is None or args.release is None:
                parser.error("--output and --release are required")
            directory(args.output.parent)
            for root in (roots.code, roots.config, roots.state, roots.vault):
                if args.output.is_relative_to(root) or root.is_relative_to(args.output):
                    parser.error("output must be outside all application roots")
            if args.command == "backup":
                backup(roots.state, args.output, args.key, args.release)
            else:
                if args.source is None:
                    parser.error("--source is required")
                quarantine(args.source, args.output, args.key, args.release)
        print("completed_offline" if args.command != "quarantine" else "sealed_quarantine")
        return 0
    except (TalosError, OSError, ValueError):
        # Neither paths nor exception strings belong in operational output.
        print(
            "offline_operation_failed; inspect_locally; startup_may_be_inhibited", file=sys.stderr
        )
        return 1


if __name__ == "__main__":
    os.umask(0o077)
    raise SystemExit(main())
