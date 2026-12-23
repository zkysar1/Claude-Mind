#!/usr/bin/env bash
# /temp-saved-note (record a saved temp note; move-decided) — thin wrapper.
# See core/scripts/temp-saved-note.py for the two commands.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/temp-saved-note.py" "$@"
