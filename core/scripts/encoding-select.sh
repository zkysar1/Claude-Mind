#!/usr/bin/env bash
# encoding-select.sh — /aspirations-consolidate's encoding selection (budget,
# overflow queue, ranked top-K).
# Usage: encoding-select.sh select [--new-domains N] [--violations N] [--surprise-gt7 N] [--write-overflow]
# See encoding-select.py for what it reads and writes.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/encoding-select.py" "$@"
