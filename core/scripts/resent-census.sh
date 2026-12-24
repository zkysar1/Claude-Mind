#!/usr/bin/env bash
# Re-sent-context census over a session transcript (). Usage and exit codes: resent-census.py docstring.
set -u
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$SCRIPT_DIR/_paths.sh"

#  cygpath conversion -- see peer-board-post.sh for the full rationale.
if command -v cygpath >/dev/null 2>&1; then
    SCRIPT_DIR_NATIVE="$(cygpath -w "$SCRIPT_DIR")"
else
    SCRIPT_DIR_NATIVE="$SCRIPT_DIR"
fi

exec python3 "$SCRIPT_DIR_NATIVE/resent-census.py" "$@"
