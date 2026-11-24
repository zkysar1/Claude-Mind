#!/usr/bin/env bash
# tree-fm-history-archive.sh — move a tree node's provenance history (prior_source_N
# and its kin) out of its front matter into an append-only archive file, behind one
# pointer key. Thin wrapper over tree_fm_history_archive.py; read its docstring.
#
# The writer-side half of front-matter growth: coordination_merge._demote_prior_source
# adds history on cross-box merges and authors add it by hand, and the merge is a pure
# function that cannot move what it would drop. Dry run unless --apply.
#
# Exit codes: 0 done / dry run / nothing to move, 1 refused or write failed, 2 usage.
set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# Exports WORLD_PATH/MIND_WORLD for the storage backend (rb-2956).
source "$SCRIPT_DIR/_paths.sh"

# : Windows python3 misreads a /c/... path; convert before exec.
if command -v cygpath >/dev/null 2>&1; then
    SCRIPT_DIR_NATIVE="$(cygpath -w "$SCRIPT_DIR")"
else
    SCRIPT_DIR_NATIVE="$SCRIPT_DIR"
fi

exec python3 "$SCRIPT_DIR_NATIVE/tree_fm_history_archive.py" "$@"
