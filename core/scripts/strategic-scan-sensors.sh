#!/usr/bin/env bash
# strategic-scan-sensors.sh — the recurring sensors strategic-scan Phase S1
# reads (achievedCount >= 2, newest genuine achievement first, cap 10), chosen
# from the full aspirations compact instead of by the model. --fleet adds each
# sensor's mine/fleet record census across every agent store and its newest
# entries fleet-wide ().
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/strategic-scan-sensors.py" "$@"
