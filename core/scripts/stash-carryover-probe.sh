#!/usr/bin/env bash
# stash-carryover-probe.sh — report-only observability probe for non-empty
# `git stash` entries (aspirations-precheck Phase 0-pre.0c, ).
#
# Same contract as its sibling branch-stall-probe.sh (Phase 0-pre.0c.5): cheap,
# per-iteration, REPORT-ONLY, quiet on the common empty case, fail-open on every
# error. It never blocks, defers, mutates state, or exits non-zero.
#
# ── WHY IT EXISTS ───────────────────────────────────────────────────────────
# Stash entries are invisible to `git status` and therefore an undetectable
# cross-session/cross-agent working-tree carryover risk. Origin incident
# (): an externally-created stash (92543f81 at 12:15) silently shelved
# ~10 min of alpha-LLM working-tree work before manual recovery via
# `git checkout 92543f81 -- <files>`. Defense-in-depth observability, NOT a gate
# — it never blocks, defers, or mutates state; it only warns.
#
# Until this script the skill had the model run `git stash list`, count the
# lines and format the warning itself; the lines below are the skill's own.
#
# ── USAGE ───────────────────────────────────────────────────────────────────
#   bash core/scripts/stash-carryover-probe.sh [--repo <path>]
# Prints NOTHING when there are no stashes. Exit is ALWAYS 0.
set -uo pipefail

REPO=""
while [ $# -gt 0 ]; do
  case "$1" in
    --repo) REPO="${2:-}"; shift $(( $# >= 2 ? 2 : 1 )) ;;
    *)      shift ;;
  esac
done
if [ -z "$REPO" ]; then
  REPO="$(cd "$(dirname "$0")/../.." && pwd)"
fi

# Single local git read (sub-second; reads .git/refs/stash). Any git error
# (no repo, unreadable refs) is swallowed: quiet, exit 0.
LIST="$(git -C "$REPO" stash list 2>/dev/null)" || exit 0
[ -n "$LIST" ] || exit 0

COUNT="$(printf '%s\n' "$LIST" | wc -l | tr -d ' ')"
SHOWN=$(( COUNT < 5 ? COUNT : 5 ))
echo "▸ ⚠ STASH CARRYOVER: ${COUNT} non-empty git stash(es) — invisible to \`git status\`, possible cross-session/cross-agent working-tree carryover. First ${SHOWN}:"
printf '%s\n' "$LIST" | head -n 5 | sed 's/^/    /'
echo "    Recover via \`git stash show -p stash@{N}\` then \`git stash pop\`, or \`git stash drop\` once confirmed obsolete (g-115-1127)."
exit 0
