#!/usr/bin/env bash
# fresh-eyes-series-read.sh — wrapper for fresh-eyes-series-read.py (Phase 2.0 of
# /fresh-eyes-program and /fresh-eyes-tree).
#
# Prints the last passes by heading date, every Decision Rule, the retraction
# paragraphs, the team's last fire and (tree) the 2.0b lost-window join, in pages.
# Exit 2 means a series file was unreadable or empty; nothing is printed then.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/fresh-eyes-series-read.py" "$@"
