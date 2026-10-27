#!/usr/bin/env bash
# world-delete.sh -- delete world files so the deletion sticks: archive offsite and
# verify, record in world/deletions.jsonl, delete both lanes, read back.
# Default is a dry run; --apply acts. Detail: core/scripts/world_delete.py.
#
#   bash core/scripts/world-delete.sh <world-rel-path>... --reason "<why>" [--goal <id>]
#        [--successor <path>] [--from-file <jsonl>] [--allow-cited "<why>"]
#        [--allow-uncontained "<why>"] [--skip-refused] [--apply] [--json]
#   bash core/scripts/world-delete.sh --check [--grace-minutes <n>]
#   bash core/scripts/world-delete.sh --restore <world-rel-path> [--from-archive]
#        --reason "<why>" [--goal <id>] [--apply]
# --allow-uncontained covers positional paths; a --from-file row carries its own
# "allow_uncontained": "<why>".
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/world_delete.py" "$@"
