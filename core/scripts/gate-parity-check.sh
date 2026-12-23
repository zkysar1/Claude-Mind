#!/usr/bin/env bash
# Thin wrapper around gate-parity-check.py — recurring audit ().
# Exits non-zero when a gate id fires in telemetry but is registered in
# neither gates: nor pending_audit: of core/config/gates.yaml.
#
# Usage:
#   bash core/scripts/gate-parity-check.sh [--days N] [--output json|human]
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/gate-parity-check.py" "$@"