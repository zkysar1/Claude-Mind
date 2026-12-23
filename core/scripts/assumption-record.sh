#!/usr/bin/env bash
# assumption-record.sh — record one INHERITED or UNTESTED assumption for the sq-016
# first-principles spark: build the reasoning-bank entry and, for an untested assumption on a
# goal that succeeded, the micro-hypothesis from flags; land them through reasoning-bank-add.sh
# and wm-append.sh; read each back; report whether the spark fired.
# Caller: the sq-016 spark handler. Usage, exit codes and what stays with the model:
# assumption-record.py.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/assumption-record.py" "$@"
