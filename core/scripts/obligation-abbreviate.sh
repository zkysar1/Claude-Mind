#!/usr/bin/env bash
# obligation-abbreviate.sh: check an obligation abbreviation before claiming it; print the journal lines.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/obligation-abbreviate.py" "$@"
