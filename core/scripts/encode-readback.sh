#!/usr/bin/env bash
# encode-readback.sh — did the tree nodes THIS session encoded actually reach the store? ( part c)
#
# An own-cloud tree-node write can freeze silently: the merge handler refuses a same-heading divergence
# (guard-4778) and the refusal is invisible to the writer, so an encode pass prints ENCODED tree:<key> for
# an edit that never left the box (rb-9443: 11 nodes, ~2 days). This is the read-back that gates the
# summary's claim, as a script because a prose line in a SKILL.md is not a gate (guard-399).
#
# Usage: bash core/scripts/encode-readback.sh [--since <iso>] [--settle <seconds>]
#   --since   default: this session's started_at (session-binding-read.sh)
#   --settle  seconds to wait before ONE re-probe of a node that read DRIFT (default 60). A fresh DRIFT
#             right after an Edit can be the push hook and the front-matter-sync hook converging
#             (guard-6435), so a drift that clears on the re-probe is reported as converged, not as a wedge.
#
# Per node: IN-SYNC | CONVERGED | DRIFT | INDETERMINATE | PROBE-FAILED, then one summary line.
# Exit 0 nothing encoded or every node IN-SYNC/CONVERGED · 3 at least one DRIFT after the re-probe ·
# 4 at least one INDETERMINATE or PROBE-FAILED, no DRIFT (a probe that could not run is not a pass,
# guard-1760) · 2 usage or the attribution step itself failed.
# TREE-ONLY, as tree-edit-since.py is. Under STORAGE_BACKEND=local the file IS the store: every node reads
# IN-SYNC and the summary says the check was structural, never a measurement of a store.
set -uo pipefail
cd "$(dirname "$0")/.." && cd .. || exit 2
source core/scripts/_paths.sh

SINCE=""; SETTLE=60
while [ $# -gt 0 ]; do
  case "$1" in
    --since) SINCE="${2:-}"; shift $(( $# >= 2 ? 2 : 1 )) ;;
    --settle) SETTLE="${2:-}"; shift $(( $# >= 2 ? 2 : 1 )) ;;
    *) echo "usage: encode-readback.sh [--since <iso>] [--settle <seconds>]" >&2; exit 2 ;;
  esac
done
case "$SETTLE" in ''|*[!0-9]*) echo "encode-readback: --settle takes whole seconds" >&2; exit 2 ;; esac
[ -n "$SINCE" ] || SINCE=$(bash core/scripts/session-binding-read.sh "${MIND_SID:-}" --field started_at 2>/dev/null)
[ -n "$SINCE" ] || { echo "encode-readback: no --since and no session started_at to derive one" >&2; exit 2; }

source core/scripts/_python_launcher.sh
PYLAUNCH="$(rt_python_launcher)" || PYLAUNCH=python3
NODES=$($PYLAUNCH core/scripts/tree-edit-since.py "$SINCE" --list 2>/dev/null); LRC=$?
if [ "$LRC" = 1 ]; then echo "encode-readback: no tree node encoded by this session since $SINCE — nothing to read back"; exit 0; fi
[ "$LRC" = 0 ] || { echo "encode-readback: tree-edit-since.py --list failed rc=$LRC; the read-back did not run" >&2; exit 2; }

bash core/scripts/owncloud-flush.sh >/dev/null 2>&1 || true
probe() { bash core/scripts/backend-cat.sh head "world/knowledge/tree/$1" --exit-on-drift >/dev/null 2>&1; }

N=0; SYNC=0; CONV=0; DRIFT=0; BAD=0; DRIFTED=""
while IFS= read -r REL; do
  [ -n "$REL" ] || continue
  N=$((N+1))
  probe "$REL" </dev/null; RC=$?
  if [ "$RC" = 3 ]; then
    sleep "$SETTLE"; probe "$REL" </dev/null; RC2=$?
    if [ "$RC2" = 0 ]; then echo "CONVERGED       $REL (drift cleared on the re-probe after ${SETTLE}s)"; CONV=$((CONV+1)); continue; fi
    RC=$RC2
  fi
  case "$RC" in
    0) echo "IN-SYNC         $REL"; SYNC=$((SYNC+1)) ;;
    3) echo "DRIFT           $REL"; DRIFT=$((DRIFT+1)); DRIFTED="$DRIFTED $REL" ;;
    4) echo "INDETERMINATE   $REL"; BAD=$((BAD+1)) ;;
    *) echo "PROBE-FAILED    $REL (backend-cat rc=$RC)"; BAD=$((BAD+1)) ;;
  esac
done <<EOF
$NODES
EOF

echo "encode-readback: $N node(s): $SYNC in-sync, $CONV converged, $DRIFT drift, $BAD unverified (backend=${STORAGE_BACKEND:-unset}; since $SINCE)"
if [ "$DRIFT" -gt 0 ]; then
  echo "encode-readback: DO NOT print ENCODED for the DRIFT node(s). Diff store vs local first (backend-cat.sh cat), then repair per guard-4778 / rb-9443:$DRIFTED" >&2
  exit 3
fi
[ "$BAD" -gt 0 ] && exit 4
exit 0
