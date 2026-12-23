#!/usr/bin/env bash
# Pending questions grouped (priority_review, fresh_eyes, others) for /respond
# Step 4b, from ONE shape-tolerant read; --user-goals adds the open user goals
# minus question carriers (exit 3 if that store is unreadable). See pq-surface.py.
# Usage: pq-surface.sh [--user-goals]
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/pq-surface.py" "$@"
