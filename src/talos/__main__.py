"""Command line entry point. Phase 0 offers only ``check-config``."""

import argparse
import os
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path

from talos.config import load_installation
from talos.errors import TalosError

_PACKAGE_DIR = Path(__file__).resolve().parent


def main(
    argv: Sequence[str] | None = None,
    *,
    env: Mapping[str, str] | None = None,
    package_dir: Path = _PACKAGE_DIR,
) -> int:
    parser = argparse.ArgumentParser(prog="python -m talos", description="TALOS")
    commands = parser.add_subparsers(dest="command", required=True)
    check = commands.add_parser("check-config", help="validate configuration and storage roots")
    check.add_argument("path", nargs="?", help="config file (default: $TALOS_CONFIG)")
    args = parser.parse_args(argv)

    path = args.path or (os.environ if env is None else env).get("TALOS_CONFIG")
    if not path:
        print("error: pass a config path or set TALOS_CONFIG", file=sys.stderr)
        return 1
    try:
        load_installation(Path(path), package_dir=package_dir)
    except TalosError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    print("configuration OK (layout check only; this is not process isolation)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
