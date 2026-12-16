#!/usr/bin/env bash
# stuck-goal-census.sh — wrapper for the stuck-goal census (why open goals are not moving).
# Pure exec passthrough: sources _paths.sh so the world paths resolve from the per-agent
# local-paths.conf, then execs the census with "$@" unchanged. Usage and exit codes are in
# the docstring of stuck-goal-census.py.
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=/dev/null
source "$SCRIPT_DIR/_paths.sh"

#  cygpath conversion -- see peer-board-post.sh for the full rationale.
if command -v cygpath >/dev/null 2>&1; then
    SCRIPT_DIR_NATIVE="$(cygpath -w "$SCRIPT_DIR")"
else
    SCRIPT_DIR_NATIVE="$SCRIPT_DIR"
fi

exec python3 "$SCRIPT_DIR_NATIVE/stuck-goal-census.py" "$@"
