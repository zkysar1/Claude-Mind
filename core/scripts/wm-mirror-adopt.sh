#!/usr/bin/env bash
# wm-mirror-adopt.sh — /start CW1a-adopt as one call ().
#
# Called by /start CW1a when its pull exits CW1A_FRESH_RC=3 (the box's
# agents/<agent>/session/working-memory.yaml mirror differs from its manifest
# baseline, so the conflict-guarded pull skipped it). Classifies the mirror,
# HALTs unless it is THREE-WAY or a provable stale copy of a retained store
# version, archives it with a RECEIPT, adopts the store copy, and verifies by
# an independent read-back. Decision logic and exit codes: wm_mirror_adopt.py.
#
# Usage: wm-mirror-adopt.sh [--agent <name>] [--check]
#   --agent  default $MIND_AGENT
#   --check  classify only; writes nothing (the read-only census mode)
# Exit: 0 adopted+verified or already in sync · 2 usage · 3 HALT (nothing
# changed) · 4 a step failed after the decision.
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=/dev/null
source "$SCRIPT_DIR/_paths.sh"
PYTHONPATH="$SCRIPT_DIR${PYTHONPATH:+:$PYTHONPATH}" exec python3 "$SCRIPT_DIR/wm_mirror_adopt.py" "$@"
