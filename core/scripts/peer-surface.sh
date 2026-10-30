#!/usr/bin/env bash
# peer-surface.sh -- compact cross-deployment peer summary for /prime Phase 2.
#
# Usage: bash core/scripts/peer-surface.sh [--window <dur>] [--json]
#   --window <dur>  board scan window (default 168h = 7d). A NARROW window can
#                   report "none" on a quiet week, which reads as "no channel";
#                   7d matches the window the convention itself measures over.
#   --json          machine-readable output (for tests / callers)
#
# FAIL-OPEN by contract: /prime is a hot path and this is an observability
# surface, never a gate. Every failure degrades to a pointer line and exit 0.
#
# Also prints ONE line per `backend: local` peer whose world this box holds a
# pointer for (PEER_WORLD_<ENV_ID> or `peer_world_path:`): a `/!\` line when that
# working copy holds posts of OURS that have not left it, else a positive or a
# "not checked" line (). One `git diff` per such peer; no pointer, no
# line. Detector and its limits: peer_surface.py::local_copy_report.
#
# Cost: ~1.5s end-to-end (measured on a Linux fleet box, warm daemon, 2026-07-30,
# when the reads ran one after another). Two bounded board reads dominate
# (coordination ~350ms, findings ~340ms); the rest is the team-state read plus
# three py -3 starts. Those two channels are where peer traffic actually lands --
# measured over the same 7d window, coordination 19 / findings 17, and general /
# decisions / reasoning ZERO. The three reads now run at the same time, so a run
# costs about its slowest read plus the parsing: 10.3-14.1 s on a loaded Windows
# box (2026-10-29, four interleaved rounds), against 19.6-78.4 s for the reads
# made one after another.
# Re-measure before quoting this number on another box or a cold daemon: the
# first board read after a daemon spawn measured 8.2s here.
#
# See core/config/conventions/cross-deployment-channel.md and peer_surface.py
# (which documents the three parse/predicate traps this surface encodes).
set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=/dev/null
source "$SCRIPT_DIR/_paths.sh" 2>/dev/null || true
# py -3 on Windows, python3 elsewhere: never a bare `py -3` (, guard-1098).
source "$SCRIPT_DIR/_python_launcher.sh"
PYLAUNCH="$(rt_python_launcher)" || PYLAUNCH=python3

WINDOW="168h"
WINDOW_LABEL="7d"
AS_JSON=""
while [ $# -gt 0 ]; do
    case "$1" in
        --window) WINDOW="${2:-168h}"; WINDOW_LABEL="$WINDOW"; shift $(( $# >= 2 ? 2 : 1 )) ;;
        --json)   AS_JSON="1"; shift ;;
        *)        shift ;;
    esac
done

cd "${PROJECT_ROOT:-$SCRIPT_DIR/../..}" 2>/dev/null || true

# ── The three daemon reads start first, all at once ──────────────────────
# Made one after another they were most of a run (2026-10-29, a loaded Windows
# box: team-state 2.6 s, the 7d coordination window 7.4 s, findings 3.7 s, of
# about 20 s). Each writes its own file while the registry and identity reads
# below run, and the files are read back in the sequential order, so
# peer_surface.py gets the same stdin and environment as before.
READS_DIR="$(mktemp -d 2>/dev/null)" || READS_DIR=""
if [ -z "$READS_DIR" ]; then
    echo "Peers: not checked (no temp dir for the daemon reads) — see core/config/conventions/cross-deployment-channel.md"
    exit 0
fi
trap 'rm -rf "$READS_DIR"' EXIT
READ_PIDS=()

# ── Live local roster (team-state agent_status), for excluding local authors ──
# Fail-open to empty: an empty roster never inflates the peer count (attribution
# requires independent @env-id evidence), it only makes the excluded-author
# footnote noisier.
(
    ROSTER=$(bash core/scripts/team-state-read.sh --json 2>/dev/null | $PYLAUNCH -c '
import sys, json
try:
    d = json.load(sys.stdin)
    print(",".join(sorted((d.get("agent_status") or {}).keys())))
except Exception:
    print("")
' 2>/dev/null) || ROSTER=""
    printf '%s' "$ROSTER" > "$READS_DIR/roster"
) &
READ_PIDS+=("$!")

# ── Board scan: only the channels peer traffic actually lands on ─────────
for ch in coordination findings; do
    bash core/scripts/board-read.sh --channel "$ch" --since "$WINDOW" --json > "$READS_DIR/$ch" 2>/dev/null &
    READ_PIDS+=("$!")
done

# ── Registry: one tiny committed YAML per known deployment ───────────────
# Read with grep rather than a YAML parser: these files are two-field and
# committed under core/, so they are always locally readable (no chicken-and-egg
# with the own-cloud store one of them configures).
REGISTRY="{}"
if [ -d core/config/environments ]; then
    REGISTRY=$(
        for f in core/config/environments/*.yaml; do
            [ -f "$f" ] || continue
            eid=$(grep -m1 '^environment_id:' "$f" 2>/dev/null | sed 's/^environment_id:[[:space:]]*//')
            bk=$(grep -m1 '^backend:' "$f" 2>/dev/null | sed 's/^backend:[[:space:]]*//')
            [ -n "$eid" ] && printf '%s\t%s\n' "$eid" "$bk"
        done | $PYLAUNCH -c '
import sys, json
out = {}
for line in sys.stdin:
    parts = line.rstrip("\n").split("\t")
    if parts and parts[0]:
        out[parts[0]] = parts[1] if len(parts) > 1 else ""
print(json.dumps(out))
' 2>/dev/null
    )
    [ -n "$REGISTRY" ] || REGISTRY="{}"
fi

# ── Self identity: env var wins, else .env.local ─────────────────────────
SELF_ENV="${ENVIRONMENT_ID:-}"
if [ -z "$SELF_ENV" ] && [ -f .env.local ]; then
    SELF_ENV=$(grep -m1 '^ENVIRONMENT_ID=' .env.local 2>/dev/null | cut -d= -f2- | tr -d '"'"'"' \r')
fi

# ── Collect the reads, in the order the sequential version made them ─────
wait "${READ_PIDS[@]}"
ROSTER=""
[ -f "$READS_DIR/roster" ] && ROSTER=$(<"$READS_DIR/roster")
# One cat inside one $( ): the bytes, and the trailing-newline strip, of the
# old loop that captured both board reads in a single substitution.
BOARD=$(cat "$READS_DIR/coordination" "$READS_DIR/findings" 2>/dev/null)

printf '%s\n' "$BOARD" | \
    PEER_SELF_ENV="$SELF_ENV" PEER_REGISTRY="$REGISTRY" PEER_ROSTER="$ROSTER" \
    PEER_WINDOW="$WINDOW_LABEL" PEER_JSON="$AS_JSON" \
    $PYLAUNCH core/scripts/peer_surface.py 2>/dev/null

# Never fail the caller: /prime treats this as observability, not a gate.
exit 0
