"""Argument errors never echo user-supplied values into operational logs."""

import argparse
import sys
from typing import NoReturn


class SafeParser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        print("invalid_offline_arguments; use --help", file=sys.stderr)
        raise SystemExit(2)
