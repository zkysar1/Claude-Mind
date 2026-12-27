#!/usr/bin/env bash
# Print one of the agent's YAML files, or one field of it. Thin wrapper — see mind-yaml.py (read).
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/mind-yaml.py" read "$@"
