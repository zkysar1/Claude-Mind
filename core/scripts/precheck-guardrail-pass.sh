#!/usr/bin/env bash
# precheck-guardrail-pass.sh: precheck Phase 0.5a (guardrail count, streak alerts, diary pair) in one call.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/precheck-guardrail-pass.py" "$@"
