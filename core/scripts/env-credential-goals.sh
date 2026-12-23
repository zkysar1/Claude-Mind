#!/usr/bin/env bash
# env-credential-goals.sh — /boot's environment check: report .env.local against
# .env.example, and with --apply --asp <id> file one user_action goal per missing key
# that no open goal covers. Never fails boot; --help.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/env-credential-goals.py" "$@"
