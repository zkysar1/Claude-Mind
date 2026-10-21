#!/usr/bin/env bash
# aspirations-file-goalset — file a planned, dependency-wired goal set into ONE
# aspiration, resumably.
#
#   aspirations-file-goalset.sh <plan.json | -> [--source world|agent] [--dry-run]
#
# One goal at a time in dependency order, each assigned id fed into its
# dependents' blocked_by; a re-run after ANY interruption resumes instead of
# filing twice. The plan format, statuses, exit codes and the resume contract
# are documented in aspirations-file-goalset.py (argparse rejects unknown flags
# with exit 2, so nothing is swallowed into a value slot).
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"

# Mind-store write guard ( OUTCOME 3): Researcher subagent contexts are
# refused before any store write; fail-open on identification error AND on an
# absent guard script. One shared module (guard-2676). Same preamble as
# goal-field-append.sh.
if [ -f "$CORE_ROOT/scripts/subagent-write-guard.sh" ] \
   && ! bash "$CORE_ROOT/scripts/subagent-write-guard.sh" "$0"; then exit 3; fi
source "$CORE_ROOT/scripts/_platform.sh"

exec python3 "$CORE_ROOT/scripts/aspirations-file-goalset.py" "$@"
