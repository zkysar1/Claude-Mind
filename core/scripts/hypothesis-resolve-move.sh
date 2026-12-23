#!/usr/bin/env bash
# hypothesis-resolve-move.sh — /review-hypotheses Step 4.2: build a resolved
# hypothesis's merge record (the horizon's defaults, the dual-classification
# pair, reflected: false) around the model's outcome JSON on stdin, and move it
# with pipeline-move.sh <id> resolved. Usage: echo '<json>' | ... <id> [--dry-run]
# Steps 2.6a / 4.0: ... <id> --expire 2.6a|4.0 expires the record to archived only
# when resolves_by has passed (hypothesis-due-list.py past_resolves_by). No stdin.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/hypothesis-resolve-move.py" "$@"
