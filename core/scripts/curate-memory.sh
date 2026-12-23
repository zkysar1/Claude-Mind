#!/usr/bin/env bash
# The mechanical half of /aspirations-curate-memory. `triage` pulls the
# guardrail and reasoning-bank retire candidates with their full records,
# live doc references (guard-707) and pre-decisions; `apply` writes the
# model's RETIRE/KEEP/REVISE/SKIP decisions (JSON on stdin), the curation-log
# batch and the journal line. See curate-memory.py for the contract.
# Usage: bash core/scripts/curate-memory.sh triage [--limit N]
#        bash core/scripts/curate-memory.sh apply [--dry-run] [--goal ID] < decisions.json
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/curate-memory.py" "$@"
