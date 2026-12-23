#!/usr/bin/env bash
# Meta session imp@k: this session's mean learning_value and the meta.yaml values to write. Thin wrapper — see .py for docs.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/meta-session-impk.py" "$@"
