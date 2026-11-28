#!/usr/bin/env bash
# goal-deferred-outcome-append: add ONE deferred_outcomes entry to a carrier goal, under the goal lock.
#
#   goal-deferred-outcome-append.sh [--source world|agent] <carrier-goal-id> --from-goal <goal-id>
#       [--outcome-index N] (--text <text> | --text-file <path> | --text-stdin)
#       [--deferred-by <name>] [--deferred-at <timestamp>]
#
# A goal that closes with an outcome it could not measure defers it to a later goal, the CARRIER, and the
# carrier cannot close while it holds an entry with no disposition (goal-schemas.md, "Deferred Outcomes").
# This is how the deferring side adds that entry. Writing the whole list back by hand loses a peer's entry
# or reverts the carrier closer's answer; this sends the one entry and the write path adds it under the
# goal lock. Long text goes in with --text-file or --text-stdin: a $(...) or a backtick in an inline
# argument is mangled in transit.
#
# Strict argv: argparse in the script refuses an unknown flag and an abbreviated one with exit 2, so no
# token slides into the text slot (the failure guard-2460 / guard-1047 name for aspirations-update-goal.sh).
# Exit codes, the refusals and the verification contract: goal-deferred-outcome-append.py.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"

# --- Mind-store write guard ( OUTCOME 3) -----------------------
# Researcher (and unmarked-default-researcher) subagent contexts are refused before any store write;
# fail-open on identification error AND on an absent guard script (a sandbox copy or a half-promoted
# tree, ). Role rule: core/config/conventions/agent-spawning.md. One shared module (guard-2676).
if [ -f "$CORE_ROOT/scripts/subagent-write-guard.sh" ] \
   && ! bash "$CORE_ROOT/scripts/subagent-write-guard.sh" "$0"; then exit 3; fi

exec python3 "$CORE_ROOT/scripts/goal-deferred-outcome-append.py" "$@"
