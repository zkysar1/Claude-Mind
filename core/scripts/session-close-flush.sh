#!/usr/bin/env bash
# session-close-flush.sh: encode-session Phase Final.5 (commit, publish with that commit's sha, read back) in one call.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/session-close-flush.py" "$@"
