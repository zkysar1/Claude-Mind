#!/usr/bin/env bash
# iteration-commit.sh — Wrap the per-iteration commit ceremony.
#
# Composes a conventional-format commit message from goal-id + title +
# outcome class, stages uncommitted tracked-file changes in the named
# repo, and commits with Co-Authored-By signing the executing agent.
#
# Does NOT push. Does NOT run build/test gates. Those are separate
# concerns (post-execution.md Step 2b.1 owns the build gate; push is
# manual or via a future iteration-push.sh).
#
# Skips on outcome=routine (no changes typical) — exit 0 with no-op.
# Skips on empty git status — exit 0 with no-op.
#
# Origin:  (bravo session-62 auto-commit theme1).

set -euo pipefail

SCRIPT_NAME="iteration-commit.sh"
# py -3 on Windows, python3 elsewhere: never a bare `py -3` (, guard-1098).
source "$(dirname "${BASH_SOURCE[0]}")/_python_launcher.sh"
PYLAUNCH="$(rt_python_launcher)" || PYLAUNCH=python3

usage() {
  cat <<'EOF'
Usage: iteration-commit.sh --goal-id <id> --title "<title>" --outcome <routine|deep> --repo <path>
                           [--type <type>] [--message "<body>"] [--trailer "<line>"]
                           [--dry-run] [-h|--help]

Compose and execute a conventional-format git commit for the current iteration.

Required arguments:
  --goal-id <id>        Goal ID owning these changes (e.g., g-280-02).
  --title "<title>"     Goal title (becomes commit summary, truncated if long).
  --outcome <class>     Outcome class — routine|deep. Routine = no-op.
  --repo <path>         Repo directory to commit in (absolute or relative).

Optional:
  --type <type>         Conventional commit type. Auto-derived from title prefix
                        if absent: Apply:→feat, Fix:→fix, Maintain:→chore,
                        Investigate:→docs, Verify:→test, Idea:→feat, Forge:→feat.
                        Defaults to "chore" if no prefix matches.
  --message "<body>"    Additional commit body (multi-line OK).
  --trailer "<line>"    Append <line> as the message's last line, after the
                        Co-Authored-By line (which stays). For a session told
                        to end commit messages with an attribution line
                        (encode-session Final.5, g-378-19406).
  --dry-run             Print commit message + planned action, do NOT commit.
  --include-untracked   Disable the cross-agent uncommitted-file filter (g-248-87
                        extended for M-status, 38fb983 incident). Despite the
                        flag name (kept for backward compat), the filter covers
                        BOTH untracked (??) and modified (' M', 'MM', 'AM', ' A')
                        status codes. Default: filter ON when MIND_AGENT is set
                        and team-state has claimed_at — uncommitted files at
                        non-agent paths whose mtime predates the committer's
                        claimed_at are skipped (signal: partner WIP captured by
                        the snapshot before this agent took ownership of its
                        goal). Pass this flag for legitimate cross-agent commits
                        (rare) OR when this agent legitimately edited the file
                        more than 5s before calling team-state-update claim.
  --override-stash-overlap <justification>
                        Commit the stash-overlap-filtered files under YOUR
                        signature anyway (g-115-6267). Use when the stash holds
                        YOUR OWN work that a partner stashed to clear the shared
                        tree — the owner-recovery inversion the filter's
                        one-directional premise cannot see (rb-1127 is the
                        partner-work direction; this flag is the committer-work
                        direction). The justification is MANDATORY (empty =>
                        usage error) and is recorded as an AUDIT line on stderr
                        plus the stash_override field in the output JSON, so
                        the recovery is attributable in the audit trail. The
                        stash itself is NEVER dropped by this script — recovery
                        is by re-staging, not by destroying the recovery
                        pointer.
  --session-sid <SID>   Commit ONLY the invoking session's work (g-115-11148). A
                        path outside agents/<agent>/ is staged only when an edit
                        record in agents/<agent>/session/uncommitted-edits.jsonl
                        carries this session id; every other such path is left
                        uncommitted and listed. The agent's own agents/<agent>/
                        churn is committed as usual. A refused commit unstages
                        what this call staged. For a caller with no in_flight
                        goal (encode-session Final.5), where nothing else keeps
                        two sessions of one agent from sweeping each other.
  -h, --help            Show this help.

Behavior:
  - Routine outcome → exit 0 (no-op).
  - Empty git status → exit 0 (no-op).
  - Filters sensitive patterns from staging: .env*, *.key, *.pem,
    credentials*, secrets* (warns + skips matching paths).
  - Routes orphan deletions ("D" in worktree, parent dir missing) via
    git rm --cached --ignore-unmatch (g-280-08).
  - Retries git commit up to 3 times with 1s backoff on transient
    failures (g-280-04 — Windows-specific antivirus/sharing issues).
  - Wraps status→add→commit in $REPO/.iteration-commit-lock/ mkdir mutex
    to prevent cross-agent authorship bleed (g-280-11, rb-356 pattern).
    Configurable via ITERATION_COMMIT_LOCK_WAIT_S (default 30) and
    ITERATION_COMMIT_LOCK_STALE_S (default 30).
  - Namespace filter (g-280-12): drops paths under OTHER agents'
    directories so an agent's iteration-commit never absorbs partner
    files in agent-local namespaces. Discovers agent dirs by scanning
    $REPO/agents/*/self.md. Disabled when $MIND_AGENT is unset OR no agent
    dirs are discovered (test repos, fresh installs). Override the
    filter explicitly with --no-namespace-filter when committing
    legitimate cross-agent edits (rare).
  - Oversize filter (g-378-19263): a file the size gate would refuse
    (check-staged-blob-size.py: 100 MiB or more, or a NEW file of 50 MiB
    or more) is left out and named, also when it sits inside a new
    directory, and the rest of the commit lands. The output JSON lists
    it as oversize_skipped.
  - Co-Authored-By signed with $MIND_AGENT (or "agent" if unset);
    --trailer adds one line after it.
  - Outputs JSON on success: {commit_sha, files_committed, repo}.

Exit codes:
  0 — committed (or no-op for routine/empty)
  1 — usage / validation error
  2 — git operation failed
EOF
}

# --- Arg parsing -------------------------------------------------------------
GOAL_ID=""
TITLE=""
OUTCOME=""
REPO=""
TYPE=""
EXTRA_MSG=""
TRAILER=""
DRY_RUN=0
NO_NAMESPACE_FILTER=0
INCLUDE_UNTRACKED=0
STASH_OVERRIDE=""
SESSION_SID=""
SESSION_SCOPE=0
WORKER_STOP_SCOPE=0

while [[ $# -gt 0 ]]; do
  # One word that starts with "--" is the next option, not a value: `--message
  # --dry-run` committed for real.
  case "$1" in
    --goal-id|--title|--outcome|--repo|--type|--message|--trailer|--override-stash-overlap|--session-sid)
      if [[ "${2:-}" == --* && "$2" != *[[:space:]]* ]]; then
        echo "[$SCRIPT_NAME] ERROR: $1 needs a value, got the option '$2'; nothing was committed" >&2; usage >&2; exit 1
      fi ;;
  esac
  case "$1" in
    --goal-id) GOAL_ID="${2:-}"; shift $(( $# >= 2 ? 2 : 1 )) ;;
    --title) TITLE="${2:-}"; shift $(( $# >= 2 ? 2 : 1 )) ;;
    --outcome) OUTCOME="${2:-}"; shift $(( $# >= 2 ? 2 : 1 )) ;;
    --repo) REPO="${2:-}"; shift $(( $# >= 2 ? 2 : 1 )) ;;
    --type) TYPE="${2:-}"; shift $(( $# >= 2 ? 2 : 1 )) ;;
    --message) EXTRA_MSG="${2:-}"; shift $(( $# >= 2 ? 2 : 1 )) ;;
    --trailer) TRAILER="${2:-}"; shift $(( $# >= 2 ? 2 : 1 )) ;;
    --dry-run) DRY_RUN=1; shift ;;
    --no-namespace-filter) NO_NAMESPACE_FILTER=1; shift ;;
    --include-untracked) INCLUDE_UNTRACKED=1; shift ;;
    --override-stash-overlap) STASH_OVERRIDE="${2:-}"; shift $(( $# >= 2 ? 2 : 1 )) ;;
    --session-sid) SESSION_SID="${2:-}"; SESSION_SCOPE=1; shift $(( $# >= 2 ? 2 : 1 )) ;;
    --worker-stop) WORKER_STOP_SCOPE=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "[$SCRIPT_NAME] ERROR: unknown arg '$1'" >&2; usage >&2; exit 1 ;;
  esac
done

# --- Validation --------------------------------------------------------------
if [[ -z "$GOAL_ID" || -z "$TITLE" || -z "$OUTCOME" || -z "$REPO" ]]; then
  echo "[$SCRIPT_NAME] ERROR: missing required flag(s): --goal-id, --title, --outcome, --repo are all required" >&2
  usage >&2
  exit 1
fi

if [[ "$OUTCOME" != "routine" && "$OUTCOME" != "deep" ]]; then
  echo "[$SCRIPT_NAME] ERROR: --outcome must be 'routine' or 'deep' (got '$OUTCOME')" >&2
  exit 1
fi

# --session-sid must never degrade to a whole-tree commit: that sweep is the
# defect it exists to prevent (). An empty id or an unbound agent is
# an error, not a fallback.
if [[ $SESSION_SCOPE -eq 1 ]]; then
  if [[ -z "$SESSION_SID" ]]; then
    echo "[$SCRIPT_NAME] ERROR: --session-sid was given an empty session id (is \$MIND_SID set in this shell?). Refusing to fall back to a whole-tree commit, which would sweep other sessions' uncommitted edits (g-115-11148)." >&2
    exit 1
  fi
  if [[ -z "${MIND_AGENT:-}" ]]; then
    echo "[$SCRIPT_NAME] ERROR: --session-sid needs MIND_AGENT to find this agent's edit records (agents/<agent>/session/uncommitted-edits.jsonl)." >&2
    exit 1
  fi
fi

# Worker-stop guard (). A stop/flush commit carries a synthetic
# --goal-id (worker-stop) and MUST NOT sweep the whole dirty tree: that is how
# a9448042c9 carried 's unfinished owncloud_backend.py change (22 red
# tests) onto origin/main via merge 17c18f859b. When --worker-stop is set WITHOUT
# --session-sid, staging is restricted to this agent's own g-* diary work: a path
# is staged only when the execution diary ties it to a g-* goal. A path the diary
# does not name is left uncommitted and listed, never swept. With no diary-named
# dirty path at all, the commit refuses (nothing of this unit's is ready to ship).
if [[ $WORKER_STOP_SCOPE -eq 1 && $SESSION_SCOPE -eq 0 ]]; then
  if [[ -z "${MIND_AGENT:-}" ]]; then
    echo "[$SCRIPT_NAME] ERROR: --worker-stop needs MIND_AGENT to find this agent's diary (agents/<agent>/session/execution-diary.jsonl)." >&2
    exit 1
  fi
  declare -A worker_stop_paths=()
  ws_log="$REPO/agents/$MIND_AGENT/session/execution-diary.jsonl"
  if [[ -f "$ws_log" ]]; then
    while IFS= read -r ws_path; do
      # CR strip, as in the log readers below: print on Windows ends lines \r\n.
      ws_path="${ws_path%$'\r'}"
      [[ -z "$ws_path" ]] && continue
      worker_stop_paths["$ws_path"]=1
    done < <(XAGENT_SCRIPTS="$REPO/core/scripts" XAGENT_ROOT="$REPO" WS_LOG="$ws_log" $PYLAUNCH - <<'PYEOF' || true
import json, os, re, sys
sys.path.insert(0, os.environ.get("XAGENT_SCRIPTS", ""))
try:
    from _cross_agent_attribution_filter import _normalize_rel_path
except Exception:
    def _normalize_rel_path(p, root):
        return p
proot = os.environ.get("XAGENT_ROOT", "")
# A g-* goal id, anywhere in the diary entry. The worker-stop flush's own goal-id
# (worker-stop) never matches, so it cannot pull paths in.
GOAL_RE = re.compile(r"\bg-\d[\w-]*\b")
paths = set()
try:
    with open(os.environ.get("WS_LOG", ""), "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not (isinstance(entry, dict)):
                continue
            # Collect every g-* id this entry names (goal_id field + content text).
            ids = set()
            gid = entry.get("goal_id") or ""
            if isinstance(gid, str) and GOAL_RE.fullmatch(gid.strip()):
                ids.add(gid.strip())
            content = entry.get("content") or ""
            if isinstance(content, str):
                for m in GOAL_RE.finditer(content):
                    ids.add(m.group(0))
            if not ids:
                continue
            # A diary entry that names a g-* goal: treat its file field (if any)
            # as a path this unit's work touched, and ALSO scan the content for
            # path-like tokens (e.g. "changed core/scripts/foo.py") so a stop
            # flush can commit the file its unit actually edited.
            fp = entry.get("file")
            if isinstance(fp, str) and fp:
                paths.add(_normalize_rel_path(fp, proot))
            for m in re.finditer(r"(?:core|\.claude|agents|world|meta)/[\w./-]+", content):
                paths.add(_normalize_rel_path(m.group(0), proot))
except OSError:
    pass
for p in sorted(paths):
    print(p)
PYEOF
)
  fi
  if [[ ${#worker_stop_paths[@]} -eq 0 ]]; then
    echo "[$SCRIPT_NAME] ERROR: --worker-stop with no --session-sid found no dirty path this agent's execution diary ties to a g-* goal, so there is nothing of this unit's to ship. Refusing a whole-tree sweep (g-378-18178: a9448042c9 carried an unfinished change onto origin/main). Commit the unit's own paths by pathspec, or pass --session-sid to scope to the invoking session." >&2
    exit 1
  fi
  echo "[$SCRIPT_NAME] INFO: --worker-stop scoping to ${#worker_stop_paths[@]} diary-named path(s) for agent $MIND_AGENT (g-378-18178). A dirty path outside this set is left uncommitted, not swept." >&2
fi

if [[ ! -d "$REPO" ]]; then
  echo "[$SCRIPT_NAME] ERROR: --repo '$REPO' is not a directory" >&2
  exit 1
fi

# -e, not -d: a linked git WORKTREE has a .git FILE (gitdir pointer). With -d a
# chat stop in a worktree skipped its commit here and exited 0, which
# stop-closeout.py read as "nothing left to commit" while the edits sat
# uncommitted (RSI desk, 2026-12-16; same shape as seed-verify.sh check 4).
if [[ ! -e "$REPO/.git" ]]; then
  # Soft-skip when the repo isn't a git work tree (Phase 2.2 packaging
  # cleanup, 2026-05-17). The framework is designed to function without
  # git — only the iteration audit trail, pre-commit gates, post-commit
  # daemon recycle, and cross-agent change attribution are lost. State
  # update / encoding / reflection / aspiration management are
  # git-independent. Returns exit 0 so the calling loop continues.
  # check-prerequisites.sh surfaces the git warning at /start time so
  # the user sees the capability loss explicitly.
  echo "[$SCRIPT_NAME] git not available — iteration commit skipped (audit trail disabled; loop continues)" >&2
  exit 0
fi

# --- Routine skip ------------------------------------------------------------
if [[ "$OUTCOME" == "routine" ]]; then
  echo "[$SCRIPT_NAME] skip: outcome=routine (no commit by design)"
  exit 0
fi

# --- Agent identity (needed by lock holder + commit signature) ---------------
agent_name="${MIND_AGENT:-agent}"

# --- Cross-agent serialization lock (, rb-356) -----------------------
# Wraps the status→parse→add→commit critical section in a mkdir-based mutex.
# Without this, two agents racing to commit can each include the partner's
# still-uncommitted files in their staged_files array (zeta investigation
#  measured 56% bleed rate in last-24h multi-agent commits).
# git's native .git/index.lock serializes add+commit but does NOT cover the
# status-snapshot step — that's the bleed window this lock closes.
#
# Pattern mirrors precompact-serialize.sh / .autocompact-serialize-lock/ —
# see core/scripts/lock-symmetry-lint.sh for the release-predicate-symmetry
# guard. The trap below pairs with the explicit `rm -rf` in stale recovery.
LOCK_DIR="$REPO/.iteration-commit-lock"
LOCK_HOLDER="$LOCK_DIR/holder"
LOCK_TIMESTAMP_FILE="$LOCK_DIR/timestamp"
LOCK_STALE_S="${ITERATION_COMMIT_LOCK_STALE_S:-30}"
LOCK_MAX_WAIT_S="${ITERATION_COMMIT_LOCK_WAIT_S:-30}"
LOCK_TICK_S=1

# Pre-acquire stale cleanup (handles crashed-script case)
if [[ -d "$LOCK_DIR" ]]; then
  holder_ts=$(cat "$LOCK_TIMESTAMP_FILE" 2>/dev/null || echo 0)
  now_ts=$(date +%s)
  if [[ $((now_ts - holder_ts)) -gt $LOCK_STALE_S ]]; then
    holder_name=$(cat "$LOCK_HOLDER" 2>/dev/null || echo "?")
    echo "[$SCRIPT_NAME] WARN: stale lock detected (age $((now_ts - holder_ts))s, holder=$holder_name), forcing release" >&2
    rm -rf "$LOCK_DIR" 2>/dev/null || true
  fi
fi

# Acquire with bounded backoff. Use `if mkdir` form (not `while ! mkdir`) so
# core/scripts/lock-symmetry-lint.py picks up the ACQUIRE site — its regex
# matches `mkdir` or `if mkdir`, not `while ! mkdir`.
lock_waited=0
lock_acquired=0
while [[ $lock_waited -le $LOCK_MAX_WAIT_S ]]; do
  if mkdir "$LOCK_DIR" 2>/dev/null; then
    lock_acquired=1
    break
  fi
  sleep "$LOCK_TICK_S"
  lock_waited=$((lock_waited + LOCK_TICK_S))
  # Re-check staleness mid-wait (holder may have crashed while we waited)
  if [[ -d "$LOCK_DIR" ]]; then
    holder_ts=$(cat "$LOCK_TIMESTAMP_FILE" 2>/dev/null || echo 0)
    now_ts=$(date +%s)
    if [[ $((now_ts - holder_ts)) -gt $LOCK_STALE_S ]]; then
      holder_name=$(cat "$LOCK_HOLDER" 2>/dev/null || echo "?")
      echo "[$SCRIPT_NAME] WARN: stale lock detected mid-wait (age $((now_ts - holder_ts))s, holder=$holder_name), forcing release" >&2
      rm -rf "$LOCK_DIR" 2>/dev/null || true
    fi
  fi
done
if [[ $lock_acquired -eq 0 ]]; then
  echo "[$SCRIPT_NAME] ERROR: failed to acquire lock after ${LOCK_MAX_WAIT_S}s in $REPO" >&2
  exit 2
fi

# Lock acquired — record holder, register release trap, start liveness refresher.
# The holder is a per-run token, NOT the agent name (): the exit trap
# and the refresher below both need to tell "still mine" from "somebody stole it",
# and two runs of the SAME agent are indistinguishable by name. A stale holder
# file (an older build that wrote the agent name) never matches a fresh token,
# so a crash-recovered lock is released by its rightful owner only.
LOCK_TOKEN="$$-$(date +%s)-${RANDOM:-0}"
printf '%s' "$LOCK_TOKEN" > "$LOCK_HOLDER"
date +%s > "$LOCK_TIMESTAMP_FILE"

# Liveness refresher ( lever 2a): a long stage (the session-scan
# ancestry walk, a large commit) must not let the timestamp age past
# LOCK_STALE_S, or a concurrent run force-releases a LIVE lock. The refresher
# rewrites the timestamp only while (a) THIS run's main process is still alive
# and (b) the holder file still carries THIS run's token. Guard (a) matters:
# a SIGKILLed main script never runs its trap, and an orphaned refresher left
# unguarded would keep refreshing a DEAD holder's timestamp forever — an
# immortal lock, worse than the defect being fixed. kill -0 on the baked-in
# main PID fails once the main process is gone (reaped or not, bash's kill
# distinguishes a live PID), so the refresher exits and the lock goes stale
# on the normal threshold, exactly as if no refresher had existed.
LOCK_MAIN_PID=$$
(
  while [[ -d "$LOCK_DIR" ]]; do
    kill -0 "$LOCK_MAIN_PID" 2>/dev/null || break
    [[ "$(cat "$LOCK_HOLDER" 2>/dev/null || echo '')" == "$LOCK_TOKEN" ]] || break
    sleep "$LOCK_TICK_S"
    kill -0 "$LOCK_MAIN_PID" 2>/dev/null || break
    [[ "$(cat "$LOCK_HOLDER" 2>/dev/null || echo '')" == "$LOCK_TOKEN" ]] || break
    date +%s > "$LOCK_TIMESTAMP_FILE" 2>/dev/null || break
  done
) &
LOCK_REFRESHER_PID=$!

# Owner-verified release trap ( lever 2b): remove the lock ONLY when
# this run still owns it. A run whose lock was force-released mid-flight (an
# older build with no refresher, or a holder that genuinely went stale) must not
# rm -rf the NEW holder's lock on exit — that was the second half of the
# steal: run A's trap deleting run B's freshly-taken lock.
_iteration_commit_release_lock() {
  if [[ "$(cat "$LOCK_HOLDER" 2>/dev/null || echo '')" == "$LOCK_TOKEN" ]]; then
    rm -rf "$LOCK_DIR" 2>/dev/null || true
  fi
}
trap '_iteration_commit_release_lock' EXIT INT TERM

# --- Discover known agent dirs ( namespace filter) -------------------
# Dirs under $REPO/agents/ containing self.md are agent dirs (Phase 2.5.D
# layout). Without MIND_AGENT set OR with no agent dirs discovered, the
# filter is inactive (current behavior — backward-compat). With both set,
# paths whose prefix is an OTHER agent's dir (agents/<other>/) are dropped
# from staging.
declare -a known_agents=()
if [[ $NO_NAMESPACE_FILTER -eq 0 && -n "${MIND_AGENT:-}" ]]; then
  for d in "$REPO"/agents/*/; do
    [[ -d "$d" ]] || continue
    if [[ -f "$d/self.md" ]]; then
      known_agents+=("$(basename "$d")")
    fi
  done
fi

# --- Cross-agent untracked-file filter () ----------------------------
# Untracked files (?? status) at non-agent paths whose mtime predates the
# committer's claimed_at are partner-WIP that the snapshot captured. The
# canonical incident: zeta was mid-development on parent-supersession-sweep.sh
# (untracked under core/scripts/) when alpha closed a goal — iteration-commit
# swept zeta's files into alpha's commit because the namespace filter only
# handles AGENT-DIR paths, not neutral paths like core/scripts/.
#
# Heuristic: an untracked file whose mtime is BEFORE committer.claimed_at
# existed BEFORE this agent took ownership of its goal, therefore it is not
# part of this commit's intent. Tolerate 5s of clock skew.
#
# INERT-BY-DESIGN IN THE NORMAL CLOSE PATH ( / , verified
# 2026-06-10). committer_claimed_at_epoch resolves to 0 — so the pre-claim
# filter below (guarded by `committer_claimed_at_epoch -gt 0`) is SKIPPED —
# during EVERY normal deep-outcome close, not merely fresh-install/test repos.
# iteration-close.sh do_verify ( Step 3) clears team-state.in_flight
# BEFORE do_state_update invokes this script, so the live in_flight.claimed_at
# read below returns null at commit time. self_claimed_at=0 is the RULE, not
# the exception. This is the SAME root cause pinned for the sibling Python
# filter _cross_agent_attribution_filter.py by , whose regression
# test (test_attribution_filter_no_self_inflight.py) records the team decision:
# do NOT add a "Source 4" claim-time anchor (e.g. snapshotting claimed_at into
# iteration-checkpoint.json and reading THAT) — the standing bias is "never
# silently drop self-authored work," and a stale/wrong anchor risks exactly
# that. The PRIMARY defense for partner WIP at neutral paths is therefore the
# partner-uncommitted-log filter (, below): it never reads claimed_at,
# so it drops logged partner edits regardless of in_flight state, and its input
# is comprehensive — every Write/Edit/MultiEdit routes through the
# uncommitted-edits-record.sh PostToolUse hook. The residual uncovered surface
# is partner files created via NON-hook paths (shell cp/touch/redirect) that
# also predate the claim and are absent from the partner's log — narrow, and
# accepted as best-effort here rather than closed with a fragile anchor.
# Fail-open: when the anchor is genuinely absent (this path), the filter simply
# does not fire.
# FOREIGN-ANCHOR GUARD (, measured 2026-08-13): the row is
# AGENT-keyed, so in_flight can name a DIFFERENT goal than the one being
# committed (a held second claim, or a stale row) — and its claimed_at then
# filters the CLOSING goal's own deliverables as "predating the claim"
# (measured: closing  while the row held ; both deliverable
# files silently dropped, close reported success). So the row's claimed_at is
# used ONLY when in_flight.goal_id matches $GOAL_ID; on a mismatch the filter
# stays inert (epoch 0 — the normal-path RULE above) with a loud ERROR, per
# the same  bias: never silently drop self-authored work.
committer_claimed_at_epoch=0
committer_claimed_at_iso=""
if [[ $INCLUDE_UNTRACKED -eq 0 && -n "${MIND_AGENT:-}" ]]; then
  paths_sh="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/team-state-read.sh"
  if [[ -x "$paths_sh" ]]; then
    raw_inflight_goal=$("$paths_sh" --field "agent_status.${MIND_AGENT}.in_flight.goal_id" --json 2>/dev/null || echo '""')
    inflight_goal_id="${raw_inflight_goal//\"/}"  # strip surrounding quotes
    if [[ -n "$inflight_goal_id" && "$inflight_goal_id" != "null" && "$inflight_goal_id" != "$GOAL_ID" ]]; then
      echo "[$SCRIPT_NAME] ERROR: FOREIGN anchor refused — team-state in_flight names goal_id=$inflight_goal_id but this commit closes $GOAL_ID. Pre-claim mtime filter DISABLED for this commit so the closing goal's own files cannot be silently dropped (g-115-6107)." >&2
    else
      raw_claimed_at=$("$paths_sh" --field "agent_status.${MIND_AGENT}.in_flight.claimed_at" --json 2>/dev/null || echo '""')
      committer_claimed_at_iso="${raw_claimed_at//\"/}"  # strip surrounding quotes
      if [[ -n "$committer_claimed_at_iso" && "$committer_claimed_at_iso" != "null" ]]; then
        # Convert ISO timestamp to epoch via py -3 (POSIX date doesn't parse ISO portably on Windows).
        committer_claimed_at_epoch=$(CLAIMED_AT_E="$committer_claimed_at_iso" $PYLAUNCH - 2>/dev/null <<'PYEOF' || echo 0
import os, sys, datetime
try:
    t = os.environ.get("CLAIMED_AT_E", "")
    dt = datetime.datetime.fromisoformat(t)
    print(int(dt.timestamp()))
except Exception:
    print(0)
PYEOF
)
      fi
    fi
  fi
fi

# --- Partner in_flight snapshots () ---------------------------------
# Catches CONCURRENT partner edits: files modified during a partner's active
# in_flight goal. Falsified by : alpha's commit 79ce711 (09:25:08)
# swept zeta's edit to .claude/skills/analyze-npc-behavior/SKILL.md because
# the pre-claim filter (above) only catches partner WIP that PREDATES the
# committer's claim. Gather all OTHER agents' active in_flight.claimed_at so
# the file-loop below can filter neutral-path files whose mtime falls
# at-or-after any partner's claim. Same gating as the pre-claim filter:
# inactive when --include-untracked is set, MIND_AGENT is unset, or no
# agent dirs were discovered.
declare -a partner_claimed_at_epochs=()
declare -a partner_claimed_at_isos=()
declare -a partner_names_with_in_flight=()
if [[ $INCLUDE_UNTRACKED -eq 0 && -n "${MIND_AGENT:-}" && ${#known_agents[@]} -gt 0 ]]; then
  paths_sh_partner="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/team-state-read.sh"
  if [[ -x "$paths_sh_partner" ]]; then
    for partner in "${known_agents[@]}"; do
      if [[ "$partner" == "$MIND_AGENT" ]]; then
        continue
      fi
      raw_p=$("$paths_sh_partner" --field "agent_status.${partner}.in_flight.claimed_at" --json 2>/dev/null || echo '""')
      iso_p="${raw_p//\"/}"
      if [[ -n "$iso_p" && "$iso_p" != "null" ]]; then
        ep_p=$(CLAIMED_AT_E="$iso_p" $PYLAUNCH - 2>/dev/null <<'PYEOF' || echo 0
import os, sys, datetime
try:
    t = os.environ.get("CLAIMED_AT_E", "")
    dt = datetime.datetime.fromisoformat(t)
    print(int(dt.timestamp()))
except Exception:
    print(0)
PYEOF
)
        if [[ "$ep_p" -gt 0 ]]; then
          partner_claimed_at_epochs+=("$ep_p")
          partner_claimed_at_isos+=("$iso_p")
          partner_names_with_in_flight+=("$partner")
        fi
      fi
    done
  fi
fi

# --- Partner uncommitted-edits snapshot () --------------------------
# Closes the between-claim attribution gap that  left open. The
# concurrent-partner filter above only catches edits during a partner's
# CURRENT in_flight window; partner-authored neutral-path edits that
# survived past in_flight clear (inter-claim gap, pause-then-edit window)
# slip through and get absorbed by the committer's iteration-commit.
#
# Each agent writes its own session/uncommitted-edits.jsonl via the
# uncommitted-edits-record.sh script chained from tree-sync-check.sh
# (PostToolUse[Write,Edit,MultiEdit] hook). Path is recorded at EDIT
# time as repo-relative. The log is cleared by THAT agent's
# iteration-commit on successful commit (further down this script).
#
# Build a single set of all OTHER agents' currently-uncommitted paths.
# Membership check below is O(1) per candidate.
declare -A partner_uncommitted_paths=()
declare -A partner_uncommitted_owner=()  # path -> agent name (first writer wins)
if [[ $INCLUDE_UNTRACKED -eq 0 && -n "${MIND_AGENT:-}" && ${#known_agents[@]} -gt 0 ]]; then
  for partner in "${known_agents[@]}"; do
    if [[ "$partner" == "$MIND_AGENT" ]]; then
      continue
    fi
    partner_log="$REPO/agents/$partner/session/uncommitted-edits.jsonl"
    if [[ -f "$partner_log" ]]; then
      # Extract `file` field from each JSONL record. Skip malformed lines.
      # Strip CR (Windows line endings) — py -3 on Windows emits \r\n by
      # default which read -r preserves the \r in the variable.
      while IFS= read -r recorded_path; do
        recorded_path="${recorded_path%$'\r'}"
        [[ -z "$recorded_path" ]] && continue
        partner_uncommitted_paths["$recorded_path"]=1
        # Don't overwrite — first partner to claim authorship wins. Rare
        # edge case: two agents edited the same file mid-iteration.
        if [[ -z "${partner_uncommitted_owner[$recorded_path]:-}" ]]; then
          partner_uncommitted_owner["$recorded_path"]="$partner"
        fi
      done < <(LOG_PATH="$partner_log" XAGENT_SCRIPTS="$REPO/core/scripts" XAGENT_ROOT="$REPO" $PYLAUNCH - 2>/dev/null <<'PYEOF' || true
import json, os, sys, time
# Normalize recorded paths to PROJECT_ROOT-relative POSIX form so legacy
# absolute uncommitted-edits.jsonl entries (C:/...) match the relative
# git-status candidates checked below (). SINGLE SOURCE OF TRUTH
# (rb-1405): import the SAME normalizer AND age-cutoff helpers the Python
# attribution filter uses so the two uncommitted-edits.jsonl consumers cannot
# drift on path format OR staleness policy ().
sys.path.insert(0, os.environ.get("XAGENT_SCRIPTS", ""))
try:
    from _cross_agent_attribution_filter import (
        _normalize_rel_path, _entry_is_stale, _max_age_sec,
    )
except Exception:
    def _normalize_rel_path(p, root):  # fail-open: identity if import fails
        return p
    def _entry_is_stale(rec, max_age_sec, now_epoch):  # fail-open: never drop
        return False
    def _max_age_sec():
        return 48 * 3600.0
proot = os.environ.get("XAGENT_ROOT", "")
p = os.environ.get("LOG_PATH", "")
# : a partner claim older than the cutoff (edit_ts/mtime) is STALE and
# must not suppress the committer's legitimate same-session edit (msg-1904 — a
# 3-week-old charlie settings.json entry dropped alpha's edit). SSOT staleness
# policy lives in _cross_agent_attribution_filter; both consumers call it.
max_age_sec = _max_age_sec()
now_epoch = int(time.time())
try:
    with open(p, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            fp = entry.get("file", "")
            if fp and not _entry_is_stale(entry, max_age_sec, now_epoch):
                print(_normalize_rel_path(fp, proot))
except OSError:
    pass
PYEOF
)
    fi
  done
fi

# --- Committer own uncommitted-edits snapshot () --------------------
# First-person authorship signal for the concurrent-partner filter below.
# The  concurrent-partner filter keys ONLY on (partner in_flight
# non-null + neutral-path mtime at/after partner.claimed_at) with ZERO
# authorship signal — it dropped alpha's own  deliverables TWICE
# (commits 8be45e1, 28a3b7a) because charlie held an unrelated OHS in_flight.
# The committer's OWN session/uncommitted-edits.jsonl is the per-edit SSOT
# (uncommitted-edits-record.sh, PostToolUse[Write,Edit,MultiEdit] hook,
# repo-relative `file` — the same store the  partner block parses).
# A neutral path present here PROVES the committer authored it this
# iteration — a stronger signal than a partner's mtime-coincident claim
# window. guard-464: verify the owning agent before cross-agent attribution.
# Fail-safe: missing/empty own log => empty set => concurrent-partner filter
# behaves exactly as before (strictly narrows false-positives, never widens
# true-positive drops). Same gating as the partner snapshots above.
declare -A committer_authored_paths=()
if [[ $INCLUDE_UNTRACKED -eq 0 && -n "${MIND_AGENT:-}" && ${#known_agents[@]} -gt 0 ]]; then
  own_log_snap="$REPO/agents/$MIND_AGENT/session/uncommitted-edits.jsonl"
  if [[ -f "$own_log_snap" ]]; then
    while IFS= read -r recorded_path; do
      recorded_path="${recorded_path%$'\r'}"
      [[ -z "$recorded_path" ]] && continue
      committer_authored_paths["$recorded_path"]=1
    done < <(LOG_PATH="$own_log_snap" XAGENT_SCRIPTS="$REPO/core/scripts" XAGENT_ROOT="$REPO" $PYLAUNCH - 2>/dev/null <<'PYEOF' || true
import json, os, sys
# Normalize own-log paths to PROJECT_ROOT-relative POSIX form so the
# committer_authored_paths membership check below (keyed on git-status
# candidate `$path`, which IS repo-relative) compares equal regardless of
# whether the entry was stored absolute (legacy C:/... entries) or relative.
# WITHOUT this, an absolute own-log entry silently misses the relative
# candidate, the  first-person-authorship exemption never fires, and
# the concurrent-partner filter drops the committer's OWN file (over-exclusion;
# guard-608 / commit 7f1df61d). SINGLE SOURCE OF TRUTH (rb-1405, ):
# this is the SAME _normalize_rel_path the partner-log snapshot above ()
# imports, so the two uncommitted-edits.jsonl consumers cannot drift on path
# format. Fix:  (the partner-log consumer got this fix at ;
# the own-log consumer added at  never did — asymmetry closed here).
#
# Deliberate asymmetry vs the partner block: the own-log applies normalization
# but NOT the _entry_is_stale staleness filter. Staleness has opposite valence
# per side — on the partner (DROP) side a stale claim must NOT suppress the
# committer's edit; on the own (RETAIN) side a stale own entry suppressing the
# exemption would cause MORE drops (over-exclusion), the very failure mode this
# fix removes. So the retain side intentionally keeps the exemption regardless
# of age. Do NOT "symmetrize" by adding staleness here. The one narrowing is not
# an age test and sits at the decision site: _partner_with_live_edit.
sys.path.insert(0, os.environ.get("XAGENT_SCRIPTS", ""))
try:
    from _cross_agent_attribution_filter import _normalize_rel_path
except Exception:
    def _normalize_rel_path(p, root):  # fail-open: identity if import fails
        return p
proot = os.environ.get("XAGENT_ROOT", "")
p = os.environ.get("LOG_PATH", "")
try:
    with open(p, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            fp = entry.get("file", "")
            if fp:
                print(_normalize_rel_path(fp, proot))
except OSError:
    pass
PYEOF
)
  fi
fi

# --- Session scope () ---------------------------------------------
# Every filter here keys on OTHER agents, and the pre-claim mtime filter needs an
# in_flight row naming this goal. A caller with no such row (encode-session
# Final.5 runs as --goal-id encode-session) had NOTHING separating two sessions
# of the SAME agent on one checkout: measured 2026-09-27, one Final.5 staged 25
# paths, 23 of them a sibling session's half-done framework edits. The own log
# above is AGENT-keyed, so it cannot separate them either. Both edit recorders
# stamp each record with the session that made it (`sid`), and under
# --session-sid a path outside agents/<agent>/ is staged ONLY when a record
# carries that id — an ALLOWLIST, where every partner filter here is a denylist.
# The incident needed an allowlist: the sibling's bulk edit was made by a command
# and CLAUDE.md sits outside the Bash recorder's scan, so no record existed for a
# denylist to act on. Its cost, disclosed: a change no recorder sees (a deletion,
# a command-made edit outside core/ and .claude/, a record written before records
# carried `sid`) is left uncommitted even when it IS this session's — listed,
# never silently dropped ().
#
# A record for this session is not enough when ANOTHER writer also changed the
# file after its last commit (): git stages whole files, so the commit
# would ship that change too. Such a path is CONTESTED and left out, listed with
# who else wrote it: another session's sid, `ambiguous` (the Bash recorder saw
# two sessions' commands running when it changed), or `unattributed` (no session
# was running a command; also every record from before records carried `sid`).
# A record older than the file's last commit is already in HEAD and counts for
# nothing, so the stale rows a ledger keeps for files committed by pathspec do
# not block later commits.

# --- Status snapshot + dirty-path list ( lever 1) ------------------
# Computed BEFORE the session-scope scan so the scan can restrict itself to
# paths this run actually reports dirty. The session maps are consumed ONLY for
# dirty paths in the status-parse loop below, so restricting the scan to dirty
# paths cannot change any verdict — it only skips the expensive last_landing
# ancestry walk (up to 300 HEAD reflog entries each) for clean paths. Measured
# 2026-12-22: a 28021-row ledger (7608 distinct paths, 1037 contested) with a
# clean tree took 253.9s end to end, 97% of it in the scan over paths that the
# status loop never reads. Empty-status skip moved here with it ():
# filter our own lock dir from status output so its presence never influences
# the empty-status decision or downstream parse. Session scope lists untracked
# files ONE BY ONE (); default mode stays byte-identical.
if [[ $SESSION_SCOPE -eq 1 ]]; then
  status_output=$(git -C "$REPO" status --porcelain --untracked-files=all 2>&1 | grep -vE '^.. \.iteration-commit-lock(/|$)' || true)
else
  status_output=$(git -C "$REPO" status --porcelain 2>&1 | grep -vE '^.. \.iteration-commit-lock(/|$)' || true)
fi
if [[ -z "$status_output" ]]; then
  echo "[$SCRIPT_NAME] skip: no uncommitted changes in $REPO"
  exit 0
fi

# Dirty paths the session-scan consumer can ask about: those outside agents/<agent>/
# (the consumer's own guard at the session-scope branch below). Quoted-newline
# separated for the scan's Python; rename lines keep the pre-rename source path.
session_dirty_paths=()
while IFS= read -r _sline; do
  _spath="${_sline:3}"
  # Strip quotes around paths with special chars (porcelain quotes them).
  if [[ "$_spath" == \"*\" ]]; then
    _spath="${_spath%\"}"; _spath="${_spath#\"}"
  fi
  # Renames show as "old -> new"; the consumer keys on the post-rename path.
  if [[ "$_spath" == *" -> "* ]]; then
    _spath="${_spath#* -> }"
    if [[ "$_spath" == \"*\" ]]; then
      _spath="${_spath%\"}"; _spath="${_spath#\"}"
    fi
  fi
  [[ -z "$_spath" ]] && continue
  [[ "$_spath" == "${MIND_AGENT:-}"/* || "$_spath" == agents/"${MIND_AGENT:-}"/* ]] && continue
  session_dirty_paths+=("$_spath")
done <<< "$status_output"

declare -A session_authored_paths=()
declare -A session_contested_paths=()
if [[ $SESSION_SCOPE -eq 1 ]]; then
  session_log="$REPO/agents/$MIND_AGENT/session/uncommitted-edits.jsonl"
  if [[ -f "$session_log" ]]; then
    while IFS=$'\t' read -r scope_tag recorded_path contested_by; do
      recorded_path="${recorded_path%$'\r'}"
      contested_by="${contested_by%$'\r'}"
      [[ -z "$recorded_path" ]] && continue
      if [[ "$scope_tag" == "C" ]]; then
        session_contested_paths["$recorded_path"]="${contested_by:-another writer}"
      else
        session_authored_paths["$recorded_path"]=1
      fi
    done < <(LOG_PATH="$session_log" SESSION_SID_E="$SESSION_SID" XAGENT_SCRIPTS="$REPO/core/scripts" XAGENT_ROOT="$REPO" SESSION_DIRTY="$(printf '%s\n' "${session_dirty_paths[@]:-}")" $PYLAUNCH - <<'PYEOF' || true
import json, os, sys
# Same path normalizer as the two log consumers above (rb-1405 SSOT), and the
# same "is this row newer than the file's last commit here" test as the
# partner-log filter below.
sys.path.insert(0, os.environ.get("XAGENT_SCRIPTS", ""))
try:
    from _cross_agent_attribution_filter import _normalize_rel_path, last_landing, row_is_live
except Exception:
    def _normalize_rel_path(p, root):  # fail-open: identity if import fails
        return p

    def last_landing(root, path):
        return None, False

    def row_is_live(mtime, since, strict):  # commits unreadable: contested, so listed and not staged
        return True
proot = os.environ.get("XAGENT_ROOT", "")
sid = os.environ.get("SESSION_SID_E", "")
#  lever 1: the session maps are consumed ONLY for paths this run's
# status reports dirty, so the expensive last_landing ancestry walk (up to 300
# HEAD reflog entries) is needed only for those. A clean path never reaches the
# consumer, so skipping its ancestry walk cannot change any verdict. SESSION_DIRTY
# is the dirty-path set (outside agents/<agent>/), newline-joined; empty means
# "no dirty paths" -> no ancestry walk at all.
dirty = set()
_raw = os.environ.get("SESSION_DIRTY", "")
if _raw:
    for _p in _raw.split("\n"):
        _p = _p.strip()
        if _p:
            dirty.add(_normalize_rel_path(_p, proot))
own, others = set(), {}
try:
    with open(os.environ.get("LOG_PATH", ""), "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not (isinstance(entry, dict) and entry.get("file")):
                continue
            path = _normalize_rel_path(entry["file"], proot)
            if entry.get("sid") == sid:
                own.add(path)
                continue
            osid = entry.get("sid") or ""
            who = osid[:8] if osid else ("ambiguous" if entry.get("candidates") else "unattributed")
            try:
                mtime = int(entry.get("mtime"))
            except (TypeError, ValueError):
                mtime = None
            others.setdefault(path, []).append((mtime, who))
except OSError:
    pass


# One line per path this session recorded: A = stage it, C = contested.
# Only DIRTY paths get the ancestry walk; a clean own-path with no other writer
# rows is still A (no walk needed), and a clean contested own-path is skipped
# entirely because the consumer never reads it.
for path in sorted(own):
    rows = others.get(path)
    if rows:
        if path not in dirty:
            # Clean path: consumer never reads it, skip the ancestry walk.
            continue
        # In doubt a row counts as live: a wrongly kept path is listed, a
        # wrongly staged one ships another writer's change.
        since, strict = last_landing(proot, path)
        live = sorted({who for m, who in rows if row_is_live(m, since, strict)})
        if live:
            print(f"C\t{path}\t{', '.join(live)}")
            continue
    print(f"A\t{path}")
PYEOF
)
  fi
fi

# --- Committer own-log membership test () -------------------------
# ONE predicate shared by all THREE committer_authored_paths consumers (the
#  concurrent-partner filter, the  own-log check inside the
#  partner-log filter, and the  over-inclusion audit).
#
# Git porcelain reports a NEW UNTRACKED DIRECTORY as the directory (`?? a/b/`)
# and never as its members, while uncommitted-edits.jsonl records FILES
# (`a/b/SKILL.md`). So an exact associative-array lookup can NEVER match a
# newly-created directory, however well attributed the edit was. Measured
# 2026-09-15 (echo): commit 045635be3e dropped a first-person-authored
# new skill dir, and the SAME mismatch then flagged it on the recovery commit as
# 'WITHOUT committer own-log attribution' — one path-shape mismatch misfiring two
# independent attribution layers in OPPOSITE directions (drop-when-it-should-
# retain, then flag-as-unattributed-when-it-is-attributed).
#
# Sets _CAP_HIT to `exact` or `dir-prefix` and returns 0 on a hit; returns 1 with
# _CAP_HIT cleared on a miss. Only a TRAILING-SLASH candidate takes the prefix
# branch, so every FILE lookup keeps exact-key semantics byte-for-byte unchanged.
# Always call it as an `if` condition — `set -e` is active and a miss returns 1.
#
# The narrowing lives HERE, at the lookup, NOT at the map build above
# (guard-2314: apply a predicate change at the decision site, never at the
# scan/input site that feeds every other branch). Synthesizing directory keys
# into committer_authored_paths would silently reach consumers this goal never
# measured. Consumers ask only for a boolean; the single site that reports which
# way it matched reads _CAP_HIT (guard-4300: the shared artifact's shape is
# decided by what the consumers ask).
#
# KNOWN TRADE-OFF, disclosed because the prefix branch newly ARMS a path that
# could not fire before (guard-3699): a MIXED-AUTHORSHIP new directory — one
# member in the committer's own log, another genuinely a partner's — matches as
# dir-prefix and is retained/attributed AS A WHOLE. Porcelain collapses such a
# directory into one status entry, so no consumer here can split it. This is
# strictly better than the prior behaviour, which dropped the committer's own
# work outright, and it is the same trade-off the concurrent-partner filter
# already makes for the all-own-files case.
_committer_authored_hit() {
  local _cap_candidate="$1" _cap_recorded
  _CAP_HIT=""
  if [[ -n "${committer_authored_paths["$_cap_candidate"]:-}" ]]; then
    _CAP_HIT="exact"
    return 0
  fi
  if [[ "$_cap_candidate" == */ ]]; then
    for _cap_recorded in "${!committer_authored_paths[@]}"; do
      if [[ "$_cap_recorded" == "$_cap_candidate"* ]]; then
        _CAP_HIT="dir-prefix"
        return 0
      fi
    done
  fi
  return 1
}

# --- Whose edit a double-recorded path carries () -------------------
# Prints the partner whose uncommitted edit the path carries when no own row still
# proves the committer made it; prints nothing otherwise. The rule and its reasons:
# partner_with_live_edit in _cross_agent_attribution_filter.py. A lookup that fails
# keeps the own-log exemption, and says so.
_partner_with_live_edit() {
  local _ple_out
  if _ple_out=$(CAND_PATH="$1" XAGENT_SCRIPTS="$REPO/core/scripts" XAGENT_ROOT="$REPO" $PYLAUNCH - 2>/dev/null <<'PYEOF'
import os, sys
sys.path.insert(0, os.environ.get("XAGENT_SCRIPTS", ""))
from _cross_agent_attribution_filter import partner_with_live_edit
print(partner_with_live_edit(os.environ["CAND_PATH"], os.environ["MIND_AGENT"], os.environ["XAGENT_ROOT"]) or "")
PYEOF
  ); then
    printf '%s' "${_ple_out%$'\r'}"
  else
    echo "[iteration-commit] WARN: could not tell whose edit $1 carries; the own-log row decides" >&2
  fi
}

# (Empty-status skip moved ABOVE the session-scope scan —  lever 1.
# The scan now runs only over paths this run's status reports dirty, so the
# status snapshot must exist before the scan. See the block just above the
# session-scope scan.)

# --- Auto-derive type from title prefix --------------------------------------
if [[ -z "$TYPE" ]]; then
  case "$TITLE" in
    Apply:*) TYPE="feat" ;;
    Fix:*) TYPE="fix" ;;
    Maintain:*) TYPE="chore" ;;
    Investigate:*) TYPE="docs" ;;
    Verify:*) TYPE="test" ;;
    Idea:*) TYPE="feat" ;;
    Forge:*) TYPE="feat" ;;
    *) TYPE="chore" ;;
  esac
fi

# --- Compose commit message --------------------------------------------------
# Strip the prefix from the title to avoid duplication: "Apply: foo" → "foo".
clean_title="${TITLE#Apply: }"
clean_title="${clean_title#Fix: }"
clean_title="${clean_title#Maintain: }"
clean_title="${clean_title#Investigate: }"
clean_title="${clean_title#Verify: }"
clean_title="${clean_title#Idea: }"
clean_title="${clean_title#Forge: }"

# Truncate summary line to 72 chars (conventional commit body wrap point).
summary="$TYPE($GOAL_ID): $clean_title"
if [[ ${#summary} -gt 72 ]]; then
  summary="${summary:0:69}..."
fi

# agent_name is computed at lock-acquire time (above) — re-using here.

# Body: goal-id + outcome + optional extra + signature.
body_lines=()
body_lines+=("$GOAL_ID: $TITLE")
body_lines+=("outcome: $OUTCOME")
if [[ -n "$EXTRA_MSG" ]]; then
  body_lines+=("")
  body_lines+=("$EXTRA_MSG")
fi
body_lines+=("")
body_lines+=("Co-Authored-By: $agent_name <noreply@anthropic.com>")
# --trailer (): one more line after the agent's, so the message ends
# with the attribution line the session was told to end it with.
if [[ -n "$TRAILER" ]]; then
  body_lines+=("$TRAILER")
fi

commit_msg="$summary"$'\n\n'"$(printf '%s\n' "${body_lines[@]}")"

# --- File filtering ----------------------------------------------------------
# Sensitive patterns (CLAUDE.md: never commit .env, credentials, etc.).
sensitive_regex='^(\.env|.*\.key$|.*\.pem$|credentials.*|secrets.*)'

# Content-pattern filter (g-315-?? — 2026-05-21 rotate-script incident).
# Filename-only filtering missed agents/alpha/scripts/rotate-lambda-common-pat.sh,
# which carried a 33-char identifier-truncation of a fine-grained PAT inside
# a script whose name matched none of the sensitive_regex tokens. This regex
# scans file content for token shapes (≥20 chars after the type-prefix —
# enough to be a unique identifier even when truncated). Matched files are
# added to skipped_files with a stderr warning. Defense-in-depth complement
# to Gate 8 (core/scripts/check-no-hardcoded-secrets.sh): iteration-commit
# pre-stage filter keeps files out of auto-commits, Gate 8 catches anything
# that slips into user-initiated `git commit`. Patterns must stay in sync
# with check-no-hardcoded-secrets.sh.
content_secret_regex='(ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|gho_[A-Za-z0-9]{20,}|ghu_[A-Za-z0-9]{20,}|ghs_[A-Za-z0-9]{20,}|ghr_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16})'
declare -a content_skipped_files=()

# Parse porcelain output: positions 0-1 are status codes, then space, then path.
# Renames "R  old -> new" need special handling — we want the destination.
# Orphan-deletion split (): " D" entries (deleted in worktree) whose
# parent dir no longer exists on disk cause `git add -A -- <path>` to fail
# with "fatal: pathspec did not match any files" because git can't walk a
# missing parent to verify the path. Such entries must be staged via
# `git rm --cached --ignore-unmatch` instead. Canonical trigger: stranded
# .autocompact-serialize-lock/ entries after a PreCompact crash (the
# .gitignore rule prevents new occurrences; this branch handles legacy
# index entries until they fully reconcile).
declare -a staged_files=()
declare -a rm_only_files=()
declare -a staged_del_files=()  # : already-staged deletions (porcelain "D ") — routed OUT of the git-add pathspec batch (an already-staged-deleted path matches nothing in worktree or index, so it aborts the whole `git add -A -- ...` with rc=128 and drops the entire commit)
declare -a skipped_files=()
declare -a cross_agent_files=()
declare -a cross_agent_uncommitted=()  #  + 38fb983: untracked OR modified files predating claimed_at
declare -a cross_agent_concurrent_partner=()  # : files edited DURING a partner's active in_flight (post-committer-claim)
declare -a cross_agent_partner_uncommitted_log=()  # : files recorded in OTHER agent's uncommitted-edits.jsonl (between-claim gap)
declare -a committer_authored_exempt=()  # : files retained despite partner in_flight because committer's OWN uncommitted-edits.jsonl proves first-person authorship
declare -a committer_authored_log_exempt=()  # : files retained despite a partner ALSO recording them in uncommitted-edits.jsonl, because the committer's OWN log proves first-person authorship (the own-log check the  partner-log filter previously lacked — asymmetry with the  concurrent-partner filter)
declare -a session_excluded=()  # : under --session-sid, paths outside agents/<agent>/ that no record ties to this session
declare -a session_contested=()  # : under --session-sid, this session's paths that another writer also changed since their last commit ("path|who")
declare -a worker_stop_excluded=()  # : under --worker-stop (no --session-sid), paths outside agents/<agent>/ that no g-* diary entry ties to this unit

while IFS= read -r line; do
  [[ -z "$line" ]] && continue
  status_code="${line:0:2}"
  # Skip the first 3 chars (status codes + space).
  path="${line:3}"
  # Handle renames: "old -> new"
  if [[ "$path" == *" -> "* ]]; then
    path="${path##* -> }"
  fi
  # Strip surrounding quotes if present (git escapes paths with special chars).
  path="${path#\"}"
  path="${path%\"}"

  base=$(basename "$path")
  if [[ "$base" =~ $sensitive_regex ]]; then
    skipped_files+=("$path")
    continue
  fi

  # Content-secret filter (see content_secret_regex header above).
  # Only scans existing files (additions, modifications) — deleted files
  # have no content to scan and would error on grep. Self-allowlist:
  # the scanner script itself, gitignore, and test fixtures (parallels
  # check-no-hardcoded-secrets.sh allowed_path()).
  if [[ -f "$path" ]]; then
    case "$path" in
      core/scripts/check-no-hardcoded-secrets.sh) : ;;
      core/scripts/iteration-commit.sh)           : ;;
      core/scripts/tests/fixtures/*)              : ;;
      .gitignore)                                 : ;;
      *)
        # Honor the per-line `# secret-scanner: skip` marker that the sibling
        # pre-commit gate (check-no-hardcoded-secrets.sh) already honors, so the
        # two scanners agree on ONE bypass contract instead of two divergent ones
        # (guard-1280: route every sink through a single source of truth).
        #
        # Without this, a line the pre-commit gate explicitly sanctions still makes
        # the WHOLE file permanently unstageable here — silently, since the WARN
        # below is one stderr line amid a long commit log. Observed :
        # verify-learning/SKILL.md added a check scanning for unredacted AWS key
        # IDs, which necessarily names the canonical AWS *documentation example*
        # key as its own false-positive exclusion. That literal matched the regex
        # below, so from d280d96f4 onward every edit to the framework's largest
        # regression surface (~2490 assertions) stayed uncommitted. guard-1668 is
        # the general class: a check that forbids a pattern, whose scan surface
        # includes the file defining the check, hits on its own documentation.
        # Test the OUTPUT for non-emptiness rather than the pipeline's rc — correct
        # under every grep implementation, so it cannot regress on a box whose grep
        # differs. The sibling gate uses the same output-capturing form.
        #
        # The rc form (`| grep -qv ...`) is a real trap, though NOT for this script.
        # Measured on a fleet box: `grep -qv` on EMPTY stdin returns 0 under ugrep 7.5.0
        # and 1 under GNU grep 3.11 — and 0 means "skip" here, so the rc form marks
        # every CLEAN file as a hit. Scripts are safe (a script's `grep` resolves to
        # /usr/bin/grep = GNU). It bites when an agent HAND-TESTS the predicate in
        # its interactive shell, where the user profile defines a `grep` FUNCTION
        # wrapping ugrep that child processes never inherit (BASH_FUNC_grep is not
        # exported). That asymmetry is the hazard: the hand-run result is genuine
        # output from the genuine predicate, so it reads as authoritative while
        # describing an environment the script never runs in. See
        # probe-with-canonical-code-path.md, "Canonical BINARY Is Not Canonical
        # INVOCATION" — this is that class, with the shell itself as the wrong arg
        # shape. The output form is kept because it is right either way.
        unmarked_hits=$(grep -nE "$content_secret_regex" "$path" 2>/dev/null \
                          | grep -vE 'secret-scanner:[[:space:]]*skip' || true)
        if [[ -n "$unmarked_hits" ]]; then
          echo "[$SCRIPT_NAME] WARN: $path contains token-shaped content — skipping (file stays in working tree)" >&2
          echo "[$SCRIPT_NAME]       If intentional (an example/test token), append '# secret-scanner: skip' to that line." >&2
          content_skipped_files+=("$path")
          skipped_files+=("$path")
          continue
        fi
        ;;
    esac
  fi

  # Defensive filter: never commit our own lock dir contents ().
  # The .gitignore root rule prevents this in real repos, but in test
  # repos without .gitignore the lock files would otherwise leak into
  # commits — and even with .gitignore, defense-in-depth is cheap.
  if [[ "$path" == .iteration-commit-lock/* ]]; then
    continue
  fi

  # Root-runtime denylist (plan v1 step 0.8, 2026-05-19) — second layer
  # of defense behind .gitignore. The .gitignore rules added in step 0.21
  # cover .stop-hook-log, .stop-hook-timing.jsonl, .sid-collisions.jsonl,
  # .bash-inject-misses.jsonl, .hook-fires/, .runtime/ (legacy daemon-state
  # dir — relocated to mind_api/state/ in Phase 2, still denylisted here as
  # defense against stale leftovers), .pytest_cache/, .migration-tmp/,
  # .runtime-tmp/, g115873test/, and the misplaced core/.pycache/ +
  # core/.pytest_cache/ caches. If any of these slip past .gitignore (e.g.,
  # a stale test fixture rerun or a manually-removed .gitignore line),
  # this filter still refuses to commit them. The patterns are anchored at
  # the path start so subdirectory files are caught too (e.g.,
  # .hook-fires/foo, .runtime-tmp/bar).
  case "$path" in
    .stop-hook-log|.stop-hook-timing.jsonl|.sid-collisions.jsonl|.bash-inject-misses.jsonl)
      skipped_files+=("$path")
      continue ;;
    .hook-fires/*|.runtime/*|.runtime-tmp/*|.migration-tmp/*|.pytest_cache/*)
      skipped_files+=("$path")
      continue ;;
    core/.pycache/*|core/.pytest_cache/*)
      skipped_files+=("$path")
      continue ;;
    g115873test|g115873test/*)
      skipped_files+=("$path")
      continue ;;
    .bash-inject-no-binding-*)
      skipped_files+=("$path")
      continue ;;
    # Constitutional anchor (): the agent MUST NOT edit these three
    # files (CLAUDE.md "two-file settings rule"), and a change to one is a
    # user-authorized maintenance act, so the loop's whole-tree commit never
    # carries it. Exact paths, no glob: nothing else is the anchor.
    .claude/settings.local.json|core/scripts/settings-structural-validator.py|core/scripts/settings-structural-validator.sh)
      skipped_files+=("$path")
      continue ;;
  esac

  # Namespace filter (): drop paths under OTHER agents' dirs.
  # Only active when known_agents was populated (MIND_AGENT set AND agent
  # dirs discovered). Filters by agent-segment after the agents/ parent
  # (Phase 2.5.D layout) to avoid false-matches on look-alike top-level
  # dirs (e.g., "alpha-zoo/" is NOT alpha's dir).
  if [[ ${#known_agents[@]} -gt 0 ]]; then
    if [[ "$path" == agents/* ]]; then
      rest_seg="${path#agents/}"
      top_seg="${rest_seg%%/*}"
    else
      top_seg="${path%%/*}"
    fi
    is_other_agent=0
    for a in "${known_agents[@]}"; do
      if [[ "$a" == "$top_seg" && "$a" != "$MIND_AGENT" ]]; then
        is_other_agent=1
        break
      fi
    done
    if [[ $is_other_agent -eq 1 ]]; then
      cross_agent_files+=("$path")
      continue
    fi
  fi

  # Session scope (; the map and why are above the loop). It runs
  # BEFORE the deletion routing so deletions are judged too: a deleted file
  # leaves no record, so outside the agent's own dir it is listed, not staged.
  if [[ $SESSION_SCOPE -eq 1 && "$path" != agents/"$MIND_AGENT"/* ]]; then
    if [[ -z "${session_authored_paths["$path"]:-}" ]]; then
      if [[ -n "${session_contested_paths["$path"]:-}" ]]; then
        session_contested+=("$path|${session_contested_paths["$path"]}")
      else
        session_excluded+=("$path")
      fi
      continue
    fi
  fi

  # Worker-stop scope (; the map and why are above the loop). A stop
  # flush without --session-sid stages ONLY paths this agent's execution diary
  # ties to a g-* goal; anything else is left uncommitted and listed, never
  # swept onto main. Runs after the session scope so an explicitly-scoped stop
  # (which already allowlists) is not double-filtered.
  if [[ $WORKER_STOP_SCOPE -eq 1 && $SESSION_SCOPE -eq 0 && "$path" != agents/"$MIND_AGENT"/* ]]; then
    if [[ -z "${worker_stop_paths["$path"]:-}" ]]; then
      worker_stop_excluded+=("$path")
      continue
    fi
  fi

  # Orphan-deletion check: " D" + missing parent dir → git rm --cached path
  if [[ "$status_code" == " D" ]]; then
    parent="$(dirname "$path")"
    if [[ -n "$parent" && "$parent" != "." && ! -d "$REPO/$parent" ]]; then
      rm_only_files+=("$path")
      continue
    fi
  fi

  # Already-staged-deletion check (): porcelain "D " (index column D,
  # clean worktree) means the path is gone from BOTH the worktree AND the index.
  # Including it in the batched `git add -A -- "${staged_files[@]}"` pathspec at
  # the stage step makes git abort the ENTIRE batch with "pathspec did not match
  # any files" (rc=128 → exit 2), silently dropping every legitimate file in this
  # commit (confirmed empirically: a mixed `git add -A -- good staged_del
  # also_good` stages NOTHING on the abort). The deletion is ALREADY correctly
  # staged in the shared index and needs no re-staging — route it out of the add
  # pathspec; the dedicated staging block below re-runs `git rm --cached
  # --ignore-unmatch` on it (a safe rc=0 no-op on an already-removed index entry
  # that preserves the staged deletion for the commit). Distinct from the orphan
  # check above: that handles a WORKTREE deletion (" D") whose parent dir
  # vanished; this handles an INDEX-staged deletion ("D ") regardless of
  # parent-dir presence. (A " D" with parent PRESENT stages fine via add -A, so
  # it is intentionally NOT caught here.)
  if [[ "$status_code" == "D " ]]; then
    staged_del_files+=("$path")
    continue
  fi

  # Cross-agent uncommitted filter ( + 38fb983 extension): for files
  # at NEUTRAL paths (not under ANY known agent dir, including the committer's
  # own), skip if mtime predates committer's claimed_at by >5s (partner WIP
  # captured by snapshot). Files under the committer's own agent dir are
  # unconditionally legitimate own-work across iterations and must not be
  # filtered — the namespace filter above already drops OTHER agents' files;
  # this filter only addresses the gap at neutral paths (core/, .claude/,
  # .gitignore, PROJECT_ROOT-level files) where the agent attribution is
  # ambiguous.
  #
  # Status codes covered (pre-stage git porcelain):
  #   "??" — untracked (original  case)
  #   " M" — modified in worktree, not staged
  #   "MM" — staged-modified then re-modified
  #   "AM" — staged-add then modified
  #   " A" — added to index but with worktree changes (rare; git add -N)
  # All five share the same failure mode: partner's uncommitted work at a
  # neutral path gets swept by `git add -A` during this agent's commit
  # ceremony. The M-status extension was motivated by commit 38fb983
  # (2026-05-13, 3rd observed recurrence — alpha's iteration-commit for
  #  swept bravo's 9  M-status files at core/scripts/).
  #
  # False-positive risk: agent edits a file BEFORE calling claim. mtime then
  # predates claimed_at and the filter mistakenly drops own-work. Mitigation:
  # the 5s tolerance window catches near-simultaneous claim+edit; for >5s
  # pre-claim edits the agent must pass --include-untracked. Acceptable
  # tradeoff — the partner-sweep failure mode is observably 3x more common
  # in practice than the pre-claim-edit pattern.
  case "$status_code" in
    "??"|" M"|"MM"|"AM"|" A") cross_agent_check_applies=1 ;;
    *) cross_agent_check_applies=0 ;;
  esac
  if [[ $cross_agent_check_applies -eq 1 && $committer_claimed_at_epoch -gt 0 && ${#known_agents[@]} -gt 0 ]]; then
    # Phase 2.5.D: agent dirs live under agents/<agent>/. Extract the
    # owning-agent segment from path prefix `agents/<agent>/...`. For
    # non-agents-prefixed paths (core/, .claude/, world-level), the
    # top segment is checked but won't match any agent → treated as
    # neutral path (cross-agent filter applies).
    if [[ "$path" == agents/* ]]; then
      pc_rest="${path#agents/}"
      pc_top_seg="${pc_rest%%/*}"
    else
      pc_top_seg="${path%%/*}"
    fi
    pc_is_agent_dir=0
    for a in "${known_agents[@]}"; do
      if [[ "$a" == "$pc_top_seg" ]]; then
        pc_is_agent_dir=1
        break
      fi
    done
    if [[ $pc_is_agent_dir -eq 0 ]]; then
      file_full="$REPO/$path"
      if [[ -f "$file_full" || -d "$file_full" ]]; then
        file_mtime=$(FILE_E="$file_full" $PYLAUNCH - 2>/dev/null <<'PYEOF' || echo 0
import os, sys
try:
    print(int(os.path.getmtime(os.environ["FILE_E"])))
except Exception:
    print(0)
PYEOF
)
        if [[ $file_mtime -gt 0 && $((committer_claimed_at_epoch - file_mtime)) -gt 5 ]]; then
          cross_agent_uncommitted+=("$path")
          continue
        fi
      fi
    fi
  fi

  # Concurrent-partner filter (): if any partner has non-null in_flight
  # AND the file was modified at-or-after that partner's claim (within 5s
  # tolerance for clock skew), this is a concurrent partner edit. The pre-claim
  # check above catches partner WIP that PREDATES the committer's claim; this
  # branch catches active partner work happening DURING the committer's
  # iteration. Falsified by : alpha's commit at 09:25 swept zeta's
  # edit at ~09:20 because zeta's claim preceded the edit, but the pre-claim
  # check only filtered files predating alpha's claim (~09:00).
  #
  # Same path-eligibility gating as the pre-claim filter: neutral paths only
  # (not under ANY known agent dir). Files under the committer's own agent dir
  # are legitimate own work; files under another agent's dir are dropped by
  # the namespace filter higher up. This branch only addresses the gap at
  # neutral paths (core/, .claude/, world-level files) where attribution is
  # ambiguous and the partner's active claim is the strongest signal.
  if [[ $cross_agent_check_applies -eq 1 && ${#partner_claimed_at_epochs[@]} -gt 0 && ${#known_agents[@]} -gt 0 ]]; then
    # Phase 2.5.D: same agents/<agent>/ extraction as the pre-claim filter.
    if [[ "$path" == agents/* ]]; then
      pc_rest_p="${path#agents/}"
      pc_top_seg_p="${pc_rest_p%%/*}"
    else
      pc_top_seg_p="${path%%/*}"
    fi
    pc_is_agent_dir_p=0
    for a in "${known_agents[@]}"; do
      if [[ "$a" == "$pc_top_seg_p" ]]; then
        pc_is_agent_dir_p=1
        break
      fi
    done
    if [[ $pc_is_agent_dir_p -eq 0 ]]; then
      file_full_p="$REPO/$path"
      if [[ -f "$file_full_p" || -d "$file_full_p" ]]; then
        file_mtime_p=$(FILE_E="$file_full_p" $PYLAUNCH - 2>/dev/null <<'PYEOF' || echo 0
import os, sys
try:
    print(int(os.path.getmtime(os.environ["FILE_E"])))
except Exception:
    print(0)
PYEOF
)
        if [[ $file_mtime_p -gt 0 ]]; then
          matched_partner=""
          matched_iso=""
          for i in "${!partner_claimed_at_epochs[@]}"; do
            partner_ep="${partner_claimed_at_epochs[$i]}"
            # partner.claimed_at <= file_mtime within 5s tolerance:
            # file_mtime + 5 >= partner_ep (allows 5s clock skew).
            if [[ $((file_mtime_p + 5)) -ge $partner_ep ]]; then
              matched_partner="${partner_names_with_in_flight[$i]}"
              matched_iso="${partner_claimed_at_isos[$i]}"
              break
            fi
          done
          if [[ -n "$matched_partner" ]]; then
            # PATH-SHAPE MISMATCH, and the two sides genuinely disagree
            # (, measured 2026-09-15 echo on 's own
            # deliverable). `$path` comes from git porcelain, which reports a
            # NEW UNTRACKED DIRECTORY as the DIRECTORY (`?? a/b/c/`) and never
            # as its members; uncommitted-edits.jsonl records FILES
            # (`a/b/c/SKILL.md`). So an exact associative-array lookup CANNOT
            # match a newly-created directory, and a first-person authored new
            # skill dir was dropped from the committer's own commit while the
            # mtime-coincident partner signal stood. _committer_authored_hit
            # owns that exact-then-trailing-slash-prefix test for all three
            # consumers of this map, so they cannot drift ().
            authored_hit=""
            if _committer_authored_hit "$path"; then
              authored_hit="$_CAP_HIT"
            fi
            if [[ -n "$authored_hit" ]]; then
              # : the committer's OWN uncommitted-edits.jsonl
              # recorded this neutral path — first-person authorship proof
              # overrides the mtime-coincident partner in_flight signal
              # (guard-464: owning agent verified before cross-agent
              # attribution). Genuine partner edits, absent from the
              # committer's own log, still drop via the else branch.
              committer_authored_exempt+=("$path|$matched_partner")
            else
              # Encode as path|partner|iso for the WARN block (PIPE chosen because
              # neither legal POSIX paths nor ISO timestamps contain it).
              cross_agent_concurrent_partner+=("$path|$matched_partner|$matched_iso")
              continue
            fi
          fi
        fi
      fi
    fi
  fi

  # Partner-uncommitted-log filter (): if any OTHER agent's
  # uncommitted-edits.jsonl recorded this path, the partner authored it
  # (regardless of current in_flight state). Closes the between-claim
  # attribution gap by using per-edit recording as the SSOT rather than
  # team-state.in_flight (which clears between claims).
  #
  # Same neutral-path-only intent as the sibling filters above: the log
  # only records neutral-path edits (uncommitted-edits-record.sh gates
  # internally). No re-gating needed here.
  #
  # Git porcelain collapses untracked dirs into a single entry ending with
  # `/` (e.g., `?? mind_api/src/` when the entire dir is new). The record
  # script writes file-level entries (`mind_api/src/agent_paths.py`). The
  # exact-match check below catches modified tracked files; the
  # prefix-match catches candidate-dir entries that CONTAIN a recorded
  # partner file.
  pl_match_owner=""
  if [[ -n "${partner_uncommitted_paths["$path"]:-}" ]]; then
    pl_match_owner="${partner_uncommitted_owner[$path]}"
  else
    # Candidate is dir-ish (ends with /) — scan recorded paths for any that
    # begin with candidate's prefix. Linear scan, but the log is small
    # (cleared per commit) so this is cheap.
    case "$path" in
      */)
        for recorded in "${!partner_uncommitted_paths[@]}"; do
          case "$recorded" in
            "$path"*)
              pl_match_owner="${partner_uncommitted_owner[$recorded]}"
              break
              ;;
          esac
        done
        ;;
    esac
  fi
  if [[ -n "$pl_match_owner" ]]; then
    # : shared membership test, so this own-log check handles a
    # trailing-slash directory candidate exactly as the concurrent-partner
    # filter above does. The PARTNER-log lookup immediately above was already
    # prefix-aware while this OWN-log lookup was exact-only, so a new directory
    # whose member file was double-recorded (the  between-claim
    # overlap) matched on the partner side, missed on the committer side, and
    # was dropped from the committer's own commit — the  defect
    # re-opened for directory shapes.
    # : under --session-sid the own-log row is NOT first-person proof. The log is
    # AGENT-keyed and a Bash-scan row carries the sid of whichever session's command was
    # running when a concurrent writer changed the file, so a partner's edit can arrive
    # stamped with this session's sid (measured: 10 files this session never edited, one
    # committed in 9076209ba1). A partner's own record of the same path then decides:
    # the path falls to the drop branch below and is listed, not committed. Callers with
    # no --session-sid keep the  exemption, except where every own row is
    # stale, or a scan of that partner's own write (, below).
    pl_live_partner=""
    if [[ $SESSION_SCOPE -eq 0 ]] && _committer_authored_hit "$path"; then
      # : an own row can be older than the path's last commit here, or a Bash
      # scan of the partner's own write. Neither says who made what is dirty NOW. A
      # directory candidate has no rows of its own.
      [[ "$_CAP_HIT" == "exact" ]] && pl_live_partner="$(_partner_with_live_edit "$path")"
      if [[ -n "$pl_live_partner" ]]; then
        cross_agent_partner_uncommitted_log+=("$path|$pl_live_partner; no own row proves $MIND_AGENT made this edit, if it did, commit the file by path")
        continue
      fi
      # : the committer's OWN uncommitted-edits.jsonl ALSO recorded
      # this path — first-person authorship proof overrides the partner-log
      # signal, mirroring the  own-log check in the concurrent-partner
      # filter above (line ~818). The  partner-log filter was built
      # WITHOUT this check (an asymmetry with the  filter), so a single
      # physical edit double-recorded under BOTH the committer's and a partner's
      # uncommitted-edits.jsonl (the  between-claim attribution overlap)
      # was silently DROPPED from the committer's own commit. That drop is a WARN
      # not an ERROR, so a deletion-free goal could report exit-0 success while
      # leaving its own deep-close edits uncommitted (observed ,
      # ). Retain it; genuine partner edits absent from the committer's
      # own log still drop via the else branch.
      committer_authored_log_exempt+=("$path|$pl_match_owner")
    else
      cross_agent_partner_uncommitted_log+=("$path|$pl_match_owner")
      continue
    fi
  fi

  staged_files+=("$path")
done <<< "$status_output"

if [[ ${#staged_files[@]} -eq 0 && ${#rm_only_files[@]} -eq 0 && ${#staged_del_files[@]} -eq 0 ]]; then
  # Additive reporting: print every filter category that fired non-zero
  # AND aggregate the totals. Replaces the prior mutually-exclusive branches
  # which dropped the partner-uncommitted-log message when other filters also
  # fired ().
  total=$(( ${#cross_agent_uncommitted[@]} + ${#cross_agent_concurrent_partner[@]} + ${#cross_agent_partner_uncommitted_log[@]} + ${#cross_agent_files[@]} + ${#skipped_files[@]} + ${#session_excluded[@]} + ${#session_contested[@]} + ${#worker_stop_excluded[@]} ))
  if [[ $total -eq 0 ]]; then
    echo "[$SCRIPT_NAME] skip: no uncommitted changes for $MIND_AGENT (after filters)"
  else
    echo "[$SCRIPT_NAME] skip: all uncommitted files filtered (total=$total: ${#cross_agent_uncommitted[@]} pre-claim, ${#cross_agent_concurrent_partner[@]} concurrent-partner, ${#cross_agent_partner_uncommitted_log[@]} partner-log, ${#cross_agent_files[@]} namespace, ${#skipped_files[@]} sensitive, ${#session_excluded[@]} not-this-session, ${#session_contested[@]} also-changed-by-another; committer=$MIND_AGENT)" >&2
    for f in "${cross_agent_uncommitted[@]}"; do echo "  filtered (cross-agent-uncommitted): $f" >&2; done
    for entry in "${cross_agent_concurrent_partner[@]}"; do
      IFS='|' read -r cp_path cp_partner cp_iso <<< "$entry"
      echo "  filtered (concurrent-partner): $cp_path (partner=$cp_partner in_flight @ $cp_iso)" >&2
    done
    for entry in "${cross_agent_partner_uncommitted_log[@]}"; do
      IFS='|' read -r pl_path pl_partner <<< "$entry"
      echo "  filtered (partner-uncommitted-log): $pl_path (partner=$pl_partner)" >&2
    done
    for f in "${cross_agent_files[@]}"; do echo "  filtered (cross-agent): $f" >&2; done
    for f in "${skipped_files[@]}"; do echo "  filtered (sensitive): $f" >&2; done
    for f in "${session_excluded[@]}"; do echo "  filtered (not-this-session): $f" >&2; done
    for entry in "${session_contested[@]}"; do
      IFS='|' read -r sc_path sc_by <<< "$entry"
      echo "  filtered (also-changed-by-another): $sc_path (other: $sc_by)" >&2
    done
    for f in "${worker_stop_excluded[@]}"; do echo "  filtered (worker-stop-not-diary-named): $f" >&2; done
  fi
  exit 0
fi

if [[ ${#skipped_files[@]} -gt 0 ]]; then
  echo "[$SCRIPT_NAME] WARN: skipping sensitive files:" >&2
  for f in "${skipped_files[@]}"; do echo "  $f" >&2; done
fi

if [[ ${#rm_only_files[@]} -gt 0 ]]; then
  echo "[$SCRIPT_NAME] INFO: ${#rm_only_files[@]} orphan deletion(s) (parent dir missing) — will stage via git rm --cached" >&2
  for f in "${rm_only_files[@]}"; do echo "  rm: $f" >&2; done
fi

if [[ ${#staged_del_files[@]} -gt 0 ]]; then
  echo "[$SCRIPT_NAME] INFO: ${#staged_del_files[@]} already-staged deletion(s) (porcelain \"D \") — routed out of the git-add batch and re-staged idempotently via git rm --cached (g-115-1620: prevents the pathspec-not-found abort that would otherwise drop the whole commit)" >&2
  for f in "${staged_del_files[@]}"; do echo "  staged-del: $f" >&2; done
fi

if [[ ${#cross_agent_files[@]} -gt 0 ]]; then
  echo "[$SCRIPT_NAME] INFO: namespace filter dropped ${#cross_agent_files[@]} cross-agent file(s) (committer=$MIND_AGENT, known agents=${known_agents[*]})" >&2
  for f in "${cross_agent_files[@]}"; do echo "  filtered (cross-agent): $f" >&2; done
fi

if [[ ${#cross_agent_uncommitted[@]} -gt 0 ]]; then
  echo "[$SCRIPT_NAME] WARN: cross-agent mtime filter dropped ${#cross_agent_uncommitted[@]} file(s) (untracked OR modified) predating committer.claimed_at ($committer_claimed_at_iso) — likely partner WIP at neutral paths" >&2
  for f in "${cross_agent_uncommitted[@]}"; do echo "  filtered (cross-agent-uncommitted): $f" >&2; done
  echo "[$SCRIPT_NAME] HINT: pass --include-untracked to override the filter (rare; only when committer legitimately authored these files before claiming)" >&2
fi

if [[ ${#cross_agent_concurrent_partner[@]} -gt 0 ]]; then
  echo "[$SCRIPT_NAME] WARN: concurrent-partner filter dropped ${#cross_agent_concurrent_partner[@]} file(s) edited during a partner's active in_flight at neutral paths (committer=$MIND_AGENT) — likely partner work in another iteration" >&2
  for entry in "${cross_agent_concurrent_partner[@]}"; do
    IFS='|' read -r cp_path cp_partner cp_iso <<< "$entry"
    echo "  filtered (concurrent-partner): $cp_path (partner=$cp_partner in_flight @ $cp_iso)" >&2
  done
  echo "[$SCRIPT_NAME] HINT: pass --include-untracked to override the filter (rare; only when committer legitimately authored these files during the partner's iteration)" >&2
fi

if [[ ${#committer_authored_exempt[@]} -gt 0 ]]; then
  echo "[$SCRIPT_NAME] INFO: g-115-828 first-person-authorship exemption retained ${#committer_authored_exempt[@]} neutral-path file(s) the concurrent-partner filter would have dropped (committer=$MIND_AGENT authored them per own uncommitted-edits.jsonl despite partner in_flight)" >&2
  for entry in "${committer_authored_exempt[@]}"; do
    IFS='|' read -r ce_path ce_partner <<< "$entry"
    echo "  retained (committer-authored): $ce_path (partner=$ce_partner had concurrent in_flight; own-log overrode)" >&2
  done
fi

if [[ ${#committer_authored_log_exempt[@]} -gt 0 ]]; then
  echo "[$SCRIPT_NAME] INFO: g-115-1620 first-person-authorship exemption retained ${#committer_authored_log_exempt[@]} neutral-path file(s) the partner-uncommitted-log filter would have dropped (committer=$MIND_AGENT recorded them in its OWN uncommitted-edits.jsonl despite a partner ALSO recording them — g-115-695 between-claim double-recording)" >&2
  for entry in "${committer_authored_log_exempt[@]}"; do
    IFS='|' read -r cle_path cle_partner <<< "$entry"
    echo "  retained (committer-authored-log): $cle_path (partner=$cle_partner also recorded; own-log overrode)" >&2
  done
fi

if [[ ${#cross_agent_partner_uncommitted_log[@]} -gt 0 ]]; then
  echo "[$SCRIPT_NAME] WARN: partner-uncommitted-log filter dropped ${#cross_agent_partner_uncommitted_log[@]} file(s) recorded in OTHER agent's uncommitted-edits.jsonl (committer=$MIND_AGENT) — closes g-115-695 between-claim attribution gap" >&2
  for entry in "${cross_agent_partner_uncommitted_log[@]}"; do
    IFS='|' read -r pl_path pl_partner <<< "$entry"
    echo "  filtered (partner-uncommitted-log): $pl_path (partner=$pl_partner)" >&2
  done
  echo "[$SCRIPT_NAME] HINT: pass --include-untracked to override the filter (rare; only when committer legitimately authored these files during the partner's between-claim window)" >&2
fi

if [[ ${#session_excluded[@]} -gt 0 ]]; then
  echo "[$SCRIPT_NAME] WARN: session scope left ${#session_excluded[@]} path(s) UNCOMMITTED — no edit record ties them to session $SESSION_SID (committer=$MIND_AGENT). Each is another session's work in progress, or a change no recorder sees (a deletion, a command-made edit outside core/ and .claude/):" >&2
  for f in "${session_excluded[@]}"; do echo "  filtered (not-this-session): $f" >&2; done
fi
if [[ ${#worker_stop_excluded[@]} -gt 0 ]]; then
  echo "[$SCRIPT_NAME] WARN: worker-stop scope left ${#worker_stop_excluded[@]} path(s) UNCOMMITTED — no g-* execution-diary entry ties them to this unit (committer=$MIND_AGENT). They are not swept onto the stop flush (g-378-18178):" >&2
  for f in "${worker_stop_excluded[@]}"; do echo "  filtered (worker-stop-not-diary-named): $f" >&2; done
fi
if [[ ${#session_contested[@]} -gt 0 ]]; then
  echo "[$SCRIPT_NAME] WARN: session scope left ${#session_contested[@]} path(s) UNCOMMITTED — session $SESSION_SID changed each one, but another writer also changed it after its last commit, and a file is staged whole (committer=$MIND_AGENT):" >&2
  for entry in "${session_contested[@]}"; do
    IFS='|' read -r sc_path sc_by <<< "$entry"
    echo "  filtered (also-changed-by-another): $sc_path (other: $sc_by)" >&2
  done
fi
if [[ ${#session_excluded[@]} -gt 0 || ${#session_contested[@]} -gt 0 ]]; then
  echo "[$SCRIPT_NAME] HINT: if one IS yours, confirm \`git diff -- <path>\` shows only your change, then commit it by pathspec: git commit -m MSG -- <path> (guard-836)." >&2
fi

# --- Stash-overlap filter (, amended ) -------------------
# Defends against the rb-1127 / 3c4a61c4 stash-clobber incident: when agent A
# stashes work (or an external `git stash push` runs) and a partner's
# iteration-commit later sweeps up the recovered files, the partner's signature
# wrongly attributes A's authorship. Probe `git stash list`; if any stashed
# path overlaps the committer's staged set, drop those files from this commit
# and emit a warning naming the stash SHA so the original author can recover.
#
#  — the OWNER-RECOVERY INVERSION. The original premise is that the
# STASH holds partner work and the committer is the interloper. The opposite
# is at least as common in this repo: a partner stashed the committer's
# uncommitted work to clear the shared tree, so the stash holds the
# committer's work and the filter becomes a PERMANENT block on recovery —
# every retry re-drops the exact file being recovered, and the printed remedy
# (`git checkout <sha> -- <path>`) is actively WRONG once upstream moved: it
# restores the stash-era version and silently reverts landed changes at the
# same anchor (measured: 512 lines of a partner's landed, tested work).
# Three changes, each measured from the incident traces:
#   1. --override-stash-overlap <justification>: the audited owner-recovery
#      escape. With a non-empty justification the overlapping files are
#      RETAINED in this commit under the committer's signature — recovery
#      completes without dropping a stash. The stash is NEVER dropped by this
#      script: recovery is re-staging, not destroying the recovery pointer.
#      Empty justification = usage error (an unattributed override is the
#      un-ownable case this flag exists to make ownable).
#   2. Ownership-aware warning + correct-or-absent hint: the committer's OWN
#      session/uncommitted-edits.jsonl is the per-edit SSOT () — a
#      filtered path present there proves the committer authored it, which IS
#      the inversion, so the warning says so. The bare-checkout remedy is
#      printed ONLY where it is safe for that path (stash blob == HEAD blob,
#      or path absent from HEAD). Diverged or unresolvable => a 3-way
#      reconcile hint, never the bare checkout (a wrong remedy printed with
#      authority is more dangerous than no remedy).
#   3. LOUD orphan-stash case (ZDS append, omni 2026-09-29): a stash that is
#      OLD (>=7 days) OR carries a clone-sanitize/provisioning label AND
#      intersects live-store paths gets a loud warning naming the stash, its
#      age, the stores dropped, and the archive-then-drop remedy — not the
#      generic partner-work HINT. An archive built from `git stash show -p`
#      is TRACKED-ONLY: the untracked parent (^3) must be captured too.
declare -a stash_filtered_files=()
declare -a stash_overlap_log=()   # entries: "sha8|ref|path"
declare -A stash_overlap_meta=()  # sha8 -> "age_days|message" (loud case)
declare -A stash_full_sha_by_prefix=()  # sha8 -> full sha (loud case)
# Live-store intersection for the orphan case: the governed stores a stale
# stash silently holds hostage (measured: 8 live stores per commit on ZDS —
# world/*.jsonl, agents/<a>/*.jsonl, agents/<a>/session/*, meta/*.jsonl,
# team-state/<a>.yaml).
_stash_live_store_re='^(world/[^/]+\.jsonl|meta/[^/]+\.jsonl|agents/[^/]+/([^/]+\.jsonl|session/[^ ]+|temp/[^ ]+)|(world/)?team-state/[^ ]+\.yaml)$'

# Validate the override flag BEFORE doing work: a whitespace-only
# justification is an empty one (mirrors the --session-sid empty-id refusal,
#  — an error, not a fallback).
if [[ -n "$STASH_OVERRIDE" ]] && [[ -z "${STASH_OVERRIDE//[[:space:]]/}" ]]; then
  echo "[$SCRIPT_NAME] ERROR: --override-stash-overlap was given an empty (whitespace-only) justification. The override is AUDITED (stderr + output JSON stash_override field); an unattributed owner-recovery is exactly the un-ownable case this flag exists to make ownable (g-115-6267)." >&2
  exit 1
fi

_stash_now_epoch=$(date +%s 2>/dev/null || echo 0)
if [[ ${#staged_files[@]} -gt 0 ]]; then
  while IFS=$'\t' read -r stash_sha stash_ref stash_date stash_msg; do
    [[ -z "$stash_sha" ]] && continue
    stash_full_sha_by_prefix["${stash_sha:0:8}"]="$stash_sha"
    # Age in whole days; an unparseable date degrades to 0 — the loud case
    # then keys on the label alone, and a date probe must never break the
    # filter itself.
    _so_age_days=0
    if [[ -n "$stash_date" ]]; then
      _so_epoch=$(date -d "$stash_date" +%s 2>/dev/null || echo 0)
      if [[ "$_so_epoch" -gt 0 && "$_stash_now_epoch" -gt 0 ]]; then
        _so_age_days=$(( (_stash_now_epoch - _so_epoch) / 86400 ))
        [[ $_so_age_days -lt 0 ]] && _so_age_days=0
      fi
    fi
    stash_overlap_meta["${stash_sha:0:8}"]="${_so_age_days}|${stash_msg}"
    declare -A _stash_paths=()
    while IFS= read -r stash_path; do
      [[ -z "$stash_path" ]] && continue
      _stash_paths["$stash_path"]=1
    done < <(git -C "$REPO" stash show --name-only "$stash_sha" 2>/dev/null || true)
    for i in "${!staged_files[@]}"; do
      sf="${staged_files[$i]}"
      if [[ -n "${_stash_paths[$sf]:-}" ]]; then
        stash_filtered_files+=("$sf")
        stash_overlap_log+=("${stash_sha:0:8}|${stash_ref}|${sf}")
        # Direction 1: the audited owner-recovery override RETAINS the file
        # (no unset below). The stash stays intact — recovery is re-staging,
        # never a drop.
        if [[ -z "$STASH_OVERRIDE" ]]; then
          unset 'staged_files[i]'
        fi
      fi
    done
    unset _stash_paths
  done < <(git -C "$REPO" stash list --format="%H%x09%gd%x09%cI%x09%s" 2>/dev/null || true)
  staged_files=("${staged_files[@]}")
fi

if [[ ${#stash_filtered_files[@]} -gt 0 ]]; then
  if [[ -n "$STASH_OVERRIDE" ]]; then
    echo "[$SCRIPT_NAME] AUDIT (g-115-6267 stash-overlap override): committing ${#stash_filtered_files[@]} stash-overlapping file(s) under committer=${MIND_AGENT:-unset} on audited override — the stash stays intact. Justification: $STASH_OVERRIDE" >&2
  else
    echo "[$SCRIPT_NAME] WARN: stash-overlap filter dropped ${#stash_filtered_files[@]} file(s) matching git stash entries (committer=${MIND_AGENT:-unset}) — a staged file must not commit over a live stash entry (rb-1127 / 3c4a61c4 pattern). Ownership of the stashed work is NOT assumed — check each path below against your own session/uncommitted-edits.jsonl before choosing a recovery (g-115-6267)." >&2
  fi
  # Per-path recovery guidance. The (sha8,path) verdict is cached so a path
  # hit by two stashes is probed once (two rev-parses per path).
  declare -A _so_path_verdict=()
  for entry in "${stash_overlap_log[@]}"; do
    IFS='|' read -r so_sha so_ref so_path <<< "$entry"
    if [[ -n "$STASH_OVERRIDE" ]]; then
      echo "  overridden (stash-overlap): $so_path (stash=$so_sha $so_ref — committed under committer signature on audited override; stash intact)" >&2
      continue
    fi
    # Direction 2: is the bare `git checkout <sha> -- <path>` actually SAFE
    # for this path? It restores the stash-era version, so it silently
    # reverts upstream work that landed at the same anchor after the stash.
    _so_key="${so_sha}|${so_path}"
    if [[ -z "${_so_path_verdict[$_so_key]:-}" ]]; then
      _so_stash_blob=$(git -C "$REPO" rev-parse -q --verify "${so_sha}:${so_path}" 2>/dev/null || true)
      _so_head_blob=$(git -C "$REPO" rev-parse -q --verify "HEAD:${so_path}" 2>/dev/null || true)
      if [[ -z "$_so_head_blob" ]]; then
        _so_path_verdict[$_so_key]="safe"      # absent from HEAD: nothing to regress
      elif [[ -n "$_so_stash_blob" && "$_so_stash_blob" == "$_so_head_blob" ]]; then
        _so_path_verdict[$_so_key]="safe"      # unchanged since the stash base
      elif [[ -z "$_so_stash_blob" ]]; then
        _so_path_verdict[$_so_key]="unknown"   # unresolvable (staged deletion?)
      else
        _so_path_verdict[$_so_key]="diverged"  # upstream moved: bare checkout REVERTS it
      fi
    fi
    _so_verdict="${_so_path_verdict[$_so_key]}"
    # Direction 2 (ownership): a committer own-log hit IS the inversion —
    # the file may be the committer's own work that a partner stashed.
    _so_own_note=""
    if _committer_authored_hit "$so_path" 2>/dev/null; then
      _so_own_note=" — committer own-log (uncommitted-edits.jsonl, match=${_CAP_HIT:-}) records an edit here: this may be YOUR work a partner stashed (owner-recovery inversion, g-115-6267); recover with --override-stash-overlap \"<why it is yours>\""
    fi
    if [[ "$_so_verdict" == "safe" ]]; then
      echo "  filtered (stash-overlap): $so_path (stash=$so_sha $so_ref — original author recovers via: git checkout $so_sha -- $so_path; HEAD unchanged for this path since the stash)${_so_own_note}" >&2
    else
      _so_why="upstream HEAD has moved since the stash (a bare 'git checkout $so_sha -- $so_path' would REVERT landed work — g-115-6267)"
      [[ "$_so_verdict" == "unknown" ]] && _so_why="the stashed blob is unresolvable (staged deletion?)"
      echo "  filtered (stash-overlap): $so_path (stash=$so_sha $so_ref — DO NOT use bare 'git checkout $so_sha -- $so_path': $_so_why. Reconcile 3-way: 'git show $so_sha -- $so_path' against current, or 'git stash show -p $so_sha -- $so_path | git apply --3way -')${_so_own_note}" >&2
    fi
  done
  if [[ -z "$STASH_OVERRIDE" ]]; then
    echo "[$SCRIPT_NAME] HINT: if these files ARE legitimately yours (a partner stashed your work to clear the shared tree), re-run with --override-stash-overlap \"<why it is yours>\" to commit them under your signature — the stash is left intact. Inspect entries via 'git stash list / git stash show <ref>'. A stash that holds NOBODY's work (provisioning/clone residue) must NOT be recovered this way — see the loud orphan-stash warning below if one fired." >&2
    # Direction 3: LOUD orphan-stash case ( ZDS append). Fires per
    # stash when (OLD >= 7 days OR clone-sanitize/provisioning-labelled) AND
    # the stash intersects live-store paths. The generic HINT above reads as
    # routine hygiene; the measured incident had a 7-week-old provisioning
    # stash silently dropping 8 live stores per commit, surfaced only as WARN
    # lines that said "likely partner work". This block is loud by design.
    declare -A _so_loud_done=()
    for entry in "${stash_overlap_log[@]}"; do
      IFS='|' read -r so_sha so_ref so_path <<< "$entry"
      [[ -n "${_so_loud_done[$so_sha]:-}" ]] && continue
      _so_loud_done[$so_sha]=1
      IFS='|' read -r so_age so_msg <<< "${stash_overlap_meta[$so_sha]:-0|}"
      _so_labelled=0
      printf '%s' "$so_msg" | grep -qiE 'clone-sanitize|provisioning' && _so_labelled=1
      # Live-store intersection: ANY path of this stash on a governed store
      # (the measured drop set: world/*.jsonl, agents/<a>/*.jsonl,
      # agents/<a>/session/*, meta/*.jsonl, team-state/<a>.yaml).
      _so_stores_dropped=()
      while IFS= read -r _so_sp; do
        [[ -z "$_so_sp" ]] && continue
        [[ "$_so_sp" =~ $_stash_live_store_re ]] && _so_stores_dropped+=("$_so_sp")
      done < <(git -C "$REPO" stash show --name-only "${stash_full_sha_by_prefix[$so_sha]:-$so_sha}" 2>/dev/null || true)
      [[ ${#_so_stores_dropped[@]} -eq 0 ]] && continue
      if [[ "$so_age" -ge 7 || $_so_labelled -eq 1 ]]; then
        _so_why_loud="age=${so_age}d"
        [[ $_so_labelled -eq 1 ]] && _so_why_loud="${_so_why_loud}, label='${so_msg:0:80}'"
        echo "[$SCRIPT_NAME] *** LOUD: ORPHAN STASH INTERSECTS LIVE STORES *** (g-115-6267)" >&2
        echo "  stash ${so_sha} (${so_ref}): ${_so_why_loud}" >&2
        echo "  live stores this stash overlaps (dropped from this commit, held hostage on EVERY commit):" >&2
        for _so_sd in "${_so_stores_dropped[@]}"; do echo "    $_so_sd" >&2; done
        echo "  This stash holds NOBODY's active work (provisioning/clone residue or long-stale). Remedy is archive-then-drop, NOT recovery:" >&2
        echo "    1. ARCHIVE FIRST (tracked-only `git stash show -p` MISSES the untracked parent):" >&2
        echo "         git stash show -p ${stash_full_sha_by_prefix[$so_sha]:-$so_sha} > <archive>/<ref>.patch" >&2
        echo "         git show ${so_sha}^3 > <archive>/<ref>-untracked.patch 2>/dev/null || true   # ^3 = untracked-files parent" >&2
        echo "         git show ${so_sha}^2 > <archive>/<ref>-base.patch 2>/dev/null || true         # base tree (context)" >&2
        echo "    2. Verify the archive is complete (diff both patches against the stash blobs) BEFORE the drop." >&2
        echo "    3. git stash drop ${so_ref}   # only once the archive is verified (archive-before-delete)" >&2
        echo "  Do NOT use --override-stash-overlap on these files: recovering provisioning residue under an agent signature is mis-attribution, the opposite of the owner-recovery case." >&2
      fi
    done
  fi
  if [[ ${#staged_files[@]} -eq 0 && ${#rm_only_files[@]} -eq 0 && ${#staged_del_files[@]} -eq 0 ]]; then
    echo "[$SCRIPT_NAME] INFO: all candidate files filtered by stash-overlap — nothing to commit" >&2
    exit 0
  fi
fi

# --- Over-inclusion audit () ---------------------------------------
# Detection-only complement to the attribution filters above. Those filters are
# a DENYLIST: a neutral-path file is staged unless a partner signal fires
# (namespace / mtime-vs-claim / partner in_flight / partner-log / stash). An
# ORPHAN — a partner's uncommitted shared-path edit whose every signal has
# lapsed (partner not in_flight, edit post-dates committer claim, edit never
# recorded in any uncommitted-edits.jsonl) — is INDISTINGUISHABLE from the
# committer's own unlogged neutral edit. test_concurrent_partner_no_partner_in_
# flight_file_included pins that an own unlogged neutral file MUST stage, so an
# orphan cannot be auto-dropped here without over-excluding legitimate own work.
# Prevention at staging time is therefore impossible; this block makes the
# residual over-inclusion VISIBLE + post-hoc-correctable instead of silently
# swept under the committing goal_id (the  deep auto-override path).
# A flagged file is EITHER a recording gap (own edit missing from the own-log)
# OR a mis-attributed partner orphan — both actionable. The deny-vs-allow-list
# contract question is the design decision tracked by  / .
if [[ "$OUTCOME" == "deep" && ${#staged_files[@]} -gt 0 && -n "${MIND_AGENT:-}" && ${#known_agents[@]} -gt 0 ]]; then
  declare -a unattributed_neutral=()
  for sf in "${staged_files[@]}"; do
    # neutral-path test: first segment is not a known agent dir (mirrors the
    # agents/<agent>/ extraction the filters above use).
    if [[ "$sf" == agents/* ]]; then
      _oi_rest="${sf#agents/}"; _oi_top="${_oi_rest%%/*}"
    else
      _oi_top="${sf%%/*}"
    fi
    _oi_is_agent=0
    for a in "${known_agents[@]}"; do
      if [[ "$a" == "$_oi_top" ]]; then _oi_is_agent=1; break; fi
    done
    [[ $_oi_is_agent -eq 1 ]] && continue   # agent-dir paths handled by namespace filter
    # neutral path: flag if NOT positively attributed via the committer own-log.
    # : shared membership test (INVERTED polarity here — a MISS is
    # what flags). Without it, a new untracked directory that the filters above
    # correctly RETAIN is then reported as 'WITHOUT committer own-log
    # attribution', because porcelain hands this loop the directory while the
    # own-log holds its member files. That false AUDIT line was observed on
    # recovery commit 697e511ca0. Prefix-awareness is the right reading here
    # too, not merely the consistent one (guard-2601 — this consumer has a wider
    # scope than the filters): a directory with a member in the own log IS
    # committer-attributed, while a directory with NO own-logged member still
    # misses and is still flagged, preserving the genuine over-inclusion signal.
    if ! _committer_authored_hit "$sf"; then
      unattributed_neutral+=("$sf")
    fi
  done
  if [[ ${#unattributed_neutral[@]} -gt 0 ]]; then
    echo "[$SCRIPT_NAME] AUDIT (g-115-1426 over-inclusion): ${#unattributed_neutral[@]} neutral-path file(s) staged under goal=$GOAL_ID WITHOUT committer own-log attribution (committer=$MIND_AGENT). A partner's unrecorded shared-path edit is indistinguishable from the committer's own unlogged edit, so these cannot be auto-dropped without over-excluding legitimate own work (prevention at staging time is impossible) — review for mis-attribution:" >&2
    for f in "${unattributed_neutral[@]}"; do echo "  unattributed (over-inclusion-risk): $f" >&2; done
    echo "[$SCRIPT_NAME] HINT: reliable attribution requires the edit to be recorded in agents/<agent>/session/uncommitted-edits.jsonl. A flagged OWN file => recording gap; a flagged PARTNER file => mis-attribution. Deny-vs-allow-list design: g-115-1182." >&2
  fi
fi

# --- Backend-conditional temp durability () ------------------------
# .gitignore carries a blanket `agents/*/temp/*`. Its stated rationale is that
# temp durability comes from the own-cloud S3 sweep, "NOT by git". That holds on
# own-cloud and is FALSE on STORAGE_BACKEND=local: no sweep runs, git ignores
# temp/, so working docs staged there have ZERO durability mechanism. Measured
# 2026-07-28 on a local-backend deployment: 11 undrained .md working docs would
# have been lost on clone.
#
# WHY THE FIX LIVES HERE AND NOT IN .gitignore: gitignore has no conditionals,
# so "track only when STORAGE_BACKEND=local" is inexpressible in it.
# .git/info/exclude is machine-local and does NOT travel to fresh boxes — that
# was precisely the  bug the blanket ignore rule was created to fix.
# The condition must live in code, and this script is the staging chokepoint.
#
# WHY CONDITIONAL AND NOT UNCONDITIONAL: measured 266 root .md/.json under
# agents/*/temp/ in this repo. This deployment is own-cloud, where S3 already
# provides the durability, so unconditional tracking would add 266 files of pure
# churn to the deployment that does not need it.
#
# SCOPE IS DELIBERATELY NARROW — three separate restrictions, each load-bearing:
#   1. OWN AGENT ONLY. Never force-add a partner's temp/. Over-inclusion of a
#      partner path is the guard-834 failure mode and is un-preventable at
#      staging time once it happens (), so it is excluded up front.
#   2. ROOT LEVEL ONLY (-maxdepth 1). Subdirs are goal-scratch and temp/drained/
#      is an archive of already-encoded material; neither is an undrained
#      working doc. This is the population the incident was actually about.
#   3. *.md ONLY. The own-cloud durable contract (owncloud_sync.py)
#      covers root *.md AND *.json, but that contract is itself over-broad: in
#      real usage every root .json is a scratch dump (an 847 KB table scan, a
#      1.5 MB bank dump, 0-byte probes — ~3.5 MB synced as if durable). Rather
#      than inherit a known-too-wide rule, this takes the defensible half.
#      Whether .json belongs in the own-cloud contract at all is tracked
#      separately as that goal's SECOND FINDING.
#
# Backend resolution copies the established idiom from check-prerequisites.sh
# (live env first, else one grepped line from .env.local — never sourcing the
# file, so no credentials enter this script's environment).
declare -a temp_force_files=()
_resolve_storage_backend() {
  local v="${STORAGE_BACKEND:-}"
  if [[ -z "$v" && -f "$REPO/.env.local" ]]; then
    v="$(grep -E '^[[:space:]]*STORAGE_BACKEND[[:space:]]*=' "$REPO/.env.local" 2>/dev/null \
        | tail -1 | sed -E 's/^[^=]*=[[:space:]]*//; s/[[:space:]]*#.*$//; s/[[:space:]]*$//')"
  fi
  printf '%s' "$v" | tr '[:upper:]' '[:lower:]'
}
if [[ -n "${MIND_AGENT:-}" && "$(_resolve_storage_backend)" == "local" ]]; then
  _temp_dir="$REPO/agents/$MIND_AGENT/temp"
  if [[ -d "$_temp_dir" ]]; then
    while IFS= read -r _tf; do
      [[ -n "$_tf" ]] && temp_force_files+=("agents/$MIND_AGENT/temp/$(basename "$_tf")")
    done < <(find "$_temp_dir" -maxdepth 1 -type f -name '*.md' 2>/dev/null | sort)
  fi
fi

# --- Oversize-file filter () --------------------------------------
# A file the size gate would refuse (pre-commit Gate 18, check-staged-blob-size.py)
# is LEFT OUT of this commit and named, and the rest commits. Without this the
# gate refuses the whole commit and leaves the index staged, which strands the
# box (guard-6555). The filter also looks INSIDE a new directory: porcelain shows
# an untracked directory as ONE entry, so on 2026-12-18 a 124 MiB listing rode
# into commit e23e119826 as one of 175 files under a single "?? <dir>/" line.
# A file that is its own entry is dropped from staged_files (rb-1187 shape). A
# file inside a directory entry cannot be dropped that way, so an exclude
# pathspec keeps it out of every git call below that takes staged_files; a
# directory left with nothing else is dropped whole, because a pathspec commit
# aborts on a pathspec that matches no file git knows. The gate's own script
# decides, so the two cannot disagree; a fault of its own lists nothing, and the
# gate still stands behind the sweep.
declare -a oversize_skipped=()  # "bytes|tier|path" for each file left out
declare -a size_excludes=()     # ":(exclude,literal)<path>" for a file inside a directory entry
_os_gate="$(dirname "${BASH_SOURCE[0]}")/check-staged-blob-size.py"
if [[ -f "$_os_gate" ]] && [[ ${#staged_files[@]} -gt 0 || ${#temp_force_files[@]} -gt 0 ]]; then
  if command -v cygpath >/dev/null 2>&1; then _os_gate="$(cygpath -m "$_os_gate")"; fi
  _os_out="$($PYLAUNCH "$_os_gate" --list-worktree --repo "$REPO" -- "${staged_files[@]+"${staged_files[@]}"}" "${temp_force_files[@]+"${temp_force_files[@]}"}")" || _os_out=""
  if [[ -n "$_os_out" ]]; then
    declare -A _os_big=()    # every oversize file
    declare -A _os_drop=()   # a directory entry left with nothing to commit
    declare -A _os_entry=()  # an oversize file that is an entry of its own
    while IFS=$'\t' read -r _os_bytes _os_tier _os_path; do
      [[ -n "$_os_path" ]] || continue
      if [[ "$_os_tier" == "dir-empty" ]]; then
        _os_drop["$_os_path"]=1
      else
        _os_big["$_os_path"]=1
        oversize_skipped+=("$_os_bytes|$_os_tier|$_os_path")
      fi
    done <<< "$_os_out"
    for i in "${!staged_files[@]}"; do
      sf="${staged_files[$i]}"
      if [[ -n "${_os_big[$sf]:-}" ]]; then
        _os_entry["$sf"]=1
        unset 'staged_files[i]'
      elif [[ -n "${_os_drop[$sf]:-}" ]]; then
        unset 'staged_files[i]'
      fi
    done
    staged_files=("${staged_files[@]}")
    for i in "${!temp_force_files[@]}"; do
      sf="${temp_force_files[$i]}"
      if [[ -n "${_os_big[$sf]:-}" ]]; then
        _os_entry["$sf"]=1
        unset 'temp_force_files[i]'
      fi
    done
    temp_force_files=("${temp_force_files[@]}")
    for _os_path in "${!_os_big[@]}"; do
      [[ -n "${_os_entry[$_os_path]:-}" ]] || size_excludes+=(":(exclude,literal)$_os_path")
    done
    unset _os_big _os_drop _os_entry
    if [[ ${#oversize_skipped[@]} -gt 0 ]]; then
      echo "[$SCRIPT_NAME] WARN: ${#oversize_skipped[@]} file(s) too large for git LEFT OUT of this commit. Each stays in the working tree, uncommitted, and is left out again at every commit until it is dealt with:" >&2
      for entry in "${oversize_skipped[@]}"; do
        IFS='|' read -r _os_bytes _os_tier _os_path <<< "$entry"
        echo "  left out (oversize, $_os_tier): $_os_path ($_os_bytes bytes)" >&2
      done
      echo "[$SCRIPT_NAME] HINT: compress the file, keep only the part you need, or move it under agents/<agent>/temp/ (git-ignored). The two limits and the one override are in core/scripts/check-staged-blob-size.py." >&2
    fi
    if [[ ${#staged_files[@]} -eq 0 && ${#rm_only_files[@]} -eq 0 && ${#staged_del_files[@]} -eq 0 && ${#temp_force_files[@]} -eq 0 ]]; then
      echo "[$SCRIPT_NAME] INFO: every candidate file was left out as too large for git — nothing to commit" >&2
      exit 0
    fi
  fi
fi

# --- Dry-run output ----------------------------------------------------------
if [[ $DRY_RUN -eq 1 ]]; then
  echo "[$SCRIPT_NAME] DRY-RUN — would commit in $REPO:"
  echo "---"
  echo "$commit_msg"
  echo "---"
  echo "files to stage (git add):"
  for f in "${staged_files[@]}"; do echo "  $f"; done
  if [[ ${#temp_force_files[@]} -gt 0 ]]; then
    echo "files to stage (git add -f — local-backend temp durability, g-115-3759):"
    for f in "${temp_force_files[@]}"; do echo "  $f"; done
  fi
  if [[ ${#rm_only_files[@]} -gt 0 ]]; then
    echo "files to stage (git rm --cached):"
    for f in "${rm_only_files[@]}"; do echo "  $f"; done
  fi
  if [[ ${#staged_del_files[@]} -gt 0 ]]; then
    echo "files already staged for deletion (git rm --cached, idempotent):"
    for f in "${staged_del_files[@]}"; do echo "  $f"; done
  fi
  if [[ ${#oversize_skipped[@]} -gt 0 ]]; then
    echo "left out as too large for git (not staged):"
    for entry in "${oversize_skipped[@]}"; do
      IFS='|' read -r _os_bytes _os_tier _os_path <<< "$entry"
      echo "  $_os_path ($_os_bytes bytes, $_os_tier)"
    done
  fi
  exit 0
fi

# --- Stale git-lock auto-recovery (, guard-883) --------------------
# A git process that crashes mid add/commit on the shared 6-agent tree leaves
# .git/index.lock (+ a sibling .git/<op>-<PID>.lock), which blocks EVERY agent's
# next commit until cleared. Incident 2026-06-27: PID 51452 crashed mid git-add,
# silently blocking bravo 's deep-close commit and echo's commit until
# the lock was cleared by hand. This helper clears a VERIFIABLY-STALE lock and
# lets the caller retry ONCE; it returns 0 only when ALL guard-883 conditions
# hold (any doubt -> 1, caller surfaces the original failure). It MUST NOT clear
# a LIVE lock (a partner's in-progress commit) -- that corrupts the index
# (guard-853/guard-883). Every branch errs toward NOT clearing.
# --- Commit-failure classification + refusal signal () -------------
# ONE source of truth for "is this git-commit failure worth retrying?". The
# retry loop below and the stale-lock recovery it guards both key on THIS
# predicate, so the two can never drift apart into disagreeing opinions about
# what "transient" means.
#
# The signature list is deliberately unchanged from what the stale-lock
# recovery already used () -- that was this script's existing encoded
# belief about the one transient failure mode a commit hits here; the fix is to
# stop retrying everything ELSE, not to widen this.
#
# The shape is load-bearing twice over (). It is an -E alternation,
# not -i with two -e patterns: Git for Windows' grep 3.0 aborts on that shape
# (rc=134), which read as "not transient" on every box that ships it. And it
# reads a here-string, not a pipe: under pipefail, a large output SIGPIPEs the
# producer once grep -q has matched, which is a false negative (guard-3132).
_commit_failure_is_transient() {
  grep -qiE "index\.lock|Another git process" <<< "${1:-}"
}

# Persistent, machine-readable record of a DETERMINISTIC commit refusal
# ( outcome 2). The refusal already printed one stderr line, but that
# line lands inside iteration-close's long output and scrolls past -- which is
# precisely how a box stranded 52 commits behind for 1h47m without the cause
# ever being visible. This file survives to the next iteration so
# iteration-push's INTEGRATE-DEFER STREAK message can name the real cause and
# print the staged set (outcome 3).
_commit_refusal_signal_path=""
_record_commit_refusal() {
  local dir sig out
  [[ -n "${MIND_AGENT:-}" ]] || return 0
  dir="$REPO/agents/$MIND_AGENT/session"
  [[ -d "$dir" ]] || return 0
  sig="$dir/commit-refused.json"
  _commit_refusal_signal_path="$sig"
  # Values travel by ENV, never interpolated into the heredoc (guard-165): the
  # refusal output is arbitrary hook text and would otherwise be a quoting hole.
  # stderr is deliberately NOT silenced (guard-114) -- a signal that failed to
  # write is exactly the thing an operator must be told about.
  #
  # The refusal output is cut HERE, in the shell, before it becomes an environment
  # string (): Linux caps ONE env string at 131072 bytes and this list
  # reaches date and the python child alike, so a larger output failed both execs and
  # the `|| true` lost the signal. The python still owns the 4000-character cut; this
  # one only leaves it more than 4000 characters to slice from, which 16000 does in
  # any locale (at most 4 bytes a character). CR_STAGED is bounded by head -40.
  out="${2:-}"
  CR_RC="${1:-}" CR_OUT="${out:0:16000}" CR_REPO="$REPO" CR_SIG="$sig" CR_AGENT="${MIND_AGENT:-}" \
  CR_STAGED="$(git -C "$REPO" diff --cached --name-only 2>/dev/null | head -40 | tr '\n' '\f' || true)" \
  CR_TS="$(date +%Y-%m-%dT%H:%M:%S)" \
  $PYLAUNCH - <<'CRPYEOF' || true
import json, os
staged = [s for s in os.environ.get("CR_STAGED", "").split("\f") if s]
rec = {
    "ts": os.environ.get("CR_TS", ""),
    "source": "iteration-commit",
    "event": "commit_refused_deterministic",
    "goal": "g-115-9807",
    "agent": os.environ.get("CR_AGENT", ""),
    "repo": os.environ.get("CR_REPO", ""),
    "rc": os.environ.get("CR_RC", ""),
    "refusal_output": os.environ.get("CR_OUT", "")[:4000],
    "staged_paths": staged,
    "staged_count": len(staged),
}
with open(os.environ["CR_SIG"], "w", encoding="utf-8") as fh:
    json.dump(rec, fh, indent=1)
    fh.write("\n")
CRPYEOF
}

# The judgement lives in _git_index_lock.py, shared with iteration-push.sh and the
# watchdog (). ITERATION_COMMIT_GIT_LOCK_STALE_S overrides its bound.
clear_stale_git_lock_if_dead() {
  # In a linked worktree .git is a file and the lock lives under the main repo's
  # .git/worktrees/<name>/, so ask git where the git dir is (PR 72 follow-up).
  local gitdir
  gitdir="$(git -C "$REPO" rev-parse --absolute-git-dir 2>/dev/null)" || gitdir="$REPO/.git"
  [[ -f "$gitdir/index.lock" ]] || return 1        # no index.lock -- nothing to clear
  local lib out repo="$REPO"
  local -a bound=()
  lib="$(dirname "${BASH_SOURCE[0]}")/_git_index_lock.py"
  if command -v cygpath >/dev/null 2>&1; then    # native python reads no /c/ path
    lib="$(cygpath -m "$lib" || printf '%s' "$lib")"
    repo="$(cygpath -m "$repo" || printf '%s' "$repo")"
  fi
  [[ -n "${ITERATION_COMMIT_GIT_LOCK_STALE_S:-}" ]] && bound=(--min-age "$ITERATION_COMMIT_GIT_LOCK_STALE_S")
  if out="$($PYLAUNCH "$lib" clear --repo "$repo" ${bound[@]+"${bound[@]}"} 2>&1)"; then
    echo "[$SCRIPT_NAME] WARN: cleared VERIFIABLY-STALE git lock -- $out -- guard-883, retrying once" >&2
    return 0
  fi
  echo "[$SCRIPT_NAME] WARN: .git/index.lock NOT cleared (guard-853/883) -- $out" >&2
  return 1
}

# --- Session scope: pre-stage snapshot () -------------------------
# What the index held BEFORE this call stages anything, so a refused commit can
# undo exactly this call's staging and leave everyone else's alone (guard-741:
# never discard another session's staged work).
declare -A pre_staged_paths=()
if [[ $SESSION_SCOPE -eq 1 ]]; then
  while IFS= read -r _ps; do
    [[ -n "$_ps" ]] && pre_staged_paths["$_ps"]=1
  done < <(git -C "$REPO" diff --cached --name-only || true)
fi

# --- Append-only stub guard () ------------------------------------
# An append-only store whose working copy LOST rows HEAD holds (the stub a failed
# integrate leaves) is repaired before staging, or left out of this commit when
# it cannot be: committing the stub records the deletion.
if [[ ${#staged_files[@]} -gt 0 ]]; then
  # Hand python a native path (). iteration-close.sh runs this with MSYS_NO_PATHCONV=1
  # inherited, so the /c/... dirname of BASH_SOURCE is not converted, python cannot open the guard,
  # and the fallback below reads that as "nothing to leave out": the guard never ran on a loop
  # commit. No cygpath off Windows.
  _sg_py="$(dirname "${BASH_SOURCE[0]}")/append-only-stub-guard.py"
  if command -v cygpath >/dev/null 2>&1; then _sg_py="$(cygpath -m "$_sg_py")"; fi
  _sg_drop="$($PYLAUNCH "$_sg_py" --repo "$REPO" "${staged_files[@]}")" || _sg_drop=""
  if [[ -n "$_sg_drop" ]]; then
    _sg_kept=()
    for _p in "${staged_files[@]}"; do
      grep -qxF -- "$_p" <<< "$_sg_drop" || _sg_kept+=("$_p")
    done
    echo "[$SCRIPT_NAME] WARN: left out of this commit by the append-only stub guard: ${_sg_drop//$'\n'/ }" >&2
    staged_files=("${_sg_kept[@]+"${_sg_kept[@]}"}")
  fi
fi

# --- Stage + commit ----------------------------------------------------------
# A tracked file under an ignored DIRECTORY is listed by porcelain, and `git add -A -- <path>` stages
# it and still exits 1, which refused the whole commit and left the files staged (iteration-push then
# deferred the merge). `git add -u` takes such a path at rc 0.
_git_add_staged() {
  local p rc=0 covered=() rest=()
  local -A is_covered=()
  while IFS= read -r -d '' p; do
    is_covered["$p"]=1
  done < <(git -C "$REPO" ls-files -z -i -c --exclude-standard -- "${staged_files[@]}" 2>/dev/null)
  for p in "${staged_files[@]}"; do
    if [[ -n "${is_covered[$p]:-}" ]]; then covered+=("$p"); else rest+=("$p"); fi
  done
  if [[ ${#covered[@]} -gt 0 ]]; then
    git -C "$REPO" add -u -- "${covered[@]}" "${size_excludes[@]+"${size_excludes[@]}"}" || rc=$?
  fi
  if [[ ${#rest[@]} -gt 0 ]]; then
    git -C "$REPO" add -A -- "${rest[@]}" "${size_excludes[@]+"${size_excludes[@]}"}" || rc=$?
  fi
  return "$rc"
}

if [[ ${#staged_files[@]} -gt 0 ]]; then
  add_output=$(_git_add_staged 2>&1) || {
    # Stale-lock auto-recovery (): if the add failed on an index.lock
    # collision and the lock is verifiably stale, clear it and retry ONCE. The
    # commit retry's own predicate decides what a collision is, so the two paths
    # cannot disagree ().
    if _commit_failure_is_transient "$add_output" \
       && clear_stale_git_lock_if_dead; then
      _git_add_staged 2>&1 || {
        echo "[$SCRIPT_NAME] ERROR: git add failed in $REPO (after stale-lock clear+retry)" >&2
        exit 2
      }
      echo "[$SCRIPT_NAME] INFO: git add succeeded after stale-lock clear+retry (g-115-1673)" >&2
    else
      echo "[$SCRIPT_NAME] ERROR: git add failed in $REPO" >&2
      [[ -n "$add_output" ]] && echo "[$SCRIPT_NAME] last error: $add_output" >&2
      exit 2
    fi
  }
fi

# Exec bit for new core/scripts *.sh on Windows clones (). A fresh
# `git add` records a NEW shell script at 100644 here regardless of
# core.filemode (measured 2026-08-27 on a Windows clone under BOTH settings via
# a scratch GIT_INDEX_FILE), and a prior `git update-index --chmod=+x` does not
# survive the re-add above — so Gate 13 (check-sh-exec-bits --staged) refused
# the commit and the author had to bypass this script. Set the index mode
# directly for every staged shebang'd script; a no-op on Linux where the
# working-tree bit already carried it. This keeps the SHARED index right; it does not reach a
# NEW script's commit, because the pathspec commit discards it -- the private-index commit
# before the retry loop carries that (, guard-7752).
for _shf in "${staged_files[@]}"; do
  case "$_shf" in core/scripts/*.sh) ;; *) continue ;; esac
  [[ -f "$REPO/$_shf" ]] || continue
  [[ "$(head -c 2 "$REPO/$_shf" 2>/dev/null)" == "#!" ]] || continue
  git -C "$REPO" update-index --chmod=+x -- "$_shf" 2>/dev/null || true
done
unset _shf

# Local-backend temp durability (). `git add -A` above respects
# .gitignore, so these paths are invisible to it — an ignored file never appears
# in `git status --porcelain` and so never reaches staged_files. -f is the only
# way in, and it is why this is a SEPARATE add rather than a filter change.
#
# WARN-not-fail is deliberate: this is a durability ENHANCEMENT for one backend,
# never a precondition for the iteration commit itself. A failure here must not
# cost the agent its actual work commit, so it can never exit non-zero.
if [[ ${#temp_force_files[@]} -gt 0 ]]; then
  if git -C "$REPO" add -f -- "${temp_force_files[@]}" 2>/dev/null; then
    staged_files+=("${temp_force_files[@]}")
    echo "[$SCRIPT_NAME] INFO: force-added ${#temp_force_files[@]} local-backend temp doc(s) for durability (g-115-3759)" >&2
  else
    echo "[$SCRIPT_NAME] WARN: git add -f failed for temp durability paths (continuing — the work commit is unaffected)" >&2
  fi
fi

if [[ ${#rm_only_files[@]} -gt 0 ]]; then
  # --ignore-unmatch tolerates paths already absent from the index (idempotent).
  git -C "$REPO" rm --cached --ignore-unmatch -- "${rm_only_files[@]}" 2>&1 || {
    echo "[$SCRIPT_NAME] WARN: git rm --cached failed for orphan deletions (continuing)" >&2
  }
  # Append for JSON output so callers see what was staged.
  staged_files+=("${rm_only_files[@]}")
fi

if [[ ${#staged_del_files[@]} -gt 0 ]]; then
  # : already-staged deletions ("D "). The deletion is ALREADY in the
  # shared index, so this git rm --cached --ignore-unmatch is a defensive rc=0
  # no-op (the path is already absent from the index) — its real purpose was to
  # keep these paths OUT of the `git add -A` pathspec above (done at routing
  # time). --ignore-unmatch guarantees idempotence even on the already-removed
  # entry. Runs AFTER the add (line above) so the deletion paths never re-enter
  # the failing add batch.
  git -C "$REPO" rm --cached --ignore-unmatch -- "${staged_del_files[@]}" 2>&1 || {
    echo "[$SCRIPT_NAME] WARN: git rm --cached failed for staged deletions (continuing — deletion already in index)" >&2
  }
  # Append for JSON output so callers see the deletion was committed.
  staged_files+=("${staged_del_files[@]}")
fi

# Exec bit of a NEW shebang'd core/scripts *.sh through the commit (, guard-7752).
# The commit below is a pathspec (--only) commit: git builds a temporary index from HEAD and
# re-adds each path from the worktree, so a NEW file takes the worktree stat's mode (100644 on a
# Windows clone, and under core.filemode=false anywhere) and the `update-index --chmod=+x` above
# is discarded -- Gate 13 then refuses. Probe what a pathspec commit would record for each new
# shebang'd script with a scratch index, and ONLY when one would not be 100755 commit from a
# private index instead (rb-9959): HEAD plus the staged paths, +x on the new scripts, a plain
# commit. The private index holds only our paths, so this is not the bare shared-index commit
# guard-741 forbids. A healthy clone keeps the pathspec commit unchanged. Scripts already in
# HEAD keep HEAD's mode under --only and never enter the probe.
commit_private_index=""
_xbit_new=()
for _shf in "${staged_files[@]}"; do
  case "$_shf" in core/scripts/*.sh) ;; *) continue ;; esac
  [[ -f "$REPO/$_shf" ]] || continue
  [[ "$(head -c 2 "$REPO/$_shf" 2>/dev/null)" == "#!" ]] || continue
  git -C "$REPO" cat-file -e "HEAD:$_shf" 2>/dev/null && continue
  _xbit_new+=("$_shf")
done
unset _shf
if [[ ${#_xbit_new[@]} -gt 0 ]]; then
  _git_dir="$(git -C "$REPO" rev-parse --absolute-git-dir 2>/dev/null)" || _git_dir=""
  _probe_idx="$_git_dir/iteration-commit-probe.$$"
  if [[ -n "$_git_dir" ]]; then
    rm -f "$_probe_idx"
    if GIT_INDEX_FILE="$_probe_idx" git -C "$REPO" read-tree HEAD 2>/dev/null \
       && GIT_INDEX_FILE="$_probe_idx" git -C "$REPO" add -- "${_xbit_new[@]}" 2>/dev/null; then
      _probe_modes="$(GIT_INDEX_FILE="$_probe_idx" git -C "$REPO" ls-files -s -- "${_xbit_new[@]}" 2>/dev/null | cut -d' ' -f1 | sort -u | tr '\n' ' ')"
      if [[ "$_probe_modes" != "100755 " ]]; then
        commit_private_index="$_git_dir/iteration-commit-index.$$"
        echo "[$SCRIPT_NAME] INFO: a pathspec commit would record ${#_xbit_new[@]} new shebang'd script(s) at mode '${_probe_modes% }' - committing from a private index so they land 100755 (g-115-8031)" >&2
      fi
    fi
    rm -f "$_probe_idx" "$_probe_idx.lock"
  fi
  unset _git_dir _probe_idx _probe_modes
fi

# Commit via stdin to avoid arg-length issues with long messages.
# Multi-agent retry loop (): git natively serializes via .git/index.lock,
# but Windows-specific transient issues (antivirus scan holding files, sharing
# violations) can produce spurious commit failures even when conceptually correct.
# Retry up to 3 times with 1s backoff. Scope intentionally limited to commit (not
# add): the add operation is fast and less likely to collide. The mkdir-lock
# above () now closes the cross-agent authorship-bleed race; this retry
# handles transient infrastructure faults orthogonal to coordination semantics.
#
# PATHSPEC-SCOPED COMMIT (, guard-741, rb-1907): commit ONLY the
# attribution-filtered staged_files[] (which includes rm_only_files appended
# above), NOT the whole index. The cross-agent filters above gate what THIS
# script `git add`s, but a bare `git commit` commits the ENTIRE index -- so a
# concurrent partner's PRE-STAGED WIP (staged outside this script, e.g. by a
# partner mid-commit or a non-iteration-commit `git add`) was swept into this
# agent's commit regardless of the filters (observed: , ;
# alpha's deliverable swept into zeta's commit despite the partner-log filter
# correctly excluding it from staged_files[]). The `-- "${staged_files[@]}"`
# pathspec restricts the commit to exactly the intended paths (verified: git
# commit --only correctly commits adds+modifies+deletions and LEAVES foreign
# pre-staged entries staged+uncommitted for the partner's own commit). This is
# COMPLEMENTARY to the  detection audit, which covers the orthogonal
# orphan-IN-staged_files case (indistinguishable from own work, so detect-only).
# staged_files[] is guaranteed non-empty here (both-empty cases exit 0 at the
# filter-skip guards ~L882/L992 before reaching this commit).
# RETRY ONLY A KNOWN-TRANSIENT FAILURE (). A commit-msg or pre-commit
# HOOK refusal is a deterministic policy decision: the same input refuses
# identically every time, so spending the retry budget on it is pure cost AND
# misframes a content-policy refusal as an infrastructure blip. Measured
# 2026-09-12 (foxtrot, laptop-host): a hot-path-size-gate refusal burned all
# three attempts, printed ONE stderr line inside iteration-close's long output,
# and left the index STAGED -- after which every iteration-push deferred under
# guard-741 forever. 9 defers over 1h47m, ending 52 commits behind.
#
# THE PREDICATE IS INVERTED, and that inversion is what makes it gate-agnostic:
# retry ONLY on the known-transient signature, and treat every other non-zero rc
# as deterministic. A NEW commit-msg gate inherits the right handling for free
# because it simply is not on the transient whitelist -- no gate's message is
# ever string-matched, which is the goal's outcome 1. It also satisfies
# guard-3878: the predicate runs ONLY on the failure branch, so it can never
# match output that the success path also emits.
#
# MEASURED rc DISCRIMINATOR (2026-09-12, throwaway repo, this box): a commit-msg
# hook refusal and a pre-commit hook refusal BOTH exit 1; an index.lock
# collision exits 128 with "Another git process seems to be running". So rc
# alone is suggestive but NOT sufficient -- "nothing to commit" is also rc=1 --
# and the signature match stays the operative test, with rc recorded as evidence
# in the refusal signal.
#
# CONSIDERED AND REJECTED: a third arm for an UNCLASSIFIABLE failure. rb-9071 is
# a same-shaped discriminator that needed exactly such an arm, so the question is
# real rather than hypothetical. The safe direction is opposite here: a wrong
# RETRY burns the budget on a deterministic refusal and re-creates this very
# defect, while a wrong STOP surfaces a genuine error one attempt early with its
# full output preserved. Two arms, chosen deliberately -- not by omission.
MAX_RETRIES=3
RETRY_BACKOFF_S=1
commit_attempt=0
commit_success=0
commit_last_output=""
commit_rc=0
commit_deterministic=0
while [[ $commit_attempt -lt $MAX_RETRIES ]]; do
  commit_attempt=$((commit_attempt + 1))
  commit_rc=0
  # `$?` captured via `|| commit_rc=$?` is the command substitution's status,
  # i.e. the LAST command of the pipeline (git commit) -- the value wanted here,
  # so this is not the guard-1473 trap of reading $? for an EARLIER stage. The
  # `||` form is also what keeps `set -e` from aborting on a failed attempt.
  if [[ -n "$commit_private_index" ]]; then
    # Private-index commit (, rb-9959). Rebuilt per attempt from the CURRENT HEAD. HEAD
    # moving while the index is built would make this commit revert the mover's work (the tree is
    # built from the old HEAD), so that case aborts with "Another git process", which the retry
    # predicate above treats as transient: the next attempt rebuilds from the new HEAD.
    commit_last_output=$(
      exec 2>&1
      _h0="$(git -C "$REPO" rev-parse HEAD)" \
        && rm -f "$commit_private_index" \
        && GIT_INDEX_FILE="$commit_private_index" git -C "$REPO" read-tree HEAD \
        && GIT_INDEX_FILE="$commit_private_index" git -C "$REPO" add -A -f -- "${staged_files[@]}" "${size_excludes[@]+"${size_excludes[@]}"}" \
        && GIT_INDEX_FILE="$commit_private_index" git -C "$REPO" update-index --chmod=+x -- "${_xbit_new[@]}" \
        && { [[ "$(git -C "$REPO" rev-parse HEAD)" == "$_h0" ]] \
             || { echo "Another git process moved HEAD while the private index was built"; false; }; } \
        && echo "$commit_msg" | GIT_INDEX_FILE="$commit_private_index" git -C "$REPO" commit -F -
    ) || commit_rc=$?
  else
    commit_last_output=$(echo "$commit_msg" | git -C "$REPO" commit -F - -- "${staged_files[@]}" "${size_excludes[@]+"${size_excludes[@]}"}" 2>&1) || commit_rc=$?
  fi
  if [[ $commit_rc -eq 0 ]]; then
    commit_success=1
    if [[ $commit_attempt -gt 1 ]]; then
      echo "[$SCRIPT_NAME] INFO: commit succeeded on retry $commit_attempt/$MAX_RETRIES" >&2
    fi
    break
  fi
  if ! _commit_failure_is_transient "$commit_last_output"; then
    commit_deterministic=1
    break
  fi
  if [[ $commit_attempt -lt $MAX_RETRIES ]]; then
    # Stale-lock auto-recovery (): an index.lock-collision failure may
    # be a crashed holder's stale lock -- clear it (only if verifiably dead) so
    # the next retry can proceed. Never clears a live lock (guard-883). The
    # signature test that used to guard this call is now the loop's own retry
    # predicate above, so reaching here already establishes the lock shape.
    clear_stale_git_lock_if_dead || true
    echo "[$SCRIPT_NAME] WARN: commit attempt $commit_attempt/$MAX_RETRIES failed (will retry in ${RETRY_BACKOFF_S}s): $commit_last_output" >&2
    sleep "$RETRY_BACKOFF_S"
  fi
done

# Private-index commit (): it moved HEAD but not the shared index, so re-sync ONLY the
# committed paths there (never a bare reset: guard-741, rb-9959), then drop the private index.
if [[ -n "$commit_private_index" ]]; then
  if [[ $commit_success -eq 1 ]]; then
    git -C "$REPO" reset -q -- "${staged_files[@]}" 2>/dev/null \
      || echo "[$SCRIPT_NAME] WARN: could not re-sync the shared index for the committed paths (git reset -q -- <paths>)" >&2
  fi
  rm -f "$commit_private_index" "$commit_private_index.lock"
fi

if [[ $commit_success -eq 0 ]]; then
  if [[ $commit_deterministic -eq 1 ]]; then
    # Session scope (): undo THIS call's staging, so nothing is left in
    # the shared index for another session's commit or merge to absorb
    # (guard-5824 harm 1) and no push wedges on it (guard-6555). Pathspec form
    # only: it rewrites index entries and never moves HEAD, and the working tree
    # keeps every change, so nothing is discarded. Stderr stays visible and the
    # result is READ BACK, never taken from the rc (guard-3799); a failed restore
    # falls through to the default branch below, which records the refusal.
    if [[ $SESSION_SCOPE -eq 1 ]]; then
      declare -a _restore=()
      for _sf in "${staged_files[@]}"; do
        if [[ -z "${pre_staged_paths["$_sf"]:-}" ]]; then _restore+=("$_sf"); fi
      done
      _left=""
      if [[ ${#_restore[@]} -gt 0 ]]; then
        git -C "$REPO" reset -q -- "${_restore[@]}" >&2 || true
        _left=$(git -C "$REPO" diff --cached --name-only -- "${_restore[@]}" || echo "read-back failed")
      fi
      if [[ -z "$_left" ]]; then
        echo "[$SCRIPT_NAME] ERROR: git commit was REFUSED in $REPO (rc=$commit_rc) after 1 attempt — NOT retried (g-115-9807)." >&2
        echo "[$SCRIPT_NAME] This is a policy refusal (a commit-msg or pre-commit hook), not an infrastructure fault." >&2
        echo "[$SCRIPT_NAME] session scope: the index is RESTORED — the ${#_restore[@]} path(s) this call staged are unstaged again (HEAD unmoved, working-tree changes intact), so nothing is left staged for another session to absorb and no push defers on it; no commit-refused.json is written. Re-run the commit once the refusing hook passes (g-115-11148)." >&2
        echo "[$SCRIPT_NAME] refusal output: $commit_last_output" >&2
        exit 2
      fi
    fi
    _record_commit_refusal "$commit_rc" "$commit_last_output"
    echo "[$SCRIPT_NAME] ERROR: git commit was REFUSED in $REPO (rc=$commit_rc) after 1 attempt — NOT retried (g-115-9807)." >&2
    echo "[$SCRIPT_NAME] This is a deterministic policy refusal (a commit-msg/pre-commit hook), not an infrastructure fault; retrying can never clear it." >&2
    echo "[$SCRIPT_NAME] THE INDEX IS LEFT STAGED, so every subsequent iteration-push will DEFER under guard-741 until this is resolved." >&2
    echo "[$SCRIPT_NAME] refusal output: $commit_last_output" >&2
    [[ -n "$_commit_refusal_signal_path" ]] && echo "[$SCRIPT_NAME] persistent signal: $_commit_refusal_signal_path" >&2
  else
    echo "[$SCRIPT_NAME] ERROR: git commit failed after $commit_attempt/$MAX_RETRIES transient attempts in $REPO" >&2
    echo "[$SCRIPT_NAME] last error: $commit_last_output" >&2
  fi
  exit 2
fi

commit_sha=$(git -C "$REPO" rev-parse HEAD)

# --- Clear own uncommitted-edits.jsonl on committed paths () --------
# After a successful self-commit, prune entries from THIS agent's
# uncommitted-edits.jsonl whose `file` matches a path we just committed.
# Entries for files we haven't committed yet (in-flight edits to other
# files) remain — partner iteration-commits still need that signal until
# this agent commits them too.
#
# Idempotent: if the log doesn't exist, exit silently. If a committed path
# wasn't recorded, no-op. The clear is a filter (read-rewrite), not a
# truncate — preserves not-yet-committed entries.
if [[ -n "${MIND_AGENT:-}" && ${#staged_files[@]} -gt 0 ]]; then
  own_log="$REPO/agents/$MIND_AGENT/session/uncommitted-edits.jsonl"
  if [[ -f "$own_log" ]]; then
    # Build newline-delimited set of committed rel paths.
    committed_set=$(printf '%s\n' "${staged_files[@]}")
    OWN_LOG="$own_log" COMMITTED="$committed_set" XAGENT_SCRIPTS="$REPO/core/scripts" XAGENT_ROOT="$REPO" $PYLAUNCH - 2>/dev/null <<'PYEOF' || true
import json, os, tempfile, sys
# : normalize the own-log `file` to PROJECT_ROOT-relative POSIX before
# the committed-set membership test — the SAME _normalize_rel_path the two
# construction consumers use ( partner snapshot,  own-log
# snapshot), so this THIRD uncommitted-edits.jsonl consumer cannot drift on
# path format (rb-1405 SSOT). WITHOUT this, a legacy-absolute or backslash-form
# own-log entry never string-equals the relative committed path, so it is NEVER
# pruned after the committer's own commit — it persists as a stale record that
# then false-drops a partner's later legitimate edit at that path (the 
# stale-record precondition / rb-2186). Normalizing can only ADD correct prunes
# (canonical form never collides distinct files); it never removes a
# legitimately-kept entry. Fail-open: identity normalizer if the import fails.
sys.path.insert(0, os.environ.get("XAGENT_SCRIPTS", ""))
try:
    from _cross_agent_attribution_filter import _normalize_rel_path
except Exception:
    def _normalize_rel_path(p, root):  # fail-open: identity if import fails
        return p
proot = os.environ.get("XAGENT_ROOT", "")
own = os.environ.get("OWN_LOG", "")
committed = set(p.strip() for p in os.environ.get("COMMITTED", "").splitlines() if p.strip())
if not own or not os.path.exists(own):
    sys.exit(0)
kept = []
try:
    with open(own, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            fp = _normalize_rel_path(entry.get("file", ""), proot)
            if fp and fp not in committed:
                kept.append(line)
except OSError:
    sys.exit(0)
# Atomic rewrite: write to tempfile then rename. Truncate-to-zero-then-write
# would race with partner reads under high concurrency.
dir_ = os.path.dirname(own) or "."
with tempfile.NamedTemporaryFile(
    "w", encoding="utf-8", dir=dir_, delete=False, suffix=".tmp"
) as tf:
    for line in kept:
        tf.write(line + "\n")
    tmp_path = tf.name
os.replace(tmp_path, own)
PYEOF
  fi
fi

# --- Output JSON -------------------------------------------------------------
files_json=""
for f in "${staged_files[@]}"; do
  if [[ -n "$files_json" ]]; then files_json="$files_json,"; fi
  # Escape backslashes and quotes for JSON.
  esc="${f//\\/\\\\}"
  esc="${esc//\"/\\\"}"
  files_json="$files_json\"$esc\""
done

stash_filtered_json=""
for f in "${stash_filtered_files[@]}"; do
  if [[ -n "$stash_filtered_json" ]]; then stash_filtered_json="$stash_filtered_json,"; fi
  esc="${f//\\/\\\\}"
  esc="${esc//\"/\\\"}"
  stash_filtered_json="$stash_filtered_json\"$esc\""
done

# stash_override audit field (): null unless the owner-recovery
# override was in effect; when active, the justification + the count of
# files that committed under it. The files themselves are listed in
# stash_filtered_files — under an override a file may appear in BOTH
# files_committed and stash_filtered_files, which is exactly the audited
# owner-recovery: committed while still overlapping a live stash entry.
stash_override_json="null"
if [[ -n "$STASH_OVERRIDE" ]]; then
  esc="${STASH_OVERRIDE//\\/\\\\}"
  esc="${esc//\"/\\\"}"
  stash_override_json="{\"justification\":\"$esc\",\"files_overridden\":${#stash_filtered_files[@]}}"
fi

# oversize_skipped (): the files the oversize filter left out of this
# commit, so a caller can see that the filter fired.
oversize_skipped_json=""
for entry in "${oversize_skipped[@]}"; do
  IFS='|' read -r _os_bytes _os_tier _os_path <<< "$entry"
  if [[ -n "$oversize_skipped_json" ]]; then oversize_skipped_json="$oversize_skipped_json,"; fi
  esc="${_os_path//\\/\\\\}"
  esc="${esc//\"/\\\"}"
  oversize_skipped_json="$oversize_skipped_json\"$esc\""
done

printf '{"commit_sha":"%s","files_committed":[%s],"stash_filtered_files":[%s],"stash_override":%s,"oversize_skipped":[%s],"repo":"%s","goal_id":"%s","outcome":"%s","type":"%s"}\n' \
  "$commit_sha" "$files_json" "$stash_filtered_json" "$stash_override_json" "$oversize_skipped_json" "$REPO" "$GOAL_ID" "$OUTCOME" "$TYPE"
