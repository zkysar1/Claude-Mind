#!/usr/bin/env bash
# IRREDUCIBLY LOCAL -- per-tool-call latency budget / hook / session-state critical path. Keep local: never add MCP or remote-service indirection here.
# PostToolUse hook (Read|Grep|Bash): a read or run of a scratch entry counts as use, so the scratch sweep restarts
# its idle clock (). Thin wrapper: the Python body runs as a FILE so sys.stdin carries the hook payload.
# Leave before the path library and the interpreter when the raw payload never names temp/scratch/: no entry can be touched without it
# (_hook_bash_cheap.sh says why the raw text is enough). A Windows path is backslashed and JSON writes each backslash as two, so the
# needle takes a run of either separator. The registry declares no needles for a PostToolUse hook, so the dispatcher starts this
# wrapper on every Read, Grep and Bash call, and for a call that names no scratch path this line is all that runs.
# SAFETY: fail open on ANY error. Never exits non-zero, never writes to the terminal.
# STORAGE_BACKEND=local: it touches machine-local paths only (temp/ is sync-excluded), so no remote client is wanted.
set -uo pipefail
exec 2>/dev/null
if source "${BASH_SOURCE[0]%/*}/_hook_bash_cheap.sh" 2>/dev/null && hook_bash_cannot_fire 'temp(/|\\)+scratch(/|\\)'; then exit 0; fi
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh" 2>/dev/null || exit 0
exec env STORAGE_BACKEND=local python3 "$CORE_ROOT/scripts/scratch-reuse-touch.py"
