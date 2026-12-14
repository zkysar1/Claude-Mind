#!/usr/bin/env bash
# worker-ref-carry-plan -- plan a per-file 3-way carry of a live worker ref's files onto HEAD, for the files
# 'worker-ref-consume.sh --port' refuses as drift (gap-554, ). READ-ONLY: it writes unreferenced
# git objects and, with --export, one new directory; it commits nothing and moves no ref. The verdicts, the
# checks and the exit codes are documented in worker_ref_carry_plan.py.
#
#   bash core/scripts/worker-ref-carry-plan.sh --ref <ref> --goal <goal-id> --path <file> [--path <file>]... \
#        [--append <file>]... [--from <commit>] [--onto <rev>] [--export <new-dir>] [--json]
#
# Exit 0 = plan ready, 4 = tree built but a check raised a warning, 3 = REFUSED (nothing built), 2 = usage.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/worker_ref_carry_plan.py" plan --repo "$PROJECT_ROOT" "$@"
