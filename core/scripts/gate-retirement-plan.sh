#!/usr/bin/env bash
# gate-retirement-plan.sh — aspirations-evolve's gate-retirement bookkeeping in
# ONE call: runs gate-retirement-eval, logs each actionable record as a
# gate-eval-recommendation evolution event (--journal), checks for open goals
# already naming each gate, and prints the filing plan (skip, or goal type,
# priority, title, description). Files nothing.
#
#   bash core/scripts/gate-retirement-plan.sh --journal [--json]
#
# rc 0 = plan printed; 2 = the evaluation or world aspirations could not be read,
# or an evolution-log append failed. The rules and why: gate-retirement-plan.py.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/gate-retirement-plan.py" "$@"
