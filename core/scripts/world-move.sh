#!/usr/bin/env bash
# world-move.sh -- move world files so the old paths stay gone: copy from the store's
# bytes, land and read back, repoint inbound tree refs, then retire the old paths through
# world-delete with each new path as its successor.
# Default is a dry run; --apply acts. Detail: core/scripts/world_move.py.
#
#   <a tree-update.sh --reparent result, or a JSON list of {"old","new"}> |
#        bash core/scripts/world-move.sh --reason "<why>" [--goal <id>] [--allow-cited "<why>"] [--apply]
#   bash core/scripts/world-move.sh --from-file <jsonl> --reason "<why>" [--goal <id>] [--apply]
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/world_move.py" "$@"
