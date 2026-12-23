#!/usr/bin/env bash
# replay-chronic.sh — /replay Step 3.6's two mechanical parts: list the chronic-CORRECTED
# candidates still to encode (replay_count >= 3, coerced), and mark one encoded_via_chronic
# with the whole-object replay_metadata write, read back. --help.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/replay-chronic.py" "$@"
