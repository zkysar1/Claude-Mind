#!/usr/bin/env bash
# pre-claim-precondition-check.sh: re-check a claimed goal's structured preconditions; defer and release on failure.
# Usage: pre-claim-precondition-check.sh --goal G --source world|agent
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/pre-claim-precondition-check.py" "$@"
