#!/usr/bin/env bash
# evolution-spool-flush.sh — land the machine-local spooled evolution rows
# (script_edit; skill rows only from before 2026-12-05) in their world streams
# (). The PostToolUse recorder only spools them, so no network write
# sits inside its 15 s budget; _evolution_spool.py holds the contract. Quiet
# no-op when nothing is spooled. Exit 1 when a stream could not be written: the
# rows stay spooled for the next call.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
export PROJECT_ROOT
exec python3 "$CORE_ROOT/scripts/_evolution_spool.py" flush "$WORLD_DIR"
