#!/usr/bin/env bash
# tool-result-surprise.sh — /respond Sub-step 7.5e's mechanical half: score tool-result
# contradictions (JSON list on stdin), drop those below surprise 6, append knowledge_debt
# and sensory_buffer entries and the diary line. Fail-open, exit 0. --help.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/tool-result-surprise.py" "$@"
