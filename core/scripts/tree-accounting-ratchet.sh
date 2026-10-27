#!/usr/bin/env bash
# tree-accounting-ratchet.sh — advisory ratchet over the knowledge-tree accounting census:
# tree files no index entry names that are not archives, receipts or retirement stubs, plus
# index entries whose body is a stub (). Each is knowledge retrieval cannot reach
# through the index. Prints FRESH when such a file was written recently.
# Exit 0 always unless VERIFY_LEARNING_DRIFT_HARD_GATE=1.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/tree-accounting-ratchet.py" "$@"
