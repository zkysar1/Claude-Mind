#!/usr/bin/env bash
# lesson-dedup-probe.sh: two-axis (subject + mechanism) dedup probe for lesson candidates.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/lesson-dedup-probe.py" "$@"
