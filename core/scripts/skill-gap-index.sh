#!/usr/bin/env bash
# skill-gap-index.sh — read-only: one line per gap in meta/skill-gaps.yaml (id, list path,
# status, encounters, value, source, procedure), one status with --status S, or one gap with
# --id gap-NNN. Usage and exit codes: skill-gap-index.py.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/skill-gap-index.py" "$@"
