#!/usr/bin/env bash
# owner-reply-join.sh — tie an owner's reply to the goals its quoted digest lists ().
#
# Thin wrapper over core/scripts/owner_reply_join.py. Sourcing _paths.sh puts the
# .python-shim on PATH so `python3` resolves to a real interpreter inside this
# script (CLAUDE.md Python Invocation).
#
#   bash core/scripts/owner-reply-join.sh --directive <goal-id> --text-file <unstripped reply>
#                                         [--manifest-stem <stem>] [--dry-run]
#
# The reply must be the UNSTRIPPED body: the cleaned slice drops exactly the
# quoted digest this reads (guard-2488). Get it from
# `email-body-decode.sh --slice full` (see relay-inbox-directives Step 5.5).
# Exit: 0 all accounted for · 1 a goal failed · 2 usage · 3 the directive is not on the goal store.
set -euo pipefail

_SELF_DIR="$(cd "$(dirname "$0")" && pwd)"
PROJECT_ROOT="$(cd "$_SELF_DIR/../.." && pwd)"
# shellcheck disable=SC1091
source "$PROJECT_ROOT/core/scripts/_paths.sh"

exec python3 "$PROJECT_ROOT/core/scripts/owner_reply_join.py" "$@"
