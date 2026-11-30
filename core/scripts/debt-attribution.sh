#!/usr/bin/env bash
# debt-attribution.sh — does this tree-node update pay this knowledge debt?
#
#   echo '<debt json>' | bash core/scripts/debt-attribution.sh --node-file <path> [--term T]...
#
# Read-only. Exit 0 = judged (read .resolve), 2 = could not judge: do not resolve.
# Rules: debt-attribution.py. Standalone, not daemon-routed (no /v1 endpoint).
set -euo pipefail

_SELF="$(cd "$(dirname "$0")" && pwd)"
# shellcheck disable=SC1091
source "$_SELF/_paths.sh"

exec python3 "$_SELF/debt-attribution.py" "$@"
