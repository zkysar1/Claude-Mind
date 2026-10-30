#!/usr/bin/env bash
# IRREDUCIBLY LOCAL -- per-tool-call latency budget / hook critical path. Keep local: never add MCP or remote-service indirection here.
# hook-dispatcher.sh -- the one PreToolUse or PostToolUse slot that runs every registered hook for the call itself.
# Usage (settings.json): bash $CLAUDE_PROJECT_DIR/core/scripts/hook-dispatcher.sh pre|post
# Why one slot, what it folds and how: core/config/conventions/hook-dispatcher.md. The engine is hook_dispatch.py.
# The interpreter starts with -S (no site import): the engine needs only the standard library and this is the per-call path.
set -uo pipefail
_dir="${BASH_SOURCE[0]%/*}"
[ "$_dir" = "${BASH_SOURCE[0]}" ] && _dir=.
source "$_dir/_python_launcher.sh" 2>/dev/null || { echo "hook-dispatcher: _python_launcher.sh not found next to this script -- NO hook ran for this call" >&2; exit 1; }
rt_python_launcher_into PYLAUNCH || PYLAUNCH=python3
exec $PYLAUNCH -S "$_dir/hook_dispatch.py" "$@"
