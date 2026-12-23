#!/usr/bin/env bash
# Feedback scores: create-aspiration Step 1.5's execution-feedback averages. Thin wrapper — see .py for docs.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/feedback-scores.py" "$@"
