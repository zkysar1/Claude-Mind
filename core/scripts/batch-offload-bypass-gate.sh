#!/usr/bin/env bash
# batch-offload-bypass-gate.sh — thin .sh entry for the settings.json slot.
# The matching logic lives in batch-offload-bypass-gate.py (one source of
# truth for the pattern); this shell resolves the python interpreter the same
# way run-full-suite.sh does (: _paths.sh puts core/scripts/
# .python-shim on PATH on boxes where that shim IS python3) and fails open —
# an advisory hook that cannot even run must never block a tool call, so any
# error is exit 0 with a note on stderr. Advisory only; see the .py header
# ( stage 2, plan  section 3).
set -uo pipefail
# : leave before _paths.sh when the raw payload lacks the text run-full-suite (RUNNER_RE needs it).
# A superset, so a finding is never skipped; see _hook_bash_cheap.sh.
if source "${BASH_SOURCE[0]%/*}/_hook_bash_cheap.sh" 2>/dev/null && hook_bash_cannot_fire 'run-full-suite'; then exit 0; fi

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
[ -f "$HERE/_paths.sh" ] && . "$HERE/_paths.sh"
PY="$(command -v python3 || true)"
[ -n "$PY" ] || { echo "[batch-offload-bypass-gate] python3 unresolvable — advisory skipped (fail open)" >&2; exit 0; }
# NO stderr redirect here: the advisory text IS the python process's stderr
# (the channel operators and agent turns see). The first version had 2>/dev/null
# on this line and the hook was silent in every test case — the advisory was
# generated and destroyed in the same call (measured 2026-10-18, 7-case matrix
# went 2-silent where 2-advisory were expected).
"$PY" "$HERE/batch-offload-bypass-gate.py"
rc=$?
[ "$rc" -eq 0 ] || echo "[batch-offload-bypass-gate] advisory errored (rc=$rc) — fail open, ALLOW" >&2
exit 0
