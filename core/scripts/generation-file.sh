#!/usr/bin/env bash
# generation-file.sh: file a goal-generation run's survivors (file) or post its announcement (announce).
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/generation-file.py" "$@"
