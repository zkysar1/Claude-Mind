#!/usr/bin/env bash
# Report-only: list ACTIVE hypotheses whose claim, measurement channel or resolution text names a goal that has completed or
# a deposit that exists (the mirror of hypothesis-terminal-goal-check.sh). Never mutates; see the module docstring.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
exec python3 "$CORE_ROOT/scripts/hypothesis-landed-channel-sweep.py" "$@"
