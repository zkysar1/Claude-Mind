#!/usr/bin/env bash
# --- _git_untrack.sh: shared untrack-ahead machinery () -------------------
# Extracted verbatim from iteration-push.sh (blocks formerly at lines ~1227-1373 and
# ~3231-3420, pre-extraction) so worker-own-merge.sh and worker-ref-consume.sh can
# reuse the same untrack-ahead protection instead of each re-implementing it.
# Sourcing side must provide before sourcing: REPO, UPSTREAM (the "origin/<branch>"
# ref string), GITDIR (the repo's .git directory; falls back to rev-parse git-dir),
# MIND_AGENT, and optionally log(). Functions read DRY_RUN if defined.
#
# Sourced, never executed: every public name is a function. iteration-push.sh runs
# top to bottom and was NOT sourceable (its inline executable sections sit between
# the function blocks), so the functions live here and both scripts source this lib.
#
# Caller contract: functions call log(); if the sourcing side has not defined it,
# fall back to a stderr writer shaped like iteration-push's log().
if ! declare -F log >/dev/null 2>&1; then
  log() { printf '[%s] %s\\n' "$(date +%Y-%m-%dT%H:%M:%S)" "$*"; }
fi


# --- Untrack-ahead protection (, step 3 of ) ----------------
# DEFINED HERE, above the tick: the script runs top to bottom and the tick needs all of it.
# _ip_untrack_upstream_ignored_deletions (, further down) makes a path UPSTREAM deletes AND
# ignores a deletion on both sides, so the merge leaves its copy on the disk. It gives up in four
# places, and the merge then ran "as before": git removed every CLEAN tracked candidate from the disk
# (it refuses a dirty one, all or nothing). The tick's fast-forward never untracked at all.
#
# FAILING CLOSED, deferring the merge, was weighed and rejected. Each give-up is a state a box stays in
# as long as its cause stands (staged entries a session holds, an index lock, a refusing hook), and a
# merge deferred on it strands the box the way guard-4153 and rb-102215 measured. So the merge runs, and
# what it removed is put back from the commit it started from: no copy, no backup directory (a fixed
# one is overwritten, rb-102377), nothing staged. The bytes stay in that commit, so a restore that
# fails has lost nothing yet: it prints an ESCALATION headline, which worker-loop Phase -0.3 reads
# (worker-cycle-preamble.sh greps "— ESCALATION REQUIRED (g-").
# $GITDIR/iteration-push-untrack-protect gets one line per landed merge that had candidates:
#   <time> why=<give-up> pre=<commit> kept=<on disk before> removed=<gone after> restored=<put back> failed=<not>
_IP_UC_CANDS=()   # still tracked here: what the merge that follows would remove from the disk
_IP_UC_WHY=""     # the give-up that left them: staged, update-index, index-held-more, commit-refused, tick
_IP_UC_PRE=""     # the commit the merge starts from, which the bytes come back from
_IP_UC_KEPT=()    # of the candidates, the ones on the disk as the merge starts
_ip_upstream_ignored_subset() {  # NUL-separated paths in -> the subset UPSTREAM's .gitignore files ignore, NUL-separated out; $1 = judge by another ref (HEAD, )
  local _tmp _up _p _rest _dir
  local -A _seen=()
  local -a _paths=()
  while IFS= read -r -d '' _p; do _paths+=("$_p"); done
  [ "${#_paths[@]}" -eq 0 ] && return 0
  # Git Bash rewrites git's argv two ways, and both failures are silent here
  # (stderr is dropped), so the subset came back empty and untrack-ahead never
  # ran on Windows ():
  #  - `origin/main:.gitignore` reads as a POSIX path list and reaches git as
  #    `origin\main;.gitignore` (guard-3456). A bare SHA before the ':' does not.
  #  - under MSYS_NO_PATHCONV=1, which _platform.sh exports for the loop's call,
  #    mktemp's /tmp/... reaches git.exe unconverted and names C:\tmp\..., not
  #    the directory bash writes to. cygpath -m is one path both read alike.
  _up="$(git -C "$REPO" rev-parse -q --verify "${1:-$UPSTREAM}" 2>/dev/null)" || return 0
  _tmp="$(mktemp -d 2>/dev/null)" || return 0
  command -v cygpath >/dev/null 2>&1 && _tmp="$(cygpath -m "$_tmp")"
  if git init -q "$_tmp" >/dev/null 2>&1; then
    : > "$_tmp/.git/info/exclude" 2>/dev/null
    : > "$_tmp/.no-global-excludes"
    git -C "$REPO" show "$_up:.gitignore" > "$_tmp/.gitignore" 2>/dev/null || rm -f "$_tmp/.gitignore"
    for _p in "${_paths[@]}"; do
      _rest="$_p"; _dir=""
      while [ "${_rest#*/}" != "$_rest" ]; do
        _dir="${_dir:+$_dir/}${_rest%%/*}"; _rest="${_rest#*/}"
        [ -n "${_seen[$_dir]:-}" ] && continue
        _seen[$_dir]=1
        mkdir -p "$_tmp/$_dir" 2>/dev/null
        git -C "$REPO" show "$_up:$_dir/.gitignore" > "$_tmp/$_dir/.gitignore" 2>/dev/null || rm -f "$_tmp/$_dir/.gitignore"
      done
    done
    printf '%s\0' "${_paths[@]}" \
      | git -C "$_tmp" -c core.excludesFile="$_tmp/.no-global-excludes" check-ignore --no-index -z --stdin 2>/dev/null
  fi
  rm -rf "$_tmp"
  return 0
}

_ip_untrack_candidates() {  # the paths UPSTREAM deleted AND ignores that HEAD still tracks -> _IP_UC_CANDS; rc 0 only when there are some
  local _base _p
  local -A _gone_here=()
  local -a _deleted=()
  _IP_UC_CANDS=()
  _base="$(git -C "$REPO" merge-base HEAD "$UPSTREAM" 2>/dev/null)" || return 1
  [ -n "$_base" ] || return 1
  # Deleted upstream and still tracked here: two diffs and a set difference, so no
  # pathspec list can hit an argv limit. -M on the UPSTREAM side: a path upstream
  # RENAMED is the merge's to carry, and untracking its old name first would turn
  # that into a rename/delete conflict that no later run could clear.
  while IFS= read -r -d '' _p; do _gone_here[$_p]=1; done \
    < <(git -C "$REPO" diff -z --no-renames --name-only --diff-filter=D "$_base" HEAD 2>/dev/null)
  while IFS= read -r -d '' _p; do
    [ -n "${_gone_here[$_p]:-}" ] || _deleted+=("$_p")
  done < <(git -C "$REPO" diff -z -M --name-only --diff-filter=D "$_base" "$UPSTREAM" 2>/dev/null)
  [ "${#_deleted[@]}" -eq 0 ] && return 1
  while IFS= read -r -d '' _p; do _IP_UC_CANDS+=("$_p"); done \
    < <(printf '%s\0' "${_deleted[@]}" | _ip_upstream_ignored_subset)
  [ "${#_IP_UC_CANDS[@]}" -gt 0 ]
}

_ip_untrack_giveup() {  # $1 = which give-up, then the paths it left tracked: the merge that follows puts back what it removes from the disk
  _IP_UC_WHY="$1"; shift
  _IP_UC_CANDS=("$@")
}

_ip_untrack_keep() {  # $1 = the commit a merge starts from: of the candidates, the CLEAN ones on the disk now are the ones it would remove
  local _p
  local -A _edited=()
  _IP_UC_PRE=""; _IP_UC_KEPT=()
  [ "${#_IP_UC_CANDS[@]}" -gt 0 ] && [ -n "${1:-}" ] || return 0
  # An edited, staged or deleted candidate is not one a landed merge removes unseen: git refuses to merge over an
  # edit, and the tick's own copy-aside owns the ones it sets aside.
  while IFS= read -r -d '' _p; do _edited[$_p]=1; done < <(git --no-optional-locks -C "$REPO" diff -z --name-only "$1" 2>/dev/null)
  for _p in "${_IP_UC_CANDS[@]}"; do
    [ -n "${_edited[$_p]:-}" ] && continue
    if [ -e "$REPO/$_p" ] || [ -L "$REPO/$_p" ]; then _IP_UC_KEPT+=("$_p"); fi
  done
  if [ "${#_IP_UC_KEPT[@]}" -gt 0 ]; then _IP_UC_PRE="$1"; fi
  return 0
}

_ip_untrack_protect_begin() {  # the tick: nothing here untracks, so its fast-forward removes everything UPSTREAM deletes and ignores
  _IP_UC_CANDS=(); _IP_UC_WHY=tick; _IP_UC_PRE=""; _IP_UC_KEPT=()
  _ip_untrack_candidates || return 0
  _ip_untrack_keep "$(git -C "$REPO" rev-parse --verify -q HEAD 2>/dev/null)"
  return 0
}

_ip_untrack_restore() {  # $1 = the merge's rc. After a merge that LANDED, put back what it removed from the disk
  local _pre="$_IP_UC_PRE" _why="${_IP_UC_WHY:-?}" _p _idx _out="" _cf _nk _nd _r=0 _f=0
  local -a _kept=() _gone=() _lost=()
  [ "${1:-1}" -eq 0 ] || return 0   # nothing landed: the record stays, for a retry in this run
  if [ "${#_IP_UC_KEPT[@]}" -gt 0 ]; then _kept=("${_IP_UC_KEPT[@]}"); fi
  _IP_UC_CANDS=(); _IP_UC_KEPT=(); _IP_UC_PRE=""; _IP_UC_WHY=""
  if [ -z "$_pre" ] || [ "${#_kept[@]}" -eq 0 ]; then return 0; fi
  for _p in "${_kept[@]}"; do
    if [ ! -e "$REPO/$_p" ] && [ ! -L "$REPO/$_p" ]; then _gone+=("$_p"); fi
  done
  _nk="${#_kept[@]}"; _nd="${#_gone[@]}"
  if [ "$_nd" -gt 0 ]; then
    log "untrack-ahead: protect (g-115-16944, why=${_why}): the merge landed and removed ${_nd} of ${_nk} path(s) from the disk that $UPSTREAM deletes and ignores — putting them back from ${_pre:0:12}"
    _idx="$GITDIR/iteration-push-untrack-restore-index.$$"
    rm -f -- "$_idx"
    # A throwaway index: HEAD and the real index stay as the merge left them, and nothing is staged.
    # No -f: a file that is there already is left alone.
    if _out="$(GIT_INDEX_FILE="$_idx" git -C "$REPO" read-tree "$_pre" 2>&1)"; then
      _out="$(printf '%s\0' "${_gone[@]}" | GIT_INDEX_FILE="$_idx" git -C "$REPO" checkout-index -z --stdin 2>&1)"
    fi
    rm -f -- "$_idx"
    for _p in "${_gone[@]}"; do
      if [ -e "$REPO/$_p" ] || [ -L "$REPO/$_p" ]; then _r=$((_r + 1)); else _f=$((_f + 1)); _lost+=("$_p"); fi
    done
    if [ "$_f" -gt 0 ]; then
      _cf="$GITDIR/iteration-push-untrack-lost"
      { printf 'pre=%s\n' "$_pre"; printf '%s\n' "${_lost[@]}"; } >"$_cf" 2>/dev/null || _cf="(not written)"
      log "═══ UNTRACK-AHEAD RESTORE FAILED — ESCALATION REQUIRED (g-115-16944) ═══"
      log "The merge landed and removed ${_nd} path(s) from the disk that $UPSTREAM deletes and ignores; ${_f} could not be put back (why=${_why}; git: $(printf '%s' "$_out" | tail -n 1)). Nothing is gone for good: each is in commit ${_pre}, and the paths are listed in ${_cf}. CALLER MUST ESCALATE NOW: (1) from the repo root put each back with git show ${_pre}:<path> > <path>, then delete ${_cf}; (2) post a coordination-board escalation naming this box and the count (${_f}); (3) worker Body: append an sq-013 observation to spark_capture so the reducer files the Unblock. Then continue the cycle."
    else
      log "untrack-ahead: protect (g-115-16944, why=${_why}): put back ${_r} of ${_nd} path(s); they are untracked and ignored, on the disk"
    fi
  fi
  printf '%s why=%s pre=%s kept=%s removed=%s restored=%s failed=%s\n' "$(date +%Y-%m-%dT%H:%M:%S)" "$_why" "${_pre:0:12}" "$_nk" "$_nd" "$_r" "$_f" \
    >>"$GITDIR/iteration-push-untrack-protect" 2>/dev/null || true
  return 0
}



# --- Untrack-ahead of an upstream delete+ignore (, rb-12266) -------
# When UPSTREAM deletes a tracked path AND its own .gitignore ignores it, the
# path has been declared machine-local. A box whose HEAD still tracks it has two
# outcomes at its next integrate, both measured 2026-09-28 (rb-12266):
#   (a) the box wrote the file since the merge base: a modify/delete conflict
#       that no retry clears, because the box keeps writing the file (one box
#       wedged 15h; another on agents/alpha/experience-stats.spool.last-flush);
#   (b) the file was clean: the merge deletes it from disk before it drained
#       (a third box lost a 25-line spool).
# Untracking it HERE, before the first merge, makes both sides deletions.
# `git rm --cached` touches the index only, so the file stays on disk, (a)
# cannot conflict and (b) cannot remove anything. This automates rb-12266's
# remedy, which was applied by hand on 8 boxes. What each step guards against:
#   - UPSTREAM's OWN ignore rules decide. They are evaluated in a scratch repo,
#     so this box's info/exclude and core.excludesFile cannot vouch for a path
#     upstream never ignored. A path upstream deleted but does NOT ignore is left
#     alone, and still conflicts as a true conflict.
#   - Each path also goes into info/exclude. The local .gitignore lacks the new
#     rule until the merge lands it, and the churn self-heal commits every
#     UNTRACKED self-namespace file it lists (ls-files --others
#     --exclude-standard). Without the exclude, the self-heal re-tracks the file
#     in this same run and the conflict returns. The line is a BRIDGE to the
#     merge that lands that rule, not a standing one: _ip_prune_redundant_excludes
#     drops it once HEAD's own .gitignore covers the path ().
#   - The commit is a plain `git commit`, over an index verified to hold ONLY
#     these deletions (guard-741). A pathspec commit is wrong here: its --only
#     mode re-reads the working tree, so `git rm --cached f && git commit -- f`
#     re-adds f instead of deleting it (measured on a scratch repo, 2026-09-28).
# Fail-soft: every refusal logs and returns 0 and the merge then runs, but each of the four
# first hands the paths it left tracked to _ip_untrack_giveup, so that the merge puts back
# whatever it removes from the disk (, _ip_untrack_restore above the tick).
# _ip_upstream_ignored_subset is defined above the tick, which needs it too ().

_ip_exclude_locally() {  # paths as args -> one anchored, glob-escaped line each in this repo's info/exclude
  local _excl _new _add
  _excl="$(git -C "$REPO" rev-parse --git-path info/exclude 2>/dev/null)"
  case "$_excl" in /*|[A-Za-z]:*|'') ;; *) _excl="$REPO/$_excl";; esac
  { [ -n "$_excl" ] && mkdir -p "$(dirname "$_excl")" 2>/dev/null; } || return 0
  [ "$#" -gt 0 ] || return 0
  _new="$(mktemp 2>/dev/null)" || return 0
  _add="$(mktemp 2>/dev/null)" || { rm -f "$_new"; return 0; }
  # Three processes for the whole list, not two per path: sed escapes and anchors every path, awk drops repeats,
  # grep drops the lines already in the file. A grep and a sed per path took 12 minutes for 30,000 paths, and the
  # grep re-read a growing file each time ().
  printf '%s\n' "$@" | sed 's/[][*?\\]/\\&/g; s|^|/|' | awk '!_seen[$0]++' > "$_new" 2>/dev/null
  if [ -s "$_excl" ]; then
    grep -vxFf "$_excl" "$_new" > "$_add" 2>/dev/null
  else
    cat "$_new" > "$_add" 2>/dev/null
  fi
  cat "$_add" >> "$_excl" 2>/dev/null
  rm -f "$_new" "$_add"
  return 0
}

# The line above bridges ONE window: the untrack until UPSTREAM's own ignore rule
# is in HEAD (). From then on the committed rule decides, and the line
# only does harm, because it never expires: when upstream later drops the rule and
# re-tracks the path, the line still hides the local copy and the merge replaces it
# without a word. Measured on git 2.43.0 in a scratch repo, through both merge shapes
# this script uses (a plain fast-forward, and merge-tree + commit-tree + --ff-only):
#   path ignored by nothing ................ the merge REFUSES (untracked file would be overwritten)
#   path in info/exclude ................... the merge overwrites it silently
#   path ignored by a committed rule ....... the merge overwrites it silently
# So a line is dropped the moment HEAD's rules cover its path, which leaves ONE source
# of truth for "this path is machine-local": upstream's .gitignore. HEAD's own rules
# already make the same ignore decision for a path they cover, so pruning needs no
# record of which run wrote a line, and it also clears the lines boxes wrote before
# it existed. WHAT THIS DOES NOT STOP: while HEAD's rule still covers the path the
# merge replaces the local copy all the same (the third row above), so a re-track
# that lands before the rule is dropped still replaces it. _ip_setaside_ignored_overwrites
# keeps those bytes first ().
#   - Candidates are only lines in the exact shape _ip_exclude_locally writes: `/`
#     plus a literal path whose glob characters are backslash-escaped. A comment, a
#     glob, or a negation is somebody else's and is never touched.
#   - A candidate goes only when the COMMITTED files alone ignore it: the scratch
#     repo has neither info/exclude nor global excludes, so the line cannot vouch
#     for itself. While the merge has not landed the rule (a defer, a conflict
#     abort) HEAD does not cover the path, the line stays, and the bridge holds.
# Fail-soft: every refusal returns 0 and leaves the file as it was. It is a
# read-modify-write, so a line another run appends within the same few
# milliseconds is lost, and that run re-derives it at its next integrate.
_ip_prune_redundant_excludes() {
  local _excl _p _pat _tmp _rc
  local -a _paths=() _gone=()
  _excl="$(git -C "$REPO" rev-parse --git-path info/exclude 2>/dev/null)"
  case "$_excl" in /*|[A-Za-z]:*|'') ;; *) _excl="$REPO/$_excl";; esac
  { [ -n "$_excl" ] && [ -f "$_excl" ]; } || return 0
  # One sed over the file, not two forks per line: it keeps a line only in the shape _ip_exclude_locally writes
  # (a slash, then a literal path whose glob characters are escaped) and prints that path unescaped ().
  while IFS= read -r _p || [ -n "$_p" ]; do
    _paths+=("$_p")
  done < <(sed -n '/^\/./{s/^\///;h;s/\\[][*?\\]//g;/[][*?\\]/d;g;s/\\\([][*?\\]\)/\1/g;p;}' "$_excl" 2>/dev/null)
  [ "${#_paths[@]}" -eq 0 ] && return 0
  while IFS= read -r -d '' _p; do
    _gone+=("$_p")
  done < <(printf '%s\0' "${_paths[@]}" | _ip_upstream_ignored_subset HEAD)
  [ "${#_gone[@]}" -eq 0 ] && return 0
  _pat="$(mktemp 2>/dev/null)" || return 0
  _tmp="$(mktemp 2>/dev/null)" || { rm -f "$_pat"; return 0; }
  # the lines to drop are the ones _ip_exclude_locally writes for those paths
  printf '%s\n' "${_gone[@]}" | sed 's/[][*?\\]/\\&/g; s|^|/|' > "$_pat"
  grep -vxFf "$_pat" "$_excl" > "$_tmp" 2>/dev/null
  _rc=$?
  # rc 1 = every line was dropped (empty output), which is a result; rc 2 is not.
  if [ "$_rc" -le 1 ] && cat "$_tmp" > "$_excl" 2>/dev/null; then
    for _p in "${_gone[@]}"; do
      log "untrack-ahead: pruned from info/exclude (HEAD's .gitignore now ignores it): $_p (g-306-540)"
    done
  fi
  rm -f "$_pat" "$_tmp"
  return 0
}

_ip_unstage_paths() {  # paths as args -> each back to HEAD's index entry, 200 per git call (a Windows command line is 32 KB)
  local _i=0
  local -a _all=("$@")
  while [ "$_i" -lt "$#" ]; do
    git -C "$REPO" --literal-pathspecs reset -q -- "${_all[@]:_i:200}" >/dev/null 2>&1 \
      || log "untrack-ahead: git reset failed for the batch of paths from number $((_i + 1)) — read git status before the next commit (guard-3799)"
    _i=$((_i + 200))
  done
}

_ip_untrack_upstream_ignored_deletions() {
  local _p _out _err _rc _staged_now _want
  local -a _cands=() _untracked=() _ign=()
  _IP_UC_CANDS=(); _IP_UC_WHY=""   # : each give-up below hands its paths to the merge
  [ -f "$GITDIR/MERGE_HEAD" ] && return 0
  # UNTRACKED files UPSTREAM ignores are excluded first (no index write). The churn
  # self-heal commits untracked self-namespace files by the LOCAL rules, which lack
  # UPSTREAM's until this merge lands them, so a box lagging behind an untrack
  # re-tracks the very file upstream untracked (measured on a fleet box, 2026-09-28:
  # 782624ecb1 and 790c1000df each re-added an ignored spool).
  while IFS= read -r -d '' _p; do _untracked+=("$_p"); done \
    < <(git -C "$REPO" ls-files --others --exclude-standard -z 2>/dev/null)
  if [ "${#_untracked[@]}" -gt 0 ]; then
    while IFS= read -r -d '' _p; do _ign+=("$_p"); done \
      < <(printf '%s\0' "${_untracked[@]}" | _ip_upstream_ignored_subset)
    if [ "${#_ign[@]}" -gt 0 ]; then
      _ip_exclude_locally "${_ign[@]}"
      for _p in "${_ign[@]}"; do
        log "untrack-ahead: excluded (untracked, kept on disk): $_p — $UPSTREAM ignores it, so the self-heal must not commit it (g-306-536)"
      done
    fi
  fi
  _ip_untrack_candidates || return 0   # deleted upstream, still tracked here, ignored there: defined above the tick ()
  _cands=("${_IP_UC_CANDS[@]}"); _IP_UC_CANDS=()
  if [ -n "$(git -C "$REPO" diff --cached --name-only 2>/dev/null)" ]; then
    _ip_untrack_giveup staged "${_cands[@]}"
    log "untrack-ahead: ${#_cands[@]} path(s) $UPSTREAM deleted AND ignores are still tracked here, but the index already holds staged entries — not committing over them (guard-741); the merge proceeds and puts back what it removes from the disk (g-115-16944)"
    return 0
  fi
  _ip_exclude_locally "${_cands[@]}"
  # The paths go to git on stdin. As arguments the 31,290 paths of one agent-store untrack are 2,242,488 bytes:
  # over a 2,097,152-byte ARG_MAX git fails with E2BIG, and the merge that follows then deletes every clean path
  # from the disk (30,000 live files in the hermetic test; a Windows command line is 32 KB). update-index removes
  # the entries with no pathspec matching: 0.2 s for 31,290 paths where rm --cached took 35 s ().
  # stderr is kept: an index command's failure has to be visible (guard-3799).
  _err="$(printf '%s\0' "${_cands[@]}" | git -C "$REPO" update-index --force-remove -z --stdin 2>&1)"
  _rc=$?
  _staged_now="$(git -C "$REPO" diff --cached --name-only -z 2>/dev/null | tr '\0' '\n' | LC_ALL=C sort)"
  _want="$(printf '%s\n' "${_cands[@]}" | LC_ALL=C sort)"
  if [ "$_rc" -ne 0 ] || [ "$_staged_now" != "$_want" ]; then
    _ip_unstage_paths "${_cands[@]}"
    if [ "$_rc" -ne 0 ]; then
      _ip_untrack_giveup update-index "${_cands[@]}"
      log "untrack-ahead: git update-index --force-remove failed (rc=${_rc}) — restored the index; the merge proceeds and puts back what it removes from the disk (g-115-16944)"
      [ -n "$_err" ] && printf '%s\n' "$_err" | while IFS= read -r _p; do log "untrack-ahead:   | ${_p}"; done
    else
      _ip_untrack_giveup index-held-more "${_cands[@]}"
      log "untrack-ahead: the index held more than the untrack — restored it; the merge proceeds and puts back what it removes from the disk (guard-741, g-115-16944)"
    fi
    return 0
  fi
  _out="$(git -C "$REPO" commit -q -m "chore(${MIND_AGENT:-iteration-push}): untrack ${#_cands[@]} path(s) $UPSTREAM deleted and ignores, kept on disk (iteration-push untrack-ahead, g-306-536)" 2>&1)"
  _rc=$?
  if [ "$_rc" -ne 0 ]; then
    _ip_unstage_paths "${_cands[@]}"
    _ip_untrack_giveup commit-refused "${_cands[@]}"
    log "untrack-ahead: commit refused (rc=${_rc}) — restored the index; the merge proceeds and puts back what it removes from the disk (g-115-16944)"
    [ -n "$_out" ] && printf '%s\n' "$_out" | while IFS= read -r _p; do log "untrack-ahead:   | ${_p}"; done
    return 0
  fi
  for _p in "${_cands[@]}"; do
    log "untrack-ahead: untracked (kept on disk, now in info/exclude): $_p — $UPSTREAM deleted it and ignores it (g-306-536)"
  done
  return 0
}

# --- Post-merge agents/-ignore assert () -----------------------------
# Every merge surface that lands an agents/-namespace path asserts AFTER the
# merge that `git ls-files` lists no path an agents/ ignore rule covers.
# A path that is simultaneously tracked and ignored is the shape that wedged
# the fleet: upstream untrack+ignore, a merge that re-tracks it, and the
# modify/delete conflict that no retry clears (, rb-12266).
# NON-BLOCKING: a hit is a warning, never a refusal — the merge already landed
# and refusing to proceed would strand the commit. The caller decides what to
# do with the warning (typically: log it, let the next untrack-ahead pass
# clean it up).
_ip_assert_no_agents_ignored_tracked() {
  local repo="${1:-$REPO}"
  local hit rc
  # --no-index: judge by the ignore rules, not by the index (a tracked file
  # is always "not ignored" under default --no-index=false semantics... actually
  # --no-index makes check-ignore skip the index entirely, which is what we
  # want: we are asking "would this path be ignored if it were untracked?").
  # tr: a command substitution drops the NULs, which ran every hit into one line ().
  hit="$(git -C "$repo" ls-files -z 2>/dev/null \
        | git -C "$repo" check-ignore --no-index -z --stdin 2>/dev/null \
        | tr '\0' '\n')"
  rc=$?
  if [ -n "$hit" ]; then
    log "untrack-ahead: WARNING — post-merge assert found tracked paths that agents/ ignore rules cover (g-399-02):"
    printf '%s\n' "$hit" | while IFS= read -r _p; do
      [ -n "$_p" ] && log "untrack-ahead:   | $_p"
    done
    return 1
  fi
  return 0
}
