#!/usr/bin/env bash
# encoding-force-pick.sh — the learning gate's forced-encoding pick (Phase 9.5
# escape hatch: `gate --goal ID --category CAT`; Phase 9.7 drift: `drift`).
# Prints the top buffered observation and its resolved tree node; the model
# writes it. Drift with nothing encodable appends the HIGH knowledge_debt entry.
# `gap --goal ID` (reflect-on-outcome signal 4) prints one read-only line: does
# sensory_buffer hold a verification_gap for ID (found / judge / none / unknown).
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/encoding-force-pick.py" "$@"
