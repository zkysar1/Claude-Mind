#!/usr/bin/env bash
# agent-delete.sh -- delete agent files so the deletion sticks: archive offsite and
# verify, record in the agents root's deletions.jsonl (the record the scheduled
# agent-file pull reads), delete both lanes, read back.
# Default is a dry run; --apply acts. Detail: core/scripts/world_delete.py --agents.
#
#   bash core/scripts/agent-delete.sh <agents-rel-path>... --reason "<why>" [--goal <id>]
#        [--successor <path>] [--from-file <jsonl>] [--skip-refused] [--apply] [--json]
#   bash core/scripts/agent-delete.sh --restore <agents-rel-path> [--from-archive]
#        --reason "<why>" [--goal <id>] [--apply]
# --from-file row: one {"path": ..., "successor": ...} per line.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/world_delete.py" --agents "$@"