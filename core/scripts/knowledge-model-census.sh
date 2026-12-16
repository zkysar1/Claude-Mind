#!/usr/bin/env bash
# Knowledge-model census (): the numbers the knowledge-model plan rests on, in one
# read-only run. See core/scripts/knowledge_model_census.py. Exit 0 read, 2 a source could
# not be read (never printed as a zero), 3 usage.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/knowledge_model_census.py" "$@"
