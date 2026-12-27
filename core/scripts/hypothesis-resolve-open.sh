#!/usr/bin/env bash
# The three fixed calls of /review-hypotheses resolve Step 1 in one call, in
# order, each printed whole with its own exit code. See hypothesis-resolve-open.py.
# Usage: hypothesis-resolve-open.sh [--hypothesis <id>]
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/hypothesis-resolve-open.py" "$@"
