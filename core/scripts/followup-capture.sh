#!/usr/bin/env bash
# File a /create-aspiration from-followup capture: the aspiration, its seed
# goal under the minted id and the evolution-log row. See followup-capture.py.
# Usage: followup-capture.sh (--text T | --text-file F) [--source-goal G] [--category C] [--origin-signal S]
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/followup-capture.py" "$@"
