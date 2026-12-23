#!/usr/bin/env bash
# meta-guarded-set.sh — set a meta-strategy value behind its backpressure-cooldown and dead-end
# guards (fails closed), or --bump an integer. One line, then JSON. --help.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/meta-guarded-set.py" "$@"
