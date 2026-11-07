#!/usr/bin/env bash
# Stale background-process scanner — thin wrapper around stale-jobs-scan.py.
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$SCRIPT_DIR/_paths.sh"

# Under Git Bash on Windows, $(cd ... && pwd) returns POSIX form /c/..., which Windows
# python3 reads as drive C: plus a literal c/ subdir. Convert to the native form before
# exec. Linux and macOS lack cygpath and fall through with SCRIPT_DIR unchanged.
if command -v cygpath >/dev/null 2>&1; then
    SCRIPT_DIR_NATIVE="$(cygpath -w "$SCRIPT_DIR")"
else
    SCRIPT_DIR_NATIVE="$SCRIPT_DIR"
fi
exec python3 "$SCRIPT_DIR_NATIVE/stale-jobs-scan.py" "$@"
