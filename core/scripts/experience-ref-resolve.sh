#!/usr/bin/env bash
# experience-ref-resolve.sh — find an experience record in its owner's store:
# the hypothesis's former, resolved_by, the bound agent, then the team-state
# roster. Read-only. See the .py docstring.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/experience-ref-resolve.py" "$@"
