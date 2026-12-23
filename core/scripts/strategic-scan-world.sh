#!/usr/bin/env bash
# World-scoped phases of the strategic scan, computed once per fleet cadence window
# (). `ensure` reuses a fresh shared snapshot or computes and publishes one;
# `status` reports the snapshot's state (exit 0 only when VALID).
#
#   strategic-scan-world.sh ensure [--force] [--no-publish] [--json] [--record]
#   strategic-scan-world.sh status [--json]
#
# Exit 0 ok (REUSED or COMPUTED) | 1 status: no valid snapshot | 2 a control failed or an
# input was unreadable, nothing published -- run the phase bodies by hand | 3 setup |
# 4 --record only: the report stands, the ledger entry or slot named on stderr did not land.
#
# Reads: tree-read.sh --summary, aspirations-read.sh --active-compact (world queue only),
# scan-cross-pollination.py. Writes: world/readings/strategic-scan-world-snapshot.json,
# through _fileops.locked_modify_json, only when every control passed. With --record it also
# appends the printed ledger entry to world/readings/strategic-scan-readings.md and writes
# portfolio_health_signal through verified-wm-set.sh when S3c fires. It never writes
# `last_strategic_scan` -- the per-agent cadence stamp stays with Phase S5 (guard-155).
# Design, scope table and hazards: core/config/rationale/strategic-scan-world-snapshot.md
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/strategic_scan_world.py" "$@"
