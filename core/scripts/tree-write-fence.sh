#!/usr/bin/env bash
# IRREDUCIBLY LOCAL -- per-Bash-call latency budget / hook critical path. Keep local: never add MCP or remote-service indirection here (a localhost daemon hop, where already present, is the maximum).
# Hook wrapper for tree_write_fence.py -- lost-update detection on knowledge-tree
# .md node bodies ().
#
# Two wiring points, one script:
#   record   PostToolUse[Read]                     -- snapshot what we observed
#            PostToolUse[Edit|Write|MultiEdit]     -- re-snapshot after our own write
#   check    PreToolUse[Edit|Write|MultiEdit]      -- did it move underneath us?
#
# Posture: ADVISORY, fail-open, ALWAYS exits 0. It never denies a write.
# That is deliberate, not timidity: this repo runs an autonomous loop, and a
# fail-closed per-edit gate that false-positives wedges it (the same reasoning
# aspirations-precheck Phase 0-pre6 states for its own gate). The value here is
# the banner -- delivered to the model as a hook payload, with a stderr copy
# for a human -- plus the durable JSONL ledger: a silent loss becomes a loud
# one, which is the whole defect.
#
# Scope is decided in ONE place (tree_write_fence.in_scope): .md bodies under
# knowledge/tree/. _tree.yaml is excluded -- the index already writes through
# _fileops.locked_modify_yaml.
#
# See also: .claude/rules/read-before-edit.md (Layer A behavioral rule),
# core/scripts/pre-edit-context-gate.sh (sibling advisory, path-presence only --
# it answers "did I read this file?", this one answers "is what I read still
# what is on disk?").
set -euo pipefail

_fail_open() { exit 0; }
trap '_fail_open' ERR

op="${1:-check}"

# Scope filter (pure bash). tree_write_fence.in_scope is ".md under knowledge/tree" on the CANONICAL
# path (path_scope.canonical_path), and record/check return at once, silently and with no side effect,
# for anything else; this is that test, so it is exact rather than a superset. test_hook_payload_fast_path.py
# and test_hook_dispatch_path_needles.py compare it with in_scope over a set of paths, so the folding below
# must match path_scope.py step for step (): separators normalised, a \\?\ prefix dropped, a
# ::stream suffix stripped, trailing dots/spaces folded per segment, ASCII case folded to lower. A Windows
# host opens the SAME node under spellings a literal glob misses (upper case, a name ending in a dot, a
# ::$DATA stream); without this the fence silently skips them.
_in_scope_hint() {
    local _p="${1//\\//}"                          # every backslash becomes a slash
    case "$_p" in
        "//"?/*) _p="${_p#//?/}" ;;               # \\?\ extended-length prefix (literal ? — guarded below)
        "//."/*) _p="${_p#//./}" ;;               # \\. device prefix
    esac
    case "$_p" in
        *::*) _p="${_p%%::*}" ;;                  # strip an NTFS ::stream suffix
    esac
    # fold trailing dots/spaces per segment and drop empty segments (Win32 folding), then ASCII-lower.
    # split on / via IFS; consecutive slashes yield empty fields, skipped by the -n guard, matching
    # path_scope's "drop empty segments". ${,,} lowercases; the scope marker is ASCII so the fold is ASCII-only in effect.
    local _out="" _seg
    local _oldIFS="$IFS"; IFS='/'
    for _seg in $_p; do
        _seg="${_seg%"${_seg##*[!. ]}"}"          # rstrip trailing dots/spaces
        [ -n "$_seg" ] || continue
        _out="${_out:+$_out/}$_seg"
    done
    IFS="$_oldIFS"
    _out="${_out,,}"
    case "$_out" in
        *knowledge/tree*.md) return 0 ;;
    esac
    return 1
}

# Payload front-end ( u10): _hook_payload.sh reads the common payload in bash, so the interpreter that json.load-s stdin
# below starts only for a payload it does not recognise (stdin is then put back and that line runs exactly as it always did).
# Sourced BEFORE _paths.sh, so an empty path or a path outside the fence's scope leaves here having paid for neither. The exits
# repeat the ones below, taken early; an unrecognised payload skips them and behaves exactly as before.
_hp_ok=0
if source "${BASH_SOURCE[0]%/*}/_hook_payload.sh" 2>/dev/null && hook_payload_try sid_fp; then
    _hp_ok=1
    [ -n "$HP_FP" ] || exit 0
    _in_scope_hint "$HP_FP" || exit 0
fi

source "$(cd "$(dirname "$0")" && pwd)/_paths.sh" 2>/dev/null || exit 0

# Extract file_path AND session_id from the hook JSON in ONE stdin pass -- stdin
# is consumable exactly once, and the agent fallback below needs the session id.
# file_path goes LAST so a path containing '|' still round-trips (the split below
# takes everything after the FIRST separator). python3 (not py -3) is correct
# here: this is a .sh hook that sources _paths.sh, the case python-invocation.md
# sanctions -- matching the sibling context-reads hook family.
if [ "$_hp_ok" = 1 ]; then
    hook_info=$HP_INFO
else
    hook_info=$(python3 -c "
import sys,json
try:
    d = json.load(sys.stdin)
    print((d.get('session_id','') or '') + '|' + (d.get('tool_input',{}).get('file_path','') or ''))
except Exception:
    print('|')
" 2>/dev/null) || exit 0
fi

session_id="${hook_info%%|*}"
file_path="${hook_info#*|}"

[ -z "$file_path" ] && exit 0

# Resolve the agent. MIND_AGENT is NOT injected into Read/Write/Edit hooks --
# only PreToolUse[Bash] gets the inject -- so the bare env var is empty here and
# _paths.sh leaves AGENT_DIR empty along with it. The previous guard was
# `[ -z "${AGENT_DIR:-}" ] && exit 0`, which therefore made this fence a silent
# no-op at EVERY one of its four wiring points from the day it landed: `record`
# never wrote a baseline, so `check` had nothing to compare against and could
# never fire. Measured 2026-07-28 (): 18h live, zero baselines, zero
# ledger entries, while a real lost-update went undetected at 18:21 -- the very
# incident class the fence was built for. It hand-tests GREEN from a Bash call,
# because that path DOES get the inject, which is what kept it hidden.
# The sibling context-reads-record.sh documents this exact hazard at its line 34
# and already carries this exact fallback; this is that pattern, not a new one.
AGENT_NAME="${MIND_AGENT:-}"
if [ -z "$AGENT_NAME" ] && [ -n "$session_id" ]; then
    AGENT_NAME="$(bash "$CORE_ROOT/scripts/session-binding-read.sh" "$session_id" 2>/dev/null || true)"
fi
[ -z "$AGENT_NAME" ] && exit 0   # genuinely no agent bound -> nothing to fence against

# The python entry point owns scope, hashing, the ledger and the banners. With
# --hook its stdout is EMPTY unless a banner fires, and then exactly one
# structured payload (hookSpecificOutput.additionalContext + systemMessage;
# check's PreToolUse payload also carries permissionDecision "allow"). That is
# the only channel that reaches the MODEL, which is why stdout is no longer sent
# to /dev/null. It also means nothing else may be printed there, because Claude
# Code reads PreToolUse stdout as a decision payload. The same banner goes to
# stderr, which reaches the human terminal ONLY: an exit-0 hook's stderr is
# stored as a hook_success transcript record and never enters context
# (guard-1680, guard-6752). Until  this comment said stderr "is what
# surfaces" while stdout went to /dev/null, so no CONFLICT or OVER-CAP could
# reach the model. The  closure records a fresh-session probe of
# delivery for both events.
# `env VAR=... cmd` is required, not decorative: tree_write_fence._default_paths
# resolves its baseline + ledger locations through _paths.AGENT_DIR, which reads
# MIND_AGENT from the ENVIRONMENT -- passing the name any other way leaves the
# python side resolving nothing and re-creates the silent no-op above.
# No `2>>/dev/stderr` here (removed ). It was a no-op by intent —
# stderr already passes through when only stdout is redirected — but on Git Bash
# /dev/stderr does not resolve when stderr is a pipe rather than a tty, so the
# redirect itself failed with "No such file or directory" and `|| exit 0` ate
# the whole invocation. The fence therefore never ran on Windows under any
# captured-output caller, which is every hook invocation and every test. The
# banner this comment block describes could not have surfaced. Use `>&2` if a
# future edit needs an explicit stderr redirect; never a /dev/stderr path.
env MIND_AGENT="$AGENT_NAME" python3 "$CORE_ROOT/scripts/tree_write_fence.py" "$op" "$file_path" --hook || exit 0

exit 0
