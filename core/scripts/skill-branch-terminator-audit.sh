#!/usr/bin/env bash
# Find steps in SKILL.md files that end in text instead of a tool call. Thin wrapper — see skill-branch-terminator-audit.py for docs.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/skill-branch-terminator-audit.py" "$@"
