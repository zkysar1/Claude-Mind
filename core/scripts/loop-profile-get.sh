#!/usr/bin/env bash
# loop-profile-get.sh -- which loop this Mind runs. Prints game-character or fleet.
#
#   bash core/scripts/loop-profile-get.sh [<agent-dir>]
#
# Reads the one selector line `loop_profile: game-character` of <agent-dir>/profile.yaml (default:
# the bound agent's dir). An absent file, an absent line or any other value prints fleet, the
# default loop. The line is a plain top-level scalar; quotes and a trailing comment are allowed.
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
