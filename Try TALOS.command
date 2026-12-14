#!/bin/sh
set -eu
cd "$(dirname "$0")"
export PYTHONPATH="$PWD/src:$PWD"
if [ -x .venv/bin/python ]; then
  exec .venv/bin/python -m tests.tools.phone_demo
fi
if [ -x ../talos-core/.venv/bin/python ]; then
  exec ../talos-core/.venv/bin/python -m tests.tools.phone_demo
fi
exec uv run --offline --frozen python -m tests.tools.phone_demo
