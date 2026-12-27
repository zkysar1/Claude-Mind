#!/usr/bin/env bash
# boost-sparks-consume.sh — aspirations-spark's Program-Alignment Response: reads
# boost_generative_sparks and, when set, clears it (compare-and-set) in one call.
# Prints "BOOST: consumed - read <handler>" or "BOOST: not set"; exits 1 when it cannot tell.
# Usage: bash core/scripts/boost-sparks-consume.sh [--peek]   (--peek: read only, never clear)
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/boost-sparks-consume.py" "$@"
