#!/usr/bin/env bash
# IRREDUCIBLY LOCAL -- per-tool-call latency budget / hook / session-state critical path. Keep local: never add MCP or remote-service indirection here (a localhost daemon hop, where already present, is the maximum).
# PostToolUse[*] hook — relay an UNCONSUMED stop-requested to the model at the
# tool-call boundary.
#
# The loop consumes stop-requested only at Phase -1.4, the top of an iteration.
# A goal execution spans arbitrarily many tool calls inside one iteration, so a
# stop raised mid-execution waits for the residual GOAL — unbounded — not the
# residual turn. Measured on a live capped vessel 2026-09-16 (): the
# 350 s grace expired with the signal 0 B unconsumed and the mind demonstrably
# alive. This hook makes the signal reachable one tool call after it is raised.
# Full rationale, and the delivery-vs-compliance limit, in stop-signal-relay.py.
# It carries a second signal at the same boundary (): the loop-exhaustion fence's
# pause warning, which stop-hook Gate 2.6 leaves as session/loop-stall-notice because its
# ALLOW exits without a payload. Rationale: core/config/rationale/loop-stall-notice-relay.md.
#
# Thin bash wrapper. The Python body runs as a FILE, never a heredoc on
# `python -`, so sys.stdin carries the hook payload rather than the script body
# (same pattern as presence-tick.sh / iteration-close-reminder.sh).
#
# SAFETY: fail open on ANY error. Never exits non-zero. Empty stdout + exit 0 =
# "no additional context injected" per Claude Code's PostToolUse contract
# (guard-141).
set -uo pipefail
exec 2>/dev/null  # a per-tool-call hook must never produce terminal noise

# Fast path ( u11). The body acts on TWO things: an unconsumed agents/<agent>/session/stop-requested of the agent this session
# is bound to, and that agent's session/loop-stall-notice (; it lives in the singular session dir BECAUSE this glob must see it).
# With neither file under any agent it returns at once, whoever is calling (an unparseable payload, an unbound session and
# a missing file all end in `return 0` there), so one glob over the agent dirs decides the common case in about 2 ms where the interpreter
# took 37. A file anywhere sends the call down the unchanged path below: the body resolves the agent and judges. The directory is the
# body's own (PROJECT_ROOT/agents, dot-named directories included as its iterdir does; a $0 with no slash is the current directory) and
# the test is existence, not size: a signal file may be empty. stdin is drained, never parsed, so a payload larger than a pipe buffer
# never meets a closed pipe. The drain is bounded as the body's read is (STOP_SIGNAL_RELAY_STDIN_TIMEOUT_S, default 10 s; ,
# rb-1568): `timeout N cat`, the idiom of _hook_eval.sh, because a stdin that never reaches EOF must not hold this hook, or leave a
# process behind, for longer than the body would. Where `timeout` is missing, or the host is MSYS/Cygwin (a Windows pipe read cannot
# be interrupted, so `timeout` bounds nothing there), the fast path is not taken and the call goes down the unchanged path, whose body
# bounds its own read. Under the hook dispatcher an MSYS/Cygwin host takes the fast path as well: the dispatcher closes each child's
# stdin after the payload and says so in HOOK_DISPATCHER_STDIN_EOF=1, so the read ends at EOF (). _APD is a by-hand copy of
# AGENTS_PARENT_DIR: a registered sync site of check-agents-parent-dir-sync.py
# (core/config/conventions/agent-dir-resolution.md), which is why the assignment stays at the start of its line.
# Pinned by test_post_bash_hooks_fast_path.py.
_APD="agents"
shopt -s dotglob
_ssr_dir=${BASH_SOURCE[0]}
case $_ssr_dir in */*) _ssr_dir=${_ssr_dir%/*} ;; *) _ssr_dir=. ;; esac
_ssr_base=$_ssr_dir/../..
[ -n "$_APD" ] && _ssr_base=$_ssr_base/$_APD
_ssr_pending=0
for _ssr_f in "$_ssr_base"/*/session/stop-requested "$_ssr_base"/*/session/loop-stall-notice; do
    if [ -e "$_ssr_f" ]; then _ssr_pending=1; break; fi
done
shopt -u dotglob
if [ "$_ssr_pending" = 0 ]; then
    _ssr_os=${OSTYPE:-}
    [ "${HOOK_DISPATCHER_STDIN_EOF:-}" = 1 ] && _ssr_os=dispatched
    case "$_ssr_os" in
        msys*|cygwin*) ;;
        *)
            if command -v timeout >/dev/null; then
                _ssr_tmo=${STOP_SIGNAL_RELAY_STDIN_TIMEOUT_S:-10}
                [[ $_ssr_tmo =~ ^[1-9][0-9]*$ ]] || _ssr_tmo=10  # timeout reads 0 as "no bound at all"
                timeout "$_ssr_tmo" cat >/dev/null
                exit 0
            fi ;;
    esac
fi
unset _APD _ssr_dir _ssr_base _ssr_pending _ssr_f _ssr_os

source "$(cd "$(dirname "$0")" && pwd)/_paths.sh" 2>/dev/null || exit 0
source "$CORE_ROOT/scripts/_platform.sh" 2>/dev/null || true

SCRIPT_PATH="$CORE_ROOT/scripts/stop-signal-relay.py"
[ -f "$SCRIPT_PATH" ] || exit 0

# STORAGE_BACKEND=local: this hook reads ONLY machine-local session files under
# agents/<agent>/session/. Inheriting the box's remote-storage default makes
# every fire instantiate the remote backend (client + credential setup) —
# measured ~0.16s of pure init on a fast box for the sibling PostToolUse[*]
# hook, enough to approach the hook timeout on a slow one ().
exec env STORAGE_BACKEND=local python3 "$SCRIPT_PATH"
