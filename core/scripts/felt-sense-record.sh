#!/usr/bin/env bash
# felt-sense-record.sh — felt-sense-checkin Phase 8 in one call: stamp the
# tick through fresh-eyes-record-tick.sh, make temp/drained/, print the
# report path and the journal_file value.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/felt-sense-record.py" "$@"
