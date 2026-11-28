#!/usr/bin/env bash
# compaction-primer.sh: arm the tight-zone boundary primer, or report where compactions landed.
# Always exit 0: never a gate. Called from iteration-close.sh (productivity-check, above the
# ITERATION COMPLETE imperative). See core/scripts/compaction_primer.py for the why ().
set -uo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
python3 "$CORE_ROOT/scripts/compaction_primer.py" "$@" || true
exit 0
