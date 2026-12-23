#!/usr/bin/env bash
# memory-curation-scan.sh — the learning gate's every-20-goals curation scan:
# runs retrieval_utility_report.py over the reasoning bank and guardrails and
# overwrites the memory_curation_candidates WM slot with counts plus the first
# 25 ids of each list. Advisory: it never retires anything (guard-707).
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/memory-curation-scan.py" "$@"
