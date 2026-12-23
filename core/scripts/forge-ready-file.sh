#!/usr/bin/env bash
# forge-ready-file.sh: file the "Forge skill" goal for a forge-ready gap (gate, dedup, add, read-back, evolution log).
# Usage: forge-ready-file.sh --gap-id G --procedure-name N --source world|agent --asp-id A --details T --trigger-reason R [--gate-checked]
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/forge-ready-file.py" "$@"
