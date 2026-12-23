#!/usr/bin/env bash
# IRREDUCIBLY LOCAL -- per-Bash-call latency budget / hook / session-state critical path. Keep local: never add MCP or remote-service indirection here (a localhost daemon hop, where already present, is the maximum).
# curriculum-cadence.sh — aspirations-precheck Phase 0.5e `curriculum` dispatch.
#
# Runs curriculum-evaluate.sh (read-only gate re-evaluation), stamps the
# last_curriculum_eval WM slot ONLY when evaluate exited 0 (a failed eval
# re-fires next iteration), then prints one `▸ CURRICULUM:` line via
# curriculum-cadence.py. Never promotes (guard-33: /curriculum-gates is the
# sole promotion chokepoint). Always exits 0: the cadence never blocks the loop.
set -uo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"

rc=0
eval_json=$(bash "$CORE_ROOT/scripts/curriculum-evaluate.sh") || rc=$?
if [ "$rc" -ne 0 ]; then
    echo "▸ CURRICULUM: curriculum-evaluate.sh failed (rc=$rc) — last_curriculum_eval NOT stamped, the cadence re-fires next iteration"
    exit 0
fi
if ! printf '"%s"' "$(date +%Y-%m-%dT%H:%M:%S)" | bash "$CORE_ROOT/scripts/wm-set.sh" last_curriculum_eval; then
    echo "▸ CURRICULUM: stamping last_curriculum_eval failed — the cadence re-fires next iteration"
fi
printf '%s' "$eval_json" | python3 "$CORE_ROOT/scripts/curriculum-cadence.py"
exit 0
