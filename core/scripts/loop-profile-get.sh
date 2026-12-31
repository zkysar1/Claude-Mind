#!/usr/bin/env bash
# loop-profile-get.sh -- which loop this Mind runs. Prints v2, game-character or fleet.
#
#   bash core/scripts/loop-profile-get.sh [<agent-dir>]
#
# Reads the one selector line `loop_profile: game-character` of <agent-dir>/profile.yaml (default:
# the bound agent's dir). An absent file, an absent line or any other value prints fleet, the
# default loop. The line is a plain top-level scalar; quotes and a trailing comment are allowed.
# Ahead of that line: V2_ENABLED=1 in the environment prints v2, until v2-run.sh gives the run to today's
# loop. Its mark session/v2-today holds for that run: the next start writes agent-state anew.
# Bash builtins only, no grep or tr: stop-hook.sh asks it at every refused turn end, inside a
# hook with a 60 s budget, and each extra process costs real time on a loaded box.
# Contract: core/config/conventions/character-loop.md.
set -u
if [ -n "${1:-}" ]; then
  DIR="$1"
else
  source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
  DIR="${AGENT_DIR:-}"
fi
if [ "${V2_ENABLED:-}" = 1 ] && [ -n "$DIR" ] && [ ! "$DIR/session/v2-today" -nt "$DIR/session/agent-state" ]; then
  echo v2
  exit 0
fi
VALUE=""
if [ -n "$DIR" ] && [ -f "$DIR/profile.yaml" ]; then
  # The first top-level loop_profile line wins; `|| [ -n "$LINE" ]` keeps a last line with no newline.
  while IFS= read -r LINE || [ -n "$LINE" ]; do
    case "$LINE" in
      loop_profile:*)
        VALUE="${LINE#loop_profile:}"
        VALUE="${VALUE%%#*}"
        VALUE="${VALUE//[[:space:]\"\']/}"
        break ;;
    esac
  done < "$DIR/profile.yaml"
fi
if [ "$VALUE" = "game-character" ]; then echo game-character; else echo fleet; fi
