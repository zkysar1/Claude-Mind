#!/usr/bin/env bash
# Tally and record aspirations-verify Q1.5's generated checklist: covered and
# uncovered failures, the gaps and missing-criteria log, the checkpoint keys
# and the diary line. See q15-record.py.
# Usage: q15-record.sh --goal G --source S [--category C] [--artifact A] --items-file F|-
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/q15-record.py" "$@"
