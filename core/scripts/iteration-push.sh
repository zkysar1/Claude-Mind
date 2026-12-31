#!/usr/bin/env bash
# iteration-push.sh — Fail-soft, rate-limited push of the shared Mind tree to origin.
#
# USER DIRECTIVE (user 2026-07-02, ): loop-commits
# accumulate locally via iteration-commit.sh (which explicitly does NOT push —
# see its header "push is manual or via a future iteration-push.sh"). This is
# that durable mechanism: keep origin current without a per-commit push storm.
# Wired into iteration-close.sh do_productivity_check AFTER the state-update
# commit and BEFORE the ITERATION COMPLETE imperative.
#
# Contract:
#   - Push the current branch to origin. NEVER force-push, NEVER rewrite history.
#   - FETCH + INTEGRATE first (multi-machine): before the push decision, run a
#     throttled `git fetch origin <branch>` (default: at most once per
#     FETCH_INTERVAL_MIN, stateless via FETCH_HEAD mtime), and if origin has
#     commits local lacks, `git merge --no-edit` them in (merge, NEVER rebase —
#     shared history is never rewritten). This is what keeps EVERY machine both
#     fetching updates from GitHub and pushing updates to GitHub: without it, the
#     first push from a second machine wedges this machine's pushes permanently
#     (non-fast-forward retried forever — the 2026-07-03 6-vs-12 divergence).
#     Merge safety in the shared multi-agent tree: the integrate REFUSES if the
#     index has staged entries (it cannot absorb a concurrent partner's staged
#     files the way a bare `git commit` can — guard-741/guard-836 hazard does
#     not apply), and refuses rather than overwrites files that are dirty WHEN
#     IT LANDS. git checks only at that moment: a plain `git merge` silently
#     overwrote a write made while its merge drivers ran, so the merge is
#     computed off the tree first (_ip_merge_upstream, ). The
#     fast-forward's own checkout is still unguarded: git treats an IGNORED
#     local file (a committed rule or an info/exclude line alike, measured on
#     2.43.0) as expendable, so a merge that tracks such a path replaces the
#     local copy (). The info/exclude lines _ip_exclude_locally writes
#     are a bridge, pruned once HEAD's own rules cover the path ().
#     Any merge failure (dirty tree, staged entries, true conflict) is aborted
#     cleanly (merge --abort if MERGE_HEAD exists) and logged LOUDLY. Dirty-tree
#     refusals self-heal in-run (agents/<self>/* churn is COMMITTED pathspec-
#     limited, ; agents/<other>/* churn is CLEARED, ) and
#     the merge retries once, as does a CONFLICT on paths dirty in agents/<self>/
#     (a stale committed snapshot, ); remaining shapes (staged partner
#     work, dirty core/world files) defer to next iteration. A REPEATED conflict
#     log means a true cross-machine content conflict — surface it, do not
#     silence it.
#   - Rate-limit (batch): push only when local is ahead of origin by
#     >= MIN_COMMITS, OR the OLDEST unpushed commit is >= MAX_AGE_MIN minutes old
#     (a freshness floor so a lone commit does not sit unpushed for hours).
#     Both thresholds are derived purely from git state — no timestamp file, so
#     the decision is stateless, race-tolerant, and SELF-COORDINATING across the
#     shared multi-agent tree: all agents share ONE .git, so after any agent
#     pushes, the shared refs/remotes/origin/<branch> ref advances and every
#     other agent's next iteration-close sees 0-ahead and skips (no push storm,
#     no timestamp-file contention).
#   - Skip when .git/index.lock is held; retry next iteration. Remove it only
#     when _git_index_lock.py proves it stale (guard-853/883, ).
#   - Age floor without a close (): the freshness floor above is judged when a loop
#     CLOSES, so a loop inside one long iteration kept a lone commit as old as it got (origin/main
#     sat still 2 h 13 min on 2026-10-14 while four loops each deferred). The out-of-loop --ff-only
#     tick therefore hands THIS push path a branch that is 0 behind origin, has nothing staged and
#     whose oldest unpushed commit has reached MAX_AGE_MIN, when tick_claim_probe.py --pusher
#     licenses it (a loop whose close pushes the shared branch runs here, and no worker Body does).
#     It never merges: a rejected push is logged and left to the loop, and so is a branch that the
#     push path's own count finds behind ().
#   - Assistant-seat publish (): --publish-assistant, run by the Stop hook
#     assistant-carrier-hook.sh, publishes the commits of a box with no loop and no worker Body to
#     the session's carrier ref. It never fetches, merges, moves HEAD or pushes the shared branch.
#   - Fail-soft: ANY failure (auth, network, fetch, merge) logs to stderr and
#     exits 0 — a sync failure MUST NEVER block or abort the loop. Next iteration
#     retries. Never forced.
#   - Push-race recovery (): a race-shaped push rejection
#     (non-fast-forward / fetch-first / cannot-lock-ref) triggers ONE bounded
#     in-invocation recovery — unthrottled fetch + merge + one retry push —
#     before deferring. Without it, the fetch throttle makes the next
#     iteration's retry re-fail against the same stale tracking ref for up to
#     FETCH_INTERVAL_MIN while a deep-close commit sits stranded local-only
#     (the rb-3970 completed-but-not-on-origin phantom window). Auth/network
#     failures do not match the race signature and defer directly.
#   - Tree-index gate (): REFUSE to push, loudly, when the push would deliver a
#     knowledge-tree index (<world>/knowledge/tree/_tree.yaml) the tree readers cannot load —
#     one YAML error there fails retrieve.sh on every box that pulls it. Judged at the tip
#     being pushed, before the first push and again before the push-race retry. A break
#     origin already holds never wedges unrelated work, and the worker carrier ref is exempt.
#     Fail-open when the check cannot run. Override: TREE_INDEX_PARSE_OVERRIDE="<why>".
#   - Purged-history migration (): when origin took a path out of its history
#     (git-history-purge.sh), history-purge-check.sh moves this clone to the same new commits,
#     after the fetch and before any merge. A purge that cannot be applied yet ends the run.
#   - Headless-safe: GIT_TERMINAL_PROMPT=0 turns a would-be credential PROMPT into
#     an immediate failure instead of a hang.
#   - Auth via the repo's configured credential helper (GCM `manager` over HTTPS);
#     no PAT is embedded, constructed, or printed (guard-724). The remote URL is
#     the plain https://github.com/... form (no tokenized URL).
#
# Exit: always 0 (fail-soft) UNLESS --strict is passed (tests only), in which
#       case a genuine push/merge failure exits 1 and a throttle/skip still exits 0.
#
# Origin:  (alpha, user-directed keep-github-current-autopush).
#         Fetch+integrate: user-directed 2026-07-03 (bolster the GitHub side of
#         the relationship — both directions, regardless of what computer).

set -uo pipefail   # deliberately NOT -e: fail-soft is the whole point; every
                   # failure path is handled explicitly and exits 0 by default.

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"

REPO="${ITERATION_PUSH_REPO:-}"
BRANCH_OVERRIDE=""
DRY_RUN=0
STRICT=0
MIN_COMMITS="${ITERATION_PUSH_MIN_COMMITS:-5}"
MAX_AGE_MIN="${ITERATION_PUSH_MAX_AGE_MIN:-20}"
# The depth at which a push stops being routine (): the push path logs its STRANDED-DEPTH
# ALARM from here, and the out-of-loop tick never pushes from here (, guard-1145).
BULK_ALARM="${ITERATION_PUSH_BULK_ALARM:-25}"
case "$BULK_ALARM" in ''|*[!0-9]*) BULK_ALARM=25;; esac
FETCH_INTERVAL_MIN="${ITERATION_PUSH_FETCH_INTERVAL_MIN:-10}"
NO_FETCH=0
NO_PUSH=0
FF_ONLY=0
PUSH_WORKER_REF=0
ASSISTANT_PUBLISH=0
WORKER_PUBLISH=0
WORKER_REF_AGENT="${MIND_AGENT:-}"
WORKER_REF_SID="${MIND_SID:-}"
# : a worker (--push-worker-ref, or --no-push with BODY_ROLE=worker)
# integrates origin/main into the current branch when it is not main, so a checkout
# left on a feature branch keeps receiving main's commits. Default ON; opt out with
# the env var.
WORKER_MAIN_INTEGRATE="${ITERATION_PUSH_WORKER_MAIN_INTEGRATE:-1}"

# --- Network bound for every push () -------------------------------
# Each `git push` below is a NETWORK call that carried NO bound of its own. git
# has no push-side equivalent of http.lowSpeedLimit on the ssh transport, and an
# effective ssh config with `serveraliveinterval 0` (the default, and what
# `ssh -G github.com` reports on these boxes) means keepalives are OFF — so a
# half-open connection hangs until the kernel gives up, which is tens of
# minutes. Measured on ZDS-Mind 2026-08-26: one stalled push blocked the
# autonomous loop for 681s and would NOT have self-recovered.
#
# TWO bounds, because neither reaches every stall on its own:
#   ssh keepalive — detects a DEAD PEER (answers nothing) in KEEPALIVE_S *
#                   KEEPALIVE_MAX seconds. Set HERE rather than in a
#                   machine-local ~/.ssh/config so it TRAVELS with the repo to
#                   every box; covers the fetches below for free as a result.
#   timeout(1)    — bounds wall-clock against EVERY stall cause, including an
#                   application-level wedge where the peer still answers
#                   keepalives — which the keepalive by construction cannot see.
# The keepalive alone would leave that second case unbounded; the timeout alone
# would not protect fetch. Hence both.
#
# A bounded failure is deliberately NOT special-cased: rc=124 falls through the
# same "Auth / network / non-race shapes" branch as any other failed push and
# soft_exit 1s — i.e. it degrades to retry-next-iteration, which is exactly the
# existing fail-soft contract.
IP_PUSH_TIMEOUT_S="${ITERATION_PUSH_TIMEOUT_S:-120}"   # vs a measured ~0.7s normal round-trip
IP_SSH_KEEPALIVE_S="${ITERATION_PUSH_SSH_KEEPALIVE_S:-15}"
IP_SSH_KEEPALIVE_MAX="${ITERATION_PUSH_SSH_KEEPALIVE_MAX:-4}"
# Deliberately word-split at each call site: expands to `timeout <n>`, or to
# NOTHING where timeout(1) is absent (BSD/macOS/git-bash), which preserves
# today's unbounded-but-working behaviour instead of failing the push outright.
if command -v timeout >/dev/null 2>&1; then
  IP_TMO="timeout ${IP_PUSH_TIMEOUT_S}"
else
  IP_TMO=""
  # Announced, never silent: an unbounded box is the exact condition this guard
  # exists to remove, and a silent fallback is indistinguishable from success.
  echo "[iteration-push] NOTE: timeout(1) unavailable — pushes bounded by ssh keepalive only" >&2
fi
# Never clobber a caller-supplied GIT_SSH_COMMAND (custom key, proxy, jump host).
if [ -z "${GIT_SSH_COMMAND:-}" ]; then
  export GIT_SSH_COMMAND="ssh -o ServerAliveInterval=${IP_SSH_KEEPALIVE_S} -o ServerAliveCountMax=${IP_SSH_KEEPALIVE_MAX}"
fi

usage() {
  cat <<'EOF'
Usage: iteration-push.sh [--repo <path>] [--branch <name>] [--min-commits <n>]
                         [--max-age-min <m>] [--fetch-interval-min <m>]
                         [--no-fetch] [--no-push] [--dry-run] [--strict] [-h|--help]

Fail-soft, rate-limited bidirectional sync of the current branch with origin.
Fetches origin (throttled) and merges origin-ahead commits in (never rebase,
never force), then pushes when local is >= --min-commits ahead OR the oldest
unpushed commit is >= --max-age-min minutes old. Never blocks the loop.

Options:
  --repo <path>       Repo to push (default: $ITERATION_PUSH_REPO, else PROJECT_ROOT
                      from _paths.sh, else two levels above this script).
  --branch <name>     Branch to push (default: current branch).
  --min-commits <n>   Ahead-count threshold (default 5, env ITERATION_PUSH_MIN_COMMITS).
  --max-age-min <m>   Oldest-unpushed-commit age floor in minutes (default 20,
                      env ITERATION_PUSH_MAX_AGE_MIN).
  --fetch-interval-min <m>  Throttle: skip fetch if FETCH_HEAD is younger than
                      this many minutes (default 10, env
                      ITERATION_PUSH_FETCH_INTERVAL_MIN). 0 = always fetch.
  --no-fetch          Skip the fetch (offline/tests). The last-known origin ref is still
                      merged when it is ahead.
  --no-push           Fetch + integrate, then STOP before the push decision.
                      The inverse of --no-fetch. This is the session-start
                      continuity pull for local-backend deployments: a starting
                      session must become current WITHOUT publishing its state
                      as a side effect of starting (g-115-3871).
  --ff-only           OUT-OF-LOOP SYNC TICK (g-115-11070), for a root crontab.
                      Fetch, then a clean tree strictly behind origin takes a
                      FAST-FORWARD. A dirty tree or a non-fast-forward runs the
                      loop's --no-push integrate instead, but ONLY when
                      tick_claim_probe.py answers that this box's worker Body
                      holds no claim (g-375-96). When it answers that no loop
                      runs on this box (g-375-108), a tree strictly behind whose
                      only changes are modified agents/* files fast-forwards and
                      keeps those files' bytes; it commits and discards nothing.
                      Every other shape is LOGGED and left alone, as is a merge
                      in progress. Pushes the branch in ONE case (g-115-12523):
                      0 behind origin, nothing staged, the oldest unpushed
                      commit at least --max-age-min old, fewer than
                      ITERATION_PUSH_BULK_ALARM unpushed, and
                      `tick_claim_probe.py --pusher` answering that a loop whose
                      close pushes the shared branch runs here and no worker
                      Body does. That is the loop's own push path; a rejected
                      push is logged, never merged, and so is a branch that
                      path finds behind. Never publishes a worker
                      carrier ref (overrides --push-worker-ref). A caller
                      running this from cron must
                      first check that this help text lists the flag: an older
                      copy of this script only WARNS on an unknown arg and would
                      run a full merge+push. On exit, whatever the outcome, it
                      also reports the box (g-115-13807): `git merge-base HEAD
                      origin/main` pushed to refs/hosts/<hostname>, the evidence
                      the cutover lane uses for a host with no live Body. Fail-soft;
                      --dry-run reports nothing.
  --push-worker-ref   WORKER CARRIER (g-306-264). Fetch + integrate, then push HEAD
                      to refs/workers/<agent>/<sid> and STOP — never the shared
                      branch. Lets a worker Body's framework-file edits and local
                      commits reach the reducer, which they otherwise cannot: the
                      storage backend carries world/ and meta/ but not git, so
                      core/** and .claude/** edits made on a worker box reach
                      nothing at all. --no-push's rationale is avoiding contention
                      on the shared tree; a per-Body namespaced ref has exactly ONE
                      writer by construction, so that rationale does not reach it.
                      Agent/SID come from MIND_AGENT/MIND_SID or the flags below.
  --worker-ref-agent <a>  Override the agent segment of the ref (default MIND_AGENT).
  --worker-ref-sid <s>    Override the sid segment of the ref (default MIND_SID).
  --publish-assistant ASSISTANT SEAT (g-115-15868), run by the Stop hook assistant-carrier-hook.sh.
                      Where tick_claim_probe.py --pusher answers `noloop`, push HEAD to
                      refs/workers/<agent>/<sid> when main holds non-merge commits that no origin
                      remote-tracking ref has and no earlier call here published. No fetch, no merge,
                      HEAD not moved, the shared branch never pushed. A batch of
                      ITERATION_PUSH_BULK_ALARM or more is not pushed (guard-1145). Stdout carries
                      at most one line, once per HEAD: ASSISTANT-PUBLISH-HELD,
                      ASSISTANT-PUBLISH-FAILED, or ASSISTANT-PUBLISH-UNBOUND (g-378-19258: the agent is empty,
                      so the session has no binding and no ref can be named; nothing is pushed and the bulk hold
                      does not apply). Agent and sid come from the two flags above.
  --publish-worker    WORKER CLOSE BASELINE (g-115-16427), run by iteration-close.sh at every worker
                      close. The same publish as --publish-assistant with no probe and no bulk hold,
                      counting only non-merge commits that change a path outside agents/: the commits
                      worker-loop Phase 3.8 exists to carry, which that LLM step left behind on 3 of 3
                      measured. From any branch; a rebase left behind under an attached HEAD is
                      cleared with git rebase --quit first (g-378-19205). No fetch, no merge, HEAD not
                      moved, the shared branch never pushed. Stdout carries at most one line, once per
                      HEAD: WORKER-PUBLISH-FAILED (the push, or the count of what it would carry,
                      failed), or WORKER-PUBLISH-HELD naming the git state that
                      holds the commits (a merge, cherry-pick, revert, am or running rebase, or a
                      detached HEAD) and its repair.
  --dry-run           Compute + log every decision; do NOT fetch-merge or push.
  --strict            Exit 1 on a genuine push/merge failure (tests). Default: always 0.
  -h, --help          Show this help.
EOF
}

while [ $# -gt 0 ]; do
  # An option whose value was forgotten must not take the next one: `--min-commits --dry-run` pushed for real.
  # REFUSED like an unknown option, below. An EMPTY value stays accepted: --publish-assistant reports it.
  case "$1 ${2:-}" in
    "--repo --"*|"--branch --"*|"--min-commits --"*|"--max-age-min --"*|"--fetch-interval-min --"*|"--worker-ref-agent --"*|"--worker-ref-sid --"*)
      echo "[iteration-push] $1 needs a value, got the option '$2' — refusing: no fetch, merge or push was run." >&2; exit 2;;
  esac
  case "$1" in
    --repo)        REPO="${2:-}"; shift $(( $# >= 2 ? 2 : 1 ));;
    --branch)      BRANCH_OVERRIDE="${2:-}"; shift $(( $# >= 2 ? 2 : 1 ));;
    --min-commits) MIN_COMMITS="${2:-5}"; shift $(( $# >= 2 ? 2 : 1 ));;
    --max-age-min) MAX_AGE_MIN="${2:-20}"; shift $(( $# >= 2 ? 2 : 1 ));;
    --fetch-interval-min) FETCH_INTERVAL_MIN="${2:-10}"; shift $(( $# >= 2 ? 2 : 1 ));;
    --no-fetch)    NO_FETCH=1; shift;;
    --no-push)     NO_PUSH=1; shift;;
    --ff-only)     FF_ONLY=1; shift;;
    --push-worker-ref) PUSH_WORKER_REF=1; shift;;
    --publish-assistant) ASSISTANT_PUBLISH=1; shift;;
    --publish-worker) WORKER_PUBLISH=1; shift;;
    --worker-ref-agent) WORKER_REF_AGENT="${2:-}"; shift $(( $# >= 2 ? 2 : 1 ));;
    --worker-ref-sid)  WORKER_REF_SID="${2:-}"; shift $(( $# >= 2 ? 2 : 1 ));;
    --dry-run)     DRY_RUN=1; shift;;
    --strict)      STRICT=1; shift;;
    -h|--help)     usage; exit 0;;
    # REFUSE, never warn-and-continue (): the default action is fetch + merge + PUSH to the shared
    # branch, so one mistyped flag (a worker's --no-push, say) would silently publish. A usage error exits 2
    # BEFORE any fetch, merge or push; the fail-soft contract (always rc 0) covers run failures, not a bad call.
    *)             echo "[iteration-push] unknown option '$1' — refusing: no fetch, merge or push was run. Accepted: --repo --branch --min-commits --max-age-min --fetch-interval-min --no-fetch --no-push --ff-only --push-worker-ref --worker-ref-agent --worker-ref-sid --publish-assistant --dry-run --strict -h/--help" >&2; exit 2;;
  esac
done
# --ff-only starts out never pushing: the tree-lock gate below would otherwise publish a carrier
# ref for --push-worker-ref, and NO_PUSH routes the self-held branch to its skip. The one push the
# tick may later hand to the push path at the bottom is the age-floor push (_ip_tick_push_ok,
# ), which clears NO_PUSH itself; a worker carrier ref is never published from here.
if [ "$FF_ONLY" = 1 ]; then NO_PUSH=1; PUSH_WORKER_REF=0; fi

# log(): stderr for the live transcript AND a fail-open persisted copy at
# $GITDIR/iteration-push.log (). The 2026-08-01 wedge was
# diagnosable only by external reflog forensics because every defer line
# lived solely in the loop transcript (the iteration-close call site
# deliberately does NOT redirect stderr — the loop LLM must see these live).
# The copy lives INSIDE .git/ on purpose: a plain repo file would be
# untracked on any deployment whose .gitignore lacks the rule, and an
# untracked non-agents/* path is exactly what makes the self-heal defer —
# the log would cause the wedge it exists to document.
log() {
  echo "[iteration-push] $*" >&2
  local _lf="${ITERATION_PUSH_LOG_FILE:-}" _ts
  if [ -z "$_lf" ] && [ -n "${GITDIR:-}" ]; then _lf="$GITDIR/iteration-push.log"; fi
  if [ -n "$_lf" ]; then
    # printf's own clock where bash has one (4.2+): $(date) is a fork per line, and one untrack of 30,000
    # paths writes 60,000 lines ().
    if [ "${BASH_VERSINFO[0]}" -gt 4 ] || { [ "${BASH_VERSINFO[0]}" -eq 4 ] && [ "${BASH_VERSINFO[1]}" -ge 2 ]; }; then
      printf -v _ts '%(%Y-%m-%dT%H:%M:%S)T' -1
    else
      _ts="$(date +%Y-%m-%dT%H:%M:%S)"
    fi
    printf '%s %s\n' "$_ts" "$*" >>"$_lf" 2>/dev/null || true
  fi
}
# soft_exit <code>: honor <code> only under --strict; otherwise always 0.
soft_exit() { if [ "$STRICT" = 1 ]; then exit "${1:-0}"; fi; exit 0; }

# Resolve repo root: explicit --repo/env > PROJECT_ROOT (from _paths.sh) > fallback.
if [ -z "$REPO" ]; then
  if [ -f "$SCRIPT_DIR/_paths.sh" ]; then
    # shellcheck disable=SC1091
    source "$SCRIPT_DIR/_paths.sh" 2>/dev/null || true
    REPO="${PROJECT_ROOT:-}"
  fi
fi
[ -z "$REPO" ] && REPO="$(cd "$SCRIPT_DIR/../.." && pwd)"

# One spelling that native git and python both read (). A caller that
# sourced _platform.sh exports MSYS_NO_PATHCONV=1 (iteration-close.sh does), so a
# /c/... path reaches git.exe and python.exe as-is: a /c/... REPO (the no --repo
# call takes _paths.sh's PROJECT_ROOT in that form) read as "not a git repo" and
# nothing was pushed, and every python3 "$SCRIPT_DIR/x.py" failed "can't open
# file", so its check never ran. Converted here, below the source above, because
# _paths.sh re-sets SCRIPT_DIR (rb-10320). A failed conversion keeps the old
# value, never an empty one: `git -C ""` would act on whatever the cwd is.
if command -v cygpath >/dev/null 2>&1; then
  SCRIPT_DIR="$(cygpath -m "$SCRIPT_DIR" || printf '%s' "$SCRIPT_DIR")"
  REPO="$(cygpath -m "$REPO" || printf '%s' "$REPO")"
fi

# Must be a git repo.
if ! git -C "$REPO" rev-parse --git-dir >/dev/null 2>&1; then
  log "not a git repo: $REPO — skip"; soft_exit 0
fi

# Skip if a git operation is mid-flight (index.lock). guard-853: never remove a
# lock that may be live. A lock that _git_index_lock.py proves stale (old, no git
# process, unchanged across two reads) is cleared and the run goes on: left in
# place it stops this box pulling and pushing until someone commits ().
GITDIR="$(git -C "$REPO" rev-parse --git-dir 2>/dev/null || echo "")"
case "$GITDIR" in
  /*|[A-Za-z]:*) ;;              # already absolute (POSIX or Windows drive)
  *) GITDIR="$REPO/$GITDIR";;    # relative -> anchor to repo
esac
if [ "$ASSISTANT_PUBLISH" != 1 ] && [ "$WORKER_PUBLISH" != 1 ] && [ -n "$GITDIR" ] && [ -f "$GITDIR/index.lock" ]; then  # a carrier push needs no index
  _il_verb=clear; [ "$DRY_RUN" = 1 ] && _il_verb=check
  if _il_out="$(python3 "$SCRIPT_DIR/_git_index_lock.py" "$_il_verb" --repo "$REPO" --git-dir "$GITDIR" 2>&1)" && [ "$_il_verb" = clear ]; then
    log "WARN: removed a verifiably stale index.lock ($GITDIR/index.lock) — $_il_out"
  else
    log "index.lock held ($GITDIR/index.lock) — not cleared; skip, retry next iteration [$_il_out]"
    soft_exit 0
  fi
fi

# : the store-regression scan's base (_ip_store_regression_check, below). Seeded on
# the FIRST non-dry-run call on this clone, here, before any path can merge, so a cron tick's
# fast-forward, a skipped scan or a crashed one leaves the range it integrated to the next
# call's `watermark..HEAD` scan instead of losing it. Only a completed scan moves it after that.
_IP_SR_WATERMARK="$GITDIR/iteration-push-store-regression-watermark"
if [ "$DRY_RUN" != 1 ] && [ -n "$GITDIR" ] && [ ! -f "$_IP_SR_WATERMARK" ]; then
  _sr_seed="$(git -C "$REPO" rev-parse HEAD 2>/dev/null || true)"
  [ -n "$_sr_seed" ] && { printf '%s\n' "$_sr_seed" >"$_IP_SR_WATERMARK"; } 2>/dev/null
fi
# : the base of _ip_experience_reconcile (below). Not seeded here: experience-reconcile.py
# seeds it itself on its first completed call, at the HEAD that call sees, and says so in the log.
_IP_ER_WATERMARK="$GITDIR/iteration-push-experience-reconcile-watermark"

# --- Carrier heal (, ) ----------------------------------
# A carrier push refused as not a fast-forward is healed ONCE when origin's tip is this clone's own
# work: a commit a local branch holds that HEAD never merged. Measured 2026-12-16 on one fleet Body:
# it pushed a second worktree's branch to its own carrier, and every publish from its main checkout
# was refused after that until a hand merge. The tip is already on the carrier, so merging it into
# HEAD publishes nothing new; the carrier can fast-forward again.
# The tip can also be this clone's own earlier HEAD (in HEAD's reflog) that the session rewrote after
# publishing it: a pull --rebase or a reset. Measured 2026-12-17 on another fleet Body, whose rebased
# commits were already on main and whose stale tip differed from HEAD in one older store row. That
# tip is folded with merge -s ours (recorded as merged, HEAD's tree kept) only when every path a merge
# would change or leave conflicted is a store path, since a real merge would put the older rows back.
# A tip that differs anywhere else is refused: worker-own-merge.sh start merges it for real.
# A fold must not lose a row only that tip carried (research finding 2026-12-17): a reset that drops
# a published store commit leaves its row on no version of the file on HEAD's side, so merge -s ours
# would record it as merged and it could never be recovered. Each such line of a .jsonl store file is
# added back after HEAD's copy, in the fold's own commit; a row HEAD held and then dropped or rewrote
# stays dropped. Such lines in any other store file refuse the fold, which leaves the tip recoverable.
# Only a --push-worker-ref run heals, since it merges into HEAD anyway (fetch+integrate). A seat
# publish (a close never moves HEAD) and the publish-only degrade under a held tree lock never do;
# they name the branch and the remedy instead. Refused, each with its reason logged and nothing
# moved: a tip this clone lacks, or one no local branch holds and HEAD never was (another writer),
# a git operation in progress, a merge of a local branch's tip that conflicts or changes a store path
# (agents/, .mind-data/), and a rewritten tip that differs outside them. A merge git itself refuses
# (a staged change, a commit-msg hook) is logged in git's words and aborted.
_ip_heal_own_carrier() {  # $1 = git's words from the refused push; 0 = merged into HEAD, push again
  local _tip _own _was _rl _br _op _mt _mrc _ch _ns _msg _done _out _base _head _p _td _n _nrow _kept _err
  local -a _how
  case "$1" in *"(fetch first)"*|*"(non-fast-forward)"*) ;; *) return 1;; esac
  _tip="$($IP_TMO git -C "$REPO" ls-remote origin "$WREF" 2>/dev/null | awk 'NR==1{print $1}')"
  if [ -z "$_tip" ] || ! git -C "$REPO" cat-file -e "${_tip}^{commit}" 2>/dev/null; then
    log "--push-worker-ref: heal skipped: origin's tip (${_tip:0:12}) is not a commit of this clone"; return 1
  fi
  _own="$(git -C "$REPO" for-each-ref --contains "$_tip" --format='%(refname:short)' refs/heads/ 2>/dev/null | head -1)"
  _was=""
  if [ -z "$_own" ]; then
    # This clone's own earlier HEAD, which a rebase or a reset has rewritten since ().
    # Captured, then matched: under pipefail a grep -q that exits early can read a match as a miss.
    _rl="$(git -C "$REPO" reflog show --format=%H HEAD 2>/dev/null)"
    case $'\n'"$_rl"$'\n' in
      *$'\n'"$_tip"$'\n'*) _was=1;;
      *) log "--push-worker-ref: heal skipped: no local branch holds ${_tip:0:12} and HEAD was never there, so it is not this clone's own work"; return 1;;
    esac
  fi
  _br="$(git -C "$REPO" symbolic-ref -q --short HEAD 2>/dev/null)" || _br=HEAD
  if [ "$ASSISTANT_PUBLISH" = 1 ] || [ "$WORKER_PUBLISH" = 1 ] || [ "${_IP_WREF_NO_HEAL:-0}" = 1 ]; then
    if [ -n "$_was" ]; then
      log "--push-worker-ref: heal not attempted: origin's tip ${_tip:0:12} is this clone's own earlier HEAD, which $_br has rewritten since (a rebase or a reset), and this run never moves HEAD (a seat publish, or publish-only under a held tree lock). A worker's next --push-worker-ref folds it in when it differs from $_br only in store paths; otherwise run worker-own-merge.sh start"
    else
      log "--push-worker-ref: heal not attempted: origin's tip ${_tip:0:12} is local branch $_own, which $_br never merged, and this run never moves HEAD (a seat publish, or publish-only under a held tree lock). To land it: merge $_own into $_br and publish again (a worker's next --push-worker-ref does both)"
    fi
    return 1
  fi
  for _op in MERGE_HEAD CHERRY_PICK_HEAD REVERT_HEAD rebase-merge rebase-apply; do
    if [ -e "$GITDIR/$_op" ]; then log "--push-worker-ref: heal skipped: a git operation is in progress ($_op)"; return 1; fi
  done
  _mt="$(git -C "$REPO" merge-tree --write-tree HEAD "$_tip" 2>/dev/null)"; _mrc=$?
  if [ -n "$_was" ]; then
    # A fold keeps HEAD's tree whole, so a conflict does not matter here; where the trees differ does.
    if [ "$_mrc" != 0 ] && [ "$_mrc" != 1 ]; then
      log "--push-worker-ref: heal skipped: git merge-tree could not compute the merge (rc=$_mrc)"; return 1
    fi
    _ch="$(git -C "$REPO" diff --no-renames --name-only HEAD "${_mt%%$'\n'*}" 2>/dev/null)" \
      || { log "--push-worker-ref: heal skipped: could not list what the merge changes"; return 1; }
    _ns="$(printf '%s\n' "$_ch" | awk 'NF && $0 !~ /^(agents|\.mind-data)\// { n++; if (n == 1) f = $0 } END { if (n) print n " path(s), such as " f }')"
    if [ -n "$_ns" ]; then
      log "--push-worker-ref: heal skipped: origin's tip ${_tip:0:12} is this clone's own earlier HEAD, rewritten since, and merging it would still change $_ns, outside the store paths. That is work $_br lacks: worker-own-merge.sh start merges it for real"
      return 1
    fi
    # Lines the tip carries that no version of the file on HEAD's side ever held: base's copy plus
    # every line a commit in base..HEAD added (merges against each parent). Bare SHAs before the ':'
    # (guard-3456); temp files are read by bash and awk only, never handed to git.
    _base="$(git -C "$REPO" merge-base HEAD "$_tip" 2>/dev/null | head -1)"
    _head="$(git -C "$REPO" rev-parse -q --verify HEAD 2>/dev/null)"
    if [ -z "$_base" ] || [ -z "$_head" ]; then
      log "--push-worker-ref: heal skipped: could not find where $_br and ${_tip:0:12} part"; return 1
    fi
    _td="$(mktemp -d 2>/dev/null)" || { log "--push-worker-ref: heal skipped: no temp dir to compare store rows in"; return 1; }
    _n=0; _nrow=0; _kept=""
    while IFS= read -r _p; do
      git -C "$REPO" cat-file -e "$_tip:$_p" 2>/dev/null || continue   # the tip deleted it: nothing only it carries
      { git -C "$REPO" show "$_base:$_p" 2>/dev/null
        git -C "$REPO" log --full-history -m --no-renames --no-ext-diff --format= -p \
          "$_base..$_head" -- "$_p" 2>/dev/null \
          | awk '/^\+\+\+ (b\/|\/dev\/null)/ { next } /^\+/ { print substr($0, 2) }'
      } >"$_td/seen"
      git -C "$REPO" show "$_tip:$_p" >"$_td/tip" 2>/dev/null \
        || { rm -rf "$_td"; log "--push-worker-ref: heal skipped: could not read $_p at ${_tip:0:12}"; return 1; }
      awk 'NR == FNR { s[$0] = 1; next } $0 != "" && !($0 in s) && !($0 in d) { d[$0] = 1; print }' \
        "$_td/seen" "$_td/tip" >"$_td/lost.$_n"
      [ -s "$_td/lost.$_n" ] || continue
      case "$_p" in
        *.jsonl) ;;
        *) rm -rf "$_td"
           log "--push-worker-ref: heal skipped: origin's tip ${_tip:0:12} is this clone's own earlier HEAD, rewritten since, and it carries lines no version of $_p on $_br's side ever held. Folding it would lose them, and only .jsonl rows are added back one by one: worker-own-merge.sh start merges it for real"
           return 1;;
      esac
      if ! git -C "$REPO" diff --quiet HEAD -- "$_p" 2>/dev/null; then
        rm -rf "$_td"; log "--push-worker-ref: heal skipped: $_p has uncommitted changes, and the fold would add rows to it"; return 1
      fi
      printf '%s\n' "$_p" >"$_td/path.$_n"
      _nrow=$((_nrow + $(awk 'END { print NR }' "$_td/lost.$_n")))
      _kept="${_kept:+$_kept, }$_p"
      _n=$((_n + 1))
    done < <(git -C "$REPO" diff --no-renames --name-only HEAD "$_tip" 2>/dev/null | awk '/^(agents|\.mind-data)\//')
    if [ "$_n" = 0 ]; then
      rm -rf "$_td"
      _how=(-s ours)
      _msg="Fold this session's pre-rewrite carrier tip ${_tip:0:12} into $_br (store paths only; $_br's copies kept)"
      _done="folded origin's $WREF tip ${_tip:0:12} (this clone's own earlier HEAD, rewritten since) into $_br with merge -s ours (its tree unchanged)"
    else
      _msg="Fold this session's pre-rewrite carrier tip ${_tip:0:12} into $_br ($_br's store copies kept, plus $_nrow row(s) only that tip carried: $_kept)"
      _done="folded origin's $WREF tip ${_tip:0:12} (this clone's own earlier HEAD, rewritten since) into $_br, keeping its tree and adding back $_nrow store row(s) only that tip carried: $_kept"
      if ! _out="$(git -C "$REPO" merge -s ours --no-ff --no-commit "$_tip" 2>&1)"; then
        rm -rf "$_td"
        log "--push-worker-ref: heal failed: git merge said: $(printf '%s\n' "$_out" | awk 'NF' | head -3 | tr -s ' \n' ' ')"
        [ -e "$GITDIR/MERGE_HEAD" ] && { git -C "$REPO" merge --abort >/dev/null 2>&1 \
          || log "--push-worker-ref: heal: git merge --abort FAILED: a merge is still open in $REPO"; }
        return 1
      fi
      _err=""
      while [ "$_n" -gt 0 ]; do
        _n=$((_n - 1)); IFS= read -r _p <"$_td/path.$_n"
        { git -C "$REPO" show "$_head:$_p" 2>/dev/null >"$_td/new" || : >"$_td/new"
          [ -s "$_td/new" ] && [ -n "$(tail -c 1 "$_td/new")" ] && printf '\n' >>"$_td/new"
          cat "$_td/lost.$_n" >>"$_td/new"
          mkdir -p "$(dirname "$REPO/$_p")" && cat "$_td/new" >"$REPO/$_p" && git -C "$REPO" add -- "$_p"
        } >/dev/null 2>&1 || { _err="could not add the rows back to $_p"; break; }
      done
      rm -rf "$_td"
      if [ -z "$_err" ] && ! _out="$(git -C "$REPO" commit -q --no-edit -m "$_msg" 2>&1)"; then
        _err="git commit said: ${_out:-nothing}"
      fi
      if [ -n "$_err" ]; then
        log "--push-worker-ref: heal failed: $(printf '%s\n' "$_err" | awk 'NF' | head -3 | tr -s ' \n' ' ')"
        git -C "$REPO" merge --abort >/dev/null 2>&1 \
          || log "--push-worker-ref: heal: git merge --abort FAILED: a merge is still open in $REPO"
        return 1
      fi
      log "--push-worker-ref: heal: $_done as $(git -C "$REPO" rev-parse --short HEAD 2>/dev/null); pushing again"
      return 0
    fi
  else
    if [ "$_mrc" = 1 ]; then
      log "--push-worker-ref: heal skipped: merging ${_tip:0:12} (local branch $_own) into $_br conflicts"; return 1
    elif [ "$_mrc" != 0 ]; then
      log "--push-worker-ref: heal skipped: git merge-tree could not compute the merge (rc=$_mrc)"; return 1
    fi
    # --no-renames: a store file renamed out of agents/ must still read as a store path the merge changes.
    _ch="$(git -C "$REPO" diff --no-renames --name-only HEAD "${_mt%%$'\n'*}" 2>/dev/null)" \
      || { log "--push-worker-ref: heal skipped: could not list what the merge changes"; return 1; }
    case $'\n'"$_ch" in
      *$'\n'agents/*|*$'\n'.mind-data/*)
        log "--push-worker-ref: heal skipped: the merge would change a store path under agents/ or .mind-data/"; return 1;;
    esac
    _how=(--no-ff)
    _msg="Merge this session's carrier tip ${_tip:0:12} (local branch $_own) into $_br"
    _done="merged origin's $WREF tip ${_tip:0:12} (local branch $_own) into $_br"
  fi
  if ! _out="$(git -C "$REPO" merge "${_how[@]}" --no-edit -m "$_msg" "$_tip" 2>&1)"; then
    log "--push-worker-ref: heal failed: git merge said: $(printf '%s\n' "$_out" | awk 'NF' | head -3 | tr -s ' \n' ' ')"
    if [ -e "$GITDIR/MERGE_HEAD" ]; then
      git -C "$REPO" merge --abort >/dev/null 2>&1 \
        || log "--push-worker-ref: heal: git merge --abort FAILED: a merge is still open in $REPO"
    fi
    return 1
  fi
  log "--push-worker-ref: heal: $_done as $(git -C "$REPO" rev-parse --short HEAD 2>/dev/null); pushing again"
  return 0
}

# NOTE ON PLACEMENT (): this helper is defined ABOVE the tree-lock gate rather
# than beside its other call site, because the gate itself now calls it. PURE RELOCATION —
# the body below is byte-identical to where it previously lived, and every variable it
# reads ($REPO, $DRY_RUN, $IP_TMO, $WORKER_REF_AGENT/$WORKER_REF_SID) is set by line 210,
# well above both this point and the gate.
# A pre-push refusal explains itself above git's own last line ("failed to push some refs"), and that last
# line is all the push failures below log. Shown whole, so nobody reads it as a network fault ().
_ip_log_hook_refusal() {
  local _line
  while IFS= read -r _line; do
    [ -n "$_line" ] && log "  $_line"
  done < <(printf '%s\n' "$1" | awk '/^\[(wip-commit-gate|pre-push)\]/{p=1} /^error: failed to push/{p=0} p')
  return 0
}

# --- Worker carrier push () ----------------------------------------
# The carrier push is INDEPENDENT of shared-tree integration. refs/workers/<agent>/<sid>
# has exactly ONE writer by construction and touches no shared branch, so whether
# `merge $UPSTREAM` succeeded, conflicted, or deferred says nothing about whether this
# Body's HEAD should reach the reducer. The ref carries HEAD; integrating origin/main is
# orthogonal to that.
#
# Before this helper existed the push lived ONLY in the block at the integrate/push seam
# below, and every deferral path soft_exit'd past it. Measured 2026-08-16 (alpha worker
# Body): a 1-line diff in agents/zeta/aspirations.jsonl — a partner store file this
# Body never touched, left dirty as ordinary own-cloud read-through-cache background state
# — deferred the merge, so the commit never reached the reducer while the script exited 0.
# On an own-cloud fleet box that condition is routine, not rare, and the worker neither
# controls it nor has reason to notice it.
#
# Returns 0 when pushed / dry-run / not requested; 1 on unresolved identity or push failure.
_ip_push_worker_ref() {
  local _ip_wref_head _ip_pull_own _ip_pull_this _ip_wref_err _ip_wref_prc _ip_wref_why _ip_wref_tip
  [ "$PUSH_WORKER_REF" = 1 ] || return 0
  # Idempotence guard: the deferral seam and the seam block below are mutually
  # exclusive today, but a future seam must not be able to double-push.
  [ "${_IP_WREF_DONE:-0}" = 1 ] && return "${_IP_WREF_RC:-0}"
  _IP_WREF_DONE=1
  if [ -z "$WORKER_REF_AGENT" ] || [ -z "$WORKER_REF_SID" ]; then
    log "--push-worker-ref: REFUSED — agent/sid unresolved (MIND_AGENT='$WORKER_REF_AGENT', MIND_SID='$WORKER_REF_SID')."
    log "  A ref missing either segment would collide across bodies, which is the one property this carrier exists to guarantee."
    _IP_WREF_RC=1; return 1
  fi
  WREF="refs/workers/${WORKER_REF_AGENT}/${WORKER_REF_SID}"
  if [ "$DRY_RUN" = 1 ]; then
    log "--push-worker-ref (dry-run): would push HEAD -> $WREF"
    _IP_WREF_RC=0; return 0
  fi
  # No --force. The ref only ever advances for a given body (HEAD moves forward
  # through commits and merges), so a non-fast-forward here means an assumption
  # broke — single-writer, or a reset — and it should be LOUD rather than
  # silently overwritten. The sha is resolved once, so the marker below names the commit pushed.
  _ip_wref_head="$(git -C "$REPO" rev-parse --verify -q HEAD 2>/dev/null)" || _ip_wref_head=""
  # The push is unconditional on purpose (): a HEAD whose commits off origin all sit under
  # agents/ still carries health-ledger lines and experience notes that neither origin/main nor the
  # stores hold, and this ref is their only route off the box. Measured 2026-12-10; pinned by
  # core/scripts/tests/test_iteration_push_worker_ref_agents_only_head.py.
  # git's own words are kept for the failure lines below (): discarded, a carrier another
  # writer had advanced logged only "push FAILED" at every tick, for 27 hours, on one fleet box.
  _ip_wref_err="$($IP_TMO git -C "$REPO" push origin "${_ip_wref_head:-HEAD}:$WREF" 2>&1 >/dev/null)" \
    && _ip_wref_prc=0 || _ip_wref_prc=$?
  # Refused because origin's tip is this clone's own unmerged side branch, or its own pre-rewrite HEAD:
  # merge or fold it once, push again.
  if [ "$_ip_wref_prc" != 0 ] && _ip_heal_own_carrier "$_ip_wref_err"; then
    _ip_wref_head="$(git -C "$REPO" rev-parse --verify -q HEAD 2>/dev/null)" || _ip_wref_head=""
    _ip_wref_err="$($IP_TMO git -C "$REPO" push origin "${_ip_wref_head:-HEAD}:$WREF" 2>&1 >/dev/null)" \
      && _ip_wref_prc=0 || _ip_wref_prc=$?
  fi
  if [ "$_ip_wref_prc" = 0 ]; then
    # Delivered means the store the reducer reads, not whatever origin is (_ip_origin_is_primary).
    _ip_origin_is_primary || { _IP_WREF_RC=1; return 1; }
    log "--push-worker-ref: pushed HEAD ($(git -C "$REPO" rev-parse --short "${_ip_wref_head:-HEAD}" 2>/dev/null)) -> REMOTE $WREF"
    log "  verify with 'git ls-remote origin $WREF', NOT 'git rev-parse $WREF'. This push writes the REMOTE ref only."
    log "  A local refs/workers/... ref exists only because some consumer fetched '+refs/workers/*:refs/workers/*'"
    log "  earlier; it does NOT advance on this push, so rev-parse returns a PLAUSIBLE STALE sha from a previous"
    log "  unit and the natural verification reports a false NO (g-306-313, guard-1250)."
    # What --publish-worker reads (): the HEAD now on THIS session's carrier ref, whichever
    # path pushed it, so a close neither pushes it twice nor re-creates a ref the reducer has drained.
    [ -n "$_ip_wref_head" ] && [ -n "$GITDIR" ] && \
      { printf '%s %s\n' "$_ip_wref_head" "$WORKER_REF_SID" >"$GITDIR/iteration-push-worker-published"; } 2>/dev/null
    # DEPENDENCY-PULL PRODUCER, worker lane (). The carrier has just
    # LANDED, which is precisely the event the drain goal exists to consume — so
    # the pull is stamped HERE, as an invariant of the push transition
    # (guard-403), rather than as a second line in worker-loop's Phase 3.8.
    # Three reasons this beats the SKILL.md call the goal originally specified:
    # it fires on the real event instead of on an LLM remembering a step, it
    # costs zero bytes of the hot-path prose budget, and the detection lives in
    # exactly one place. pull-signal-set.sh is self-gating — it no-ops unless
    # this push carried non-merge framework content, and no-ops again if a live
    # signal is already stamped — so calling it unconditionally here is correct.
    # STRICTLY ADVISORY: rc swallowed. A carrier push must never fail because a
    # rank hint could not be written.
    if [ -x "$SCRIPT_DIR/pull-signal-set.sh" ]; then
      # Repo-identity gate (), the worker lane of worker-ref-consume.sh's (,
      # guard-5953): the producer measures ITS OWN repo, this script's ../.., never $REPO, so a push
      # from another tree (a test fixture) must not reach the shared field it writes. Measured
      # 2026-11-28: a full suite on a worker Body stamped the live consumer goal as its test agent.
      _ip_pull_own="$(cd "$SCRIPT_DIR/../.." 2>/dev/null && pwd -P || echo '')"
      _ip_pull_this="$(cd "$REPO" 2>/dev/null && pwd -P || echo '')"
      if [ -z "$_ip_pull_this" ] || [ "$_ip_pull_this" != "$_ip_pull_own" ]; then
        log "  pull: SKIP-foreign-repo (pushed from '${_ip_pull_this:-<unresolvable>}', not '$_ip_pull_own', the only repo the producer reads)"
      else
        # The write carries the carrier's own session id when this process has none (guard-7726): the
        # assistant seat's Stop hook runs without MIND_SID, and subagent-write-guard refused every
        # write from it as a researcher subagent (one fleet box, 2026-11-30 04:19:55 and 07:59:11). The sid is
        # checked non-empty above; it marks this one call, never the rest of the push.
        log "  pull: $(MIND_SID="${MIND_SID:-$WORKER_REF_SID}" bash "$SCRIPT_DIR/pull-signal-set.sh" --if-carrier-content 2>&1 | head -1)"
      fi
    fi
    _IP_WREF_RC=0; return 0
  fi
  log "--push-worker-ref: push FAILED for $WREF — this Body's framework edits and local commits have NOT reached the reducer"
  # The reason, with credentials stripped from any URL git quotes: its rejected-ref and error lines, else
  # its first line. rc 124 is the push timeout, which prints nothing of its own.
  _ip_wref_why="$(printf '%s\n' "$_ip_wref_err" | sed -E 's#://[^/@[:space:]]+@#://#g' \
    | grep -E '\[(remote )?rejected\]|^(error|fatal|remote):' | head -3 | tr -s ' \n' ' ')"
  [ -n "$_ip_wref_why" ] || \
    _ip_wref_why="$(printf '%s\n' "$_ip_wref_err" | sed -E 's#://[^/@[:space:]]+@#://#g' | awk 'NF' | head -1)"
  log "  rc=$_ip_wref_prc; git said: ${_ip_wref_why:-(nothing)}"
  _ip_log_hook_refusal "$_ip_wref_err"
  case "$_ip_wref_err" in
    *"(fetch first)"*|*"(non-fast-forward)"*)
      # Never force over it (the no-force note above). Read the numstat before the merge: a paired '1 1' on a
      # one-line-per-record store is guard-6539@ayoai-mind's alarm (a stale Body's line would revert queue state),
      # and that guard's set check, not the numstat, decides whether a record dies.
      _ip_wref_tip="$($IP_TMO git -C "$REPO" ls-remote origin "$WREF" 2>/dev/null | awk 'NR==1{print substr($1,1,12)}')"
      log "  origin's $WREF holds ${_ip_wref_tip:-<unread>}, which this HEAD does not contain: another writer pushed to it, or HEAD was reset or amended. Do not force over it."
      log "  To land both: git fetch origin $WREF; git log --oneline HEAD..FETCH_HEAD; git diff --numstat HEAD...FETCH_HEAD (a paired '1 1' on a one-line-per-record store is an alarm, not a verdict: settle it with guard-6539@ayoai-mind's set check); then 'bash core/scripts/worker-own-merge.sh start', which counts the append-only rows, folds that commit in and merges origin/main (g-378-18853). Never git-merge it by hand." ;;
  esac
  _IP_WREF_RC=1; return 1
}

# Is origin the store the reducer reads (owner-approved 2026-12-13)? A carrier push to any
# other store, a mirror, succeeds and is never consumed, so a successful push is no evidence
# of delivery: measured 2026-12-12, 26 goals closed completed on commits that never reached
# main. The expectation is this deployment's environment registry entry (git_primary_remote),
# read by git_primary_remote.py. It applies to this script's own repo only: a fixture clone
# the script is pointed at belongs to no deployment (the identity gate of the pull-signal
# producer above, ). Returns 1 only when origin is NOT a declared primary; an
# expectation that is absent or unreadable is logged and passes, as before.
# ITERATION_PUSH_PRIMARY_PROBE (tests) replaces the helper and skips the identity gate.
_ip_origin_is_primary() {
  local _own _this _py _out _rc
  if [ -z "${ITERATION_PUSH_PRIMARY_PROBE:-}" ]; then
    _own="$(cd "$SCRIPT_DIR/../.." 2>/dev/null && pwd -P || echo '')"
    _this="$(cd "$REPO" 2>/dev/null && pwd -P || echo '')"
    { [ -n "$_own" ] && [ "$_own" = "$_this" ]; } || return 0
  fi
  # shellcheck source=_python_launcher.sh
  source "$SCRIPT_DIR/_python_launcher.sh"
  rt_python_launcher_into _py || _py=python3
  _out="$($_py "${ITERATION_PUSH_PRIMARY_PROBE:-$SCRIPT_DIR/git_primary_remote.py}" --repo "$REPO" 2>&1)"; _rc=$?
  _out="${_out%%$'\n'*}"
  case "$_rc" in
    0) return 0;;
    1) log "--push-worker-ref: NOT DELIVERED for $WREF — ${_out}."
       log "  The push reached origin, which keeps an off-box copy, but the reducer never reads it, so"
       log "  this work cannot land from this box. Point origin's push URL (git remote set-url --push"
       log "  origin) at the primary that core/config/environments/<ENVIRONMENT_ID>.yaml declares (git_primary_remote) and push again."
       return 1;;
    *) log "--push-worker-ref: origin not checked against the primary (${_out:-no answer})"; return 0;;
  esac
}

# --- Host report for the cutover lane () --------------------------------
# store-cutover-check.py judges a host with no live Body by its newest Body carrier. An
# agentless box (a root cron runs this --ff-only tick, no agent is bound, nothing
# publishes a carrier) only ever has an old one, so the lane read it as an unproven host
# once that carrier's base passed the recency window or predated a seam. This tick is
# the one process that runs on every such box, so it reports the box itself: it pushes
# `git merge-base HEAD origin/main`, the same `main_base` a Body carrier publishes
# (heartbeat-tick.sh), to refs/hosts/<hostname>, and the lane reads that as the host's
# own evidence. Why a ref and not a carrier file, why that base, what it cannot see:
# core/config/rationale/host-level-cutover-evidence.md
#
# Run from an EXIT trap (--ff-only without --dry-run), so every outcome of the tick, a
# fast-forward, nothing to do, a logged refusal, reports the checkout as it IS. It reads
# refs and sends one ref update; it touches no working tree, index or branch, and it
# changes no exit code (a trap that does not `exit` leaves the pre-trap status). No
# --force: the rack repo also refuses a non-fast-forward move of any ref, so a checkout
# that went BACKWARD cannot lower its own report, and that is logged by name.
# ITERATION_PUSH_HOST_REF_NAME overrides `hostname` (tests; a box whose hostname is not
# the one its Body carriers publish).
_ip_publish_host_ref() {
  local _name _ref _base _out _rc
  _name="${ITERATION_PUSH_HOST_REF_NAME:-$(hostname 2>/dev/null)}"
  case "$_name" in
    ''|unknown|[!A-Za-z0-9]*|*[!A-Za-z0-9._-]*|*..*|*.|*.lock)
      log "host-ref: not reported — '${_name}' is not a usable host name (letters, digits, . _ - ; a letter or digit first)"
      return 0;;
  esac
  _ref="refs/hosts/${_name}"
  if ! git check-ref-format "$_ref" 2>/dev/null; then
    log "host-ref: not reported — '${_ref}' is not a valid ref name"
    return 0
  fi
  _base="$(git -C "$REPO" merge-base HEAD origin/main 2>/dev/null)" || _base=""
  if { [ "${#_base}" -ne 40 ] && [ "${#_base}" -ne 64 ]; } || [ -n "${_base//[0-9a-f]/}" ]; then
    log "host-ref: not reported — HEAD and origin/main share no merge-base here (no origin/main ref, or unrelated histories)"
    return 0
  fi
  _out="$(GIT_TERMINAL_PROMPT=0 $IP_TMO git -C "$REPO" push --porcelain origin "${_base}:${_ref}" 2>&1)"; _rc=$?
  if [ "$_rc" -eq 0 ]; then
    # --porcelain marks a ref that was already at this value with a leading '='; stay quiet then,
    # this runs every tick and the base moves only when origin/main does. A case, not a pipe into
    # grep -q: under pipefail an early-exiting grep can turn a match into a miss.
    case "$_out" in
      *$'\n='*|=*) ;;
      *) log "host-ref: ${_ref} -> $(git -C "$REPO" rev-parse --short "$_base" 2>/dev/null || echo '?') (this box's merge-base with origin/main; the cutover lane reads it as the host's own evidence)";;
    esac
    return 0
  fi
  case "$_out" in
    *"non-fast-forward"*)
      log "host-ref: ${_ref} NOT lowered to $(git -C "$REPO" rev-parse --short "$_base" 2>/dev/null || echo '?') — origin holds a newer report than this checkout's merge-base with origin/main, so this checkout is BEHIND its own last report. The lane keeps reading the newer value until this box catches up or an operator removes the ref: $(printf '%s' "$_out" | tail -n 1)";;
    *)
      log "host-ref: push of ${_ref} FAILED rc=${_rc} — the cutover lane keeps this host's last report (with none, its newest Body carrier): $(printf '%s' "$_out" | tail -n 1)";;
  esac
  return 0
}
if [ "$FF_ONLY" = 1 ] && [ "$DRY_RUN" != 1 ]; then trap _ip_publish_host_ref EXIT; fi

# --- Assistant-seat publish () ----------------------------------------
# A box where no loop and no worker Body runs has nothing that publishes its commits: the close and
# the out-of-loop tick push the shared branch only for a loop that runs here, and the carrier push is
# a worker step. The Stop hook assistant-carrier-hook.sh runs this mode when an assistant session's
# turn ends. It pushes HEAD to the session's carrier ref, which the reducer merges like any worker
# carrier. It never fetches, merges, moves HEAD or pushes the shared branch, so it works while the
# box is behind. Why this shape, and what it does not cover:
# core/config/rationale/assistant-carrier-publish.md
# Stdout carries at most one line, once per HEAD, for the hook to surface: ASSISTANT-PUBLISH-HELD
# (a bulk batch, guard-1145), ASSISTANT-PUBLISH-FAILED, or ASSISTANT-PUBLISH-UNBOUND (: no
# agent, so no carrier ref can be named; on a box with no loop that is a commit nothing will publish).
#
# --publish-worker () is the same publish for a worker Body, run by iteration-close.sh at
# every worker close. The close used to RECORD that worker-loop Phase 3.8 had pushed HEAD, and that
# step is one the model has to remember: measured 2026-11-28 on 11 worker Bodies over 7 days, 48
# carrier pushes against 275 closes, and all 3 of their own commits that changed a path outside
# agents/ on no remote ref, one of them the only copy of a closed goal's fix. So it publishes only
# for those commits (a worker's agents/ bookkeeping reaches the reducer through the stores), with no
# probe (the close itself says a worker runs here) and no bulk hold (Phase 3.8 pushes the same HEAD
# with none, and the reducer drains a carrier by review). Stdout: WORKER-PUBLISH-FAILED, once per HEAD,
# or WORKER-PUBLISH-HELD when a git state holds the commits (, in the function below).
_ip_say_once() {  # $1 = the state being reported, $2 = the stdout line, $3 = the seat
  local _f="$GITDIR/iteration-push-${3:-assistant}-said" _prev=""
  if [ -f "$_f" ]; then IFS= read -r _prev <"$_f" || true; fi
  [ "$_prev" = "$1" ] && return 0
  [ "$DRY_RUN" = 1 ] || { printf '%s\n' "$1" >"$_f"; } 2>/dev/null
  printf '%s\n' "$2"
}
_ip_seat_publish() {  # $1 = assistant | worker
  local _seat="$1" _br _op _wop="" _head _last="" _mark="$GITDIR/iteration-push-$1-published" _new _all _out _py _up
  local _key _lastc _state _fix _stash="" _from=""
  local -a _skip _tips=(HEAD)
  if [ "$_seat" = worker ]; then _up=WORKER; else _up=ASSISTANT; fi
  _br="$(git -C "$REPO" symbolic-ref -q --short HEAD 2>/dev/null)" || _br=""
  # A worker publishes from any branch, as its unit-end push does (); an assistant seat
  # publishes main only. A worker's git operation is judged below, once commits are known to be held.
  if [ "$_seat" = assistant ] && [ "$_br" != main ]; then
    log "${_seat}-publish: HEAD is not on main (${_br:-detached}) — nothing published"
    return 0
  fi
  for _op in MERGE_HEAD CHERRY_PICK_HEAD REVERT_HEAD rebase-merge rebase-apply; do
    if [ -e "$GITDIR/$_op" ]; then
      if [ "$_seat" = worker ]; then _wop="$_op"; break; fi
      log "${_seat}-publish: a git operation is in progress (${_op}) — nothing published"
      return 0
    fi
  done
  _head="$(git -C "$REPO" rev-parse --verify -q HEAD)" || return 0
  # The worker marker is "<sha> <sid>", written by _ip_push_worker_ref on ANY carrier push (Phase 3.8
  # included): a carrier ref is per session, so a new session publishes on its own ref.
  _key="$_head"; [ "$_seat" = worker ] && _key="$_head ${WORKER_REF_SID}"
  if [ -f "$_mark" ]; then IFS= read -r _last <"$_mark" || true; fi
  [ "$_last" = "$_key" ] && return 0   # this HEAD is already on this session's carrier ref
  # Unpublished = on no origin remote-tracking ref, less what an earlier call here published: a
  # carrier push moves no local ref, so without that second term every turn would count it again.
  _skip=(--not --remotes=origin)
  _lastc="${_last%% *}"
  if [ "$_seat" = worker ] && [ "${_last#* }" != "${WORKER_REF_SID}" ]; then _lastc=""; fi
  if [ -n "$_lastc" ] && git -C "$REPO" cat-file -e "${_lastc}^{commit}" 2>/dev/null; then _skip+=("$_lastc"); fi
  # A running rebase or a detached HEAD leaves the work where HEAD is not: on the branch the rebase
  # started from (its head-name), else on main. Count that branch too.
  if [ "$_seat" = worker ] && [ -z "$_br" ]; then
    case "$_wop" in rebase-*) _from="$(cat "$GITDIR/$_wop/head-name" 2>/dev/null)";; esac
    case "$_from" in refs/heads/?*) ;; *) _from=refs/heads/main;; esac
    if git -C "$REPO" rev-parse --verify -q "$_from" >/dev/null 2>&1; then _tips+=("$_from"); else _from=""; fi
  fi
  if [ "$_seat" = worker ]; then
    # --full-history: path limiting must not prune a side branch whose merge kept the first parent's tree.
    _new="$(git -C "$REPO" rev-list --count --no-merges --full-history "${_tips[@]}" "${_skip[@]}" -- . ':(exclude)agents' 2>/dev/null)" || _new=""
  else
    _new="$(git -C "$REPO" rev-list --count --no-merges HEAD "${_skip[@]}" 2>/dev/null)" || _new=""
  fi
  _all="$(git -C "$REPO" rev-list --count "${_tips[@]}" "${_skip[@]}" 2>/dev/null)" || _all=""
  case "$_new/$_all" in
    *[!0-9/]*|/*|*/)
      log "${_seat}-publish: could not count the unpublished commits — nothing published"
      [ "$_seat" = worker ] || return 0
      # A failed count is no answer, so the close must not read as landed (rb-100337, ).
      _ip_say_once "count-failed $_head" "WORKER-PUBLISH-FAILED n=unknown: the unpublished commits could not be counted (git rev-list failed)" worker
      return 1;;
  esac
  [ "$_new" -gt 0 ] || return 0   # at most merges of what origin already holds: nothing to deliver
  # A worker's commits held behind a git state (). Measured on two fleet Bodies on
  # 2026-12-17/18: one went on closing goals on main for seven hours above the .git/rebase-merge a
  # stopped `git pull --rebase` had left, and one committed its fix on a branch of its own. Each
  # close read as landed while this function returned with nothing published and nothing said, and
  # only a hand repair freed each Body. A branch now publishes as it stands. A rebase left behind
  # under an attached HEAD is not running (a replay detaches HEAD), so it is cleared with the repair
  # .claude/rules/git-pull-rebase.md rule 3 names, `git rebase --quit`: HEAD, the index and the
  # working tree stay as they are, and an autostash goes to the stash list. A `git am` session also
  # keeps HEAD attached, so its rebase-apply/applying is left alone. Anything else holds the
  # commits: one WORKER-PUBLISH-HELD line per HEAD, naming the state and its repair.
  if [ "$_seat" = worker ] && [ -n "$_br" ] && [ "${_wop#rebase-}" != "$_wop" ] \
     && [ ! -e "$GITDIR/rebase-apply/applying" ]; then
    [ -e "$GITDIR/$_wop/autostash" ] && _stash="; its autostash is now on the stash list"
    if [ "$DRY_RUN" = 1 ]; then
      log "worker-publish (dry-run): would clear the rebase left behind under $_br ($_wop) with git rebase --quit"
      _wop=""
    elif _out="$(git -C "$REPO" rebase --quit 2>&1)"; then
      log "worker-publish: cleared the rebase left behind under $_br ($_wop) with git rebase --quit: HEAD, the index and the working tree unchanged${_stash}"
      _wop=""
    else
      log "worker-publish: git rebase --quit failed: $(printf '%s\n' "$_out" | awk 'NF' | head -2 | tr -s ' \n' ' ')"
    fi
  fi
  if [ "$_seat" = worker ] && { [ -n "$_wop" ] || [ -z "$_br" ]; }; then
    case "$_wop" in
      MERGE_HEAD)       _state=merge;       _fix="finish it (git commit --no-edit) or drop it (git merge --abort)";;
      CHERRY_PICK_HEAD) _state=cherry-pick; _fix="git cherry-pick --continue, or git cherry-pick --abort";;
      REVERT_HEAD)      _state=revert;      _fix="git revert --continue, or git revert --abort";;
      rebase-*)
        if [ -e "$GITDIR/rebase-apply/applying" ]; then
          _state=am; _fix="git am --continue, or git am --quit"
        else
          _state=rebase; _fix="bash core/scripts/worker-own-merge.sh start, which clears the rebase and keeps HEAD (.claude/rules/git-pull-rebase.md rule 3)${_from:+, then git switch -f ${_from#refs/heads/}, which still holds the commits the rebase started from}"
        fi;;
      *)
        _state=detached; _fix="git switch -c <name> (HEAD, the index and the working tree stay as they are)"
        if [ -n "$_from" ] && [ "$(git -C "$REPO" rev-list --count --no-merges --full-history HEAD "${_skip[@]}" -- . ':(exclude)agents' 2>/dev/null)" = 0 ]; then
          _fix="git switch ${_from#refs/heads/}, which holds the commits HEAD is detached away from"
        fi;;
    esac
    if [ -n "$_wop" ]; then
      log "worker-publish: a git operation is in progress (${_wop}) — HELD: ${_new} unpublished commit(s) changing a path outside agents/; repair: ${_fix}"
    else
      log "worker-publish: HEAD is detached — HELD: ${_new} unpublished commit(s) changing a path outside agents/; repair: ${_fix}"
    fi
    _ip_say_once "held $_state $_head" "WORKER-PUBLISH-HELD n=${_new} state=${_state} repair=${_fix}" worker
    return 1
  fi
  if [ "$_seat" = assistant ]; then
    if [ -n "$WORKER_REF_AGENT" ] && [ "$_all" -ge "$BULK_ALARM" ]; then
      # Before holding, take out what another seat already published: --remotes=origin cannot see
      # refs/workers/*, so a box whose main holds a worker Body's carrier commits counted every one
      # of them as unpublished and held each turn (guard-3423's false count, seat side). Asked only
      # at the limit, so a turn under it costs no network call; a failed read leaves the count as is.
      local _c
      while read -r _c _; do
        git -C "$REPO" cat-file -e "${_c}^{commit}" 2>/dev/null && _skip+=("$_c")
      done < <($IP_TMO git -C "$REPO" ls-remote origin 'refs/workers/*' 2>/dev/null)
      _c="$(git -C "$REPO" rev-list --count --no-merges HEAD "${_skip[@]}" 2>/dev/null)" && _new="$_c"
      _c="$(git -C "$REPO" rev-list --count HEAD "${_skip[@]}" 2>/dev/null)" && _all="$_c"
      [ "$_new" -gt 0 ] || return 0
    fi
    # With no agent (an unbound session, ) nothing can be pushed, so a bulk hold that says
    # "review, then push" has nothing to hold; the UNBOUND line below says it, once the probe agrees.
    if [ -n "$WORKER_REF_AGENT" ] && [ "$_all" -ge "$BULK_ALARM" ]; then
      log "assistant-publish: HELD — ${_all} unpublished commit(s) >= ${BULK_ALARM}; a bulk publish is never silent (guard-1145)"
      _ip_say_once "held $_head" "ASSISTANT-PUBLISH-HELD n=${_all} limit=${BULK_ALARM}"
      return 0
    fi
    if [ -n "${ITERATION_PUSH_CLAIM_PROBE:-}" ]; then
      _out="$(bash "$ITERATION_PUSH_CLAIM_PROBE" --repo "$REPO" --pusher)"
    else
      # shellcheck source=_python_launcher.sh
      source "$SCRIPT_DIR/_python_launcher.sh"   # --repo skips _paths.sh, whose python3 shim a Windows box needs
      rt_python_launcher_into _py || _py=python3
      _out="$($_py "$SCRIPT_DIR/tick_claim_probe.py" --repo "$REPO" --pusher)"
    fi
    _out="${_out%%$'\n'*}"
    if [ "${_out%% *}" != noloop ]; then
      log "assistant-publish: ${_new} unpublished commit(s), but the probe does not read this as a box with no loop (${_out:-no answer}) — nothing published"
      return 0
    fi
    if [ -z "$WORKER_REF_AGENT" ]; then
      log "assistant-publish: ${_new} unpublished commit(s) on a box with no loop, and no agent to name the carrier ref (the session has no binding) — nothing published"
      _ip_say_once "unbound $_head" "ASSISTANT-PUBLISH-UNBOUND n=${_new}"
      return 1
    fi
  fi
  # A credential or passphrase prompt would hang the turn end until the hook's timeout: fail at once.
  export GIT_TERMINAL_PROMPT=0 GCM_INTERACTIVE=never
  case "${GIT_SSH_COMMAND:-}" in "ssh -o ServerAliveInterval="*) export GIT_SSH_COMMAND="$GIT_SSH_COMMAND -o BatchMode=yes";; esac
  if [ "$_seat" = worker ]; then
    [ "$_br" = main ] && _br=""
    log "worker-publish: ${_new} unpublished commit(s) changing a path outside agents/ (${_all} unpublished in all) — publishing on the carrier ref${_br:+ from branch $_br}"
  else
    log "assistant-publish: ${_new} unpublished commit(s) (${_all} with merges) on a box with no loop — publishing on the carrier ref"
  fi
  PUSH_WORKER_REF=1
  if _ip_push_worker_ref; then
    # The worker seat's marker was written by the push itself, with the session id.
    [ "$_seat" = worker ] || [ "$DRY_RUN" = 1 ] || { printf '%s\n' "$_head" >"$_mark"; } 2>/dev/null
    return 0
  fi
  _ip_say_once "failed $_head" "${_up}-PUBLISH-FAILED n=${_new}" "$_seat"
  return 1
}
if [ "$ASSISTANT_PUBLISH" = 1 ]; then _ip_seat_publish assistant; soft_exit $?; fi
if [ "$WORKER_PUBLISH" = 1 ]; then _ip_seat_publish worker; soft_exit $?; fi

# Skip if a CO-RESIDENT BODY holds the working tree (). Sibling of the
# index.lock skip above and deliberately placed beside it: same semantics ("some
# other process is mid-operation on this tree; come back next cycle"), different
# duration. index.lock covers the INSTANT of one git command; this covers the
# WINDOW a Body needs — the ~32 minutes of a suite run, or a unit spent between
# an edit and its commit. Both measured collisions on 2026-08-21 happened with
# index.lock free, through entirely legal git operations.
#
# ONE CHOKEPOINT, NOT ONE PER MERGE. This script has THREE `git merge` sites
# (the self-heal retry, the integrate, and the push-race recovery) plus a
# pathspec-limited self-heal COMMIT. Gating the integrate alone would have left
# the recovery merge — reached precisely when the push was rejected, i.e. when
# contention is highest — as an unguarded bypass (guard-4088 / guard-3448: a
# gate at one caller is not a gate). Skipping the whole invocation here covers
# every one of them by construction and needs no re-indentation.
#
# FAIL-OPEN IN EVERY AMBIGUOUS CASE. `tree-lock.sh check` returns 1 ONLY for a
# present, parseable, unexpired lock held by a DIFFERENT sid whose holder
# process is not provably dead; absent, unreadable, expired, mine and
# dead-holder all return 0. The missing-script guard below adds one more: a
# clone without the helper behaves exactly as before. This matters more than
# usual here — a wrongly-refusing gate does not cost one merge, it silently
# freezes framework sync for the box, and "resume on local code" becomes
# permanent staleness (the  /  wedge shape).
# ONLY rc=1 SKIPS. `if ! cmd` would treat EVERY non-zero as "held", and the
# wrapper can exit non-zero for reasons that are not a lock at all: it runs
# `set -euo pipefail` over `source _paths.sh` and `exec python3`, so a broken
# _paths.sh or a missing interpreter exits 1-or-127 with no lock in sight. Those
# are plumbing faults, and treating a plumbing fault as a held tree would freeze
# this box's framework sync indefinitely — the exact fail-CLOSED behaviour the
# comment above promises this gate does not have (guard-1562: stopping a healthy
# loop on a plumbing fault is worse than the disease). `check` is contracted to
# return 1 for held and 0 for everything else, and never 2; anything else is a
# fault, so it is reported LOUDLY and then proceeds.
if [ -f "$SCRIPT_DIR/tree-lock.sh" ]; then
  # --project-root "$REPO" scopes the lock to the tree this invocation actually
  # merges, which is the only tree the gate is about. Without it the check reads
  # the lock of whatever repo the SCRIPT lives in, so a hermetic --repo run
  # (test_iteration_push.py builds tmp origin/clone repos) would consult THIS
  # machine's real lock and skip whenever any co-resident Body happened to hold
  # it — a suite that passes or fails on unrelated global state. tree_lock.py
  # .resolve()s whatever root it is handed, so this logical path and the
  # suite runner's __file__-derived one name the same lock file.
  _TL_OUT="$(bash "$SCRIPT_DIR/tree-lock.sh" check --project-root "$REPO" 2>&1)"; _TL_RC=$?
  if [ "$_TL_RC" -eq 1 ]; then
    # PUBLISH-ONLY DEGRADE (). A held lock used to end the invocation for
    # EVERY mode, --push-worker-ref included, and that starved a real obligation:
    # guard-5291 requires a forged/amended SKILL.md to be pushed in the SAME iteration
    # its forged-skills.yaml row lands (the row syncs fleet-wide instantly, the SKILL.md
    # travels only by git), and a co-resident suite can hold this lock for up to 90
    # minutes. The obligation became unsatisfiable through no fault of the Body holding it.
    #
    # WHAT IS EXEMPT IS COMPUTED, NOT PATTERN-MATCHED (guard-2860). The exemption is NOT
    # "--push-worker-ref is safe" — measured, it is NOT: in its production arg shape the
    # flag runs fetch+integrate BEFORE the push and MOVES HEAD (2026-09-04, hermetic
    # repo, HEAD e2fb295 -> 0bd7dd4 on a --push-worker-ref with no --dry-run; and on the
    # real tree the same call logged "integrated 64 origin commit(s) into main"). Exempting
    # the flag as filed would let a worker merge into a tree whose co-resident Body is
    # mid-suite — VERDICT: INVALID (tree-moved), the verdict that voids an entire run, and
    # exactly the interference this lock exists to prevent.
    # NOTE the near-miss for whoever revisits this: the SAME flag with --dry-run does NOT
    # integrate, so a dry-run probe "confirms" the safe-by-nature reading. That is the
    # canonical-invocation trap (probe-with-canonical-code-path.md).
    #
    # So the exempt path is CONSTRUCTED here rather than assumed: call ONLY the carrier
    # push and exit. _ip_push_worker_ref touches no working tree here — it resolves identity and
    # runs one `git push origin HEAD:refs/workers/<agent>/<sid>`, and _IP_WREF_NO_HEAL switches
    # off its one merge, the carrier heal () — so the publish half is
    # genuinely safe while the integrate half never runs. The three merge sites below stay
    # gated by construction, because control never reaches them (guard-3448: the gate keeps
    # its breadth; nothing is relaxed, one safe action is hoisted ABOVE it).
    #
    # The Body is simply one integrate behind for this cycle and catches up next cycle,
    # which is what the unmodified gate already did — minus the starvation.
    if [ "$PUSH_WORKER_REF" = 1 ]; then
      log "tree-lock: held — DEGRADING --push-worker-ref to PUBLISH-ONLY (carrier push only; no fetch, no merge, HEAD not moved). ${_TL_OUT}"
      _IP_WREF_NO_HEAL=1; _ip_push_worker_ref; _TL_WREF_RC=$?
      soft_exit "$_TL_WREF_RC"
    fi
    log "tree-lock: a co-resident Body holds this working tree — skip, retry next iteration. ${_TL_OUT}"
    soft_exit 0
  elif [ "$_TL_RC" -ne 0 ]; then
    log "tree-lock: check failed rc=${_TL_RC} (plumbing, not a lock) — proceeding unguarded. ${_TL_OUT}"
  fi
  # SELF-HELD: THE SAME DEGRADE FOR THIS SESSION'S OWN SUITE (). `check`
  # returns 0 for a lock this sid holds -- right for a GATE, since a Body must never
  # deadlock against itself -- and that left the one HEAD-mover the gate cannot see
  # unguarded: the loop's OWN push. run-full-suite.sh takes the lock under the
  # launching session's MIND_SID, a reducer's close-path push runs under that same
  # sid, and a merge here voids the run (VERDICT: INVALID (tree-moved) outranks every
  # verdict).  measured the median HEAD-still window at 7.1-7.4 min on two
  # boxes against ~47 min for a --chunks 4 run. (The close path's deep-close COMMIT
  # moves HEAD too; that is a separate lever, not something this branch can fix.)
  #
  # `held-by-me` answers 0 only for a LIVE lock this sid holds -- the foreign
  # branch's own test: unexpired, holder pid not provably gone -- so a suite that died
  # or overran its TTL releases its session at once. Any other answer, a plumbing
  # fault included, is non-zero and leaves this invocation on its normal path, which
  # is today's behaviour (guard-1562).
  #
  # Each mode keeps only the half that cannot move HEAD and exits ABOVE every merge
  # site, so all of them stay gated by construction, exactly as in the foreign branch:
  #   --push-worker-ref  the carrier push;
  #   --no-push          nothing -- a pull-only call has nothing left it may do;
  #   plain              a fast-forward push against the LAST-KNOWN origin ref, with no
  #                      fetch and no push-race recovery (recovery merges). Not
  #                      throttled: a fast-forward lands only while origin has not
  #                      moved, so waiting for the batch thresholds would mostly turn
  #                      a landable push into a deferred one.
  # Skipping the plain push instead would strand a reducer's commits for the whole run
  # (: "Do NOT implement by skipping the push entirely"). Nothing is lost;
  # only fetch+merge wait for the lock to release.
  if [ "$_TL_RC" -eq 0 ] && _TL_SELF="$(bash "$SCRIPT_DIR/tree-lock.sh" held-by-me --project-root "$REPO" 2>&1)"; then
    if [ "$PUSH_WORKER_REF" = 1 ]; then
      log "tree-lock: held by THIS session (its own suite is in flight) — DEGRADING --push-worker-ref to PUBLISH-ONLY (carrier push only; no fetch, no merge, HEAD not moved). ${_TL_SELF}"
      _IP_WREF_NO_HEAL=1; _ip_push_worker_ref; _TL_WREF_RC=$?
      soft_exit "$_TL_WREF_RC"
    fi
    if [ "$NO_PUSH" = 1 ]; then
      log "tree-lock: held by THIS session (its own suite is in flight) — --no-push has nothing it may do without moving HEAD; skip, retry next iteration. ${_TL_SELF}"
      soft_exit 0
    fi
    _TL_BR="${BRANCH_OVERRIDE:-$(git -C "$REPO" rev-parse --abbrev-ref HEAD 2>/dev/null || echo "")}"
    if [ -z "$_TL_BR" ] || [ "$_TL_BR" = "HEAD" ] \
       || ! git -C "$REPO" rev-parse --verify "origin/$_TL_BR" >/dev/null 2>&1; then
      log "tree-lock: held by THIS session — PUBLISH-ONLY has no branch or origin ref to publish against; skip. ${_TL_SELF}"
      soft_exit 0
    fi
    _TL_AHEAD="$(git -C "$REPO" rev-list --count "origin/$_TL_BR..$_TL_BR" 2>/dev/null || echo 0)"
    _TL_BEHIND="$(git -C "$REPO" rev-list --count "$_TL_BR..origin/$_TL_BR" 2>/dev/null || echo 0)"
    case "$_TL_AHEAD" in ''|*[!0-9]*) _TL_AHEAD=0;; esac
    case "$_TL_BEHIND" in ''|*[!0-9]*) _TL_BEHIND=0;; esac
    if [ "$_TL_BEHIND" -gt 0 ]; then
      log "tree-lock: held by THIS session — PUBLISH-ONLY: origin/${_TL_BR} has ${_TL_BEHIND} commit(s) this tree lacks, so a push cannot fast-forward without the merge its own suite forbids; deferred until the lock releases. ${_TL_SELF}"
      soft_exit 0
    fi
    if [ "$_TL_AHEAD" -eq 0 ]; then
      log "tree-lock: held by THIS session — PUBLISH-ONLY: origin/${_TL_BR} up to date (0 ahead), nothing to publish. ${_TL_SELF}"
      soft_exit 0
    fi
    if [ "$DRY_RUN" = 1 ]; then
      log "tree-lock: held by THIS session — dry-run: WOULD push ${_TL_BR} -> origin as a fast-forward (${_TL_AHEAD} ahead); no fetch, no merge"
      soft_exit 0
    fi
    log "tree-lock: held by THIS session (its own suite is in flight) — DEGRADING to PUBLISH-ONLY: pushing ${_TL_BR} -> origin (${_TL_AHEAD} ahead) as a fast-forward; no fetch, no merge, no race recovery, HEAD not moved. ${_TL_SELF}"
    _TL_PUSH_OUT="$(GIT_TERMINAL_PROMPT=0 $IP_TMO git -C "$REPO" push origin "$_TL_BR" 2>&1)"; _TL_PUSH_RC=$?
    if [ "$_TL_PUSH_RC" -eq 0 ]; then
      log "publish-only push OK: origin/${_TL_BR} now at $(git -C "$REPO" rev-parse --short "origin/$_TL_BR" 2>/dev/null || echo '?')"
      soft_exit 0
    fi
    log "publish-only push FAILED (rc=${_TL_PUSH_RC}) — NOT recovering, because recovery merges; retry next iteration: $(printf '%s' "$_TL_PUSH_OUT" | tail -n 1)"
    _ip_log_hook_refusal "$_TL_PUSH_OUT"
    soft_exit 1
  fi
fi

# Current branch (skip detached HEAD).
BRANCH="${BRANCH_OVERRIDE:-$(git -C "$REPO" rev-parse --abbrev-ref HEAD 2>/dev/null || echo "")}"
if [ -z "$BRANCH" ] || [ "$BRANCH" = "HEAD" ]; then
  log "detached HEAD or no branch — skip"; soft_exit 0
fi

# A repo with no origin remote publishes nowhere: its owner's setup, not a push somebody owes.
if ! git -C "$REPO" remote get-url origin >/dev/null 2>&1; then
  log "no origin remote — this repo publishes nowhere and the commit is the save; skip"; soft_exit 0
fi

# Need the origin tracking ref to compute lag. First push must be manual/-u.
UPSTREAM="origin/$BRANCH"
_IP_NO_REF=0
if ! git -C "$REPO" rev-parse --verify "$UPSTREAM" >/dev/null 2>&1; then
  # A worker takes origin/main on any branch (, below) and publishes to its own carrier
  # ref, so neither needs this ref. Ending here left a worker machine on a branch it had never pushed
  # without main for 21 hours, 77 runs in a row (, 2026-12-25/26). The tick still ends here.
  if [ "$BRANCH" != "main" ] && [ "$WORKER_MAIN_INTEGRATE" = 1 ] && [ "$FF_ONLY" != 1 ] \
     && { [ "$PUSH_WORKER_REF" = 1 ] || { [ "$NO_PUSH" = 1 ] && [ "${BODY_ROLE:-}" = worker ]; }; }; then
    _IP_NO_REF=1
  else
    log "no $UPSTREAM ref — do the first push manually (git push -u origin $BRANCH); skip"
    soft_exit 0
  fi
fi

# --- Fetch (throttled, fail-soft) -------------------------------------------
# Keep this machine CURRENT with commits pushed from other machines. Stateless
# throttle: FETCH_HEAD mtime is the last-fetch timestamp (no extra state file).
if [ "$NO_FETCH" -eq 0 ] && [ "$DRY_RUN" -eq 0 ] && [ "$_IP_NO_REF" -eq 0 ]; then
  FETCH_DUE=1
  FETCH_HEAD="$GITDIR/FETCH_HEAD"
  if [ "$FETCH_INTERVAL_MIN" -gt 0 ] 2>/dev/null && [ -f "$FETCH_HEAD" ]; then
    FH_CT="$(date -r "$FETCH_HEAD" +%s 2>/dev/null || echo "")"
    case "$FH_CT" in
      ''|*[!0-9]*) ;;   # unreadable mtime -> fetch anyway
      *) NOW_CT="$(date +%s)"
         FH_AGE_MIN=$(( (NOW_CT - FH_CT) / 60 ))
         if [ "$FH_AGE_MIN" -ge 0 ] && [ "$FH_AGE_MIN" -lt "$FETCH_INTERVAL_MIN" ]; then
           FETCH_DUE=0
           log "fetch throttled: last fetch ${FH_AGE_MIN}m ago (< ${FETCH_INTERVAL_MIN}m) — using last-known origin ref"
         fi;;
    esac
  fi
  if [ "$FETCH_DUE" -eq 1 ]; then
    FETCH_OUT="$(GIT_TERMINAL_PROMPT=0 git -C "$REPO" fetch origin "$BRANCH" 2>&1)"
    FETCH_RC=$?
    if [ "$FETCH_RC" -ne 0 ]; then
      log "fetch FAILED (rc=${FETCH_RC}) — fail-soft, using last-known origin ref: $(printf '%s' "$FETCH_OUT" | tail -n 1)"
    fi
  fi
fi

# --- Worker-mode main-integration () --------------------------------
# A worker checkout on a feature branch that also exists on origin fetches and
# merges THAT branch every iteration and never main. The box stopped taking main
# without an error. For --no-push and --push-worker-ref modes, when the current
# branch is not main, also fetch origin/main and set UPSTREAM=origin/main so the
# integrate block below merges main's commits into the feature branch. When the
# feature branch is ahead of main (local work), warn but do not block — the
# worker's own commits are carried by the carrier ref, not by this integrate.
# Workers only: --push-worker-ref, or --no-push from a worker body (BODY_ROLE=worker,
# which bash-agent-inject.py exports on a worker session's Bash calls). An assistant
# box's --no-push and the --ff-only sync tick also set NO_PUSH, and on a feature branch
# they keep merging origin/<branch>, where other boxes push, and never main.
if [ "$PUSH_WORKER_REF" = 1 ] || { [ "$NO_PUSH" = 1 ] && [ "${BODY_ROLE:-}" = worker ]; }; then
  if [ "$BRANCH" != "main" ] && [ "$WORKER_MAIN_INTEGRATE" = 1 ]; then
    # Fetch origin/main so the integrate block has a fresh ref to merge.
    if [ "$NO_FETCH" -eq 0 ] && [ "$DRY_RUN" -eq 0 ]; then
      FETCH_MAIN_OUT="$(GIT_TERMINAL_PROMPT=0 git -C "$REPO" fetch origin main 2>&1)"
      FETCH_MAIN_RC=$?
      if [ "$FETCH_MAIN_RC" -ne 0 ]; then
        log "worker-mode: fetch origin/main FAILED (rc=${FETCH_MAIN_RC}) — fail-soft, using last-known origin/main ref: $(printf '%s' "$FETCH_MAIN_OUT" | tail -n 1)"
      fi
    fi
    if git -C "$REPO" rev-parse --verify "origin/main" >/dev/null 2>&1; then
      # Warn if the feature branch is ahead of main (local work exists).
      LOCAL_AHEAD_MAIN="$(git -C "$REPO" rev-list --count "origin/main..$BRANCH" 2>/dev/null || echo 0)"
      case "$LOCAL_AHEAD_MAIN" in ''|*[!0-9]*) LOCAL_AHEAD_MAIN=0;; esac
      if [ "$LOCAL_AHEAD_MAIN" -gt 0 ]; then
        log "worker-mode: $BRANCH is ${LOCAL_AHEAD_MAIN} commit(s) ahead of origin/main — local work exists; the carrier ref carries it, this integrate only brings main's commits in"
      fi
      UPSTREAM="origin/main"
      log "worker-mode: integrating origin/main into $BRANCH (g-378-17867)"
    elif [ "$_IP_NO_REF" = 1 ]; then
      log "worker-mode: neither origin/$BRANCH nor origin/main is known here — nothing to integrate; skip"
      soft_exit 0
    else
      log "worker-mode: origin/main ref not available — falling back to origin/$BRANCH"
    fi
  fi
fi

# --- Purged-history migration () -------------------------------------
# When origin took an oversized path out of its history (git-history-purge.sh), every
# commit after the one that added it has a new id there. A clone that merged that new
# line into its old one would join the two histories, and origin refuses the push that
# carries the purged object back, so the box could never publish again.
# history-purge-check.sh reads the list of purges from the fetched origin/main, proves
# from that same ref that origin made the purge, and moves this clone's refs to the same
# new commits. No file but the purged one changes; unpushed commits and uncommitted work
# stay.
#
# HERE, AND ONLY HERE (rb-102991): below both fetches, so the list and the proof are what
# origin holds now, and above every fast-forward, merge and push in this script. The paths
# that promise "HEAD not moved" have all exited above this line: the two seat publishes
# and the publish-only degrades under a held tree lock. --no-fetch still merges the
# last-known origin ref, so it is checked like any other run; --dry-run only says what a
# real run would do.
# Exit 10 = a purge origin made is still pending here (a git operation in progress, a held
# lock). A merge now would be the join described above, so the run ends and the next one
# tries again. Every other outcome, a fault in the check included, lets the run go on.
if [ -f "$SCRIPT_DIR/history-purge-check.sh" ]; then
  _hp_args=(--repo "$REPO"); [ "$DRY_RUN" = 1 ] && _hp_args+=(--dry-run)
  _hp_out="$(bash "$SCRIPT_DIR/history-purge-check.sh" "${_hp_args[@]}" 2>&1)"; _hp_rc=$?
  while IFS= read -r _hp_line; do
    [ -n "$_hp_line" ] && log "$_hp_line"
  done <<<"$_hp_out"
  if [ "$_hp_rc" -eq 10 ]; then
    log "history-purge: no merge and no push in this run: this clone still holds history origin purged, and a merge would join it back. Retry next iteration."
    soft_exit 0
  fi
fi

# --- Keep the bytes of an IGNORED local file the merge would replace () ---
# git merges with --overwrite-ignore: when UPSTREAM newly TRACKS a path this box holds
# as an untracked file its ignore rules cover, the merge replaces the file with
# upstream's bytes, rc 0 and no message. A path NO rule covers is refused instead,
# which is already loud. Measured on git 2.43.0 (6.8.0-142-generic, 2026-10-05)
# through both merge shapes of _ip_merge_upstream and the tick's plain fast-forward:
#   path in info/exclude ...................................... replaced silently
#   path a committed rule covers, then `git add -f` upstream ... replaced silently
#   rule dropped in the same upstream commit that tracks it ... replaced silently
# `merge --no-overwrite-ignore` refuses all three, which wedges the box behind the very
# file it protects. So the merge still lands and the BYTES are kept instead:
#   - the paths are those UPSTREAM adds since the merge base. --no-renames matters:
#     without it a rename's destination is not an "added" path and is missed;
#   - a path is copied only when a local file or symlink is there, check-ignore does not
#     say "not ignored" (a path HEAD tracks reads as not ignored; an error counts as
#     ignored, since in doubt the copy is the safe side), and its bytes differ from
#     UPSTREAM's blob. Bytes are compared raw (hash-object --no-filters), never as git's
#     normalized view;
#   - the copy is cp -p, never mv, into $GITDIR/iteration-push-setaside/<blob id of the
#     local bytes>/<path>, checked by raw hash. It lives under .git for the reason the
#     tick's copies do: the worktree is what the merge rewrites. Content-addressed, so a
#     merge that fails and retries every cycle copies once, never fills the dir and
#     never overwrites an earlier copy. A copy already there logs nothing: its first
#     line told the reader.
# Fail-soft: every refusal logs and returns 0, and the merge then runs as it did before
# this helper existed (a wrongly-refusing gate freezes framework sync, ).
# DEFINED HERE, above the tick: this file runs top to bottom, and the tick's merges run
# before _ip_merge_upstream's definition is reached.
_ip_local_oid() {  # a file or symlink -> the blob id of its raw bytes (a symlink's target text)
  if [ -L "$1" ]; then
    printf '%s' "$(readlink -- "$1")" | git -C "$REPO" hash-object --stdin 2>/dev/null
  else
    git -C "$REPO" hash-object --no-filters -- "$1" 2>/dev/null
  fi
}
_ip_setaside_ignored_overwrites() {
  local _base _meta _p _f _up _lo _dest _rc
  _base="$(git -C "$REPO" merge-base HEAD "$UPSTREAM" 2>/dev/null)" || return 0
  while IFS= read -r -d '' _meta && IFS= read -r -d '' _p; do
    _f="$REPO/$_p"
    { [ -L "$_f" ] || [ -f "$_f" ]; } || continue
    git -C "$REPO" check-ignore -q -- "$_p" 2>/dev/null; _rc=$?
    [ "$_rc" -eq 1 ] && continue
    _up="${_meta% *}"; _up="${_up##* }"   # ":<mode> <mode> <old id> <new id> A" -> the new id
    _lo="$(_ip_local_oid "$_f")"
    [ "$_lo" = "$_up" ] && continue
    _dest="$GITDIR/iteration-push-setaside/$_lo/$_p"
    if [ -e "$_dest" ] || [ -L "$_dest" ]; then continue; fi
    if mkdir -p -- "$(dirname -- "$_dest")" 2>/dev/null && cp -pP -- "$_f" "$_dest" 2>/dev/null \
       && [ "$(_ip_local_oid "$_dest")" = "$_lo" ]; then
      log "set-aside (g-306-581): ${_p} is ignored here but ${UPSTREAM} newly tracks it, so git's merge replaces it without a word — the local bytes are kept at ${_dest}; reconcile by hand, then delete the copy"
    else
      rm -f -- "$_dest" 2>/dev/null
      log "set-aside (g-306-581): could NOT copy ${_p} aside intact — the merge replaces it with ${UPSTREAM}'s bytes (fail-open: the merge still runs)"
    fi
  done < <(git -C "$REPO" diff -z --raw --no-abbrev --no-renames --diff-filter=A "$_base" "$UPSTREAM" 2>/dev/null)
  return 0
}

# --- Shared untrack-ahead machinery () ------------------------------------
# The untrack-ahead functions (, ) and the post-merge
# agents/-ignore assert () live in _git_untrack.sh so worker-own-merge.sh
# and worker-ref-consume.sh can reuse them. Sourcing here, after REPO/GITDIR/
# UPSTREAM are defined (lines 99/349/1103) and before the tick needs them.
# shellcheck disable=SC1091
source "$SCRIPT_DIR/_git_untrack.sh"

# --- FF-ONLY SYNC TICK (, ) ------------------------------
# The out-of-loop floor. Syncing was a side effect of the loop, so a box running
# none (an idle container, an assistant seat) never pulled: measured 2026-09-27
# (alpha, census over ssh rack + lxc exec) 11 of 25 Mind clones sat 137-303
# commits behind. Everything above -- the index.lock skip, the tree-lock gate, the
# throttled fetch -- is shared with the loop's own call.
#
# A clean tree that is only behind takes a fast-forward here and exits above every
# merge site, the self-heal commit and the push. It does so under a running unit too:
# measured harmless, 0 of 20 mid-unit fast-forwards touched a file their unit read,
# ran or edited ().
#
# A dirty tree or a non-fast-forward is the loop integrate's job, which can
# self-heal what the Body owns, while a cron cannot know whose work a dirty path is
# (rb-3399: never naive-union agent-dir stores from a cron). Log-only left a Body
# stale between units: measured 2026-09-30 (), one box sat 2.29 h behind
# while every tick refused on its own store file. So the tick now hands exactly
# those two shapes to the loop's own --no-push integrate, and ONLY when
# tick_claim_probe.py answers that this box's worker Body holds no claim. Between
# units that is the integrate the loop runs at its next boundary, only sooner.
# An answer that no loop runs on the box goes to _ip_tick_churn_ff below ().
# Every other probe answer keeps the log-only line, with the answer appended.
# --no-optional-locks: a background status must not take index.lock under a live
# session's git command.
#
# _ip_tick_no_claim: 0 only when the probe answers `none`. _IP_TICK_WHY carries the
# probe's line for the log, and _IP_TICK_VERDICT its first word. MIND_AGENT is
# exported to the probe's agent when unset, because the self-heal scopes "self" by it
# and a cron carries none.
# ITERATION_PUSH_CLAIM_PROBE (tests only) names a script to run in the probe's place.
_IP_TICK_HANDOFF=0
_IP_TICK_WHY=""
_IP_TICK_VERDICT=""
_ip_tick_no_claim() {
  local _out _verdict _agent _evidence
  if [ -n "${ITERATION_PUSH_CLAIM_PROBE:-}" ]; then
    _out="$(bash "$ITERATION_PUSH_CLAIM_PROBE" --repo "$REPO")"
  else
    _out="$(python3 "$SCRIPT_DIR/tick_claim_probe.py" --repo "$REPO")"
  fi
  _out="${_out%%$'\n'*}"
  _IP_TICK_WHY="${_out:-no answer}"
  # read splits on whitespace, so a bare "none" leaves _agent EMPTY; a prefix strip
  # would have handed back "none" itself as the agent name.
  read -r _verdict _agent _evidence <<<"$_out"
  _IP_TICK_VERDICT="$_verdict"
  [ "$_verdict" = none ] || return 1
  case "$_agent" in ''|-|*[!A-Za-z0-9_-]*) return 1;; esac
  if [ -n "${MIND_AGENT:-}" ] && [ "$MIND_AGENT" != "$_agent" ]; then return 1; fi
  export MIND_AGENT="$_agent"
  return 0
}

# --- A box where no loop runs fast-forwards around its agents/* churn () ----
# Measured 2026-10-01 on a fleet box (five agents configured, interactive seats only): 250
# log-only ticks after its last integrate on 2026-09-24, and 232 commits (9.5 h)
# behind. Own-cloud keeps tracked agents/* store files modified there, no loop runs to
# commit them, so every tick met a dirty tree and nothing ever merged.
# The loop's integrate is the wrong tool on such a box. Its self-heal COMMITS the
# "self" agent's files, which a box with no loop never pushes, so the box would leave
# the fast-forward line for good and merge on top at every later tick; it cannot name
# "self" where several agents live; and it CLEARS other agents' files. This path
# commits and discards nothing, so the box stays a plain follower of origin:
#   - it runs only when nothing is ahead, nothing is staged, and every dirty tracked
#     path is a modified file under agents/. Local commits and edits anywhere else
#     are a session's own to merge, so they stay log only;
#   - a modified file the incoming range does not touch stays in place, because
#     git's own fast-forward never writes it;
#   - a modified file the range does touch is copied byte for byte into a dir under
#     .git, checked out to HEAD, and copied back after the fast-forward, each copy
#     checked by its raw hash both ways. The cache decides from raw content whether it
#     may refresh a file, and a file git rewrote stays frozen at git's copy (rb-3399,
#     its 2026-09-25 addendum), so the bytes the cache wrote are the ones to keep.
#     Not git stash: it stores a file through the attribute filters, so a round trip
#     can change its bytes (probed 2026-10-02: under eol=crlf an LF file came back
#     CRLF), and refs/stash is the stack the people on the box use. A cache write
#     between the copy aside and the copy-back is overwritten, the same race
#     every git merge on an own-cloud box runs (rb-3399);
#   - what goes back is decided file by file by tick_churn_merge.py (). The
#     OLD bytes over a merged file left a cache copy older than HEAD as a modified file,
#     and whatever committed the tree next published it as a commit that removes the
#     peers' newer rows (8 such commits in 30 days on experience.jsonl, ). So
#     the copy is first merged with the incoming version by the file's own merge driver.
#     It goes back untouched when that merge adds and drops nothing (the healthy case,
#     and the one that keeps the cache's baseline md5 true); the merge goes over git's
#     file when upstream carried rows the copy lacked; a refused merge leaves the
#     incoming bytes in place and the copy in the dir below;
#   - if a copy does not come back intact, or a merge is refused, the dir stays with an
#     INDEX of what it holds (a refused merge is also named in CONFLICTS), and while
#     such a dir exists every later tick only logs, so a person looks.
#     On a box with no loop nothing alarms on that yet ().
# Always exits (soft_exit). Callers reach it only on a probe answer of `noloop`.
_ip_tick_churn_ff() {
  local _rec _p _bad="" _rc _out _from _ffrc _corc _i _h _ok=1 _keep _o _err=""
  local _restamped=0 _untracked=0 _unstaged=0 _failed=0
  local _oldhead _put _want _v _mv _mrc _vd _dt _w _what _nmerged=0 _nconf=0 _confl="" _notes=""
  local _stf="$GITDIR/iteration-push-tick-status.z"
  local -a _dirty=() _touched=() _before=() _cpf=()
  if [ "$_FF_AHEAD" -gt 0 ]; then
    log "ff-only tick: $_FF_WHY — log only: no loop runs here, and ${_FF_AHEAD} local commit(s) are a session's own to merge (claim probe: $_IP_TICK_WHY)"
    soft_exit 0
  fi
  git -C "$REPO" --no-optional-locks diff --cached --quiet; _rc=$?
  if [ "$_rc" -eq 1 ]; then
    log "ff-only tick: $_FF_WHY — log only: something is staged, which is a session's work in progress (claim probe: $_IP_TICK_WHY)"
    soft_exit 0
  elif [ "$_rc" -ne 0 ]; then
    log "ff-only tick: git diff --cached failed rc=${_rc} — log only"; soft_exit 1
  fi
  # -z keeps any path byte-exact. Nothing is staged, so no record is a rename's second path.
  if ! git -C "$REPO" --no-optional-locks status --porcelain=v1 -z --untracked-files=no >"$_stf"; then
    rm -f "$_stf"; log "ff-only tick: git status -z failed — log only"; soft_exit 1
  fi
  while IFS= read -r -d '' _rec; do
    _p="${_rec:3}"
    if [ "${_rec:0:2}" = " M" ]; then
      case "$_p" in agents/*) _dirty+=("$_p"); continue;; esac
    fi
    _bad="$_p"; break
  done <"$_stf"
  rm -f "$_stf"
  if [ -n "$_bad" ]; then
    log "ff-only tick: $_FF_WHY — log only: $_bad is not a modified agents/* file, so it is a session's work (claim probe: $_IP_TICK_WHY)"
    soft_exit 0
  fi
  if [ "${#_dirty[@]}" -eq 0 ]; then
    log "ff-only tick: the tree changed under the tick — log only, the next tick decides"; soft_exit 0
  fi
  # Copies an earlier tick could not put back stay until a person looks at them.
  for _keep in "$GITDIR"/iteration-push-tick-churn-*; do
    [ -e "$_keep" ] || continue
    log "ff-only tick: $_FF_WHY — log only: ${_keep} holds copies an earlier tick could not put back, so a person looks$([ -s "$_keep/CONFLICTS" ] && printf ' (CONFLICTS names the files whose merge with the incoming version was refused)')"
    soft_exit 1
  done
  for _p in "${_dirty[@]}"; do
    git -C "$REPO" --no-optional-locks diff --quiet HEAD "$UPSTREAM" -- "$_p"; _rc=$?
    case "$_rc" in
      0) ;;
      1) _touched+=("$_p");;
      *) log "ff-only tick: cannot compare $_p between HEAD and $UPSTREAM rc=${_rc} — log only"; soft_exit 1;;
    esac
  done
  if [ "$DRY_RUN" = 1 ]; then
    log "ff-only tick (dry-run): no loop runs here; would fast-forward ${_FF_BEHIND} commit(s) around ${#_dirty[@]} modified agents/* file(s), ${#_touched[@]} of them in the incoming range"
    soft_exit 0
  fi
  _ip_setaside_ignored_overwrites  # : the churn tick, before it copies or checks out anything
  _ip_untrack_protect_begin        # : nothing here untracks, so the fast-forward below removes what UPSTREAM deletes and ignores
  _from="$(git -C "$REPO" rev-parse --short HEAD 2>/dev/null || echo '?')"
  _oldhead="$(git -C "$REPO" rev-parse HEAD 2>/dev/null || echo '')"
  if [ "${#_touched[@]}" -eq 0 ]; then
    _out="$(git -C "$REPO" merge --ff-only -q "$UPSTREAM" 2>&1)"; _ffrc=$?
    if [ "$_ffrc" -eq 0 ]; then
      _ip_untrack_restore 0   # : put back what the range removed from the disk
      log "ff-only tick: fast-forwarded ${_FF_BEHIND} commit(s) ${_from}..$(git -C "$REPO" rev-parse --short HEAD 2>/dev/null || echo '?'); no loop runs here, and the incoming range touches none of the ${#_dirty[@]} modified agents/* file(s), left in place (g-375-108)"
      soft_exit 0
    fi
    log "ff-only tick: merge --ff-only refused rc=${_ffrc} — log only: $(printf '%s' "$_out" | tail -n 1)"
    soft_exit 1
  fi
  # Copy each touched file aside and check the copy by raw hash (--no-filters: the bytes
  # on disk, not git's normalized view) before anything in the worktree changes.
  _keep="$GITDIR/iteration-push-tick-churn-$(date -u +%Y%m%dT%H%M%SZ)"
  if ! mkdir "$_keep"; then log "ff-only tick: cannot create ${_keep} — log only"; soft_exit 1; fi
  _i=0
  for _p in "${_touched[@]}"; do
    _h="$(git -C "$REPO" hash-object --no-filters -- "$_p")" || _h=""
    if [ -z "$_h" ] || ! cp -p -- "$REPO/$_p" "$_keep/$_i" \
       || [ "$(git -C "$REPO" hash-object --no-filters -- "$_keep/$_i")" != "$_h" ]; then
      rm -rf -- "$_keep"   # nothing in the worktree has changed yet
      log "ff-only tick: cannot copy $_p aside intact — log only"; soft_exit 1
    fi
    printf '%s\t%s\t%s\n' "$_i" "$_h" "$_p" >>"$_keep/INDEX"
    _before+=("$_h"); _i=$((_i + 1))
  done
  _ffrc=""
  _out="$(git -C "$REPO" checkout -q -- "${_touched[@]}" 2>&1)"; _corc=$?
  if [ "$_corc" -eq 0 ]; then
    _out="$(git -C "$REPO" merge --ff-only -q "$UPSTREAM" 2>&1)"; _ffrc=$?
  fi
  # Every copy goes back whatever happened above, and each is checked by its raw hash.
  # A path the range turned into a directory takes no copy: cp would drop it inside. A
  # directory the range emptied is made again, so a file it deleted comes back untracked.
  #
  # Once the fast-forward landed, each copy is first run through tick_churn_merge.py
  # (, the header comment above): `unchanged` and `skip` put the copy back byte
  # for byte, `merged` puts the merge in its place, and `conflict` puts nothing back — the
  # incoming bytes stay, and the copy waits in ${_keep} for a person.
  _i=0
  for _p in "${_touched[@]}"; do
    _put="$_keep/$_i"; _want="${_before[$_i]}"; _v=back
    # A copy that no longer hashes to what was taken is not merged: the merge would carry the
    # damage into a file whose raw-hash check then passes. It goes back as it is and fails that check.
    if [ "$_corc" -eq 0 ] && [ "${_ffrc:-1}" -eq 0 ] && [ ! -d "$REPO/$_p" ] \
       && [ "$(git -C "$REPO" hash-object --no-filters -- "$_put" 2>/dev/null)" = "$_want" ]; then
      _mv="$(python3 "$SCRIPT_DIR/tick_churn_merge.py" --repo "$REPO" --path "$_p" --base-rev "$_oldhead" \
               --theirs-rev "$UPSTREAM" --ours "$_put" --out "$_put.merged" 2>"$_put.merge-err")"; _mrc=$?
      _vd="${_mv%%$'\t'*}"; _dt="${_mv#*$'\t'}"
      case "$_mrc:$_vd" in
        0:merged)
          if [ -f "$_put.merged" ] && _w="$(git -C "$REPO" hash-object --no-filters -- "$_put.merged")" && [ -n "$_w" ]; then
            _put="$_put.merged"; _want="$_w"; _v=merged; _nmerged=$((_nmerged + 1))
            _notes="${_notes}; ${_p}: ${_dt}"
          else
            _notes="${_notes}; ${_p}: no merge result to read, kept as it was"
          fi;;
        0:unchanged) ;;
        1:conflict)
          _v=conflict; _nconf=$((_nconf + 1)); _confl="${_confl:+${_confl}, }${_p}"
          printf '%s\t%s\t%s\n' "$_i" "$_p" "$_dt" >>"$_keep/CONFLICTS";;
        2:skip)
          case "$_dt" in
            "not a regular file"*) ;;
            *) _notes="${_notes}; ${_p}: kept as it was, ${_dt}";;
          esac;;
        *)
          _notes="${_notes}; ${_p}: merge helper rc=${_mrc} ${_mv:-$(tail -n 1 "$_put.merge-err" 2>/dev/null)}, kept as it was";;
      esac
    fi
    if [ "$_v" != conflict ]; then
      # A merge goes in with plain cp, which keeps the mode git gave the file; a copy goes back with -p.
      if [ "$_v" = merged ]; then _cpf=(--); else _cpf=(-p --); fi
      if [ -d "$REPO/$_p" ] || ! mkdir -p -- "$(dirname -- "$REPO/$_p")" \
         || ! cp "${_cpf[@]}" "$_put" "$REPO/$_p" \
         || [ "$(git -C "$REPO" hash-object --no-filters -- "$_p")" != "$_want" ]; then
        _ok=0
      fi
    fi
    _i=$((_i + 1))
  done
  if [ "${_ffrc:-1}" -eq 0 ]; then _ip_untrack_restore 0; fi   # : after the copies are back, so a dirty candidate is not put back twice
  if [ "$_ok" != 1 ]; then
    log "ff-only tick: the ${#_touched[@]} copied agents/* file(s) did NOT all come back intact (checkout rc=${_corc}, merge rc=${_ffrc:-not run}); ${_keep} keeps them with an INDEX, and every tick logs only until a person looks"
    soft_exit 1
  fi
  [ "$_nconf" -gt 0 ] || rm -rf -- "$_keep"
  if [ "$_corc" -ne 0 ]; then
    log "ff-only tick: checking out ${#_touched[@]} agents/* file(s) was refused rc=${_corc}, and they were put back intact — log only: $(printf '%s' "$_out" | tail -n 1)"
    soft_exit 1
  fi
  if [ "$_ffrc" -eq 0 ]; then
    # On a core.autocrlf=true box the fast-forward checks a touched file out with CRLF and
    # the index records that size; the copy put back keeps the cache's LF bytes. git reads a
    # size change as modified without comparing content, so a file whose bytes now equal
    # HEAD's still shows ' M', and neither --refresh nor --really-refresh clears it
    # (measured 2026-10-22, ). Re-record the stat of each path whose content
    # matches the index; a path whose content differs stays modified.
    #
    # update-index without --refresh hashes the file as it reads it and STAGES that, so a
    # cache rewrite between the diff and the update-index lands in the index, and every
    # later tick stops at "something is staged". Each path is re-checked against HEAD and
    # unstaged if it moved. A path the range deleted comes back untracked, has no entry to
    # re-stamp, and is skipped. The log counts all four outcomes ().
    for _p in "${_touched[@]}"; do
      if [ -z "$(git -C "$REPO" --no-optional-locks ls-files -- "$_p")" ]; then
        _untracked=$((_untracked + 1)); continue
      fi
      git -C "$REPO" -c core.safecrlf=false --no-optional-locks diff --quiet -- "$_p" || continue
      if ! _o="$(git -C "$REPO" -c core.safecrlf=false update-index -- "$_p" 2>&1)"; then
        _failed=$((_failed + 1)); _err="$_o"; continue
      fi
      if git -C "$REPO" --no-optional-locks diff --cached --quiet -- "$_p"; then
        _restamped=$((_restamped + 1))
      elif _o="$(git -C "$REPO" reset -q -- "$_p" 2>&1)"; then
        _unstaged=$((_unstaged + 1))
      else
        _failed=$((_failed + 1)); _err="$_o"
      fi
    done
    if [ "$_nconf" -gt 0 ]; then
      log "ff-only tick: fast-forwarded ${_FF_BEHIND} commit(s) ${_from}..$(git -C "$REPO" rev-parse --short HEAD 2>/dev/null || echo '?'); no loop runs here, but the incoming version would not merge with the cache's copy of ${_nconf} of the ${#_touched[@]} modified agents/* file(s) the range touches: ${_confl}. The incoming bytes stand in the worktree, ${_keep} keeps the copies with an INDEX and a CONFLICTS list, and the next tick that meets churn logs only until a person looks (g-115-12850); index re-stamped ${_restamped}, untracked ${_untracked}, unstaged ${_unstaged}, failed ${_failed}${_notes:+ — merge: ${_notes#; }}"
      soft_exit 1
    fi
    _what="set aside and put back byte for byte (g-375-108)"
    if [ "$_nmerged" -gt 0 ]; then
      _what="set aside, ${_nmerged} of them merged with the incoming version (g-115-12850) and the other $((${#_touched[@]} - _nmerged)) put back byte for byte (g-375-108)"
    fi
    log "ff-only tick: fast-forwarded ${_FF_BEHIND} commit(s) ${_from}..$(git -C "$REPO" rev-parse --short HEAD 2>/dev/null || echo '?'); no loop runs here, so the ${#_touched[@]} modified agents/* file(s) the range touches were ${_what}; index re-stamped ${_restamped}, untracked ${_untracked}, unstaged ${_unstaged}, failed ${_failed}${_err:+ (last: $(printf '%s' "$_err" | tail -n 1))} (g-115-13062)${_notes:+ — merge: ${_notes#; }}"
    soft_exit 0
  fi
  log "ff-only tick: merge --ff-only refused rc=${_ffrc}, and the ${#_touched[@]} agents/* file(s) set aside were put back byte for byte — log only: $(printf '%s' "$_out" | tail -n 1)"
  soft_exit 1
}

# --- The age floor holds without a close () -----------------------------
# The push path at the bottom judges its freshness floor ("a lone commit does not sit unpushed for
# hours", MAX_AGE_MIN) only when a loop CLOSES, because iteration-close.sh is its one caller. A loop
# inside one long iteration, or one that reaches no close, therefore kept a commit as old as it
# got: origin/main sat still 2 h 13 min on 2026-10-14 while four loops each deferred (0 staged
# entries, no MERGE_HEAD, no index.lock, so not the dirty-tree class), and rb-11781 had recorded
# the same mechanism three weeks earlier. This out-of-loop tick is the one process that runs
# between closes, so it hands the SAME push path a branch that is safe to push:
#   - 0 behind origin and 1+ ahead: it merges nothing, so it cannot move the tree under a running
#     loop (a branch behind, or diverged, stays the loop's integrate);
#   - nothing staged: no session is between `git add` and `git commit`. Unstaged edits do not matter
#     to a push, and a loop box keeps a few all day, so the tree need not be clean;
#   - the oldest unpushed commit has reached MAX_AGE_MIN, judged by the push path's own function;
#   - fewer than BULK_ALARM unpushed: a bulk push is never silent (guard-1145), and the loop's close
#     is where the STRANDED-DEPTH ALARM is read;
#   - tick_claim_probe.py --pusher licenses it: a loop whose own close pushes the shared branch runs
#     here and no worker Body does. A worker Body publishes a worker ref and the reducer merges it,
#     so a tick that pushed the shared branch from a worker box would carry that Body's commits
#     past the reducer.
# An index.lock and a MERGE_HEAD are refused before this runs. A rejected push is logged and never
# merged: a merge under a running loop is the loop's.
_ip_oldest_unpushed_age_min() {
  local _ct _now _age
  _ct="$(git -C "$REPO" log "$UPSTREAM..$BRANCH" --format=%ct 2>/dev/null | tail -n 1 || echo "")"
  case "$_ct" in
    ''|*[!0-9]*) printf '0\n';;
    *) _now="$(date +%s)"; _age=$(( (_now - _ct) / 60 )); [ "$_age" -lt 0 ] && _age=0; printf '%s\n' "$_age";;
  esac
}
_IP_TICK_PUSHER_WHY=""
_ip_tick_pusher() {  # 0 only when the probe answers `pusher`; any other answer, or none, is no licence
  local _out _verdict
  if [ -n "${ITERATION_PUSH_CLAIM_PROBE:-}" ]; then
    _out="$(bash "$ITERATION_PUSH_CLAIM_PROBE" --repo "$REPO" --pusher)"
  else
    _out="$(python3 "$SCRIPT_DIR/tick_claim_probe.py" --repo "$REPO" --pusher)"
  fi
  _out="${_out%%$'\n'*}"
  _IP_TICK_PUSHER_WHY="${_out:-no answer}"
  _verdict="${_out%% *}"
  [ "$_verdict" = pusher ]
}
_ip_tick_push_ok() {  # reads _FF_AHEAD; 0 when the tick may hand the push path this branch
  local _age _rc
  case "$MAX_AGE_MIN" in ''|*[!0-9]*) return 1;; esac
  _age="$(_ip_oldest_unpushed_age_min)"
  [ "$_age" -ge "$MAX_AGE_MIN" ] || return 1   # a young commit is the common case, and it is quiet
  git -C "$REPO" --no-optional-locks diff --cached --quiet; _rc=$?   # staged: a session is between add and commit
  if [ "$_rc" -ne 0 ]; then
    if [ "$_rc" -eq 1 ]; then
      log "ff-only tick: oldest unpushed commit is ${_age}m old (>= ${MAX_AGE_MIN}m), but something is staged, so a session is mid-commit — not pushing"
    else
      log "ff-only tick: oldest unpushed commit is ${_age}m old (>= ${MAX_AGE_MIN}m), but git diff --cached failed rc=${_rc} — not pushing"
    fi
    return 1
  fi
  if [ "$_FF_AHEAD" -ge "$BULK_ALARM" ]; then
    log "ff-only tick: ${_FF_AHEAD} unpushed commit(s) >= ${BULK_ALARM}, oldest ${_age}m old — a bulk push is never silent (guard-1145), so the tick leaves it to the loop's close and its STRANDED-DEPTH ALARM"
    return 1
  fi
  if ! _ip_tick_pusher; then
    log "ff-only tick: oldest unpushed commit is ${_age}m old (>= ${MAX_AGE_MIN}m), but this box is not licensed to push the shared branch from a tick: ${_IP_TICK_PUSHER_WHY}"
    return 1
  fi
  log "ff-only tick: ${_FF_AHEAD} ahead, 0 behind, oldest unpushed ${_age}m old (>= ${MAX_AGE_MIN}m), nothing staged; claim probe: ${_IP_TICK_PUSHER_WHY} — handing the push to the loop's own push path (g-115-12523)"
  return 0
}
if [ "$FF_ONLY" = 1 ]; then
  if [ -e "$GITDIR/MERGE_HEAD" ]; then
    log "ff-only tick: a merge is in progress (MERGE_HEAD) — log only"; soft_exit 0
  fi
  # The dirty list is status's STDOUT alone (guard-1963): under 2>&1 a warning git
  # printed on stderr read as a dirty path, and a clean tree's tick deferred.
  _FF_ERRF="$(mktemp 2>/dev/null)" || _FF_ERRF=""
  _FF_DIRTY="$(git -C "$REPO" --no-optional-locks status --porcelain --untracked-files=no 2>"${_FF_ERRF:-/dev/null}")"; _FF_ST_RC=$?
  _FF_ERR=""; [ -n "$_FF_ERRF" ] && { _FF_ERR="$(cat "$_FF_ERRF" 2>/dev/null)"; rm -f "$_FF_ERRF"; }
  if [ "$_FF_ST_RC" -ne 0 ]; then
    log "ff-only tick: git status failed rc=${_FF_ST_RC} — log only: $(printf '%s' "${_FF_ERR:-$_FF_DIRTY}" | tail -n 1)"; soft_exit 1
  fi
  _FF_BEHIND="$(git -C "$REPO" rev-list --count "HEAD..$UPSTREAM" 2>/dev/null || echo "")"
  _FF_AHEAD="$(git -C "$REPO" rev-list --count "$UPSTREAM..HEAD" 2>/dev/null || echo "")"
  for _FF_N in "$_FF_BEHIND" "$_FF_AHEAD"; do
    case "$_FF_N" in ''|*[!0-9]*) log "ff-only tick: cannot count HEAD against $UPSTREAM — log only"; soft_exit 1;; esac
  done
  # The age floor, without a close (): when the push path may take this branch, the chain
  # below is skipped, NO_PUSH is cleared and the push path at the bottom of the script runs. The
  # 0-behind count here holds only for this instant: a fetch that lands while the licence is asked
  # moves $UPSTREAM, so the push path refuses to integrate for a tick at its own count ().
  # The loop's bookkeeping about an integrate is left to the loop (see _IP_TICK_PUSH further down).
  _IP_TICK_PUSH=0
  if [ "$_FF_BEHIND" -eq 0 ] && [ "$_FF_AHEAD" -gt 0 ] && _ip_tick_push_ok; then
    _IP_TICK_PUSH=1; NO_PUSH=0
  fi
  if [ "$_IP_TICK_PUSH" != 1 ]; then   # not re-indented: the chain below is unchanged
  # _FF_WHY names the two shapes a fast-forward cannot take.
  _FF_WHY=""
  if [ -n "$_FF_DIRTY" ]; then
    _FF_WHY="tree dirty ($(printf '%s\n' "$_FF_DIRTY" | wc -l | tr -d ' ') tracked path(s): $(printf '%s\n' "$_FF_DIRTY" | head -5 | cut -c4- | tr '\n' ' '))"
  elif [ "$_FF_BEHIND" -eq 0 ]; then
    log "ff-only tick: up to date with $UPSTREAM (ahead ${_FF_AHEAD})"; soft_exit 0
  elif [ "$_FF_AHEAD" -gt 0 ]; then
    _FF_WHY="NOT a fast-forward (ahead ${_FF_AHEAD}, behind ${_FF_BEHIND})"
  fi
  if [ -n "$_FF_WHY" ]; then
    # Behind 0 leaves nothing to integrate, so the probe is asked only when behind > 0.
    if [ "$_FF_BEHIND" -gt 0 ] && _ip_tick_no_claim; then
      log "ff-only tick: $_FF_WHY; claim probe: $_IP_TICK_WHY — running the loop's --no-push integrate (g-375-96)"
      _IP_TICK_HANDOFF=1
    elif [ "$_IP_TICK_VERDICT" = noloop ]; then
      _ip_tick_churn_ff
    else
      log "ff-only tick: $_FF_WHY — log only, the merge is the loop's${_IP_TICK_WHY:+ (claim probe: $_IP_TICK_WHY)}"
      soft_exit 0
    fi
  elif [ "$DRY_RUN" = 1 ]; then
    log "ff-only tick (dry-run): would fast-forward ${_FF_BEHIND} commit(s) to $UPSTREAM"; soft_exit 0
  else
    _FF_FROM="$(git -C "$REPO" rev-parse --short HEAD 2>/dev/null || echo '?')"
    _ip_setaside_ignored_overwrites  # : the clean tick fast-forward
    _ip_untrack_protect_begin        # : nothing here untracks, so the fast-forward removes what UPSTREAM deletes and ignores
    _FF_OUT="$(git -C "$REPO" merge --ff-only -q "$UPSTREAM" 2>&1)"; _FF_RC=$?
    if [ "$_FF_RC" -eq 0 ]; then
      _ip_untrack_restore 0   # : put back what the fast-forward removed from the disk
      log "ff-only tick: fast-forwarded ${_FF_BEHIND} commit(s) ${_FF_FROM}..$(git -C "$REPO" rev-parse --short HEAD 2>/dev/null || echo '?')"
      soft_exit 0
    fi
    # git refuses rather than overwrite (an untracked file in the way that no ignore rule
    # covers, a race with a write that landed after the status check), so a refusal leaves
    # the tree as it was. One an ignore rule covers was copied aside just above ().
    log "ff-only tick: merge --ff-only refused rc=${_FF_RC} — log only: $(printf '%s' "$_FF_OUT" | tail -n 1)"
    soft_exit 1
  fi
  fi   # [ "$_IP_TICK_PUSH" != 1 ]
fi

# --- A worker leaves a side branch that holds nothing main lacks () ----------------
# A worker puts this checkout on a side branch for a pull request or a test and never goes back:
# measured 2026-12-27, 5 of 11 worker machines, the oldest since five days. The sync tick follows
# origin/<branch> there and never brings main, and each machine gets a drift goal of its own.
# `git checkout -B main` moves the name main to HEAD: no file, index entry or commit changes, and
# the side branch keeps its tip. It runs only between units, and only when no line would lose or
# carry along anything outside agents/:
#   HEAD  adds nothing there to the origin/main it last merged, and no edit there is uncommitted.
#         An open pull request's change does, so its branch stays until the change has landed, in
#         whatever form it lands;
#   main  has no commit there that neither HEAD nor origin holds. Its own agents/ commits that are
#         on no origin ref stay under the name main-before-<sha>.
# Every other state, a failed read included, leaves the branch as it is and says why in one line.
_ip_worker_back_to_main() {  # 0 = HEAD is on main now
  local _op _base _rc _n _old _kept="" _out
  for _op in MERGE_HEAD CHERRY_PICK_HEAD REVERT_HEAD sequencer rebase-merge rebase-apply; do
    if [ -e "$GITDIR/$_op" ]; then
      log "worker-mode: staying on $BRANCH: a git operation is in progress ($_op)"; return 1
    fi
  done
  _base="$(git -C "$REPO" merge-base HEAD "$UPSTREAM" 2>/dev/null)"
  git -C "$REPO" diff --quiet --no-ext-diff "${_base:-no-merge-base}" HEAD -- . ':(exclude)agents' 2>/dev/null; _rc=$?
  if [ "$_rc" -eq 1 ]; then
    log "worker-mode: staying on $BRANCH: it changes files outside agents/ and main does not have that change yet"; return 1
  elif [ "$_rc" -ne 0 ]; then
    log "worker-mode: staying on $BRANCH: cannot compare it with $UPSTREAM (rc=${_rc})"; return 1
  fi
  if ! git -C "$REPO" diff --quiet --no-ext-diff HEAD -- . ':(exclude)agents' 2>/dev/null; then
    log "worker-mode: staying on $BRANCH: files outside agents/ have uncommitted edits"; return 1
  fi
  # Measured on git 2.43.0: -B moves main although another worktree stands on it, and that one is
  # left with another commit's files.
  _out="$(git -C "$REPO" worktree list --porcelain 2>/dev/null)" || _out="branch refs/heads/main"
  case $'\n'"$_out"$'\n' in
    *$'\nbranch refs/heads/main\n'*) log "worker-mode: staying on $BRANCH: another worktree stands on main"; return 1;;
  esac
  if _old="$(git -C "$REPO" rev-parse --verify -q refs/heads/main)"; then
    _n="$(git -C "$REPO" rev-list --count --no-merges --full-history "$_old" --not HEAD --remotes=origin -- . ':(exclude)agents' 2>/dev/null)"
    if [ "$_n" != 0 ]; then
      log "worker-mode: staying on $BRANCH: local main holds ${_n:-an unknown number of} commit(s) outside agents/ that neither this branch nor origin has"; return 1
    fi
    # Measured against main alone: the local record of another origin branch can outlive that branch.
    [ "$(git -C "$REPO" rev-list --count "$_old" --not HEAD "$UPSTREAM" 2>/dev/null)" = 0 ] || _kept="main-before-${_old:0:12}"
  fi
  if ! _ip_tick_no_claim; then
    log "worker-mode: staying on $BRANCH: only a worker that holds no goal goes back to main (claim probe: $_IP_TICK_WHY)"; return 1
  fi
  if [ "$DRY_RUN" = 1 ]; then log "dry-run: WOULD go back to main from $BRANCH, at the same commit"; return 1; fi
  if [ -n "$_kept" ] && ! git -C "$REPO" update-ref "refs/heads/$_kept" "$_old" 2>/dev/null; then
    log "worker-mode: staying on $BRANCH: could not keep main's old tip as $_kept"; return 1
  fi
  _out="$(git -C "$REPO" checkout -q -B main 2>&1)"
  if [ "$(git -C "$REPO" symbolic-ref -q --short HEAD 2>/dev/null)" != main ]; then
    log "worker-mode: staying on $BRANCH: git refused: $(printf '%s' "$_out" | tail -n 1)"; return 1
  fi
  log "worker-mode: back on main at $(git -C "$REPO" rev-parse --short HEAD 2>/dev/null); $BRANCH keeps its tip${_kept:+, and the old main is kept as $_kept} (g-378-20138)"
}
# UPSTREAM is origin/main on another branch only when the worker-mode block above set it.
if [ "$BRANCH" != "main" ] && [ "$UPSTREAM" = "origin/main" ] && [ "$FF_ONLY" != 1 ] && [ -z "$BRANCH_OVERRIDE" ]; then
  if _ip_worker_back_to_main; then BRANCH=main; fi
fi

# --- Integrate-defer streak escalation () ---------------------------
# The stranded-depth alarm below fires on the SYMPTOM (>= BULK_ALARM unpushed
# commits). Between push-worthy and that cap, a merge that fails every
# iteration is silent for 90+ minutes (measured: 2026-08-01, wedged
# 14:17->16:44; a prior episode sat 6.2h — see the alarm's own comment). This
# counts CONSECUTIVE integrate failures (dirty-defer AND conflict-abort — both
# strand the box identically) in $GITDIR/iteration-push-defer-streak and
# escalates at the Nth: a loud transcript banner plus a JSONL record in
# agents/<self>/health/ (merge=union — safe to write from the push path).
# Reset the moment an integrate succeeds or none is needed. State lives in
# .git/ for the same reason as the log (see log() comment). Fail-open; alarm
# only, never blocks or defers anything itself.
# --- Staged-set evidence for the defer-streak alarm () -------------
# A defer whose staged set is 100% SELF-OWNED is a different finding from one
# holding a partner's work, and the streak message could not tell them apart:
# it named "a partner's staged entries (guard-741)" as a cause and sent every
# reader into partner forensics. Measured 2026-09-12 (foxtrot): the staged set
# held 17 paths and ZERO belonged to a partner -- guard-741 was protecting
# nothing while blocking everything, and the actual cause (this box's own commit
# refused by a commit-msg gate) was not on the list at all.
#
# Emit the split plus the paths so the reader sees WHOSE work is staged without
# running a single command, and surface the refusal signal iteration-commit
# leaves behind when it stops on a deterministic refusal.
_ip_staged_evidence() {
  local staged self_n=0 partner_n=0 partner_names="" p top shown refusal="" sig
  staged="$(git -C "$REPO" diff --cached --name-only 2>/dev/null || true)"
  if [ -z "$staged" ]; then
    printf '%s' "index is EMPTY -- this defer is NOT a staged-index shape, so neither guard-741 nor a refused commit explains it"
    return 0
  fi
  while IFS= read -r p; do
    [ -n "$p" ] || continue
    top=""
    case "$p" in
      agents/*) top="${p#agents/}"; top="${top%%/*}" ;;
    esac
    if [ -n "$top" ] && [ "$top" != "${MIND_AGENT:-}" ]; then
      partner_n=$((partner_n + 1))
      case " $partner_names " in
        *" $top "*) : ;;
        *) partner_names="$partner_names $top" ;;
      esac
    else
      self_n=$((self_n + 1))
    fi
  done <<EOF
$staged
EOF
  shown="$(printf '%s' "$staged" | head -12 | tr '\n' ' ')"
  sig="$REPO/agents/${MIND_AGENT:-}/session/commit-refused.json"
  if [ -n "${MIND_AGENT:-}" ] && [ -f "$sig" ] && _ip_refusal_stands "$sig" "$staged"; then
    refusal=" || REFUSED-COMMIT SIGNAL PRESENT at agents/${MIND_AGENT}/session/commit-refused.json -- READ IT FIRST; this defer is almost certainly your own gate-refused commit (g-115-9807)"
  fi
  if [ "$partner_n" -eq 0 ]; then
    printf 'self=%s partner=0 -- the staged set is 100%% SELF-OWNED, so guard-741 is protecting nothing here; the usual cause is your OWN commit refused by a commit-msg gate (g-115-9807). paths: %s%s' \
      "$self_n" "$shown" "$refusal"
  else
    printf 'self=%s partner=%s (%s) -- a partner has unpushed staged work and guard-741 is protecting it; do NOT clear those paths. paths: %s%s' \
      "$self_n" "$partner_n" "${partner_names# }" "$shown" "$refusal"
  fi
}

# Whether the refusal on record ($1) can still be what is staged ($2). Nothing removes the record once the refused work is
# committed, so it counts only while a path that it lists is still staged. One that lists none, or cannot be read, counts.
_ip_refusal_stands() {
  local _py _listed _p
  # shellcheck source=_python_launcher.sh
  source "$SCRIPT_DIR/_python_launcher.sh"
  rt_python_launcher_into _py || _py=python3
  _listed="$($_py -c 'import json, sys
sys.stdout.buffer.write("\n".join(json.load(sys.stdin.buffer)["staged_paths"]).encode())' <"$1" 2>/dev/null)"
  [ -n "$_listed" ] || return 0
  while IFS= read -r _p; do
    case $'\n'"$2"$'\n' in *$'\n'"$_p"$'\n'*) return 0;; esac
  done <<<"$_listed"
  return 1
}

IP_DEFER_STREAK_ALARM="${ITERATION_PUSH_DEFER_STREAK_ALARM:-3}"
case "$IP_DEFER_STREAK_ALARM" in ''|*[!0-9]*) IP_DEFER_STREAK_ALARM=3;; esac

#  (wedge shape B): the paths that made THIS iteration's dirty-defer a
# durable-cross-agent defer, space-separated, or empty. Script-scope on purpose —
# `_heal_defer` is `local` to _selfheal_cross_agent_churn_remerge and the shape is
# needed at the tick site ~350 lines later. Safe because that function is invoked
# as `_selfheal_cross_agent_churn_remerge || _selfheal_rc=$?` in the CURRENT shell
# (verified, not assumed — a subshell call would silently drop every assignment).
_IP_DEFER_DURABLE=""

_ip_streak_file() { printf '%s' "${GITDIR:+$GITDIR/iteration-push-defer-streak}"; }

_ip_defer_streak_reset() {
  local f; f="$(_ip_streak_file)"
  # Both lane markers, or the surviving one silently suppresses the NEXT streak
  # of its shape ( — the defer lane keeps its own marker so a streak
  # that changes shape still escalates).
  { [ -n "$f" ] && rm -f "$f" "${f}-escalated" "${f}-escalated-defer"; } 2>/dev/null || true
}

# Capture WHICH paths conflicted, BEFORE `git merge --abort` destroys the
# evidence (). Every conflict-abort site below logged "investigate
# which store conflicted" and then immediately aborted, discarding the only
# state that could answer it. Measured over 2026-08-01..08-18 on a fleet box: 388
# integrate attempts, 5 conflict events in 4 incidents — and ZERO of them
# attributable to a store, so "agent-ledger conflict count over the window"
# was not measurable AT ALL from this log. The instrument named the question
# and destroyed its own answer one line earlier.
#
# Resolving each path's merge driver in the same breath is the point, not
# decoration: a conflicted path reading `merge=unspecified` IS the driver gap,
# named at the moment it actually bites, which is the one moment it is not a
# guess. `--diff-filter=U` is valid ONLY in the MERGE_HEAD-present shape
# (guard-1985) — every caller is already inside that branch, and the
# empty-result line below keeps a silent probe from reading as "no paths".
_ip_log_conflict_paths() {
  local paths n p drv line=""
  # _ip_merge_upstream reports a merge-tree conflict in IP_CONFLICT_PATHS, with
  # no MERGE_HEAD to probe; a legacy `git merge` conflict leaves MERGE_HEAD.
  if [ "${IP_MERGE_CONFLICT:-0}" = 1 ]; then
    paths="$IP_CONFLICT_PATHS"
  else
    paths="$(git -C "$REPO" diff --name-only --diff-filter=U 2>/dev/null)"
  fi
  if [ -z "$paths" ]; then
    log "conflicted paths: NONE REPORTED — unmerged-path probe came back empty (not the same as 'no conflict'; see guard-1985)"
    return 0
  fi
  n="$(printf '%s\n' "$paths" | grep -c .)"
  while IFS= read -r p; do
    [ -z "$p" ] && continue
    drv="$(git -C "$REPO" check-attr merge -- "$p" 2>/dev/null | sed 's/.*: merge: //')"
    line="${line}${line:+, }${p} (merge=${drv:-unknown})"
  done < <(printf '%s\n' "$paths" | head -12)
  # Name the cap, so a reader resolving by hand knows the list is partial ().
  [ "$n" -gt 12 ] && line="${line}, +$((n - 12)) more not named"
  log "conflicted paths (${n}): ${line}"
}

# _ip_merge_upstream: integrate $UPSTREAM into HEAD. Sets MERGE_OUT, MERGE_RC,
# IP_MERGE_CONFLICT and IP_CONFLICT_PATHS (, from ), and
# IP_HEAD_MOVED when HEAD moved under the merge ().
#
# WHY NOT `git merge`. git checks the working tree for local changes only when
# the merge STARTS. A write that lands while a merge driver runs (the daemon's
# heartbeat append, another session, a test) is then overwritten by the
# checkout, with rc 0 and no message. Measured on git 2.43.0 (one box,
# 2026-10-01) and Git for Windows 2.45.1: a slow driver on one file, an append
# to another 2 s in, and the append was gone after "Merge made by the 'ort'
# strategy".
#
# So the merge is computed OFF the working tree (`merge-tree --write-tree`
# runs every driver against blobs) and landed with `merge --ff-only`, which
# re-checks the tree at that moment and refuses a file written meanwhile.
# The remaining window is the fast-forward's own checkout, not the drivers.
# A conflict leaves NO MERGE_HEAD; callers test _ip_merge_conflicted.
IP_MERGE_CONFLICT=0
IP_CONFLICT_PATHS=""
IP_HEAD_MOVED=""
# : 1 when a merge was ALREADY open (MERGE_HEAD present) as this run's merge step began. That merge is
# another session's (a worker's own-merge resolve window): not this run's to call a conflict and not its to abort.
IP_FOREIGN_MERGE=0
_ip_merge_conflicted() { [ "${IP_MERGE_CONFLICT:-0}" = 1 ] || { [ "${IP_FOREIGN_MERGE:-0}" != 1 ] && [ -f "$GITDIR/MERGE_HEAD" ]; }; }
# _ip_row_loss_guard:  outcome 2. Counts append-only agent-ledger rows that are
# in local ($_head), absent from the merged result ($_tree), and not deleted by the side being
# merged in ($_up): in no merge base, or in only some of them with no non-merge commit of that
# side removing them (), BEFORE the merge commit lands. The 2026-12-14 incident: a
# hold-route landing kept main's blob for six ledgers and left the carrier's 103 appended rows
# out; at this box's next merge of main one merge base (the carrier tip) held the rows and the
# virtual base read their absence as a deletion -- 0 conflicts, silent. This guard counts
# exactly that shape and stops the merge above zero.
# Returns 0 when it REFUSES (a counted loss: MERGE_OUT/MERGE_RC set, caller must not commit);
# returns 1 when the merge may proceed — no counted loss, OR an unreadable blob (logged, not
# blocked, mirroring the hold route's "unreadable is held/reported, never refused on an
# unknown count"), OR no common base to compare against.
_ip_row_loss_guard() {  # $1=head $2=merged_tree $3=upstream_id
  local _head="$1" _tree="$2" _up="$3" _out _rc
  _out="$(python3 "$SCRIPT_DIR/row-loss-guard.py" --repo "$REPO" --head "$_head" \
          --merged-tree "$_tree" --upstream "$_up" 2>&1)"
  _rc=$?
  case "$_rc" in
    3) MERGE_OUT="error: row-loss-guard (g-378-18698) — the merge would drop append-only ledger rows that the incoming side (${_up:0:12}) did not delete:
$_out
— refusing to land the merge commit; will retry next iteration. A hold-route landing left these rows off main: restore each with its declared merge driver, against a merge base that lacks them, before merging."; MERGE_RC=1; return 0;;
    4) log "row-loss-guard: could not count (unreadable) — proceeding; the merge is not stopped on an unknown count (g-378-18698)"; return 1;;
    *) return 1;;
  esac
}
_ip_merge_once() {
  local _head _out _rc _tree _commit _staged _usage _up_id _chk _ctree _err _errf _said _now
  IP_MERGE_CONFLICT=0
  IP_CONFLICT_PATHS=""
  IP_HEAD_MOVED=""
  IP_FOREIGN_MERGE=0
  # : a merge open BEFORE this one starts is not this run's. This step computes its merge off the tree and
  # never leaves a MERGE_HEAD, so one found here belongs to another session. Refuse, touch nothing, and let every caller
  # read IP_FOREIGN_MERGE instead of treating the foreign MERGE_HEAD as a conflict it may abort.
  if [ -f "$GITDIR/MERGE_HEAD" ]; then
    IP_FOREIGN_MERGE=1
    MERGE_OUT="a merge is already open in $REPO (MERGE_HEAD existed before this run's merge): not this run's, so it is left in place and nothing is integrated (g-378-20017)"
    MERGE_RC=2
    return 0
  fi
  _head="$(git -C "$REPO" rev-parse --verify -q HEAD)"
  _ip_untrack_keep "$_head"   # : which untrack candidates are on the disk as this merge starts
  # : resolve the UPSTREAM NAME ONCE, into an id, and use that id
  # everywhere below. The old code passed the name origin/$BRANCH to
  # merge-tree and AGAIN to commit-tree: a fetch landing between the two
  # resolved it a second time, so the merge commit recorded as its second
  # parent a commit the merge never included — and every later correct merge
  # treated that parent's changes as already integrated (omni-3015 finding 2,
  # ZDS-Mind, 2026-10-15: 58 files stranded at an older state on
  # origin/main until a hand repair). The id is what the merge merged; the id
  # is what the commit must record.
  _up_id="$(git -C "$REPO" rev-parse --verify -q "$UPSTREAM")"
  if [ -z "$_up_id" ]; then
    MERGE_OUT="error: $UPSTREAM no longer resolves to a commit — refusing to integrate (g-115-12628); will retry next iteration"
    MERGE_RC=1
  # Before EITHER shape: git replaces an ignored local file UPSTREAM newly tracks, silently.
  else
    _ip_setaside_ignored_overwrites  # : before either merge shape
    # Capture, then match: `-h` exits 129, which pipefail would carry through a
    # pipe into grep and read as "unsupported".
    _usage="$(git -C "$REPO" merge-tree -h 2>&1)"
    if [ -z "$_head" ] || git -C "$REPO" merge-base --is-ancestor "$_head" "$_up_id" 2>/dev/null \
       || [[ "$_usage" != *--write-tree* ]]; then
      # A fast-forward runs no driver. A git without --write-tree (< 2.38) keeps
      # the old merge, window and all.
      MERGE_OUT="$(GIT_TERMINAL_PROMPT=0 git -C "$REPO" merge --no-edit "$_up_id" 2>&1)"
      MERGE_RC=$?
    else
      # `git merge` refuses ANY staged entry before a true merge (guard-741);
      # a fast-forward would carry it along, so refuse here in git's own shape.
      _staged="$(git -C "$REPO" diff --cached --name-only "$_head" 2>/dev/null)"
      if [ -n "$_staged" ]; then
        MERGE_OUT="$(printf 'error: Your local changes to the following files would be overwritten by merge:\n%s\nPlease commit your changes or stash them before you merge.\nAborting' \
          "$(printf '%s\n' "$_staged" | awk '{print "\t" $0}')")"
        MERGE_RC=2
      else
        # The tree id is merge-tree's first STDOUT line. Under 2>&1 a merge driver's
        # stderr (the [_paths] WARN of a checkout with no local-paths.conf) came first
        # and was taken as the tree, so every merge there was refused (,
        # guard-1963). A driver's stdout lands before the id too, so the line must
        # prove to be a tree before anything uses it (guard-4129).
        _errf="$(mktemp 2>/dev/null)" || _errf=""
        _out="$(GIT_TERMINAL_PROMPT=0 git -C "$REPO" merge-tree --write-tree --name-only "$_head" "$_up_id" 2>"${_errf:-/dev/null}")"
        _rc=$?
        _err=""; [ -n "$_errf" ] && { _err="$(cat "$_errf" 2>/dev/null)"; rm -f "$_errf"; }
        _tree="$(printf '%s\n' "$_out" | head -n 1)"
        # git's words for a refusal: stderr first, as 2>&1 printed them, and no trailing
        # newline, so a caller's tail -n 1 still reads the last line.
        _said="$_out"
        if [ -n "$_err" ]; then _said="$_err"; [ -n "$_out" ] && _said="$_said"$'\n'"$_out"; fi
        if [ "$_rc" -eq 1 ]; then
          IP_MERGE_CONFLICT=1
          IP_CONFLICT_PATHS="$(printf '%s\n' "$_out" | sed -n '2,/^$/p' | sed '/^$/d' | LC_ALL=C sort -u)"
          MERGE_OUT="$_said"
          MERGE_RC=1
        elif [ "$_rc" -ne 0 ]; then
          MERGE_OUT="$_said"
          MERGE_RC="$_rc"
        elif [ -z "$_tree" ] || [ "$(git -C "$REPO" rev-parse --verify -q "${_tree}^{tree}" 2>/dev/null)" != "$_tree" ]; then
          MERGE_OUT="error: merge-tree's first stdout line is not a tree id (a merge driver printing to stdout?) — refusing to integrate (g-378-18698); will retry next iteration"
          MERGE_RC=1
        elif _ip_row_loss_guard "$_head" "$_tree" "$_up_id"; then
          : # the guard REFUSED: MERGE_OUT/MERGE_RC set, no commit ( outcome 2)
        elif ! _commit="$(git -C "$REPO" commit-tree "$_tree" -p "$_head" -p "$_up_id" \
                            -m "Merge remote-tracking branch '$UPSTREAM'" 2>&1)"; then
          MERGE_OUT="$_commit"
          MERGE_RC=1
        else
          # : the commit's tree MUST be what merge-tree computed.
          # Re-run the merge against the SAME resolved id and compare: a
          # non-deterministic merge driver (or anything that changed the
          # inputs between the two runs) makes the second tree differ, and
          # landing the commit anyway would record a tree no merge produced.
          # A difference refuses the land and the caller defers.
          _chk="$(git -C "$REPO" merge-tree --write-tree --name-only "$_head" "$_up_id" 2>/dev/null | head -n 1)"
          _ctree="$(git -C "$REPO" rev-parse --verify -q "$_commit^{tree}" 2>/dev/null)"
          if [ -z "$_chk" ] || [ -z "$_ctree" ] || [ "$_chk" != "$_ctree" ]; then
            MERGE_OUT="error: post-commit-tree check (g-115-12628): the new merge commit's tree (${_ctree:-?}) is not what merge-tree of HEAD and $UPSTREAM (${_up_id}) computes (${_chk:-?}) — refusing to land it; will retry next iteration"
            MERGE_RC=1
          else
            # HEAD moved since $_head (another session committed): not a fast
            # forward any more, so this refuses and the caller defers.
            MERGE_OUT="$(GIT_TERMINAL_PROMPT=0 git -C "$REPO" merge --ff-only "$_commit" 2>&1)"
            MERGE_RC=$?
            # : a refusal because HEAD moved is not a dirty tree. The
            # caller must not run the churn self-heal on it: git names no path, so
            # every dirty path would count as blocking and a partner's file that
            # blocks nothing would be restored to HEAD.
            if [ "$MERGE_RC" -ne 0 ]; then
              _now="$(git -C "$REPO" rev-parse --verify -q HEAD)"
              git -C "$REPO" merge-base --is-ancestor "$_now" "$_commit" 2>/dev/null
              [ "$?" -eq 1 ] && IP_HEAD_MOVED="HEAD moved from ${_head:0:12} to ${_now:0:12} while the merge was computed, so the fast-forward to merge commit ${_commit:0:12} (parents ${_head:0:12} and ${_up_id:0:12}) was refused"
            fi
          fi
        fi
      fi
    fi
  fi
  if [ "$MERGE_RC" -ne 0 ]; then
    # git's own words, so the cause can be read from the push log ().
    local _n _l
    _n="$(printf '%s\n' "$MERGE_OUT" | grep -c .)"
    printf '%s\n' "$MERGE_OUT" | sed '/^$/d' | head -n 30 | while IFS= read -r _l; do log "git: | ${_l}"; done
    [ "$_n" -gt 30 ] && log "git: | (+$((_n - 30)) more line(s) not logged)"
  fi
  _ip_untrack_restore "$MERGE_RC"   # : a merge that landed puts back what it removed from the disk
  return 0
}

#  outcome 1: a commit landing between the merge computation and the
# landing no longer leaves the checkout behind. `_ip_merge_once` computes the
# merge off the working tree and lands it with `merge --ff-only`; when another
# session commits in that window the fast-forward refuses and  named
# the shape (IP_HEAD_MOVED). This wrapper retries THAT refusal a bounded number
# of times, recomputing from the NEW HEAD each attempt (the merge is cheap and
# idempotent — merge-tree is pure, commit-tree creates a dangling object until
# the fast-forward lands it, and _ip_untrack_keep/_ip_setaside are
# content-addressed and re-runnable). A persistent racer exhausts the budget and
# the last refusal stands: MERGE_RC non-zero with IP_HEAD_MOVED set, so the
# callers still defer on the head-moved shape (outcome 2), not dirty-defer.
_IP_MERGE_HEAD_MOVED_RETRIES="${ITERATION_PUSH_HEAD_MOVED_RETRIES:-3}"
_ip_merge_upstream() {
  local _attempt=1
  _ip_merge_once
  while [ "$MERGE_RC" -ne 0 ] && [ -n "$IP_HEAD_MOVED" ] && [ "$_attempt" -lt "$_IP_MERGE_HEAD_MOVED_RETRIES" ]; do
    log "head-moved: attempt ${_attempt}/${_IP_MERGE_HEAD_MOVED_RETRIES} refused (${IP_HEAD_MOVED}); recomputing from the new HEAD (g-378-19991)"
    _attempt=$((_attempt + 1))
    _ip_merge_once
  done
  return 0
}

_ip_defer_streak_tick() {  # $1 = shape (dirty-defer | conflict-abort | durable-crossagent-defer | head-moved), $2 = blocking paths
  local f n=0 since="" first="" _rest=""
  # A tick-driven integrate () leaves the streak alone. Its escalation
  # directive prints ONCE per streak, and worker-loop Phase -0.3 is the reader that
  # acts on it; printed into the cron's log instead it would reach no one. The loop's
  # own integrate at its next boundary meets the same blocker and counts it there.
  if [ "${_IP_TICK_HANDOFF:-0}" = 1 ]; then
    log "tick-driven integrate did not land (${1:-unknown}); the defer streak is left to the loop's own integrate"
    return 0
  fi
  f="$(_ip_streak_file)"
  [ -z "$f" ] && return 0
  if [ -f "$f" ]; then
    first="$(head -n 1 "$f" 2>/dev/null || echo "")"
    # 3-field format since : "n since shape" (older 2-field files
    # parse identically — the shape field is simply absent).
    n="${first%% *}"; _rest="${first#* }"; since="${_rest%% *}"
    case "$n" in ''|*[!0-9]*) n=0; since="";; esac
    [ "$since" = "$first" ] && since=""
  fi
  n=$(( n + 1 ))
  [ -z "$since" ] && since="$(date +%Y-%m-%dT%H:%M:%S)"
  printf '%s %s %s\n' "$n" "$since" "${1:-unknown}" >"$f" 2>/dev/null || true
  # --- Repeating-conflict escalation directive () -------------------
  # A conflict-abort is the ONE shape retrying can never clear (the hint below
  # says so), yet every caller of this script is fail-soft — a worker Body ran
  # 85 commits behind on a fleet box retrying an identical conflict every cycle,
  # which CONCEALED the peer fix sitting behind the blocked merge. At the Kth
  # consecutive conflict (default 2), print an explicit caller-facing directive
  # ONCE per streak (marker file keyed on `since`; reset clears it). Fail-open:
  # a marker write failure just re-prints next cycle, which is harmless.
  local IP_CONFLICT_ESCALATE="${ITERATION_PUSH_CONFLICT_ESCALATE:-2}"
  case "$IP_CONFLICT_ESCALATE" in ''|*[!0-9]*) IP_CONFLICT_ESCALATE=2;; esac
  if [ "${1:-}" = "conflict-abort" ] && [ "$n" -ge "$IP_CONFLICT_ESCALATE" ]; then
    local mk="${f}-escalated" prev_since=""
    [ -f "$mk" ] && prev_since="$(head -n 1 "$mk" 2>/dev/null || echo "")"
    if [ "$prev_since" != "$since" ]; then
      local cbehind
      cbehind="$(git -C "$REPO" rev-list --count "$BRANCH..$UPSTREAM" 2>/dev/null || echo '?')"
      log "═══ REPEATING MERGE CONFLICT — ESCALATION REQUIRED (g-306-315) ═══"
      log "The last ${n} integrate attempts since ${since} ALL hit a TRUE content conflict (behind=${cbehind}). Retrying can NEVER clear this and every peer fix stays concealed behind the blocked merge. CALLER MUST ESCALATE NOW: (1) post a coordination-board escalation naming the conflicted path(s) from the merge output above + behind=${cbehind} + this box; (2) worker Body: append an sq-013 observation to spark_capture so the reducer files an Unblock — reducer: file the Unblock directly. Then continue the cycle on local code; do NOT hand-resolve mid-goal and do NOT stop the loop."
      log "Worker Body own-merge remedy (g-115-7446): if the conflicted paths are FRAMEWORK code (not agents/** or .mind-data/**), run 'bash core/scripts/worker-own-merge.sh start' to merge origin/main into your carrier branch. See worker-own-merge.sh header for the full protocol."
      printf '%s\n' "$since" >"$mk" 2>/dev/null || true
    fi
  fi
  # --- Repeating-DEFER escalation directive () ---------------------
  # THE ASYMMETRY THIS CLOSES. A repeating dirty-file DEFER strands the box
  # exactly as a repeating conflict does — retry can never clear it, because the
  # blocking condition is not transient — yet only the conflict lane emitted a
  # caller-facing directive. Measured 2026-08-20: two consecutive defers
  # on a dirty repo-root blocker-gate-overrides.jsonl, 39 commits behind and
  # climbing, ZERO escalation, while origin/main ALREADY CARRIED the fix the box
  # was refusing to integrate. Self-blocking, and silent.
  #
  # The ⚠ streak WARNING below is not a substitute and never was: it starts at
  # 3 (the conflict lane escalates at 2), it re-prints EVERY cycle rather than
  # once per streak, and no caller greps for it — worker-loop Phase -0.3
  # branches on the "— ESCALATION REQUIRED (g-" headline alone. A log line with
  # no consumer is indistinguishable from silence at the layer that matters.
  #
  # DELIBERATELY A SEPARATE HEADLINE FROM THE CONFLICT LANE (guard-2586: a
  # fallback path and a failure path must never emit the same message). The two
  # remedies are opposite — a conflict is hand-resolved, a dirty defer is
  # CLEARED, and for the durable-crossagent sub-shape clearing is the one
  # forbidden action. Callers that want both match the shared "— ESCALATION
  # REQUIRED (g-" tail, which is anchored enough not to collide with prose.
  # Its own marker file too, so a streak that changes shape still escalates the
  # new shape instead of being suppressed by the old one's marker.
  # head-moved is left out: retrying does clear it, and there is no path to name ().
  if [ "${1:-}" != "conflict-abort" ] && [ "${1:-}" != "head-moved" ] && [ "$n" -ge "$IP_CONFLICT_ESCALATE" ]; then
    local dmk="${f}-escalated-defer" dprev=""
    [ -f "$dmk" ] && dprev="$(head -n 1 "$dmk" 2>/dev/null || echo "")"
    if [ "$dprev" != "$since" ]; then
      local dbehind dpaths
      dbehind="$(git -C "$REPO" rev-list --count "$BRANCH..$UPSTREAM" 2>/dev/null || echo '?')"
      dpaths="${2:-}"
      [ -z "$dpaths" ] && dpaths="(not recorded — read the 'git blocked on:' line above)"
      log "═══ REPEATING INTEGRATE DEFER — ESCALATION REQUIRED (g-115-6934) ═══"
      log "The last ${n} integrate attempts since ${since} ALL deferred on the SAME non-transient blocker (shape=${1:-unknown}, behind=${dbehind}). Blocking path(s): ${dpaths}. Retrying can NEVER clear this and every peer fix stays concealed behind the blocked merge — origin may ALREADY carry the fix this box is refusing to integrate. CALLER MUST ESCALATE NOW: (1) post a coordination-board escalation naming those path(s) + behind=${dbehind} + this box; (2) worker Body: append an sq-013 observation to spark_capture so the reducer files an Unblock — reducer: file the Unblock directly. Then continue the cycle on local code. For shape=dirty-defer the remedy is to CLEAR the named path(s), and on a worker Body only that Body can — split them by class: a path under agents/ or .mind-data/ is a SHARED STORE that 'worker-own-merge.sh clear-leftovers' REFUSES to clear (it clears nothing on any such path), so commit exactly those paths pathspec-limited and run 'worker-own-merge.sh start' again (the msg-20261212-185724-zeta-1586 route; g-115-15910); a NON-store leftover (core/**, .claude/**, …) goes through 'bash core/scripts/worker-own-merge.sh clear-leftovers <those non-store paths>' (worker-loop-rare-branches.md, Merge escalation; g-115-16338); for shape=durable-crossagent-defer clearing DESTROYS a partner's unpushed work (g-115-6145) — follow the sanctioned superset-proof procedure in the streak hint below instead."
      printf '%s\n' "$since" >"$dmk" 2>/dev/null || true
    fi
  fi
  if [ "$n" -ge "$IP_DEFER_STREAK_ALARM" ]; then
    local behind ahead _hint
    behind="$(git -C "$REPO" rev-list --count "$BRANCH..$UPSTREAM" 2>/dev/null || echo '?')"
    ahead="$(git -C "$REPO" rev-list --count "$UPSTREAM..$BRANCH" 2>/dev/null || echo '?')"
    # The remedy differs by shape and the two are not interchangeable
    # (guard-1985). Naming dirty-tree causes on a content conflict sends the
    # reader hunting staged entries and dirty files that are not there — and a
    # conflict is the one shape that retrying can NEVER clear on its own.
    _hint="read the defer reason above — YOUR OWN COMMIT REFUSED BY A COMMIT-MSG GATE, which leaves the index staged and defers every push thereafter (g-115-9807; check the staged-set line below and agents/<agent>/session/commit-refused.json), a partner's staged entries (guard-741), index.lock contention, or dirty shared files — and clear it"
    if [ "${1:-}" = "conflict-abort" ]; then
      _hint="this is a TRUE cross-machine content conflict, NOT a dirty tree — a worker Body resolves it with 'bash core/scripts/worker-own-merge.sh start' (g-115-7446; never a bare hand-merge); any other box: resolve it by hand (git merge ${UPSTREAM}) and commit the resolution; retrying alone will never clear it"
    elif [ "${1:-}" = "head-moved" ]; then
      _hint="HEAD moved under the merge, so something else commits in this checkout while the merge is computed — this is not a dirty tree, so clear nothing: see what commits (git reflog), let it finish, and the next integrate lands"
    elif [ "${1:-}" = "durable-crossagent-defer" ]; then
      #  (wedge shape B). The dirty-defer hint above prescribes "clear
      # it", which for THIS shape is the one FORBIDDEN action —  defers
      # precisely to protect a partner's unpushed divergence in an identity file
      # or the learning archive, so clearing destroys exactly what the defer was
      # defending. Three operators on two boxes derived the procedure below by
      # hand because no message anywhere stated it; one box stranded 92 commits.
      # Reaching here also means git has NO commutative driver for the path (the
      #  arm commits those before the defer), so waiting cannot help:
      # nothing between the two refusals will ever resolve it.
      _hint="DURABLE cross-agent file(s) differing from BOTH HEAD and ${UPSTREAM}, with no commutative git merge driver: ${_IP_DEFER_DURABLE:-see the defer line above}. Do NOT clear them — that DISCARDS a partner's unpushed work (g-115-6145) — and do NOT wait, as this shape never self-clears. SANCTIONED PROCEDURE (hand-derived 3x, g-115-6632): prove the local side safe by comparing record-id SETS across local / HEAD / ${UPSTREAM} — safe when local is a SUPERSET, or when the whole delta is one field rolling across a recurring occurrence with local the newer side — then COMMIT the partner file with that proof in the message and let the merge reconcile it. If you cannot prove it, post a coordination-board escalation naming the path(s) and leave the file untouched; never clear on a hunch"
    fi
    log "⚠ INTEGRATE-DEFER STREAK: ${n} consecutive integrate failure(s) (${1:-unknown}) since ${since} — behind=${behind}, ahead=${ahead}. The merge keeps failing, so this box CANNOT push (non-fast-forward) and is stranding (g-115-4484 class; every defer line is persisted in .git/iteration-push.log). ACT NOW: ${_hint}; do NOT wait for the stranded-depth alarm at ${ITERATION_PUSH_BULK_ALARM:-25} commits."
    log "   staged-set evidence: $(_ip_staged_evidence)"
    if [ -n "${MIND_AGENT:-}" ] && [ -d "$REPO/agents/${MIND_AGENT}" ]; then
      local hd="$REPO/agents/${MIND_AGENT}/health"
      # json.dumps DEFAULT separators, never compact: every other writer and
      # re-serializer of this ledger emits that form, so a compact line is
      # rewritten on the claim box and merge=union keeps both twins ().
      { mkdir -p "$hd" && printf '{"ts": "%s", "source": "iteration-push", "event": "integrate_defer_streak", "streak": %s, "since": "%s", "shape": "%s", "behind": "%s", "ahead": "%s"}\n' \
          "$(date +%Y-%m-%dT%H:%M:%S)" "$n" "$since" "${1:-unknown}" "$behind" "$ahead" >>"$hd/$(date +%F).jsonl"; } 2>/dev/null || true
    fi
  fi
  return 0
}

# --- Cross-agent-churn self-heal helper (, per ) ---------
# On a dirty-tree merge REFUSAL (git refuses before starting; MERGE_HEAD absent),
# the deadlock is almost always unstaged cross-agent churn: agents/<other>/*
# files that owncloud re-materialised and iteration-commit's namespace filter
# refuses to commit, overlapping the incoming origin merge. The retry-next-
# iteration path never self-heals because owncloud re-creates the same churn
# every cycle (observed 2026-07-06: alpha framework commits stranded 2+ iters).
#
# This helper narrowly self-heals TWO shapes (all-or-nothing scan first):
#   - agents/<other>/* churn (unstaged tracked-dirty + untracked,
#     --exclude-standard so ignored scratch is out): CLEAR those paths
#     (owncloud re-syncs the sibling's authoritative state next cycle; origin
#     is authoritative). Each clear logs whether the copy was identical to HEAD
#     or the upstream tip; one that was not is first copied under
#     <git-dir>/iteration-push-cleared/, and no copy means no clear. A retry that
#     does not land puts every cleared path back as it was ().
#   - agents/<self>/* churn: COMMIT it via an index-clean + explicit-pathspec
#     + pathspec-limited commit (). Own agent-dir ledgers
#     (changelog.jsonl re-appends on EVERY write) re-dirty between
#     iteration-commit and this merge — and iteration-commit only runs on
#     deep closes at all — so the pre-2249 defer wedged a behind box
#     INDEFINITELY (one box: 15-ahead/53-behind, stable, never resolving).
#     Never cleared (that would discard own work); committed work is
#     preserved in history and pushed.
# Then RETRY the merge once. Returns 0 iff healed+re-merged clean. Returns 1
# (DEFER — caller keeps the current behaviour) for EVERY other shape:
#   - MIND_AGENT unresolved (cannot identify self → cannot scope safely)
#   - guard-741: ANY staged index entry (a CONCURRENT agent's staged cross-agent
#     work — NEVER discard it; defer, exactly as the bare merge already does)
#   - ANY blocking file outside agents/* (core/, world/ — never clear or
#     commit shared work from the push path)
#   - empty blocking set, self-commit failure, or the retry still failing
# FAIL-SOFT throughout (|| true; iteration-push is soft_exit — a bug here can
# only DEFER, never wedge the loop or discard staged work).
# Resolved once: under STORAGE_BACKEND=local the storage root .mind-data/ lives
# INSIDE the repo and is git-tracked, so the agent's own world/meta writes make
# the tree dirty continuously. Under own-cloud world/ and meta/ are external and
# gitignored, so they can never block a merge — which is why this only matters
# for local. Same resolution shape as iteration-commit.sh ().
# THIRD FALLBACK IS LOAD-BEARING ON A FRESH CLONE (). Both config
# sources above are MACHINE-LOCAL: STORAGE_BACKEND is usually unset in a plain
# shell, and .env.local is gitignored by design (per-machine creds/paths), so a
# freshly-cloned repo on a NEW COMPUTER has neither. Without a third source this
# resolver returns "" there, every dirty .mind-data/ path takes the defer branch,
# the merge never runs, the push goes non-fast-forward, and that box strands —
# i.e. the exact failure this self-heal exists to prevent, re-armed on precisely
# the machine most likely to hit it. Verified 2026-07-29: .env.local untracked,
# STORAGE_BACKEND unset in-shell.
# The structural probe needs no config because tracking .mind-data/ IS what
# local-backend MEANS: measured 0 tracked files in the own-cloud repo (dir
# absent entirely) vs 407 in the local one. Ordered last so an explicit setting
# always wins; `head -1` short-circuits the ls-files walk.
#
# THE "cannot produce a false local for own-cloud" CLAIM THAT USED TO SIT HERE
# IS RETIRED (). It rested on "an own-cloud repo keeps world/ and
# meta/ external, so there is nothing under .mind-data/ for git to track", and
# that stopped being true on 2026-07-28 when .mind-data/ became git-tracked on
# own-cloud deployments (see .gitignore's MACHINE-LOCAL note, which even keeps
# world+meta changelog.jsonl deliberately TRACKED). The resolver itself is still
# correct — it returns own-cloud there, which is the truth — but BACKEND STOPPED
# BEING A PROXY FOR TRACKEDNESS, and the classifier below was reading it as one.
# Use _ip_mind_data_tracked() for the "is git responsible for this path" question.
_ip_storage_backend() {
    local v="${STORAGE_BACKEND:-}"
    if [[ -z "$v" && -f "$REPO/.env.local" ]]; then
        v="$(grep -E '^[[:space:]]*STORAGE_BACKEND[[:space:]]*=' "$REPO/.env.local" 2>/dev/null \
             | tail -1 | sed -E 's/^[^=]*=[[:space:]]*//; s/[[:space:]]*#.*$//; s/[[:space:]]*$//')"
    fi
    if [[ -z "$v" ]] && [[ -n "$(git -C "$REPO" ls-files .mind-data 2>/dev/null | head -1)" ]]; then
        v="local"
    fi
    printf '%s' "$v" | tr '[:upper:]' '[:lower:]'
}

# Is git RESPONSIBLE for .mind-data/ in this repo? ()
# This is the question the .mind-data/* classifier arm actually needs, and it is
# NOT the same question as the backend. A path that is gitignored can never be
# dirty (the dirty set comes from `ls-files --others --exclude-standard` plus the
# tracked diff), so if git tracks nothing here the arm is unreachable and this
# returns false harmlessly. If git DOES track it, then a dirty file there is this
# box's own write to a path the repo deliberately backs up — commit it, exactly
# as the local backend already does, rather than deferring forever on it.
# Memoized: the answer cannot change inside one run, and `head -1` short-circuits.
_IP_MD_TRACKED=""
_ip_mind_data_tracked() {
    if [ -z "$_IP_MD_TRACKED" ]; then
        if [ -n "$(git -C "$REPO" ls-files .mind-data 2>/dev/null | head -1)" ]; then
            _IP_MD_TRACKED=yes
        else
            _IP_MD_TRACKED=no
        fi
    fi
    [ "$_IP_MD_TRACKED" = yes ]
}

# --- Blocking-set narrowing () ------------------------------------
# The classifier below is ALL-OR-NOTHING: ONE path outside agents/* (and
# .mind-data/* under the local backend) defers the whole tree. Scanning the
# ENTIRE dirty tree therefore lets a file that has nothing to do with the merge
# veto a heal that would otherwise succeed — and because nothing clears that
# file, the veto repeats EVERY iteration until something unrelated removes it.
# MEASURED 2026-08-01 (a ZDS box): merge-refused every cycle 14:17->16:44 UTC
# (~2.5h / 20+ iterations) with 14 dirty files, only some of which the merge
# actually touched.
#
# git NAMES the blocking set in its refusal message, on TAB-indented lines under
# one of two headers (both shapes measured on a fleet box / bash 5.2.21):
#   error: Your local changes to the following files would be overwritten by merge:
#   error: The following untracked working tree files would be overwritten by merge:
# and nothing else recovers it on this shape — the merge never STARTED, so
# MERGE_HEAD is absent and BOTH `git diff --name-only --diff-filter=U` and
# `git ls-files -u` return EMPTY (verified). guard-1985's probe answers the
# CONFLICT shape, not this REFUSAL shape; do not substitute one for the other.
#
# Format/locale-proof by construction rather than by matching the header text:
# a localized or unexpected message parses to an EMPTY set, and the caller's
# membership test reads empty as "every path blocks" — i.e. exactly the pre-4484
# whole-tree behaviour. The failure direction is therefore always toward today's
# conduct, never toward a wider blast radius.
# awk (not sed/grep -P) for the tab match: POSIX ERE \t is portable across
# gawk/mawk, while sed's \t is GNU-only and grep -P is not universal.
_ip_blocking_paths_from_merge_out() {
  printf '%s\n' "${MERGE_OUT:-}" \
    | awk '/^\t/ { sub(/^\t+/, ""); sub(/[[:space:]]+$/, ""); if (length($0)) print }'
}

# --- Repeated-refusal escalation: see _ip_defer_streak_tick above -----------
#  was implemented CONCURRENTLY by two agents. This half (streak
# counting on the CAUSE rather than the AHEAD>=25 consequence) landed twice;
# the duplicate `_ip_refusal_bump` mechanism was retired here in favour of
# `_ip_defer_streak_tick`, which is strictly better on four axes: it ticks on
# conflict-abort as well as dirty-defer, records `since` and behind/ahead in
# the alarm, writes to the agent health JSONL (a sink the fleet already reads)
# instead of a bespoke ledger, and keeps its state in $GITDIR — which works on
# deployments lacking the core/logs/ ignore rule, where an untracked state file
# would itself have tripped the self-heal defer it is reporting on.
# Two counters over one event would have double-alarmed, so this is subtraction,
# not loss. The surviving half of this goal's work is the blocking-set NARROWING
# above (_ip_blocking_paths_from_merge_out / _ip_blocks), which the other
# implementation does not have and which is the actual wedge fix.

# : prove SEMANTIC identity between two git-resolvable versions of a
# path, so byte-level serialization churn is not mistaken for a partner's work.
#
# WHY THIS EXISTS. Everything below decides between RESTORING a file and
# DEFERRING the merge, and the only predicate it had was "git says this path
# differs". That cannot distinguish a partner's real uncommitted work from
# key-order churn by a re-serializing JSON writer or CRLF churn from a Windows
# box. On an own-cloud fleet the churn case is the common one and it NEVER
# self-clears — the sync layer re-churns the file, so every later iteration
# defers again. Measured on a fleet box 2026-08-10: 3 consecutive defers, 49 commits
# behind, unable to push, on two files whose parsed content was byte-for-byte
# equal to HEAD (672 vs 672 record ids, zero records differing on any field).
#
# Echoes exactly one of: identical | different | unparseable | unavailable.
# `unavailable` means THE COMPARATOR ITSELF DID NOT RUN (no tempfile, or
# python3/semantic_identity.py produced no recognisable verdict) — as opposed to
# `unparseable`, which is the comparator RUNNING and reporting it could not parse
# either side. Both defer, so the fail-safe direction is unchanged; the split
# exists so the defer sites stop ASSERTING a content difference they never
# measured (). guard-2390: a sentinel returned to force a branch must
# never reach a log line as if it were measured data.
# ONLY `identical` licenses a restore. Both other verdicts mean defer, and the
# asymmetry is the whole design: a wrong `different` costs one retried merge,
# a wrong `identical` destroys a partner's uncommitted work permanently.
#
# An EMPTY revspec prefix means the WORKING TREE, which is read from disk — not
# via `git show`, because `git show <path>` resolves a rev/object and does not
# read the worktree at all. Getting that wrong would compare the wrong bytes
# and could license a restore over a file nobody had actually compared.
_ip_semantic_verdict() {
  local _lpfx="$1" _rpfx="$2" _rel="$3" _lf _rf _v
  _lf="$(mktemp 2>/dev/null)" || { echo unavailable; return 0; }
  _rf="$(mktemp 2>/dev/null)" || { rm -f "$_lf"; echo unavailable; return 0; }
  # Both reach the comparator as argv. Under MSYS_NO_PATHCONV=1 (see SCRIPT_DIR at
  # the top) mktemp's /tmp/... names C:\tmp\... to python, which opens neither file
  # and answers `unparseable`: a defer claiming a CONTENT difference nobody measured
  # (; the untrack scan's _tmp is converted for the same reason).
  if command -v cygpath >/dev/null 2>&1; then
    _lf="$(cygpath -m "$_lf" || printf '%s' "$_lf")"; _rf="$(cygpath -m "$_rf" || printf '%s' "$_rf")"
  fi
  _ip_extract_side() {   # $1 = prefix, $2 = destination
    if [ -z "$1" ]; then cat -- "$REPO/$_rel" > "$2" 2>/dev/null
    else git -C "$REPO" show "$1$_rel" > "$2" 2>/dev/null; fi
  }
  # A missing side (added/deleted path) is NOT provably identical -> defer.
  if ! _ip_extract_side "$_lpfx" "$_lf" || ! _ip_extract_side "$_rpfx" "$_rf"; then
    rm -f "$_lf" "$_rf"; echo unparseable; return 0
  fi
  # : equal bytes are the whole proof and need no parser. The comparator
  # below decodes both sides as UTF-8 BEFORE it reaches its own byte short-circuit,
  # so a pair that is byte-identical but not valid UTF-8 came back `unparseable`
  # and a durable file equal to the upstream blob deferred on every cycle.
  if cmp -s -- "$_lf" "$_rf"; then
    rm -f "$_lf" "$_rf"; echo identical; return 0
  fi
  # $SCRIPT_DIR, never "$REPO/core/scripts": $REPO is the repo being PUSHED,
  # which --repo can point anywhere (in tests it is a bare temp clone with no
  # core/ tree at all). Resolving the comparator against the target repo made
  # every verdict `unparseable` -> defer, i.e. the fix silently did nothing.
  _v="$(python3 "$SCRIPT_DIR/semantic_identity.py" \
          "$_lf" "$_rf" --name "$_rel" 2>/dev/null)"
  rm -f "$_lf" "$_rf"
  # An absent/garbled verdict means the comparator itself failed. Fail SAFE —
  # `unavailable` is NOT identical, so every caller still defers exactly as before.
  case "$_v" in identical|different|unparseable) : ;; *) _v=unavailable ;; esac
  echo "$_v"
}

# True only when EVERY supplied path is provably identical between the two
# revspec prefixes. Short-circuits on the first non-identical verdict, so one
# genuinely-modified file in a batch defers the whole batch — which is the
# conservative reading and matches the all-or-nothing shape of the callers.
_ip_all_semantically_identical() {
  local _lpfx="$1" _rpfx="$2"; shift 2
  local _p
  [ "$#" -eq 0 ] && return 1     # nothing proven -> never license a restore
  for _p in "$@"; do
    [ "$(_ip_semantic_verdict "$_lpfx" "$_rpfx" "$_p")" = identical ] || return 1
  done
  return 0
}

# : DURABLE cross-agent state — agent IDENTITY and the learning
# archive. The agents/* arm below restores (tracked) or deletes (untracked)
# anything git names as blocking, with NO content check, at a measured ~1/day
# over 12 days on one box. Both sibling arms already refuse to do that:
# .mind-data/* COMMITS because clearing "would DISCARD encoded knowledge", and
# the shared *) arm clears only on a provable `identical` verdict. This set is
# the third arm's version of that same refusal.
#
# Matched on BASENAME first, deliberately: these names recur at several depths,
# and a path-prefix test would miss the per-record files that are the bulk of
# the archive (5595 experience/ + 488 journal/ files measured on one box).
#
# Deliberately NARROW rather than "every cross-agent file". Deferring instead of
# clearing is not free — / show a permanent stall wearing a
# transient's message when a re-dirtying path defers every iteration. Scoping to
# identity + the archive bounds that risk to files that are rewritten rarely,
# while leaving ordinary cross-agent churn (state.jsonl et al) on the existing
# clear path.
_ip_durable_crossagent() {
  case "${1##*/}" in
    aspirations.jsonl|experience.jsonl|experience-archive.jsonl|journal.jsonl|self.md)
      return 0 ;;
  esac
  case "$1" in
    agents/*/experience/*|agents/*/journal/*) return 0 ;;
  esac
  return 1
}

# : the question the deadlock poses is "who resolves a durable
# cross-agent file that is dirty on a box that does not own it". The answer is
# NOBODY — git does, at the merge, IF a commutative merge driver is configured
# for that path. Then the third option opens: neither CLEAR (destroys the
# partner's divergence, ) nor DEFER (a permanent wedge, since
# iteration-commit.sh's namespace filter correctly refuses the same file and no
# arbiter sits between the two refusals) but COMMIT, and let the driver union
# the records on the way in.
#
# BOTH LEGS ARE LOAD-BEARING. `.gitattributes` is version-controlled so the
# ATTRIBUTE is present in every clone, but the DRIVER lives in `.git/config`,
# which is NOT — it is registered per-clone by install-git-hooks.sh. On a box
# where that never ran, git silently falls back to its default text merge and
# the union guarantee does not exist. Testing the attribute alone would be a
# control that looks live and is not (guard-3130), so both are tested here.
#
# DO NOT substitute coordination_merge.merge_handler_for() for this, which is
# what the filing goal proposed. That is the OWN-CLOUD arbiter and this is a GIT
# decision, and the two disagree: measured 2026-08-17 on a fleet box, merge_handler_for
# registers 1 of the 7 durable cross-agent shapes (aspirations.jsonl) while the
# git driver handles 5 — git-merge-ayoai-ledger.py carries experience.jsonl /
# experience-archive.jsonl / journal.jsonl in its own _JSONL_ID_UNION set BEFORE
# it consults that registry, and agents/*/journal/**/*.md routes to the separate
# ayoai-journal-md section-union driver. Keying on the wrong layer's classifier
# would keep deferring three files git can reconcile commutatively.
#
# self.md and agents/*/experience/*.md are `unspecified` and therefore still
# defer — correctly: an identity file and a per-record document are not
# commutative, and there is nothing to union.
#
# WORST CASE IS STRICTLY BETTER THAN THE STATUS QUO. If the driver cannot merge
# it exits 1 with %A untouched, so git keeps the conflict and the integrate
# aborts — the ordinary, self-announcing "MERGE CONFLICT ... will retry next
# iteration" state, which a human or a later merge can resolve. That replaces a
# dirty file that can be neither cleared nor committed and whose T_recovery is
# INFINITY.
_ip_git_mergeable() {
  local _drv
  _drv="$(git -C "$REPO" check-attr merge -- "$1" 2>/dev/null)"
  _drv="${_drv##*: }"
  case "$_drv" in
    ''|unspecified|unset|text|binary) return 1 ;;
  esac
  [ -n "$(git -C "$REPO" config --get "merge.$_drv.driver" 2>/dev/null)" ]
}

# What clearing one cross-agent path costs (user directive 2026-12-03: a harmless
# clear read as data loss, and an unproven one could not be recovered). Prints the
# push-log line for the path. A copy not provably identical to HEAD or $UPSTREAM is
# first copied under $GITDIR/iteration-push-cleared/<blob id>/ and hash-checked, as
# in the set-aside above (a path re-dirtied with the same bytes every cycle keeps one
# copy). rc 1 means no checked copy exists, so the caller must not clear.
_ip_prepare_clear() {   # $1 = tracked|untracked, $2 = repo-relative path
  local _rel="$2" _verb=restoring _what="uncommitted tracked cross-agent work" _oid _dest
  if [ "$1" = untracked ]; then _verb=removing; _what="untracked cross-agent file"; fi
  if [ ! -e "$REPO/$_rel" ] && [ ! -L "$REPO/$_rel" ]; then
    echo "self-heal: restoring $_rel — deleted here and still in HEAD, nothing lost"
  elif [ "$1" = tracked ] && [ "$(_ip_semantic_verdict "" "HEAD:" "$_rel")" = identical ]; then
    echo "self-heal: $_verb $_rel — identical to HEAD, nothing lost"
  elif [ "$(_ip_semantic_verdict "" "$UPSTREAM:" "$_rel")" = identical ]; then
    echo "self-heal: $_verb $_rel — identical to $UPSTREAM, nothing lost"
  else
    _oid="$(_ip_local_oid "$REPO/$_rel")" && [ -n "$_oid" ] || return 1
    _dest="$GITDIR/iteration-push-cleared/$_oid/$_rel"
    if [ ! -e "$_dest" ] && [ ! -L "$_dest" ]; then
      mkdir -p -- "$(dirname -- "$_dest")" 2>/dev/null && cp -pP -- "$REPO/$_rel" "$_dest" 2>/dev/null
    fi
    [ "$(_ip_local_oid "$_dest")" = "$_oid" ] || { rm -f -- "$_dest" 2>/dev/null; return 1; }
    echo "self-heal: DISCARDING $_what: $_rel — copy kept at $_dest"
  fi
}

# A path's state as one word: the blob id of its raw bytes, or "absent".
_ip_path_state() {
  if [ -e "$1" ] || [ -L "$1" ]; then _ip_local_oid "$1"; else echo absent; fi
}

# The single merge retry both exits of the self-heal share: the end of the heal
# (after a clear or commit) and the staged-only early exit (), so the
# conflict-abort below exists once. rc 0 = landed, 2 = TRUE content conflict
# (aborted cleanly), 1 = still failed.
_ip_selfheal_retry_merge() {
  # Retry the merge ONCE. Reassigns the OUTER MERGE_OUT/MERGE_RC (intentional —
  # the caller's post-helper defer log then reflects the retry outcome).
  _ip_merge_upstream
  if [ "$MERGE_RC" -eq 0 ]; then
    return 0
  fi
  # Retry still failed — TWO distinct shapes, and they need different diagnoses
  # (guard-1985). If MERGE_HEAD exists the retry actually STARTED and hit a true
  # content conflict: the churn WAS healed, so the caller's dirty-defer guidance
  # ("a partner's staged entries / index.lock contention / dirty shared files")
  # names none of the cause, and its companion line explicitly rules OUT the one
  # shape that did occur ("NOT ... cross-agent churn (auto-cleared)"). Signal it
  # separately with rc=2 so the caller ticks the right streak shape and prints
  # the conflict guidance the FIRST-merge path already prints for this shape.
  if _ip_merge_conflicted; then
    _ip_log_conflict_paths
    git -C "$REPO" merge --abort >/dev/null 2>&1 || true
    log "self-heal: churn healed, but the merge retry hit a TRUE content conflict (rc=${MERGE_RC}) — aborted cleanly"
    return 2
  fi
  log "self-heal: merge retry still failed after clearing churn (rc=${MERGE_RC}) — defer"
  return 1
}

_selfheal_cross_agent_churn_remerge() {
  local self="${MIND_AGENT:-}"
  if [ -z "$self" ]; then
    log "self-heal: MIND_AGENT unresolved — cannot scope safely, defer"
    return 1
  fi

  # guard-741: the shared multi-agent index can hold a CONCURRENT agent's STAGED
  # cross-agent files. NEVER discard staged work — if the index has any staged
  # entry, defer (the bare merge already refuses on staged overlap anyway).
  local _staged=() _sp _st_committed=0
  while IFS= read -r -d '' _sp; do _staged+=("$_sp"); done \
    < <(git -C "$REPO" diff --cached --name-only -z 2>/dev/null)
  if [ "${#_staged[@]}" -gt 0 ]; then
    # : this gate is the MEASURED source of the stranding, not the
    # dirty-path arms below. A cross-agent DIRTY file never reaches a defer —
    # it is routed to cross_dirty and restored with `git checkout --`. Measured
    # on a fleet box (.git/iteration-push.log, 1719 lines): 1 of 1 deferred merges
    # came from this gate and 0 from any dirty-path arm, while the cross-agent
    # clearing path fired 12 times and healed.
    #
    # guard-741's INTENT is preserved exactly: never discard a partner's staged
    # work. When every staged entry is provably identical to HEAD there is no
    # partner work in the index to discard — that is proven, not assumed, and
    # anything short of proof still defers.
    if _ip_all_semantically_identical ":" "HEAD:" "${_staged[@]}"; then
      log "self-heal: ${#_staged[@]} staged entr(ies) SEMANTICALLY identical to HEAD — serialization churn, unstaging rather than deferring (g-115-5717)"
      if ! git -C "$REPO" reset -q -- "${_staged[@]}" 2>/dev/null; then
        log "self-heal: unstaging churn-only index entries failed — defer"
        return 1
      fi
    else
      # : a staged entry under THIS agent's own namespace is neither a
      # partner's work (guard-741's subject) nor serialization churn, so no arm
      # admitted it and the gate re-deferred it every iteration (a temp-drain
      # rename staged but never committed stranded a box 6 ahead / 22 behind).
      # Partition by namespace: own entries (agents/<self>/, plus the storage root
      # on the local backend, as the dirty-path arm classifies it) are committed
      # here, pathspec-limited to the EXACT staged paths (never a bare commit,
      # never `git add`), so a partner's racing stage is excluded; everything
      # else keeps the guard-741 defer below, whose wording tests assert
      # (guard-695). --no-renames lists BOTH halves of a staged rename, so the
      # delete half is committed with the add half, and a rename OUT of a
      # partner's namespace still leaves a foreign half that defers.
      local _st_own=() _st_name _st_backend _st_out _st_rc
      _st_backend="$(_ip_storage_backend)"
      while IFS= read -r -d '' _sp; do
        case "$_sp" in
          agents/*)
            _st_name="${_sp#agents/}"; _st_name="${_st_name%%/*}"
            if [ "$_st_name" = "$self" ]; then _st_own+=("$_sp"); fi
            ;;
          .mind-data/*)
            if [ "$_st_backend" = "local" ]; then _st_own+=("$_sp"); fi
            ;;
        esac
      done < <(git -C "$REPO" diff --cached --name-only --no-renames -z 2>/dev/null)
      if [ "${#_st_own[@]}" -gt 0 ]; then
        # : a commit takes the WORKING-TREE copy of each path, so an
        # append-only store that lost rows HEAD holds is repaired, or left out of
        # this commit, exactly as in the dirty-path arm below. A path left out
        # stays staged, so the guard-741 defer that follows still stands.
        local _sg_err _sg_drop _l _kept=()
        _sg_err="$(mktemp)"
        _sg_drop="$(python3 "$SCRIPT_DIR/append-only-stub-guard.py" --repo "$REPO" "${_st_own[@]}" 2>"$_sg_err")"
        while IFS= read -r _l; do [ -n "$_l" ] && log "self-heal: $_l"; done <"$_sg_err"
        rm -f "$_sg_err"
        if [ -n "$_sg_drop" ]; then
          for _sp in "${_st_own[@]}"; do
            grep -qxF -- "$_sp" <<<"$_sg_drop" || _kept+=("$_sp")
          done
          _st_own=("${_kept[@]+"${_kept[@]}"}")
        fi
      fi
      if [ "${#_st_own[@]}" -gt 0 ]; then
        log "self-heal: committing ${#_st_own[@]} STAGED own-namespace path(s) pre-merge — guard-741 protects a partner's staged work, not this agent's own (g-115-9626)"
        # DECLARE THEN ASSIGN (): `local _x="$(cmd)"` would set $? from
        # `local`. No goal id in the subject: goal-claim-commit-gate checks every
        # id in a subject whose scope names none (the dirty-path arm's own note).
        _st_out="$(git -C "$REPO" commit -q -m "chore($self): pre-merge self-namespace churn (staged, iteration-push self-heal)" \
             -- "${_st_own[@]}" 2>&1)"
        _st_rc=$?
        if [ "$_st_rc" -ne 0 ]; then
          # guard-7024: the commit's own output is the real reason (a pre-commit
          # or commit-msg refusal) — LOGGED, never discarded. Nothing is unstaged:
          # these entries were staged before this heal and guard-741 forbids
          # discarding staged work, so a failed heal leaves the index as found.
          log "self-heal: pathspec-limited commit of STAGED own-namespace path(s) failed (rc=${_st_rc}) — defer; the index is left as found (g-115-9626)"
          if [ -n "$_st_out" ]; then
            printf '%s\n' "$_st_out" | while IFS= read -r _hl; do
              log "self-heal:   | ${_hl}"
            done
          else
            log "self-heal:   | (no output at rc=${_st_rc} — a SILENT non-zero; this line is the whole evidence)"
          fi
          return 1
        fi
        _st_committed=1
      fi
      _staged=()
      while IFS= read -r -d '' _sp; do _staged+=("$_sp"); done \
        < <(git -C "$REPO" diff --cached --name-only -z 2>/dev/null)
      if [ "${#_staged[@]}" -gt 0 ]; then
        log "self-heal: staged index entries present — guard-741, defer (never discard partner's staged work)"
        return 1
      fi
    fi
  fi

  # Two blocking categories, cleared by different git verbs:
  #   tracked-dirty (unstaged modify/delete) -> git checkout -- (restore to HEAD)
  #   untracked (--exclude-standard)          -> git clean -fdq -- (remove)
  # Keep them SEPARATE so a mixed pathspec can't make `git checkout` abort on an
  # untracked path and leave the tracked ones un-restored. NUL-delimited reads
  # for space-safe paths; index is already known clean (staged check above).
  local dirty=() untracked=() p
  while IFS= read -r -d '' p; do dirty+=("$p"); done \
    < <(git -C "$REPO" diff --name-only -z 2>/dev/null)
  while IFS= read -r -d '' p; do untracked+=("$p"); done \
    < <(git -C "$REPO" ls-files --others --exclude-standard -z 2>/dev/null)

  local total=$(( ${#dirty[@]} + ${#untracked[@]} ))
  if [ "$total" -eq 0 ]; then
    if [ "$_st_committed" -eq 1 ]; then
      # : the staged own entries WERE the blocker. They are committed,
      # nothing else is dirty, so the only step left is the single merge retry.
      _ip_selfheal_retry_merge
      return $?
    fi
    log "self-heal: no unstaged/untracked files — not a dirty-tree churn shape, defer"
    return 1
  fi

  # The set git NAMED as blocking (). Consulted at exactly the THREE
  # sites below where scanning the whole dirty tree was over-broad — never used
  # to shrink what gets COMMITTED, only what gets VETOED or CLEARED:
  #   veto  (outside agents/*, and .mind-data/* off the local backend): a file
  #         that does not block this merge must not veto a heal that would
  #         otherwise succeed. THIS is the ~2.5h wedge.
  #   clear (agents/<other>/*): clearing discards a sibling's local churn, so
  #         restricting it to what actually blocks is strictly safer than today.
  # Self-namespace and storage-root churn keep being committed IN FULL whether
  # or not git named them — narrowing there would silently undo  /
  # , whose whole point is that own ledger churn re-dirties every tick
  # and must be preserved, not merely unblocked. (Caught by
  # test_selfheal_mixed_self_and_crossagent_heals_both, which is exactly the
  # shape: self churn dirty but NOT named by git.)
  # An unparseable/localized message leaves the set EMPTY, which every site
  # below reads as "treat every path as blocking" — i.e. exactly the pre-4484
  # behaviour, so this can only ever narrow, never widen.
  local -A _blocking=()
  local _blocking_n=0 b
  while IFS= read -r b; do
    [ -n "$b" ] && { _blocking["$b"]=1; _blocking_n=$(( _blocking_n + 1 )); }
  done < <(_ip_blocking_paths_from_merge_out)
  if [ "$_blocking_n" -gt 0 ] && [ "$_blocking_n" -lt "$total" ]; then
    log "self-heal: git named ${_blocking_n} of ${total} dirty path(s) as blocking this merge — the rest neither veto nor get touched (g-115-4484)"
  fi

  # Classify the dirty tree: agents/<self>/* is committed, agents/<other>/* is
  # cleared when it blocks, and a BLOCKING path outside agents/* defers the whole
  # tree untouched (never clear or commit core/world/shared work from the push
  # path). Still all-or-nothing over the CLEAR set — over the blocking set rather
  # than over every file that happens to be dirty.
  #
  # : a defer decided mid-classification RECORDS ITSELF and lets the
  # loop finish, instead of `return 1`-ing on the spot. The six defer arms below
  # used to return immediately, which abandoned every self-namespace path already
  # collected into self_paths — and self_paths is not STAGED until after both
  # loops. So the routine case (a partner's durable store dirty from own-cloud
  # sync) stranded this Body's own ledger churn uncommitted, where it cannot
  # travel on refs/workers/<agent>/<sid> and the reducer never sees it at
  # generalize-down. Measured 2026-08-16: 3 consecutive dirty-defer cycles,
  # behind=17 ahead=6, agents/alpha/{aspirations,changelog,experience}.jsonl
  # uncommitted the whole time while the classifier had correctly collected them.
  #
  # THE DEFER IS NOT WEAKENED — that distinction is the whole design. Recording
  # the defer instead of returning changes WHEN we leave, never WHETHER: the
  # clear-set is still discarded untouched, _heal_defer still returns 1, and
  # 's "never clobber a partner's real divergence" is untouched. Only
  # the independent self-commit, which was already unconditional on the success
  # path, now also runs on the defer path.
  #
  # Collecting the FLAG rather than breaking is load-bearing: `git diff
  # --name-only` is sorted, so whether a self path precedes the blocking partner
  # path is decided by how the agent's own name sorts. Breaking on first defer
  # would fix this for `alpha` and leave `zeta` broken — a correctness property
  # must not depend on the agent's name.
  local rel name
  local self_paths=() cross_dirty=() cross_untracked=() storage_paths=()
  local mergeable_cross=()   # : durable cross-agent paths git can union
  local mergeable_shared=()  # : blocking SHARED paths git can union
  local mergeable_ledger=()  # : partner merge=union ledgers that only append
  local _heal_defer=0
  local _backend; _backend="$(_ip_storage_backend)"
  # blocks(): does git say THIS path blocks the merge? An empty blocking set
  # (unparseable message) answers yes for everything — the pre-4484 behaviour.
  _ip_blocks() { [ "$_blocking_n" -eq 0 ] || [ -n "${_blocking[$1]:-}" ]; }
  for rel in "${dirty[@]}"; do
    case "$rel" in
      agents/*)
        name="${rel#agents/}"; name="${name%%/*}"
        if [ "$name" = "$self" ]; then
          self_paths+=("$rel")                       # commit ALL self churn ()
        elif [ "$_heal_defer" = 0 ] && _ip_blocks "$rel"; then
          # : give DURABLE cross-agent state the same content check the
          # shared *) arm below already applies. `identical` still clears, so
          #  is unregressed; `different` and `unparseable` defer,
          # because `checkout --` restores to HEAD and the uncommitted work is
          # then gone with no recovery path.
          # : the question a clear must answer is "does restoring this
          # discard work?", and after the merge the file carries the INCOMING
          # origin bytes — so local-vs-$UPSTREAM is the deciding comparison, not
          # local-vs-HEAD. Under own-cloud the sync routinely applies locally the
          # exact bytes the pending merge is about to deliver, which is identical
          # to origin and different from the (stale) HEAD: the HEAD-only test
          # then defers forever and the wedge CANNOT self-clear. Measured three
          # times by two operators, and all three were freed by hand-proving the
          # blob equal to origin (2026-08-17: zeta/aspirations.jsonl LOCAL
          # 23 = ORIGIN 23, HEAD 22, byte-identical, wedged 3 cycles at
          # behind=11/ahead=15).
          # Either proof licenses the clear, so this only ever WIDENS the
          # clear set — a file identical to HEAD still clears exactly as
          # /6145 made it, and a file differing from BOTH still
          # defers untouched, which is the property  exists to hold.
          # Capture the two verdicts instead of discarding them: the defer log below
          # must not assert a CONTENT difference when the comparator never ran
          # (, guard-2390). The `{ ...; [ ... ]; }` form preserves the
          # original short-circuit exactly — the $UPSTREAM comparison still runs
          # only when the HEAD one was non-identical.
          _vh=""; _vu=""
          if _ip_durable_crossagent "$rel" \
             && { _vh="$(_ip_semantic_verdict "" "HEAD:" "$rel")"; [ "$_vh" != identical ]; } \
             && { _vu="$(_ip_semantic_verdict "" "$UPSTREAM:" "$rel")"; [ "$_vu" != identical ]; }; then
            # MERGE RESOLUTION 2026-08-18 ( + , resolved on
            # a fleet box). The two fixes landed concurrently on the same block and
            # are COMPLEMENTARY, not competing — they act at different levels of
            # the same conditional, so taking either alone silently drops the
            # other's guarantee:
            #    widened the ENTRY CONDITION — a file byte-identical to
            #     $UPSTREAM is safe to clear (own-cloud routinely applies locally
            #     the exact bytes the pending merge will deliver), so it must not
            #     reach the defer body at all.
            #    added a third DISPOSITION inside the body — of what
            #     still differs from BOTH, anything git holds a configured
            #     commutative driver for is COMMITTED, not deferred.
            # Combined lattice, strictly better than either side alone:
            #   identical to HEAD ....................... clear (/6145)
            #   identical to $UPSTREAM .................. clear ()
            #   differs from both, git-mergeable ........ COMMIT ()
            #   differs from both, not mergeable ........ defer  ()
            # Ordering is load-bearing: the mergeable probe runs BEFORE the defer
            # so the deadlock never forms; see _ip_git_mergeable.
            # : the two `identical` rows CLEAR rather than commit. The
            # merge restores those same bytes one step later, so the clear is
            # content-neutral, whereas a commit would add a partner-namespace commit
            # on every box that races the own-cloud cache. The push-race recovery
            # merge runs this same lattice, so its refusal no longer defers on them.
            if _ip_git_mergeable "$rel"; then
              log "self-heal: DURABLE cross-agent file $rel differs from HEAD and $UPSTREAM, but git has a configured commutative merge driver — COMMIT it, the driver reconciles at the merge (g-115-6572)"
              mergeable_cross+=("$rel"); continue
            fi
            if [ "$_vh" = unavailable ] || [ "$_vu" = unavailable ]; then
              log "self-heal: DURABLE cross-agent file $rel — semantic comparator UNAVAILABLE (HEAD=$_vh, $UPSTREAM=$_vu) — deferring BLIND; no content difference was measured (g-115-6637)"
            else
              log "self-heal: DURABLE cross-agent file $rel differs in CONTENT from BOTH HEAD and $UPSTREAM — defer, never clear (g-115-6145/g-115-6538)"
            fi
            # Record the CAUSE so the streak alarm can name this shape instead of
            # prescribing "clear it" (). Accumulates across paths; the
            # alarm reads it ~350 lines below, in the same shell.
            _IP_DEFER_DURABLE="${_IP_DEFER_DURABLE:+$_IP_DEFER_DURABLE }$rel"
            _heal_defer=1; continue
          fi
          # : a partner's APPEND-ONLY ledger (merge=union:
          # skill-invocations.jsonl, health/*.jsonl) is not durable, so it fell
          # through to the clear below, and `checkout --` destroyed rows its live
          # owner had appended but not yet committed: rows in no commit, so the loss
          # cannot be measured afterwards. One box's push log holds 8 such DISCARDING
          # lines for skill-invocations.jsonl alone (2026-08-14..10-02). git unions
          # these files at the merge, so COMMIT them instead, by exact file like the
          #  arm. `union` is a git BUILT-IN with no merge.<drv>.driver
          # entry, so _ip_git_mergeable cannot see it (the  trap).
          # Only a copy that deletes NOTHING HEAD holds qualifies: a commit must not
          # record a partner's deletion (guard-1848). Any other copy is not plain
          # append churn (a stub left by a failed integrate is the measured case,
          # ) and keeps the clear, which restores HEAD's rows.
          local _drv_c _ns_c _del_c
          _drv_c="$(git -C "$REPO" check-attr merge -- "$rel" 2>/dev/null)"
          if [ "${_drv_c##*: }" = union ] \
             && _ns_c="$(git -C "$REPO" diff --numstat HEAD -- "$rel" 2>/dev/null)"; then
            _del_c="${_ns_c#*$'\t'}"; _del_c="${_del_c%%$'\t'*}"
            if [ "$_del_c" = 0 ]; then
              log "self-heal: cross-agent append-only ledger $rel (merge=union) only appends to HEAD — COMMIT it rather than discard the partner's uncommitted rows (g-115-13621)"
              mergeable_ledger+=("$rel"); continue
            fi
          fi
          cross_dirty+=("$rel")                      # clear ONLY what blocks
        fi
        ;;
      .mind-data/*)
        # Storage root under local backend = THIS agent's own world/meta writes
        # (). COMMIT it like self-namespace churn — never `checkout --`
        # it, which would DISCARD encoded knowledge. Deferring instead is what
        # stranded a live agent: its tree is dirty with .mind-data writes on
        # essentially every tick, so once a second box pushed and a merge became
        # required, the merge deferred every iteration -> no merge -> no push
        # (non-fast-forward) -> 10 unpushed commits and climbing.
        #
        # THE OLD LINE HERE READ "Under own-cloud this arm never fires: world/
        # and meta/ are external and gitignored." That was true when written and
        # is now FALSE — and it is the whole of . Measured on ZDS-Mind
        # (one box, own-cloud, 2026-08-10): .mind-data/ is git-tracked there since
        # 2026-07-28, so world+meta changelog.jsonl / gate-firings.jsonl /
        # aspirations.jsonl / board/coordination.jsonl / tree/_tree.yaml /
        # reasoning-bank.jsonl / retrieval-trace.jsonl DO go dirty — every close
        # phase writes them AFTER iteration-commit staged them. `_backend` is
        # correctly "own-cloud" there, so this arm deferred on EVERY iteration:
        # a permanent stall wearing a transient's message ("retry next
        # iteration" cannot succeed, because the next iteration recreates the
        # condition), and silent, because rc=2 does not fail the loop. Observed
        # five consecutive defers and a drift to ahead-15/behind-5.
        #
        # So gate on TRACKEDNESS, not on the backend that used to imply it.
        # Where .mind-data/ is gitignored (this repo) nothing here is reachable,
        # which makes the added arm a provable no-op rather than a behaviour
        # change. Where it is tracked, committing is what the local backend has
        # always done for the identical shape, and the tracked set is already
        # curated to be merge-safe: the machine-local files that genuinely
        # cannot merge (presence/, history-save-telemetry) were UNTRACKED for
        # exactly that reason, while changelog.jsonl was kept because it routes
        # to merge_append_only_jsonl and reconciled with 0 unique records lost.
        if [ "$_backend" = "local" ] || _ip_mind_data_tracked; then storage_paths+=("$rel")
        elif [ "$_heal_defer" = 0 ] && _ip_blocks "$rel"; then
          log "self-heal: blocking file outside agents/* ($rel) — defer (never clear core/world/shared work)"
          _heal_defer=1; continue
        fi
        ;;
      *)
        if [ "$_heal_defer" = 0 ] && _ip_blocks "$rel"; then
          # : a shared file whose CONTENT is provably identical to
          # HEAD carries nothing to lose, so restoring it discards no work.
          # Only `identical` takes this branch; `different` and `unparseable`
          # both fall through to the defer below, unchanged.
          _vh="$(_ip_semantic_verdict "" "HEAD:" "$rel")"
          if [ "$_vh" = identical ]; then
            log "self-heal: shared file $rel differs from HEAD only by serialization — restoring, not deferring (g-115-5717)"
            cross_dirty+=("$rel")
          else
            # , remedy (b). A BLOCKING shared file that git can merge
            # COMMUTATIVELY is an append-only ledger (a cadence-written roster
            # row), so committing it is provably lossless — the driver unions it
            # on the way in — and it breaks the wedge at its ROOT instead of
            # merely relabelling it. Mirrors the  arm one path-class
            # over, and its "worst case is strictly better" reasoning carries:
            # a driver that cannot merge exits 1 and git keeps the conflict,
            # which is self-announcing, where the status quo is a file that can
            # be neither cleared nor committed and whose T_recovery is INFINITY.
            #
            # THE `union` LEG IS NOT REDUNDANT WITH _ip_git_mergeable AND MUST
            # NOT BE COLLAPSED INTO IT. That helper additionally requires a
            # driver registered in .git/config — correct for CUSTOM drivers,
            # wrong for `union`, which is a git BUILT-IN that is never
            # registered. Measured 2026-09-12 on the exact file from this
            # goal's incident: `git check-attr merge -- core/config/
            # strategic-scan-readings.md` reports `merge: union` while
            # `git config --get merge.union.driver` is EMPTY, so _ip_git_mergeable
            # alone returns FALSE and this arm would never fire. Only
            # ayoai-ledger and ayoai-journal-md are registered on this box.
            #
            # DELIBERATELY NARROW (the goal's own remedy-(c) veto): with no
            # commutative driver the file still defers untouched. Auto-committing
            # a half-finished shared core/ edit is worse than the wedge, so this
            # must never widen to shared files generally.
            local _drv_s
            _drv_s="$(git -C "$REPO" check-attr merge -- "$rel" 2>/dev/null)"
            _drv_s="${_drv_s##*: }"
            if [ "$_drv_s" = union ] || _ip_git_mergeable "$rel"; then
              log "self-heal: blocking shared file $rel outside agents/* is git-commutative (merge=${_drv_s}) — COMMIT it, the driver reconciles at the merge (g-115-9744)"
              mergeable_shared+=("$rel"); continue
            fi
            # Same split as the durable arm: only claim a difference we measured.
            if [ "$_vh" = unavailable ]; then
              log "self-heal: blocking file outside agents/* ($rel) — semantic comparator UNAVAILABLE — deferring BLIND; no content difference was measured (g-115-6637)"
            else
              log "self-heal: blocking file outside agents/* ($rel) — defer (never clear core/world/shared work)"
            fi
            _heal_defer=1; continue
          fi
        fi
        ;;
    esac
  done
  for rel in "${untracked[@]}"; do
    case "$rel" in
      agents/*)
        name="${rel#agents/}"; name="${name%%/*}"
        if [ "$name" = "$self" ]; then
          self_paths+=("$rel")
        elif [ "$_heal_defer" = 0 ] && _ip_blocks "$rel"; then
          # : an UNTRACKED durable cross-agent file has NO HEAD side,
          # so `git clean` destroys it outright — strictly worse than the tracked
          # case, which at least restores a committed version. No semantic
          # verdict is computable (one side does not exist), so defer flatly.
          if _ip_durable_crossagent "$rel"; then
            log "self-heal: DURABLE untracked cross-agent file $rel has no HEAD version — defer, never delete (g-115-6145)"
            _heal_defer=1; continue
          fi
          cross_untracked+=("$rel")
        fi
        ;;
      .mind-data/*)
        if [ "$_backend" = "local" ]; then storage_paths+=("$rel")
        elif [ "$_heal_defer" = 0 ] && _ip_blocks "$rel"; then
          log "self-heal: blocking file outside agents/* ($rel) — defer (never clear core/world/shared work)"
          _heal_defer=1; continue
        fi
        ;;
      *)
        if [ "$_heal_defer" = 0 ] && _ip_blocks "$rel"; then
          log "self-heal: blocking file outside agents/* ($rel) — defer (never clear core/world/shared work)"
          _heal_defer=1; continue
        fi
        ;;
    esac
  done

  # SELF-namespace churn: COMMIT it, never clear, never defer on it
  # (). guard-741/836-safe here because (a) the staged-index check
  # above proved the shared index holds ZERO staged entries, (b) staging is by
  # EXPLICIT self-namespace paths only, and (c) the commit is pathspec-limited
  # to agents/<self>/ — a partner's stage racing in between (a) and the commit
  # is excluded from it. Same namespace scope iteration-commit.sh's filter
  # enforces — NOT a bare `git commit` (which would absorb anything staged).
  # Stage self-namespace AND (local backend only) storage-root churn together;
  # the commit stays pathspec-limited to exactly the namespaces we classified,
  # so a partner's racing stage is still excluded (guard-741/836).
  local _heal_stage=() _heal_spec=()
  [ "${#self_paths[@]}" -gt 0 ]    && { _heal_stage+=("${self_paths[@]}");    _heal_spec+=("agents/$self/"); }
  [ "${#storage_paths[@]}" -gt 0 ] && { _heal_stage+=("${storage_paths[@]}"); _heal_spec+=(".mind-data/"); }
  # : the pathspec here is the EXACT file list, never a namespace dir.
  # The sibling arms can use a directory because they own that namespace; this
  # arm does not own the partner's, so limiting the commit to precisely the
  # paths classified above is what keeps guard-741/836 intact — a partner's
  # stage racing in after classification is still excluded from the commit.
  [ "${#mergeable_cross[@]}" -gt 0 ] && { _heal_stage+=("${mergeable_cross[@]}"); _heal_spec+=("${mergeable_cross[@]}"); }
  # : same EXACT-file-list rule, same reason — this arm does not own
  # the shared namespace either, so the commit may never widen to a directory.
  [ "${#mergeable_shared[@]}" -gt 0 ] && { _heal_stage+=("${mergeable_shared[@]}"); _heal_spec+=("${mergeable_shared[@]}"); }
  # : exact file list again — a partner's ledger is not this arm's namespace.
  [ "${#mergeable_ledger[@]}" -gt 0 ] && { _heal_stage+=("${mergeable_ledger[@]}"); _heal_spec+=("${mergeable_ledger[@]}"); }
  if [ "${#_heal_stage[@]}" -gt 0 ]; then
    # Keep the ORIGINAL wording when there is no storage churn: the 
    # regression tests assert on it, and with storage_paths empty the extended
    # phrasing would also be inaccurate. Only widen the line when the local
    # backend actually contributed storage-root paths.
    if [ "${#storage_paths[@]}" -gt 0 ]; then
      log "self-heal: committing ${#self_paths[@]} self-namespace + ${#storage_paths[@]} storage-root file(s) pre-merge (g-115-2249/g-115-3877)"
    else
      log "self-heal: committing ${#self_paths[@]} SELF-namespace file(s) pre-merge (g-115-2249)"
    fi
    # Emitted as a SEPARATE line, leaving both lines above byte-identical: the
    #  regression tests assert those phrasings as exact substrings
    # (guard-695 — never change a shape test code asserts against).
    if [ "${#mergeable_cross[@]}" -gt 0 ]; then
      log "self-heal: + ${#mergeable_cross[@]} git-mergeable durable cross-agent file(s) committed rather than deferred (g-115-6572)"
    fi
    # A SEPARATE line from the cross-agent one above, not a widened count:
    # the two causes are different and one sentence naming a single cause
    # would lie on the other path (guard-4719).
    if [ "${#mergeable_shared[@]}" -gt 0 ]; then
      log "self-heal: + ${#mergeable_shared[@]} git-commutative SHARED file(s) outside agents/* committed rather than deferred (g-115-9744)"
    fi
    # Its own line again (guard-4719): these used to be DISCARDED, not deferred.
    if [ "${#mergeable_ledger[@]}" -gt 0 ]; then
      log "self-heal: + ${#mergeable_ledger[@]} partner append-only ledger(s) (merge=union) committed rather than discarded (g-115-13621)"
    fi
    # : an append-only store whose working copy LOST rows HEAD holds
    # (the stub a failed integrate leaves) is repaired before staging, or left
    # out of this commit when it cannot be: committing the stub records the
    # deletion, and rows this box never pushed exist nowhere else.
    local _sg_err _sg_drop _p _l _kept=()
    _sg_err="$(mktemp)"
    _sg_drop="$(python3 "$SCRIPT_DIR/append-only-stub-guard.py" --repo "$REPO" "${_heal_stage[@]}" 2>"$_sg_err")"
    while IFS= read -r _l; do [ -n "$_l" ] && log "self-heal: $_l"; done <"$_sg_err"
    rm -f "$_sg_err"
    if [ -n "$_sg_drop" ]; then
      for _p in "${_heal_stage[@]}"; do
        grep -qxF -- "$_p" <<<"$_sg_drop" || _kept+=("$_p")
      done
      while IFS= read -r _p; do [ -n "$_p" ] && _heal_spec+=(":(exclude)$_p"); done <<<"$_sg_drop"
      _heal_stage=("${_kept[@]+"${_kept[@]}"}")
      if [ "${#_heal_stage[@]}" -eq 0 ]; then
        log "self-heal: nothing left to commit after the append-only stub guard — defer"
        return 1
      fi
    fi
    if ! git -C "$REPO" add -- "${_heal_stage[@]}" 2>/dev/null; then
      log "self-heal: git add of self-namespace churn failed — defer"
      return 1
    fi
    # Commit SUBJECT is likewise unchanged when no storage churn was classified
    # ( asserts on it, and it would be inaccurate otherwise).
    local _heal_msg="chore($self): pre-merge self-namespace churn (iteration-push self-heal, g-115-2249)"
    if [ "${#storage_paths[@]}" -gt 0 ]; then
      _heal_msg="chore($self): pre-merge self+storage churn (iteration-push self-heal, g-115-2249/g-115-3877)"
    fi
    if [ "${#mergeable_cross[@]}" -gt 0 ]; then
      _heal_msg="chore($self): pre-merge churn + ${#mergeable_cross[@]} git-mergeable cross-agent ledger(s) (iteration-push self-heal, g-115-6572)"
    fi
    # Only ever WIDENS when this arm actually contributed, so with
    # mergeable_shared empty every subject above stays byte-identical and the
    #  /  substring assertions keep holding (guard-695).
    if [ "${#mergeable_shared[@]}" -gt 0 ]; then
      if [ "${#mergeable_cross[@]}" -gt 0 ]; then
        _heal_msg="chore($self): pre-merge churn + ${#mergeable_cross[@]} git-mergeable cross-agent ledger(s) + ${#mergeable_shared[@]} git-commutative shared ledger(s) (iteration-push self-heal, g-115-6572/g-115-9744)"
      else
        _heal_msg="chore($self): pre-merge churn + ${#mergeable_shared[@]} git-commutative shared ledger(s) (iteration-push self-heal, g-115-9744)"
      fi
    fi
    # APPENDED, so every subject above keeps its asserted text (guard-695). No goal
    # id here: goal-claim-commit-gate checks every id in a subject whose scope names
    # none, so an id that a live session claims would refuse this commit on every
    # OTHER box's heal.
    if [ "${#mergeable_ledger[@]}" -gt 0 ]; then
      _heal_msg="${_heal_msg} + ${#mergeable_ledger[@]} partner union ledger(s) committed, not discarded"
    fi
    # : CAPTURE this commit's output instead of discarding it. `-q`
    # plus `2>/dev/null` threw away the only text that says WHY the commit
    # failed, and the caller's very next line names the dirty CROSS-AGENT paths
    # git listed — so two adjacent log lines read as one causal statement.
    # Measured end to end 2026-09-18 on a fleet box: the real refusal came from a
    # pre-commit hook rejecting ONE line of THIS agent's own untracked
    # experience record, while all three named partner files were provably
    # mergeable (the self-heal says so one line earlier). Integrate deferred
    # 21:04→21:26, behind 4→19, and a HIGH escalation goal was filed against an
    # innocent partner's queue. The misattribution points AWAY from the acting
    # agent — the direction least likely to be checked, and the one whose stated
    # remedy (clear the named path) is destructive on a partner's unpushed work.
    #
    # DECLARE THEN ASSIGN, deliberately: `local _x="$(cmd)"` would set $? from
    # `local`, not from the commit, so the rc this branch keys on would always
    # be 0 and the capture would silently never fire.
    local _heal_out _heal_rc
    _heal_out="$(git -C "$REPO" commit -q -m "$_heal_msg" \
         -- "${_heal_spec[@]}" 2>&1)"
    _heal_rc=$?
    if [ "$_heal_rc" -ne 0 ]; then
      # Unstage what we staged so a failed heal leaves the index as found.
      git -C "$REPO" reset -q -- "${_heal_spec[@]}" 2>/dev/null || true
      log "self-heal: pathspec-limited commit of self-namespace churn failed (rc=${_heal_rc}) — defer. THE FOLLOWING 'merge DEFERRED … git blocked on' LINE IS A SEPARATE STATEMENT: it lists what git called DIRTY, not why THIS commit failed. The reason is quoted immediately below (g-115-10300)."
      if [ -n "$_heal_out" ]; then
        printf '%s\n' "$_heal_out" | while IFS= read -r _hl; do
          log "self-heal:   | ${_hl}"
        done
      else
        log "self-heal:   | (no output at rc=${_heal_rc} — a SILENT non-zero. The refuser printed NOTHING, so this line is the whole evidence: it does NOT establish that a hook was uninvolved (a hook may exit non-zero without printing), and it does NOT license reading the next line as the cause. g-115-10300)"
      fi
      return 1
    fi
  fi

  # : the defer recorded during classification lands HERE — after the
  # self/storage commit above, before the clear below. That position is the
  # entire fix, and both halves of it matter:
  #   AFTER the commit  — self-namespace churn is no longer stranded behind a
  #                       partner file this Body does not own and cannot clear.
  #   BEFORE the clear  — nothing in the clear-set is touched, so the defer is
  #                       exactly as conservative as it was ().
  # Returning 1 keeps the caller's contract identical: it still reports
  # "merge DEFERRED" and still retries the merge next iteration.
  if [ "$_heal_defer" = 1 ]; then
    if [ "${#_heal_stage[@]}" -gt 0 ]; then
      log "self-heal: deferring on cross-agent/shared churn, but ${#_heal_stage[@]} self+storage file(s) were COMMITTED first — not stranded behind the defer (g-115-6373)"
    fi
    return 1
  fi

  local _rs_dir="" _rs_rel=() _rs_was=() _rs_left=()   # , see the retry below
  if [ $(( ${#cross_dirty[@]} + ${#cross_untracked[@]} )) -gt 0 ]; then
    log "self-heal: clearing ${#cross_dirty[@]} tracked + ${#cross_untracked[@]} untracked cross-agent file(s), retrying merge once (g-115-1843)"
    # NAME EVERY DISCARDED PATH (). The count line above was the ONLY
    # record this branch left, which made the single destructive arm of this
    # helper the one arm with no auditable trace. Three independent reasons the
    # loss is otherwise invisible AFTER the fact, all measured 2026-08-13 (zeta,
    # uname -r 6.8.0-137-generic):
    #   1. the discarded content was never committed, so git history cannot show it;
    #   2. this line reported a COUNT and no paths, so the push log cannot either;
    #   3. the goal-record fingerprint of a reverted close (outcome_class survives,
    #      completed_date nulled) SELF-ERASES as soon as the selector re-offers the
    #      goal and it re-executes — which is how  was detected at all.
    # So "did this ever discard a goal queue?" was unanswerable by construction:
    # the branch fired 11 times in 12 days on ONE box, and nothing on disk could
    # say whether any of those 11 took an aspirations.jsonl, an experience archive,
    # a journal, or a self.md — all of which are tracked under agents/* and all of
    # which this arm is eligible to clear. A count cannot answer "what did I lose".
    # Emitted as SEPARATE lines, leaving the count line byte-identical, because
    # test_iteration_push.py asserts that phrase as an exact substring at two sites
    # (guard-695 — never change a shape test code asserts against).
    # Every copy is made before anything is cleared, so a copy that fails defers
    # with the tree untouched (_ip_prepare_clear says what each line means).
    local _cleared_rel _line _lines=()
    if [ "${#cross_dirty[@]}" -gt 0 ]; then
      for _cleared_rel in "${cross_dirty[@]}"; do
        _line="$(_ip_prepare_clear tracked "$_cleared_rel")" \
          || { log "self-heal: could not keep a copy of $_cleared_rel — defer, nothing cleared"; return 1; }
        _lines+=("$_line")
      done
    fi
    if [ "${#cross_untracked[@]}" -gt 0 ]; then
      for _cleared_rel in "${cross_untracked[@]}"; do
        _line="$(_ip_prepare_clear untracked "$_cleared_rel")" \
          || { log "self-heal: could not keep a copy of $_cleared_rel — defer, nothing cleared"; return 1; }
        _lines+=("$_line")
      done
    fi
    # : the one retry below may not land, and then a clear proven
    # "identical to $UPSTREAM" would leave HEAD's OLDER bytes on disk until a later
    # merge brought the newer ones. Copy every path about to be cleared for the
    # length of that retry (the DISCARDING copies above are kept; these are not).
    _rs_dir="$(mktemp -d "$GITDIR/iteration-push-restore.XXXXXX" 2>/dev/null)" \
      || { log "self-heal: cannot make a restore directory — defer, nothing cleared"; return 1; }
    local _h
    for _cleared_rel in "${cross_dirty[@]+"${cross_dirty[@]}"}" "${cross_untracked[@]+"${cross_untracked[@]}"}"; do
      if [ -e "$REPO/$_cleared_rel" ] || [ -L "$REPO/$_cleared_rel" ]; then
        { mkdir -p -- "$(dirname -- "$_rs_dir/$_cleared_rel")" \
            && cp -pP -- "$REPO/$_cleared_rel" "$_rs_dir/$_cleared_rel"; } 2>/dev/null \
          && _h="$(_ip_path_state "$REPO/$_cleared_rel")" && [ -n "$_h" ] \
          && [ "$(_ip_path_state "$_rs_dir/$_cleared_rel")" = "$_h" ] \
          || { rm -rf -- "$_rs_dir"; log "self-heal: could not keep a copy of $_cleared_rel — defer, nothing cleared"; return 1; }
        _rs_was+=(present)
      else
        _rs_was+=(absent)
      fi
      _rs_rel+=("$_cleared_rel")
    done
    for _line in "${_lines[@]}"; do log "$_line"; done
    [ "${#cross_dirty[@]}" -gt 0 ]     && { git -C "$REPO" checkout -- "${cross_dirty[@]}" 2>/dev/null || true; }
    [ "${#cross_untracked[@]}" -gt 0 ] && { git -C "$REPO" clean -fdq -- "${cross_untracked[@]}" 2>/dev/null || true; }
    for _cleared_rel in "${_rs_rel[@]}"; do _rs_left+=("$(_ip_path_state "$REPO/$_cleared_rel")"); done
  fi

  # Retry the merge ONCE (the same retry the staged-only early exit above takes).
  local _rc=0 _i _rel _stay=0
  _ip_selfheal_retry_merge || _rc=$?
  # : a retry that did not land puts nothing back by itself, so do it
  # here. A path whose state changed since the clear (the store sync, another
  # session) holds newer bytes than the copy and stays as it is.
  if [ -n "$_rs_dir" ]; then
    if [ "$_rc" -ne 0 ]; then
      for _i in "${!_rs_rel[@]}"; do
        _rel="${_rs_rel[$_i]}"
        if [ "$(_ip_path_state "$REPO/$_rel")" != "${_rs_left[$_i]}" ]; then
          log "self-heal: merge retry did not land, but $_rel changed again after it was cleared — left as it is now (g-378-20015)"
          continue
        fi
        if [ "${_rs_was[$_i]}" = absent ]; then
          rm -f -- "$REPO/$_rel"
        elif [ -d "$REPO/$_rel" ] || ! { mkdir -p -- "$(dirname -- "$REPO/$_rel")" \
               && mv -f -- "$_rs_dir/$_rel" "$REPO/$_rel"; } 2>/dev/null; then
          log "self-heal: merge retry did not land and $_rel could not be put back — its pre-run copy stays at $_rs_dir/$_rel (g-378-20015)"
          _stay=1
          continue
        fi
        log "self-heal: merge retry did not land — put $_rel back as it was before the clear (g-378-20015)"
      done
    fi
    [ "$_stay" = 1 ] || rm -rf -- "$_rs_dir"
  fi
  return "$_rc"
}

# --- Conflict self-heal () ------------------------------------------
# The self-heal above is reached only when the merge is REFUSED for a dirty tree.
# Since  the merge is computed off the work tree, so a stale COMMITTED
# snapshot of a derived, own-cloud-synced file is reported as a merge-tree
# CONFLICT on the committed blobs first, and the step that would replace the
# snapshot (commit the working copy, which own-cloud sync has already set to
# origin's bytes) was never reached. Measured 2026-10-18/19 on
# agents/<self>/experiential-index.yaml (merge=unspecified): one box aborted 13 of
# 13 real integrates this way (483 behind), a second box 2 of 2, and three more boxes
# before them. Nothing retried differently, so the wedge could not clear.
#
# _ip_conflict_healable_paths: of the paths merge-tree named as conflicted, print
# the ones the self-heal may take: tracked files inside THIS agent's own
# namespace whose working copy exists and differs from the index. Another
# agent's namespace, a path outside agents/, and a conflicted path with no local
# change are real conflicts that committing cannot move: they stay untouched.
_ip_conflict_healable_paths() {
  local self="${MIND_AGENT:-}" p
  [ -n "$self" ] && [ -n "${IP_CONFLICT_PATHS:-}" ] || return 0
  while IFS= read -r p; do
    case "$p" in "agents/$self/"*) ;; *) continue ;; esac
    [ -f "$REPO/$p" ] || continue
    git -C "$REPO" diff --quiet -- "$p" 2>/dev/null || printf '%s\n' "$p"
  done <<< "$IP_CONFLICT_PATHS"
}

# _ip_conflict_selfheal: run the SAME self-heal once for a merge-tree conflict
# that has healable paths. It is reused whole (staged-index veto, pathspec-
# limited self-namespace commit, append-only stub guard, hook-refusal capture,
# single retry) and handed ONLY the healable paths as the blocking set, in git's
# own refusal shape, so a dirty file in a sibling's namespace or outside agents/
# neither vetoes the heal nor gets cleared by it (). No return value:
# MERGE_RC and IP_* are written only by _ip_merge_upstream, so they keep
# describing the ORIGINAL conflict when the heal declined or was refused before
# its retry, and carry the retry's own result when it ran (for a conflict,
# narrower: the healed paths drop out). The caller's branches report what
# remains. MERGE_OUT keeps the synthesized refusal; the conflict branch does
# not read it.
_ip_conflict_selfheal() {
  local _paths _rc=0
  _paths="$(_ip_conflict_healable_paths)"
  [ -n "$_paths" ] || return 0
  log "conflict self-heal: $(printf '%s\n' "$_paths" | grep -c .) of $(printf '%s\n' "$IP_CONFLICT_PATHS" | grep -c .) conflicted path(s) are dirty in agents/${MIND_AGENT:-}/ — a stale committed snapshot is the usual cause; running the churn self-heal once (g-306-595)"
  MERGE_OUT="$(printf 'error: Your local changes to the following files would be overwritten by merge:\n%s\nPlease commit your changes or stash them before you merge.\nAborting' \
    "$(printf '%s\n' "$_paths" | awk '{print "\t" $0}')")"
  _selfheal_cross_agent_churn_remerge || _rc=$?
  if [ "$_rc" -eq 0 ]; then
    log "conflict self-heal: the merge retry landed clean (g-306-595)"
  else
    log "conflict self-heal: did not clear the conflict (self-heal rc=${_rc}); what remains is reported below (g-306-595)"
  fi
}


# _ip_defer_exit: EVERY integrate-deferral seam exits through here, so the worker
# carrier is flushed BEFORE the exit. Routing all three seams (conflict-abort,
# conflict-after-selfheal, dirty-defer) through one helper is the point: the original
# defect was not any one seam but that the push sat below all of them, so a fourth seam
# added later would have stranded the carrier again in exactly the same way.
_ip_defer_exit() {
  if [ "$PUSH_WORKER_REF" = 1 ]; then
    log "--push-worker-ref: integrate deferred, but the carrier is independent of it — pushing anyway"
    _ip_push_worker_ref || true
  fi
  # : the store-regression scan reads watermark..HEAD and needs nothing from the merge,
  # so a box whose integrate keeps conflicting or deferring (where unmerged local commits pile up)
  # is scanned too. It first sat only below this exit, so a wedged box was never scanned.
  _ip_store_regression_check  # defer-exit scan ()
  _ip_experience_reconcile    # likewise reads watermark..HEAD and needs nothing from the merge ()
  soft_exit 1
}

# --- Store-regression scan () -------------------------------------
# A stale whole-file copy committed over newer data removes rows from an
# append-only store, brings archived rows back, rolls counters backward or
# shortens a journal day. Seven commits did it in 30 days (launcher, self-heal and a
# session commit) and only one was known before a replay found the rest.
# store_regression_check.py examines every non-merge commit since the LAST SCAN (a
# watermark in $GITDIR), so a commit this box made itself and one a tick fast-forwarded
# in are both examined, not only the ones this call merged. A tick leaves the scan
# alone, as it leaves the defer streak alone: the directive prints once and only the
# loop's caller acts on it.
# Rules, replay numbers and limits: core/config/rationale/store-regression-check.md
# Fail-open: a check that cannot run says so and never blocks the integrate or the push.
_ip_store_regression_check() {
  local out rc line
  [ "$DRY_RUN" = 1 ] && return 0
  [ "${_IP_TICK_HANDOFF:-0}" = 1 ] && return 0
  if [ ! -f "$SCRIPT_DIR/store_regression_check.py" ]; then
    log "store-regression: store_regression_check.py is not beside this script — skipped, fail-open"; return 0
  fi
  out="$(python3 "$SCRIPT_DIR/store_regression_check.py" --repo "$REPO" --watermark "$_IP_SR_WATERMARK" 2>&1)"; rc=$?
  case "$rc" in
    0|1)
       # Every line, not the first: a clean scan can still carry NOT EXAMINED or WARN lines, and a
       # zero that skipped part of its range must not read as a clean one.
       if [ "$rc" = 1 ]; then
         log "═══ STORE REGRESSION IN COMMITTED HISTORY — ESCALATION REQUIRED (g-115-12657) ═══"
         log "A commit in the range just scanned removes record ids too recent for the archive sweep to have moved (under 30 days old) from an append-only governed store without moving them to its archive, brings archived ids back, rolls raise-only counters backward, or shortens a past-day journal file: the signature of a stale whole-file copy committed over newer data (2026-10-15: 196 experience rows and two journal days). Each FIRE line names the commit, the path and the PARENT the lost data is recoverable from. CALLER MUST ESCALATE NOW: (1) post a coordination-board escalation naming the commit(s) + path(s) + this box (tags store-regression,g-115-12657); (2) worker Body: append an sq-013 observation to spark_capture so the reducer files the restore — reducer: file the Investigate goal directly. Do NOT hand-restore rows, revert or rewrite history mid-goal. Then continue the cycle."
       fi
       printf '%s\n' "$out" | while IFS= read -r line; do [ -n "$line" ] && log "store-regression: ${line#store-regression: }"; done
       return 0;;
    *) log "store-regression: check could not run (rc=${rc}): $(printf '%s' "$out" | tail -n 1) — skipped, fail-open"; return 0;;
  esac
}

# --- Orphan experience .md registration () -------------------------
# A box that does not hold an agent's live runner claim cannot write that agent's experience.jsonl
# (no_claim), so a record written there reaches the claim-holder as an .md file through git and has
# no index row until something makes one. `experience-reconcile.py --post-merge --apply` is that
# step: it registers ONLY the orphan .md files git delivered since the watermark, ONLY for agents
# this box holds the live runner claim for, and never the missing-.md branch. Every gate lives in
# the script (a worker Body is silent there); this wrapper supplies the repo and the base and carries
# the output into the log. Dry-run and the tick leave it alone as they leave the store-regression scan:
# the watermark only moves when a pass examined its whole range, so the loop's next call picks up
# what a tick fast-forwarded in. Detail: core/config/conventions/experience.md
# Fail-open: a script that cannot run says so and never blocks the integrate or the push.
_ip_experience_reconcile() {
  local out rc line
  [ "$DRY_RUN" = 1 ] && return 0
  [ "${_IP_TICK_HANDOFF:-0}" = 1 ] && return 0
  if [ ! -f "$SCRIPT_DIR/experience-reconcile.py" ]; then
    log "experience-reconcile: experience-reconcile.py is not beside this script — skipped, fail-open"; return 0
  fi
  out="$(python3 "$SCRIPT_DIR/experience-reconcile.py" --post-merge --apply --repo "$REPO" --watermark "$_IP_ER_WATERMARK" 2>&1)"; rc=$?
  printf '%s\n' "$out" | while IFS= read -r line; do [ -n "$line" ] && log "experience-reconcile: ${line#experience-reconcile: }"; done
  if [ "$rc" != 0 ]; then
    log "experience-reconcile: could not run (rc=${rc}): $(printf '%s' "$out" | tail -n 1) — skipped, fail-open; the watermark did not move, so the next call retries"
  fi
  return 0
}

# --- Tree-index parse check () ------------------------------------
# One YAML error in <world>/knowledge/tree/_tree.yaml fails tree.py read_tree(), so
# retrieve.sh, on every box that pulls it, and no commit or push gate parsed the file:
# a peer deployment pushed one lone apostrophe in a single-quoted scalar and two boxes'
# retrieval stayed down until a hand fix ~14 minutes later (2026-10-15).
# Runs before the BRANCH push only. The worker carrier ref is exempt on purpose: readers
# do not load it, and a refusal there would strand a Body's commits ().
# check-tree-index-parses.py judges the TIP being pushed and only an index THIS push
# changes, so a commit that fixes the file clears the refusal, and a break origin already
# holds never wedges unrelated work. Returns 0 to go ahead, 1 to refuse.
# Fail-open: a check that cannot run says so and never blocks the push.
# Override: TREE_INDEX_PARSE_OVERRIDE="<why>" in this script's environment (the gate logs it).
_ip_tree_index_gate() {
  local out rc=0 line
  out="$(python3 "$SCRIPT_DIR/check-tree-index-parses.py" --push-range "$UPSTREAM" "$BRANCH" --repo "$REPO" 2>&1)" || rc=$?
  case "$rc" in
    0) printf '%s\n' "$out" | while IFS= read -r line; do [ -n "$line" ] && log "tree-index: ${line#\[check-tree-index-parses\] }"; done
       return 0;;
    1) log "⚠ REFUSING TO PUSH ${BRANCH}: it would deliver a knowledge-tree index the tree readers cannot load (g-115-12629), and retrieve.sh would fail on every box that pulls it. NOTHING WAS PUSHED; this repeats every iteration until the file is fixed and committed."
       printf '%s\n' "$out" | while IFS= read -r line; do [ -n "$line" ] && log "tree-index: ${line#\[check-tree-index-parses\] }"; done
       return 1;;
    *) log "tree-index: parse check could not run (rc=${rc}): $(printf '%s' "$out" | tail -n 1) — NOT refusing, fail-open"; return 0;;
  esac
}

# --- Integrate (merge origin-ahead commits; never rebase, never force) -------
# Without this, the first push from a SECOND machine leaves this machine
# non-fast-forward forever (the 2026-07-03 divergence wedge).
BEHIND="$(git -C "$REPO" rev-list --count "$BRANCH..$UPSTREAM" 2>/dev/null || echo 0)"
case "$BEHIND" in ''|*[!0-9]*) BEHIND=0;; esac
# The tick's push () never integrates (). It was licensed on a 0-behind count
# taken before the claim probe ran, and a fetch that lands while the probe runs moves $UPSTREAM. A
# merge under a running loop is the loop's, as for a rejected push below.
if [ "${_IP_TICK_PUSH:-0}" = 1 ] && [ "$BEHIND" -gt 0 ]; then
  log "ff-only tick: $UPSTREAM is now ${BEHIND} commit(s) ahead of $BRANCH, though this tick counted 0 behind before asking the licence — nothing merged, nothing pushed; the loop's own integrate, or the next tick, takes it from here (g-115-15939)"
  soft_exit 1
fi
if [ "$BEHIND" -gt 0 ]; then
  if [ "$DRY_RUN" = 1 ]; then
    log "dry-run: origin/$BRANCH is ${BEHIND} ahead of local — WOULD merge before pushing"
  else
    log "origin/$BRANCH has ${BEHIND} commit(s) local lacks — integrating (merge --no-edit, never rebase)"
    # : assert the record-aware merge driver is actually REGISTERED on
    # this clone, immediately before the one command that would use it. The
    # driver is written into .git/config by install-git-hooks.sh and git config
    # is NOT version-controlled, so a clone where that never ran has correct
    # .gitattributes pointing at nothing and git silently degrades to its
    # default text merge — which on concurrent tail appends CONFLICTS, i.e.
    # lands straight in the repeating-conflict wedge the block above escalates.
    # Placed HERE rather than at cycle top so it costs nothing on the common
    # already-up-to-date pass (measured 0.16s for 10,116 tracked paths, against
    # a real fetch+merge). ADVISORY — must never block the integrate.
    # --repo "$REPO", never the bare default: REPO honours --repo /
    # ITERATION_PUSH_REPO and can differ from PROJECT_ROOT, and a check that
    # asserted the wrong tree would report OK about a repo it never looked at.
    bash "$SCRIPT_DIR/check-merge-driver-registered.sh" --repo "$REPO" >&2 2>&1 || true
    # : before the FIRST merge, so both it and the self-heal retry see
    # every path UPSTREAM deleted-and-ignores as deleted on both sides.
    _ip_untrack_upstream_ignored_deletions
    _ip_merge_upstream
    # : another session's open merge is neither a conflict to abort nor a dirty tree to heal.
    if [ "${IP_FOREIGN_MERGE:-0}" = 1 ]; then
      log "merge SKIPPED (foreign merge open): ${MERGE_OUT}. Left in place; the next integrate runs once that merge is committed or dropped by its owner (g-378-20017)."
      _ip_defer_exit
    fi
    # : a merge-tree CONFLICT on files dirty in agents/<self>/ gets the
    # churn self-heal once before it is reported (a stale committed snapshot of
    # a derived, own-cloud-synced file otherwise conflicts every cycle). Its rc
    # is not read: MERGE_RC and IP_* say what happened, and the branch below
    # reports any conflict that remains.
    if [ "$MERGE_RC" -ne 0 ] && [ "${IP_MERGE_CONFLICT:-0}" = 1 ]; then
      _ip_conflict_selfheal
    fi
    if [ "$MERGE_RC" -ne 0 ]; then
      # Conflict state left behind? Abort it — the tree must NEVER be left
      # mid-merge for the loop to trip over.
      if _ip_merge_conflicted; then
        _ip_log_conflict_paths
        git -C "$REPO" merge --abort >/dev/null 2>&1 || true
        log "MERGE CONFLICT with $UPSTREAM — aborted cleanly, will retry next iteration."
        log "If this repeats every iteration it is a TRUE cross-machine content conflict (the merge itself conflicted — NOT the dirty-tree defer shape): a worker Body runs 'bash core/scripts/worker-own-merge.sh start' (g-115-7446); any other box resolves manually (git merge $UPSTREAM) or investigates which store conflicted."
        _ip_defer_streak_tick "conflict-abort"
        _ip_defer_exit
      fi
      # Dirty tree — merge refused before starting (MERGE_HEAD absent). Try the
      # narrow cross-agent-churn self-heal (): if the entire blocking
      # set is unstaged agents/<other>/* churn, clear it and retry the merge
      # once. Any other shape (staged entries, self/core/world dirty) DEFERS —
      # exactly the pre-1843 behaviour (log + soft_exit 1). A refusal because
      # HEAD moved is neither, and there is nothing to heal ().
      _selfheal_rc=1
      if [ -z "$IP_HEAD_MOVED" ]; then
        _selfheal_rc=0
        _selfheal_cross_agent_churn_remerge || _selfheal_rc=$?
      fi
      if [ "$_selfheal_rc" -eq 0 ]; then
        log "integrated ${BEHIND} origin commit(s) into $BRANCH (after churn self-heal, g-115-1843/g-115-2249)"
      elif [ "$_selfheal_rc" -eq 2 ]; then
        # The self-heal WORKED and the retry then hit a true content conflict.
        # Same shape the first-merge branch above handles — print the same
        # guidance and tick the same streak shape, or the alarm sends the reader
        # hunting staged entries and dirty shared files that are not there.
        log "MERGE CONFLICT with $UPSTREAM (surfaced by the churn self-heal retry) — aborted cleanly, will retry next iteration."
        log "If this repeats every iteration it is a TRUE cross-machine content conflict (the merge itself conflicted — NOT the dirty-tree defer shape): a worker Body runs 'bash core/scripts/worker-own-merge.sh start' (g-115-7446); any other box resolves manually (git merge $UPSTREAM) or investigates which store conflicted."
        _ip_defer_streak_tick "conflict-abort"
        _ip_defer_exit
      elif [ -n "$IP_HEAD_MOVED" ]; then
        # The first merge, or the self-heal's single retry, lost the race to a commit.
        log "merge REFUSED (head-moved): ${IP_HEAD_MOVED}. This is not a dirty-tree block, so clear nothing; the next integrate merges from the new HEAD (g-378-19943)."
        _ip_defer_streak_tick "head-moved"
        _ip_defer_exit
      else
        # `tail -n 1` lands on git's trailing "Updating <a>..<b>" line, which says
        # nothing about WHY (measured  — every defer in a 4-run repro
        # reported only that). Name the paths git actually blocked on, reusing the
        # set the narrowing above already parses; fall back to the old last-line
        # form when the message is unparseable.
        _defer_paths="$(_ip_blocking_paths_from_merge_out | tr '\n' ' ')"
        [ -z "$_defer_paths" ] && _defer_paths="$(printf '%s' "$MERGE_OUT" | tail -n 1)"
        log "merge DEFERRED (rc=${MERGE_RC}) — git blocked on: ${_defer_paths}"
        log "remaining defer shapes: a partner's staged index entries (guard-741) or dirty core/world/shared files — NOT self churn (auto-committed) or cross-agent churn (auto-cleared); retry next iteration"
        # Count the CAUSE, not the consequence (): this shape re-defers
        # every iteration on its own, so a streak is the earliest reliable signal
        # of a wedge — the stranded-depth alarm below only fires once the backlog
        # has already grown past its cap. The defer line ABOVE names the blocking
        # paths, which is the "read the defer reason above" the alarm points at.
        # : a durable-cross-agent defer and an ordinary dirty-tree
        # defer arrive here identically, but their remedies are OPPOSITE — the
        # dirty-tree hint says "clear it", which for the durable shape destroys a
        # partner's unpushed work. Split them by the cause recorded in the
        # self-heal, not by re-deriving it here.
        # $2 carries the blocking paths into the escalation directive
        # (): re-deriving them on the wedged box is exactly the work
        # the escalation exists to save, and by the time a reader sees it the
        # merge output that named them may be many cycles back in the log.
        if [ -n "${_IP_DEFER_DURABLE:-}" ]; then
          _ip_defer_streak_tick "durable-crossagent-defer" "$_defer_paths"
        else
          _ip_defer_streak_tick "dirty-defer" "$_defer_paths"
        fi
        _ip_defer_exit
      fi
    else
      log "integrated ${BEHIND} origin commit(s) into $BRANCH"
    fi
  fi
fi

# The tick's age-floor push () integrated nothing, so the four steps from here to the push
# decision are the loop's own bookkeeping about an integrate and are the loop's to see: the
# store-regression scan prints its directive where the loop reads it and moves a watermark that is the
# loop's, and the streak is the loop's. A tick consumes none of them, as a tick-driven integrate does not.
if [ "${_IP_TICK_PUSH:-0}" != 1 ]; then
# Integrate did not defer this iteration (merged clean, self-healed, or none
# was needed) — clear the consecutive-failure streak (). Skipped in
# dry-run: nothing was proven, so a real streak must survive it.
[ "$DRY_RUN" = 1 ] || _ip_defer_streak_reset
# : post-merge assert — no tracked path may be covered by an agents/ ignore rule.
# Non-blocking warning: the merge already landed; the next untrack-ahead pass cleans up.
_ip_assert_no_agents_ignored_tracked || true
# : the same point is where a merge that landed upstream's ignore rule
# (this run's, or any other path's) has made untrack-ahead's info/exclude lines
# redundant. Pruned here, before the push decision, so --no-push runs do it too.
[ "$DRY_RUN" = 1 ] || _ip_prune_redundant_excludes
# : examine what landed (and what this box committed) since the last scan.
# Placed before the --no-push exit so the worker loop's own call, which is --no-push,
# is the one that sees the directive. Fail-open and self-skipping (dry-run, tick).
# _ip_defer_exit runs it too: a deferred or conflicted integrate never reaches this line.
_ip_store_regression_check
# : then register the orphan experience .md files that landed since the last pass.
# After the merge on purpose: the files it just delivered are what this step exists to index.
_ip_experience_reconcile
fi   # [ "${_IP_TICK_PUSH:-0}" != 1 ]

# --no-push: the fetch+integrate above IS the whole job. Exit before the push
# decision (). This is the session-start continuity pull for
# local-backend deployments, where git — not S3 — is the sync mechanism, so
# owncloud-pull.sh routes here instead of no-opping. It must not push: a session
# that publishes local state merely by STARTING would make /start a write, which
# breaks reader mode's side-effect-free contract and would surprise an assistant
# session that opened a terminal to look at something.
#
# Placed at the integrate/push seam rather than guarding each push site, so a
# future push branch cannot be added below and silently escape the flag. Exiting
# HERE rather than gating the push call also leaves the stranded-depth alarm, the
# min-commits/max-age thresholds, and the push retry/recovery path completely
# untouched for the loop's normal caller.
#
# Converged from two independent implementations of  (alpha on another
# box, bravo here) that landed the same guard at the same seam — see the merge
# commit for why the duplicate happened.
if [ "$NO_PUSH" = 1 ]; then
  log "--no-push: fetch+integrate complete, skipping push decision"
  soft_exit 0
fi

# --push-worker-ref: the WORKER's carrier (). Deliberately placed at the
# SAME integrate/push seam as --no-push above, for the reason that comment gives:
# the seam is the one place a push mode cannot be added below and silently escape
# the shared-branch guard. This mode exits here too, so it never reaches the
# min-commits / max-age throttle, the stranded-depth alarm, or the shared-branch
# push — none of which apply to a single-writer ref.
#
# WHY THIS IS NOT A VIOLATION OF THE WORKER NO-PUSH RULE: that rule's stated
# rationale is contention on shared store files, so that two Bodies of one agent
# never fight over the same tree. refs/workers/<agent>/<sid> has exactly ONE
# writer by construction — the sid IS the body — so the rationale does not reach
# it. The shared branch remains the reducer's alone; this mode never touches it.
#
# MEASURED ON A REAL WORKER BOX before this was written (uname -r
# 6.8.0-136-generic, 2026-08-08), because the design's own blocking unknowns said
# not to infer either from elsewhere: (1) push credentials — the Mind remote is
# SSH (git@github.com:...), `git ls-remote` rc=0, so the box authenticates; note
# /root/.git-credentials exists but is the HTTPS store for product repos and is
# NOT what authorises this. (2) ref acceptance — a real push of an already-remote
# sha to refs/workers/<agent>/<sid>/probe returned rc=0, was readable back via
# ls-remote, and deleted rc=0 leaving zero residue. Branch protection does not
# reach refs/workers/*. A --dry-run was NOT treated as sufficient: server-side ref
# hooks fire on a real push, so dry-run exercises a different path.
# The push itself lives in _ip_push_worker_ref (defined above the integrate step) so
# that the deferral seams can flush the same carrier through the same code ().
# This block remains the CLEAN-INTEGRATE path: it is what runs when the merge succeeded
# or none was needed.
if [ "$PUSH_WORKER_REF" = 1 ]; then
  if _ip_push_worker_ref; then
    soft_exit 0
  fi
  soft_exit 1
fi

# Commits ahead of origin (shared local ref; agents are the only pushers).
AHEAD="$(git -C "$REPO" rev-list --count "$UPSTREAM..$BRANCH" 2>/dev/null || echo 0)"
case "$AHEAD" in ''|*[!0-9]*) AHEAD=0;; esac   # force numeric
if [ "$AHEAD" -eq 0 ]; then
  log "origin/$BRANCH up to date (0 ahead) — nothing to push"; soft_exit 0
fi

# Age (minutes) of the OLDEST unpushed commit. Feeds BOTH the push throttle
# below and the stranded-depth alarm's duration. Hoisted above the alarm
# (): it used to be derived AFTER it and consumed only by the
# throttle, so the alarm could report "54 commits" but never "6.2 hours" — and
# duration is what separates a busy iteration from a wedge. One box sat at
# AHEAD=54 (more than double the cap) for 6.2h with this alarm firing every
# single iteration and nobody acting on it. The accumulation was NOT silent;
# the count simply did not convey urgency the way an elapsed time does.
AGE_MIN="$(_ip_oldest_unpushed_age_min)"   # the tick's age floor reads the same function ()

# Stranded-depth alarm ( user correction). A push-blocked window
# (read-only deploy key rb-3236/guard-1021, disabled push, repeated fail-soft)
# lets AHEAD grow silently — 121 () then 281 by 2026-07-16, and the
# eventual bulk unwedge push carried a stale store base that transiently
# regressed world/aspirations.jsonl by ~184 goals (). Once depth
# crosses the cap, bang the drum EVERY iteration until it drains: the banner
# lands in iteration-close stdout where the loop LLM must act on it (fix the
# push pipe or notify the user — never let depth keep growing). Alarm only;
# never blocks or defers the push itself.
# BULK_ALARM is set with the other thresholds at the top: the out-of-loop tick reads it too ().
if [ "$AHEAD" -ge "$BULK_ALARM" ]; then
  log "⚠ STRANDED-DEPTH ALARM: ${AHEAD} unpushed commit(s) >= ${BULK_ALARM} on ${BRANCH}, oldest $(( AGE_MIN / 60 ))h$(( AGE_MIN % 60 ))m old — bulk-push side-effect risk (stale store bases, g-115-2362 class). ACT NOW: if pushes are failing, fix the credential/remote (rb-3236/guard-1021); if the INTEGRATE is wedged on a merge conflict that ALSO blocks the push (non-fast-forward), read the integrate log above and resolve it — that is the g-115-4253 shape; if push is deliberately disabled, notify the user of the growing backlog. Do NOT let depth grow to another 281-commit unwedge (g-115-2398)."
fi

# Rate-limit: push only if enough commits accrued OR the oldest is stale enough.
if [ "$AHEAD" -lt "$MIN_COMMITS" ] && [ "$AGE_MIN" -lt "$MAX_AGE_MIN" ]; then
  log "throttled: ${AHEAD} ahead (< ${MIN_COMMITS}) AND oldest unpushed ${AGE_MIN}m old (< ${MAX_AGE_MIN}m) — defer"
  soft_exit 0
fi

# Before the dry-run exit, so a preview never promises a push this check would refuse.
if ! _ip_tree_index_gate; then soft_exit 1; fi

if [ "$DRY_RUN" = 1 ]; then
  log "dry-run: WOULD push ${BRANCH} -> origin (${AHEAD} ahead, oldest ${AGE_MIN}m old)"
  soft_exit 0
fi

log "pushing ${BRANCH} -> origin (${AHEAD} ahead, oldest ${AGE_MIN}m old)"
# GIT_TERMINAL_PROMPT=0: never block on an interactive credential prompt (headless).
# $IP_TMO: bound the network call () — rc=124 lands in the non-race
# branch below and soft_exits, i.e. retry next iteration.
# No --force, ever. Capture combined output for the log summary. Safe to log: an
# https remote is credential-helper-backed (GCM never prints the token) and an
# ssh remote carries no credential in the URL at all. (Corrected 2026-08-26 —
# this comment asserted "the remote is a plain https URL", which is false on
# every ssh-remote box, i.e. most of the fleet.)
PUSH_OUT="$(GIT_TERMINAL_PROMPT=0 $IP_TMO git -C "$REPO" push origin "$BRANCH" 2>&1)"
PUSH_RC=$?
if [ "$PUSH_RC" -eq 0 ]; then
  log "push OK: origin/${BRANCH} now at $(git -C "$REPO" rev-parse --short "$UPSTREAM" 2>/dev/null || echo '?')"
  soft_exit 0
fi

# The tick's age-floor push () never recovers a rejected push: the recovery below MERGES,
# and a merge under a running loop is the loop's. Rejected here means origin moved after this tick's
# fetch, or the loop pushed first; the loop's own integrate, or the next tick, takes it from here.
if [ "${_IP_TICK_PUSH:-0}" = 1 ]; then
  log "ff-only tick: push FAILED (rc=${PUSH_RC}) — nothing was merged; the loop's own integrate, or the next tick, takes it from here: $(printf '%s' "$PUSH_OUT" | tail -n 1)"
  _ip_log_hook_refusal "$PUSH_OUT"
  soft_exit 1
fi

# --- Push-race recovery (, rb-3970 phantom window) -----------------
# A race-shaped rejection here means origin advanced AFTER the fetch/merge
# above — or the THROTTLED fetch used a stale tracking ref, so the integrate
# step saw BEHIND=0 and skipped the merge entirely. "Retry next iteration"
# COMPOUNDS under the throttle: the next run finds FETCH_HEAD fresh, throttles
# again, computes BEHIND against the SAME stale ref, skips the merge, and
# fails the identical push — up to FETCH_INTERVAL_MIN of repeated failures
# while a deep-close commit sits stranded local-only (the goal-status-vs-origin
# phantom window; both 2026-07-18 phantoms rode this shape, and 
# landed first-try via exactly this unthrottled fetch+merge+push sequence).
# Recover ONCE in-invocation: unthrottled fetch -> merge (same safety as the
# integrate step: abort on MERGE_HEAD; a dirty-tree refusal runs that step's
# self-heal once before it defers, ) -> one retry push. Bounded
# (no loop), fail-soft, never forced. Skipped under --no-fetch (recovery needs
# its own fetch). Auth/network failures do NOT match the race signature — an
# immediate retry cannot fix those, so they keep the plain defer below.
# A here-string, not a pipe: under pipefail a grep -q that exits early can read a match as a miss (rb-9258).
if [ "$NO_FETCH" -eq 0 ] && grep -qiE 'non-fast-forward|fetch first|cannot lock ref|\[rejected\]' <<<"$PUSH_OUT"; then
  log "push rejected (race shape) — in-invocation recovery: unthrottled fetch + merge + one retry (g-115-2599)"
  RFETCH_OUT="$(GIT_TERMINAL_PROMPT=0 git -C "$REPO" fetch origin "$BRANCH" 2>&1)"
  RFETCH_RC=$?
  if [ "$RFETCH_RC" -ne 0 ]; then
    log "recovery fetch FAILED (rc=${RFETCH_RC}) — fail-soft, will retry next iteration: $(printf '%s' "$RFETCH_OUT" | tail -n 1)"
    soft_exit 1
  fi
  RBEHIND="$(git -C "$REPO" rev-list --count "$BRANCH..$UPSTREAM" 2>/dev/null || echo 0)"
  case "$RBEHIND" in ''|*[!0-9]*) RBEHIND=0;; esac
  if [ "$RBEHIND" -gt 0 ]; then
    # : under a throttled fetch this is the FIRST merge to see UPSTREAM.
    _ip_untrack_upstream_ignored_deletions
    _ip_merge_upstream
    RMERGE_OUT="$MERGE_OUT"
    RMERGE_RC="$MERGE_RC"
    if [ "$RMERGE_RC" -ne 0 ]; then
      if [ "${IP_FOREIGN_MERGE:-0}" = 1 ]; then
        log "recovery merge SKIPPED (foreign merge open): ${MERGE_OUT}. Left in place; will retry next iteration (g-378-20017)."
        soft_exit 1
      fi
      if _ip_merge_conflicted; then
        _ip_log_conflict_paths
        git -C "$REPO" merge --abort >/dev/null 2>&1 || true
        log "recovery merge CONFLICT with $UPSTREAM — aborted cleanly, will retry next iteration"
        soft_exit 1
      fi
      #  (carrying ): a dirty-tree refusal gets the SAME
      # self-heal the integrate step runs, once. "Churn was already self-healed
      # moments ago" holds only when the first merge ran; under a throttled fetch it
      # did not, so this merge is the first to meet a partner file that own-cloud
      # sync has already rewritten on disk (a durable file byte-identical to the
      # upstream blob is the measured case). Same function, so the same guards and
      # refusals apply: a staged index, or a durable file that differs from HEAD and
      # upstream with no merge driver, still defers untouched. The heal's own single
      # merge retry is the only retry; nothing here loops or forces.
      _selfheal_rc=1
      if [ -z "$IP_HEAD_MOVED" ]; then
        _selfheal_rc=0
        _selfheal_cross_agent_churn_remerge || _selfheal_rc=$?
      fi
      if [ "$_selfheal_rc" -eq 0 ]; then
        log "recovery merge integrated ${RBEHIND} origin commit(s) after the churn self-heal (g-115-10143)"
      else
        if [ "$_selfheal_rc" -eq 2 ]; then
          log "recovery merge CONFLICT with $UPSTREAM (surfaced by the churn self-heal retry) — aborted cleanly, will retry next iteration"
        elif [ -n "$IP_HEAD_MOVED" ]; then
          log "recovery merge REFUSED (head-moved): ${IP_HEAD_MOVED}. Not a dirty-tree block; will retry next iteration (g-378-19943)."
        else
          # The heal's merge retry rewrote MERGE_OUT/MERGE_RC, or left them as the
          # original refusal when it declined first: either way they hold the latest.
          RMERGE_OUT="$MERGE_OUT"
          RMERGE_RC="$MERGE_RC"
          log "recovery merge refused (rc=${RMERGE_RC}) — will retry next iteration: $(printf '%s' "$RMERGE_OUT" | tail -n 1)"
        fi
        soft_exit 1
      fi
    fi
    # : post-merge assert — no tracked path may be covered by an agents/ ignore rule.
    _ip_assert_no_agents_ignored_tracked || true
    _ip_prune_redundant_excludes
  fi
  # The recovery merge moved the tip: a textual merge of two parseable indexes can be unparseable.
  if ! _ip_tree_index_gate; then soft_exit 1; fi
  RPUSH_OUT="$(GIT_TERMINAL_PROMPT=0 $IP_TMO git -C "$REPO" push origin "$BRANCH" 2>&1)"
  RPUSH_RC=$?
  if [ "$RPUSH_RC" -eq 0 ]; then
    log "push-race recovery OK: origin/${BRANCH} now at $(git -C "$REPO" rev-parse --short "$UPSTREAM" 2>/dev/null || echo '?') (${RBEHIND} origin commit(s) integrated in-recovery)"
    soft_exit 0
  fi
  log "push-race recovery FAILED (rc=${RPUSH_RC}) — fail-soft, will retry next iteration: $(printf '%s' "$RPUSH_OUT" | tail -n 1)"
  _ip_log_hook_refusal "$RPUSH_OUT"
  soft_exit 1
fi

# Auth / network / non-race shapes. Fail-soft; retry next iteration. NEVER force.
log "push FAILED (rc=${PUSH_RC}) — fail-soft, will retry next iteration: $(printf '%s' "$PUSH_OUT" | tail -n 1)"
_ip_log_hook_refusal "$PUSH_OUT"
soft_exit 1
