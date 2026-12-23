#!/usr/bin/env bash
# Program portfolio: active-aspiration completion, sources and categories for fresh-eyes-program. Thin wrapper — see .py for docs.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/program-portfolio.py" "$@"
