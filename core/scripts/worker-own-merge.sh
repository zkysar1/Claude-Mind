#!/usr/bin/env bash
# worker-own-merge.sh — the Body that WROTE conflicting commits resolves the
# conflict on its OWN branch, so the carrier fast-forwards past origin/main.
#
#  (decision: 2026-11-02). Pairs with iteration-push.sh --push-worker-ref
# (which pushes the carrier) and worker-ref-consume.sh (the reducer-side drain).
# When a worker's carrier ref conflicts with origin/main, the reducer marks it
# STOP and no one resolves it — the worker keeps committing on a stale base and
# the staleness grows without bound. This script lets the worker merge
# origin/main into its own branch, resolve framework-code conflicts, and push
# the result to its carrier ref. The reducer then sees a clean ref.
#
# ONLY the worker Body that owns the carrier may run this. Shared runtime store
# conflicts (agents/**) are REFUSED — those have complex merge semantics that
# the reducer's merge drivers handle. Framework code (core/**, .claude/**) is
# the resolution target.
#
# The slot can also hold a commit this checkout lacks (another seat pushed onto it, or HEAD
# was moved back). The slot only ever advances, so HEAD can never be pushed over it: start
# first merges the slot's own tip into HEAD (a FOLD), then merges origin/main. A fold that
# conflicts stops at RESOLVE like any other; continue commits it and goes on to origin/main
# in the same call, so continue can itself exit 2 ().
#
# A purge origin made of its own history (git-history-purge.sh, ) that this clone has not taken yet
# is taken first: start runs history-purge-check.sh right after its fetch, before it takes the tree lock and
# before any merge. Merging origin/main into the old line joins the two histories, and origin refuses the push
# that carries the purged object back. A purge that cannot be applied now (exit 10) refuses start, rc=1.
#
# start needs every file the incoming range changes to be CLEAN in this checkout: git refuses the merge itself over
# uncommitted edits, or untracked files, on a path origin also changed (a dirty-tree overlap: rc=1, nothing unmerged,
# nothing merged). start names the paths and the remedy by path class (): a shared store with a merge driver
# wired is committed pathspec-limited, a shared store with none is escalated, any other path is committed with its unit
# or goes to clear-leftovers. Under a conflict streak nothing else clears them: iteration-push computes its merge off the
# tree, so its dirty-tree heal never runs after the merge-tree finds the conflict.
#
# Usage:
#   bash core/scripts/worker-own-merge.sh start     # clear a leftover rebase, fetch, merge --no-commit origin/main
#   bash core/scripts/worker-own-merge.sh continue   # after manual resolution, test + commit + push
#   bash core/scripts/worker-own-merge.sh abort      # cancel the merge
#   bash core/scripts/worker-own-merge.sh clear-leftovers <path>...
#                     # archive, then restore to HEAD, uncommitted leftovers of an
#                     # EARLIER unit that block the integrate (dirty-defer shape)
#
# clear-leftovers (): a dirty-defer on a worker Body's own checkout is
# the Body's alone to clear: the reducer cannot reach it, so routing it there
# stranded a Body 12 h and 434 commits behind (2026-11-27). Each path is
# copied (worktree, index, diff against HEAD) with SHA256SUMS and a RECEIPT.md
# under <agent dir>/temp/checkout-leftovers-<stamp>/ (.archive-marker first, so
# the temp purge keeps it), the copies are verified against their sources, and
# only then is the path restored to HEAD (an untracked or added path is
# removed). A path changed by the unit the Body holds is committed with that
# unit instead. Shared-store paths (agents/**, .mind-data/**) are refused.
#
# Exit codes:
#   0  success (CLEAN, DONE, or ABORT)
#   1  error or refusal (start refuses a detached HEAD: a merge there moves no branch)
#   2  merge conflicts need resolution (RESOLVE). continue returns it too, when the fold
#      is committed and origin/main then conflicts
#   3  tests failed after resolution (TESTS-FAILED)
#
# Contract:
#   - Integrate with git merge, NEVER rebase (guard-1023).
#   - Only the reducer pushes main. This pushes only the worker's own carrier ref.
#   - No --force push. The carrier only ever advances for a given body.
#   - Shared-store conflicts (agents/**) trigger an immediate abort + refusal.
#   - The tree-lock () is checked/acquired to prevent co-resident
#     Body collisions — two Bodies CAN share one working tree.
#
# Origin:  (bravo, decision 2026-11-02: the Body that wrote a conflict
#         resolves it on its own carrier).

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# --- Resolve paths ----------------------------------------------------------
# Source _paths.sh for PROJECT_ROOT, MIND_AGENT, etc.  Only if available
# (tests may run without it).
if [ -f "$SCRIPT_DIR/_paths.sh" ]; then
  # shellcheck disable=SC1091
  source "$SCRIPT_DIR/_paths.sh"
fi

REPO="${WORKER_OWN_MERGE_REPO:-${PROJECT_ROOT:-$(git rev-parse --show-toplevel 2>/dev/null || pwd)}}"
AGENT="${MIND_AGENT:-}"
SID="${MIND_SID:-}"

log() { printf '[worker-own-merge] %s\n' "$*" >&2; }

# --- Arg parse --------------------------------------------------------------
CMD="${1:-}"
shift 2>/dev/null || true

case "$CMD" in
  start|continue|abort|clear-leftovers) ;;
  *)
    log "usage: worker-own-merge.sh {start|continue|abort|clear-leftovers <path>...}"
    log "  start     fetch origin/main + merge --no-commit --no-ff"
    log "  continue  after resolution: test + commit + push carrier"
    log "  abort     cancel the in-progress merge"
    log "  clear-leftovers <path>...  archive, then restore to HEAD, an earlier unit's leftovers"
    exit 1
    ;;
esac
LEFTOVER_PATHS=("$@")

# --- Helpers ----------------------------------------------------------------
GITDIR="$(git -C "$REPO" rev-parse --git-dir 2>/dev/null)"
# Normalise to absolute for robust checks.
case "$GITDIR" in
  /*) ;;
  *)  GITDIR="$REPO/$GITDIR" ;;
esac

# --- Shared untrack-ahead machinery () ------------------------------
# The untrack-ahead functions (, ) and the post-merge
# agents/-ignore assert () live in _git_untrack.sh so this script and
# iteration-push.sh share the same implementation. Sourcing here, after REPO/
# GITDIR are defined and before the merge targets are resolved.
UPSTREAM="origin/main"
# shellcheck disable=SC1091
source "$SCRIPT_DIR/_git_untrack.sh"

# Path file: the conflicted paths recorded at RESOLVE time. Used by continue
# for scoped marker check and scoped tests (avoids scanning hundreds of files
# from a 400+ commit merge-base).
OWN_MERGE_PATHS_FILE="$GITDIR/OWN_MERGE_PATHS"
# Stage file: written beside it when the merge left open is a FOLD of the slot's own tip
# ("fold <sha>"), so continue knows origin/main is still to come. Absent = the origin/main merge.
OWN_MERGE_STAGE_FILE="$GITDIR/OWN_MERGE_STAGE"

_merge_in_progress() {
  [ -f "$GITDIR/MERGE_HEAD" ]
}

_rebase_in_progress() {
  [ -d "$GITDIR/rebase-merge" ] || [ -d "$GITDIR/rebase-apply" ]
}

# Carrier ref: refs/workers/<agent>/<sid> — same derivation as
# _ip_push_worker_ref in iteration-push.sh.
_carrier_ref() {
  printf 'refs/workers/%s/%s' "$AGENT" "$SID"
}

# Classify a path as shared-store or framework.  Shared-store paths are
# refused for manual resolution; framework paths are allowed.
#   agents/**  → shared (agent state files, tracked in git)
#   .mind-data/** → shared (local storage root, may be tracked on some configs)
# Everything else (core/**, .claude/**, world/scripts/**, etc.) → framework.
_is_shared_store_path() {
  local p="$1"
  case "$p" in
    agents/*|.mind-data/*) return 0 ;;
    *) return 1 ;;
  esac
}

# Is <path> routed to a merge driver this checkout can RUN? Both legs are tested: .gitattributes is committed, but a
# custom driver lives in .git/config, which is registered per clone, and where it never was git falls back to its
# text merge silently (guard-3130). The same test as iteration-push.sh _ip_git_mergeable, plus the built-in `union`
# driver, which is never registered in config ().
_git_driver_wired() {
  local drv
  drv="$(git -C "$REPO" check-attr merge -- "$1" 2>/dev/null || true)"
  drv="${drv##*: }"
  case "$drv" in
    union) return 0 ;;
    ''|unspecified|unset|set|text|binary) return 1 ;;
  esac
  [ -n "$(git -C "$REPO" config --get "merge.$drv.driver" 2>/dev/null)" ]
}

# A dirty-tree overlap (, ): git refused the merge itself, because uncommitted edits, or untracked
# files, sit on paths the incoming range also changes. Nothing is unmerged and nothing was merged. Name each path and what
# to do with it BY PATH CLASS, the split worker-loop-rare-branches.md makes for shape=dirty-defer:
#   shared store (agents/**, .mind-data/**) with a merge driver wired: commit exactly those paths. The subject has the
#     shape the git-drift probe counts as no work (agent-watchdog.py _SELF_HEAL_SUBJECT_GREP); a placeholder subject adds
#     work commits toward its ahead threshold. An untracked path origin also added commits the same way, and the driver
#     unions the two adds.
#   shared store with NO driver wired: neither committed nor cleared. The commit would meet a both-sides change that start
#     refuses on a shared store, and a clear drops a partner's state (guard-7393).
#   any other path: an edit of the unit you hold is committed with that unit; an earlier unit's leftover goes through
#     clear-leftovers, which archives it first (it removes an untracked path origin added).
_name_dirty_overlap() {
  local what="$1" blocking="$2" p list
  local wired=() unwired=() other=()
  log "REFUSED — uncommitted local changes overlap files $what changed (a dirty-tree overlap, not a content conflict); nothing was merged or changed:"
  while IFS= read -r p; do
    [ -z "$p" ] && continue
    log "  $p"
    if ! _is_shared_store_path "$p"; then
      other+=("$p")
    elif _git_driver_wired "$p"; then
      wired+=("$p")
    else
      unwired+=("$p")
    fi
  done <<< "$blocking"
  if [ "${#wired[@]}" -gt 0 ]; then
    list="$(printf '%q ' "${wired[@]}")"; list="${list% }"
    log "  Remedy, shared stores with a merge driver wired: commit exactly these (read each one's deletions first, guard-1848):"
    log "    git add -- $list && git commit -m 'chore(${AGENT:-agent}): pre-merge ledger churn (iteration-push self-heal shape, own-merge start)' -- $list"
  fi
  if [ "${#unwired[@]}" -gt 0 ]; then
    log "  Remedy, shared stores with NO merge driver wired (${unwired[*]}): commit nothing and clear nothing. A commit meets a"
    log "    both-sides change that start refuses on a shared store, and a clear drops a partner's state (guard-7393)."
    log "    Post the merge-wedge escalation naming these paths (worker-loop-rare-branches.md, Merge escalation)."
  fi
  if [ "${#other[@]}" -gt 0 ]; then
    list="$(printf '%q ' "${other[@]}")"; list="${list% }"
    log "  Remedy, any other path: an edit of the unit you hold is committed with that unit"
    log "    (git add -- <path> && git commit -m '<message>' -- <path>); an earlier unit's leftover is archived, then restored or removed:"
    log "    bash core/scripts/worker-own-merge.sh clear-leftovers $list"
  fi
  log "  Then run start again."
}

# Read OWN_MERGE_PATHS into an array.  Returns 1 if file missing.
_read_conflict_paths() {
  _CONFLICT_PATHS=()
  if [ ! -f "$OWN_MERGE_PATHS_FILE" ]; then
    return 1
  fi
  local p
  while IFS= read -r p; do
    [ -z "$p" ] && continue
    _CONFLICT_PATHS+=("$p")
  done < "$OWN_MERGE_PATHS_FILE"
  return 0
}

_remove_conflict_paths_file() {
  rm -f "$OWN_MERGE_PATHS_FILE" "$OWN_MERGE_STAGE_FILE" 2>/dev/null || true
}

# --- Tree-lock gate () --------------------------------------------
# Two Bodies CAN share one working tree; the tree-lock prevents concurrent git
# operations.  Reuse the same lock iteration-push.sh checks.
_treelock_check() {
  if [ -x "$SCRIPT_DIR/tree-lock.sh" ]; then
    local out rc
    out="$(bash "$SCRIPT_DIR/tree-lock.sh" check --project-root "$REPO" 2>&1)"; rc=$?
    if [ "$rc" -eq 1 ]; then
      log "tree-lock: held by another session — refusing own-merge. ${out}"
      return 1
    fi
    # rc=0 (proceed) or rc=2 (plumbing failure) → fail-open
  fi
  return 0
}

_treelock_acquire() {
  if [ -x "$SCRIPT_DIR/tree-lock.sh" ]; then
    bash "$SCRIPT_DIR/tree-lock.sh" acquire --reason "own-merge" --ttl 300 \
      --project-root "$REPO" 2>/dev/null || true
  fi
}

_treelock_release() {
  if [ -x "$SCRIPT_DIR/tree-lock.sh" ]; then
    bash "$SCRIPT_DIR/tree-lock.sh" release --project-root "$REPO" 2>/dev/null || true
  fi
}

# --- Worker context gate ----------------------------------------------------
# Refuse unless this is a worker Body: MIND_AGENT + MIND_SID must be set.
# Same check as iteration-push.sh _ip_push_worker_ref (line 305).
_require_worker_context() {
  if [ -z "$AGENT" ] || [ -z "$SID" ]; then
    log "REFUSED — not a worker Body context (MIND_AGENT='$AGENT', MIND_SID='$SID')."
    log "  own-merge requires both MIND_AGENT and MIND_SID."
    exit 1
  fi
}

# --- Row count before a fold () --------------------------------
# The count iteration-push takes before its own merges (row-loss-guard.py, ;
# guard-6539), taken before a fold: append-only ledger rows that are in HEAD, absent from the
# merge result and not deleted by the tip being folded in (every merge base, then the tip's
# history: ). merge-tree is a dry run (no worktree, no index) and prints the result
# tree even when the merge conflicts. Exits 1 on a counted loss; a merge that cannot be
# counted is not stopped.
_refuse_fold_on_row_loss() {  # $1 = the slot's tip
  [ -f "$SCRIPT_DIR/row-loss-guard.py" ] || return 0
  local head tree out rc
  head="$(git -C "$REPO" rev-parse HEAD 2>/dev/null)" || return 0
  tree="$(git -C "$REPO" merge-tree --write-tree --name-only "$head" "$1" 2>/dev/null | head -n 1)" || true
  if [ -z "$tree" ] || [ "$(git -C "$REPO" rev-parse --verify -q "${tree}^{tree}" 2>/dev/null || true)" != "$tree" ]; then
    log "row count skipped: merge-tree printed no tree id for the fold"
    return 0
  fi
  out="$(python3 "$SCRIPT_DIR/row-loss-guard.py" --repo "$REPO" --head "$head" \
          --merged-tree "$tree" --upstream "$1" 2>&1)" && rc=0 || rc=$?
  if [ "$rc" -eq 3 ]; then
    log "REFUSED — folding ${1:0:12} in would drop append-only ledger rows this checkout holds:"
    printf '%s\n' "$out" | head -20 | while IFS= read -r line; do log "  $line"; done
    log "  Nothing was merged. Post the merge-wedge escalation: the reducer lands the slot (g-378-18698)."
    _treelock_release
    exit 1
  fi
  if [ "$rc" -eq 4 ]; then
    log "row-loss-guard: could not count (unreadable) — proceeding (g-378-18698)"
  fi
  return 0
}

# --- Network-bounded push (reusing iteration-push.sh's timeout pattern) -----
_PUSH_TIMEOUT="${WORKER_OWN_MERGE_TIMEOUT_S:-120}"

_push_carrier() {
  local wref
  wref="$(_carrier_ref)"
  # No --force — the ref only ever advances for a given body (same as
  # _ip_push_worker_ref in iteration-push.sh).
  if timeout "$_PUSH_TIMEOUT" git -C "$REPO" push origin "HEAD:$wref" 2>&1; then
    log "pushed HEAD ($(git -C "$REPO" rev-parse --short HEAD 2>/dev/null)) -> $wref"
    return 0
  else
    log "push FAILED for $wref"
    return 1
  fi
}

# --- A rebase someone started here -------------------------------------------
# Clear it with `git rebase --quit`, which leaves HEAD, the index and the working tree as they are
# and puts an autostash on the stash list. The script runs it because a Body cannot: settings.json
# denies `git rebase` to the Bash tool, with the gate's override in front too.
# HEAD on a branch = a leftover (a replay detaches HEAD), the state iteration-push.sh clears as
# well: return, and start goes on. HEAD detached = the rebase had stopped half way: exit 1 naming
# the branch that still holds the commits, because the switch drops uncommitted changes and is the
# Body's to make.
_clear_rebase() {
  local dir=rebase-merge br from stash="" out
  [ -d "$GITDIR/rebase-merge" ] || dir=rebase-apply
  if [ -e "$GITDIR/rebase-apply/applying" ]; then
    log "REFUSED — a git am is in progress: finish it (git am --continue) or drop it (git am --quit)."
    exit 1
  fi
  br="$(git -C "$REPO" symbolic-ref -q --short HEAD 2>/dev/null)" || br=""
  from="$(cat "$GITDIR/$dir/head-name" 2>/dev/null)" || from=""
  [ -e "$GITDIR/$dir/autostash" ] && stash="; its autostash is now on the stash list"
  if ! out="$(git -C "$REPO" rebase --quit 2>&1)"; then
    log "REFUSED — a rebase is in progress and git rebase --quit failed: $out"
    exit 1
  fi
  log "cleared the rebase left in this checkout with git rebase --quit: HEAD, the index and the working tree unchanged${stash}"
  [ -n "$br" ] && return 0
  case "$from" in refs/heads/?*) _refuse_detached "${from#refs/heads/}";; *) _refuse_detached;; esac
}

# A merge on a detached HEAD moves no branch, and the push at the end of start would put that HEAD on
# the carrier slot without the Body's own commits: after a stopped rebase they are on the branch it left.
_refuse_detached() {  # $1 = the branch a rebase just cleared here started from, when it had one
  local held
  if [ -n "${1:-}" ]; then
    log "REFUSED — HEAD is still detached where the rebase stopped. $1 holds the commits it started from. Next:"
    log "    git switch -f $1   # drops uncommitted changes to tracked files: the half-done replay"
  else
    held="$(git -C "$REPO" for-each-ref --count=5 --no-merged HEAD --format='%(refname:short)' refs/heads/ 2>/dev/null)" || held=""
    log "REFUSED — HEAD is detached, so nothing was merged or pushed. Get this Body's work onto a branch first:"
    held="${held//$'\n'/ }"
    log "    git switch <its branch>   # commits HEAD lacks are on: ${held:-none}; -f drops uncommitted changes (a half-done replay)"
    log "    git switch -c <name>      # when HEAD itself holds the work: HEAD and the working tree stay as they are"
  fi
  log "    bash core/scripts/worker-own-merge.sh start"
  exit 1
}

# ============================================================================
# SUBCOMMANDS
# ============================================================================

_do_start() {
  _require_worker_context

  # Refuse if a merge is already in progress.
  if _merge_in_progress; then
    log "REFUSED — a merge is already in progress (MERGE_HEAD exists)."
    log "  Use 'continue' to finish it or 'abort' to cancel."
    exit 1
  fi

  # Tree-lock gate.
  if ! _treelock_check; then
    exit 1
  fi

  if _rebase_in_progress; then
    _clear_rebase
  fi
  git -C "$REPO" symbolic-ref -q HEAD >/dev/null 2>&1 || _refuse_detached

  # Fetch origin main. The tree lock is taken after the purge check below, not before the fetch.
  log "fetching origin main..."
  if ! GIT_TERMINAL_PROMPT=0 git -C "$REPO" fetch origin main 2>&1; then
    log "fetch failed — network or auth issue"
    exit 1
  fi

  # A purge origin made of its own history (git-history-purge.sh) that this clone has not taken yet
  # (): merging origin/main now would join the old line to the new one, and origin refuses
  # the push that carries the purged object back. history-purge-check.sh moves this clone over first,
  # as iteration-push.sh does between its fetch and its merge. It runs BEFORE this script takes the
  # tree lock: the check reads a lock THIS session holds as its own suite running and answers PENDING,
  # so the lock taken below would block every migration. Exit 10 = a purge is pending and cannot be
  # applied now, and nothing is merged. Any other outcome, a fault in the check included, goes on.
  if [ -f "$SCRIPT_DIR/history-purge-check.sh" ]; then
    local hp_out hp_rc hp_line
    hp_out="$(bash "$SCRIPT_DIR/history-purge-check.sh" --repo "$REPO" 2>&1)" && hp_rc=0 || hp_rc=$?
    while IFS= read -r hp_line; do
      if [ -n "$hp_line" ]; then log "$hp_line"; fi
    done <<<"$hp_out"
    if [ "$hp_rc" -eq 10 ]; then
      log "REFUSED — this clone still holds history origin purged, and a merge now would join it to the new line."
      log "  Nothing was merged. Retry start at the next sync, once the operation or suite named above is over."
      exit 1
    fi
  fi

  _treelock_acquire

  # Resolve carrier ref on origin to a SHA (guard-5768: the label is a name,
  # not a revision — resolve via ls-remote).
  local wref carrier_sha head_sha fold_sha=""
  wref="$(_carrier_ref)"
  if ! carrier_sha="$(git -C "$REPO" ls-remote origin "$wref" 2>/dev/null | awk '{print $1}')"; then
    log "ls-remote failed for $wref — network or auth issue"
    _treelock_release
    exit 1
  fi
  head_sha="$(git -C "$REPO" rev-parse HEAD 2>/dev/null)"

  if [ -n "$carrier_sha" ]; then
    # Verify carrier ref equals HEAD or is an ancestor of HEAD.
    if [ "$carrier_sha" = "$head_sha" ]; then
      log "carrier $wref equals HEAD — proceeding"
    elif git -C "$REPO" merge-base --is-ancestor "$carrier_sha" "$head_sha" 2>/dev/null; then
      log "carrier $wref ($carrier_sha) is ancestor of HEAD — proceeding"
    else
      # The slot holds a commit this checkout lacks: another seat pushed onto it, or HEAD was
      # moved back. The slot only ever advances, so HEAD can never be pushed over it, and
      # refusing here left the Body with no way out (). Merge the slot's tip in
      # first (a fold); origin/main follows on the next pass.
      if [ "${_FOLDED:-0}" = 1 ]; then
        log "REFUSED — carrier $wref moved again ($carrier_sha) while this call was folding it in."
        log "  Another session is pushing to this slot. Run start again; if it repeats, escalate."
        _treelock_release
        exit 1
      fi
      log "carrier $wref on origin ($carrier_sha) is NOT an ancestor of HEAD ($head_sha) — folding it in first"
      # --refmap= : only FETCH_HEAD moves, whatever fetch refspec the remote carries (rb-12329).
      if ! GIT_TERMINAL_PROMPT=0 git -C "$REPO" fetch --refmap= origin "$wref" 2>&1; then
        log "fetch failed for $wref — network or auth issue"
        _treelock_release
        exit 1
      fi
      fold_sha="$(git -C "$REPO" rev-parse --verify -q 'FETCH_HEAD^{commit}' 2>/dev/null || true)"
      if [ -z "$fold_sha" ]; then
        log "REFUSED — $wref was fetched but does not resolve to a commit."
        _treelock_release
        exit 1
      fi
      log "  the slot's commit(s) HEAD lacks ($(git -C "$REPO" rev-list --count "HEAD..$fold_sha" 2>/dev/null || echo '?')):"
      { git -C "$REPO" log --format='%h %an: %s' -n 5 "HEAD..$fold_sha" 2>/dev/null \
          | while IFS= read -r line; do log "    $line"; done; } || true
      _refuse_fold_on_row_loss "$fold_sha"
    fi
  else
    log "carrier $wref not found on origin — first push, proceeding"
  fi

  # One merge per pass: the slot's own tip when HEAD lacks it (a fold), else origin/main.
  local target="origin/main" what="origin/main"
  local commit_msg="Merge origin/main into worker carrier (own-merge, g-115-7446)"
  if [ -n "$fold_sha" ]; then
    target="$fold_sha"
    what="the carrier tip ${fold_sha:0:12}"
    commit_msg="Fold carrier tip ${fold_sha:0:12} into the worker checkout (own-merge, g-378-18853)"
  elif git -C "$REPO" merge-base --is-ancestor origin/main HEAD 2>/dev/null; then
    # Nothing to merge: the usual state right after a fold whose commit had merged origin/main.
    # Merging anyway makes no merge commit, and the commit below then fails as "nothing to commit".
    log "origin/main is already merged into HEAD — nothing to merge"
    log "OWN-MERGE CLEAN"
    _push_carrier && push_rc=0 || push_rc=$?
    _treelock_release
    exit $push_rc
  fi
  # : untrack-ahead before merge — if UPSTREAM (origin/main) deleted and
  # ignores a path this checkout still tracks, untrack it now (keep on disk, add
  # to info/exclude) so the merge does not hit a modify/delete conflict.
  _ip_untrack_upstream_ignored_deletions
  log "merging $what --no-commit --no-ff..."
  local merge_out merge_rc
  merge_out="$(git -C "$REPO" merge --no-commit --no-ff "$target" 2>&1)" && merge_rc=0 || merge_rc=$?

  if [ "$merge_rc" -eq 0 ]; then
    # Clean merge — commit and push.
    log "merge is clean — committing..."
    if ! git -C "$REPO" commit -m "$commit_msg" 2>&1; then
      log "commit failed (hook refusal?) — aborting merge"
      git -C "$REPO" merge --abort 2>/dev/null || true
      _remove_conflict_paths_file
      _treelock_release
      exit 1
    fi
    # : post-merge assert — no tracked path may be covered by an agents/ ignore rule.
    _ip_assert_no_agents_ignored_tracked || true
    if [ -n "$fold_sha" ]; then
      # The slot's tip is now part of HEAD. Start over: the next pass finds it an ancestor and
      # merges origin/main. _FOLDED holds the call to one fold.
      log "OWN-MERGE FOLDED ${fold_sha:0:12} — going on to origin/main"
      _treelock_release
      _FOLDED=1
      _do_start
    fi
    log "OWN-MERGE CLEAN"
    _push_carrier && push_rc=0 || push_rc=$?
    _treelock_release
    exit $push_rc
  fi

  # Merge conflicted — check for shared-store paths among the unmerged files.
  local unmerged shared_paths=() framework_paths=() p
  unmerged="$(git -C "$REPO" diff --name-only --diff-filter=U 2>/dev/null || true)"

  if [ -z "$unmerged" ]; then
    # merge_rc != 0 but no unmerged files — some other merge error.
    # A dirty-tree overlap (uncommitted local edits to a file origin/main also changed) is the common one and
    # is not a content conflict: git names the files, so name them here with the remedy ().
    local blocking
    blocking="$(printf '%s\n' "$merge_out" | awk '/would be overwritten by merge/{f=1;next} f&&/^[ \t]/{sub(/^[ \t]+/,"");print;next} f{f=0}')"
    if [ -n "$blocking" ]; then
      _name_dirty_overlap "$what" "$blocking"
    else
      log "merge failed (rc=$merge_rc) but no unmerged paths reported:"
      printf '%s\n' "$merge_out" | head -20 | while IFS= read -r line; do log "  $line"; done
    fi
    git -C "$REPO" merge --abort 2>/dev/null || true
    _treelock_release
    exit 1
  fi

  while IFS= read -r p; do
    [ -z "$p" ] && continue
    if _is_shared_store_path "$p"; then
      shared_paths+=("$p")
    else
      framework_paths+=("$p")
    fi
  done <<< "$unmerged"

  if [ "${#shared_paths[@]}" -gt 0 ]; then
    # Shared-store conflict — abort and refuse.
    log "OWN-MERGE REFUSED shared-store ${shared_paths[*]}"
    log "  Shared-store conflicts (agents/**, .mind-data/**) require reducer merge"
    log "  drivers — a worker Body must not resolve them."
    if [ -n "$fold_sha" ]; then
      log "  This one is with the slot's own commit ${fold_sha:0:12}, so no push from this checkout can"
      log "  land until the reducer lands the slot: post the merge-wedge escalation."
    fi
    git -C "$REPO" merge --abort 2>&1
    _treelock_release
    exit 1
  fi

  # Record the conflicted paths for continue's scoped checks.
  printf '%s\n' "${framework_paths[@]}" > "$OWN_MERGE_PATHS_FILE"
  if [ -n "$fold_sha" ]; then
    printf 'fold %s\n' "$fold_sha" > "$OWN_MERGE_STAGE_FILE"
  else
    rm -f "$OWN_MERGE_STAGE_FILE" 2>/dev/null || true
  fi

  # Only framework conflicts remain — leave merge in progress for resolution.
  log "OWN-MERGE RESOLVE ${framework_paths[*]}"
  if [ -n "$fold_sha" ]; then
    log "This merge is with the slot's OWN commit ${fold_sha:0:12} (a fold), not with origin/main:"
    log "MERGE_HEAD is that commit. continue commits it and goes on to origin/main in the same call."
  fi
  log "--- resolution guidance ---"
  log "For each conflicted path, read both sides from the merge-base (guard-3739):"
  log "  git diff \$(git merge-base HEAD MERGE_HEAD) HEAD -- <path>"
  log "  git diff \$(git merge-base HEAD MERGE_HEAD) MERGE_HEAD -- <path>"
  log "Where both sides fix the same defect, keep one (guard-6512)."
  log "Reconcile comments and prose as well as code (guard-2457, guard-4273)."
  log "Then: git add <paths> && bash core/scripts/worker-own-merge.sh continue"
  log "If you cannot resolve confidently: bash core/scripts/worker-own-merge.sh abort"
  _treelock_release
  exit 2
}

_do_continue() {
  _require_worker_context

  if ! _merge_in_progress; then
    log "REFUSED — no merge of origin/main in progress (no MERGE_HEAD)."
    exit 1
  fi

  # Verify the merge is against origin/main (not some other merge).
  local merge_head om
  merge_head="$(cat "$GITDIR/MERGE_HEAD" 2>/dev/null | head -1)"
  om="$(git -C "$REPO" rev-parse "origin/main" 2>/dev/null || true)"
  # Which merge is open: the fold of the slot's own tip (start left OWN_MERGE_STAGE), or origin/main?
  local stage="main" commit_msg="Merge origin/main into worker carrier (own-merge, g-115-7446)"
  if [ -n "$merge_head" ] && [ "$(cat "$OWN_MERGE_STAGE_FILE" 2>/dev/null || true)" = "fold $merge_head" ]; then
    stage="fold"
    commit_msg="Fold carrier tip ${merge_head:0:12} into the worker checkout (own-merge, g-378-18853)"
    log "the open merge is the fold of carrier tip ${merge_head:0:12}; origin/main follows it"
  fi
  if [ "$stage" = "main" ] && [ -n "$om" ] && [ -n "$merge_head" ] && [ "$merge_head" != "$om" ]; then
    log "WARNING: MERGE_HEAD ($merge_head) does not match origin/main ($om)."
    log "  This may be stale — a fetch since 'start' moved origin/main."
    # Proceed anyway — the merge was started against a specific commit.
  fi

  # Refuse while any unmerged path remains.
  local unmerged
  unmerged="$(git -C "$REPO" diff --name-only --diff-filter=U 2>/dev/null || true)"
  if [ -n "$unmerged" ]; then
    log "REFUSED — unmerged paths still present:"
    printf '%s\n' "$unmerged" | while IFS= read -r p; do log "  $p"; done
    exit 1
  fi

  # Determine which paths to check for markers: use the recorded conflict paths
  # from start (scoped), falling back to all staged files (legacy/fallback).
  local check_paths=()
  if _read_conflict_paths && [ "${#_CONFLICT_PATHS[@]}" -gt 0 ]; then
    check_paths=("${_CONFLICT_PATHS[@]}")
    log "using recorded conflict paths (${#check_paths[@]} files)"
  else
    log "OWN_MERGE_PATHS missing — falling back to all staged files for marker check"
    local staged_files
    staged_files="$(git -C "$REPO" diff --cached --name-only 2>/dev/null || true)"
    while IFS= read -r p; do
      [ -z "$p" ] && continue
      check_paths+=("$p")
    done <<< "$staged_files"
  fi

  # Refuse while conflict markers remain in conflict paths.
  # Only real markers: '^<{7} ' and '^>{7} ' (git writes a label after these).
  # A bare '=======' is not a marker — markdown legitimately uses it.
  local marker_files=() p
  for p in "${check_paths[@]}"; do
    [ -z "$p" ] && continue
    if [ -f "$REPO/$p" ] && grep -qE '^(<{7} |>{7} )' "$REPO/$p" 2>/dev/null; then
      marker_files+=("$p")
    fi
  done

  if [ "${#marker_files[@]}" -gt 0 ]; then
    log "REFUSED — conflict markers still present in: ${marker_files[*]}"
    exit 1
  fi

  # Tree-lock gate.
  if ! _treelock_check; then
    exit 1
  fi
  _treelock_acquire

  # Run targeted tests for the resolved paths.
  # Only invoke the scoped suite when REPO is the real project repo (the runner
  # resolves test files relative to PROJECT_ROOT via pytest.ini, so it cannot
  # work against an arbitrary tmp repo — e.g. in tests).
  local test_rc=0
  local _proj_root="${PROJECT_ROOT:-}"
  if [ -x "$SCRIPT_DIR/run-scoped-suite.sh" ] \
     && [ -n "$_proj_root" ] && [ "$(cd "$REPO" && pwd)" = "$(cd "$_proj_root" && pwd)" ]; then
    local changed_args=()
    for p in "${check_paths[@]}"; do
      [ -z "$p" ] && continue
      changed_args+=("--changed" "$p")
    done

    if [ "${#changed_args[@]}" -gt 0 ]; then
      log "running scoped tests for ${#check_paths[@]} resolved paths..."
      local test_out
      test_out="$(STORAGE_BACKEND=local bash "$SCRIPT_DIR/run-scoped-suite.sh" \
        "${changed_args[@]}" 2>&1)" && test_rc=0 || test_rc=$?
      # Verdict: 0=PASS, 1=FAIL, 2=INCONCLUSIVE (empty selection), 3=setup error
      if [ "$test_rc" -eq 1 ]; then
        log "OWN-MERGE TESTS-FAILED"
        printf '%s\n' "$test_out" | tail -20 | while IFS= read -r line; do log "  $line"; done
        _treelock_release
        exit 3
      elif [ "$test_rc" -eq 0 ]; then
        log "scoped tests PASSED"
      else
        # INCONCLUSIVE or setup error — log counts and proceed (the resolution
        # is still an improvement over an ever-growing wedge).
        # Read the runner's summary line ("changed: N file(s)  selected: M of
        # K"), not the first "selected:" (the VERDICT reason can carry one).
        # Bash's own regex: no grep pipeline whose rc set -e could turn into
        # an exit (guard-592, guard-3766).
        local selected="" changed="" summary_re='changed: ([0-9]+) file\(s\) +selected: ([0-9]+) of'
        if [[ "$test_out" =~ $summary_re ]]; then
          changed="${BASH_REMATCH[1]}"
          selected="${BASH_REMATCH[2]}"
        fi
        log "scoped tests inconclusive (rc=$test_rc, selected=${selected:-?}, changed=${changed:-?}) — proceeding with commit"
      fi
    fi
  else
    log "no scoped test runner available — skipping tests"
  fi

  # Commit the merge.
  log "committing merge resolution..."
  if ! git -C "$REPO" commit -m "$commit_msg" 2>&1; then
    log "commit failed (hook refusal?) — merge still in progress"
    _treelock_release
    exit 1
  fi

  # : post-merge assert — no tracked path may be covered by an agents/ ignore rule.
  _ip_assert_no_agents_ignored_tracked || true

  # Push the carrier ref.
  if [ "$stage" = "fold" ]; then
    # The slot's tip is now part of HEAD and origin/main is still to merge: start does that pass
    # and the push (it finds the slot an ancestor now).
    log "OWN-MERGE FOLDED ${merge_head:0:12} — going on to origin/main"
    _remove_conflict_paths_file
    _treelock_release
    _do_start
  fi
  log "OWN-MERGE DONE"
  _remove_conflict_paths_file
  _push_carrier && push_rc=0 || push_rc=$?
  _treelock_release
  exit $push_rc
}

_do_abort() {
  if _merge_in_progress; then
    log "aborting merge..."
    git -C "$REPO" merge --abort 2>&1
    log "merge aborted"
  else
    log "no merge in progress — nothing to abort"
  fi
  _remove_conflict_paths_file
  # Print resulting state.
  local status
  status="$(git -C "$REPO" status --short 2>/dev/null | head -10)"
  if [ -n "$status" ]; then
    log "working tree state:"
    printf '%s\n' "$status" | while IFS= read -r line; do log "  $line"; done
  else
    log "working tree is clean"
  fi
  exit 0
}

# --- clear-leftovers () ------------------------------------------
_flat() { printf '%s' "$1" | sed 's|/|__|g'; }

_write_leftover_receipt() {  # $1 = archive dir, $2 = status
  {
    echo "# RECEIPT: worker-own-merge.sh clear-leftovers"
    echo
    echo "- when: $(date -u +%Y-%m-%dT%H:%M:%SZ)"
    echo "- agent: $AGENT, session: $SID"
    echo "- checkout: $REPO at HEAD $(git -C "$REPO" rev-parse --short HEAD 2>/dev/null || echo '?')"
    echo "- status: $2"
    echo "- why: uncommitted leftovers of an earlier unit blocked this checkout's integrate"
    echo "  (dirty-defer); only the Body that owns a checkout can clear it (g-115-16338)"
    echo
    echo "## Paths (path, in HEAD, in index)"
    sed 's/^/    /' "$1/PATHS.tsv" 2>/dev/null || true
    echo
    echo "## Files"
    echo "<flat> is the path with / written as __. <flat>.worktree is the working-tree file as it was,"
    echo "<flat>.index the staged blob, <flat>.headdiff 'git diff HEAD' for the path. SHA256SUMS covers them."
    echo
    echo "## Restore (into a checkout you mean to change, never mid-merge)"
    echo "    cp <flat>.worktree <path>      # the working-tree content back"
    echo "    git apply <flat>.headdiff      # or the change re-applied on top of HEAD"
  } > "$1/RECEIPT.md"
}

_do_clear_leftovers() {
  _require_worker_context
  if _merge_in_progress || _rebase_in_progress; then
    log "REFUSED — a merge or rebase is in progress: finish it first."
    if _rebase_in_progress; then
      log "  A rebase: 'worker-own-merge.sh start' clears it and keeps HEAD and the working"
      log "  tree. NEVER 'git rebase --abort'."
    fi
    exit 1
  fi
  if [ "${#LEFTOVER_PATHS[@]}" -eq 0 ]; then
    log "REFUSED — name the leftover path(s): the 'git blocked on:' paths the pull printed."
    exit 1
  fi
  local p f bad=() dirty=()
  for p in "${LEFTOVER_PATHS[@]}"; do
    case "$p" in
      ''|/*|..|../*|*/..|*/../*) bad+=("$p (not a path inside the checkout)"); continue ;;
    esac
    if _is_shared_store_path "$p"; then
      bad+=("$p (a shared store: escalate it, never clear it)")
    elif [ -d "$REPO/$p" ]; then
      bad+=("$p (a directory: name its files)")
    fi
  done
  if [ "${#bad[@]}" -gt 0 ]; then
    log "REFUSED — nothing cleared:"
    for p in "${bad[@]}"; do log "  $p"; done
    exit 1
  fi
  for p in "${LEFTOVER_PATHS[@]}"; do
    if [ -n "$(git -C "$REPO" status --porcelain --untracked-files=all -- "$p" 2>/dev/null)" ]; then
      dirty+=("$p")
    else
      log "already clean, nothing to clear: $p"
    fi
  done
  if [ "${#dirty[@]}" -eq 0 ]; then
    log "OWN-MERGE NOTHING-TO-CLEAR"
    exit 0
  fi

  local root adir
  if [ -n "${WORKER_OWN_MERGE_ARCHIVE_ROOT:-}" ]; then
    root="$WORKER_OWN_MERGE_ARCHIVE_ROOT"
  elif declare -F agent_dir >/dev/null 2>&1; then
    root="$(agent_dir "$AGENT")/temp"
  else
    log "REFUSED — the agent dir is unresolvable, so there is nowhere to archive; nothing cleared."
    exit 1
  fi
  if ! _treelock_check; then
    exit 1
  fi
  _treelock_acquire
  trap _treelock_release EXIT
  mkdir -p "$root"
  adir="$(mktemp -d "$root/checkout-leftovers-$(date -u +%Y%m%dT%H%M%SZ)-XXXX")"
  # The marker FIRST: the temp purge keeps a directory that carries one.
  echo "worker-own-merge clear-leftovers archive: RECEIPT.md names the paths and how to restore" \
    > "$adir/.archive-marker"

  local inhead inindex
  for p in "${dirty[@]}"; do
    f="$(_flat "$p")"
    inhead=0; git -C "$REPO" cat-file -e "HEAD:$p" 2>/dev/null && inhead=1
    inindex=0; git -C "$REPO" ls-files --error-unmatch -- "$p" >/dev/null 2>&1 && inindex=1
    if [ -e "$REPO/$p" ] || [ -L "$REPO/$p" ]; then cp -P -p -- "$REPO/$p" "$adir/$f.worktree"; fi
    if [ "$inindex" = 1 ]; then git -C "$REPO" show ":$p" > "$adir/$f.index"; fi
    if [ "$inhead" = 1 ]; then git -C "$REPO" diff HEAD -- "$p" > "$adir/$f.headdiff"; fi
    printf '%s\t%s\t%s\n' "$p" "$inhead" "$inindex" >> "$adir/PATHS.tsv"
  done
  ( cd "$adir" && find . -maxdepth 1 -type f \( -name '*.worktree' -o -name '*.index' -o -name '*.headdiff' \) \
      -printf '%f\0' | sort -z | xargs -0 -r sha256sum -- > SHA256SUMS )

  # Verify every copy against its source BEFORE anything is restored.
  local mismatch=()
  for p in "${dirty[@]}"; do
    f="$(_flat "$p")"
    if [ -f "$REPO/$p" ] && ! cmp -s -- "$REPO/$p" "$adir/$f.worktree"; then
      mismatch+=("$p (worktree)")
    fi
    if git -C "$REPO" ls-files --error-unmatch -- "$p" >/dev/null 2>&1 \
       && ! git -C "$REPO" show ":$p" | cmp -s - "$adir/$f.index"; then
      mismatch+=("$p (index)")
    fi
  done
  if ! ( cd "$adir" && sha256sum -c --quiet SHA256SUMS >/dev/null 2>&1 ); then
    mismatch+=("SHA256SUMS")
  fi
  if [ "${#mismatch[@]}" -gt 0 ]; then
    _write_leftover_receipt "$adir" "archive did not match its sources; nothing restored"
    log "REFUSED — the archive does not match its sources, so nothing was restored: ${mismatch[*]}"
    log "  archive: $adir"
    exit 1
  fi

  local failed=()
  for p in "${dirty[@]}"; do
    if git -C "$REPO" cat-file -e "HEAD:$p" 2>/dev/null; then
      git -C "$REPO" checkout -q HEAD -- "$p" || failed+=("$p")
    else
      git -C "$REPO" rm -q --cached --ignore-unmatch -- "$p" >/dev/null 2>&1 || true
      rm -f -- "$REPO/$p" || failed+=("$p")
    fi
    if [ -n "$(git -C "$REPO" status --porcelain --untracked-files=all -- "$p" 2>/dev/null)" ]; then
      failed+=("$p (still dirty)")
    fi
  done
  if [ "${#failed[@]}" -gt 0 ]; then
    _write_leftover_receipt "$adir" "archived; restore incomplete: ${failed[*]}"
    log "OWN-MERGE CLEAR-INCOMPLETE: ${failed[*]}"
    log "  archive + RECEIPT.md: $adir"
    exit 1
  fi
  _write_leftover_receipt "$adir" "archived, verified, restored to HEAD"
  log "OWN-MERGE CLEARED ${#dirty[@]} leftover path(s): ${dirty[*]}"
  log "  archive + RECEIPT.md: $adir"
  log "  next: bash core/scripts/iteration-push.sh --no-push   # the pull, now unblocked"
  exit 0
}

# --- Dispatch ---------------------------------------------------------------
case "$CMD" in
  start)    _do_start    ;;
  continue) _do_continue ;;
  abort)    _do_abort    ;;
  clear-leftovers) _do_clear_leftovers ;;
esac
