#!/usr/bin/env bash
# groom-ledger.sh — read / sample the §5 grooming verdict ledger (, B4).
#
#   groom-ledger.sh [--agent <name>] [--verdict <v>] [--since <iso>]
#                   [--sample N | --limit N]
#   groom-ledger.sh --coverage [--since <iso>] [--source world|agent]
#
# The ledger itself (world/telemetry/candidate-grooming-ledger-<date>.jsonl day
# segments, after the older single world file) is written by the
# update-goal path for every committed candidate transition and by groom.py for
# keep. --sample N draws a DETERMINISTIC sample (lowest sha1 of each row), so
# sprint-planning oversight can sample >=5 verdicts per cycle reproducibly (I4).
# Without --sample the page is the newest 50 rows unless --limit says otherwise:
# the JSON says `truncated` when it holds fewer rows than `matched`, and one
# stderr line names --limit (). --coverage is the census of the HIGH
# candidates the ledger holds no row for, with the safe shape fixed (every
# agent's rows, no page limit, rows == matched asserted, an old-id control and a
# queue control).
# Engine and exit codes: groom.py.
set -euo pipefail
GROOM_HOME="$(cd "$(dirname "$0")" && pwd)"   # not SCRIPT_DIR: _paths.sh rebinds it (guard-5093)
source "$GROOM_HOME/_paths.sh"
cd "$PROJECT_ROOT"
[ -f "$GROOM_HOME/groom.py" ] || { echo "groom-ledger.sh: groom.py missing beside this wrapper" >&2; exit 9; }
exec python3 "$GROOM_HOME/groom.py" ledger "$@"
