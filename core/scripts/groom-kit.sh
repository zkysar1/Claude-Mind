#!/usr/bin/env bash
# groom-kit.sh - delegate prep, verdict runner and ledger read-back for ONE candidate-grooming bite (gap-353, ).
#
#   groom-kit.sh prep     --bite <groom-bite.sh output file> | --from-engine  --out <agents/<agent>/temp/scratch/<session>/<name>> [--per-slice 5]
#   groom-kit.sh show     <goal-id>... [--with-description]
#   groom-kit.sh check    --manifest <out>/manifest.json --verdicts <verdicts.json> [--partial]
#   groom-kit.sh apply    --manifest <out>/manifest.json --verdicts <verdicts.json> [--dry-run] [--max-calls 12]
#   groom-kit.sh readback --manifest <out>/manifest.json [--verdicts <verdicts.json>]
#   groom-kit.sh close-file --manifest <out>/manifest.json --goal <goal-id> --firing <N> --out <summary-file>
#   groom-kit.sh archive  --goal <goal-id> --firing <N> --trace-file <trace.md> --anchors-file <anchors.json> --summary "<line>" [--resume]
#   groom-kit.sh selftest
#
# Reads the ledgers and sends verdicts through groom-verdict.sh, the one writer the engine bounds. Every flag, the
# exit codes and the measured facts the code rests on are in the module docstring of groom_kit.py.
set -euo pipefail
GROOM_HOME="$(cd "$(dirname "$0")" && pwd)"   # not SCRIPT_DIR: _paths.sh rebinds it (guard-5093)
source "$GROOM_HOME/_paths.sh"
cd "$PROJECT_ROOT"
# A plumbing fault exits 9, outside every code the kit returns.
[ -f "$GROOM_HOME/groom_kit.py" ] || { echo "groom-kit.sh: groom_kit.py missing beside this wrapper" >&2; exit 9; }
exec python3 "$GROOM_HOME/groom_kit.py" "$@"
