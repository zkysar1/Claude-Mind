#!/usr/bin/env bash
# config-set.sh: tune one core/config setting through meta/config-overrides.yaml.
# Checks the setting's limits, records the change and reads the value back.
# Usage: config-set.sh <config-file> <setting> <value> --reason "..." --triggered-by "..." [--session N]
# Thin wrapper: config-set.py has the docs. The write goes through the daemon.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/config-set.py" "$@"
