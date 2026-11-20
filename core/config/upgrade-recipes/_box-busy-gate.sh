#!/usr/bin/env bash
# Box-busy gate shared by the upgrade recipes (, unit 2). SOURCE it; it defines one function.
#
# WHY: a recipe's own pre-check loops over every agent's `agent-state` and refuses on RUNNING. That is
# the REDUCER question, and a worker Body never writes agent-state, so a box whose only Body is a worker
# reads IDLE there while that worker loops (guard-5821). core/scripts/box-busy.sh asks the BOX question.
# This runs it IN ADDITION to the state loop, never instead of it.
#
# Proceeds only when the probe printed a NONE_SEEN verdict AND exited 1. BUSY (0), UNKNOWN (2), any
# other exit, a missing probe, or an unreadable first line all refuse: NONE_SEEN is a floor, never idle.
# --local-only: this checkout's carriers and ticks, no store read (the state loop it sits beside is local
# too, and a recipe must not depend on the store being up).
#
# Usage: box_busy_gate "<what the recipe is about to do>"   (needs PROJECT_ROOT, set by _paths.sh)
box_busy_gate() {
  local what="$1" out first rc=0
  out="$(bash "$PROJECT_ROOT/core/scripts/box-busy.sh" --local-only 2>/dev/null)" || rc=$?
  first="$(printf '%s\n' "$out" | head -n 1)"
  if [[ "$rc" -eq 1 && "$first" == *": NONE_SEEN"* ]]; then
    return 0
  fi
  echo "ERROR: box-busy.sh did not report NONE_SEEN (exit $rc: ${first:-no output}) — a Body may be running on this box (agent-state does not show a worker); stop it before $what" >&2
  exit 1
}
