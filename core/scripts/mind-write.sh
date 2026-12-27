#!/usr/bin/env bash
# Replace one of the agent's YAML files with what stdin holds. Thin wrapper — see mind-yaml.py (write).
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/mind-yaml.py" write "$@"
