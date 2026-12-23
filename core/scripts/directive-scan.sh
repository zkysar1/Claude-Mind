#!/usr/bin/env bash
# IRREDUCIBLY LOCAL -- a pure-CLI wrapper: it reads and writes the board only through the board scripts it calls.
# The directive half of aspirations-select Phase 2.07 (the ACK loop and the honor set): directive-scan.py.
# Usage: bash core/scripts/directive-scan.sh ack [--honor] | honor
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/directive-scan.py" "$@"
