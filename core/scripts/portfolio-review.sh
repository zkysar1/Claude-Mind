#!/usr/bin/env bash
# portfolio-review.sh — aspirations-evolve Step 2.75 (portfolio health review) as a
# script. --phase sweep: archive drained aspirations, demote drained HIGH ones, list
# relocation candidates. --phase finish: priority-distribution check and the snapshot
# line in the evolution log. Plans only unless --apply. Usage and exit codes: the
# docstring of portfolio-review.py.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/portfolio-review.py" "$@"
