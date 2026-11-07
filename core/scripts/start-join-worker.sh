#!/usr/bin/env bash
# start-join-worker.sh — /start's cross-box join-as-worker steps (CW-pre..CW2) as one call
# ().
#
# Called by /start when the runner-claim verdict is join-as-worker, and safe to call again
# by itself when a /start turn ended part-way through the worker steps. It checks first,
# and writes nothing unless the reducer is live on ANOTHER machine and agent-mode is
# autonomous. Then it removes the three reducer-shaped files, binds the session, checks
# for a SID collision, initializes the box, force-freshens the working memory (adopting a
# three-way mirror), and writes the worker manifest and the telemetry. Steps, order and
# exit codes: start_join_worker.py. The caller then runs Skill(worker-loop).
#
# Usage: start-join-worker.sh [--agent <name>] [--sid <SID>]
#   --agent  default $MIND_AGENT
#   --sid    default $MIND_SID
# Exit: 0 joined · 2 usage · 3 HALT before any write · 4 HALT after a write.
# Runs for minutes (init-mind.sh): give the Bash call a 600000 ms timeout.
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=/dev/null
source "$SCRIPT_DIR/_paths.sh"
PYTHONPATH="$SCRIPT_DIR${PYTHONPATH:+:$PYTHONPATH}" exec python3 "$SCRIPT_DIR/start_join_worker.py" "$@"
