#!/usr/bin/env bash
# exec-reflection-record.sh — execution reflection Steps 4-5: write the
# exp-exec-<goal> experience file and record, then the journal row through
# journal-append.sh. Fail-open. See the .py docstring.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/exec-reflection-record.py" "$@"
