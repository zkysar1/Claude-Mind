#!/usr/bin/env bash
# body-log-read.sh -- read what is new in this Mind's body log, once, by a cursor this script keeps.
#
#   bash core/scripts/body-log-read.sh [--max <n>]
#
# One call reads `bash ../bin/body.sh log` from the workspace root and prints the new entries once; the cursor is
# saved after they were printed, so a crash repeats entries and never skips one. Run it again while it says more
# entries wait. Exit 0 read, 1 nothing sent, 2 not read, 3 read but the cursor was not saved.
# Contract: body-log-read.py.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
exec python3 "$CORE_ROOT/scripts/body-log-read.py" "$@"
