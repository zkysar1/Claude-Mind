#!/usr/bin/env bash
# skill-gap-record.sh — register a new skill gap in meta/skill-gaps.yaml, count a new
# encounter of an existing one, or look up the nearest ones. One JSON object on stdin;
# one JSON verdict line out
# (found | registered | incremented | unconfirmed | failed | refused). Usage and exit codes:
# the docstring of skill-gap-record.py. Rationale: core/config/rationale/forge-gap-write.md
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/skill-gap-record.py" "$@"
