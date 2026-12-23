#!/usr/bin/env bash
# assistant-turn-tick.sh — /respond Step 7.6 (E4): after a substantive turn,
# counts it in assistant_turn_count and, every 10th, prints the
# /encode-session nudge line with the queued knowledge_debt count.
# Skips reader mode and a running autonomous loop.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/assistant-turn-tick.py" "$@"
