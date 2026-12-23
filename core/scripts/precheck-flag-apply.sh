#!/usr/bin/env bash
# precheck-flag-apply.sh: file the goals precheck Phase 0.5.0's run-all flags ask for
# (temp drain, cycles, accuracy), deduped on origin_signal. Stdin: the run-all JSON.
# Usage: bash core/scripts/precheck-eval.sh run-all --apply | bash core/scripts/precheck-flag-apply.sh
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/precheck-flag-apply.py" "$@"
