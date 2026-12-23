#!/usr/bin/env bash
# Convention-style cached tree summary loader.
# Generates _summary.json from _tree.yaml if stale, then outputs
# the path only if not already tracked in context (like load-conventions.sh).
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
source "$CORE_ROOT/scripts/_platform.sh"
TREE_YAML="$WORLD_DIR/knowledge/tree/_tree.yaml"
SUMMARY_JSON="$WORLD_DIR/knowledge/tree/_summary.json"

# Regenerate if stale (tree.yaml newer than cached summary)
if [ ! -f "$SUMMARY_JSON" ] || [ "$TREE_YAML" -nt "$SUMMARY_JSON" ]; then
    # The generator's payload is piped through _tree_summary.py, which bounds it
    # to a FRACTION OF THE READ-TOOL CAP (). Unbounded, this file grew
    # with the tree and reached 3.63x the cap over 1,372 nodes, so the callers'
    # "IF path returned: Read it" contract could not complete at all.
    #
    # The BOUND LIVES HERE AND NOT IN tree-read.sh DELIBERATELY: that command has
    # a second consumer (aspirations-strategic-scan reads its stdout directly) at
    # full fidelity, and narrowing the generator would silently narrow that reader
    # too. Only this cached LLM-facing projection is bounded.
    #
    # The generator runs to completion first: errexit stops here if it fails, so
    # nothing is written and the previous cached summary survives intact (it used
    # to be a temp file + mv under pipefail). _tree_summary.py --out then writes
    # through its own temp file + rename, and only when the bytes changed.
    RAW_SUMMARY="$(bash "$CORE_ROOT/scripts/tree-read.sh" --summary)"
    rc=0
    printf '%s\n' "$RAW_SUMMARY" \
        | python3 "$CORE_ROOT/scripts/_tree_summary.py" --out "$SUMMARY_JSON" || rc=$?
    case "$rc" in
        # Content changed — clear the stale tracker entry so the agent re-Reads.
        0) python3 "$CORE_ROOT/scripts/context-reads.py" invalidate "$SUMMARY_JSON" ;;
        # Same bytes (item 359): most tree writes are counter bumps, which no
        # projected field carries. Keep the entry only while the file is still
        # the copy check-file --stamp handed this session: another agent on this
        # box shares the file but not this tracker, so equal bytes alone do not
        # show the model holds them.
        3) python3 "$CORE_ROOT/scripts/context-reads.py" invalidate --keep-if-stamped "$SUMMARY_JSON" ;;
        *) exit "$rc" ;;
    esac
fi

# Output path only if not already tracked in context, stamping what it hands over
python3 "$CORE_ROOT/scripts/context-reads.py" check-file --stamp "$SUMMARY_JSON"
