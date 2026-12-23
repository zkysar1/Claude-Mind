#!/usr/bin/env bash
# program-alignment-record.sh — after the in-turn Program-alignment judgment in
# aspirations-select's Self-Alignment Check: posts the verdict to the findings
# board and updates program_misalignment_streak / boost_generative_sparks.
# Usage: bash core/scripts/program-alignment-record.sh --goal <id> --aligned true|false --note "<why>" [--dry-run]
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/program-alignment-record.py" "$@"
