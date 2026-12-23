#!/usr/bin/env bash
# List the goals the precheck's Phase 0 completion checks would act on: open
# non-recurring goals whose file checks all pass, and open hypothesis goals
# past resolves_by. Detective only, never writes; see the module docstring in
# completion-candidates.py for the two stricter rules and the output fields.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/completion-candidates.py" "$@"
