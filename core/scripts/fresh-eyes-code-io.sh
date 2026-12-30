#!/usr/bin/env bash
# fresh-eyes-code-io.sh — /fresh-eyes-code's bookkeeping phases (1, 5 and 5b).
# Usage: fresh-eyes-code-io.sh assemble (<path>... | --goal <id> | --since <iso> [--author <agent>]) [--snapshot-to <path>]
#        fresh-eyes-code-io.sh record --files-json '<json list>' --snapshot <path> [--agent <name>]
#        fresh-eyes-code-io.sh publish --findings-file <json list> --source-tag <guard-343|||user-invocation> [--author <agent>]
#          [--record-files-json '<json list>' --record-snapshot <path>]   (writes record's coverage too)
# See fresh-eyes-code-io.py for what each reads and writes.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/fresh-eyes-code-io.py" "$@"
