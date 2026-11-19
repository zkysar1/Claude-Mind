#!/usr/bin/env bash
# session-close-push.sh — publish THIS session's commit(s) at session close without
# bulk-pushing the box's whole local branch ().
#
# Why this exists: encode-session Phase Final.5 used to end with
# `iteration-push.sh --min-commits 1`, which pushes the CURRENT BRANCH. A worker box never
# pushes main (guard-3423), so its main runs far ahead of origin (392 commits measured on
# one box), and iteration-push.sh's stranded-depth alarm only WARNS — that call would have
# published every one of them, which guard-1145 forbids without a store check and an owner
# notice. The measurements and the decisions: core/config/rationale/session-close-push.md.
#
# One git-derived number picks the route: AHEAD = commits HEAD holds that origin's branch
# tip does not.
#   AHEAD <  ITERATION_PUSH_BULK_ALARM (default 25, the alarm's own depth) -> "normal":
#       exec iteration-push.sh --min-commits 1, exactly what Final.5 ran before.
#   AHEAD >= that depth, or unreadable -> "only-session": publish ONLY the commit(s) named with --commit.
#       Each is cherry-picked onto origin's tip inside the object store
#       (git merge-tree --write-tree --merge-base=<commit>^, then git commit-tree), checked,
#       pushed as a fast-forward, and read back. Local main, the index and the worktree are
#       never touched, so a co-resident session and the periodic sync tick are undisturbed
#       and no tree lock is needed.
#
# Contract: never forces; never rewrites history; a conflict or a failed check REFUSES and
# leaves origin as it was; fail-soft (exit 0) unless --strict. stdout carries a ROUTE line
# and, on the only-session route, one RESULT line; everything else goes to stderr and to
# $GIT_DIR/iteration-push.log (the file iteration-push.sh keeps, so the box's push history
# reads in one place). Needs git >= 2.40 (merge-tree --merge-base) on that route only.

set -uo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
REPO="${ITERATION_PUSH_REPO:-}"
REMOTE="origin"
DRY_RUN=0
STRICT=0
COMMITS=()
SHIP=()
ROUTE="unknown"
AHEAD="?"
BULK_ALARM="?"
GITDIR=""
BUILD_WHY=""
NEW=""
N=0

usage() {
  cat <<'EOF'
Usage: session-close-push.sh [--commit <sha>]... [--repo <path>] [--dry-run] [--strict]

Publish this session's commit(s) at session close.
  --commit <sha>  A commit this session made (the commit_sha iteration-commit.sh printed).
                  Repeatable; shipped in the order given. Omit when the session made none.
  --repo <path>   Repo to publish from (default: $ITERATION_PUSH_REPO, else PROJECT_ROOT
                  from _paths.sh, else two levels above this script).
  --dry-run       Build and check everything, push nothing (normal route: iteration-push.sh
                  --dry-run).
  --strict        Exit non-zero on a refusal (3) or a failure (1). Default: always 0.
Env: ITERATION_PUSH_BULK_ALARM (default 25) is the AHEAD depth at which the route changes;
ITERATION_PUSH_TIMEOUT_S bounds every network call (default 120).
EOF
}

while [ $# -gt 0 ]; do
  case "$1" in
    --commit)  [ -n "${2:-}" ] || { echo "[session-close-push] --commit needs a sha" >&2; exit 2; }
               COMMITS+=("$2"); shift 2;;
    --repo)    REPO="${2:-}"; shift $(( $# >= 2 ? 2 : 1 ));;
    --dry-run) DRY_RUN=1; shift;;
    --strict)  STRICT=1; shift;;
    -h|--help) usage; exit 0;;
    # An unknown flag is refused, not skipped: a typo'd --commit would otherwise run the
    # route with nothing to ship and read as a success.
    *)         echo "[session-close-push] unknown arg: $1" >&2; usage >&2; exit 2;;
  esac
done

log() {
  echo "[session-close-push] $*" >&2
  local _lf="${ITERATION_PUSH_LOG_FILE:-}"
  if [ -z "$_lf" ] && [ -n "$GITDIR" ]; then _lf="$GITDIR/iteration-push.log"; fi
  if [ -n "$_lf" ]; then
    printf '%s [session-close-push] %s\n' "$(date +%Y-%m-%dT%H:%M:%S)" "$*" >>"$_lf" 2>/dev/null || true
  fi
}

# finish <status> <strict-exit-code> [key=value ...] — the one exit of the only-session route.
finish() {
  local status="$1" rc="$2"; shift 2
  echo "RESULT route=${ROUTE} status=${status} ahead=${AHEAD} bulk_alarm=${BULK_ALARM}${*:+ $*}"
  if [ "$STRICT" = 1 ]; then exit "$rc"; fi
  exit 0
}

# Resolve the repo root as iteration-push.sh does: flag/env > PROJECT_ROOT (_paths.sh) > script-relative.
if [ -z "$REPO" ]; then
  if [ -f "$HERE/_paths.sh" ]; then
    # shellcheck disable=SC1091
    source "$HERE/_paths.sh" 2>/dev/null || true
    REPO="${PROJECT_ROOT:-}"
  fi
fi
[ -z "$REPO" ] && REPO="$(cd "$HERE/../.." && pwd)"
if command -v cygpath >/dev/null 2>&1; then
  HERE="$(cygpath -m "$HERE" || printf '%s' "$HERE")"
  REPO="$(cygpath -m "$REPO" || printf '%s' "$REPO")"
fi

if ! git -C "$REPO" rev-parse --git-dir >/dev/null 2>&1; then
  log "not a git repo: $REPO — nothing published"
  finish refused 3 "detail=not-a-git-repo"
fi
GITDIR="$(git -C "$REPO" rev-parse --git-dir 2>/dev/null || echo "")"
case "$GITDIR" in
  /*|[A-Za-z]:*) ;;
  *) GITDIR="$REPO/$GITDIR";;
esac
BRANCH="$(git -C "$REPO" symbolic-ref --quiet --short HEAD 2>/dev/null || true)"
if [ -z "$BRANCH" ]; then
  log "detached HEAD: no branch to publish — nothing published"
  finish refused 3 "detail=detached-head"
fi

BULK_ALARM="${ITERATION_PUSH_BULK_ALARM:-25}"
case "$BULK_ALARM" in ''|*[!0-9]*) BULK_ALARM=25;; esac

# Network bounds, the same two iteration-push.sh sets (): timeout(1) against every
# stall, ssh keepalive against a dead peer. A caller's own GIT_SSH_COMMAND is never clobbered.
IP_TMO=""
if command -v timeout >/dev/null 2>&1; then IP_TMO="timeout ${ITERATION_PUSH_TIMEOUT_S:-120}"; fi
if [ -z "${GIT_SSH_COMMAND:-}" ]; then
  export GIT_SSH_COMMAND="ssh -o ServerAliveInterval=${ITERATION_PUSH_SSH_KEEPALIVE_S:-15} -o ServerAliveCountMax=${ITERATION_PUSH_SSH_KEEPALIVE_MAX:-4}"
fi
export GIT_TERMINAL_PROMPT=0

# The remote's current tip of $BRANCH, read from the remote itself: the tracking ref can be
# stale and FETCH_HEAD is shared with every concurrent fetch on this checkout.
remote_tip() {
  $IP_TMO git -C "$REPO" ls-remote "$REMOTE" "refs/heads/$BRANCH" 2>/dev/null \
    | awk -v r="refs/heads/$BRANCH" '$2 == r { print $1; exit }'
}
is_oid() { printf '%s' "$1" | grep -Eq '^[0-9a-f]{40}([0-9a-f]{24})?$'; }
# have_tip <oid>: the commit object is in this clone, fetching the branch once when it is not.
have_tip() {
  git -C "$REPO" cat-file -e "$1^{commit}" 2>/dev/null && return 0
  $IP_TMO git -C "$REPO" fetch --quiet "$REMOTE" "$BRANCH" >/dev/null 2>&1
  git -C "$REPO" cat-file -e "$1^{commit}" 2>/dev/null
}

TIP="$(remote_tip)"
if ! is_oid "$TIP" || ! have_tip "$TIP"; then
  log "cannot read origin's $BRANCH tip (ls-remote or fetch failed) — nothing published; the session's commit stays local"
  finish failed 1 "detail=no-remote-tip"
fi
AHEAD="$(git -C "$REPO" rev-list --count "$TIP..HEAD" 2>/dev/null)" || AHEAD=""
# An unreadable count is "unknown", never 0: 0 would pick the route that pushes the whole branch.
case "$AHEAD" in ''|*[!0-9]*) AHEAD="unknown";; esac

if [ "$AHEAD" != "unknown" ] && [ "$AHEAD" -lt "$BULK_ALARM" ]; then
  ROUTE="normal"
  echo "ROUTE normal ahead=$AHEAD bulk_alarm=$BULK_ALARM — below the alarm depth: iteration-push.sh --min-commits 1 (session-end pull + push, unchanged)"
  args=(--repo "$REPO" --min-commits 1)
  [ "$DRY_RUN" = 1 ] && args+=(--dry-run)
  [ "$STRICT" = 1 ] && args+=(--strict)
  exec bash "$HERE/iteration-push.sh" "${args[@]}"
fi

ROUTE="only-session"
echo "ROUTE only-session ahead=$AHEAD bulk_alarm=$BULK_ALARM"
log "ahead=$AHEAD, bulk alarm depth $BULK_ALARM: a branch push would publish every unpushed commit (guard-1145, guard-3423); publishing only the commit(s) named with --commit"
if [ "${#COMMITS[@]}" -eq 0 ]; then
  log "no --commit given: this session made no commit, so there is nothing to publish"
  finish nothing-to-ship 0 "detail=no-commit-given"
fi

# Each named commit must be a plain one-parent commit of this checkout that origin lacks.
for c in "${COMMITS[@]}"; do
  full="$(git -C "$REPO" rev-parse --verify --quiet "${c}^{commit}" 2>/dev/null || true)"
  if [ -z "$full" ]; then
    log "REFUSED: '$c' is not a commit in this checkout"; finish refused 3 "detail=not-a-commit"
  fi
  if ! git -C "$REPO" merge-base --is-ancestor "$full" HEAD 2>/dev/null; then
    log "REFUSED: $full is not in HEAD's history"; finish refused 3 "detail=not-in-head"
  fi
  if git -C "$REPO" merge-base --is-ancestor "$full" "$TIP" 2>/dev/null; then
    log "$full is already part of origin/$BRANCH"; continue
  fi
  if [ "$(git -C "$REPO" rev-list --parents -n 1 "$full" | wc -w | tr -d ' ')" != 2 ]; then
    log "REFUSED: $full is a merge or a root commit, which cannot be cherry-picked"; finish refused 3 "detail=not-one-parent"
  fi
  SHIP+=("$full")
done
if [ "${#SHIP[@]}" -eq 0 ]; then
  finish already-landed 0 "detail=every-commit-already-on-origin"
fi

# build_onto <tip>: cherry-pick each commit of $SHIP onto <tip> inside the object store.
# Sets NEW (the last commit built) and N (how many). rc 0 built or all already applied,
# 11 conflict, 12 any other failure (BUILD_WHY says which).
build_onto() {
  local cur="$1" c parent out mrc tree an ae ad
  NEW="$cur"; N=0
  for c in "${SHIP[@]}"; do
    parent="$(git -C "$REPO" rev-parse "$c^" 2>/dev/null)" || { BUILD_WHY="no parent for $c"; return 12; }
    out="$(git -C "$REPO" merge-tree --write-tree --merge-base="$parent" "$NEW" "$c" 2>&1)"; mrc=$?
    if [ "$mrc" -eq 1 ]; then
      BUILD_WHY="$(printf '%s\n' "$out" | grep -E '^CONFLICT' | head -3 | tr '\n' ';')"
      return 11
    fi
    if [ "$mrc" -ne 0 ]; then
      BUILD_WHY="git merge-tree rc=$mrc ($(git --version); --merge-base needs 2.40+): $(printf '%s\n' "$out" | head -2 | tr '\n' ' ')"
      return 12
    fi
    tree="${out%%$'\n'*}"
    is_oid "$tree" || { BUILD_WHY="git merge-tree printed no tree id"; return 12; }
    if [ "$tree" = "$(git -C "$REPO" rev-parse "$NEW^{tree}")" ]; then
      log "origin already holds the change of $c (tree unchanged) — skipping it"
      continue
    fi
    an="$(git -C "$REPO" log -1 --format=%an "$c")"
    ae="$(git -C "$REPO" log -1 --format=%ae "$c")"
    ad="$(git -C "$REPO" log -1 --format=%aI "$c")"
    NEW="$(git -C "$REPO" log -1 --format=%B "$c" \
      | GIT_AUTHOR_NAME="$an" GIT_AUTHOR_EMAIL="$ae" GIT_AUTHOR_DATE="$ad" \
        git -C "$REPO" commit-tree "$tree" -p "$NEW")" || { BUILD_WHY="git commit-tree failed for $c"; return 12; }
    N=$((N + 1))
  done
  return 0
}

# check_built: the property that justifies the push, checked right before it. Exactly the
# commits built sit over origin's tip, and the shipped diff touches only paths the session's
# own commit(s) touched. A failure sets BUILD_WHY.
check_built() {
  local cnt changed touched extra c
  cnt="$(git -C "$REPO" rev-list --count "$TIP..$NEW" 2>/dev/null || echo "?")"
  if [ "$cnt" != "$N" ]; then BUILD_WHY="expected $N new commit(s) over origin's tip, found $cnt"; return 1; fi
  if ! git -C "$REPO" merge-base --is-ancestor "$TIP" "$NEW" 2>/dev/null; then
    BUILD_WHY="the new tip does not descend from origin's tip"; return 1
  fi
  changed="$(git -C "$REPO" -c core.quotePath=false diff --name-only "$TIP" "$NEW")"
  touched="$(for c in "${SHIP[@]}"; do git -C "$REPO" -c core.quotePath=false diff-tree -r --no-commit-id --name-only "$c^" "$c"; done)"
  extra="$(printf '%s\n' "$changed" | grep -vxF -f <(printf '%s\n' "$touched") | grep -v '^$' || true)"
  if [ -n "$extra" ]; then
    BUILD_WHY="the shipped diff touches path(s) the session's commit(s) did not: $(printf '%s' "$extra" | head -3 | tr '\n' ' ')"
    return 1
  fi
  return 0
}

attempt=1
while :; do
  build_onto "$TIP"; brc=$?
  if [ "$brc" -eq 11 ]; then
    log "REFUSED: the session's commit conflicts with origin/$BRANCH ($BUILD_WHY) — origin untouched; integrate through iteration-push.sh and resolve by hand"
    finish refused 3 "detail=conflict"
  elif [ "$brc" -ne 0 ]; then
    log "FAILED before any push: $BUILD_WHY"
    finish failed 1 "detail=build"
  fi
  if [ "$N" -eq 0 ]; then
    finish already-landed 0 "detail=origin-holds-the-change"
  fi
  if ! check_built; then
    log "REFUSED: $BUILD_WHY — origin untouched"
    finish refused 3 "detail=check"
  fi
  paths="$(git -C "$REPO" diff --name-only "$TIP" "$NEW" | wc -l | tr -d ' ')"
  if [ "$DRY_RUN" = 1 ]; then
    log "dry-run: WOULD publish $N commit(s), $paths path(s), as ${NEW} over origin's ${TIP} — nothing pushed ($AHEAD local commit(s) stay unpublished)"
    finish dry-run 0 "would_ship=$NEW commits=$N paths=$paths onto=$TIP"
  fi

  PUSH_OUT="$($IP_TMO git -C "$REPO" push "$REMOTE" "$NEW:refs/heads/$BRANCH" 2>&1)"; prc=$?
  if [ "$prc" -eq 0 ]; then break; fi
  # One bounded retry when the tip moved (race-shaped rejection): read it again and rebuild.
  if [ "$attempt" -lt 2 ] && printf '%s' "$PUSH_OUT" | grep -qiE 'non-fast-forward|fetch first|cannot lock ref|\[rejected\]'; then
    attempt=$((attempt + 1))
    log "push rejected (origin's tip moved) — reading the tip again and rebuilding once"
    TIP="$(remote_tip)"
    if ! is_oid "$TIP" || ! have_tip "$TIP"; then
      log "FAILED: cannot read origin's $BRANCH tip for the retry"; finish failed 1 "detail=no-remote-tip"
    fi
    continue
  fi
  log "FAILED: push rc=$prc: $(printf '%s' "$PUSH_OUT" | tail -n 1)"
  finish failed 1 "detail=push"
done

# Read back from the remote itself: the push's own success echo is not proof.
GOT="$(remote_tip)"
if [ "$GOT" != "$NEW" ]; then
  # Origin may have moved on since; that is fine when our commit is in its history.
  if is_oid "$GOT" && have_tip "$GOT" && git -C "$REPO" merge-base --is-ancestor "$NEW" "$GOT" 2>/dev/null; then
    log "origin has moved on since the push; $NEW is in its history"
  else
    log "FAILED: pushed $NEW but origin's $BRANCH reads ${GOT:-nothing} — not confirmed"
    finish failed 1 "detail=read-back-mismatch"
  fi
fi
log "published $N commit(s), $paths path(s): origin/$BRANCH was ${TIP} now includes ${NEW}; $AHEAD local commit(s) stay unpublished by design (bulk alarm depth $BULK_ALARM)"
finish shipped 0 "shipped=$NEW commits=$N paths=$paths onto=$TIP"
