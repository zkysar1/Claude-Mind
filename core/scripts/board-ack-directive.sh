#!/usr/bin/env bash
# IRREDUCIBLY LOCAL -- a pure-CLI wrapper: it reads and writes the board only through the board scripts it calls.
# Receipt for ONE directive, or a decline when it is addressed to someone else: board-ack-directive.py.
# Usage: bash core/scripts/board-ack-directive.sh <directive-id> [--check]
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/board-ack-directive.py" "$@"
