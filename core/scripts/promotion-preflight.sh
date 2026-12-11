#!/usr/bin/env bash
# Promotion preflight drift gate — thin wrapper.
#
# Standalone READ-ONLY cross-repo audit tool (NOT a daemon endpoint, so no
# runtime/daemon dependency and no Python-CLI-fallback concern — it never
# touches agent state). Run it BEFORE any framework promotion (overwrite of a
# downstream repo) to surface content the target leads on that a blind mirror
# would clobber. See core/scripts/promotion-preflight.py for the full contract.
#
# Usage:
#   bash core/scripts/promotion-preflight.sh --source <incoming_repo> --target <repo_to_overwrite> [--strict] [--json]
#       [--import-closure [--kept REL ...]]   # also fail when a copied .py imports what the target will not hold
set -euo pipefail
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SCRIPT="$DIR/promotion-preflight.py"
# Windows: `py -3 <file>` avoids the Microsoft Store python3 stub (see
# core/config/conventions/python-invocation.md). Fall back to python3 (shimmed
# by the PreToolUse hook) only if the py launcher is absent.
if command -v py >/dev/null 2>&1; then PY=(py -3); else PY=(python3); fi
# A bare guard-NNN / rb-NNN in promoted rule or convention prose names an unrelated
# record on every downstream Mind (). Refuse BEFORE the drift audit (exit 2,
# same as DRIFT); the findings go to stderr so --json stdout stays parseable.
SRC=""; prev=""
for a in "$@"; do [ "$prev" = "--source" ] && SRC="$a"; prev="$a"; done
if [ -n "$SRC" ] && [ ! -f "$DIR/check-bare-store-ids.py" ]; then
  echo "promotion-preflight: NOTE bare-store-id check not run — check-bare-store-ids.py is absent beside this wrapper" >&2
elif [ -n "$SRC" ]; then
  "${PY[@]}" "$DIR/check-bare-store-ids.py" --root "$SRC" >&2 || {
    echo "promotion-preflight: REFUSED — bare store id citation(s) in the source (see above)" >&2; exit 2; }
fi
exec "${PY[@]}" "$SCRIPT" "$@"
