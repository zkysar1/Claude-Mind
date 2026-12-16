#!/usr/bin/env bash
# IRREDUCIBLY LOCAL -- per-Bash-call latency budget / hook / session-state critical path. Keep local: never add MCP or remote-service indirection here (a localhost daemon hop, where already present, is the maximum).
# StopFailure hook — crash recovery breadcrumb for an API-error turn end
#
# Fires when a turn ends on an API error (rate limit, overload, 5xx, auth,
# billing, max_output_tokens, ...). NOT a context-window signal: the payload's
# error.error_type is what gets recorded (see the crash-marker write below).
# StopFailure is NOTIFICATION-ONLY: stdout and exit code are ignored.
# Cannot block the stop — but can save state for the next session to detect.
#
# Writes <agent>/session/crash-marker so /boot can report the abnormal shutdown.
# When the error is a provider usage-limit rejection it also records the reset on the
# Body's liveness carrier (body_block_stamp.py, ).

# Launch ledger (): count this firing before anything that can fail (see _hook_launch_count.sh).
{ source "${BASH_SOURCE[0]%/*}/_hook_launch_count.sh" && hook_launch_count StopFailure stop-failure-hook; } 2>/dev/null || true
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
source "$CORE_ROOT/scripts/_hook_stdin.sh"
cd "$PROJECT_ROOT"

# --- Read stdin ---
# Bounded (, rb-1568). The StopFailure grant is 5 s, so the ceiling is 3: the trip path (two python spawns and the housekeeping
# loop below) still fits inside the grant. On a trip STDIN_JSON is empty: no SID, no agent, no crash marker.
hook_stdin_read STDIN_JSON 3

# --- Resolve agent (same pattern as stop-hook.sh) ---
HOOK_SID=$(printf '%s' "$STDIN_JSON" | python3 -c "import sys,json; print(json.load(sys.stdin).get('session_id',''))" 2>/dev/null || echo "")
HOOK_AGENT=""
# Phase 2.6 binding (preferred): agents/<name>/sessions/<SID>/binding.yaml.
# Without this check, crash markers are never written for Phase 2.6 sessions
# whose .active-agent-<SID> form was retired by /start --retire-legacy —
# /boot would report a "clean shutdown" after a context-exhaustion crash.
# Matches the stop-hook.sh fix (ff6e71c6).
if [ -n "$HOOK_SID" ]; then
    for _BF in "$PROJECT_ROOT/${AGENTS_PARENT_DIR}"/*/sessions/"$HOOK_SID"/binding.yaml; do
        [ -f "$_BF" ] || continue
        _BD="${_BF%/sessions/*}"
        HOOK_AGENT="${_BD##*/}"
        break
    done
fi
# Legacy fallback: pre-Phase-2.6 .active-agent-<SID> file at PROJECT_ROOT.
if [ -z "$HOOK_AGENT" ] && [ -n "$HOOK_SID" ] && [ -f "$PROJECT_ROOT/.active-agent-$HOOK_SID" ]; then
    HOOK_AGENT=$(cat "$PROJECT_ROOT/.active-agent-$HOOK_SID" 2>/dev/null | tr -d '\r\n')
fi

# Do NOT fall back to $AGENT_NAME from _paths.sh — it resolves via
# MIND_AGENT env, which may be unset at hook time. Historically a
# shared-file fallback caused cross-agent contamination (rb-386); writing
# this session's crash-marker to another agent's session dir is the same
# class of bug. If HOOK_AGENT stays empty, the `if [ -n "$HOOK_AGENT" ]`
# guard below skips the crash-marker write entirely — a missed breadcrumb
# is better than a false breadcrumb. Paired with the same removal in
# stop-hook.sh:35.

# --- Write crash marker ---
# The StopFailure payload carries error.error_type (rate_limit | overloaded |
# authentication_failed | server_error | max_output_tokens | billing_error |
# invalid_request | ... | unknown). Until 2026-09-15 this line hardcoded the
# literal `context_exhaustion` for EVERY StopFailure, so /boot announced
# "context exhaustion detected" after a rate limit or a 500 -- a label the fleet
# then repeated as a diagnosis. Record what the harness actually said. One
# sanitized token, so the marker keeps its "<ts> <type> sid=<sid>" shape.
ERR_TYPE=$(printf '%s' "$STDIN_JSON" | python3 -c "import sys,json; e=(json.load(sys.stdin).get('error') or {}); print(((e.get('error_type') if isinstance(e,dict) else '') or 'unknown'))" 2>/dev/null || echo "unknown")
ERR_TYPE=${ERR_TYPE//[^A-Za-z0-9_-]/}
[ -n "$ERR_TYPE" ] || ERR_TYPE=unknown
if [ -n "$HOOK_AGENT" ]; then
    AGENT_SESSION_DIR="$(agent_dir "$HOOK_AGENT")/session"
    if [ -d "$AGENT_SESSION_DIR" ]; then
        echo "$(date +%Y-%m-%dT%H:%M:%S) $ERR_TYPE sid=$HOOK_SID" > "$AGENT_SESSION_DIR/crash-marker"
    fi
    # A Body whose provider refused it makes no tool call, so nothing ticks its liveness
    # carrier and the stranded-claim sweep reads it as dead (). The rejected
    # request names the window's reset in the transcript: record it on the carrier and
    # publish it, so the claim survives the wait. Ahead of the insight capture below because
    # the grant is 5 s and this is the half that matters. Fail-open: nothing recorded means
    # today's verdict.
    _BBS_OUT=$(printf '%s' "$STDIN_JSON" | python3 "$CORE_ROOT/scripts/body_block_stamp.py" \
        --agent "$HOOK_AGENT" --sid "$HOOK_SID" 2>&1) || true
    printf '%s\n' "$_BBS_OUT" >&2
    # A long usage-limit block ends the session for good enough: the reset body_block_stamp
    # just stamped is further away than the sequencer's place window (PLACE_MINUTES), so this
    # Body can no longer answer a billed place it may be handed. Give its standing
    # DEV-sequencer commitments back NOW, detached, so the hook stays inside its 5 s grant
    # (). A short rate limit keeps the kit standing; the gate compares the stamped
    # reset against the window the sequencer itself reads, never a second copy of the number.
    _BBS_RESET_EPOCH=$(printf '%s\n' "$_BBS_OUT" | sed -n 's/.*reset-epoch=\([0-9]\{1,\}\).*/\1/p' | head -1)
    if [ -n "$_BBS_RESET_EPOCH" ]; then
        _BBS_WINDOW_MIN=$(python3 -c "
import sys
from pathlib import Path
sys.path.insert(0, '$CORE_ROOT/scripts')
try:
    from _paths import WORLD_DIR
    p = Path(WORLD_DIR) / 'scripts' / 'dev-sequencer-order.py'
    if p.is_file():
        text = p.read_text(encoding='utf-8')
        import re
        m = re.search(r'^PLACE_MINUTES\s*=\s*(\d+)', text, re.M)
        if m:
            print(m.group(1)); sys.exit(0)
except Exception:
    pass
print(35)
" 2>/dev/null || echo 35)
        case "$_BBS_WINDOW_MIN" in (*[!0-9]*|'') _BBS_WINDOW_MIN=35;; esac
        _BBS_NOW_EPOCH=$(date +%s)
        _BBS_RESET_MIN=$(( (_BBS_RESET_EPOCH - _BBS_NOW_EPOCH) / 60 ))
        if [ "$_BBS_RESET_MIN" -gt "$_BBS_WINDOW_MIN" ]; then
            _BBS_LOG_DIR="$(agent_dir "$HOOK_AGENT")/logs"
            mkdir -p "$_BBS_LOG_DIR" 2>/dev/null || true
            if command -v setsid >/dev/null 2>&1; then
                setsid python3 "$CORE_ROOT/scripts/body-claims-release.py" \
                    --agent "$HOOK_AGENT" --sid "$HOOK_SID" --standing-only \
                    </dev/null >>"$_BBS_LOG_DIR/standing-release.log" 2>&1 &
            else
                python3 "$CORE_ROOT/scripts/body-claims-release.py" \
                    --agent "$HOOK_AGENT" --sid "$HOOK_SID" --standing-only \
                    </dev/null >>"$_BBS_LOG_DIR/standing-release.log" 2>&1 &
            fi
            disown 2>/dev/null || true
        fi
    fi
    # Best-effort insight capture
    printf '%s' "$STDIN_JSON" | MIND_AGENT="$HOOK_AGENT" python3 "$CORE_ROOT/scripts/capture-insights.py" 2>/dev/null || true
fi

# --- Housekeeping ---
# Cleanup stale bindings — but never delete bindings for running agents.
# Mirrors stop-hook.sh:73-81 identity-pin pattern (rb-673,  audit,  fix).
# Prior implementation `find -delete` had no running-session-id filter and could
# unbind a still-alive runner whose binding file mtime was >24h old.
for _AF in "$PROJECT_ROOT"/.active-agent-*; do
    [ -f "$_AF" ] || continue
    [ -z "$(find "$_AF" -maxdepth 0 -mmin +1440 2>/dev/null)" ] && continue
    _BA=$(cat "$_AF" 2>/dev/null | tr -d '\r\n')
    [ -n "$_BA" ] && [ -f "$(agent_dir "$_BA")/session/running-session-id" ] && continue
    rm -f "$_AF" 2>/dev/null || true
done
rm -f "$PROJECT_ROOT/.stop-hook-stdin.json"

exit 0
