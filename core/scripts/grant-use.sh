#!/usr/bin/env bash
# Grant-use receipts - thin wrapper over core/scripts/grant_use.py.
#
# Schema, writers and the coverage statement: the grant_use.py docstring.
#
#   grant-use.sh record --grant grant-014 --action "<what was done>" --target "<what it was done to>" \
#                       [--goal g-NNN-NN] [--note "<one line>"]
#   grant-use.sh report [--since <ISO date or datetime>]
#   grant-use.sh retire --grant grant-014 --ts <ts as report prints it> --reason "<why the row is wrong>"
#
# Run `record` right after the action that a standing grant licensed, naming the
# grant by id (the `## Standing User Grants` table of the world's capability-routing
# convention). `report` is what agent-completion-report prints as "Grant uses since
# last report". NOT daemon-routed, for the same reason grants.sh is not: a local
# append-only ledger with no policy half to keep pure.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=/dev/null
source "$SCRIPT_DIR/_paths.sh"

# Git Bash on Windows returns a POSIX-form /c/... path, which a native python reads as
# drive C: plus a literal c/ subdir. Convert to native form; Linux/macOS have no cygpath.
if command -v cygpath >/dev/null 2>&1; then
    SCRIPT_DIR_NATIVE="$(cygpath -w "$SCRIPT_DIR")"
else
    SCRIPT_DIR_NATIVE="$SCRIPT_DIR"
fi
exec python3 "$SCRIPT_DIR_NATIVE/grant_use.py" "$@"
