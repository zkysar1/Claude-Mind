#!/usr/bin/env bash
# Emit the guardrail index as a grouped ID MANIFEST — 100% id coverage, no rule text.
#
# Replaces `guardrails-read.sh --summary` at the two hot-path callers that need
# id COVERAGE rather than rule TEXT (prime, worker-loop). Measured 2026-08-19:
# 467,777 B -> 52,258 B over the same 4,099 records (88.8% smaller). Rule text is
# re-fetched on demand via the already-documented expand path:
#   guardrails-read.sh --id guard-NNN      (one rule, in full)
#   guardrails-read.sh --category <cat>    (a whole lane)
# Rationale + the measurement that rejected per-line compression: guardrail_manifest.py
#
# Usage: guardrail-manifest.sh [--stats] [--assert-total N] [--critical-only | --session-delta]
#   --critical-only emits just the CRITICAL always-load core (rule text in full), so
#   a caller that does not need the whole-corpus index pays a cost that does not grow
#   with the corpus. The post-compaction re-prime of an observer session is the first
#   such caller (). It refuses, rc 2, when the core is unavailable.
#   --session-delta is the worker light prime's re-entry read: the default payload once
#   per session, then the CRITICAL core plus only the rules added since (session_seen.py).
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=/dev/null
source "$SCRIPT_DIR/_paths.sh"

# Capture into a variable, THEN check rc. Piping guardrails-read.sh directly into
# the transformer would replace its exit code with the pipe's (guard-1150/guard-696),
# turning a daemon failure into a confident empty manifest.
#
# NO `2>&1` HERE, AND DO NOT ADD ONE (guard-1963 / guard-659 / guard-1675). $SUMMARY
# is a PAYLOAD another program parses, so merging stderr into it poisons the parse.
# This is not theoretical: _runtime.sh emits `[runtime] WARNING: daemon is running
# stale code ...` to stderr while the call still returns rc=0 — a state that arises
# immediately after every framework commit. Measured 2026-08-19 with a positive control
# (zeta,  fresh-eyes): with 2>&1 the warning lands first, the
# transformer sees a leading unparseable line with no record above it, and REFUSES with
# rc=2 — so prime and worker-loop get NO guardrail index at all. Worse than the byte
# cost this script exists to remove.
#
# `2>/dev/null` is NOT the alternative — that is the trap guard-659's own refinement
# names: it keeps the payload clean by making a LOUD REFUSAL INVISIBLE. Leave stderr
# alone. Diagnostics reach the caller's terminal unmerged, and the rc check below is
# what decides.
SUMMARY=""
if ! SUMMARY="$(bash "$SCRIPT_DIR/guardrails-read.sh" --summary)"; then
    echo "[guardrail-manifest] guardrails-read.sh --summary FAILED — not emitting a manifest. Its own diagnostics are on stderr above, unmerged." >&2
    exit 1
fi

if [ -z "$SUMMARY" ]; then
    # A world with no rule yet is not a failed read. In a local world the store IS this
    # file, and init-world.sh creates it empty. No byte in it settles it only while nothing
    # ever wrote the store: each write leaves a snapshot and a changelog row, so a store that
    # held rules and lost them still refuses. Under own-cloud the file is only a mirror and
    # settles nothing. The storage layer is asked, because an agent's shell does not carry
    # STORAGE_BACKEND there. A caller that asserts a total is refused too. With no
    # WORLD_DIR the path would name a file at the filesystem root, which settles nothing.
    STORE="${WORLD_DIR:-}/guardrails.jsonl"
    if [[ -n "${WORLD_DIR:-}" && -f "$STORE" && ! -s "$STORE" && " $*" != *" --assert"* \
          && ! -e "$WORLD_DIR/.history/snapshots/guardrails.jsonl" ]] \
       && ! grep -qs '"file": "guardrails.jsonl"' "$WORLD_DIR/changelog.jsonl" \
       && python3 -c 'import sys; sys.path.insert(0, sys.argv[1]); from storage_backend import get_backend, LocalBackend; sys.exit(not isinstance(get_backend(), LocalBackend))' "$SCRIPT_DIR" 2>/dev/null; then
        echo "GUARDRAILS: none yet. This world's store is there and holds no rule."
        exit 0
    fi
    echo "[guardrail-manifest] guardrails-read.sh --summary returned EMPTY with rc=0 — refusing to emit an empty manifest (an empty index reads as healthy downstream)." >&2
    exit 1
fi

# CRITICAL always-load core (): fetch the few severity=CRITICAL
# records IN FULL and hand them to the transformer, which renders them whole
# ABOVE the id manifest. Their admission rule (prime-store-load-budget.md) is
# that the trigger zone is NOT self-announcing — the one class the id manifest
# plus expand-on-demand structurally cannot cover. ADDITIVE and fail-open: any
# failure here degrades to the plain manifest (yesterday's shape) with a
# stderr warn — never block the index over its enhancement. Same capture
# discipline as SUMMARY above (guard-1150: no pipe, no 2>&1 into the payload).
CRIT_ARGS=()
CRIT_JSON=""
if CRIT_JSON="$(bash "$SCRIPT_DIR/guardrails-read.sh" --severity CRITICAL)" \
        && [ -n "$CRIT_JSON" ]; then
    CRIT_FILE="$(mktemp)"
    trap 'rm -f "$CRIT_FILE"' EXIT
    printf '%s\n' "$CRIT_JSON" > "$CRIT_FILE"
    CRIT_ARGS=(--critical-json-file "$CRIT_FILE")
else
    echo "[guardrail-manifest] WARN: severity=CRITICAL fetch failed or empty — emitting the id manifest without the CRITICAL-full section." >&2
fi

printf '%s\n' "$SUMMARY" | python3 "$SCRIPT_DIR/guardrail_manifest.py" "${CRIT_ARGS[@]+"${CRIT_ARGS[@]}"}" "$@"
