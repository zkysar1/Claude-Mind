#!/usr/bin/env bash
# curation-candidates.sh — /reflect-maintain --curate-memory Step 1: gathers the
# retirement candidates (dead guardrails and reasoning-bank entries at guard-707's
# bar with their hard keeps, contradicted/noisy/stale pattern signatures, aging
# tree nodes behind the least-retrieved experiences). Read-only.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/curation-candidates.py" "$@"
