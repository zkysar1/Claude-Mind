#!/usr/bin/env bash
# git-history-purge.sh — run git-history-purge.py against a repository, with the
# locks a live checkout needs.
#
# The tool takes a path out of every commit that descends from the ONE commit
# that added it, and changes no other commit id (its docstring has the design).
# Two repositories given the same --bad and --path write the same new ids, so a
# clone migrates by itself, in any order, with no id map. This wrapper adds:
#   - --repo defaults to the checkout this script lives in;
#   - with --apply on a checkout (not a bare repository) it refuses while
#     another Body holds the tree lock (tree-lock.sh check, rc 1): that Body's
#     suite is running against this HEAD. --ignore-tree-lock overrides;
#   - with --apply on a checkout it holds the commit sweep's mkdir lock
#     (<checkout>/.iteration-commit-lock) while refs and files change, so an
#     iteration commit cannot interleave;
#   - a run that lost a race with a moving ref (exit 4) changed nothing, by the
#     tool's all-or-none ref move, and is tried again: three attempts in all.
#
# Usage:
#   git-history-purge.sh --bad <commit> --path <path> [--path <path> ...]
#                        [--repo <dir>] [--apply] [--ignore-tree-lock]
#                        [--skip-ref <ref-or-prefix>] [--map-out <file>]
#                        [--lock-wait <seconds>]
# Without --apply it plans only: no ref, no index and no file changes.
#
# Exit: 0 done, or nothing to do; 2 usage; 3 unsafe state (a held lock, a merge
# in progress); 4 a ref kept moving; 5 the tool's self-check failed.
set -uo pipefail
NAME="git-history-purge"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$SCRIPT_DIR/_python_launcher.sh"
PYLAUNCH="$(rt_python_launcher)" || PYLAUNCH=python3
TOOL="$SCRIPT_DIR/git-history-purge.py"
if command -v cygpath >/dev/null 2>&1; then TOOL="$(cygpath -m "$TOOL")"; fi

REPO=""
APPLY=0
IGNORE_TREE_LOCK=0
HAS_LOCK=0
declare -a ARGS=()
while [[ $# -gt 0 ]]; do
  case "$1" in
    --repo)
      [[ $# -ge 2 ]] || { echo "[$NAME] --repo needs a value" >&2; exit 2; }
      REPO="$2"; shift 2 ;;
    --repo=*) REPO="${1#--repo=}"; shift ;;
    --apply) APPLY=1; ARGS+=("$1"); shift ;;
    --ignore-tree-lock) IGNORE_TREE_LOCK=1; shift ;;
    --mkdir-lock|--mkdir-lock=*) HAS_LOCK=1; ARGS+=("$1"); shift ;;
    *) ARGS+=("$1"); shift ;;
  esac
done
[[ -n "$REPO" ]] || REPO="$(cd "$SCRIPT_DIR/../.." && pwd)"

BARE="$(git -C "$REPO" rev-parse --is-bare-repository 2>/dev/null)" || {
  echo "[$NAME] REFUSED (exit 2): $REPO is not a git repository" >&2
  exit 2
}
if [[ $APPLY -eq 1 && "$BARE" != "true" ]]; then
  TOP="$(git -C "$REPO" rev-parse --show-toplevel 2>/dev/null)" || TOP="$REPO"
  # The checkout's own tree-lock.sh answers first. A copy of this script run from a
  # scratch directory (a clone that lacks it, history-purge.md Limits) has no _paths.sh
  # beside a copied tree-lock.sh, which then fails rc 1 and reads as held ().
  TREE_LOCK="$TOP/core/scripts/tree-lock.sh"
  [[ -f "$TREE_LOCK" ]] || TREE_LOCK="$SCRIPT_DIR/tree-lock.sh"
  if [[ $IGNORE_TREE_LOCK -eq 0 && -f "$TREE_LOCK" ]]; then
    # rc 1 is the one refusal; any other rc is plumbing and means proceed, as the
    # push script reads it.
    _tl_out="$(bash "$TREE_LOCK" check --project-root "$TOP" 2>&1)"; _tl_rc=$?
    if [[ $_tl_rc -eq 1 ]]; then
      echo "[$NAME] REFUSED (exit 3): another Body holds this working tree, so its suite is running against this HEAD. Nothing changed. Run it again when the lock is gone, or pass --ignore-tree-lock. $_tl_out" >&2
      exit 3
    fi
  fi
  [[ $HAS_LOCK -eq 1 ]] || ARGS+=(--mkdir-lock "$TOP/.iteration-commit-lock")
fi

attempt=1
while :; do
  $PYLAUNCH "$TOOL" --repo "$REPO" "${ARGS[@]+"${ARGS[@]}"}"
  rc=$?
  if [[ $rc -eq 4 && $attempt -lt 3 ]]; then
    attempt=$((attempt + 1))
    echo "[$NAME] a ref moved under the run and nothing was changed: attempt $attempt of 3" >&2
    sleep 2
    continue
  fi
  exit $rc
done
