#!/usr/bin/env bash
# IRREDUCIBLY LOCAL -- per-Bash-call latency budget / hook / session-state critical path. Keep local: never add MCP or remote-service indirection here (a localhost daemon hop, where already present, is the maximum).
# Entry sentinel for hook-fire-audit () — FIRST executable line,
# bash-builtin only, fail-open. mtime of core/logs/hook-fires/bash-store-write-guard
# = last fire of this hook.
{ _HF_DIR="${BASH_SOURCE[0]%/*}/../.." ; [[ -n ${PYTEST_CURRENT_TEST-} ]] || { mkdir -p "$_HF_DIR/core/logs/hook-fires" 2>/dev/null && : > "$_HF_DIR/core/logs/hook-fires/bash-store-write-guard" 2>/dev/null ; } ; unset _HF_DIR ; } 2>/dev/null || true

# PreToolUse[Bash] hook — refuse ad-hoc commands that write a governed
# JSONL/YAML store directly (redirect, tee, sed -i, rm, cp/mv into it, inline
# Python opening it for writing). The store's framework script is the ONLY
# writer. Canonical incident: a worker Body hand-wrote status "done" into
# agents/<agent>/aspirations.jsonl (a downstream deployment, 2026-08-29). Body lives in
# bash-store-write-guard.py; this wrapper mirrors silent-zero-gate.sh.
#
# SAFETY: fail open on ANY error. Never exits non-zero. Never emits malformed
# JSON. Empty stdout + exit 0 = "approve with no mutation".

# Resolve this script's dir ONCE. The harness invokes hooks via
# $CLAUDE_PROJECT_DIR, so "$0" is absolute and the parameter expansion below
# costs ZERO subprocesses. The cd+pwd fallback is kept verbatim for a relative
# or slash-less "$0", so resolution is unchanged in every case.
# Measured 2026-09-06 (alpha, desktop-host): `dirname` 172-752 ms and `pwd`
# 131-169 ms here, and this pair was evaluated TWICE per wrapper by 11 wrappers
# on EVERY Bash tool call.
# : leave before _paths.sh when the raw payload names no governed store (every store-write or store-parse
# hit needs one of these basenames, or board/) AND holds none of destructive_op_gate.prefilter's words (the
# destructive check runs only past that prefilter; the rm family is boundary-anchored the way it is, with an escaped
# control character counting as a boundary because raw JSON spells a newline backslash-n). A superset, so a deny is
# never skipped; test_hook_bash_cheap_exit.py asserts the store list covers GOVERNED_BASENAMES and the P7 owner-proof spellings. See _hook_bash_cheap.sh.
# : the fourth needle keeps the refusal of a shell run on a Python file (shell_runs_python.py) reachable: a shell
# word, then anything but a | ; or & up to a word ending in .py, or the source builtin or a dot then such a word. It
# reads the same text as shell_runs_python._PREFILTER, in raw JSON; test_shell_runs_python.py asserts it covers every hit.
# : the fifth needle keeps the device-path refusals reachable (destructive_op_gate._device_findings): ln, mv, cp or install
# before a /dev, /proc or /sys path in one command, a cd into one, or a redirect to one that is not /dev/null.
if source "${BASH_SOURCE[0]%/*}/_hook_bash_cheap.sh" 2>/dev/null && hook_bash_cannot_fire \
    'aspirations\.jsonl|aspirations-archive\.jsonl|pipeline\.jsonl|experience\.jsonl|journal\.jsonl|reasoning-bank\.jsonl|guardrails\.jsonl|pattern-signatures\.jsonl|spark-questions\.jsonl|meta-log\.jsonl|evolution-log\.jsonl|gate-firings\.jsonl|changelog\.jsonl|override-bypass-ledger\.jsonl|execution-diary\.jsonl|working-memory\.yaml|team-state\.yaml|_tree\.yaml|board/|owner-prompts\.jsonl|booking/booking\.json|INBOUND_SPOOL_ROOT|/(inbound|processing|processed|rejected|failed|quarantine)/' \
    '[dD][eE][lL][eE][tT][eE]|[rR][eE][mM][oO][vV][eE]|[pP][uU][rR][gG][eE]|[dD][eE][sS][tT][rR][oO][yY]|[tT][eE][rR][mM][iI][nN][aA][tT][eE]|[dD][rR][oO][pP]|[sS][yY][nN][cC]|[tT][rR][uU][nN][cC][aA][tT][eE]|[wW][iI][pP][eE]|[eE][rR][aA][sS][eE]|[pP][rR][uU][nN][eE]' \
    '(^|[^[:alnum:]_-]|\\[nrtbf])([rR][mM]|[rR][bB]|[rR][mM][dD][iI][rR]|[uU][nN][lL][iI][nN][kK]|[sS][hH][rR][eE][dD])([^[:alnum:]_-]|$)' \
    '(^|[^[:alnum:]_.-]|\\[nrtbf])((ba|z|da|k)?sh(\.exe)?[^[:alnum:]_.-][^|;&]*|(source|\.)(\\t|[[:space:]])+[^[:space:]|;&]*)\.[pP][yY]([^[:alnum:]_]|$)' \
    '(^|[^[:alnum:]_.-]|\\[nrtbf])(ln|mv|cp|install)([^[:alnum:]_-]|$)[^|;&]*/(dev|proc|sys)([^[:alnum:]_-]|$)|(^|[^[:alnum:]_.-]|\\[nrtbf])cd[^[:alnum:]_-]+/(dev|proc|sys)([^[:alnum:]_-]|$)|>[|>&]?[[:space:]]*/(dev/([^n]|n[^u])|proc|sys)'; then exit 0; fi
_HOOK_DIR="${0%/*}"
case "$_HOOK_DIR" in
    /*|[A-Za-z]:/*) : ;;
    "$0"|"")        _HOOK_DIR="$(cd "$(dirname "$0")" && pwd)" || exit 0 ;;
    *)              _HOOK_DIR="$(cd "$_HOOK_DIR" && pwd)" || exit 0 ;;
esac
source "$_HOOK_DIR/_paths.sh" 2>/dev/null || exit 0
source "$_HOOK_DIR/_platform.sh" 2>/dev/null || exit 0
export PROJECT_ROOT

SCRIPT_PATH="$PROJECT_ROOT/core/scripts/bash-store-write-guard.py"
[ -f "$SCRIPT_PATH" ] || exit 0

_HF_ERR="$PROJECT_ROOT/core/logs/hook-fires/bash-store-write-guard.err"
[[ -z ${PYTEST_CURRENT_TEST-} ]] || _HF_ERR=/dev/null  # a test run is not a fire: no breakage log ()
python3 "$SCRIPT_PATH" 2>>"$_HF_ERR"
exit 0
