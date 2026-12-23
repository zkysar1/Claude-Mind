#!/usr/bin/env bash
# Stranded Claim Sweep — thin wrapper for stranded-claim-sweep.py.
# See the .py header for the protocol and  for the rationale.
#
# Usage:
#   bash core/scripts/stranded-claim-sweep.sh              # dry-run
#   bash core/scripts/stranded-claim-sweep.sh --apply      # release stranded
#   bash core/scripts/stranded-claim-sweep.sh --stale-minutes 10 --apply
#
# SILENCE IS NEVER A CLEAN NO-OP (): the .py prints its whole result on every exit
# path, so a run that exits non-zero OR prints nothing did not finish. This wrapper prints the
# sweep's stdout and stderr as one stream, then a loud DID NOT COMPLETE line in either case, and
# exits with the sweep's own rc (a silent rc-0 run still exits 0). The line comes from an EXIT
# trap, so a setup step that dies under set -e (_paths.sh, the cd) raises it too. This test was
# typed shell in aspirations/SKILL.md Phase -0.5c.1, which no test ran;
# test_stranded_claim_sweep_wrapper.py runs it here.
set -euo pipefail
out=""
_did_not_complete() {
    local rc=$?
    { [ $rc -eq 0 ] && [ -n "$out" ]; } || echo "[stranded-claim-sweep] DID NOT COMPLETE (rc=$rc, bytes=${#out}) — it always prints on every exit path, so this is NOT scanned=0: stranded claims were NOT released this iteration. Re-run it alone before trusting any claim state, and check this agent's outstanding-claim count."
}
trap _did_not_complete EXIT
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
rc=0
out=$(python3 "$CORE_ROOT/scripts/stranded-claim-sweep.py" "$@" 2>&1) || rc=$?
printf '%s\n' "$out"
exit "$rc"
