#!/usr/bin/env bash
# source-reliability-record.sh — hypothesis reflection Steps 4-5: update
# world/sources.yaml for a resolved hypothesis's sources in one locked write,
# and count earlier violations of a root cause. See the .py docstring.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/source-reliability-record.py" "$@"
