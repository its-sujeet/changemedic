#!/usr/bin/env bash
# Promotion gate: may this capsule ship?
#
#   ./scripts/gate.sh data/capsules/inc-20261030-195614-e1aa
#   ./scripts/gate.sh data/capsules/<id> --json
#
# Exit 0 = open, 1 = blocked, 2 = not a capsule. Wired into CI and usable by a
# human before promoting a release.
set -euo pipefail
cd "$(dirname "$0")/.."

PY="${PY:-.venv/bin/python}"
if [[ ! -x "$PY" ]]; then
  PY="python3"
fi

PYTHONPATH="services/changemedic-api${PYTHONPATH:+:$PYTHONPATH}" exec "$PY" -m changemedic.gate "$@"
