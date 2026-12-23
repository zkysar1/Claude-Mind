#!/usr/bin/env bash
# IRREDUCIBLY LOCAL -- per-Bash-call latency budget / hook. Keep local: never add MCP or remote-service indirection here.
# Entry sentinel for hook-fire-audit — FIRST executable line, bash-builtin only, fail-open.
{ _HF_DIR="${BASH_SOURCE[0]%/*}/../.." ; [[ -n ${PYTEST_CURRENT_TEST-} ]] || { mkdir -p "$_HF_DIR/core/logs/hook-fires" 2>/dev/null && : > "$_HF_DIR/core/logs/hook-fires/chained-claim-top-gate" 2>/dev/null ; } ; unset _HF_DIR ; } 2>/dev/null || true

# PreToolUse[Bash] hook — WARN (non-blocking advisory) when claim-top is chained behind or after
# another command in one Bash call ( outcome 3). claim-top's verdict is its last line,
# so a long chained read fills the 2,000-character preview and cuts the verdict off (the
# 2026-11-25 / 11-30 spills). The verdict-first fix bounds the effective output, but this guard
# still tells the Body to run claim-top alone. It is an ADVISORY, not a refusal: the call runs.
#
# Thin bash wrapper; the predicate lives in _chained_claim_top_predicate.py (shared with a future
# detective, the piped-wrapper triad's lesson). Escape hatch: CHAINED_CLAIM_TOP_OVERRIDE token.
#
# SAFETY: fail open on ANY error. Never exits non-zero. Empty stdout + exit 0 = approve.

# Leave before _paths.sh when the raw payload cannot hold a claim-top invocation. A superset, so a
# warning is never skipped. The registry entry holds the same needle: change both.
if source "${BASH_SOURCE[0]%/*}/_hook_bash_cheap.sh" 2>/dev/null && hook_bash_cannot_fire 'worker_execute\.py.*claim-top'; then exit 0; fi
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh" 2>/dev/null || exit 0
source "$(cd "$(dirname "$0")" && pwd)/_platform.sh" 2>/dev/null || exit 0
export PROJECT_ROOT

SCRIPT_PATH="$PROJECT_ROOT/core/scripts/chained-claim-top-gate.py"
[ -f "$SCRIPT_PATH" ] || exit 0

python3 "$SCRIPT_PATH" 2>/dev/null
exit 0
