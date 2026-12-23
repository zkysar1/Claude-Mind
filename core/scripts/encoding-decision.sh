#!/usr/bin/env bash
# encoding-decision.sh — aspirations-state-update Step 8: the encode-or-skip
# decision for one goal (investigation obligation, force_tree_encoding
# sentinel, structural skip) and its E13 chunks from sensory_buffer.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/encoding-decision.py" "$@"
