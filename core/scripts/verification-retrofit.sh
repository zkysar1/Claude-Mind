#!/usr/bin/env bash
# Turn the verification a goal states in prose into its structured fields. Thin wrapper — see verification_retrofit.py for docs.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/verification_retrofit.py" "$@"
