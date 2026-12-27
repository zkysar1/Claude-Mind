#!/usr/bin/env bash
# Set one plain value in one of the agent's YAML files. Thin wrapper — see mind-yaml.py (set).
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/mind-yaml.py" set "$@"
