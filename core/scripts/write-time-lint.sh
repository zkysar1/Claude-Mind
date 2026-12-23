#!/usr/bin/env bash
# IRREDUCIBLY LOCAL -- per-tool-call latency budget / hook critical path. Keep local: never add MCP or remote-service indirection here.
# PostToolUse[Write|Edit|MultiEdit] hook: write-time lint for three kinds of file.
#
# Thin bash wrapper; the Python body is write-time-lint.py, whose docstring says what
# it checks and why: a skill's description length, an agent's self.md
# last_update_trigger, and a plan file's "## Original request" section. The
# registry's path_needles start it only for those three kinds of path.
#
# SAFETY: fail open on ANY error. Never exits non-zero. Empty stdout + exit 0 =
# "no additional context injected" per Claude Code's PostToolUse hook contract.
# Source _paths.sh + _platform.sh: required on Windows so python3 resolves to the
# shim and PROJECT_ROOT is in cygpath form (same as plan-completion-reminder.sh).
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh" 2>/dev/null || exit 0
source "$(cd "$(dirname "$0")" && pwd)/_platform.sh" 2>/dev/null || exit 0
export PROJECT_ROOT
SCRIPT_PATH="$PROJECT_ROOT/core/scripts/write-time-lint.py"
[ -f "$SCRIPT_PATH" ] || exit 0
python3 "$SCRIPT_PATH" 2>/dev/null
exit 0
