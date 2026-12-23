#!/usr/bin/env bash
# post-edit-debt.sh — respond Step 6.5: classify this turn's edited paths and
# file one knowledge_debt entry per flagged path not already open.
# Usage: echo '[{"path": "...", "summary": "..."}]' | bash core/scripts/post-edit-debt.sh [--dry-run]
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/post-edit-debt.py" "$@"
