#!/usr/bin/env bash
# Insight-trigger scan for /aspirations-select: actionable and stale cross-agent
# findings on our goals. See insight-trigger-scan.py.
# Usage: insight-trigger-scan.sh [--since 24h] [--ack-stale] [--board-file F] [--status-file F]
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/insight-trigger-scan.py" "$@"
