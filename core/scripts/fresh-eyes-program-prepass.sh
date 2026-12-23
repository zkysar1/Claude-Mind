#!/usr/bin/env bash
# /fresh-eyes-program --cadence pre-pass — thin wrapper.
# See core/scripts/fresh-eyes-program-prepass.py for the checks and the verdict line.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/fresh-eyes-program-prepass.py" "$@"
