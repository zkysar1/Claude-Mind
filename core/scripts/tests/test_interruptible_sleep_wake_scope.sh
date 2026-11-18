#!/usr/bin/env bash
# test_interruptible_sleep_wake_scope.sh -- : the two settings a CALLER gives interruptible-sleep.sh
# to say WHAT may break its sleep. Contract: the header of interruptible-sleep.sh; the one caller that sets
# both is character-loop.py wait() (core/config/conventions/character-loop.md, "The wait").
#
#   SLEEP_STALE_BEFORE=<epoch s>  a signal file stamped at or after it is a LIVE wake, even when it predates the
#                                 script's own start; one stamped before it is stale (consumed, no wake).
#                                 Unset: the threshold is the script's own start, as it always was.
#   WAKE_BLOCKER_ONLY=1           board-activity and goal-claim-released are consumed and the sleep goes on;
#                                 blocker signals still break it. Unset or 0: every signal behaves as before.
#
# Each case runs a 1 s sleep with the debounce off (WAKE_DEBOUNCE_SECONDS=0, the shape wait() uses) against one
# signal file whose mtime the case sets, in a tmp agent dir (MIND_AGENT_DIR), and checks the exit code and
# whether the file was consumed. A 1 s sleep polls once, at i=0, so every case is decided by that one look.

set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
INT_SLEEP="$(cd "$SCRIPT_DIR/.." && pwd)/interruptible-sleep.sh"

TMP_ROOT="$(mktemp -d)"
trap 'rm -rf "$TMP_ROOT"' EXIT

PASS_COUNT=0
FAIL_COUNT=0
FAILURES=()

# run_case <id> <signal> <mtime offset from now, s> <expected rc> <expected consumed yes|no> [VAR=value ...]
# A VAR=@<n> argument is VAR = (the second this case started) + n, so a threshold and the file's mtime are read
# off one clock: the cases run one after another and an absolute time would drift out from under the later ones.
run_case() {
  local cid="$1" signal="$2" offset="$3" expected_rc="$4" expected_consumed="$5"
  shift 5
  local now arg
  local -a settings=()
  now="$(date +%s)"
  for arg in "$@"; do
    case "$arg" in
      *=@*) settings+=("${arg%%=@*}=$(( now + ${arg#*=@} ))") ;;
      *)    settings+=("$arg") ;;
    esac
  done
  local agent_dir="$TMP_ROOT/$cid"
  mkdir -p "$agent_dir/session"
  local signal_path="$agent_dir/session/$signal"
  : > "$signal_path"
  touch -m -d "@$(( now + offset ))" "$signal_path" 2>/dev/null || true

  local rc=0
  env -u MIND_SID -u QUIESCENCE_SLEEP -u DRY_SLEEP -u EXTERNAL_WAIT -u SLEEP_STALE_BEFORE -u WAKE_BLOCKER_ONLY \
      MIND_AGENT="_wake-scope-test" MIND_AGENT_DIR="$agent_dir" STORAGE_BACKEND=local \
      WAKE_DEBOUNCE_SECONDS=0 ${settings[@]+"${settings[@]}"} \
      bash "$INT_SLEEP" 1 >/dev/null 2>&1 || rc=$?

  local consumed="no"
  [ -e "$signal_path" ] || consumed="yes"

  if [ "$rc" = "$expected_rc" ] && [ "$consumed" = "$expected_consumed" ]; then
    echo "  [PASS] $cid: rc=$rc consumed=$consumed"
    PASS_COUNT=$((PASS_COUNT + 1))
  else
    FAILURES+=("[FAIL] $cid: rc=$rc (expected $expected_rc), consumed=$consumed (expected $expected_consumed)")
    FAIL_COUNT=$((FAIL_COUNT + 1))
  fi
}

# ── SLEEP_STALE_BEFORE: when does a signal that predates the script's own start still wake it ─────────
# The file is stamped 5 s ago, so it predates the script's start in every case below.
run_case "stale-without-threshold"        perception-received -5 0 yes
run_case "live-since-the-calls-start"     perception-received -5 2 yes SLEEP_STALE_BEFORE=@-10
run_case "live-in-the-calls-first-second" perception-received -5 2 yes SLEEP_STALE_BEFORE=@-5
run_case "stale-before-the-call"          perception-received -5 0 yes SLEEP_STALE_BEFORE=@-2

# ── WAKE_BLOCKER_ONLY: which classes may break the sleep ────────────────────────────────────────────
# Stamped 30 s ahead, so each reads as a live arrival mid-sleep, whatever the box's start-up time.
run_case "informational-wakes-by-default" board-activity       30 2 yes
run_case "claim-released-wakes-by-default" goal-claim-released 30 2 yes
run_case "board-activity-ignored"         board-activity       30 0 yes WAKE_BLOCKER_ONLY=1
run_case "claim-released-ignored"         goal-claim-released  30 0 yes WAKE_BLOCKER_ONLY=1
run_case "zero-is-off"                    board-activity       30 2 yes WAKE_BLOCKER_ONLY=0
for blocker in perception-received blocker-cleared pq-resolved email-received; do
  run_case "$blocker-still-wakes"         "$blocker"           30 2 yes WAKE_BLOCKER_ONLY=1
done
# Both together, as wait() sets them: a partner's post is ignored, and the perception that landed before the
# sleep started still wakes it.
run_case "both-ignore-the-partner"        board-activity       30 0 yes WAKE_BLOCKER_ONLY=1 SLEEP_STALE_BEFORE=@-10
run_case "both-wake-on-the-perception"    perception-received  -5 2 yes WAKE_BLOCKER_ONLY=1 SLEEP_STALE_BEFORE=@-10

echo ""
if [ "$FAIL_COUNT" -gt 0 ]; then
  for f in "${FAILURES[@]}"; do
    echo "$f"
  done
  echo ""
  echo "$FAIL_COUNT/$((PASS_COUNT + FAIL_COUNT)) test(s) failed"
  exit 1
fi
echo "All $PASS_COUNT wake-scope cases verified."
exit 0
