#!/usr/bin/env bash
# aspiration-announce.sh: create-aspiration Steps 7/8.5/8.6. Log aspiration_created events,
# build the notifications, and (from-self) file the priority-review question.
# Usage: aspiration-announce.sh --mode from-user|from-self --trigger T --asp ID[=SIGNAL] ... [--source world|agent]
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/aspiration-announce.py" "$@"
