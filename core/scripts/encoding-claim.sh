#!/usr/bin/env bash
# Encoding coordination check (defer | write, posting the intent on write) for
# /aspirations-state-update Step 8. See encoding-claim.py.
# Usage: encoding-claim.sh --node KEY [--since 30m] [--no-post] [--board-file F]
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/encoding-claim.py" "$@"
