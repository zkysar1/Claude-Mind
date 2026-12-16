#!/usr/bin/env bash
# character-recall.sh -- the game-character loop's lookup the Mind starts itself.
#
#   bash core/scripts/character-recall.sh <a few words of your own>
#
# Answers with the lines the Mind kept (--learn), the lessons it kept for good (--promote) and what its tree, guardrails
# and conventions hold, that share a word with the words given: one JSON line
# {"recall": [{"at", "line", "world", "score"[, "node" | "guardrail" | "convention"]}, ...]}, the same entries a goal or
# wake row carries, up to 3, the best fit first, and an empty list when nothing fits. It answers whether or not
# profile.yaml's recall_push pushes any with the rows: that key gates what a row carries, never what the Mind asks for.
# Stop words and one-character words are not matched. It reads no perception and no body note.
# Each answered call is kept, and the next goal or wake row's decision-point row lists it in `called` with the query,
# the ids it found, the turn it was made at and what it cost (tokens are an estimate: characters over 4).
# Exit 0 looked up | 3 not looked up (no agent bound, no words given, the storage backend is not local, or the kept
# lines could not be read: nothing is kept of the call). 1 is a crash and 2 a usage error.
# Contract: core/config/conventions/character-loop.md, "The Mind's own recall". Code: character-loop.py.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
# guard-161: UTF-8 stdio, and no MSYS rewriting of a word that starts with "/". A Claude Code session gets both from
# its env; a loop run by another harness does not, so this file sets them.
source "$(cd "$(dirname "$0")" && pwd)/_platform.sh"
# The framework's clock posture (TZ=UTC): a call is kept under the run agent-state's time names on that clock, so a
# call kept on any other would never be listed by that run's rows (character-next.sh sets it too).
export TZ=UTC
# The words follow "--", so a word that starts with "-" is a word and never a flag.
exec python3 "$CORE_ROOT/scripts/character-loop.py" recall -- "$@"
