#!/usr/bin/env bash
# Look up or register a credential (status, missing, has, value, register). Thin wrapper — see env.py, and conventions/secrets.md for the rules.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/env.py" "$@"
