#!/usr/bin/env bash
# convention-gap-candidates.sh — /aspirations-evolve 3.5c's mechanical half: rank active
# guardrails, take the top promotion_top_n, drop the already proposed and build each
# convention-step proposal (list, default); or append one (append --guard --target). --help.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/convention-gap-candidates.py" "$@"
