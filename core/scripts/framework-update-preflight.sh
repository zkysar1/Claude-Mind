#!/usr/bin/env bash
# framework-update-preflight.sh — thin wrapper over framework-update-preflight.py.
#
# The read-only half of /update-framework in one call: refuse / transplant /
# interrupted / error / noop / blocked / adopt, with the tags, dirty framework paths and the
# C5 overlap behind the verdict. See the .py docstring.
#
#   bash core/scripts/framework-update-preflight.sh             # fetches tags first
#   bash core/scripts/framework-update-preflight.sh --no-fetch  # diagnostics only
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=/dev/null
. "$SCRIPT_DIR/_paths.sh"
# Runs on downstream Minds, Windows boxes included: convert the python3
# ARGUMENT to a native path there, as framework-pull.sh does ().
if command -v cygpath >/dev/null 2>&1; then
    SCRIPT_DIR_NATIVE="$(cygpath -w "$SCRIPT_DIR")"
else
    SCRIPT_DIR_NATIVE="$SCRIPT_DIR"
fi
exec python3 "$SCRIPT_DIR_NATIVE/framework-update-preflight.py" "$@"
