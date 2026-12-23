#!/usr/bin/env bash
# wm-entry-check.sh — the loop's Phase -1 working-memory test: one line of JSON
# (needs_init, slot counts) instead of the whole working memory.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/wm-entry-check.py" "$@"
