#!/usr/bin/env bash
# PreToolUse[Write|Edit|MultiEdit] wrapper: the world-script advisory of bare-bash-authoring-gate.py ().
# The hook registry's path_needles keep it from starting for anything but a .py under a scripts/ directory.
# Its own file because bare-bash-authoring-gate.sh leaves early unless the payload holds a Bash command.
# SAFETY: fail open on ANY error. Never exits non-zero.
# Entry sentinel for hook-fire-audit (), bash-builtin only, fail-open.
{ _HF_DIR="${BASH_SOURCE[0]%/*}/../.." ; [[ -n ${PYTEST_CURRENT_TEST-} ]] || { mkdir -p "$_HF_DIR/core/logs/hook-fires" 2>/dev/null && : > "$_HF_DIR/core/logs/hook-fires/bare-bash-world-write-gate" 2>/dev/null ; } ; unset _HF_DIR ; } 2>/dev/null || true

_HOOK_DIR="${0%/*}"
case "$_HOOK_DIR" in
    /*|[A-Za-z]:/*) : ;;
    "$0"|"")        _HOOK_DIR="$(cd "$(dirname "$0")" && pwd)" || exit 0 ;;
    *)              _HOOK_DIR="$(cd "$_HOOK_DIR" && pwd)" || exit 0 ;;
esac
source "$_HOOK_DIR/_paths.sh" 2>/dev/null || exit 0
source "$_HOOK_DIR/_platform.sh" 2>/dev/null || exit 0
export PROJECT_ROOT

python3 "$_HOOK_DIR/bare-bash-authoring-gate.py" 2>/dev/null
exit 0
