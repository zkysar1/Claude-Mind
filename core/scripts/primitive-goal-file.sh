#!/usr/bin/env bash
# primitive-goal-file.sh: file an Investigate, Idea or Maintain goal from its text.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/primitive-goal-file.py" "$@"
