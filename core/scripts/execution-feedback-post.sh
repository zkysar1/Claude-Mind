#!/usr/bin/env bash
# execution-feedback-post.sh: post a cross-agent execution-feedback rating (state-update Step 8.11).
# Usage: execution-feedback-post.sh --goal-id G --clarity N --scope N --verify N --friction low|medium|high [--notes T] [--dry-run]
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/execution-feedback-post.py" "$@"
