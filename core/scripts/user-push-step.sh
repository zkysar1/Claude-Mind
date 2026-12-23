#!/usr/bin/env bash
# user-push-step.sh: gather Step 8.77's inputs and print user-push-classify's verdict.
# Usage: user-push-step.sh --goal-id G --outcome-class deep|routine --succeeded true|false [--insight-text T | --insight-file F]
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/user-push-step.py" "$@"
