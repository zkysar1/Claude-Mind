#!/usr/bin/env bash
# verify-starter-checks.sh: the /verify-learning universal starter checks, read through the store scripts.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/verify-starter-checks.py" "$@"
