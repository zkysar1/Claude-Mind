#!/usr/bin/env bash
# gate-d-inject.sh — Gate D arm assignment + commons-pattern retrieval wrapper.
# Binding spec: Gate D methodology §4.2 / §9.3 (RATIFIED 2026-06-10). Thin
# wrapper over _gate_d.py: resolves paths, forwards --goal-id / --goal-text /
# --category, and GUARANTEES a single JSON object on stdout. On ANY failure it
# emits the fail-closed control record {"arm":"A","status":"error","patterns":[]}
# so the seam (aspirations-execute Step 5e) never breaks goal execution.
# ALWAYS exits 0. _gate_d.py reads GATE_D_CORPUS_PATH from the environment.
set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# Source _paths.sh for path/env consistency with the rest of the framework
# (exports PROJECT_ROOT etc). Non-fatal if it cannot load — _gate_d.py only
# needs GATE_D_CORPUS_PATH, which this wrapper resolves (see below) and exports
# for the _gate_d.py child.
# shellcheck disable=SC1091
source "$SCRIPT_DIR/_paths.sh" 2>/dev/null || true
# py -3 on Windows, python3 elsewhere: never a bare `py -3` (, guard-1098).
source "$SCRIPT_DIR/_python_launcher.sh"
PYLAUNCH="$(rt_python_launcher)" || PYLAUNCH=python3

# Corpus resolution (): GATE_D_CORPUS_PATH used to be a native-Windows
# absolute literal in .claude/settings.json that pointed at THIS repo's frozen
# corpus artifact. That literal fails on every non-Windows box, silently
# degrading arm B to no_patterns. The corpus is DEPLOYMENT DATA (original records
# of the deployment that froze it), so it lives in the world dir's config/ and
# never in the shipped framework tier (); derive it from WORLD_PATH
# (set by _paths.sh above). An explicit GATE_D_CORPUS_PATH (env or settings.json)
# still wins, so the settings var remains a valid override; the frozen name is
# NOT scanned for dynamically. A deployment without the file (or without
# WORLD_PATH) stays dormant: _gate_d.py reads an empty/missing path as no_patterns.
if [[ -z "${GATE_D_CORPUS_PATH:-}" && -n "${WORLD_PATH:-}" ]]; then
  GATE_D_CORPUS_PATH="$WORLD_PATH/config/gate-d-corpus-zds-2026-06-10.jsonl"
fi
export GATE_D_CORPUS_PATH

GOAL_ID=""; GOAL_TEXT=""; CATEGORY=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --goal-id)   GOAL_ID="${2:-}";   shift $(( $# >= 2 ? 2 : 1 )) ;;
    --goal-text) GOAL_TEXT="${2:-}"; shift $(( $# >= 2 ? 2 : 1 )) ;;
    --category)  CATEGORY="${2:-}";  shift $(( $# >= 2 ? 2 : 1 )) ;;
    *) shift ;;
  esac
done

# Pass every value as argv (NOT interpolated into Python source) — guard-165.
# py -3 launches the file directly (guard-368: no heredoc; guard-581: pass the
# .py path explicitly). On Windows the bash-agent-inject hook supplies PATH.
OUT="$($PYLAUNCH "$SCRIPT_DIR/_gate_d.py" --goal-id "$GOAL_ID" --goal-text "$GOAL_TEXT" --category "$CATEGORY" 2>/dev/null)"
if [[ -z "$OUT" ]]; then
  echo '{"arm":"A","status":"error","patterns":[]}'
else
  printf '%s\n' "$OUT"
fi
