#!/usr/bin/env bash
# history-purge-check.sh — bring this clone over when its remote purged a path from history.
#
# WHY. git-history-purge.sh, run on the server, takes an oversized path out of every
# commit that descends from the commit that added it, so those commits get new ids.
# Every clone still holds the old ones. A clone that merges the server's new line into
# its old one joins the two histories, and its next push carries the purged object
# back: the server refuses it and the box can no longer publish. Each clone has to run
# the same purge on itself, once. iteration-push.sh calls this script after its fetch
# and before any merge, so that happens without anyone remembering.
#
# HOW A CLONE LEARNS OF A PURGE. From core/config/history-purges.tsv, read FROM THE
# FETCHED REMOTE REF (origin/main), never from the working tree. One line per purge:
#     <commit that added the path><TAB><path>[<TAB><path>...]
#
# A LINE ALONE MOVES NOTHING. That file is an ordinary tracked file and any commit can
# add a line to it. A line is acted on only when all three hold:
#   1. this clone has the commit, and a ref or worktree HEAD here still descends from it;
#   2. the remote ref does NOT descend from it: the remote no longer has that history;
#   3. the remote ref DOES hold the commit's twin, the one commit a purge of exactly
#      those paths writes (git-history-purge.py --require-twin-on). This is the proof
#      that the remote made this very purge.
# A line that fails 2 names a purge the remote has not made, or not yet: nothing
# happens, and nothing is said. A line that passes 2 and fails 3 names something the
# remote never did: one WARN line, nothing changes.
#
# WHAT A MIGRATION DOES. git-history-purge.sh --apply: every ref and worktree HEAD that
# held the commit moves to its twin, the path leaves the index and the working files,
# unpushed commits and uncommitted work stay, and a merge this clone already made
# between the old line and the new one is folded back. The twins are the ids the
# server wrote, so nothing is carried between the two. Then the commit ids that
# iteration-push.sh keeps under the git dir (scan watermarks, publish markers) move to
# their twins, so no scan walks the purged range a second time. The old and new ids of
# this clone are kept in <git dir>/history-purged/<commit>.map.
#
# Usage: history-purge-check.sh [--repo <dir>] [--ref <remote ref>] [--dry-run]
#   --repo     the checkout (default: the one this script lives in)
#   --ref      the remote ref that carries the list and the proof (default: origin/main)
#   --dry-run  say what a real run would migrate; change nothing
# Stdout: one line per thing worth knowing, each starting "history-purge:", and nothing
# when there is nothing to do.
# Exit: 0 nothing to do, or migrated. 10 a purge the remote made is still pending here:
# the caller must not merge or push in this run. 2 usage. A step that cannot run says
# so and counts as nothing to do: a check that is broken must not stop a sync.
set -uo pipefail
NAME="history-purge"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REG="core/config/history-purges.tsv"

REPO=""
REF="origin/main"
DRY=0
while [ $# -gt 0 ]; do
  case "$1" in
    --repo) [ $# -ge 2 ] || { echo "$NAME: --repo needs a value" >&2; exit 2; }; REPO="$2"; shift 2;;
    --ref)  [ $# -ge 2 ] || { echo "$NAME: --ref needs a value" >&2; exit 2; }; REF="$2"; shift 2;;
    --dry-run) DRY=1; shift;;
    -h|--help) sed -n '2,/^set -uo pipefail$/p' "${BASH_SOURCE[0]}" | sed '$d' | sed 's/^# \{0,1\}//'; exit 0;;
    *) echo "$NAME: unknown option '$1': nothing was checked" >&2; exit 2;;
  esac
done
[ -n "$REPO" ] || REPO="$(cd "$SCRIPT_DIR/../.." && pwd)"
if command -v cygpath >/dev/null 2>&1; then REPO="$(cygpath -m "$REPO" || printf '%s' "$REPO")"; fi

say() { printf '%s: %s\n' "$NAME" "$*"; }
g() { git -C "$REPO" "$@"; }

LIST="$(g show "$REF:$REG" 2>/dev/null)" || exit 0   # no list on that ref: this remote never purged anything
[ -n "$LIST" ] || exit 0
COMMON="$(g rev-parse --git-common-dir 2>/dev/null)" || exit 0
case "$COMMON" in
  /*|[A-Za-z]:*) ;;
  *) COMMON="$REPO/$COMMON";;
esac

# 0 when a ref or a worktree HEAD of this clone still descends from commit $1.
holds() {
  local _h
  [ -n "$(g for-each-ref --count=1 --contains "$1" --format='%(refname)' 2>/dev/null)" ] && return 0
  while IFS= read -r _h; do
    [ -n "$_h" ] && g merge-base --is-ancestor "$1" "$_h" 2>/dev/null && return 0
  done < <(g worktree list --porcelain 2>/dev/null | sed -n 's/^HEAD //p')
  return 1
}

# Move the commit ids iteration-push.sh keeps under the git dir to their twins. $1 = a
# file of "old new" lines. A kept id that has no twin is left as it is.
move_kept_ids() {
  local _f _first _id _new
  for _f in "$COMMON"/iteration-push-*watermark "$COMMON"/iteration-push-*-published \
            "$COMMON"/worktrees/*/iteration-push-*watermark "$COMMON"/worktrees/*/iteration-push-*-published; do
    [ -f "$_f" ] || continue
    _first="$(head -n 1 "$_f" 2>/dev/null)" || continue
    _id="${_first%% *}"
    _new="$(awk -v o="$_id" '$1 == o { print $2; exit }' "$1" 2>/dev/null)"
    [ -n "$_new" ] || continue
    { printf '%s%s\n' "$_new" "${_first#"$_id"}" >"$_f.tmp" && mv -f "$_f.tmp" "$_f"; } 2>/dev/null \
      || rm -f "$_f.tmp" 2>/dev/null
  done
}

# The checkout's own tree-lock.sh answers first, as in git-history-purge.sh: a copy of
# this script run from a scratch directory has no _paths.sh beside a copied one ().
TREE_LOCK="$REPO/core/scripts/tree-lock.sh"
[ -f "$TREE_LOCK" ] || TREE_LOCK="$SCRIPT_DIR/tree-lock.sh"

PENDING=0
while IFS= read -r line || [ -n "$line" ]; do
  line="${line%$'\r'}"
  case "$line" in ''|'#'*) continue;; esac
  IFS=$'\t' read -r -a f <<<"$line"
  sha="${f[0]:-}"
  paths=()
  for p in "${f[@]:1}"; do [ -n "$p" ] && paths+=("$p"); done
  if [ "${#sha}" -ne 40 ] || [ -n "${sha//[0-9a-f]/}" ] || [ "${#paths[@]}" -eq 0 ]; then
    say "WARN: a line of $REG at $REF is not '<40-hex commit><TAB><path>': ignored"
    continue
  fi
  g cat-file -e "${sha}^{commit}" 2>/dev/null || continue   # never fetched here, or gc already took it
  holds "$sha" || continue                                  # nothing here descends from it
  g merge-base --is-ancestor "$sha" "$REF" 2>/dev/null; rc=$?
  [ "$rc" -eq 1 ] || continue   # 0: the remote still has it, so it made no purge (yet); else: could not tell
  what="${paths[*]}"
  if [ "$DRY" = 1 ]; then
    say "dry-run: this clone descends from ${sha:0:12}, which $REF no longer holds. A real run would migrate it off $what"
    continue
  fi
  # This session's own suite reads this HEAD. The wrapper refuses for another Body's
  # lock; a lock this session holds reads as free there, so it is asked for here.
  if [ -f "$TREE_LOCK" ] \
     && bash "$TREE_LOCK" held-by-me --project-root "$REPO" >/dev/null 2>&1; then
    PENDING=1
    say "PENDING: $REF purged $what from ${sha:0:12} on, and this session's own suite holds the working tree: a migration moves HEAD under it. It is tried again at the next sync."
    continue
  fi
  map="$COMMON/history-purge-map.$$"
  rm -f "$map" 2>/dev/null
  args=(--repo "$REPO" --bad "$sha" --require-twin-on "$REF" --map-out "$map" --apply)
  for p in "${paths[@]}"; do args+=(--path "$p"); done
  out="$(bash "$SCRIPT_DIR/git-history-purge.sh" "${args[@]}" 2>&1 >/dev/null)"; rc=$?
  why="$(printf '%s\n' "$out" | awk 'NF' | tail -n 1)"
  why="${why#\[git-history-purge\] }"
  case "$rc" in
    0)
      if [ -s "$map" ]; then
        move_kept_ids "$map"
        kept="$COMMON/history-purged/$sha.map"
        { mkdir -p "$COMMON/history-purged" && cat "$map" >>"$kept"; } 2>/dev/null || kept="(not kept)"
        say "migrated: $REF purged $what from ${sha:0:12} on, and this clone now follows the new line ($why). Old and new commit ids: $kept"
      fi;;   # else only a stash or a tag holds it: the tool leaves those alone
    6) say "WARN: $REG at $REF lists ${sha:0:12}; $REF no longer holds that commit but does not hold its twin either, so this is not a purge that remote made. Nothing changed. ($why)";;
    2) say "WARN: the line for ${sha:0:12} in $REG at $REF cannot be applied as written. Nothing changed. ($why)";;
    *) PENDING=1
       say "PENDING: $REF purged $what from ${sha:0:12} on, and this clone could not be migrated now (exit $rc: $why). It is tried again at the next sync.";;
  esac
  rm -f "$map" 2>/dev/null
done <<<"$LIST"

[ "$PENDING" = 1 ] && exit 10
exit 0
