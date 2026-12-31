#!/usr/bin/env bash
# worker-ref-consume.sh — the REDUCER-side consumer for worker Body carrier refs.
#
# . Pairs with `iteration-push.sh --push-worker-ref`, which is the
# worker half. A worker Body pushes HEAD to refs/workers/<agent>/<sid>; this
# script is what makes that ref more than a write into the void.
#
# WHY A CONSUMER IS THE LOAD-BEARING HALF, not an afterthought: the parent goal
# () measured a finished framework fix sitting on one box and 0% present
# on another box while its goal record read COMPLETE the whole time. Nothing was
# broken; there was simply no carrier. A pushed ref that nobody fetches
# reproduces that defect exactly one layer out — the artifact is now durable and
# remote and still reaches no one, and the goal record still reads COMPLETE.
# That is the orphaned-sweep trap in reclaim-routed-work.md: a channel with no
# consumer is indistinguishable from no channel.
#
# REPORT-ONLY BY DEFAULT, and that is a design decision rather than caution.
#  rejected the diff/patch-slot carrier because a framework patch that
# applies with fuzz, or applies cleanly to drifted context, is WORSE than one
# that is lost: a lost artifact is visibly missing, a mis-applied one is silently
# wrong in the layer every agent trusts. Auto-merging a worker's framework edits
# unreviewed re-introduces that same hazard through a different door. So the
# default output is a diff you can read; --merge is explicit, one ref at a time.
#
# Usage:
#   bash core/scripts/worker-ref-consume.sh                 # fetch + report all
#   bash core/scripts/worker-ref-consume.sh --json          # machine-readable
#   bash core/scripts/worker-ref-consume.sh --no-fetch      # report what is local
#   bash core/scripts/worker-ref-consume.sh --check         # report + threshold banner
#       [--max-depth <N>] [--max-age-h <H>]                 #   (defaults 30 / 24; env
#                                                           #   WORKER_REF_MAX_DEPTH /
#                                                           #   WORKER_REF_MAX_AGE_H)
#   bash core/scripts/worker-ref-consume.sh --merge <ref> [--tip <sha>]  # merge ONE ref, or exactly the audited <sha> of it
#   bash core/scripts/worker-ref-consume.sh --merge <ref> --hold  # merge ONE ref, queue ledgers held at HEAD
#       [--tip <sha>] [--hold-path <p>]... [--dry-run]            #   the audited tip; more held files; build only
#       [--wanted <p>]...                                         #   refuse if the result changes any other file
#   bash core/scripts/worker-ref-consume.sh --port <ref> --wanted <p>...  # carry NAMED FILES of a live ref, ref stays unmerged
#       [--from <commit>] [--tip <sha>] [--dry-run]               #   an earlier commit of the ref; the audited tip; build only
#   bash core/scripts/worker-ref-consume.sh --retire <ref>  # delete a CONSUMED ref
#                                                           #   (with tip-SHA receipt)
#       [--force-retire-live "<justification>"]             #   override the liveness
#                                                           #   refusal (logged to receipt)
#   bash core/scripts/worker-ref-consume.sh --carry <ref> --tip <sha> \
#       --owner-goal <g-id> --reason "<why>" [--ttl-h <N>]  # HOLD a tip you audited
#   bash core/scripts/worker-ref-consume.sh --uncarry <ref> --reason "<why>"
#                                                           #   drop a hold early
#   bash core/scripts/worker-ref-consume.sh --drain [--json]  # PLAN the carrier drain, READ-ONLY
#                                                           #   (: order, verdicts, stops)
#       [--tested-tree <oid>] [--save <file>]               #   is the planned tree the verified one; keep the plan
#   bash core/scripts/worker-ref-consume.sh --drain --verify --plan <file> [--json]
#                                                           #   before the merges: test that saved plan's tree
#   bash core/scripts/worker-ref-consume.sh --drain --merge --plan <file>
#                                                           #   merge that saved plan's cleared tips, in plan order
#   bash core/scripts/worker-ref-consume.sh --drain --landed --plan <file> [--tested-tree <oid>] [--json]
#                                                           #   after the merges: did HEAD land that saved plan
#   bash core/scripts/worker-ref-consume.sh --drain --post --plan <file> [--json]
#                                                           #   after the merge commits: the post-merge checks
#
# --retire refuses unless the ref is fully reachable from refs/remotes/origin/main
# — reachable from local HEAD is NOT enough: a merged-but-unpushed main would make
# the remote ref the ONLY remote copy of the work, and deleting it then orphans
# the content (archive-before-delete: the merge reaching origin/main IS the
# archive; the receipt records the tip SHA so `git push origin <tip>:<ref>`
# recreates the ref from any box). Receipts append to
# core/logs/worker-ref-retirements.jsonl — machine-local BY DESIGN (guard-3059
# class: the durable record is origin/main's reachability, not the receipt file).
#
# --retire ALSO refuses when a live team-state in_flight_bodies row names the
# ref's body (). Reachability answers whether the CONTENT is safe to
# delete; it says nothing about whether a RUNNING body still needs the HANDLE —
# measured during , both carrier tips were merged (reachable) while
# their bodies were mid-goal, so the old precondition would have approved
# deleting two live carriers (archive-before-delete step 7: enumerate what
# READS this data before the delete fires). The gate deliberately forms NO
# liveness opinion of its own (body_row_reaper.py owns stale-row reaping; two
# liveness opinions about one Body are worse than one): a row PRESENT = refuse,
# row ABSENT = ask the independent-signal gate below, source UNREADABLE = refuse
# (fail-closed — keeping a ref costs nothing, deleting a live one is an
# unrecoverable handle loss). A row left by an uncleanly-dead body is the
# reaper's to remove, after which retire passes the row check;
# --force-retire-live "<why>" is the operator-knows-it-is-dead override and is
# recorded verbatim in the receipt.
#
# An ABSENT row is not proof the Body is gone ( unit (d), guard-3660): the
# row is written per CLAIM, so every live Body has none between two units, and a
# tip's commit clock is only the age of that Body's last PUSH. So an absent row also
# asks worker_ref_retire_gate.py, which permits only when origin's tip is the local
# copy, the tip is older than body_row_reaper's stale threshold, and the reaper's
# own decision for the Body's heartbeat carrier is "dead". Anything else refuses,
# and so does any failure of the gate itself; --force-retire-live overrides it and
# the receipt records the gate's line. The gate asks the reaper's opinion, it
# forms none.
# Rationale (WHY these signals and this fail direction): core/config/rationale/worker-ref-retire-gate.md
#
# --carry records a CARRY disposition: "leave this tip outstanding on purpose".
# The record is keyed on (ref, tip SHA) in a fleet-synced append-only ledger
# (core/scripts/worker_ref_carries.py owns the schema). While the ref still
# points at --tip, --check prints the tip as CARRIED with its reason and leaves
# it out of the STRANDED thresholds AND out of the dependency-pull inputs
# (pull_tip_count / pull_first_ref); without that a held tip re-raised both on
# every run, on every box. A moved tip voids the hold with no action, so a NEW
# tip is never masked by an old decision, and a hold lapses after --ttl-h
# (default 72h) unless the reducer renews it, so a forgotten hold cannot
# silence the detector for good. --tip is REQUIRED and must match the ref's
# current tip: the hold attests to the commit that was audited, not to whatever
# the ref points at when the command happens to run. --uncarry records an
# explicit release (the ledger is append-only; nothing is deleted).
#
# --check ALSO audits, BY RECORD, the *.jsonl paths that make a ref MIXED (paired +N / -M
# lines), and prints the verdict beside the MIXED flag. That holds for an agent-store-only
# ref and, since , for the non-framework half of a framework-bearing one, which
# prints that half (paths, +add/-del, verdict, a CARRY line) BEFORE its `merge with:` line.
# carrier_merge_audit.py reads the HEAD, tip and merge-tree blob of each such path
# (plus the merge base) and counts the records that died, were invented, were
# duplicated or were altered; CLEARS means all four are zero. A line count cannot tell
# a duplicate-line collapse or a delivered counter update from a stale rewrite of live
# state (guard-6539, rb-12157); the records can. merge_record_audit.py is the other
# tool: it audits a merge that already happened, and has no handler for the
# experience or journal ledgers.
#
# --drain is the PLAN half of the one-invocation  carrier drain ()
# and is READ-ONLY. It runs this script's own --json report, previews each outstanding
# tip's merge in tip-date order (each preview chained onto the earlier ones), and prints a
# verdict per tip (MERGE / MERGE-VERIFY-FIRST / CARRY / STOP) with its reasons, the retire
# candidates, base freshness, and a pin of the worker-ref store for the terminating
# re-read. worker_ref_drain.py owns the semantics. Merge, verify, push and retire stay
# the reader's own steps until the apply half lands.
# --drain --landed --plan <file> is the LANDING CHECK, also READ-ONLY: <file> is a plan saved
# with --drain --save, and after the merges it says whether HEAD holds what that plan cleared
# (LANDED AS PLANNED / NOT AS PLANNED / UNMEASURED; exit 0 / 1 / 2). It reads only that file
# and this repo, so it never fetches.
# --drain --verify --plan <file> is the PRE-MERGE TEST ( unit a), read-only on the live
# tree: it snapshots that saved plan's planned tree OUTSIDE the repo, runs the tests that reach
# what the merge changes in one hermetic pytest process, and only when that run is red runs the
# same list on a snapshot of the plan's pre-merge commit, so a red the merge did not cause is
# not charged to it (CLEAN / STOP / UNMEASURED; exit 0 / 1 / 2; a refusal or an internal fault
# exits 4, never 1). It never fetches. WORKER_REF_VERIFY_MAX_FILES and WORKER_REF_VERIFY_TIMEOUT_S
# bound it; worker_ref_drain_verify.py owns the semantics.
# Rationale (WHY a chained read-only plan): core/config/rationale/worker-ref-drain-plan.md
# Rationale (WHY a snapshot run with one control): core/config/rationale/worker-ref-drain-verify.md
#
# --drain --merge --plan <file> is the MERGE STEP of the drain (), the call that replaces the hand loop.
# <file> is a plan saved with --drain --save. For each tip it cleared (MERGE and MERGE-VERIFY-FIRST), in plan order:
# assert the local ref AND origin's ref (git ls-remote: a plain fetch does not move refs/workers/*, and this mode
# never fetches) both still read the AUDITED tip; print HEAD and its tree; run `--no-fetch --merge <ref>` (the
# single-ref route below, so its conflict and dirty-overlap refusals read as they always did); assert the tip is an
# ancestor of HEAD; print HEAD and its tree again. The first tip that fails any step STOPS the run: earlier merges
# stay in place, nothing later is touched, exit 1. A re-run of the same plan skips the tips already in HEAD. It never
# fetches, pushes, retires or holds (a tip that needs the --hold route is not in the plan's merge list), and where
# origin/main stands is the landing check's business. Exit 0 = every cleared tip is in HEAD; 1 = stopped at a tip;
# 4 = refused before any merge (no --plan, an unusable plan, another mode on the same call). `--merge` followed by
# an option, or by nothing, is this mode's spelling; `--merge <ref>` is unchanged.
#
# --merge <ref> --hold is the HOLD ROUTE of the drain ( unit (b)): it lands ONE tip with
# every agents/*/aspirations.jsonl (plus any --hold-path) kept at HEAD's blob. A carrier's copy of a
# queue ledger is a snapshot from the day its Body forked, and a clean merge can apply it as a stale
# rewrite of live queue state. The held tree is built with git plumbing and committed with parents
# HEAD and the tip, then HEAD is fast-forwarded onto it, so the tip stays reachable and --retire works
# later; a held path is never touched in the work tree. --tip <sha> asserts the tip you audited,
# --dry-run builds the tree and reports without moving HEAD. worker_ref_drain_hold.py owns the semantics.
# --wanted <p> (repeatable) lists the files the landing may change: a result that differs from HEAD
# anywhere else is refused with nothing changed. The per-path report prints before the commit.
# Rationale (WHY plumbing, why queue ledgers, what is not handled): core/config/rationale/worker-ref-drain-hold-route.md
#
# --merge <ref> --tip <sha> merges EXACTLY <sha>, the tip you audited, and not whatever the local ref reads when the
# command runs (). The flag was parsed and then never read on this route: a ref that had moved since the audit
# landed commits nobody audited, and the call still exited 0. <sha> is at least 12 hex chars and must be <ref> itself
# or an ancestor of it; a sha the ref does not reach (a rewritten ref, another ref's tip, a typo) is REFUSED with nothing
# merged. A ref that moved past <sha> is merged up to <sha> only: its later commits stay outstanding.
# --tip is read by --carry, --port and --merge <ref> (plain or --hold) alone. On every other route it is REFUSED, not
# ignored (exit 1; 4 for the drain modes, like every refusal of theirs): a flag that changes nothing reads as a pin.
#
# --port <ref> --wanted <p>... carries NAMED FILES of a LIVE ref onto HEAD without merging it (,
# occurrence 294): HEAD's copies must still be the merge base's, the tree is built in a throw-away index, a
# merge-tree simulation must show the carry adds no conflict for the ref's tip (with a deliberately conflicting
# edit as its positive control), and the commit has HEAD as its only parent. worker_ref_port.py owns it.
# Rationale (WHY): core/config/rationale/worker-ref-port.md
#
# --drain --post --plan <file> runs the POST-MERGE CHECKS over the plan's HEAD..HEAD: the record
# audit, the scoped suite, the test files the merges touched, the leak check and the daemon's
# served head. It runs ALL of them and lists every reason (CLEAN / STOP / UNMEASURED; exit 0 / 1 / 2).
# It writes no repository file; the tools it runs keep their own side effects. worker_ref_drain_post.py
# owns the semantics. Exit 0 is the only code that lets the drain go on.
# Rationale (WHY every tool is read with coverage evidence): core/config/rationale/worker-ref-drain-post-merge.md
#
# Exit: 0 = ran (whether or not refs were found; --check is advisory and exits 0
# even on breach). 1 = a merge/retire/carry/drain was requested and failed or was refused,
# or the repo/remote is unusable. 4 = --merge --hold landed but a post-merge assertion failed
# (HEAD moved: read the message before pushing). Reporting zero refs is exit 0 — an empty fleet
# of workers is a normal state, not an error. --drain --verify has its own exit table (above).
# --landed exits with its verdict (0 / 1 / 2, above), so there 1 means NOT AS PLANNED and never a
# refusal. Exit 4 is a fault, never a verdict: --landed without --plan, or worker_ref_drain.py
# missing or crashed (--landed and --drain both).
# --post is the exception: its exit IS the verdict (0 CLEAN / 1 STOP / 2 UNMEASURED) and every
# refusal is 4, a code outside that range, so a wrapper fault never reads as a verdict.

set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=/dev/null
. "$SCRIPT_DIR/_paths.sh" 2>/dev/null || true
# py -3 on Windows, python3 elsewhere: never a bare `py -3` (, guard-1098).
source "$SCRIPT_DIR/_python_launcher.sh"
PYLAUNCH="$(rt_python_launcher)" || PYLAUNCH=python3
REPO="${ITERATION_PUSH_REPO:-${PROJECT_ROOT:-$(cd "$SCRIPT_DIR/../.." && pwd)}}"

# One spelling that native git and python both read (; the block iteration-push.sh
# carries). A caller that sourced _platform.sh exports MSYS_NO_PATHCONV=1, so
# a /c/... path reaches git.exe and python.exe as-is: every python3 "$SCRIPT_DIR/x.py" below failed
# "can't open file" (the carry ledger read UNREADABLE, the merge audit UNMEASURED, the retire gate refused),
# and a /c/... REPO read as "not a git repo". Converted here, below the source above, because _paths.sh
# re-sets SCRIPT_DIR (rb-10320). A failed conversion keeps the old value, never an empty one:
# `git -C ""` would act on whatever the cwd is.
if command -v cygpath >/dev/null 2>&1; then
  SCRIPT_DIR="$(cygpath -m "$SCRIPT_DIR" || printf '%s' "$SCRIPT_DIR")"
  REPO="$(cygpath -m "$REPO" || printf '%s' "$REPO")"
fi

# --- Shared untrack-ahead machinery () ------------------------------
# The post-merge agents/-ignore assert () lives in _git_untrack.sh so
# this script and iteration-push.sh / worker-own-merge.sh share the same
# implementation. Sourcing here, after REPO is defined (the assert defaults to
# $REPO) and before the merge paths below.
GITDIR="$(git -C "$REPO" rev-parse --git-dir 2>/dev/null || echo "")"
UPSTREAM="origin/main"
# shellcheck disable=SC1091
source "$SCRIPT_DIR/_git_untrack.sh"

DO_FETCH=1
AS_JSON=0
MERGE_REF=""
RETIRE_REF=""
DO_CHECK=0
DO_DRAIN=0
DO_LANDED=0
DO_VERIFY=0
DO_POST=0
DRAIN_MERGE=0   # --merge with no ref: the drain's merge step, --drain --merge --plan <file> ()
PLAN_FILE=""; TESTED_TREE=""; SAVE_FILE=""
DO_HOLD=0; DRY_RUN=0; ALLOW_LOSES_RECORDS=0; HOLD_PATHS=(); WANTED_PATHS=(); PORT_REF=""; PORT_FROM=""
UNKNOWN_ARGS=()
NO_VALUE=()
MAX_DEPTH="${WORKER_REF_MAX_DEPTH:-30}"
MAX_AGE_H="${WORKER_REF_MAX_AGE_H:-24}"
SELF_SID="${MIND_SID:-}"
FORCE_RETIRE_LIVE_JUST=""
CARRY_REF=""; UNCARRY_REF=""; CARRY_TIP=""; CARRY_OWNER=""; CARRY_REASON=""; CARRY_TTL_H=""
CARRY_PY="$SCRIPT_DIR/worker_ref_carries.py"
DRAIN_PY="$SCRIPT_DIR/worker_ref_drain.py"
VERIFY_PY="$SCRIPT_DIR/worker_ref_drain_verify.py"
HOLD_PY="$SCRIPT_DIR/worker_ref_drain_hold.py"
PORT_PY="$SCRIPT_DIR/worker_ref_port.py"
# TEST-ONLY seam, same contract as the ones below: the --post module ( unit (c)).
# Production NEVER sets the env; a test pins that the default is the real sibling.
POST_PY="${WORKER_REF_POST_PY:-$SCRIPT_DIR/worker_ref_drain_post.py}"
# TEST-ONLY hermeticity seam (MIND_AGENTS_ROOT precedent): the retire liveness
# gate reads in_flight_bodies through this reader. Production NEVER sets the
# env — the default is the real sibling, and a test pins that default.
TEAM_STATE_READER="${WORKER_REF_TEAM_STATE_READER:-$SCRIPT_DIR/team-state-read.sh}"
# TEST-ONLY seam, same contract as the reader above: the --check by-record audit helper.
# Production NEVER sets the env; a test pins that the default is the real sibling.
AUDIT_PY="${WORKER_REF_AUDIT_PY:-$SCRIPT_DIR/carrier_merge_audit.py}"
# TEST-ONLY seam, same contract again: the --retire independent-signal gate (
# unit (d)). Production NEVER sets the env; a test pins that the default is the real sibling.
RETIRE_GATE_PY="${WORKER_REF_RETIRE_GATE_PY:-$SCRIPT_DIR/worker_ref_retire_gate.py}"

log() { echo "[worker-ref-consume] $*"; }

# The two LONG drain steps, --verify and --post, run through this so the claim heartbeat stays fresh
# while they work. The tool-call hooks tick only BEFORE a call, and a verify arm under
# WORKER_REF_VERIFY_TIMEOUT_S=4500 outlasts OWNERSHIP_STALE_SECONDS (3900 s): the claim reads STALE
# mid-step, and a worker Body that polls its reducer in that window parks for an hour (measured
# 2026-11-24: the claim 3089 s old 44 min into one drain's verify). Each interval the ticker asks
# _shared_tick.maybe_tick, which owns the role split, the pytest chokepoint and the 600 s rate limit,
# as both hooks do. The command keeps the foreground (its stdin, signals and exit code are unchanged),
# and the ticker checks this script's pid every interval, so a killed script stops it within one
# interval: it cannot keep a dead reducer reading LIVE. WORKER_REF_DRAIN_TICK (a script run each
# interval with the agent and sid) and WORKER_REF_DRAIN_TICK_EVERY_S are TEST-ONLY seams.
_with_drain_heartbeat() {
  local hb="" rc
  if [ -n "${MIND_AGENT:-}" ] && [ -n "${MIND_SID:-}" ]; then
    (
      s=""
      trap 'kill "$s" 2>/dev/null; exit 0' TERM INT HUP
      while kill -0 $$ 2>/dev/null; do
        if [ -n "${WORKER_REF_DRAIN_TICK:-}" ]; then
          bash "$WORKER_REF_DRAIN_TICK" "$MIND_AGENT" "$MIND_SID" || true
        else
          $PYLAUNCH -c 'import sys; from pathlib import Path; sys.path.insert(0, sys.argv[1])
import _shared_tick; from _paths import agent_dir, PROJECT_ROOT
_shared_tick.maybe_tick(sys.argv[2], sys.argv[3], Path(agent_dir(sys.argv[2])) / "session",
                        Path(PROJECT_ROOT), Path(sys.argv[1]), via="drain")' \
            "$SCRIPT_DIR" "$MIND_AGENT" "$MIND_SID" || true
        fi
        sleep "${WORKER_REF_DRAIN_TICK_EVERY_S:-60}" & s=$!
        wait "$s"
      done
    ) </dev/null >/dev/null 2>&1 &
    hb=$!
  fi
  "$@"; rc=$?
  [ -n "$hb" ] && kill "$hb" 2>/dev/null
  return "$rc"
}

while [ $# -gt 0 ]; do
  # An option whose value was forgotten is refused below, beside the unknown ones. It used to take the next option as its
  # value, so `--merge <ref> --hold --reason --dry-run` merged for real. (The helper refuses --wanted and --hold-path.)
  case "$1" in
    --plan|--tested-tree|--save|--max-depth|--max-age-h|--port|--from|--retire|--force-retire-live|--carry|--uncarry|\
    --tip|--owner-goal|--reason|--ttl-h|--repo)
      case "${2:-}" in ''|-*) NO_VALUE+=("$1"); shift; continue;; esac;;
  esac
  case "$1" in
    --no-fetch)   DO_FETCH=0; shift;;
    --json)       AS_JSON=1; shift;;
    --check)      DO_CHECK=1; shift;;
    --drain)      DO_DRAIN=1; shift;;
    --landed)     DO_LANDED=1; DO_FETCH=0; shift;;
    --verify)     DO_VERIFY=1; DO_FETCH=0; shift;;
    --post)       DO_POST=1; shift;;
    --plan)       PLAN_FILE="${2:-}"; shift $(( $# >= 2 ? 2 : 1 ));;
    --tested-tree) TESTED_TREE="${2:-}"; shift $(( $# >= 2 ? 2 : 1 ));;
    --save)       SAVE_FILE="${2:-}"; shift $(( $# >= 2 ? 2 : 1 ));;
    --max-depth)  MAX_DEPTH="${2:-30}"; shift $(( $# >= 2 ? 2 : 1 ));;
    --max-age-h)  MAX_AGE_H="${2:-24}"; shift $(( $# >= 2 ? 2 : 1 ));;
    --merge)      # `--merge <ref>` merges one ref. With no ref (an option follows, or nothing) it is the drain's
                  # merge step, `--drain --merge --plan <file>` (), which never fetches.
                  if [ $# -ge 2 ] && [ "${2#-}" = "$2" ]; then MERGE_REF="$2"; shift 2
                  else DRAIN_MERGE=1; DO_FETCH=0; shift; fi;;
    --hold)       DO_HOLD=1; shift;;
    --allow-loses-records) ALLOW_LOSES_RECORDS=1; shift;;
    --hold-path)  HOLD_PATHS+=("${2:-}"); shift $(( $# >= 2 ? 2 : 1 ));;
    --wanted)     WANTED_PATHS+=("${2:-}"); shift $(( $# >= 2 ? 2 : 1 ));;
    --port)       PORT_REF="${2:-}"; shift $(( $# >= 2 ? 2 : 1 ));;
    --from)       PORT_FROM="${2:-}"; shift $(( $# >= 2 ? 2 : 1 ));;
    --dry-run)    DRY_RUN=1; shift;;
    --retire)     RETIRE_REF="${2:-}"; shift $(( $# >= 2 ? 2 : 1 ));;
    --force-retire-live) FORCE_RETIRE_LIVE_JUST="${2:-}"; shift $(( $# >= 2 ? 2 : 1 ));;
    --carry)      CARRY_REF="${2:-}"; shift $(( $# >= 2 ? 2 : 1 ));;
    --uncarry)    UNCARRY_REF="${2:-}"; shift $(( $# >= 2 ? 2 : 1 ));;
    --tip)        CARRY_TIP="${2:-}"; shift $(( $# >= 2 ? 2 : 1 ));;
    --owner-goal) CARRY_OWNER="${2:-}"; shift $(( $# >= 2 ? 2 : 1 ));;
    --reason)     CARRY_REASON="${2:-}"; shift $(( $# >= 2 ? 2 : 1 ));;
    --ttl-h)      CARRY_TTL_H="${2:-}"; shift $(( $# >= 2 ? 2 : 1 ));;
    --repo)       REPO="${2:-}"; shift $(( $# >= 2 ? 2 : 1 ));;
    -h|--help)    sed -n '1,57p' "${BASH_SOURCE[0]}"; exit 0;;
    *)            UNKNOWN_ARGS+=("$1"); shift;;
  esac
done

# An argument this script does not know is REFUSED. It used to be logged and dropped, and the call went on without it:
# a mistyped --dry-run merged or committed for real. The refusal's code is chosen as for --tip, below.
if [ "$(( ${#UNKNOWN_ARGS[@]} + ${#NO_VALUE[@]} ))" -gt 0 ]; then
  arg_rc=1; [ "$DO_DRAIN$DO_LANDED$DO_VERIFY$DO_POST" = 0000 ] || arg_rc=4
  [ "${#UNKNOWN_ARGS[@]}" -eq 0 ] || log "REFUSED: unknown argument: ${UNKNOWN_ARGS[*]}; nothing was done (--help prints the usage)" >&2
  [ "${#NO_VALUE[@]}" -eq 0 ] || log "REFUSED: no value for: ${NO_VALUE[*]}; nothing was done (--help prints the usage)" >&2
  exit "$arg_rc"
fi

# --merge with no ref is `--drain --merge --plan <file>`, the drain's merge step (header; ). It takes no
# other mode with it, so a combined call is REFUSED instead of answering one question and dropping the rest, and a
# refused call has merged nothing. Checked before the repo check and the fetch, like every refusal of its siblings.
if [ "$DRAIN_MERGE" = 1 ]; then
  if [ "$DO_DRAIN" = 0 ] || [ -z "$PLAN_FILE" ]; then
    log "REFUSED: --merge with no ref is the drain's merge step: --drain --merge --plan <file>, a plan saved with: --drain --save <file>; nothing was merged" >&2
    exit 4
  fi
  if [ "$DO_CHECK$DO_POST$DO_LANDED$DO_VERIFY$DO_HOLD$DRY_RUN$AS_JSON" != "0000000" ] \
     || [ -n "$MERGE_REF$PORT_REF$PORT_FROM$RETIRE_REF$CARRY_REF$UNCARRY_REF$CARRY_TIP$SAVE_FILE$TESTED_TREE" ] \
     || [ "${#HOLD_PATHS[@]}" -gt 0 ] || [ "${#WANTED_PATHS[@]}" -gt 0 ]; then
    log "REFUSED: --drain --merge --plan <file> is its own mode and takes only --repo; nothing was merged" >&2
    exit 4
  fi
fi

# --tip is the audited tip of ONE ref: --carry, --port and --merge <ref> (plain or --hold) read it. On any other route
# nothing does, so it is REFUSED here instead of dropped (; the plain --merge route was one of them, and a flag
# that changes nothing reads as a pin). The drain modes refuse with 4, a code outside their verdicts, like all of theirs.
# Checked before --post, the repo check and the fetch, so a refused call costs no network and changes no state.
if [ -n "$CARRY_TIP" ] && [ -z "$CARRY_REF$PORT_REF$MERGE_REF" ]; then
  tip_rc=1; [ "$DO_DRAIN$DO_LANDED$DO_VERIFY$DO_POST" = 0000 ] || tip_rc=4
  log "REFUSED: --tip <sha> is the audited tip of ONE ref and only applies to --carry <ref>, --port <ref> and --merge <ref>; this call would have ignored it, so nothing was done" >&2
  exit "$tip_rc"
fi

# --post: the POST-MERGE CHECKS of the one-invocation  drain (header;  unit (c)).
# It sits BEFORE the repo check and the fetch on purpose: that check exits 1, which is a STOP
# verdict here, so a bad repo is reported by the module itself (UNMEASURED), and it never fetches.
# EVERY refusal exits 4, a code outside the verdict range, so a wrapper that could not even find its
# module cannot read as a verdict (guard-5093). worker_ref_drain_post.py owns the exit code of a run.
if [ "$DO_POST" = 1 ]; then
  [ "$DO_LANDED" = 0 ] || { log "REFUSED: --post and --landed are separate checks; run them one at a time" >&2; exit 4; }
  [ -n "$PLAN_FILE" ] || { log "REFUSED: --post needs --plan <file>, a plan saved with: --drain --save <file>" >&2; exit 4; }
  [ -f "$POST_PY" ] || { log "REFUSED: the post-merge module $POST_PY does not exist; nothing was checked" >&2; exit 4; }
  post_args=(); [ "$AS_JSON" = 1 ] && post_args+=(--json)
  _with_drain_heartbeat $PYLAUNCH "$POST_PY" --repo "$REPO" --plan "$PLAN_FILE" ${post_args[@]+"${post_args[@]}"}
  exit $?
fi

git -C "$REPO" rev-parse --git-dir >/dev/null 2>&1 || { log "not a git repo: $REPO" >&2; exit 1; }

# --port is its own mode: it takes --wanted, --from, --tip and --dry-run, and nothing of --merge or
# --hold. Checked FIRST, so a mixed call is told that, not sent to add a --merge it would then be
# refused for.
if [ -n "$PORT_REF" ] && { [ "$DO_HOLD" = 1 ] || [ -n "$MERGE_REF" ] || [ "${#HOLD_PATHS[@]}" -gt 0 ]; }; then
  log "REFUSED: --port is its own mode: it does not combine with --merge, --hold or --hold-path" >&2; exit 1
fi
if [ -z "$PORT_REF" ] && [ -n "$PORT_FROM" ]; then
  log "REFUSED: --from only applies to --port <ref>" >&2; exit 1
fi
# --hold is a mode of --merge, and its companions mean nothing without it. Refused before the
# fetch, so a misspelt call costs no network and no state.
if [ "$DO_HOLD" = 1 ] && [ -z "$MERGE_REF" ]; then
  log "REFUSED: --hold is a mode of --merge <ref>" >&2; exit 1
fi
if [ "$DO_HOLD" = 0 ] && [ -z "$PORT_REF" ] && { [ "$DRY_RUN" = 1 ] || [ "$ALLOW_LOSES_RECORDS" = 1 ] || [ "${#HOLD_PATHS[@]}" -gt 0 ] || [ "${#WANTED_PATHS[@]}" -gt 0 ]; }; then
  log "REFUSED: --dry-run, --allow-loses-records, --hold-path and --wanted only apply to --merge <ref> --hold (or, for --dry-run and --wanted, to --port <ref>)" >&2; exit 1
fi

# Fetch every worker ref into the SAME namespace locally, so `refs/workers/...`
# means the same thing on both sides. --prune removes refs whose body has been
# retired upstream; without it a closed body's ref lingers locally forever and
# reads as outstanding work.
if [ "$DO_FETCH" = 1 ] && [ -n "$PORT_REF" ] && [[ "$PORT_REF" == refs/workers/* ]]; then
  # --port reads ONE ref: refresh just it, not all of them (: the all-refs pass was measured at 445 s for 45 refs,
  # the --port call after it at 8 s). On failure, refuse and print the exact one-ref command to run by hand.
  if ! git -C "$REPO" fetch origin "+$PORT_REF:$PORT_REF" >/dev/null 2>&1; then
    log "REFUSED: the one-ref refresh of $PORT_REF FAILED, so its local copy may lag origin. Refresh it by hand, then re-run with --no-fetch: git -C $REPO fetch origin +$PORT_REF:$PORT_REF" >&2
    exit 1
  fi
elif [ "$DO_FETCH" = 1 ]; then
  if ! git -C "$REPO" fetch --prune origin "+refs/workers/*:refs/workers/*" >/dev/null 2>&1; then
    log "fetch of refs/workers/* FAILED — cannot report on carrier refs" >&2
    exit 1
  fi
fi

# --carry / --uncarry write the hold ledger (header above; worker_ref_carries.py
# owns the schema). They sit after the fetch so --tip is compared with the ref as
# it is NOW: a Body that pushed between the audit and this call is the case --tip
# exists to catch.
if [ -n "$UNCARRY_REF" ]; then
  $PYLAUNCH "$CARRY_PY" release --ref "$UNCARRY_REF" --reason "$CARRY_REASON"
  exit $?
fi

if [ -n "$CARRY_REF" ]; then
  git -C "$REPO" rev-parse --verify "$CARRY_REF" >/dev/null 2>&1 || {
    log "no such ref locally: $CARRY_REF (run without --carry first to fetch+list)" >&2; exit 1; }
  carry_cur="$(git -C "$REPO" rev-parse "$CARRY_REF^{commit}" 2>/dev/null)"
  carry_want="$(printf '%s' "$CARRY_TIP" | tr 'A-F' 'a-f')"
  if ! [[ "$carry_want" =~ ^[0-9a-f]{12,64}$ ]]; then
    log "REFUSED: --carry needs --tip <sha> (at least 12 hex chars): the tip you AUDITED. $CARRY_REF is at ${carry_cur:0:12} now." >&2
    exit 1
  fi
  case "$carry_cur" in
    "$carry_want"*) ;;
    *) log "REFUSED: $CARRY_REF is at ${carry_cur:0:12}, not $carry_want. The ref moved since you audited it: re-run --check, audit THIS tip, then carry it." >&2
       exit 1;;
  esac
  $PYLAUNCH "$CARRY_PY" record --ref "$CARRY_REF" --tip "$carry_cur" --owner-goal "$CARRY_OWNER" \
    --reason "$CARRY_REASON" ${CARRY_TTL_H:+--ttl-h "$CARRY_TTL_H"}
  exit $?
fi

# An unfinished framework change on a ref (a commit titled "wip") would come along with a merge, and
# core/githooks/pre-push would then refuse this checkout's next push to main; carried as a single file it would even
# pass that hook (). $1 = the ref, $2 = the commit of it that would come; the rest: --only <carried file>...
# True on the check's own verdict (exit 3); anything else goes on.
_wip_refused() {
  local rc=0 ref="$1" tip="$2"; shift 2
  $PYLAUNCH "$SCRIPT_DIR/wip_commit_gate.py" --repo "$REPO" --range "HEAD..$tip" --ref "$ref" "$@" >&2 || rc=$?
  [ "$rc" = 3 ]
}

if [ -n "$PORT_REF" ]; then
  git -C "$REPO" rev-parse --verify "$PORT_REF" >/dev/null 2>&1 || {
    log "no such ref locally: $PORT_REF (run without --port first to fetch+list)" >&2; exit 1; }
  wip_args=()
  for wp in ${WANTED_PATHS[@]+"${WANTED_PATHS[@]}"}; do wip_args+=(--only "$wp"); done
  if [ "${#wip_args[@]}" -gt 0 ] && _wip_refused "$PORT_REF" "${PORT_FROM:-${CARRY_TIP:-$PORT_REF}}" "${wip_args[@]}"; then
    log "REFUSED: a file named here holds an unfinished framework change (above); nothing was carried" >&2; exit 1
  fi
  # The path carry (header; worker_ref_port.py owns it). --tip is the audited tip. Exit 3 from the helper =
  # refused with nothing changed = this script's 1; 0 and 4 pass through.
  port_args=(--repo "$REPO" --ref "$PORT_REF")
  [ -n "$CARRY_TIP" ] && port_args+=(--audited-tip "$CARRY_TIP")
  [ -n "$PORT_FROM" ] && port_args+=(--from "$PORT_FROM")
  for wp in ${WANTED_PATHS[@]+"${WANTED_PATHS[@]}"}; do port_args+=(--path "$wp"); done
  [ "$DRY_RUN" = 1 ] && port_args+=(--dry-run)
  [ "$AS_JSON" = 1 ] && port_args+=(--json)
  $PYLAUNCH "$PORT_PY" port "${port_args[@]}"
  port_rc=$?
  [ "$port_rc" = 3 ] && port_rc=1
  exit "$port_rc"
fi

if [ -n "$MERGE_REF" ]; then
  git -C "$REPO" rev-parse --verify "$MERGE_REF" >/dev/null 2>&1 || {
    log "no such ref locally: $MERGE_REF (run without --merge first to fetch+list)" >&2; exit 1; }
  if _wip_refused "$MERGE_REF" "${CARRY_TIP:-$MERGE_REF}"; then
    log "REFUSED: $MERGE_REF holds an unfinished framework change (above); nothing was merged" >&2; exit 1
  fi
  if [ "$DO_HOLD" = 1 ]; then
    # The hold route (header; worker_ref_drain_hold.py owns it). --tip is the audited tip, the same
    # meaning it has for --carry. Exit 3 from the helper = refused with nothing changed = this
    # script's 1; 0 and 4 pass through.
    hold_args=(--repo "$REPO" --ref "$MERGE_REF")
    [ -n "$CARRY_TIP" ] && hold_args+=(--audited-tip "$CARRY_TIP")
    for hp in ${HOLD_PATHS[@]+"${HOLD_PATHS[@]}"}; do hold_args+=(--hold-path "$hp"); done
    for wp in ${WANTED_PATHS[@]+"${WANTED_PATHS[@]}"}; do hold_args+=(--wanted "$wp"); done
    [ "$DRY_RUN" = 1 ] && hold_args+=(--dry-run)
    [ "$ALLOW_LOSES_RECORDS" = 1 ] && hold_args+=(--allow-loses-records)
    [ "$AS_JSON" = 1 ] && hold_args+=(--json)
    $PYLAUNCH "$HOLD_PY" hold "${hold_args[@]}"
    hold_rc=$?
    [ "$hold_rc" = 3 ] && hold_rc=1
    exit "$hold_rc"
  fi
  # --tip <sha> pins the merge to the tip you audited (header; ). Without it, git merge of the ref takes whatever
  # the local ref reads NOW, and a ref that moved since the audit lands commits nobody audited, with rc 0. With it, the
  # commit merged is <sha> itself, resolved here, so a ref that moves after these checks cannot change what lands.
  merge_label="$MERGE_REF"; merge_what="$MERGE_REF"
  if [ -n "$CARRY_TIP" ]; then
    merge_want="$(printf '%s' "$CARRY_TIP" | tr 'A-F' 'a-f')"
    merge_now="$(git -C "$REPO" rev-parse "$MERGE_REF^{commit}" 2>/dev/null)" || merge_now=""
    if ! [[ "$merge_want" =~ ^[0-9a-f]{12,64}$ ]]; then
      log "REFUSED: --tip needs the tip you AUDITED, at least 12 hex chars ($MERGE_REF reads ${merge_now:0:12} now); nothing was merged" >&2
      exit 1
    fi
    merge_what="$(git -C "$REPO" rev-parse --verify --quiet "${merge_want}^{commit}" 2>/dev/null)" || {
      log "REFUSED: --tip $merge_want is not one commit of this repo (unknown, or ambiguous); $MERGE_REF reads ${merge_now:0:12} now; nothing was merged" >&2
      exit 1; }
    merge_anc=0
    git -C "$REPO" merge-base --is-ancestor "$merge_what" "$MERGE_REF" || merge_anc=$?
    if [ "$merge_anc" = 1 ]; then
      log "REFUSED: --tip ${merge_what:0:12} is neither $MERGE_REF nor an ancestor of it ($MERGE_REF reads ${merge_now:0:12} now): the ref was rewritten, or the tip belongs to another ref; nothing was merged" >&2
      exit 1
    elif [ "$merge_anc" != 0 ]; then
      log "REFUSED: git could not tell whether --tip ${merge_what:0:12} is an ancestor of $MERGE_REF (git merge-base rc=$merge_anc); nothing was merged" >&2
      exit 1
    fi
    merge_label="$MERGE_REF at the audited tip ${merge_what:0:12}"
    [ "$merge_what" = "$merge_now" ] || log "$MERGE_REF has moved on to ${merge_now:0:12}: only the audited tip is merged, the later commits stay outstanding"
  fi
  # A ref that changes a path this checkout keeps untracked and ignored (it was cut before an untrack) would
  # write its copy over the live file through a modify/delete conflict (guard-7503, ). Refuse first.
  _head_id="$(git -C "$REPO" rev-parse --verify -q HEAD)"
  _over=()
  while IFS= read -r -d '' _p; do
    { [ -e "$REPO/$_p" ] || [ -L "$REPO/$_p" ]; } && ! git -C "$REPO" cat-file -e "$_head_id:$_p" 2>/dev/null && _over+=("$_p")
  done < <(git -C "$REPO" diff -z --no-renames --name-only --diff-filter=d "HEAD...$merge_what" 2>/dev/null \
           | git -C "$REPO" check-ignore --no-index -z --stdin 2>/dev/null)
  if [ "${#_over[@]}" -gt 0 ]; then
    log "MERGE REFUSED on $MERGE_REF: it changes ${#_over[@]} path(s) this checkout keeps untracked and ignored (first: ${_over[0]}), and git would write the ref's copy over the live file (guard-7503). Nothing was merged. Merge it by hand: copy those files aside, merge, git rm --cached them, put the copies back, and compare each" >&2
    exit 1
  fi
  log "merging $merge_label into $(git -C "$REPO" rev-parse --abbrev-ref HEAD)"
  if git -C "$REPO" merge --no-edit "$merge_what"; then
    # : post-merge assert — no tracked path may be covered by an agents/ ignore rule.
    _ip_assert_no_agents_ignored_tracked || true
    log "merged $merge_label"; exit 0
  fi
  # A merge git REFUSED to start (dirty tree it would overwrite) leaves no
  # MERGE_HEAD and nothing to resolve; calling it a conflict invites a reader to
  # "resolve" by discarding the dirty file, which is usually live session state.
  if git -C "$REPO" rev-parse -q --verify MERGE_HEAD >/dev/null 2>&1; then
    log "MERGE CONFLICT on $MERGE_REF — resolve by hand; the ref is unchanged and can be re-merged" >&2
  else
    log "MERGE REFUSED on $MERGE_REF — git aborted before merging (no MERGE_HEAD), so there is no conflict to resolve. Usually local changes would be overwritten (git's message above names the paths): commit your OWN churn with explicit pathspecs, never discard it, and re-run --merge in the SAME shell call (a live session's hooks re-dirty those files between calls). The ref is unchanged" >&2
  fi
  exit 1
fi

if [ -n "$RETIRE_REF" ]; then
  git -C "$REPO" rev-parse --verify "$RETIRE_REF" >/dev/null 2>&1 || {
    log "no such ref locally: $RETIRE_REF (run without --retire first to fetch+list)" >&2; exit 1; }
  # The retire precondition is remote durability, so the base of comparison MUST
  # be the freshest origin/main we can get — a stale remote-tracking ref could
  # refuse a legitimately-consumed ref (annoying) while a merged-but-unpushed
  # LOCAL HEAD would approve an orphaning delete (destructive). Fetch main here
  # even under --no-fetch: --no-fetch exists to make the REPORT cheap, and a
  # retire is not a report.
  git -C "$REPO" fetch origin main >/dev/null 2>&1 \
    || log "WARN: fetch of origin main failed — testing against last-known origin/main" >&2
  # : the join keys are extracted BEFORE the reachability gate so its
  # refusal can name the LIVENESS disposition too. Pure string ops, no cost.
  # The ref path carries both keys: refs/workers/<agent>/<sid>.
  ref_sid="${RETIRE_REF##*/}"
  ref_agent_seg="${RETIRE_REF%/*}"; ref_agent="${ref_agent_seg##*/}"

  if ! git -C "$REPO" merge-base --is-ancestor "$RETIRE_REF" refs/remotes/origin/main 2>/dev/null; then
    log "REFUSED: $RETIRE_REF is NOT fully reachable from origin/main." >&2
    # : the refusal is CORRECT but its one-line remedy is wrong for the
    # commonest cause. A LIVE carrier keeps pushing after you merge it, so its
    # tip is legitimately ahead of origin/main — "merge it and push main first"
    # then reads as an unsatisfiable instruction and sends the operator hunting
    # a bookkeeping bug. MEASURED 2026-08-26 (alpha): both alpha carrier
    # refs refused here while their in_flight_bodies rows were minutes old and
    # mid-goal; the correct disposition was CARRY, and a filed remedy proposing
    # auto-delete-on-merge would have deleted two live bodies' push targets.
    # Best-effort and fail-soft — the refusal stands either way, and the
    # authoritative liveness gate below is untouched.
    live_hint_json="$(bash "$TEAM_STATE_READER" --field "agent_status.${ref_agent}.in_flight_bodies.${ref_sid}" --json 2>/dev/null || true)"
    if [ -n "$live_hint_json" ] && [ "$live_hint_json" != "null" ]; then
      log "NOTE: a LIVE in_flight_bodies row names this ref's body — $live_hint_json" >&2
      log "So this is an ACTIVE carrier, not stuck bookkeeping: the body has pushed since your merge." >&2
      log "Correct disposition is CARRY (leave it outstanding). Do NOT re-merge-and-push to satisfy this" >&2
      log "gate, and do NOT retire it — guard-3660: reachability is about the CONTENT, the body row is" >&2
      log "about the HANDLE, and only the handle matters while a body is running." >&2
    else
      log "Merge it and push main first — retiring now would delete the only remote copy of its commits." >&2
      log "If you ALREADY merged and pushed and this still refuses, check whether an intervening rebase" >&2
      log "rewrote the merge commit and orphaned the tip (guard-1863: never 'git pull --rebase' this repo" >&2
      log "— use 'git pull --no-rebase'; merge, push, THEN pull)." >&2
    fi
    exit 1
  fi

  # : LIVENESS precondition. Reachability proved the CONTENT durable;
  # this proves no RUNNING body still needs the HANDLE.
  body_row_state="absent"
  retire_gate_field=""
  row_json="$(bash "$TEAM_STATE_READER" --field "agent_status.${ref_agent}.in_flight_bodies.${ref_sid}" --json 2>/dev/null)"
  reader_rc=$?
  if [ "$reader_rc" -ne 0 ] || [ -z "$row_json" ]; then
    # FAIL CLOSED: an unreadable liveness source refuses, never permits. The
    # asymmetry is absolute — keeping a ref costs nothing; deleting a live
    # body's carrier is an unrecoverable handle loss.
    if [ -z "$FORCE_RETIRE_LIVE_JUST" ]; then
      log "REFUSED: cannot read in_flight_bodies for ${ref_agent}/${ref_sid} (reader rc=$reader_rc, output '$row_json')." >&2
      log "Fail-closed: an unreadable liveness source refuses rather than permits. Fix the team-state read," >&2
      log "or — only if you KNOW the body is dead — retry with --force-retire-live \"<justification>\"." >&2
      exit 1
    fi
    body_row_state="UNREADABLE-OVERRIDDEN rc=$reader_rc"
  elif [ "$row_json" != "null" ]; then
    row_goal="$(ROW_JSON="$row_json" $PYLAUNCH -c 'import json,os
try: r=json.loads(os.environ["ROW_JSON"]); print(r.get("goal_id") or "unknown")
except Exception: print("unparseable")' 2>/dev/null || echo unknown)"
    row_claimed="$(ROW_JSON="$row_json" $PYLAUNCH -c 'import json,os
try: r=json.loads(os.environ["ROW_JSON"]); print(r.get("claimed_at") or "unknown")
except Exception: print("unparseable")' 2>/dev/null || echo unknown)"
    row_age_h="?"
    claimed_ct="$(date -d "$row_claimed" +%s 2>/dev/null || true)"
    case "$claimed_ct" in
      ''|*[!0-9]*) ;;
      *) row_age_h=$(( ($(date +%s) - claimed_ct) / 3600 ));;
    esac
    if [ -z "$FORCE_RETIRE_LIVE_JUST" ]; then
      log "REFUSED: a live in_flight_bodies row names this ref's body — goal=$row_goal claimed_at=$row_claimed (~${row_age_h}h ago)." >&2
      log "A RUNNING body still holds this carrier as its push target; retiring it deletes the handle mid-goal." >&2
      log "If the body is dead, its row is body_row_reaper.py's to remove (g-306-191) — reap first, then retire." >&2
      log "Or — only if you KNOW the body is dead — retry with --force-retire-live \"<justification>\"." >&2
      exit 1
    fi
    body_row_state="LIVE-OVERRIDDEN goal=$row_goal claimed_at=$row_claimed"
  else
    # : row_json == "null" is AMBIGUOUS BY CONSTRUCTION.
    # team-state-read.sh returns rc=0 / stdout "null" / EMPTY stderr for a path
    # that DOES NOT EXIST — byte-identical to a genuine "this sid has no live
    # row" (measured on four controls, one of them a positive control proving
    # the reader itself works). So the fail-closed branch above, written for an
    # "unreadable liveness source", could never fire on the failure mode that
    # actually occurs: any drift in the path string landed HERE and fell
    # straight through to the delete. Probe the SCHEMA before trusting a null.
    #
    # THE PROBE IS agent_status — deliberately NOT agent_status.<agent>.in_flight_bodies,
    # which is the obvious choice and is wrong. in_flight_bodies is created
    # LAZILY on first claim, so it is legitimately absent for any agent with no
    # live body (measured 2026-08-21: alpha and bravo carried it; echo, foxtrot
    # and zeta existed in agent_status WITHOUT it). Probing that path would
    # refuse every ordinary retire for those three, and guard-3660 states that
    # an ABSENT body row is a LEGITIMATE retire. A guard that misfires on the
    # normal case only teaches operators to pass --force-retire-live.
    status_json="$(bash "$TEAM_STATE_READER" --field agent_status --json 2>/dev/null)"
    status_rc=$?
    drift="$(REF_AGENT="$ref_agent" STATUS_JSON="$status_json" STATUS_RC="$status_rc" $PYLAUNCH -c '
import json, os, sys
rc  = os.environ.get("STATUS_RC", "1")
raw = os.environ.get("STATUS_JSON", "")
who = os.environ.get("REF_AGENT", "")
if rc != "0" or not raw.strip():
    print("agent_status is unreadable (reader rc=%s)" % rc); sys.exit(0)
try:
    st = json.loads(raw)
except Exception:
    print("agent_status did not parse as JSON"); sys.exit(0)
if not isinstance(st, dict) or not st:
    print("agent_status did not resolve to a non-empty container"); sys.exit(0)
if who not in st:
    print("team-state has no agent_status row for %r" % who); sys.exit(0)
if not isinstance(st.get(who), dict):
    print("agent_status[%r] is not a container" % who); sys.exit(0)
# in_flight_bodies absent for THIS agent -- or for EVERY agent -- is NOT drift
# (). It is the composer`s designed no-bodies-forked state:
# _team_state.py make_clear_body_row_modifier pops the key once it empties, so
# a fleet with no worker Body forked carries it nowhere. That was refused here
# as "renamed, or fleet fully idle" and blocked every retire on a reducer-only
# fleet. A rename cannot be told apart from that state by reading absence
# (guard-3951), so it is excluded where the two DO differ -- the writer`s field
# path, this reader`s and the clear op`s key name -- by
# test_body_row_key_is_one_name_across_writer_reader_and_clear.
print("")' 2>/dev/null)"
    if [ -n "$drift" ]; then
      if [ -z "$FORCE_RETIRE_LIVE_JUST" ]; then
        log "REFUSED: liveness for ${ref_agent}/${ref_sid} read \"null\", but the team-state schema looks DRIFTED — $drift." >&2
        log "\"null\" is what the reader returns for a NONEXISTENT path as well as for a genuinely-absent body row," >&2
        log "so retiring on it here could delete a LIVE body's carrier — an unrecoverable handle loss." >&2
        log "Fix the team-state path/schema, or — only if you KNOW the body is dead — retry with --force-retire-live \"<justification>\"." >&2
        exit 1
      fi
      body_row_state="SCHEMA-DRIFT-OVERRIDDEN $drift"
    else
      #  unit (d), guard-3660: a genuinely ABSENT row is still not "no live Body".
      # The row is written per CLAIM, so every live Body has none between two units, and
      # the drift probe above only catches a renamed key. Ask the independent signals
      # (origin's tip, the tip commit's clock, the reaper's opinion of the heartbeat
      # carrier) INSIDE this call, never from an earlier snapshot (guard-5952). TWO keys
      # permit: rc 0 AND a line that opens "RETIRE: ". A CARRY, a crash, a usage error, a
      # missing helper, and a helper that exits 0 without having decided all land in the
      # refusal below, so the deny path cannot turn into an approval (guard-3803). The
      # helper's own line is control-stripped before it goes into a JSON receipt.
      retire_gate_line="$($PYLAUNCH -W ignore "$RETIRE_GATE_PY" check --repo "$REPO" --ref "$RETIRE_REF" \
        --agent "$ref_agent" --sid "$ref_sid" 2>&1)"
      retire_gate_rc=$?
      retire_gate_line="${retire_gate_line//$'\n'/ | }"
      retire_gate_line="$(printf '%s' "$retire_gate_line" | tr -d '[:cntrl:]"\\')"
      # Keep the TAIL of a long line (a traceback ends in its exception). The guard matters:
      # ${v: -N} is EMPTY, not the whole value, when the value is shorter than N characters.
      if [ "${#retire_gate_line}" -gt 600 ]; then retire_gate_line="${retire_gate_line: -600}"; fi
      retire_gate_field=",\"retire_gate\":\"$retire_gate_line\""
      retire_gate_ok=0
      if [ "$retire_gate_rc" -eq 0 ]; then
        case "$retire_gate_line" in "RETIRE: "*) retire_gate_ok=1;; esac
      fi
      if [ "$retire_gate_ok" -ne 1 ]; then
        if [ -z "$FORCE_RETIRE_LIVE_JUST" ]; then
          log "REFUSED: ${ref_agent}/${ref_sid} has no in_flight_bodies row, which does not mean its Body is gone: the row is written per claim, so every live Body has none between two units (guard-3660)." >&2
          log "Independent signals (gate rc=$retire_gate_rc): ${retire_gate_line}" >&2
          log "CARRY it: leave the ref in place. It becomes retire-eligible once its tip and its heartbeat carrier have both gone stale." >&2
          log "Or - only if you KNOW the Body is dead - retry with --force-retire-live \"<justification>\"." >&2
          exit 1
        fi
        body_row_state="ABSENT-ROW-GATE-OVERRIDDEN ${retire_gate_line}"
      fi
    fi
  fi

  tip_sha="$(git -C "$REPO" rev-parse "$RETIRE_REF")"
  main_sha="$(git -C "$REPO" rev-parse refs/remotes/origin/main 2>/dev/null || echo unknown)"
  receipt_dir="$REPO/core/logs"
  mkdir -p "$receipt_dir" 2>/dev/null || true
  # Receipt JSON is printf-composed; the two operator-supplied strings are
  # sanitized (double-quote -> single-quote) so a justification cannot break
  # the receipt line's parseability.
  safe_just="${FORCE_RETIRE_LIVE_JUST//\"/\'}"
  liveness_override_field=""
  # : an EXPLICIT forced marker so a FORCED retirement (liveness gate
  # bypassed via --force-retire-live) is machine-distinguishable from a
  # gate-approved one on EVERY receipt line — not only by the presence of the
  # liveness_override field on the attempted line, and NOT at all on the
  # delete_succeeded/delete_failed outcome lines, which used to be byte-identical
  # forced-vs-not. `forced` is keyed on the SAME non-empty-justification
  # condition that actually activates the override (the refusal-site gates above
  # honor the bypass only when FORCE_RETIRE_LIVE_JUST is non-empty), so
  # forced:true can never disagree with the override the run performed.
  forced_field=",\"forced\":false"
  if [ -n "$safe_just" ]; then
    liveness_override_field=",\"liveness_override\":\"$safe_just\""
    forced_field=",\"forced\":true"
  fi
  # : the receipt is written BEFORE the destructive push and stays that
  # way (archive-before-delete.md: a receipt for an undeleted ref is harmless, a
  # deleted ref with no receipt is unrecoverable). So this line can only ever
  # mean "a retirement was ATTEMPTED" — `retired_at` is the attempt time, not a
  # completion claim. It says so now, and a SECOND append below records which
  # way the push actually went. Append-only, one write per line, both ways.
  # READING THE LEDGER: a record with NO `outcome` field predates this change
  # (71 such records at the time it landed) and its disposition is UNKNOWN —
  # never read an absent marker as success.
  printf '{"ref":"%s","tip_sha":"%s","retired_at":"%s","retired_by_agent":"%s","verified_ancestor_of_origin_main":"%s","body_row":"%s"%s%s%s,"outcome":"attempted","recreate_with":"git push origin %s:%s"}\n' \
    "$RETIRE_REF" "$tip_sha" "$(date +%Y-%m-%dT%H:%M:%S)" "${MIND_AGENT:-unknown}" "$main_sha" "${body_row_state//\"/\'}" "$liveness_override_field" "$forced_field" "$retire_gate_field" "$tip_sha" "$RETIRE_REF" \
    >> "$receipt_dir/worker-ref-retirements.jsonl"
  if git -C "$REPO" push origin ":$RETIRE_REF" >/dev/null 2>&1; then
    git -C "$REPO" update-ref -d "$RETIRE_REF" 2>/dev/null || true
    printf '{"ref":"%s","tip_sha":"%s","outcome":"delete_succeeded","at":"%s"%s}\n' \
      "$RETIRE_REF" "$tip_sha" "$(date +%Y-%m-%dT%H:%M:%S)" "$forced_field" \
      >> "$receipt_dir/worker-ref-retirements.jsonl"
    log "retired $RETIRE_REF (tip $tip_sha reachable from origin/main $main_sha)"
    log "receipt: core/logs/worker-ref-retirements.jsonl — recreate with: git push origin $tip_sha:$RETIRE_REF"
    exit 0
  fi
  # The push lost. Mark the attempt so the ledger cannot be read as a completed
  # retirement — this is the record the  defect was losing. Reachable,
  # not theoretical: two agents seeing the same stale carrier both pass the
  # reachability and liveness gates, the first deletes, and this push fails
  # "remote ref does not exist" with a receipt already on disk.
  printf '{"ref":"%s","tip_sha":"%s","outcome":"delete_failed","at":"%s"%s}\n' \
    "$RETIRE_REF" "$tip_sha" "$(date +%Y-%m-%dT%H:%M:%S)" "$forced_field" \
    >> "$receipt_dir/worker-ref-retirements.jsonl"
  log "remote delete FAILED for $RETIRE_REF — receipt written but the ref still exists on origin; retry later" >&2
  exit 1
fi

# --drain --merge --plan: the MERGE STEP of the one-invocation  drain (header; ). The plan's
# cleared tips come from worker_ref_drain.py merge-rows (the plan's owner reads the plan); the merging stays the
# single-ref route above, run with --no-fetch so a fetch cannot move a ref between the assertion and the merge. The
# assertions read local git and origin NOW, never the plan's account of them (guard-5952).
if [ "$DRAIN_MERGE" = 1 ]; then
  [ -f "$DRAIN_PY" ] || { log "FAULT: $DRAIN_PY is missing; nothing was merged" >&2; exit 4; }
  dm_out="$($PYLAUNCH "$DRAIN_PY" merge-rows --plan "$PLAN_FILE")" || {
    log "drain merge REFUSED: the plan's cleared tips could not be read (the reason is above); nothing was merged" >&2
    exit 4
  }
  dm_rows=(); while IFS= read -r dm_line; do [ -n "$dm_line" ] && dm_rows+=("$dm_line"); done <<< "$dm_out"
  dm_total=${#dm_rows[@]}; dm_i=0; dm_done=0; dm_merged=0; dm_ref=""; dm_tip=""
  dm_head() {
    printf 'HEAD %s tree %s' "$(git -C "$REPO" rev-parse --short=12 HEAD 2>/dev/null)" \
      "$(git -C "$REPO" rev-parse --short=12 'HEAD^{tree}' 2>/dev/null)"
  }
  dm_stop() {
    log "drain merge STOPPED at $dm_ref (tip ${dm_tip:0:12}): $1" >&2
    log "drain merge: $dm_done of $dm_total planned tip(s) are in HEAD; earlier merges stay in place and nothing after this tip was touched. Clear the cause and run the same call again: tips already in HEAD are skipped. $(dm_head)" >&2
    exit 1
  }
  log "drain merge: $dm_total cleared tip(s) in plan order from $PLAN_FILE; $(dm_head)"
  for dm_row in ${dm_rows[@]+"${dm_rows[@]}"}; do
    IFS=$'\t' read -r dm_ref dm_tip dm_verdict <<< "$dm_row"
    dm_i=$((dm_i + 1))
    log "drain merge $dm_i/$dm_total: $dm_ref tip=${dm_tip:0:12} ($dm_verdict)"
    dm_local="$(git -C "$REPO" rev-parse --verify -q "${dm_ref}^{commit}" 2>/dev/null)" || dm_local=""
    dm_seen="${dm_local:0:12}"
    [ "$dm_local" = "$dm_tip" ] || dm_stop "the local ref reads ${dm_seen:-nothing}, not the audited tip: it moved or is gone since the audit; nothing from it was merged"
    dm_ls="$(git -C "$REPO" ls-remote origin "$dm_ref" 2>&1)" || dm_stop "origin could not be read (git ls-remote rc=$?): ${dm_ls:0:200}"
    dm_remote="$(printf '%s\n' "$dm_ls" | awk -F'\t' -v r="$dm_ref" '$2 == r { print $1; exit }')"
    dm_seen="${dm_remote:0:12}"
    [ "$dm_remote" = "$dm_tip" ] || dm_stop "origin's ref reads ${dm_seen:-nothing}, not the audited tip: it moved or is gone since the audit; nothing from it was merged"
    log "  asserted: the local ref and origin's ref both read the audited tip"
    log "  before: $(dm_head)"
    if git -C "$REPO" merge-base --is-ancestor "$dm_tip" HEAD; then
      log "  already in HEAD: nothing to merge"
    else
      # --tip pins the merge to the audited tip ( slice 2 / outcome 2): the assertion above
      # read the local and origin refs at the plan's tip, but a ref can still move between that read
      # and this merge. Passing --tip merges exactly $dm_tip, so a moved ref cannot land unaudited
      # commits with rc 0 (the single-ref --merge <ref> --tip route, ).
      "${BASH:-bash}" "${BASH_SOURCE[0]}" --no-fetch --merge "$dm_ref" --tip "$dm_tip" --repo "$REPO"
      dm_rc=$?
      [ "$dm_rc" -eq 0 ] || dm_stop "--merge refused it (rc=$dm_rc; its message is above)"
      git -C "$REPO" merge-base --is-ancestor "$dm_tip" HEAD \
        || dm_stop "--merge returned 0 but the audited tip is not an ancestor of HEAD"
      dm_merged=$((dm_merged + 1))
    fi
    dm_done=$((dm_done + 1))
    log "  after:  $(dm_head)"
  done
  log "drain merge: DONE, $dm_done/$dm_total planned tip(s) are in HEAD ($dm_merged merged by this call) | $(dm_head) | next: --drain --landed --plan $PLAN_FILE [--tested-tree <oid>]"
  exit 0
fi

# --verify: the PRE-MERGE TEST of the one-invocation  drain (header;  unit a).
# It reads the saved plan and this repo, never fetches, and builds its snapshots outside the
# repo, so the live tree is untouched. worker_ref_drain_verify.py owns the semantics and the exit
# code (0 CLEAN, 1 STOP, 2 UNMEASURED, 4 refused or faulted). A refusal here is 4, never 1: exit 1
# is the verdict "do not merge", and a missing flag must not read as a measured red. It sits
# before --landed so that a combined call is refused instead of answering only one question.
if [ "$DO_VERIFY" = 1 ]; then
  [ "$DO_LANDED" = 1 ] && { log "REFUSED: --verify and --landed are different questions (before the merges, after them); run one at a time; nothing was run" >&2; exit 4; }
  [ -n "$PLAN_FILE" ] || { log "REFUSED: --verify needs --plan <file>, a plan saved with: --drain --save <file>; nothing was run" >&2; exit 4; }
  verify_args=(); [ "$AS_JSON" = 1 ] && verify_args+=(--json)
  _with_drain_heartbeat $PYLAUNCH "$VERIFY_PY" --repo "$REPO" --plan "$PLAN_FILE" ${verify_args[@]+"${verify_args[@]}"}
  exit $?
fi

# Both helper modes below hand the helper's exit code straight through, and a python that cannot
# open its script also exits 2, which --landed reads as UNMEASURED. Exit 4 is a fault, never a verdict.
if [ "$DO_LANDED" = 1 ] || [ "$DO_DRAIN" = 1 ]; then
  [ -f "$DRAIN_PY" ] || { log "FAULT: $DRAIN_PY is missing; no verdict was reached" >&2; exit 4; }
fi

# --landed: the LANDING CHECK of the one-invocation  drain (header; ).
# READ-ONLY by construction, and it reads only the saved plan and this repo, so it never
# fetches. worker_ref_drain.py owns the semantics and the exit code (0 landed as planned,
# 1 not as planned, 2 unmeasured, 4 a fault). It sits before the plan branch so that
# `--drain --landed` and `--landed` alone both land here.
if [ "$DO_LANDED" = 1 ]; then
  [ -n "$PLAN_FILE" ] || { log "REFUSED: --landed needs --plan <file>, a plan saved with: --drain --save <file>" >&2; exit 4; }
  landed_args=(); [ "$AS_JSON" = 1 ] && landed_args+=(--json)
  [ -n "$TESTED_TREE" ] && landed_args+=(--tested-tree "$TESTED_TREE")
  $PYLAUNCH "$DRAIN_PY" landed --repo "$REPO" --plan "$PLAN_FILE" ${landed_args[@]+"${landed_args[@]}"}
  exit $?
fi

# --drain: the PLAN half of the one-invocation  drain (header; ).
# READ-ONLY by construction. It consumes this script's own --json report, so TIP
# selection, carry state and the per-ref counts stay with that instrument and are
# re-derived nowhere else. It never runs --check, whose producer gate writes a
# shared world-store field, and the helper merges, pushes and retires nothing.
if [ "$DO_DRAIN" = 1 ]; then
  drain_args=(); [ "$AS_JSON" = 1 ] && drain_args+=(--json)
  [ -n "$TESTED_TREE" ] && drain_args+=(--tested-tree "$TESTED_TREE")
  [ -n "$SAVE_FILE" ] && drain_args+=(--save "$SAVE_FILE")
  [ -n "$SAVE_FILE" ] && [ -n "${WORLD_PATH:-}" ] && drain_args+=(--receipt-root "$WORLD_PATH/audit-reports/carrier-drain")
  drain_report="$("${BASH:-bash}" "${BASH_SOURCE[0]}" --no-fetch --json --repo "$REPO")" || {
    log "drain plan REFUSED: the --json report it is built from failed; nothing was planned" >&2
    exit 1
  }
  printf '%s' "$drain_report" \
    | $PYLAUNCH "$DRAIN_PY" plan --repo "$REPO" --refs-json - --audit-py "$AUDIT_PY" ${drain_args[@]+"${drain_args[@]}"}
  exit $?
fi

# Report. For each worker ref: how many commits it carries that HEAD does not,
# and which of those touch the framework paths that motivated the carrier.
# PREFIX form 'refs/workers/', NOT the glob 'refs/workers/*'. for-each-ref
# matches patterns with PATHNAME semantics, so `*` does not cross a `/` — and
# every carrier ref is refs/workers/<agent>/<sid>, three levels deep. The glob
# form matched ZERO refs while the push and the fetch had both succeeded and the
# ref was sitting in the local ref store. Measured 2026-08-08 on a fleet box while
# building this script: 'refs/workers/*' -> 0, 'refs/workers/**' -> 1,
# 'refs/workers/' -> 1. The failure is silent and success-shaped — a consumer
# that lists nothing is indistinguishable from a fleet with no workers, which is
# the exact defect this whole carrier exists to close, reproduced one layer out.
REFS="$(git -C "$REPO" for-each-ref --format='%(refname)' 'refs/workers/' 2>/dev/null)"

# Collect first, emit second: supersession is a PAIRWISE property (ref A is an
# ancestor of ref B), so it cannot be computed inside a single streaming pass.
# Chains are the normal shape, not the edge case — one agent's successive
# session SIDs each push a ref, and every earlier ref is a strict ancestor of
# the next (measured 2026-08-12,  N1: 6 refs = 2 chains; the 4
# non-tip refs were pure duplication, and a report that enumerates them as
# separate work inflates the review burden 3x). Outstanding therefore counts
# TIPS ONLY: superseded refs are listed but tagged, so the reader reviews the
# tip and knows the ancestor is contained in it.
REF_LIST=()
while IFS= read -r ref; do
  [ -n "$ref" ] && REF_LIST+=("$ref")
done <<< "$REFS"

superseding_of() {
  # Print the ref that supersedes $1 (first found), or nothing.
  # Equal-tip tie-break: when two refs point at the SAME commit each is an
  # ancestor of the other; marking both superseded would vanish the work from
  # the outstanding count entirely, so only the lexically-greater ref defers.
  local a="$1" b a_sha b_sha
  a_sha="$(git -C "$REPO" rev-parse "$a" 2>/dev/null)"
  for b in "${REF_LIST[@]}"; do
    [ "$a" = "$b" ] && continue
    b_sha="$(git -C "$REPO" rev-parse "$b" 2>/dev/null)"
    if [ "$a_sha" = "$b_sha" ]; then
      [ "$a" \> "$b" ] && { echo "$b"; return 0; }
      continue
    fi
    if git -C "$REPO" merge-base --is-ancestor "$a" "$b" 2>/dev/null; then
      echo "$b"; return 0
    fi
  done
  return 0
}

# One status line (tab-separated, state first) for a tip, read from the hold
# ledger. A helper failure is its own state and never a healthy "none" (the
# F-002 rule below): the caller prints it, treats the tip as NOT held, and the
# detector keeps reporting the tip.
carry_status() {
  local out
  out="$($PYLAUNCH "$CARRY_PY" status --ref "$1" --tip "$2")" \
    || out=$'unreadable\t-\t-\t-\t-\t-\tworker_ref_carries.py status exited non-zero'
  printf '%s\n' "$out"
}

# By-record audit of the *.jsonl paths that make a ref MIXED (see the header paragraph;
# carrier_merge_audit.py owns the semantics and the verdict words). $1 = the tip commit,
# $2 = the merge-tree result tree. Only a path that DELETES lines is audited: a path with
# no deleted line cannot have lost or altered a record. Every failure prints its own
# UNMEASURED line, so no failure can read as CLEARS (the F-002 rule above).
merge_audit_paths() {
  local tip="$1" mtree="$2" cap=6 seen=0 skipped=0 a d p out
  if [ -z "$tip" ]; then
    echo "        audit UNMEASURED (the tip commit did not resolve)"
    return 0
  fi
  while IFS=$'\t' read -r -d '' a d p; do
    case "$p" in *.jsonl) ;; *) continue;; esac
    case "$d" in ''|*[!0-9]*|0) continue;; esac
    seen=$((seen+1))
    if [ "$seen" -gt "$cap" ]; then skipped=$((skipped+1)); continue; fi
    out="$($PYLAUNCH "$AUDIT_PY" --repo "$REPO" --path "$p" --pre HEAD --tip "$tip" --merged "$mtree" < /dev/null)" \
      || out="audit $p: UNMEASURED (carrier_merge_audit.py exited non-zero)"
    printf '%s\n' "$out" | sed 's/^/        /'
  done < <(git -C "$REPO" diff --numstat -z --no-renames HEAD "$mtree" 2>/dev/null)
  if [ "$seen" = 0 ]; then
    echo "        no *.jsonl path in this merge deletes a line, so the by-record audit has nothing to measure."
  fi
  if [ "$skipped" -gt 0 ]; then
    echo "        ($skipped more *.jsonl path(s) that delete lines were NOT audited: cap $cap per ref)"
  fi
}

# THE framework-path predicate, defined ONCE (). Three readers: the three-dot touch
# list (fw_all), the merge-result count (fw_real), and the non-framework disclosure the report
# prints on a framework-bearing ref, which is the COMPLEMENT of fw_real and must not be able to
# disagree with it (a path one reader counts and another does not is double-listed or never listed).
FW_PATH_RE='^(core/|\.claude/|CLAUDE\.md|mind_api/src/|mind_api/tests/)'

n_refs=0; n_outstanding=0; n_unreadable=0; n_carried=0
# Dependency-pull accumulators (): the reducer-lane producer needs to
# know whether ANY outstanding tip carries framework content, which this loop
# already computes exactly. Re-deriving it after the loop would be a second
# copy of an instrument that exists (guard-2676).
pull_fw_total=0; pull_tip_count=0; pull_first_ref=""
NOW_CT="$(date +%s)"
CHECK_BREACHES=()
# : memoize the content-bearing-merge verdict by merge sha. `git show
# --remerge-diff` re-does the whole merge to print what the merge added, and the loop
# below runs it once per merge commit on every ref on every run: 139 calls, ~78 of the
# 87 s one --check took on a 12-ref box (load 28-33). A recorded merge never changes, so
# its verdict is cached by sha in an append-only file under the common git dir (derived
# data: deleting the file re-derives every verdict). Each verdict is appended the moment
# it is known, so a killed run keeps its progress and the next one resumes. Only a
# SUCCESSFUL show is cached; a failed one keeps the old reading (content-free) and is
# recomputed next run. The output is read in full (wc -c), never closed early
# (head -c 1), so git's exit status is clean on every platform.
RM_CACHE=""
_rm_gcd="$(git -C "$REPO" rev-parse --git-common-dir 2>/dev/null)"
if [ -n "$_rm_gcd" ]; then
  case "$_rm_gcd" in /*|[A-Za-z]:*) ;; *) _rm_gcd="$REPO/$_rm_gcd";; esac
  if [ -d "$_rm_gcd" ] && [ -w "$_rm_gcd" ]; then RM_CACHE="$_rm_gcd/worker-ref-remerge.cache"; fi
fi
# remerge_verdict <merge-sha>: prints 1 (the merge carries hunks of its own) or 0.
remerge_verdict() {
  local m="$1" v="" nbytes rc
  if [ -n "$RM_CACHE" ] && [ -f "$RM_CACHE" ]; then
    v="$(awk -v m="$m" '$1 == m { print $2; exit }' "$RM_CACHE" 2>/dev/null)"
    case "$v" in 0|1) printf '%s' "$v"; return 0;; esac
  fi
  nbytes="$(git -C "$REPO" show --remerge-diff --format= "$m" 2>/dev/null | wc -c; exit "${PIPESTATUS[0]}")"
  rc=$?
  nbytes=$((nbytes + 0))
  if [ "$nbytes" -gt 0 ]; then v=1; else v=0; fi
  if [ "$rc" = 0 ] && [ -n "$RM_CACHE" ]; then
    printf '%s %s\n' "$m" "$v" >> "$RM_CACHE" 2>/dev/null || true
  fi
  printf '%s' "$v"
}
[ "$AS_JSON" = 1 ] && printf '{"refs":['
first=1
for ref in ${REF_LIST[@]+"${REF_LIST[@]}"}; do
  n_refs=$((n_refs+1))
  sid="${ref##*/}"; agent_seg="${ref%/*}"; agent="${agent_seg##*/}"
  # F-002 (): the rev-list ERROR value must not be byte-identical to
  # the healthy "fully contained" 0. A ref whose rev-list fails (bad object,
  # corrupt ref, unfetched sid) was previously reported as fully consumed and
  # silently dropped out of `outstanding` — for a visibility instrument that is
  # the wrong direction to fail (guard-2298/guard-3662 class). Errors now land
  # in their own `unreadable` bucket: never counted outstanding (the count is
  # unknowable), never folded into "nothing outstanding" either.
  unreadable=0
  ahead_all="$(git -C "$REPO" rev-list --count "HEAD..$ref" 2>/dev/null || echo '')"
  case "$ahead_all" in ''|*[!0-9]*) unreadable=1; ahead_all=0; n_unreadable=$((n_unreadable+1));; esac
  # `ahead` counts UNLANDED CONTENT, not unlanded commits ( drain,
  # 2026-08-17). A live body syncs origin/main into its branch with plain
  # "Merge remote-tracking branch 'origin/main'" commits; once main has consumed
  # the body's real work, those sync merges are the only commits main lacks and
  # they carry NOTHING main does not already have — yet the plain rev-list count
  # read them as commits_ahead=2, the three-dot diff below listed the 41
  # framework files they had pulled FROM main, and the ref reported as an
  # outstanding TIP: a perpetual false advisory at every iteration-close AND a
  # drain-lane fire every interval that would merge nothing and pay the full-suite
  # gate for it. So: non-merge commits count; a merge commit counts ONLY if it
  # carries content of its own — `git show --remerge-diff` prints exactly the
  # hunks a merge added beyond the automatic result (a conflict resolution or an
  # evil merge), and prints nothing for a clean sync. Measured on the live refs
  # before shipping: 6 sync merges across two bodies read 0 bytes each; the one
  # hand-resolved merge in main's history (fc2b0ca8d) read 5,129 — the
  # discriminator has both a negative and a positive control. Content-free sync
  # merges are reported separately as `sync_merges` so the reader can see WHY a
  # ref with commits main lacks is nevertheless nothing to consume.
  ahead=0; sync_merges=0
  if [ "$unreadable" = 0 ] && [ "$ahead_all" -gt 0 ]; then
    ahead="$(git -C "$REPO" rev-list --count --no-merges "HEAD..$ref" 2>/dev/null || echo '')"
    case "$ahead" in ''|*[!0-9]*) ahead="$ahead_all";; esac
    for m in $(git -C "$REPO" rev-list --merges "HEAD..$ref" 2>/dev/null); do
      if [ "$(remerge_verdict "$m")" = 1 ]; then
        ahead=$((ahead+1))          # content-bearing merge: real unlanded work
      else
        sync_merges=$((sync_merges+1))
      fi
    done
  fi
  # Framework-path files carried by those commits — the output class this
  # carrier exists for. A ref carrying only agent-store churn is not a
  # framework delivery and should not read like one.
  # Count the FULL set, then truncate only the DISPLAY. Counting after `head -N`
  # makes the count silently equal the cap, so a ref carrying 300 framework files
  # and one carrying exactly 50 report identically — a bounded reading presented
  # as a total (guard-346). Caught on this script's own first run: it printed
  # framework_files=50 against a true 125-commit delta.
  # A ref whose only unlanded commits are content-free sync merges carries no
  # framework files of its own — the three-dot diff would list what it pulled
  # FROM main, so it is skipped rather than reported (same false-reading class).
  # mind_api/{src,tests} IS framework and must be counted here ().
  # This predicate gates the DEMAND signal: fw_count>0 is what increments
  # pull_tip_count (below), which is worth pull_boost=4.00 — the out-of-cadence
  # promotion. While it read '^(core/|\.claude/|CLAUDE\.md)' a ref carrying only
  # daemon code scored fw_count=0, so it raised NO pull signal and waited out the
  # ordinary interval timer. The ref was never invisible (n_outstanding
  # increments unconditionally); what it lost was the demand signal and the
  # merge suggestion gated on the same count. promotion-preflight.sh already
  # defines framework as 'core/config, core/scripts, .claude/{skills,rules},
  # CLAUDE.md, settings.json, mind_api/{src,tests}' (.claude/rules/
  # promotion-cycle.md) — two instruments disagreeing, with the narrower one
  # gating a fleet-visible signal. Measured before widening (30d, 6,718
  # non-merge commits): 273 touched mind_api/, 100 of them touched NO
  # core/|.claude/|CLAUDE.md — 36.6% of daemon work, so the dropped population
  # is common. Consumers audited: nothing outside this script reads
  # framework_files, and --check thresholds key on ahead/age_h, never fw_count.
  fw_all=""
  if [ "$ahead" -gt 0 ]; then
    fw_all="$(git -C "$REPO" diff --name-only "HEAD...$ref" 2>/dev/null \
              | grep -E "$FW_PATH_RE")"
  fi
  fw_count="$(printf '%s' "$fw_all" | grep -c . || true)"
  fw="$(printf '%s' "$fw_all" | head -50)"
  fw_more=$(( fw_count > 50 ? fw_count - 50 : 0 ))
  # DEMAND-SIGNAL CONTENT TEST ( occ188, 2026-09-12, alpha).
  # `fw_count` above answers "what framework paths did this ref's commits
  # TOUCH" — a three-dot question, and three-dot is the RIGHT instrument for
  # it (guard-3094 / guard-4573: a two-dot range attributes main's own advance
  # to the ref, sign-inverted). Do NOT "fix" that line to two-dot.
  # But `fw_count` ALSO gates pull_tip_count below, and that is a different
  # question: "would merging this ref change a framework path HEAD lacks?"
  # Content that reached main by ANY OTHER ROUTE — a sibling ref's merge, or a
  # hunk-carry landing the same blobs under a different commit — leaves this
  # ref's own commits unreachable, so the three-dot list keeps naming those
  # paths forever while merging them is a no-op.
  # MEASURED occ188: ref ddcd6db0 reported framework_files=4 naming
  # _split_repo.py, completed-not-committed-sweep.py, gates/uncommitted_work.py
  # and test_split_repo_shared.py. All four blobs were byte-identical at HEAD,
  # origin/main AND the ref — occ187 carried those hunks and landed them as
  # 34173042b7. three-dot=4, two-dot=0, merge-tree=0. echo read the 4,
  # raised a pull_signal naming "4 framework file(s)", and re-promoted this
  # goal out of cadence (+4.00) on a payload that did not exist.
  # WHY THE EXISTING DISCRIMINATOR MISSES IT: the occ165 correction tests
  # merge-tree over the WHOLE ref. This ref's agent-store delta is genuinely
  # outstanding, so the whole-ref test correctly returns NOT-phantom while the
  # framework half is entirely phantom. Per-path is the resolution — same
  # instrument, finer granularity.
  # `mt_total` is the SAME merge-tree read, UNFILTERED: how many paths of ANY
  # kind merging would change. It exists because fw_real=0 and "merging is a
  # no-op" are DIFFERENT CLAIMS, and occ188's own fix stated the second while
  # measuring only the first (occ189, 2026-09-12, alpha). A ref whose
  # framework half is 100% phantom can still carry a live agent-store delta —
  # that is not hypothetical, it is the state ddcd6db0 was in at 02:29 on the
  # very firing that shipped the fw_real gate: four phantom framework blobs
  # beside a genuinely outstanding experience.jsonl. Telling an operator "do
  # NOT merge, this yields a no-op merge commit" on that ref discards real
  # content on the strength of a measurement that never looked at it.
  # mt_total is DELIBERATELY NOT a second pull-signal gate — the demand signal
  # is framework-only by design and stays keyed on fw_real. This value governs
  # WORDING only: which of the two claims --check is entitled to make.
  # -1 = UNMEASURED (old-format merge-tree / unresolvable tree). Where that
  # value actually surfaces is the `merge_paths_real` JSON field and the
  # fail-open note on the merge recommendation below — NOT a third phantom
  # message. This comment claimed the opposite for one hour (occ190,
  # 2026-09-12): an unreadable merge-tree also leaves fw_real at fw_count>0,
  # so the phantom block is not entered at all and no fallback sentence there
  # can ever print. Proved by running it, not by reading it (guard-3478):
  # a PATH shim returning a blob oid from `git merge-tree` — the exact
  # "unresolvable tree" cause named above — printed `merge with:`.
  # THE ENTRY CONDITION WAS `fw_count > 0` AND THAT LEFT THE ONE CLASS mt_total
  # EXISTS FOR PERMANENTLY UNMEASURED (occ191, 2026-09-12, alpha). A ref
  # with framework_files=0 and commits_ahead>0 is PURE agent-store — no
  # framework half at all — so it skipped the block entirely and reported
  # merge_paths_real=-1 forever, while the report block below (gated on the
  # same `fw_count > 0`) printed NO detail line for it at all. That is exactly
  # the trap guard-6539 was written for on THIS ref: "framework_files=0 means
  # carries nothing under core/ or .claude/ — it does NOT mean safe to merge."
  # A guardrail cannot outvote the instrument it guards (guard-1984), so the
  # measurement moves into the instrument.
  # MEASURED occ191, ref faec5e55 (ahead=4, fw_count=0): merge-tree says
  # merging changes ONE path, agents/alpha/changelog.jsonl, as 0 insertions /
  # 99 DELETIONS — 99 append-only audit records from 04:36-04:38 that exist at
  # HEAD and not in the carrier's snapshot. The old report said nothing at all.
  # WIDENING CANNOT RAISE THE DEMAND SIGNAL, which is why this direction is
  # safe: fw_real filters the merge-tree result to framework prefixes, and the
  # merge result vs HEAD is a SUBSET of the three-dot touch list, so
  # fw_real <= fw_count always — at fw_count=0 the new branch leaves fw_real 0
  # and pull_fw_total/pull_tip_count are untouched. It adds a measurement, not
  # a signal (guard-2499's widening rule, measured over all 4 live refs).
  # mt_add/mt_del carry DIRECTION. "merging would change N path(s)" reads as N
  # paths of NEW content, which is the occ189 overclaim one level down: a
  # carrier is a SNAPSHOT of a moving set, so its delta is routinely a LOSS.
  # This is the numstat guard-6539 prescribes, taken from the merge-tree result
  # rather than the three-dot touch list (occ188: three-dot answers "what did
  # these commits touch", never "what would merging change").
  fw_real="$fw_count"
  mt_total=-1
  mt_add=-1
  mt_del=-1
  mt_conf=-1
  mt_conf_paths=""
  mt_retrack=-1
  mt_retrack_paths=""
  if [ "$fw_count" -gt 0 ] || [ "$ahead" -gt 0 ]; then
    # ONE read, THEN split it three ways. The `| head -1` that extracts the tree
    # oid is correct and stays (guard-6648 clause 1) — but as the ONLY consumer
    # of this command it also discarded the CONFLICT report on lines 2..N, and,
    # because `$?` after a pipeline is the LAST stage's, merge-tree's own rc as
    # well (guard-1473 / guard-696 / guard-1150; guard-5244 is this same defect
    # one context over, on `git merge` output). That is guard-6648 clause 2 —
    # "read the conflict report as signal" — which was never implemented.
    # MEASURED occ192 (2026-09-13, alpha, uname 6.8.0-139-generic) on ref
    # faec5e55: merge-tree rc=1, 11 lines, "CONFLICT (add/add)" on an agent
    # experience file — and --check printed "append-only (+171 / -0): safe
    # shape. Merge only if the content is wanted". Both halves were wrong, not
    # just the verdict: new-mode merge-tree still WRITES a tree for a conflicted
    # merge, with conflict markers embedded in the conflicting blob, so every
    # count below was taken over a tree that can never be committed as-is — that
    # one path carried 3 markers and contributed 79 of the 171 "added" lines.
    # NEGATIVE CONTROL, same run, ref ddcd6db0: rc=0, 1 line, no CONFLICT.
    # Both discriminators are free and already in this output.
    _mtout="$(git -C "$REPO" merge-tree HEAD "$ref" 2>/dev/null)"; _mtrc=$?
    _mt="$(printf '%s\n' "$_mtout" | head -1)"
    # Paths come from the conflicted-file-info section (lines 2..first blank,
    # `<mode> <oid> <stage>\t<path>`), which lists EVERY conflict type. The
    # CONFLICT messages are not a path source: modify/delete has no "Merge
    # conflict in", so occ246 printed "1 conflicted path(s):" over a blank line.
    mt_conf_paths="$(printf '%s\n' "$_mtout" | awk 'NR==1{next} /^$/{exit} {sub(/^[^\t]*\t/,""); print}' | sort -u)"
    if [ -n "$_mt" ] && git -C "$REPO" rev-parse --verify -q "$_mt^{tree}" >/dev/null 2>&1; then
      # Only inside this branch is a 0 a MEASUREMENT rather than an absence —
      # outside it the merge-tree read did not resolve, and mt_conf stays -1
      # (UNMEASURED) under the same convention mt_total/mt_add/mt_del use.
      mt_conf="$(printf '%s' "$mt_conf_paths" | grep -c . || true)"
      case "$mt_conf" in ''|*[!0-9]*) mt_conf=0;; esac
      # rc!=0 with no parsed CONFLICT line is still a conflicted merge — trust
      # the status over the parse, and never let a wording change silently
      # downgrade the disclosure to "clean".
      [ "$_mtrc" -ne 0 ] && [ "$mt_conf" = 0 ] && mt_conf=1
      fw_real="$(git -C "$REPO" diff --name-only HEAD "$_mt" 2>/dev/null \
                 | grep -cE "$FW_PATH_RE" || true)"
      case "$fw_real" in ''|*[!0-9]*) fw_real="$fw_count";; esac
      mt_total="$(git -C "$REPO" diff --name-only HEAD "$_mt" 2>/dev/null | grep -c . || true)"
      case "$mt_total" in ''|*[!0-9]*) mt_total=-1;; esac
      _ns="$(git -C "$REPO" diff --numstat HEAD "$_mt" 2>/dev/null \
             | awk '$1 ~ /^[0-9]+$/ && $2 ~ /^[0-9]+$/ {a+=$1; d+=$2} END {printf "%d %d", a+0, d+0}')"
      case "$_ns" in
        [0-9]*' '[0-9]*) mt_add="${_ns% *}"; mt_del="${_ns#* }" ;;
        *) mt_add=-1; mt_del=-1 ;;
      esac
      # RE-TRACK (, from  occ246): paths the merge result ADDS
      # that an ignore rule excludes. A path HEAD does not track is ordinary new
      # content; one HEAD does not track AND ignores is an untrack this merge
      # would undo. Carrier 9c5cc235 re-added the spool  untracked,
      # and this report called it "append-only: safe shape". --no-renames keeps
      # a move onto an ignored path from hiding as an R; --no-index tests the
      # RULE, not this box's index. check-ignore rc 1 = none matched; any other
      # non-zero leaves mt_retrack at -1 (UNMEASURED), never 0.
      if _added="$(git -C "$REPO" diff --name-only --no-renames --diff-filter=A HEAD "$_mt" 2>/dev/null)"; then
        mt_retrack=0
        if [ -n "$_added" ]; then
          # Membership WITHOUT -v: under -v, check-ignore also prints, and exits
          # 0 for, a path a later `!pattern` RE-INCLUDES, which is NOT ignored
          # (measured git 2.43.0). -v then runs over the ignored set only, to
          # name each path's rule.
          _ign="$(printf '%s\n' "$_added" | git -C "$REPO" check-ignore --no-index --stdin 2>/dev/null)"
          case "$?" in
            0) mt_retrack="$(printf '%s\n' "$_ign" | grep -c . || true)"
               mt_retrack_paths="$(printf '%s\n' "$_ign" | git -C "$REPO" check-ignore --no-index -v --stdin 2>/dev/null)" \
                 || mt_retrack_paths="$(printf '%s\n' "$_ign" | awk '{print "rule unread\t" $0}')" ;;
            1) ;;
            *) mt_retrack=-1 ;;
          esac
        fi
      fi
    fi
    # Else: old-format merge-tree, or an unresolvable tree — FAIL OPEN to
    # fw_count (set above). Under-signalling is the worse error here: a
    # suppressed pull signal strands framework work silently, while a false
    # one costs one extra drain pass (guard-3660's asymmetry, same direction).
  fi
  # Goal ids NAMED by the unlanded commits (). `commits_ahead` and
  # `framework_files` say HOW MUCH is stranded; nothing said WHAT WORK it is,
  # so a reader deciding "drain now or later?" had no way to see that a ref
  # holds the precondition for the goal they are about to pick. MEASURED
  # (2026-09-04, the incident this closes): ref .../2fda1f3e carried
  # a0f9f37c22 + dd77e0e97a, whose messages name  AND its parent
  #  — and  was the very goal being selected while the ref was
  # judged "0-1h old, not urgent". The information was in the commit messages
  # the whole time and no instrument surfaced it.
  #
  # Same content-not-commits rule as `ahead` and `fw_all`: --no-merges drops
  # sync merges, and --invert-grep drops iteration-push.sh's self-heal churn
  # commit, whose message names  in EVERY
  # such commit on EVERY ref — a constant that would otherwise appear as
  # stranded work on refs carrying none. Its diff is agent-namespace only.
  #
  # ADVISORY AND LOSSY BY CONSTRUCTION, stated so nobody reads an empty value
  # as "this ref strands nothing": the goal-id-in-commit-message convention is
  # partial (measured ~32 of 60 commits in goal-claim-commit-gate.py), so an
  # empty `goal_ids` means "no commit here NAMED a goal", never "no goal work
  # is stranded here". commits_ahead remains the count of record.
  goal_ids=""
  if [ "$ahead" -gt 0 ]; then
    goal_ids="$(git -C "$REPO" log --format='%B' --no-merges \
                  --invert-grep --grep='pre-merge self-namespace churn' \
                  "HEAD..$ref" 2>/dev/null \
                | grep -oE 'g-[0-9]+-[0-9]+' | sort -u | tr '\n' ' ')"
    goal_ids="${goal_ids% }"
  fi
  is_self=0; [ -n "$SELF_SID" ] && [ "$sid" = "$SELF_SID" ] && is_self=1
  superseded_by=""
  [ "$ahead" -gt 0 ] && superseded_by="$(superseding_of "$ref")"
  # Stranding age = the OLDEST commit this branch lacks (how long has finished
  # work been waiting), not the newest (which only says the body is alive).
  # Same content-not-commits rule as `ahead`: a sync merge older than the body's
  # real work must not age the ref past MAX_AGE_H on its own. Non-merge commits
  # first; fall back to the full list only when the unlanded content IS a merge.
  oldest_ct="$(git -C "$REPO" log --format=%ct --no-merges "HEAD..$ref" 2>/dev/null | tail -1)"
  [ -z "$oldest_ct" ] && oldest_ct="$(git -C "$REPO" log --format=%ct "HEAD..$ref" 2>/dev/null | tail -1)"
  age_h=0
  case "$oldest_ct" in
    ''|*[!0-9]*) ;;
    *) age_h=$(( (NOW_CT - oldest_ct) / 3600 )); [ "$age_h" -lt 0 ] && age_h=0;;
  esac
  is_tip=0
  carried=0; carry_state="none"; carry_owner="-"; carry_at="-"; carry_exp="-"; carry_by="-"; carry_rtip="-"; carry_reason="-"
  tip_full="$(git -C "$REPO" rev-parse "$ref^{commit}" 2>/dev/null || echo '')"
  if [ "$ahead" -gt 0 ] && [ "$is_self" = 0 ] && [ -z "$superseded_by" ]; then
    is_tip=1
    n_outstanding=$((n_outstanding+1))
    # A recorded CARRY on THIS exact tip takes it out of both fleet-visible
    # outputs below, the STRANDED thresholds and the dependency-pull inputs. A
    # moved tip, a lapsed hold and an unreadable ledger all land here as "not
    # held", so every failure direction keeps the tip visible. It stays in
    # n_outstanding: it is still outstanding, on purpose.
    if [ -n "$tip_full" ]; then
      IFS=$'\t' read -r carry_state carry_owner carry_at carry_exp carry_by carry_rtip carry_reason <<<"$(carry_status "$ref" "$tip_full")"
      case "$carry_state" in
        held|lapsed|voided|released|none|unreadable) ;;
        *) carry_reason="unexpected helper output: ${carry_state:0:60}"; carry_state="unreadable";;
      esac
    fi
    if [ "$carry_state" = held ]; then
      carried=1; n_carried=$((n_carried+1))
    elif [ "$fw_real" -gt 0 ]; then
      pull_fw_total=$((pull_fw_total+fw_real))
      pull_tip_count=$((pull_tip_count+1))
      [ -z "$pull_first_ref" ] && pull_first_ref="$ref"
    fi
  fi
  # : bash cannot import goal_id_patterns.py. The authoritative goal-id
  # validation lives in worker_ref_carries.py (GOAL_ID_ANCHORED, converted); this
  # is a local JSON-sanitisation guard only — it rejects non-goal strings before
  # they enter carry_owner_json. The pattern is intentionally open-ended (no digit
  # cap) and matches the SSOT's acceptance set for the g-NNN-NN shape.
  carry_owner_json=""; [[ "$carry_owner" =~ ^g-[0-9]+-[0-9]+$ ]] && carry_owner_json="$carry_owner"
  # Threshold evaluation — TIPS only (an ancestor's depth is contained in its
  # tip's), and evaluate BOTH axes rather than stopping at the first breach
  # (guard-3644: an AND/OR probe that reports only its first failing condition
  # hides the shape of the problem).
  if [ "$DO_CHECK" = 1 ] && [ "$is_tip" = 1 ] && [ "$carried" = 0 ]; then
    breach=""
    [ "$ahead" -gt "$MAX_DEPTH" ] && breach="depth=$ahead>(max $MAX_DEPTH)"
    if [ "$age_h" -gt "$MAX_AGE_H" ]; then
      [ -n "$breach" ] && breach="$breach "
      breach="${breach}oldest_unlanded=${age_h}h>(max ${MAX_AGE_H}h)"
    fi
    [ -n "$breach" ] && CHECK_BREACHES+=("$ref: $breach")
  fi
  # An unreadable ref is itself a visibility failure — surface it through the
  # same banner the thresholds use, whether or not it is a tip (tip-ness is
  # derived from `ahead`, which is exactly what could not be read).
  if [ "$DO_CHECK" = 1 ] && [ "$unreadable" = 1 ]; then
    CHECK_BREACHES+=("$ref: unreadable (rev-list failed — bad object, corrupt ref, or unfetched sid; ahead-count unknown, NOT counted outstanding)")
  fi
  if [ "$AS_JSON" = 1 ]; then
    [ "$first" = 0 ] && printf ','
    first=0
    # merge_paths_real is the machine half of the occ189 correction: -1 means
    # UNMEASURED (never 0 — a consumer reading -1 as "no-op" inverts the
    # fail-open direction the fw_real block is built on). merge_added_real /
    # merge_deleted_real carry DIRECTION under the same -1 convention (occ191):
    # a path count alone cannot distinguish content arriving from content being
    # dropped by a stale carrier, and on an append-only store the second is the
    # common case. merge_conflicts_real (occ192) is the machine half of the
    # CONFLICT disclosure, same -1 convention: a consumer reading -1 as "clean"
    # makes exactly the claim the human line refuses to make. 0 means MEASURED
    # clean — it is set only inside the resolved-tree branch.
    # merge_retrack_real () is the RE-TRACK count under the same -1 convention,
    # appended LAST so --drain's plan reads the ignore test instead of re-deriving it.
    printf '{"ref":"%s","agent":"%s","sid":"%s","commits_ahead":%s,"framework_files":%s,"is_self":%s,"superseded_by":"%s","oldest_unlanded_age_h":%s,"unreadable":%s,"sync_merges":%s,"goal_ids":"%s","framework_files_real":%s,"merge_paths_real":%s,"merge_added_real":%s,"merge_deleted_real":%s,"merge_conflicts_real":%s,"tip_sha":"%s","carry":"%s","carry_owner_goal":"%s","merge_retrack_real":%s}' \
      "$ref" "$agent" "$sid" "$ahead" "$fw_count" "$is_self" "$superseded_by" "$age_h" "$unreadable" "$sync_merges" "$goal_ids" "$fw_real" "$mt_total" "$mt_add" "$mt_del" "$mt_conf" "$tip_full" "$carry_state" "$carry_owner_json" "$mt_retrack"
  else
    tag=""; [ "$is_self" = 1 ] && tag="  (this body — nothing to consume)"
    [ "$sync_merges" -gt 0 ] && tag="$tag  (+$sync_merges content-free sync merge(s) of origin/main — not counted)"
    # A PHANTOM framework payload and a real one rendered IDENTICALLY until
    # occ188 — the number the reader acts on is framework_files, so say so on
    # the same line rather than leaving it to be re-derived (guard-1984: the
    # instrument has to carry the correction, not only the guardrail).
    # "contributes nothing" was the same occ189 overclaim as the merge line
    # below: fw_real=0 means no FRAMEWORK payload, not an empty merge.
    [ "$fw_count" -gt 0 ] && [ "$fw_real" = 0 ] && tag="$tag  [PHANTOM framework payload: all $fw_count file(s) already at HEAD by another route — no framework payload, no pull signal raised]"
    echo "  $ref"
    echo "      agent=$agent sid=$sid  commits_ahead=$ahead  framework_files=$fw_count  oldest_unlanded=${age_h}h  tip=${tip_full:0:12}$tag"
    case "$carry_state" in
      held)
        echo "      CARRIED: held on this exact tip (owner $carry_owner, recorded $carry_at by $carry_by, expires $carry_exp). Left out of the STRANDED thresholds and the dependency-pull signal. Any merge recommendation printed below is the generic one: this tip was held on purpose, so read the reason first."
        echo "      carry reason: $carry_reason";;
      lapsed)
        echo "      ⚠ carry LAPSED: the hold on this tip (owner $carry_owner) expired $carry_exp, so it counts again. Renew it with --carry if you still mean it. Its reason was: $carry_reason";;
      voided)
        echo "      carry VOIDED: held at ${carry_rtip:0:12} (owner $carry_owner), but the ref is at ${tip_full:0:12} now, so the hold no longer applies and this tip counts again. Audit it before carrying it.";;
      unreadable)
        echo "      ⚠ carry ledger UNREADABLE ($carry_reason): treating this tip as NOT held.";;
    esac
    # WHAT work is stranded, not just how much (). Printed for every
    # ref with named goals — deliberately NOT folded into the --check breach
    # banner, which fires only past the depth/age thresholds: the incident ref
    # was 1h old with 2 commits and breached neither, so a breach-only surface
    # would have stayed silent on the exact case this closes.
    [ -n "$goal_ids" ] && echo "      carries work naming: $goal_ids"
    [ "$unreadable" = 1 ] && echo "      ⚠ UNREADABLE — rev-list failed for this ref (bad object / corrupt ref / unfetched sid); ahead-count unknown, NOT counted outstanding"
    # RE-TRACK disclosure (), printed ahead of the branches below so
    # the framework "merge with:" line and the agent-store shape ladder both
    # carry it. Measured on git 2.43.0 (2026-09-28): the merge also
    # writes the ref's copy over the box's live ignored file, silently and
    # rc=0, on a fast-forward and on a true merge (ignored files are expendable
    # to git). mt_total >= 0 separates a failed check from an unreadable
    # merge-tree, which the branches below already disclose.
    if [ -z "$superseded_by" ] && [ "$is_self" = 0 ]; then
      if [ "$mt_retrack" -gt 0 ] 2>/dev/null; then
        echo "      ⚠ RE-TRACK: merging this ref re-adds $mt_retrack path(s) that HEAD does not track and an ignore rule excludes. That undoes the untrack on main, and the merge writes the ref's copy over this box's live ignored file:"
        printf '%s\n' "$mt_retrack_paths" | sed -n '1,20p' | awk -F'\t' '{print "          " $2 "   (ignored by " $1 ")"}'
        echo "      Default disposition = CARRY. To merge anyway (guard-7503): back up each live file above FIRST, run --merge, then \`git rm --cached\` each path, restore the backups, cmp them, commit, and confirm git ls-files lists none of them."
      elif [ "$mt_retrack" = -1 ] && [ "$mt_total" -ge 0 ] 2>/dev/null; then
        echo "      ⚠ RE-TRACK check UNMEASURED (git diff or check-ignore failed): whether merging re-adds an ignored path is unknown."
      fi
    fi
    if [ -n "$superseded_by" ]; then
      echo "      ANCESTOR of ${superseded_by} — its commits are contained there; review the tip instead"
      echo "      once the tip is merged+pushed, retire this ref: bash core/scripts/worker-ref-consume.sh --retire $ref"
    elif [ "$fw_count" -gt 0 ] && [ "$is_self" = 0 ]; then
      printf '%s\n' "$fw" | sed 's/^/        /'
      [ "$fw_more" -gt 0 ] && echo "        ... and $fw_more more (display capped at 50; framework_files above is the FULL count)"
      if [ "$fw_real" = 0 ]; then
        # Recommending a merge whose content is already at HEAD is precisely
        # the redundant no-op merge step (0) of  exists to prevent.
        # The file list above still prints — those ARE the paths this ref's
        # commits touched, which is worth seeing — but the ACTION must follow
        # the content test, not the touch list (occ188).
        # THREE MESSAGES, NOT ONE (occ189): fw_real=0 licenses only the
        # FRAMEWORK claim. Whether the merge is a no-op is a WIDER claim that
        # needs mt_total, or the reader is told to discard a live agent-store
        # delta on the strength of a framework-only reading (guard-5122: a
        # proposed remedy carries the evidentiary standing of its diagnosis).
        # The no-op claim is the STRONGEST claim in this file, so it carries the
        # conflict conjunct even though mt_total=0 nearly implies mt_conf=0 (an
        # equal tree cannot hold markers). "Nearly" is the whole point: mt_conf
        # is also forced to 1 by a non-zero merge-tree rc whose CONFLICT line
        # this parse missed, and that is precisely the state in which "genuine
        # no-op" must not be asserted (occ192).
        if [ "$mt_total" = 0 ] && [ "$mt_conf" = 0 ]; then
          echo "      do NOT merge: every framework path above is already at HEAD (landed by another route), and the WHOLE-ref merge-tree equals HEAD's tree — merging yields a genuine no-op merge commit. Disposition = CARRY; retirability is decided by the live in_flight_bodies row + ancestry, never by this reading (guard-3660)."
        elif [ "$mt_total" -gt 0 ] 2>/dev/null; then
          echo "      no FRAMEWORK payload: all $fw_count framework path(s) above are already at HEAD, so no pull signal is raised (that gate is framework-only). This is NOT a no-op merge — merging would still change $mt_total path(s), which is agent-store content. Decide on THAT content, not on the framework count."
        else
          # UNREACHABLE RESIDUAL, kept only so the numeric branch is total.
          # fw_real=0 here implies the merge-tree block ran, and that block
          # always leaves mt_total a non-negative integer — so mt_total=-1 and
          # fw_real=0 cannot hold together (occ190). The UNMEASURED disclosure
          # a reader needs lives on the merge branch below, which is where an
          # unreadable merge-tree actually lands.
          echo "      no FRAMEWORK payload: all $fw_count framework path(s) above are already at HEAD, so no pull signal is raised (that gate is framework-only). Whether merging is a no-op overall is UNMEASURED here (merge-tree unreadable) — do not read this line as either."
        fi
      else
        # THE NON-FRAMEWORK HALF OF A FRAMEWORK-BEARING MERGE (). This branch printed the
        # framework paths and a ready-to-paste --merge line and nothing about what else that merge
        # rewrites: the shape ladder below is gated on fw_count=0, so it spoke exactly when the
        # framework payload gave no reason to merge and was silent exactly when it did. Measured on
        # a worker ref: framework_files=5 and a bare merge line, while the whole-ref merge-tree
        # changed 7 paths — the 5, an experience archive (+-382 lines) and one record of another
        # agent's goal store (guard-6539's full-record overwrite, none of it named).
        # mt_total is the whole merge-tree read and fw_real its framework slice, so mt_total >
        # fw_real is the exact condition for a non-framework half. The rows are a --no-renames
        # numstat of the SAME merge-tree result (a rename would fold two paths into one row),
        # filtered by FW_PATH_RE complemented. The arms are the agent-store-only ladder's, in this
        # branch's words (occ189: a message that is true on one branch is not true on the other),
        # and the by-record audit is the same merge_audit_paths call. Printed BEFORE the merge line:
        # the warning belongs ahead of the command it warns about.
        if [ "$mt_total" -gt "$fw_real" ] 2>/dev/null; then
          _nf_rows="$(git -C "$REPO" diff --numstat --no-renames HEAD "$_mt" 2>/dev/null \
                      | FW_RE="$FW_PATH_RE" awk -F'\t' 'NF >= 3 && $3 !~ ENVIRON["FW_RE"]')"
          _nf_n="$(printf '%s' "$_nf_rows" | grep -c . || true)"
          case "$_nf_n" in ''|*[!0-9]*) _nf_n=0;; esac
          if [ "$_nf_n" -gt 0 ]; then
            echo "      the same merge ALSO changes $_nf_n path(s) outside the framework prefixes — content that framework_files does not count (guard-6539):"
            printf '%s\n' "$_nf_rows" | awk -F'\t' 'NR <= 50 { s = ($1 == "-") ? "binary" : "+" $1 " / -" $2; print "          " $3 "   (" s ")" }'
            [ "$_nf_n" -gt 50 ] && echo "          ... and $((_nf_n - 50)) more (display capped at 50)"
            _nf_ns="$(printf '%s\n' "$_nf_rows" | awk -F'\t' '$1 ~ /^[0-9]+$/ && $2 ~ /^[0-9]+$/ {a+=$1; d+=$2} END {printf "%d %d", a+0, d+0}')"
            case "$_nf_ns" in
              [0-9]*' '[0-9]*) _nf_add="${_nf_ns% *}"; _nf_del="${_nf_ns#* }" ;;
              *) _nf_add=-1; _nf_del=-1 ;;
            esac
            # One-record-per-line stores that LOSE lines: the class the CARRY line below is about.
            _nf_ledger="$(printf '%s\n' "$_nf_rows" | awk -F'\t' '$2 ~ /^[0-9]+$/ && $2 > 0 && $3 ~ /\.jsonl$/' | grep -c . || true)"
            case "$_nf_ledger" in ''|*[!0-9]*) _nf_ledger=0;; esac
            _nf_audited=0
            if [ "$mt_conf" -gt 0 ] 2>/dev/null; then
              # Withheld, not supplemented (occ192): a conflicted tree has markers in it, so a
              # count taken over it is not the post-merge line count.
              echo "      shape verdict WITHHELD for those paths: this merge also conflicts (the CONFLICT note below), so a +/- count over them is taken over a tree with conflict markers in it."
            elif [ "$_nf_del" -gt 0 ] 2>/dev/null && [ "$_nf_add" = 0 ]; then
              echo "      ⚠ DELETION-ONLY on those paths: the merge REMOVES $_nf_del line(s) from them and adds none there. A carrier is a SNAPSHOT of a moving append-only store, so this is the carrier being STALE, not content to recover."
            elif [ "$_nf_del" -gt 0 ] 2>/dev/null; then
              echo "      ⚠ MIXED on those paths: +$_nf_add / -$_nf_del. On a one-record-per-line store a paired count is a full-record OVERWRITE, not an append (guard-6539). Diff the paths above before merging."
              merge_audit_paths "$tip_full" "$_mt"
              _nf_audited=1
            elif [ "$_nf_add" -gt 0 ] 2>/dev/null && [ "$_nf_del" = 0 ]; then
              # -gt 0, not -ge 0 (): +0 / -0 over real paths is the all-binary state.
              if [ "$mt_retrack" = 0 ]; then
                echo "      those paths are append-only (+$_nf_add / -$_nf_del): safe shape. Merge only if the content is wanted; the ref's Body may still be pushing."
              else
                echo "      those paths are append-only by line count (+$_nf_add / -$_nf_del), but the shape verdict is WITHHELD because of the RE-TRACK line above."
              fi
            else
              echo "      line-direction UNMEASURED on those paths (numstat unparsed, or every one is binary) — do NOT read this as append-only. Diff the paths above before merging."
            fi
            if [ "$mt_conf" = 0 ] && [ "$_nf_ledger" -gt 0 ]; then
              # The audit tail is printed only where an audit ran: a DELETION-ONLY ref is not audited
              # (as on the agent-store-only branch), so "every audit line above" would name nothing.
              _nf_tail=""
              [ "$_nf_audited" = 1 ] && _nf_tail=" --merge only when every audit line above reads CLEARS."
              echo "      Default disposition = CARRY the framework hunks above, NOT a whole-ref --merge: the merge would rewrite $_nf_ledger one-record-per-line store(s) (*.jsonl) from this ref's snapshot of them.${_nf_tail} A carry is not a checkout of the ref's file over HEAD's (guard-6624)."
            fi
          else
            # mt_total said there is more than the framework slice and the rows found none of it:
            # silence here would read as "nothing else changes", the wrong direction to fail.
            echo "      the merge-tree read counts $((mt_total - fw_real)) changed path(s) beyond the framework prefixes, but the numstat read returned none of them (git diff failed, or a path is quoted): UNMEASURED — diff the merge by hand before running --merge (guard-6539)."
          fi
        fi
        echo "      merge with: bash core/scripts/worker-ref-consume.sh --merge $ref"
        # Same disclosure on the FRAMEWORK branch (occ192). An operator handed
        # a ready-to-paste --merge command is owed the fact that it will stop
        # mid-merge; the recommendation itself stands (the payload is real).
        if [ "$mt_conf" -gt 0 ] 2>/dev/null; then
          echo "        ⚠ CONFLICT: that merge does NOT apply cleanly — $mt_conf conflicted path(s):"
          printf '%s\n' "$mt_conf_paths" | sed -n '1,20p' | sed 's/^/            /'
          echo "        Budget the resolution before starting; --merge will stop and leave the tree mid-merge."
        fi
        # TWO CONDITIONS REACH THIS LINE and until occ190 they printed the
        # SAME sentence: (a) the content test RAN and found real framework
        # payload, and (b) the content test could NOT run, so fw_real stayed
        # at the three-dot touch count and the payload is ASSUMED. An operator
        # cannot act differently on readings it cannot tell apart
        # (guard-2586: a fallback path and a failure path must never emit the
        # same message; guard-4719: compute the cause or the message lies on
        # every other path). mt_total=-1 with fw_count>0 IS the "did not
        # measure" signal — nothing else sets it.
        [ "$mt_total" = -1 ] && echo "        (FAIL-OPEN, not a measurement: merge-tree was unreadable, so the phantom content test never ran — those $fw_count path(s) are ASSUMED outstanding from the three-dot touch list. Under-signalling is the worse error, so the recommendation stands; re-run --check once merge-tree resolves before citing this as a measured payload.)"
      fi
    elif [ "$ahead" -gt 0 ] && [ "$is_self" = 0 ]; then
      # AGENT-STORE-ONLY REF (occ191). fw_count=0 with commits outstanding used
      # to print NOTHING here, so the whole report for such a ref was two
      # numbers whose safe-looking half (framework_files=0) is the one readers
      # generalise into "harmless churn" — the exact trap guard-6539 names.
      if [ "$mt_total" = 0 ] && [ "$mt_conf" = 0 ]; then
        echo "      no outstanding content: the whole-ref merge-tree equals HEAD's tree, so merging yields a genuine no-op merge commit despite commits_ahead=$ahead (already landed by another route). Disposition = CARRY; retirability is decided by the live in_flight_bodies row + ancestry, never by this reading (guard-3660)."
      elif [ "$mt_total" -gt 0 ] 2>/dev/null; then
        git -C "$REPO" diff --name-only HEAD "$_mt" 2>/dev/null | head -50 | sed 's/^/        /'
        echo "      no FRAMEWORK payload (framework_files=0 means 'nothing under core/ or .claude/', NOT 'safe to merge' — guard-6539). Merging would change $mt_total path(s) of AGENT-STORE content: +$mt_add / -$mt_del lines."
        if [ "$mt_conf" -gt 0 ] 2>/dev/null; then
          # THE SHAPE LADDER IS SUPPRESSED, NOT SUPPLEMENTED (occ192). Its three
          # arms all describe a CLEAN merge result, and none of them is true of
          # a conflicted one: new-mode merge-tree writes a tree with conflict
          # markers embedded, so the +/- counts above are taken over content
          # that can never be committed as-is. Printing "safe shape" beside a
          # conflict is the exact failure this block exists to remove.
          echo "      ⚠ CONFLICT: merging this ref does NOT apply cleanly — git merge-tree reports $mt_conf conflicted path(s):"
          printf '%s\n' "$mt_conf_paths" | sed -n '1,20p' | sed 's/^/          /'
          echo "      The +$mt_add / -$mt_del above is measured over the CONFLICTED tree (conflict markers included), so it is NOT the post-merge line count and the shape verdict is withheld. Resolve by hand or carry; --merge will stop mid-merge."
        elif [ "$mt_del" -gt 0 ] 2>/dev/null && [ "$mt_add" = 0 ]; then
          echo "      ⚠ DELETION-ONLY: this merge REMOVES $mt_del line(s) and adds none. A carrier is a SNAPSHOT of a moving append-only store, so this is the carrier being STALE, not content to recover. Default disposition = CARRY, do NOT merge; if you merge anyway, name the records being dropped first."
        elif [ "$mt_del" -gt 0 ] 2>/dev/null; then
          echo "      ⚠ MIXED: +$mt_add / -$mt_del. On a one-record-per-line store a paired count is a full-record OVERWRITE, not an append (guard-6539). Diff the paths above before merging."
          # The verdict belongs beside the flag: the paired count cannot say WHAT was
          # overwritten, and the answer used to be rebuilt by hand on every occurrence.
          merge_audit_paths "$tip_full" "$_mt"
        elif [ "$mt_add" -gt 0 ] 2>/dev/null && [ "$mt_del" = 0 ]; then
          # -gt 0, NOT -ge 0 (occ192 residue, ): a genuine append needs
          # at least one added line. The all-binary / pure-rename case sums to
          # +0 / -0 — numstat emits `-\t-` and the awk filter at :585 drops every
          # row — with mt_total>0, and that is UNMEASURED, not append-only. `-ge 0`
          # matched mt_add=0 and stamped it "safe shape"; `-gt 0` sends the 0/0
          # state to the else below, where its own comment already says it belongs.
          # "safe" also needs the RE-TRACK check to have MEASURED zero
          # (): a line count cannot see an untrack being undone.
          if [ "$mt_retrack" = 0 ]; then
            echo "      append-only (+$mt_add / -$mt_del): safe shape. Merge only if the content is wanted; the ref's Body may still be pushing."
          else
            echo "      append-only by line count (+$mt_add / -$mt_del), but the shape verdict is WITHHELD because of the RE-TRACK line above."
          fi
        else
          # THREE STATES REACHED THIS `else` AND IT ASSERTED SAFETY FOR ALL THREE
          # (occ192). It fires whenever mt_del is not >0 — which is 0 (genuine
          # append-only) but ALSO -1, the "numstat never parsed" value, printed
          # as the nonsense "+-1 / -0" beside the word "safe"; and the
          # all-binary case, where `git diff --numstat` emits `-\t-\tpath` and
          # the awk filter drops every row, summing a real binary overwrite to
          # "+0 / -0". The literal `-0` in the old string could not contradict
          # itself no matter what mt_del held. Same rule the mt_total branch
          # above already applies (guard-2586: a fallback path and a failure
          # path must never emit the same message) — carried one level down to
          # the parse that has its own failure mode.
          echo "      line-direction UNMEASURED (numstat unparsed, or every changed path is binary) despite $mt_total changed path(s) — do NOT read this as append-only. Diff the paths above before merging."
        fi
      else
        echo "      merge impact UNMEASURED (merge-tree unreadable) despite commits_ahead=$ahead. Do NOT read framework_files=0 as 'safe to merge' (guard-6539) — re-run --check once merge-tree resolves, or diff by hand from the merge-base."
      fi
    fi
  fi
done

if [ "$AS_JSON" = 1 ]; then
  printf '],"ref_count":%s,"outstanding":%s,"unreadable":%s,"carried":%s,"pull_tip_count":%s,"pull_first_ref":"%s"}\n' \
    "$n_refs" "$n_outstanding" "$n_unreadable" "$n_carried" "$pull_tip_count" "$pull_first_ref"
else
  if [ "$n_refs" -eq 0 ]; then
    # Deliberately NOT phrased as "all clear". Zero refs and a broken fetch look
    # identical from here, and the fetch above is the only thing separating them.
    log "0 worker carrier refs present. Either no worker Body has pushed one, or none exists yet — this is a normal state, not a verified-empty one."
  else
    wr_unread=""; [ "$n_unreadable" -gt 0 ] && wr_unread=" ⚠ $n_unreadable UNREADABLE ref(s) excluded from that count — see per-ref lines."
    wr_carried=""; [ "$n_carried" -gt 0 ] && wr_carried=" $n_carried of them CARRIED (held on their exact tip: left out of the STRANDED thresholds and the pull signal)."
    log "$n_refs carrier ref(s), $n_outstanding outstanding TIP(s) with commits this branch lacks (ancestor refs are contained in their tips and not counted).$wr_carried$wr_unread"
  fi
fi

if [ "$DO_CHECK" = 1 ] && [ ${#CHECK_BREACHES[@]} -gt 0 ]; then
  # Advisory banner, exit 0 regardless: a finding is not a failure of the report.
  # The ACTING lane is the recurring consume/disposition goal (), which
  # runs this. No close runs it ().
  echo ""
  log "⚠ STRANDED WORKER WORK past thresholds (depth>$MAX_DEPTH or oldest>${MAX_AGE_H}h):"
  for b in "${CHECK_BREACHES[@]}"; do
    log "  ⚠ $b"
  done
  log "Disposition per ref: --merge (then push main, then --retire), carry specific hunks, or discard with a receipt."
  log "To HOLD an unchanged tip on purpose instead: --carry <ref> --tip <sha> --owner-goal <g-id> --reason \"<why>\" (it voids itself the moment the tip moves)."
fi

# --- DEPENDENCY-PULL PRODUCER, reducer lane () --------------------
# Belt-and-braces companion to the worker lane in iteration-push.sh. The worker
# stamps when it PUSHES; this stamps when the reducer SEES an outstanding tip
# carrying framework content — which covers the case the worker lane cannot: a
# body that pushed while running old code, or one that died before its own
# producer ran. Both lanes call the same self-gating script, so a double-fire
# costs one SKIP-live and nothing else.
#
# --check ONLY. A bare read (`--json`, or the plain report) must stay
# side-effect-free, or every diagnostic probe of this instrument would perturb
# the ranking it is being used to diagnose.
#
# STRICTLY ADVISORY: rc swallowed, so a stamp that fails never fails the report.
if [ "$DO_CHECK" = 1 ] && [ "$pull_tip_count" -gt 0 ]; then
  # --- PRODUCER GATE ( outcome 2; guard-5797, guard-5953) ---------
  # Everything above this point is a BOX-LOCAL git measurement. Everything below
  # writes it into a SHARED world-store field that other machines consume and
  # cannot audit. That asymmetry is the whole reason this gate exists.
  #
  # BOTH refusals FAIL CLOSED, and the direction is not arbitrary: the producer
  # is idempotent-skip-while-live (rb-662), so a phantom signal does not merely
  # add a false boost — it BLOCKS the real one until it ages out. A missed stamp
  # costs a delayed pull; a false stamp costs a SUPPRESSED true signal plus a
  # wrong ranking. Measured 2026-09-04: a fixture signal suppressed the real one
  # from 3 genuine outstanding tips carrying 16 framework files.
  pull_bound_repo="$(cd "${PROJECT_ROOT:-$SCRIPT_DIR/../..}" 2>/dev/null && pwd -P || echo '')"
  pull_this_repo="$(cd "$REPO" 2>/dev/null && pwd -P || echo '')"
  pull_head_sha="$(git -C "$REPO" rev-parse --short HEAD 2>/dev/null || echo unknown)"
  pull_origin_sha="$(git -C "$REPO" rev-parse --short refs/remotes/origin/main 2>/dev/null || echo unknown)"
  pull_skip=""

  # (1) FOREIGN REPO. --repo points somewhere that is not this agent's own tree,
  # so the refs measured have no relationship to the world store about to be
  # stamped. This is the pytest-fixture channel: the tmp repo isolates GIT and
  # nothing isolates the world store, so `--repo <tmp_path>` wrote a real
  # pull_signal naming a ref (refs/workers/alpha/sid-bbbb) that exists nowhere
  # (guard-5953). Gating on repo identity closes it for EVERY caller present and
  # future, which an opt-in test seam would not — a new test that forgets the
  # seam leaks again, and nothing would fail.
  if [ -z "$pull_this_repo" ] || [ "$pull_this_repo" != "$pull_bound_repo" ]; then
    pull_skip="SKIP-foreign-repo (--repo resolves to '${pull_this_repo:-<unresolvable>}', not the bound agent repo '$pull_bound_repo'; refusing to stamp a shared field from a foreign tree)"
  # (2) BEHIND BASE. ahead-ness here is computed against the LOCAL branch and
  # this path deliberately does not fetch origin/main, so a local
  # branch behind origin MANUFACTURES outstanding tips out of already-landed
  # commits (guard-5797). Uses the last-known origin ref already in the ref
  # store — no new fetch, per the outcome's own constraint. An unresolvable
  # origin/main means the base cannot be established at all, which fails closed
  # for the same reason: an unauditable number must not reach a shared field.
  elif [ "$pull_origin_sha" = "unknown" ]; then
    pull_skip="SKIP-unreadable-base (refs/remotes/origin/main does not resolve; cannot establish the base this count was measured against)"
  else
    pull_behind="$(git -C "$REPO" rev-list --count "HEAD..refs/remotes/origin/main" 2>/dev/null || echo '')"
    if [ -z "$pull_behind" ]; then
      pull_skip="SKIP-unreadable-base (git could not count HEAD..origin/main — NOT the same as 'not behind')"
    elif [ "$pull_behind" -gt 0 ]; then
      pull_skip="SKIP-behind-base (local is $pull_behind commit(s) behind origin/main at $pull_origin_sha; already-landed commits would read as outstanding)"
    fi
  fi

  if [ -n "$pull_skip" ]; then
    # Logged, never silent: a producer that declines invisibly is indistinguishable
    # from one that is broken (the F-002 shape this script already fixed on itself).
    log "pull: $pull_skip"
  else
    extra=""
    [ "$pull_tip_count" -gt 1 ] && extra=" (+$((pull_tip_count-1)) more tip(s))"
    log "pull: $(bash "$SCRIPT_DIR/pull-signal-set.sh" \
        --reason "outstanding carrier $pull_first_ref, $pull_fw_total framework file(s)$extra" \
        --base "head=$pull_head_sha origin=$pull_origin_sha" 2>&1 | head -1)"
  fi
fi
exit 0
