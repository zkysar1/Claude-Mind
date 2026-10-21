#!/usr/bin/env bash
# IRREDUCIBLY LOCAL -- per-Bash-call latency budget / hook / session-state critical path. Keep local: never add MCP or remote-service indirection here (a localhost daemon hop, where already present, is the maximum).
# PreToolUse[Bash] hook — auto-stamp MIND_AGENT on every Bash command.
#
# Thin bash wrapper. The Python body lives in bash-agent-inject.py because a
# heredoc on `python -` would consume stdin before json.load(sys.stdin) runs.
#
# SAFETY: fail open on ANY error. Never exits non-zero. Never emits malformed
# JSON. Empty stdout + exit 0 = "approve with no mutation" per Claude Code's
# PreToolUse hook contract.
#
# History: a 2026-04-19 attempt to rewrite this in pure bash + jq was reverted
# after discovering jq is not present in this machine's git-bash environment.
# The plan recorded that constraint at <USER_HOME>\.claude\plans\
# how-do-we-improve-wondrous-pine.md (Fix 3a aftermath). Installing jq
# (`pacman -S jq` in MSYS2 or dropping jq.exe into /usr/bin/) would unblock
# that rewrite if the cold-start latency becomes a real problem again.

# Source _paths.sh + _platform.sh: required on Windows so `python3` resolves to
# core/scripts/.python-shim/python3 (dispatches to `py`) AND so PROJECT_ROOT is
# in cygpath (C:/...) form — otherwise MSYS may hand python3 a /c/... path it
# cannot open. All other hooks in this repo follow the same two-source pattern.
# Do not "simplify" by removing either source.
# Resolve this script's dir ONCE. The harness invokes hooks via
# $CLAUDE_PROJECT_DIR, so "$0" is absolute and the parameter expansion below
# costs ZERO subprocesses. The cd+pwd fallback is kept verbatim for a relative
# or slash-less "$0", so resolution is unchanged in every case.
# Measured 2026-09-06 (alpha, desktop-host): `dirname` 172-752 ms and `pwd`
# 131-169 ms here, and this pair was evaluated TWICE per wrapper by 11 wrappers
# on EVERY Bash tool call.
_HOOK_DIR="${0%/*}"
case "$_HOOK_DIR" in
    /*|[A-Za-z]:/*) : ;;
    "$0"|"")        _HOOK_DIR="$(cd "$(dirname "$0")" && pwd)" || exit 0 ;;
    *)              _HOOK_DIR="$(cd "$_HOOK_DIR" && pwd)" || exit 0 ;;
esac

# The common call is answered by _bash_inject_fast.py, ONE lean interpreter, without sourcing the two scripts below ( u13). It serves a
# call only when it can show the path below would answer the same bytes and leave the same files, and hands every other call to this file with
# `--full`, which is that path, unchanged. A non-zero exit means it served nothing and took nothing it cannot give back (a syntax error, a
# missing C module): the path below then reads the same stdin. POSIX bash only: a Windows or macOS host takes the path below.
# COST (plan section 19; N=30 interleaved runs in the harness's environment on a 20-CPU box, once at load 18 and once at load 25): the path
# below, which sources two scripts and starts the interpreter that imports yaml, json, re, pathlib, datetime and threading, takes 60.6 and
# 84.8 ms wall per call (54.9 and 69.7 ms CPU); the fast file takes 16.6 and 23.2 ms (14.7 and 18.4 CPU), of which a bare `python3 -S` is 7.5
# and 11.4 and `bash -c true` 1.4 and 2.2. The rest is the file: it runs as a script, so it is compiled on every call (4.1 to 5.0 ms in fresh
# children at load 30), and its imports and answer then take 1.6 to 3.0 ms. A call it hands over pays that attempt on top of the path below:
# +24 ms at load 25 (an F4 command, 78.3 against 54.5). Of 40,334 real Bash commands 2 are handed over by the F4 check (0.005%), and
# simulating the 600 s tick rule over their timestamps 4.4% are handed over for a heartbeat tick that is due.
if [ "${1:-}" != "--full" ] && [[ ${OSTYPE:-} == linux* ]] && [ -f "$_HOOK_DIR/_bash_inject_fast.py" ] && command -v python3 >/dev/null 2>&1; then
    python3 -S "$_HOOK_DIR/_bash_inject_fast.py" 2>/dev/null && exit 0
fi

source "$_HOOK_DIR/_paths.sh" 2>/dev/null || exit 0
source "$_HOOK_DIR/_platform.sh" 2>/dev/null || exit 0
export PROJECT_ROOT

SCRIPT_PATH="$PROJECT_ROOT/core/scripts/bash-agent-inject.py"
[ -f "$SCRIPT_PATH" ] || exit 0

python3 "$SCRIPT_PATH" 2>/dev/null
exit 0
