#!/usr/bin/env bash
# test_aspirations_update_goal_outcome_note_flag.sh — the --outcome-note VALUE
# check on aspirations-update-goal.sh.
#
# --outcome-note takes the note TEXT as its next argument. Its arm assigned
# "${2-}" unconditionally, so a flag written where the text belongs was swallowed
# as the note. Canonical incident (zc-11, 2026-11-13 13:52:06Z, ):
# `aspirations-update-goal.sh --source world  status in-progress
# --outcome-note --value-stdin` stored the literal '--value-stdin' as the goal's
# whole outcome_note and dropped the stdin text the caller meant to send.
#
# The wrapper now refuses a value that is ONE --flag-shaped word, exit 2. The
# check is deliberately narrower than argv_strict_refuse_flaglike_value (any
# leading '-'): a prose note may open with a '- ' bullet or quote a flag inside
# a sentence, and both must still pass.
#
# Strategy mirrors test_aspirations_update_goal_source_value.sh: fake goal ids,
# so a value that passes never mutates real state (the daemon answers
# goal_not_found), and a `bash -x` trace to prove a refused value never reaches
# QUERY assembly while a passing one does.
#
# Run: bash core/scripts/tests/test_aspirations_update_goal_outcome_note_flag.sh

set -euo pipefail

# A fixture is never a subagent: see test_aspirations_update_goal_source_value.sh
# ( / ).
unset CLAUDECODE ZAKCODE_SESSION

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
WRAPPER="$SCRIPT_DIR/../aspirations-update-goal.sh"

if [[ ! -f "$WRAPPER" ]]; then
  echo "FAIL: wrapper not found at $WRAPPER" >&2
  exit 1
fi

PASS=0
FAIL=0
pass() { echo "  PASS: $1"; PASS=$((PASS+1)); }
fail() { echo "  FAIL: $1"; FAIL=$((FAIL+1)); }

run_wrapper() {
  # stdout+stderr and the exit code, never aborting this script. stdin is
  # /dev/null so a swallowed --value-stdin can never block on a terminal.
  local out rc
  out=$(MIND_AGENT=zeta bash -x "$WRAPPER" "$@" </dev/null 2>&1) && rc=0 || rc=$?
  printf '%s\n' "$out"
  printf 'RC=%s\n' "$rc"
}

rc_of() { printf '%s\n' "$1" | { grep -E '^RC=' || true; } | tail -1 | sed 's/^RC=//'; }

# Every grep -q reads a here-string, never `printf | grep -q` (SIGPIPE under
# pipefail flips the result on a long trace; ).

for flag in --value-stdin --force-defer; do
  echo "Test: --outcome-note $flag is refused, exit 2, flag named, no daemon call"
  out=$(run_wrapper --source world g-fake-test-201 status in-progress --outcome-note "$flag")
  rc=$(rc_of "$out")
  if [[ "$rc" == "2" ]]; then
    pass "exit 2 on --outcome-note $flag"
  else
    fail "expected exit 2 on --outcome-note $flag, got rc=$rc"
  fi
  if grep -q "takes the note TEXT, but was given the flag '$flag'" <<<"$out" \
     && grep -q -- "--outcome-note-file" <<<"$out"; then
    pass "refusal names the swallowed flag and the --outcome-note-file route"
  else
    fail "refusal message missing the offending flag / the --outcome-note-file route"
  fi
  if grep -qE '^\+ QUERY=' <<<"$out"; then
    fail "--outcome-note $flag still reached QUERY assembly (a daemon call would follow)"
  else
    pass "refused before QUERY assembly — no daemon round-trip"
  fi
done

# Notes that must pass THIS check: a '- ' bullet, a sentence that opens with a
# flag name, and a plain sentence.
check_passes() {
  local label=$1 note=$2 out
  echo "Test: $label passes the --outcome-note check and reaches QUERY assembly"
  out=$(run_wrapper --source world g-fake-test-202 status pending --outcome-note "$note")
  if grep -q "takes the note TEXT, but was given the flag" <<<"$out"; then
    fail "$label was refused by the --outcome-note check"
  elif grep -qE '^\+ QUERY=.*field=status' <<<"$out"; then
    pass "$label reached QUERY with field=status"
  else
    fail "$label produced no QUERY line. Last 5 lines:"
    printf '%s\n' "$out" | tail -5 | sed 's/^/          /' >&2
  fi
}
check_passes "a note opening with a '- ' bullet" $'- shipped the fix\n- tests green'
check_passes "a sentence opening with a flag name" "--value-stdin was the wrong flag here; text follows"
check_passes "a plain sentence" "Released: needs a box with a GPU."

echo
echo "Summary: $PASS passed, $FAIL failed"
if [[ "$FAIL" -gt 0 ]]; then
  exit 1
fi
exit 0
