#!/usr/bin/env bash
# evolve-meta-inputs.sh — aspirations-evolve Step 0.7's two decided inputs as one
# JSON object: the HIGH active rows of agents/<agent>/weakness-report.yaml and
# whether the A/A noise check is needed (from meta-experiment.sh list); with
# --context, also the step's six fixed reads under `context` (an unread one is
# null). Reads only. Exit 0 read; 1 a source unreadable (named in `errors`); 2 usage.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/evolve-meta-inputs.py" "$@"
