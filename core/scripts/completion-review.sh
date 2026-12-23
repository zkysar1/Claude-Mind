#!/usr/bin/env bash
# completion-review.sh — mechanical half of /aspirations-complete-review.
# Usage: completion-review.sh scan <asp-id> [--source world|agent]
#        completion-review.sh emit-learning <asp-id> [--source world|agent] [--dry-run]
# See completion-review.py for the routes and exit codes.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/completion-review.py" "$@"
