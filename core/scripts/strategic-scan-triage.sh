#!/usr/bin/env bash
# strategic-scan-triage.sh — strategic scan S5's mechanical half: sort, cap and split the
# signals (JSON list on stdin), store LOW in working memory, journal the scan, and print
# the HIGH goal bodies and the MEDIUM scan_context. --help.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/strategic-scan-triage.py" "$@"
