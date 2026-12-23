#!/usr/bin/env bash
# consolidation-journal.sh — aspirations-consolidate Steps 3-4: the
# "## Consolidation" journal entry and the working-memory archive, from one
# working-memory read, appended to today's journal day file.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/consolidation-journal.py" "$@"
