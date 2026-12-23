#!/usr/bin/env bash
# skill-curation-plan.sh — aspirations-evolve Step 9.5 in one call: plan (and with --file, file)
# the RETIRE / IMPROVE goals for underperforming forged skills, deduped. --help.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/skill-curation-plan.py" "$@"
