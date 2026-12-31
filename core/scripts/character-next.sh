#!/usr/bin/env bash
# character-next.sh -- the game-character loop's one command per step.
#
#   bash core/scripts/character-next.sh           decide; when nothing is due, wait in this call
#                                                 (at most 500 s) and decide again. Give the call
#                                                 a 600000 ms Bash timeout: the default is 120 s.
#   bash core/scripts/character-next.sh --peek    decide without waiting
#   bash core/scripts/character-next.sh --first   print the small first context of iteration 1
#
# Prints one JSON line: next = goal | learn | consolidate | woke | wait | stop | idle | error (--first prints text, or the idle
# line when agent-state is not RUNNING, ).
# The line is certain. character-loop.py prints it, errors included. When that process cannot (an import
# error, no python3, a path the shell mangled) there is no `next` to read, and the Mind would run this
# command again at once and spin, so this wrapper pauses, writes the diary line itself and prints the error
# line. Everything here runs under no `set -e` for that reason, and python3 is not exec'd.
# A home whose profile.yaml does not say loop_profile: game-character is refused (exit 2) with a `refused` row that
# names the aspirations loop, before anything is read, waited on or written (). So is a home that runs v2, by
# a row that names Skill(v2-run).
# Contract: core/config/conventions/character-loop.md. Code: character-loop.py.
set -uo pipefail
# The call began now. The wait hands this second to interruptible-sleep.sh as its stale threshold
# (character-loop.py wait()), so a wake that lands while this call starts python, reads the queues
# and starts the sleep is not thrown away. Taken first: sourcing the files below is slow on Windows.
CHARACTER_CALL_START="$(date +%s)"
HERE="$(cd "$(dirname "$0")" && pwd)"
ERROR_WAIT_S=60  # the same pause as ERROR_WAIT_S in character-loop.py (a test pins it)
mode="${1:-}"
case "$mode" in
  "")      args=(next) ;;
  --peek)  args=(next --peek) ;;
  --first) args=(first) ;;
  *) echo "character-next.sh: unknown argument '$mode' (accepted: --peek, --first)" >&2; exit 2 ;;
esac
# The framework's clock posture (TZ=UTC, "Timestamp Posture" in architecture-reference.md), set here
# because a loop run by another harness than Claude Code does not inherit it: character-loop.py
# _now() compares naive stamps made on that clock.
export TZ=UTC CHARACTER_CALL_START
# Only the small loop's own homes run it (): a Mind that took itself for "a game character" walked in from
# the one loop and never finished boot. An unbound call falls through to python's own error row. "$BASH" is this
# shell, not a PATH lookup.
if [ -n "${MIND_AGENT:-}" ]; then
  case "$("$BASH" "$HERE/loop-profile-get.sh")" in
    fleet)
      printf '%s\n' '{"next": "refused", "do": "Invoke Skill(aspirations) with args loop. Do not run character-next.sh again.", "why": "profile.yaml does not say loop_profile: game-character, so this home runs the one loop"}'
      exit 2 ;;
    v2)
      printf '%s\n' '{"next": "refused", "do": "Invoke Skill(v2-run). Do not run character-next.sh again.", "why": "V2_ENABLED=1 stands in the environment, so this home runs v2"}'
      exit 2 ;;
  esac
fi
rc=0
out=""
# guard-161: _platform.sh gives UTF-8 stdio and no MSYS rewriting of an argument that starts with "/".
# A Claude Code session gets both from its env; a loop run by another harness does not, so this file
# sets them. Both files are sourced inside the guarded group: one that fails ends in the error row
# below, never in a bare exit the Mind would answer by running this command again at once.
{ source "$HERE/_paths.sh" && source "$HERE/_platform.sh" \
    && out=$(python3 "$CORE_ROOT/scripts/character-loop.py" "${args[@]}"); } || rc=$?
# A decision row from the python process is passed through whatever its exit code: its own error rows
# have already paused and written their diary line. The first context is text, so exit 0 is its proof.
if [ "$mode" = "--first" ] && [ "$rc" -eq 0 ]; then
  printf '%s\n' "$out"
  exit 0
fi
case "$out" in
  *'{"next": "'*) printf '%s\n' "$out"; exit "$rc" ;;
esac
msg="character-next.sh got no decision from character-loop.py (exit $rc; its error text is above)"
if [ "$mode" != "--peek" ]; then
  sleep "$ERROR_WAIT_S" || true
  printf '{"entry_type":"observation","content":"character-loop error: %s"}\n' "$msg" \
    | bash "$HERE/execution-diary.sh" append >/dev/null 2>&1 || true
fi
printf '{"next": "error", "error": "%s"}\n' "$msg"
exit 1
