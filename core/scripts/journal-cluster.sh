#!/usr/bin/env bash
# Group the session's journal entries into topical clusters for consolidate
# Step 0.65. Read-only. See journal-cluster.py for the grouping rules and fields.
# Usage: journal-cluster.sh [--date YYYY-MM-DD] [--since ISO] [--journal PATH]
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/journal-cluster.py" "$@"
