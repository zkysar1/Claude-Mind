#!/usr/bin/env bash
# replay-batch.sh — draw /replay's batch (Step 1) from the replay-candidate pool
# in code: replay's five rules on record fields, the endpoint's own 7-day skip,
# and a proportional draw across replay_count within each band. Reads only.
# See core/scripts/replay-batch.py for the rules and why each is drawn that way.
#
# Usage: pipeline-read.sh --replay-candidates | replay-batch.sh [--n N] [--routine K]
#            [--category CAT] [--seed S] [--today YYYY-MM-DD]
#        replay-batch.sh --pool FILE [...]
set -euo pipefail
RB_HOME="$(cd "$(dirname "$0")" && pwd)"   # not SCRIPT_DIR: _paths.sh rebinds it (guard-5093)
source "$RB_HOME/_paths.sh"
exec python3 "$RB_HOME/replay-batch.py" "$@"
