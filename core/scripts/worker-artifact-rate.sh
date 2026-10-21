#!/usr/bin/env bash
# IRREDUCIBLY LOCAL -- daemon-only predicate target; keep local: no MCP or
# remote-service indirection (a localhost daemon hop, where already present, is
# the maximum).
#
# Thin bash target for the worker-artifact-rate soak gate. The Python module
# (worker-artifact-rate.py) is the sole implementation; this wrapper exists
# ONLY because predicate.py's command_succeeds allowlist runs `bash
# core/scripts/*.sh`, so a machine-evaluable gate on the rate cannot be
# expressed without a .sh in that allowlist.  (Phase F, soak-gate
# re-probe) deferred on 2026-10-14 (zc-04) with exactly this predicate.
#
# Exit codes are the Python module's, unchanged:
#   0 = PASS or INSUFFICIENT DATA (window or population not yet measurable)
#   1 = FAIL (measured rate below --threshold, default 0.60)
#   2 = setup (WORLD_DIR unresolved / store missing / broken id join)
#
# NOTE on INSUFFICIENT DATA: it exits 0, so a recheck sweep CAN clear a
# precondition_unmet defer on it. The live window is 51 days / population 79
# at filing (2026-10-14, zc-04), so INSUFFICIENT DATA is not reachable on any
# current box; the soak re-probe that lands must confirm the JSON verdict is
# PASS, not just that the exit code is 0. The goal's outcome_note carries this.
set -euo pipefail
# Require MIND_AGENT explicitly: without it, _paths.py resolves the first
# agent whose local-paths.conf it finds, which on a multi-agent box is the
# WRONG store (guard: rate computed over another agent's world is a
# confident-but-wrong gate).
if [[ -z "${MIND_AGENT:-}" ]]; then
    echo "[worker-artifact-rate] MIND_AGENT must be set" >&2
    exit 2
fi
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/worker-artifact-rate.py" "$@"
