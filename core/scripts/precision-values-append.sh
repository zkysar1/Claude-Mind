#!/usr/bin/env bash
# precision-values-append.sh: append the precision manifest (stdin JSON) to a node's
# `## Verified Values`, dedup, re-read audit. See core/config/conventions/precision-encoding.md.
# Usage: echo '[{"label":..,"value":..,"unit":..,"context":..}]' | precision-values-append.sh --node-path <md> [--dry-run]
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/precision-values-append.py" "$@"
