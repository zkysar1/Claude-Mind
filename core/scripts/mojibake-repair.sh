#!/usr/bin/env bash
# Repair text in the JSONL stores that was decoded as cp1252 twice. Thin wrapper — see mojibake-repair.py for docs.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/mojibake-repair.py" "$@"
