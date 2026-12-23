#!/usr/bin/env bash
# decompose-stamp.sh — /decompose Step 5's mechanical half: stamp the model's sub-goals
# (JSON list on stdin) with id, depth, parent, origin signal, streaks, sequential
# blocked_by and closes_knowledge_debt, after checking the generation rules. --help.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/decompose-stamp.py" "$@"
