#!/usr/bin/env bash
# character-next.sh -- the game-character loop's one command per step.
#
#   bash core/scripts/character-next.sh           decide; when nothing is due, wait in this call
#                                                 (at most 500 s) and decide again. Give the call
#                                                 a 600000 ms Bash timeout: the default is 120 s.
#   bash core/scripts/character-next.sh --peek    decide without waiting
#   bash core/scripts/character-next.sh --first   print the small first context of iteration 1
#
# Prints one JSON line: next = goal | woke | wait | stop | error (--first prints text).
# Contract: core/config/conventions/character-loop.md. Code: character-loop.py.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
case "${1:-}" in
  "")      exec python3 "$CORE_ROOT/scripts/character-loop.py" next ;;
  --peek)  exec python3 "$CORE_ROOT/scripts/character-loop.py" next --peek ;;
  --first) exec python3 "$CORE_ROOT/scripts/character-loop.py" first ;;
  *) echo "character-next.sh: unknown argument '$1' (accepted: --peek, --first)" >&2; exit 2 ;;
esac
