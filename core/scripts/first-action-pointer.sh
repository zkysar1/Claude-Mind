#!/usr/bin/env bash
# first-action-pointer.sh — the hand-off's first goal, kept ON DISK between boot and the first selection ().
#
# Boot consumes handoff.yaml (it deletes the file), so the first_action value used to live only in the booting
# context; a compaction between boot and the first selection dropped it and the loop ranked by score. Boot now
# saves the value here, and the First-Action Override in aspirations-select takes it from here, never from context.
#
# Usage:  first-action-pointer.sh save --goal <goal-id> [--reason <text>]   boot, after reading handoff.yaml
#                                      (null = the handoff names no goal: nothing is saved, select normally)
#         first-action-pointer.sh take                                      select: print the goal id, delete the file
#         first-action-pointer.sh peek                                      print the goal id, keep the file
# Exit:   0 done (take/peek print nothing when no current pointer exists) | 3 usage
# A pointer older than FIRST_ACTION_MAX_HOURS (default 12) is deleted unread: a resurrected old copy must not
# become a pre-scored pick (the reason boot has a handoff currency gate). FIRST_ACTION_POINTER_FILE overrides the path.
set -uo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CMD="${1:-}"; [ $# -gt 0 ] && shift
GOAL=""; REASON=""
while [ $# -gt 0 ]; do
    case "$1" in
        --goal)   GOAL="${2:-}"; shift $(( $# >= 2 ? 2 : 1 )) ;;
        --reason) REASON="${2:-}"; shift $(( $# >= 2 ? 2 : 1 )) ;;
        *) echo "first-action-pointer: unknown argument $1" >&2; exit 3 ;;
    esac
done
F="${FIRST_ACTION_POINTER_FILE:-}"
if [ -z "$F" ]; then
    # shellcheck source=/dev/null
    source "$SCRIPT_DIR/_paths.sh" 2>/dev/null || { echo "first-action-pointer: _paths.sh unavailable" >&2; exit 0; }
    [ -n "${MIND_AGENT:-}" ] || { echo "first-action-pointer: MIND_AGENT unset" >&2; exit 0; }
    F="$(agent_state_dir "$MIND_AGENT")/first-action"
fi
NOW="$(date +%s)"
case "$CMD" in
  save)
    case "$GOAL" in
      g-[0-9]*-[0-9]*) ;;
      null|None|none) rm -f "$F"; echo "first-action-pointer: the handoff names no first goal, nothing saved"; exit 0 ;;
      *) echo "first-action-pointer: --goal must be a goal id" >&2; exit 3 ;;
    esac
    mkdir -p "$(dirname "$F")"
    printf '%s\n%s\n%s\n' "$GOAL" "$NOW" "$(printf '%s' "$REASON" | tr '\n' ' ')" > "$F"
    ;;
  take|peek)
    [ -s "$F" ] || exit 0
    G="$(sed -n 1p "$F")"; T="$(sed -n 2p "$F")"
    MAXH="${FIRST_ACTION_MAX_HOURS:-12}"
    case "$T" in ''|*[!0-9]*) rm -f "$F"; exit 0 ;; esac
    if [ $(( NOW - T )) -gt $(( MAXH * 3600 )) ]; then rm -f "$F"; exit 0; fi
    printf '%s\n' "$G"
    [ "$CMD" = take ] && rm -f "$F"
    ;;
  *) echo "usage: first-action-pointer.sh save --goal ID [--reason T] | take | peek" >&2; exit 3 ;;
esac
exit 0
