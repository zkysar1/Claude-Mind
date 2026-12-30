#!/usr/bin/env bash
# v2-run.sh [--for SECONDS] [NUMBER]: the round of v2. The skill v2-run starts it in the background and waits for its end.
# It prints one line of JSON and nothing else, so that whoever waits reads only that. What each `next` means stands at the
# top of _v2_run.py. One comes from here: {"next": "idle"}, this Mind is stopped, and a held wake-up called all the same.
# The switch is asked here first: off, nothing at all is read, written or asked.
set -uo pipefail
if [ "${V2_ENABLED:-}" != "1" ]; then
  echo '{"next": "off"}'
  exit 0
fi
export TZ=UTC
HERE="$(cd "$(dirname "$0")" && pwd)"
round() {
  source "$HERE/_paths.sh" && source "$HERE/_platform.sh" || return
  case "$("$BASH" "$HERE/session-state-get.sh")" in
    IDLE|UNINITIALIZED) echo '{"next": "idle"}' ;;
    *) python3 "$HERE/_v2_run.py" "$@" ;;
  esac
}
# No exec and no set -e: when python can't even start there is still a line that says so.
rc=0
out="$(round "$@" 2>/dev/null)" || rc=$?
case "$out" in
  '{"next": '*) ;;
  *) out="{\"next\": \"today\", \"why\": \"v2-run ended without a word, exit $rc\"}" ;;
esac
# The rest of this run is today's loop's: loop-profile-get.sh reads this mark, and whoever names a loop asks that file.
case "$out" in
  '{"next": "today"'*) (source "$HERE/_paths.sh" && touch "$AGENT_DIR/session/v2-today") 2>/dev/null ;;
esac
printf '%s\n' "$out"
