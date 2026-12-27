#!/usr/bin/env bash
# Add to a number in one of the agent's YAML files. Thin wrapper — see mind-yaml.py (increment).
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/mind-yaml.py" increment "$@"
