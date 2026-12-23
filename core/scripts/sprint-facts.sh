#!/usr/bin/env bash
# sprint-facts.sh — the facts /sprint-planning Phases 1-3 gather by hand, on one
# sheet: snapshot counts, the flow ledger line, each live agent's selector top
# picks, routing mismatches with the intended_agent presence count, recurring
# fiction and stale ratios, zombie candidates and tier counts. Reads only; a
# source it cannot read prints NOT READ. See core/scripts/sprint-facts.py.
#
# Usage: sprint-facts.sh [--top N] [--json]
set -euo pipefail
SF_HOME="$(cd "$(dirname "$0")" && pwd)"   # not SCRIPT_DIR: _paths.sh rebinds it (guard-5093)
source "$SF_HOME/_paths.sh"
cd "$PROJECT_ROOT"
exec python3 "$SF_HOME/sprint-facts.py" "$@"
