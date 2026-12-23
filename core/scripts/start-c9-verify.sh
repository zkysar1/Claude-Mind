#!/usr/bin/env bash
# start-c9-verify.sh: /start Phase C post-init aspiration check (rb-797 silent-skip detector).
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/start-c9-verify.py" "$@"
