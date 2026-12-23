#!/usr/bin/env bash
# hypothesis-accuracy-breakdown.sh — the /review-hypotheses accuracy report's Step 2
# block (population split, overall and trend, per-axis buckets, confidence bins,
# source reliability, streaks) over the deduped hypothesis corpus. Read-only.
#
# Imports hypothesis_corpus.py for the union and its controls. Every bucket carries
# its n and every axis its field-present count. Exit codes are in the module
# docstring of hypothesis-accuracy-breakdown.py; `--help` prints the flags.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/hypothesis-accuracy-breakdown.py" "$@"
