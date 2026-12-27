#!/usr/bin/env bash
# Print in one line how learning splits between framework and domain. Thin wrapper — see learning-ratio.py for docs.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/learning-ratio.py" "$@"
