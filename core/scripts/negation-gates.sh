#!/usr/bin/env bash
# negation-gates.sh — run the knowledge, infrastructure and zero-count negation gates on one
# claim (the zero-count gate after its jsonl-field-probe) and combine the verdicts. --help.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/negation-gates.py" "$@"
