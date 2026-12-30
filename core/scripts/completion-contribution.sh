#!/usr/bin/env bash
# completion-contribution.sh: render the completion report's Contribution section from the
# Phase 2 values (JSON on stdin, or the gather's index.json). Prints nothing when the section is omitted.
# Usage: echo '<phase-2 json>' | completion-contribution.sh [--json]
#        completion-contribution.sh --gather <gather dir> [--outcome-summary TEXT] [--fill] [--json]
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/completion-contribution.py" "$@"
