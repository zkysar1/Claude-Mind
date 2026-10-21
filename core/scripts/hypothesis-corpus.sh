#!/usr/bin/env bash
# hypothesis-corpus.sh — deduped hypothesis-corpus union: a census with positive
# controls, or an arm-aware grep (gap-144, gap-208; ). Read-only.
#
# Composes hypothesis-capitalization.py (the union, its live-wins precedence and the
# two health axes) and adds the stage x outcome cross-tab, the reconcile controls,
# --out and --grep. Flags, exit codes and the control list are in the module
# docstring of hypothesis_corpus.py; `--help` prints the flags.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/hypothesis_corpus.py" "$@"
