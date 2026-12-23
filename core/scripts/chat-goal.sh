#!/usr/bin/env bash
# chat-goal.sh: file a chat-goal lane goal (file) or count the lane's adoption (census).
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/chat-goal.py" "$@"
