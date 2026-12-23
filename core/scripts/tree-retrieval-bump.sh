#!/usr/bin/env bash
# tree-retrieval-bump.sh — wrapper for tree-retrieval-bump.py (execute digest Step 3).
#
# Sends one `tree-update.sh --batch` that increments retrieval_count on every
# node key given with --keys, and prints one JSON line: bumped (key -> new
# count) and not_found. Exit 0 all bumped, 3 some not_found (the rest bumped),
# 1 refused, 4 reply unreadable (may have landed: do not resend), 2 bad args.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/tree-retrieval-bump.py" "$@"
