#!/usr/bin/env bash
# tree-add-child-node.sh — start a knowledge-tree child node in one command: write it,
# register it under its parent, and list it in the parent's `## Children`. The remedy the
# tree-growth gate's refusal names. Content (markdown, no front matter) on stdin; --help.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"

# --- Mind-store write guard ( OUTCOME 3) -----------------------
# Researcher subagent contexts are refused before any store write; fail-open on
# identification error and on an absent guard script. Same block as goal-field-append.sh.
if [ -f "$CORE_ROOT/scripts/subagent-write-guard.sh" ] \
   && ! bash "$CORE_ROOT/scripts/subagent-write-guard.sh" "$0"; then exit 3; fi
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/tree-add-child-node.py" "$@"
