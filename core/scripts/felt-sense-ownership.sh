#!/usr/bin/env bash
# felt-sense-ownership.sh — /felt-sense-checkin's Multi-Agent Safety Rule in code.
# Runs the phase's own --full queries, applies the ownership gates row by row,
# and prints the mandatory tally, the field census and the mutable candidates.
# Reads only. See core/scripts/felt-sense-ownership.py for the branch order.
#
# Usage: felt-sense-ownership.sh --phase 2|3 [--json]
#        felt-sense-ownership.sh --phase 2|3 --input FILE [--input FILE ...]
#   Phase 2 queries: --goal-status in-progress --full, and
#                    --goal-status pending --goal-field participants agent --full
#   Phase 3 query:   --goal-status blocked --full
#   --grants (phase 3): also list the standing grants that may retire each
#                    mutable row's reason; an unreadable table exits 1.
#   --signals (phase 3): also read each mutable row's three block signals
#                    (Gates 2-3.5); an unreadable goal index exits 1.
# A query that fails leaves an empty file, which the .py refuses (rc 1): an
# unread scan must never print a clean zero tally.
set -euo pipefail
FS_HOME="$(cd "$(dirname "$0")" && pwd)"   # not SCRIPT_DIR: _paths.sh rebinds it (guard-5093)
source "$FS_HOME/_paths.sh"

phase=2; has_input=0
args=("$@")
for ((i = 0; i < ${#args[@]}; i++)); do
    case "${args[$i]}" in
        --input|--input=*) has_input=1 ;;
        --phase) if (( i + 1 < ${#args[@]} )); then phase="${args[$((i + 1))]}"; fi ;;
        --phase=*) phase="${args[$i]#--phase=}" ;;
    esac
done
if (( has_input )); then
    exec python3 "$FS_HOME/felt-sense-ownership.py" "$@"
fi

tmp="$(mktemp -d)"; trap 'rm -rf "$tmp"' EXIT
if [[ "$phase" == "3" ]]; then
    bash "$FS_HOME/aspirations-query.sh" --goal-status blocked --full > "$tmp/q1.json" || true
    python3 "$FS_HOME/felt-sense-ownership.py" --input "$tmp/q1.json" "$@"
else
    bash "$FS_HOME/aspirations-query.sh" --goal-status in-progress --full > "$tmp/q1.json" || true
    bash "$FS_HOME/aspirations-query.sh" --goal-status pending --goal-field participants agent --full \
        > "$tmp/q2.json" || true
    python3 "$FS_HOME/felt-sense-ownership.py" --input "$tmp/q1.json" --input "$tmp/q2.json" "$@"
fi
