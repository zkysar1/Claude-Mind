#!/usr/bin/env bash
# Compute and store the agent's competence, the metric curriculum gates read. Thin wrapper — see competence-assess.py for docs.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
exec python3 "$CORE_ROOT/scripts/competence-assess.py" "$@"
