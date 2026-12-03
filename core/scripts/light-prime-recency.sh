#!/usr/bin/env bash
# light-prime-recency.sh -- the worker light prime's RECENCY half in one call
# (worker-loop Phase -0.5): the reasoning-bank recency window, then the guardrail
# index, each as a SESSION DELTA. The first call of a session prints both reads
# whole; each later call prints only the entries added since, under a line that
# names what was left out and how to read it again (session_seen.py). The
# guardrail read re-prints the CRITICAL core in full every call.
#
# Why: core/config/rationale/worker-cycle-preamble.md, "BYTES, NOT SECONDS".
#
# WHY A COMPOSITION AND NOT A FLAG ON THE READER. reasoning-bank-read.sh is a
# daemon-only wrapper, and a daemon-only wrapper never runs a python script
# (.claude/rules/no-python-cli-fallback.md; the pre-commit gate refuses it). So
# the filter runs here, over the reader's output, the way guardrail-manifest.sh
# runs guardrail_manifest.py over guardrails-read.sh.
#
# FAIL OPEN TOWARD MORE OUTPUT. A filter that fails prints the whole window; a
# read that fails says so and the other read still runs. Exit 1 when either read
# failed, 0 otherwise: Phase -0.5 never lets the prime stop the cycle.
set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=/dev/null
source "$SCRIPT_DIR/_paths.sh"

rc=0
# Captured, then rc-checked: piping the reader into the filter would hand the
# pipe's exit code back instead of the reader's (guard-1150 / guard-696).
if out="$(bash "$SCRIPT_DIR/reasoning-bank-read.sh" --recent)"; then
    if shown="$(printf '%s\n' "$out" | python3 "$SCRIPT_DIR/session_seen.py" filter-json \
            --kind reasoning-bank --reread 'bash core/scripts/reasoning-bank-read.sh --id <id>')"; then
        printf '%s\n' "$shown"
    else
        echo "[light-prime-recency] the session filter failed; printing the whole recency window." >&2
        printf '%s\n' "$out"
    fi
else
    rc=1
    echo "[light-prime-recency] reasoning-bank-read.sh --recent FAILED; its diagnostics are above. The guardrail read still runs." >&2
fi

if ! bash "$SCRIPT_DIR/guardrail-manifest.sh" --session-delta; then
    rc=1
    echo "[light-prime-recency] guardrail-manifest.sh --session-delta FAILED; its diagnostics are above." >&2
fi
exit "$rc"
