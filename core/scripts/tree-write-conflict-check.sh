#!/usr/bin/env bash
# tree-write-conflict-check.sh — thin wrapper for tree-write-conflict-check.py
# (). Reports NEW rows of the tree-write fence ledger, once each; see the
# .py docstring for which rows count, why the watermark is a digest set, and the
# board / Investigate-goal decisions.
#
# --apply remembers the rows reported (the always-run battery passes it). Without
# it nothing is remembered, so a manual run never swallows a finding.
#
# Fail-open by design: an always-run precheck lane must never block the loop, so
# any wrapper-level failure still exits 0 with a structured line (guard-614).
#
# Args pass straight through ("$@") — deliberately NO bash-side arg parsing, so
# there is no `shift 2` to get wrong (guard-1224) and exactly one parser owns the
# flag surface (the .py's argparse). Add flags THERE, never here.
set -uo pipefail
_SELF="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=/dev/null
source "$_SELF/_paths.sh" 2>/dev/null || true
python3 "$_SELF/tree-write-conflict-check.py" "$@" \
  || echo '{"check":"tree-write-conflict","new_diverged":0,"nodes":[],"conflicts":[],"failed":["wrapper_failed — run py -3 core/scripts/tree-write-conflict-check.py directly"]}'
exit 0
