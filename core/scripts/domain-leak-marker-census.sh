#!/usr/bin/env bash
# domain-leak-marker-census.sh — marked files by directory, and the total.
# Counts the tracked framework files that claim the domain-leak-exempt marker
# (a marker must open a comment; a prose mention claims nothing). --list adds
# every marker line with its rationale; --json emits the whole census.
# Exit 2 = the census could not read its population (never a bare zero).
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/_domain_leak_marker_census.py" "$@"
