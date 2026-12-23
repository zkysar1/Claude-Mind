#!/usr/bin/env bash
# Re-sent-context census over a session transcript (). Usage and exit codes: resent-census.py docstring.
set -u
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$SCRIPT_DIR/_paths.sh"
exec python3 "$SCRIPT_DIR/resent-census.py" "$@"
