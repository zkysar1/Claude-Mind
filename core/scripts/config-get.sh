#!/usr/bin/env bash
# config-get.sh — named keys from one core/config/*.yaml, meta overrides applied,
# as one JSON line, instead of reading the whole config file.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/config-get.py" "$@"
