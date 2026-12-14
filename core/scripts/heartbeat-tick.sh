#!/usr/bin/env bash
# IRREDUCIBLY LOCAL -- per-Bash-call latency budget / hook / session-state critical path. Keep local: never add MCP or remote-service indirection here (a localhost daemon hop, where already present, is the maximum).
# Heartbeat tick: local file mtime + cross-agent team-state write + lease renewal.
#
# Both heartbeats advance together — single source of truth for "this agent is
# alive at NOW." Callers: once per aspirations-loop iteration from Phase -0.5;
# once from /start autonomous seed; every 60s from interruptible-sleep.sh during
# long B7 waits; on every diary write via execution-diary.py (rate-limited,
# ); and — since  — before every Bash tool call from the
# PreToolUse hook bash-agent-inject.py (detached, rate-limited to one per
# _shared_tick.SHARED_HEARTBEAT_INTERVAL_S). The hook caller is what makes a
# runner's freshness independent of its ITERATION LENGTH: a served 27B whose
# precheck alone outlasted OWNERSHIP_STALE_SECONDS read as a crashed reducer and
# its worker Body parked (coach, 2026-08-28). A non-reducer Body passes
# `--body-only` (below) so it refreshes its own carrier and nothing agent-wide.
# A worker that ticks without it stops at the worker gate ().
# Since  the PostToolUse hook presence-tick.py also ticks a non-reducer
# Body `--body-only` after EVERY tool call, on the same per-SID stamp, so a
# stretch with no Bash call no longer ages the carrier (never the full tick).
#
# Liveness model: pure mtime. heartbeat-stale.sh compares file age against
# runner_heartbeat.stale_minutes and returns fresh/stale. No writer-identity
# check — the tick cadence above is the liveness contract.
#
# Why a script and not inline in aspirations/SKILL.md:
# SKILL.md pseudocode is loaded into LLM context at prime/boot — changes don't
# take effect for currently-running loops until autocompact reloads or
# /start --recover. Scripts re-exec on every call, so the LATEST version on
# disk is always the one that runs. See rb-399.
#
# Cross-agent writes (team-state.yaml agent_status.<self>.*):
#   - last_active (ISO timestamp) — partner liveness signal
#   - live_phase (diary-tail derived) — informational, see live-phase-emit.sh
#   - Read by partner agents via team-state-read.sh; used by /prime, status
#     displays, fresh-eyes-review, and anything that infers partner liveness
#     or current activity.
#   - Fail-open via `|| true` — a team-state write failure (lock contention,
#     disk full) must NEVER block the iteration. The local heartbeat touch is
#     unconditional; if THAT fails the filesystem is broken.
#
# stderr is NOT suppressed (no 2>/dev/null) — see rb-400. Real errors must
# surface to the LLM-readable log so silent failures can't hide.

set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"

# --- Empty-AGENT_DIR gate ---------------------------------------------------
# Refuse to tick when the agent env var was not injected — _paths.sh fail-opens
# AGENT_DIR to empty string in that case (the loud-failure-on-next-FS-op
# design from plan v1 step 0.1). Without this gate, `touch "$AGENT_DIR/...`
# expands to `touch "/session/runner-heartbeat"` which fails with rc=1; set
# -e then kills the script before team-state-update.sh and live-phase-emit.sh
# run — both local + cross-agent heartbeats go stale silently.
#
# Root cause class: intermittent bash-agent-inject hook misses
# (no_active_agent_binding telemetry confirms the class). Until the upstream
# hook timing is fixed, this gate at least prevents the silent-skip downstream.
#
# Exit 2 (not 1) — matches the state-gate convention below: "refused, but
# not a hard failure." Aspirations Phase -0.5 calls heartbeat-tick.sh
# unconditionally and does not check rc; exit 2 keeps the loop alive.
# stderr surfaces the diagnostic so the LLM-readable log captures the miss.
if [ -z "${AGENT_DIR:-}" ] || [ -z "${MIND_AGENT:-}" ]; then
    echo "heartbeat-tick: REFUSED — MIND_AGENT empty (AGENT_DIR=\"${AGENT_DIR:-}\"). bash-agent-inject hook likely did not fire for this Bash call. Heartbeat skipped (no /session write, no team-state update, no live-phase emit)." >&2
    exit 2
fi

# ── Per-BODY heartbeat () ──────────────────────────────────────────
# DELIBERATELY ABOVE THE STATE GATE. This block used to sit below it, which
# meant it never ran on the one box where it matters most (): a
# cross-box worker Body is IDLE *by design* — the worker never flips
# agent-state — so the state gate's `exit 2` fired first and the per-SID
# liveness signal was never written on exactly the box exposed to a claim pop.
# Textbook guard-1479: a write placed below an early short-circuit passes
# syntax, unit tests and CI, and still never executes in production.
#
# Hoisting is safe because this is NOT the signal the state gate protects.
# The gate exists to stop the agent-WIDE `runner-heartbeat` going fresh while
# agent-state=IDLE (the alpha-2026-05-13 `heartbeat_without_running` desync,
# guard-543) — that touch stays BELOW the gate, unchanged. This file is
# per-SID and its only reader
# (mind_api/src/endpoints/aspirations_write.py::_holder_session_is_live_runner)
# consults it to answer "is THIS Body alive", never "is the agent RUNNING".
# On an IDLE worker box that answer is legitimately yes, so writing it here
# creates no desync — it removes a false negative.
#
# WHY HERE and not in the loop's SKILL.md or the claim path (rb-4589): a
# liveness heartbeat must be supervisor-emitted and UNCONDITIONAL, never
# piggybacked on a discretionary step. Sitting below a state gate made it
# conditional on a state the worker never enters, which is the same defect
# rb-4589 names, reached from the other side. This script IS that supervisor
# path — one tick per iteration from Phase -0.5, one from /start, and one every
# 60s from interruptible-sleep.sh during long waits — so a Body that is alive
# but idle still reports fresh, which is the case `body_state` in
# body-manifest.yaml cannot cover (a crashed worker never clears it, so state
# alone would convert a transient crash into a permanent wedge — rb-4081, the
# stale-status class).
#
# The agent-WIDE touch below is a different signal: `running-session-id` names
# only the REDUCER, so under the Mind/Body split a non-reducer worker has no
# per-session liveness signal at all, and the claim CAS in
# aspirations_write.py::_holder_session_is_live_runner read every live worker as
# a "dormant/previous session" and permitted takeover of its claim.
#
# Deliberately written for EVERY Body including the reducer: a per-SID signal
# with a uniform writer has no branch to get wrong. The reader only consults it
# for a non-reducer holder, so the reducer's copy is simply unused.
#
# Guarded on the session dir ALREADY EXISTING — never `mkdir -p`. /start owns
# session-dir creation (session-binding-write.py); creating one here would
# invent a dir for an unbound SID, which .claude/rules/path-resolution.md L1
# refuses. Absent dir -> no write -> reader sees no file -> permits the claim,
# which is the fail-open direction. `|| true` for the same reason the
# team-state write below has it: a body-heartbeat failure must never block an
# iteration. Contrast the agent-wide touch below, which is unconditional once
# the state gate passes.
# Rooted at $AGENT_DIR — the SAME base the agent-wide touch below uses — so the
# two heartbeats can never resolve to different agent dirs. Deliberately NOT
# agent_session_dir(), which re-derives from PROJECT_ROOT and would ignore the
# sanctioned _AGENT_DIR_OVERRIDE test seam that $AGENT_DIR honors. The
# `sessions` segment still comes from the SESSIONS_DIRNAME constant, never a
# literal (CLAUDE.md "Agent-dir Resolution": literal copies are invisible to
# the audit greps).
# ── The SYNCABLE twin ( outcome 2) ─────────────────────────────────
# The `sessions/<SID>/body-heartbeat` touch above is the SAME-BOX signal and is
# correct as-is. It can never serve the CROSS-BOX reader, for two independent
# reasons, either of which alone is fatal:
#
#   1. `sessions` (PLURAL) is a member of owncloud_sync._EXCLUDE_DIRS — it is
#      walk-pruned (owncloud_sync.py:1207) and any path carrying a pruned
#      segment is rejected (:240). Nothing under it EVER reaches the store, so
#      a store-routed read of it returns nothing on every call, forever — a
#      PERMANENT false "holder is dead", which would make the sweep MORE likely
#      to pop a live claim: the exact inverse of this goal.
#   2. Object mtime does not survive the sync, and that file is pure-mtime.
#
# So the carrier is COPIED to `session/` (SINGULAR, syncable) — the same move,
# for the same reason, that the staged-Body-WM transport already makes
# (session-manifest.yaml:532-535 states the constraint verbatim).
#
# CONTENT, not mtime — and the content carries the WRITER IDENTITY. guard-358:
# "mtime alone cannot distinguish designated writer is alive from wrong writer
# is touching", and it requires a THREE-state probe (fresh-correct / fresh-wrong
# / stale) rather than two. That matters here specifically because the sweep is
# deciding about ONE named `claimed_by_sid`: a carrier written by a DIFFERENT
# body must not be allowed to vouch for it. The filename alone cannot carry that
# — anything can write any filename — so `sid` is in the body.
#
# This does NOT re-introduce the writer-identity scheme removed 2026-04-21 (see
# the runner-heartbeat comment below). That removal was correct for the
# AGENT-WIDE signal, which is single-writer per box and read by mtime. This is a
# different signal in a SHARED namespace where mtime does not survive at all.
#
# `.json` is load-bearing twice over. Registering the glob in session-manifest
# is what makes it sync_tier continuity — but an UNREGISTERED basename falls to
# _session_file_machine_local's fail-safe extension heuristic
# (owncloud_sync.py:314-316), and an EXTENSIONLESS name is not in
# _SESSION_DATA_EXTS, so `body-heartbeat-<SID>` would classify machine_local and
# silently never leave the box. That is precisely the measured `.hash` incident
# in session-manifest.yaml:537-543. Registered AND synced-extension, so neither
# mechanism alone has to hold.
#
# Written under the SAME bound-session guard as the touch above: no bound
# session dir -> no carrier -> reader sees nothing -> falls through to today's
# 120m behavior, which is the fail-open direction.
if [ -n "${MIND_SID:-}" ]; then
    _HB_BODY_DIR="$AGENT_DIR/$SESSIONS_DIRNAME/$MIND_SID"
    # A CLOSED Body writes neither heartbeat (2026-10-07). It runs no more work
    # units, but its session can stay open, and every caller of this tick (both
    # tool-call hooks, the diary path) would keep its carrier fresh for as long
    # as it does. Fresh is what every carrier reader trusts first: the stall
    # probe calls it alive before reading body_state, live-Body counts and
    # reducer promotion act on that, and the worker-ref retire gate carries the
    # ref (body_row_reaper keeps a fresh `closed` carrier). Writing nothing lets
    # `ts` age like any ended Body's. The close itself mirrors the closed state
    # into the carrier (body-manifest _mirror_state_to_carrier), so the stale
    # carrier reads stale-no-claim and never alerts. This grep is the
    # stop-hook's, pinned to body-manifest CLOSED_STATES by
    # test_body_heartbeat_writer.py. An unreadable manifest ticks as before.
    if [ -f "$_HB_BODY_DIR/body-manifest.yaml" ] \
        && grep -Eq "^body_state: '?(closed-pending-merge|merged|closed-stale|closed-graceful)'?[[:space:]]*$" \
            "$_HB_BODY_DIR/body-manifest.yaml"; then
        echo "[heartbeat-tick] no liveness written: this Body is closed ($_HB_BODY_DIR/body-manifest.yaml) and runs no more work units" >&2
    elif [ -d "$_HB_BODY_DIR" ]; then
        touch "$_HB_BODY_DIR/body-heartbeat" || true
        # Atomic: write-then-rename, so a concurrent reader never sees a
        # half-written object and decode-fails into a false "holder is dead".
        #
        # BARE `|| true`, NEVER `2>/dev/null` (rb-400, and the header of THIS
        # file at L31-32 states the same invariant). `|| true` alone gives
        # fail-open; adding `2>/dev/null` additionally SUPPRESSES the
        # diagnostic, which is the rb-391 silent-boundary pattern. That
        # combination is especially bad here: on Windows `mv -f` over a file
        # another process holds open can fail persistently, and a silenced
        # failure would leave a permanently-stale carrier with no signal —
        # the sweep would then fall back to the flat grace forever while
        # looking healthy, which is the exact class this carrier exists to
        # close. (Caught by fresh-eyes-code on this goal's own diff: the
        # suppression was added three lines below the comment block warning
        # against it.)
        _HB_CARRIER="$AGENT_DIR/session/body-heartbeat-$MIND_SID.json"
        # : carry this Body's CURRENT body_state alongside the
        # timestamp. The peer-side stall probe (worker_stall.classify_body)
        # could not tell a Body that CLOSED from one that DIED between units --
        # both go stale holding no claim -- so it called both benign and a
        # worker that text-died after releasing unit N and before claiming N+1
        # was invisible. The structured state that distinguishes them already
        # exists and is already populated, but body-manifest.yaml lives under
        # `sessions/`, which is in owncloud_sync._EXCLUDE_DIRS (walk-pruned,
        # never pushed), so a peer STRUCTURALLY cannot read it. This carrier is
        # published (the  exemption), so mirroring the field here is
        # what makes it reachable at all.
        #
        # Read with a file test rather than `2>/dev/null` -- L31-32 of this file
        # and rb-400 forbid suppressing the diagnostic, and a manifest that
        # fails to parse should still print why. An empty value is the fail-open
        # direction: the reader renders it `stale_state_unknown`, which never
        # alerts, so a Body whose manifest is unreadable can never be reported
        # as a stall on the strength of that failure alone.
        _HB_STATE=""
        if [ -f "$_HB_BODY_DIR/body-manifest.yaml" ]; then
            _HB_STATE="$(sed -n 's/^body_state:[[:space:]]*//p' \
                "$_HB_BODY_DIR/body-manifest.yaml" | head -1 | tr -d '"'\'' \t\r')"
        fi
        # : publish MACHINE_ID alongside host. `.env.local` is gitignored,
        # so a cloned container carrying a stale MACHINE_ID is drift that NO
        # promote, pull or preflight can ever reconcile (measured 2026-08-23:
        # two boxes both answered to the same hostname). The carrier is the only
        # fleet-readable, self-populating BOX enumeration -- body-manifest.yaml
        # lives under `sessions/`, which owncloud_sync walk-prunes, and
        # fleet-manifest.yaml is hand-maintained and listed NEITHER of the two
        # boxes -- so this is the one place a peer can compare the two boxes at
        # all (guard-2418: a cross-box condition must not read a machine_local
        # file; .env.local is exactly that).
        #
        # EMPTY IS THE SAFE DIRECTION, same as $_HB_STATE above. `_runtime.sh
        # rt_spawn` unsets MACHINE_ID in the spawn subshell, so some paths
        # legitimately publish "". The consumer alerts only when two DISTINCT
        # hosts publish the SAME NON-EMPTY value, so an empty field is skipped
        # rather than mistaken for a collision. Deliberately NOT resolved via
        # _session_telemetry._machine_id(): this file is IRREDUCIBLY LOCAL (see
        # the header) and a python spawn per tick would tax the hot path to
        # recover a value that, when absent, cannot indicate the fault anyway --
        # a cloned .env.local is set BY DEFINITION on every path that loads it.
        #
        # Per-process tmp name (). A fixed `<carrier>.tmp` was shared by
        # every writer, so a second tick's `>` could empty the first tick's pending
        # tmp and the first mv then published an empty carrier. BASHPID, since a
        # subshell inherits $$. On failure remove only our own tmp (guard-2474). A
        # SIGKILL between write and rename can still orphan one (rb-9000): it is
        # gitignored and never synced, as the manifest glob is body-heartbeat-*.json.
        #  U23: publish the newest origin/main commit THIS checkout
        # contains (`git merge-base HEAD origin/main`) as `main_base`. The
        # per-Body lane of store-cutover-check.py reads it to ask whether every
        # live Body carries a seam commit, which its agent-keyed proofs cannot
        # answer: one agent runs a Body on many boxes, and each proof speaks
        # for the box that committed last (rb-8276, attested per AGENT not per
        # BOX). A worker's HEAD is usually an unpushed local merge that no other
        # box can resolve; its newest origin/main ancestor is a pushed commit
        # every box can fetch.
        #
        # WHAT IT MEASURES (rb-8118): this checkout's commits at THIS tick. Not
        # the daemon's loaded code, not uncommitted edits. The tick runs before
        # the cycle's pull, and the local `origin/main` ref is only as fresh as
        # the last fetch, so both lags can only UNDER-report, which is the
        # fail-closed direction for the gate that reads it.
        #
        # EMPTY IS THE SAFE DIRECTION, as for $_HB_STATE and machine_id above: a
        # box with no `origin/main` ref, or no git, publishes "" and the gate
        # reports that Body `no_main_base` rather than guess. git's stderr is
        # NOT suppressed (rb-400); a refusal also prints one line here.
        #
        # `cd`, NOT `git -C "$PROJECT_ROOT"` (). On a Windows box whose Body
        # process inherited MSYS_NO_PATHCONV=1, the `/c/...` root _paths.sh resolves is
        # handed to native git.exe LITERALLY; git reads it as drive-relative and chdirs
        # into C:\c\... (a regrown tree with no .git): "not a git repository" on every
        # tick, while the same call from an interactive shell succeeded. `cd` is a
        # builtin MSYS resolves itself and git inherits the real cwd, so no path argument
        # crosses the boundary (guard-5509). Not `cygpath -m`: a process spawn on this
        # latency-budgeted path. The command substitution keeps the cd out of the tick.
        _HB_BASE="$(cd "$PROJECT_ROOT" && git merge-base HEAD origin/main)" \
            || { echo "[heartbeat-tick] main_base not published (carrier written without it; git's message is above)" >&2
                 _HB_BASE=""; }
        # SPELL LETTERS OUT in the value checks below (). bash =~
        # follows the locale's collation, so under en_US.UTF-8 on Git Bash a
        # range such as [a-z] also matches uppercase and accented letters. A
        # listed character matches only itself and needs no LC_ALL=C subshell
        # on this per-call path.
        _HB_LOWER='abcdefghijklmnopqrstuvwxyz'
        [[ "$_HB_BASE" =~ ^([0-9abcdef]{40}|[0-9abcdef]{64})$ ]] || _HB_BASE=""
        # : publish the HARNESS this Body runs in ("claude-code" or
        # "zakcode"), resolved by _runtime.sh rt_judge_provenance in this
        # process. The HIGH-goal pace forecast counts the live workers of each
        # harness from these carriers. The subshell keeps _runtime.sh's
        # definitions out of the tick. EMPTY IS THE SAFE DIRECTION, as for the
        # fields above: a carrier with no harness is counted under no harness.
        _HB_HARNESS="$(source "$(dirname "$0")/_runtime.sh" && rt_judge_provenance && printf '%s' "$RT_JUDGE_HARNESS")" || _HB_HARNESS=""
        [[ "$_HB_HARNESS" =~ ^[${_HB_LOWER}-]{0,32}$ ]] || _HB_HARNESS=""
        # : publish PROGRESS beside liveness. `ts` says this Body is
        # ticking; only the stamp says it is working, because interruptible-sleep.sh
        # ticks every minute through an idle day. Progress is the later of the
        # body-progress stamp (claim/release/close/resume, written by
        # body_progress.py) and the manifest's started_at, so a Body that never
        # claimed is judged from its start. `role` rides along so the peer judges
        # workers only. Pure-bash reads: this is the per-tool-call hot path.
        # Unreadable or malformed publishes "", the reader's fail-open direction.
        # Why: core/config/rationale/worker-progress-stamp.md
        _HB_ROLE=""; _HB_STARTED=""; _HB_PROG_AT=""; _HB_PROG_KIND=""
        if [ -f "$_HB_BODY_DIR/body-progress" ]; then
            read -r _HB_PROG_AT _HB_PROG_KIND _ < "$_HB_BODY_DIR/body-progress" || true
        fi
        # A stamp written in Windows text mode ends in CRLF: drop the CR so the kind still matches.
        _HB_PROG_KIND="${_HB_PROG_KIND%$'\r'}"
        if [ -f "$_HB_BODY_DIR/body-manifest.yaml" ]; then
            # The value must end at a quote, a space or the line end, so a
            # mixed-case value is refused rather than cut at its first capital.
            _hb_re_role="^role:[[:space:]]*['\"]?([${_HB_LOWER}]{1,16})(['\"[:space:]]|\$)"
            _hb_re_started="^started_at:[[:space:]]*['\"]?([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2})"
            while IFS= read -r _hb_line || [ -n "$_hb_line" ]; do
                if [[ "$_hb_line" =~ $_hb_re_role ]]; then
                    _HB_ROLE="${BASH_REMATCH[1]}"
                elif [[ "$_hb_line" =~ $_hb_re_started ]]; then
                    _HB_STARTED="${BASH_REMATCH[1]}"
                fi
            done < "$_HB_BODY_DIR/body-manifest.yaml"
        fi
        [[ "$_HB_PROG_AT" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}$ ]] \
            || { _HB_PROG_AT=""; _HB_PROG_KIND=""; }
        [[ "$_HB_PROG_KIND" =~ ^[${_HB_LOWER}]{1,16}$ ]] || _HB_PROG_KIND=""
        if [ -n "$_HB_STARTED" ] && { [ -z "$_HB_PROG_AT" ] || [[ "$_HB_STARTED" > "$_HB_PROG_AT" ]]; }; then
            _HB_PROG_AT="$_HB_STARTED"; _HB_PROG_KIND="start"
        fi
        # : publish this BOX's capability line (embedding search, git
        # hooks, service settings) beside liveness, so each box reports its own
        # features and none can hide behind another. box_capabilities.py computes
        # it and caches `<epoch> <iso> <caps>`; this tick only READS the cache
        # (pure bash) and, after the carrier is written, refreshes it in the
        # background when it is 30 minutes old or the embedding index was rebuilt
        # after it, so a slow check can never delay the liveness write. EMPTY IS
        # THE SAFE DIRECTION, as for the fields above: a missing or malformed line
        # publishes "", which the reader counts as not reporting, never as off.
        _HB_CAPS_FILE="$PROJECT_ROOT/mind_api/state/box-capabilities"
        _HB_CAPS_EPOCH=""; _HB_CAPS_AT=""; _HB_CAPS=""
        if [ -f "$_HB_CAPS_FILE" ]; then
            read -r _HB_CAPS_EPOCH _HB_CAPS_AT _HB_CAPS _ < "$_HB_CAPS_FILE" || true
            _HB_CAPS="${_HB_CAPS%$'\r'}"   # a CRLF line ending, from any Windows writer
        fi
        _hb_re_caps='^[abcdefghijklmnopqrstuvwxyz0-9=:;-]{1,200}$'
        if ! [[ "$_HB_CAPS_EPOCH" =~ ^[1-9][0-9]{0,11}$ ]] \
            || ! [[ "$_HB_CAPS_AT" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}$ ]] \
            || ! [[ "$_HB_CAPS" =~ $_hb_re_caps ]]; then
            _HB_CAPS_EPOCH=""; _HB_CAPS_AT=""; _HB_CAPS=""
        fi
        _HB_CAPS_REFRESH=1
        if [ -n "$_HB_CAPS_EPOCH" ]; then
            printf -v _hb_now '%(%s)T' -1 || _hb_now=""
            if [[ "$_hb_now" =~ ^[1-9][0-9]*$ ]] \
                && (( _hb_now >= _HB_CAPS_EPOCH && _hb_now - _HB_CAPS_EPOCH < 1800 )) \
                && ! [[ "$PROJECT_ROOT/mind_api/state/retrieval-embedding-index/meta.json" -nt "$_HB_CAPS_FILE" ]]; then
                _HB_CAPS_REFRESH=0
            fi
        fi
        _HB_TMP="$_HB_CARRIER.tmp.${BASHPID:-$$}"
        printf '{"sid":"%s","agent":"%s","host":"%s","ts":"%s","body_state":"%s","machine_id":"%s","main_base":"%s","harness":"%s","role":"%s","last_progress_at":"%s","last_progress_kind":"%s","caps":"%s","caps_at":"%s"}\n' \
            "$MIND_SID" "${MIND_AGENT:-}" "$(hostname || echo unknown)" \
            "$(date +%Y-%m-%dT%H:%M:%S)" "$_HB_STATE" "${MACHINE_ID:-}" "$_HB_BASE" "$_HB_HARNESS" \
            "$_HB_ROLE" "$_HB_PROG_AT" "$_HB_PROG_KIND" "$_HB_CAPS" "$_HB_CAPS_AT" > "$_HB_TMP" \
            && mv -f "$_HB_TMP" "$_HB_CARRIER" || { rm -f "$_HB_TMP" || true; }
        if [ "$_HB_CAPS_REFRESH" = "1" ] && [ -f "$(dirname "$0")/box_capabilities.py" ]; then
            # Every stream redirected, so nothing that waits on this tick's
            # output (a hook log, a test's capture) waits on the check. The last
            # refresh's stderr, if any, lands beside the cache.
            ( python3 "$(dirname "$0")/box_capabilities.py" write \
                < /dev/null > /dev/null 2> "$_HB_CAPS_FILE.err" & ) || true
        fi
    else
        # Say so. A silent skip here reads as "the tick ran and wrote nothing",
        # and the caller's next move is to hand-write the carrier (measured
        # 2026-08-30, coach: /start skipped Step 0, this branch was
        # silent, a wrong-shape carrier was written by hand). Not a failure —
        # an observer or assistant session legitimately has no bound dir.
        echo "[heartbeat-tick] no liveness carrier written: bound session dir $_HB_BODY_DIR is missing — a runner must run /start Step 0 (session-binding-write.sh --sid \"\$MIND_SID\" --agent <agent> --mode autonomous --retire-legacy) before this tick; never write the carrier by hand" >&2
    fi
fi

# ── --body-only () ────────────────────────────────────────────────
# Everything ABOVE this line is per-SID; everything BELOW is per-BOX or
# AGENT-WIDE — the hooksPath self-report, then the runner signal (runner-
# heartbeat, team-state last_active, claim renewal, self-fence) that only the
# REDUCER may advance. The state gate further down separates the roles only for
# the CROSS-BOX worker (IDLE by design); a SAME-BOX worker shares the reducer's
# agent-state=RUNNING and would sail through it, renewing the reducer's lease
# with the shared runner-token — a zombie lease if the reducer died. So the
# CALLER separates them: bash-agent-inject.py passes this flag for any Body
# whose SID is not running-session-id. Exit 0 — the per-Body carrier was
# refreshed and published, which is the whole job; the box-level publish below
# is the reducer's tick's to make.
#
# PUBLISH IT HERE (). The daemon's periodic sweep publishes only the
# carrier of the session its daemon was SPAWNED in, so a Body whose session
# started after its box's daemon was invisible cross-box: the stranded-claim
# sweep read its carrier `absent` and released its live claim (measured
# 2026-09-27 on 3 of 10 worker boxes). rt_call sends this Body's MIND_AGENT and
# MIND_SID as headers, and the endpoint admits exactly that one carrier.
# Subshell so _runtime.sh's definitions stay out of the tick; stderr is kept for
# the hook log (rb-400); `|| true` because a failed publish must never fail the
# tick (guard-141). Only this caller, which runs detached from the Bash hook,
# pays the round-trip.
#
# NATIVE PATH OUT, VERDICT READ (). On a Windows shell $AGENT_DIR is an
# MSYS path (/c/...): this script sources _paths.sh and never _platform.sh. The
# daemon joins a drive-less path to the current drive (C:\c\...), finds it under
# no governed root and answers HTTP 200 {pushed:0, reason:not_governed}. With the
# verdict dropped nothing said so, and a peer's stranded-claim sweep released the
# live session's claims once its carrier aged out. The conversion is gated on the
# Windows-shell test _paths.sh uses ($OSTYPE, set by bash itself) AND on
# `command -v`, so a Linux or macOS shell never reaches cygpath (rb-2650). The
# verdict gates on pushed or in_sync, never on ok (guard-5663); a local-backend
# no-op is the one pushed:0 that is expected and stays silent.
if [ "${1:-}" = "--body-only" ]; then
    if [ -n "${_HB_CARRIER:-}" ] && [ -f "$_HB_CARRIER" ]; then
        (
            source "$(dirname "$0")/_runtime.sh"
            _hb_pub="$_HB_CARRIER"
            case "${OSTYPE:-}" in
                msys*|cygwin*)
                    if command -v cygpath >/dev/null 2>&1; then
                        _hb_pub="$(cygpath -m "$_HB_CARRIER")" || _hb_pub="$_HB_CARRIER"
                    fi ;;
            esac
            _hb_rc=0
            _hb_reply="$(rt_call POST /v1/admin/owncloud-sync-file \
                --query "path=$(rt_url_encode "$_hb_pub")")" || _hb_rc=$?
            _hb_pushed=0; _hb_sync=0; _hb_errs=0; _hb_why=""
            _hb_re_pushed='"pushed":[[:space:]]*([0-9]+)'
            _hb_re_sync='"in_sync":[[:space:]]*([0-9]+)'
            _hb_re_errs='"errors":[[:space:]]*([0-9]+)'
            _hb_re_why='"(reason|error)":[[:space:]]*"([^"]*)"'
            if [[ "$_hb_reply" =~ $_hb_re_pushed ]]; then _hb_pushed="${BASH_REMATCH[1]}"; fi
            if [[ "$_hb_reply" =~ $_hb_re_sync ]]; then _hb_sync="${BASH_REMATCH[1]}"; fi
            if [[ "$_hb_reply" =~ $_hb_re_errs ]]; then _hb_errs="${BASH_REMATCH[1]}"; fi
            if [[ "$_hb_reply" =~ $_hb_re_why ]]; then _hb_why="${BASH_REMATCH[2]}"; fi
            if [ "$_hb_errs" -eq 0 ] && { [ "$_hb_pushed" -ge 1 ] || [ "$_hb_sync" -ge 1 ]; }; then
                exit 0
            fi
            case "$_hb_why" in "non-own-cloud backend"*) exit 0 ;; esac
            echo "[heartbeat-tick] carrier publish did not land: carrier=$_HB_CARRIER sent=$_hb_pub pushed=$_hb_pushed in_sync=$_hb_sync errors=$_hb_errs rc=$_hb_rc reason=${_hb_why:-none given}" >&2
        ) || true
    fi
    exit 0
fi

# ── core.hooksPath self-report () ─────────────────────────────────
# ABOVE THE STATE GATE, DELIBERATELY — the same hoist, for the same reason, as
# the per-Body heartbeat above (, guard-1479). The gate's `exit 2`
# fires on every IDLE box and a cross-box worker Body is IDLE BY DESIGN, so a
# provisioning signal placed below it would never run on the boxes LEAST likely
# to be provisioned. Note the agent-wide team-state write at the bottom of this
# file is below the gate and therefore does NOT run on a worker box — copying
# its placement is the trap here, not the model.
#
# Hoisting is safe because this is NOT the signal the gate protects: the gate
# stops the agent-WIDE runner-heartbeat going fresh while agent-state=IDLE (the
# alpha-2026-05-13 desync, guard-543). core.hooksPath is a static provisioning
# FACT, not a liveness claim, so publishing it from an IDLE box asserts nothing
# about whether the agent is running and creates no desync.
#
# WHY IT EXISTS: install-git-hooks.sh is fail-open at four points (:15 not-a-repo,
# :25 config-write WARN, :113 unconditional exit 0, and the `|| true` at its
# sessionstart-orchestrator call site). Each is individually correct — provisioning
# must never block a session — and together they mean a box whose entire
# fail-closed pre-commit chain is inert reports NOTHING. No script in core/scripts/
# probed core.hooksPath fleet-wide, so "which boxes are unprovisioned" was
# unanswerable from any single box (guard-2193: a fleet-scoped condition read with
# an agent-scoped instrument has no single truth value). This publishes the local
# answer onto the row every box already writes, so ONE team-state read answers it
# for the fleet. It does NOT make the installer fatal — that remains out of scope
# by the goal's own note, and a provisioning REPORT that blocks a tick would be
# worse than the gap it reports.
#
# CHANGE-GATED, NOT UNCONDITIONAL — measured on a fleet box, not assumed: the git probe
# is 0.002s and one team-state publish is 0.649s. This file's header declares a
# per-Bash-call latency budget and it ticks every iteration, so an unconditional
# second publish would spend ~0.65s per tick forever restating a value that never
# changes. Gating on change spends it only when the answer is NEW, which is also
# the only moment worth reporting. The 24h floor re-publishes a value the ROW may
# have lost independently of this box (row rebuild, shard reset) — without it a
# dropped field would stay silently absent, which is the exact failure class this
# goal exists to close.
#
# THE STAMP IS WRITTEN ONLY IF THE PUBLISH SUCCEEDED. Recording the intent instead
# of the outcome would mark a FAILED publish as done and never retry it — the
# silently-marked-seen defect ( found the identical shape in
# guardrail-protocol-conflict-check.py, where a discarded return value let a failed
# board post be stamped as delivered). A failed publish here simply retries next tick.
# THE VALUE CARRIES ITS HOSTNAME, and that is not decoration. `agent_status.<agent>`
# is AGENT-keyed with no sid and no box (the same fact that makes an unconditional
# in_flight clear unsafe, -d), so ONE agent spanning two boxes — a reducer
# and a worker Body — publishes both answers into ONE key and the row keeps whichever
# wrote last. Measured here: alpha's `last_active` advanced on this box while every
# local tick exited 2, because the REDUCER wrote it. A bare path would
# therefore answer "some box of this agent", silently, while reading like a fleet
# census. Prefixing the host makes the row say WHICH box answered, so a reader can
# tell an unprovisioned box from an unreported one instead of averaging them. It
# does not make the key hold N boxes — it makes the one value it holds honest.
# `cd`, not `git -C`: the same cause as main_base above (). Under an inherited
# MSYS_NO_PATHCONV=1 the `-C` read finds no repository and returns nothing, silently, so
# a box whose value is core/githooks published "(unset)".
_HOOKS_NOW="$(cd "$PROJECT_ROOT" 2>/dev/null && git config --get core.hooksPath 2>/dev/null || true)"
[ -n "$_HOOKS_NOW" ] || _HOOKS_NOW="(unset)"   # (unset) is the VISIBLE failure value
_HOOKS_VALUE="$(hostname 2>/dev/null || echo unknown):$_HOOKS_NOW"
_HOOKS_STAMP="$AGENT_DIR/session/hookspath-published"
_HOOKS_PREV=""
[ -f "$_HOOKS_STAMP" ] && _HOOKS_PREV="$(cat "$_HOOKS_STAMP" 2>/dev/null || true)"
_HOOKS_STALE=1
if [ -f "$_HOOKS_STAMP" ] && [ -z "$(find "$_HOOKS_STAMP" -mmin +1440 2>/dev/null || true)" ]; then
    _HOOKS_STALE=0
fi
# Stamp and compare the COMPOSITE, so a box whose hostname changed under a cloned
# container (the stale-MACHINE_ID drift this file already guards for above)
# re-publishes instead of coasting on the previous box's answer.
if [ "$_HOOKS_VALUE" != "$_HOOKS_PREV" ] || [ "$_HOOKS_STALE" = "1" ]; then
    if bash "$(dirname "$0")/team-state-update.sh" \
        --field "agent_status.$MIND_AGENT.core_hooks_path" \
        --value "\"$_HOOKS_VALUE\"" >/dev/null 2>&1; then
        printf '%s' "$_HOOKS_VALUE" > "$_HOOKS_STAMP" 2>/dev/null || true
    fi
fi

# --- retrieval-index identity publish () --------------------------
# ABOVE THE STATE GATE, for the SAME reason as core_hooks_path directly above
# and read off the same warning: a cross-box worker Body is IDLE by design, so a
# publish below the gate never runs on most of the fleet — and "most of the
# fleet" is precisely the population this signal exists to make visible. The
# agent-wide team-state write at the bottom of this file sits below the gate;
# copying ITS placement is the trap here, not the model.
#
# Hoisting passes the same safety test the hooks-path block passes: an index's
# model / doc-count / built-at is a static FACT about a local artifact, not a
# liveness claim, so publishing it from an IDLE box asserts nothing about
# whether the agent is running and creates no heartbeat_without_running desync
# (guard-543).
#
# WHY IT EXISTS: a PER-BOX DERIVED CACHE whose correctness depends on a SHARED
# config value has no parity check by construction — the shared half is
# identical everywhere so config-parity tooling sees nothing, and the derived
# half is local so no shared store sees it. Measured 2026-09-03 (): a
# box served retrieval from a bge-small index while tree.yaml named MiniLM, both
# cosine floors are MiniLM-calibrated, and ranking collapsed to the static terms
# (hit@1 0). Index FRESH, daemon healthy, channel 'alive', every liveness probe
# green — for five weeks. Publishing the CALIBRATION ANCHOR (which shared value
# the local artifact was built against) is what makes it visible at all.
#
# CHANGE-GATED ON A FILE COMPARISON, NOT ON THE VALUE. Measured on this box:
# stat 0.011ms, parsing the 1.27MB meta.json 7.3ms, computing the whole block
# (it imports retrieve for the channel status) ~65ms, one team-state publish
# 0.649s. Keying on "is meta.json newer than our stamp" keeps the steady state
# at one find(1) per tick and pays the rest only when the index actually
# changed — which is also the only moment the published value could differ.
# `find -newer` rather than `stat -c`: -c is GNU-only and this fleet includes
# BSD and MSYS boxes, where a stat-based gate would fail open every tick and
# republish forever (the 0.649s it exists to avoid).
#
# The 24h floor republishes a value the ROW may have lost independently of this
# box — shard reset, row rebuild, or a peer's WHOLE-ROW newest-wins write
# landing on top of ours (agent_status.<agent> merges per-agent whole-row, never
# field-stitch). Without it a dropped field stays silently absent, which is the
# exact failure class this goal exists to close.
#
# STAMP ONLY ON SUCCESS: recording the intent instead of the outcome would mark
# a FAILED publish as done and never retry it — the silently-marked-seen defect.
_RI_META="$PROJECT_ROOT/mind_api/state/retrieval-embedding-index/meta.json"
_RI_STAMP="$AGENT_DIR/session/retrieval-index-published"
_RI_DUE=0
if [ ! -f "$_RI_STAMP" ]; then
    _RI_DUE=1                                    # never published from this box
elif [ -n "$(find "$_RI_STAMP" -mmin +1440 2>/dev/null || true)" ]; then
    _RI_DUE=1                                    # 24h floor
elif [ -f "$_RI_META" ] && [ -n "$(find "$_RI_META" -newer "$_RI_STAMP" 2>/dev/null || true)" ]; then
    _RI_DUE=1                                    # index rebuilt since last publish
fi
if [ "$_RI_DUE" = "1" ]; then
    # `python3`, not `py -3`: this script SOURCES _paths.sh (line 41), which is
    # exactly the condition python-invocation.md names for using python3
    # directly. `py` is a Windows-only launcher and dies rc=127 on Linux — and
    # with the fail-open swallow below that would be a publish that never
    # happens and never says so.
    _RI_VALUE="$(python3 "$(dirname "$0")/retrieval_index_status.py" publish-value 2>/dev/null || true)"
    if [ -n "$_RI_VALUE" ]; then
        if bash "$(dirname "$0")/team-state-update.sh" \
            --field "agent_status.$MIND_AGENT.retrieval_index" \
            --value "$_RI_VALUE" >/dev/null 2>&1; then
            printf '%s' "$_RI_VALUE" > "$_RI_STAMP" 2>/dev/null || true
        fi
    fi
fi

# --- State gate (g-115-NEW, 2026-05-13) -------------------------------------
# Refuse to tick when agent-state=IDLE. Without this gate, a stop-hook-
# cancelled loop death + recovery-gate's RUNNING→IDLE flip leaves callers
# (e.g. /aspirations Phase -0.5) free to write a fresh heartbeat AGAINST an
# IDLE state. End state: agent-state=IDLE + runner-heartbeat=fresh +
# loop-active=set — exactly the `heartbeat_without_running` desync that
# session-manifest.yaml already flags as a warning. This gate prevents the
# write at the source instead of catching it after the fact.
#
# Canonical incident: alpha session cbb27ab3 on 2026-05-13. After hung-
# autocompact recovery flipped state RUNNING→IDLE at 05:17, the LLM resumed
# via "continue" and batched 4 Bash calls (state-get + stop-check +
# loop-active-set + heartbeat-tick) into one. By the time the state-get
# result arrived, loop-active was set + heartbeat was ticked against IDLE.
#
# Bypass: --bypass-state — used by /start IDLE→RUNNING transition where
# heartbeat-tick MUST seed mtime BEFORE state-set RUNNING per rb-323/guard-403
# to close the observer-probe race (state=RUNNING with stale heartbeat).
# Only /start (IDLE Step 3 + UNINITIALIZED Phase C8) is authorized to pass it.
#
# Why state=IDLE is the only bad case: state=RUNNING is the normal autonomous
# path (per-iteration tick + interruptible-sleep B7 tick); state=UNINITIALIZED
# happens only on the very first /start of an agent (heartbeat file is absent
# anyway — no desync possible); state=NO_AGENT means MIND_AGENT is unset and
# _paths.sh would have already exited.
if [ "${1:-}" != "--bypass-state" ]; then
    # rb-400 — no 2>/dev/null (silent-boundary anti-pattern). `|| true` falls
    # open: a hypothetical state-get crash → empty STATE → STATE != "IDLE" →
    # tick proceeds. Aspirations Phase -1.5 is the primary gate; this is
    # defense-in-depth, so fail-open is correct here.
    STATE=$(bash "$(cd "$(dirname "$0")" && pwd)/session-state-get.sh" || true)
    if [ "$STATE" = "IDLE" ]; then
        echo "heartbeat-tick: REFUSED — agent-state=IDLE. Caller is writing a heartbeat against a non-running agent (this is the alpha-2026-05-13 desync class). Use --bypass-state from /start IDLE→RUNNING only." >&2
        exit 2
    fi
fi

# --- Worker gate () ----------------------------------------------
# The state gate above stops only a worker on ANOTHER box, which is IDLE by
# design. A worker on the reducer's own box reads the same agent-state=RUNNING,
# so it passed, touched runner-heartbeat and renewed the reducer's claim: a dead
# reducer kept looking alive. Callers reach here without --body-only
# (worker-cycle-preamble.sh, execution-diary.py, interruptible-sleep.sh), so the
# role is decided here, once. A worker Body is a session that forked its own
# working memory AND does not hold the runner slot. Both are required: a reducer
# forks none, so a stale slot alone never silences it. --bypass-state is
# /start's seed, written before the slot, and stays exempt. Everything above
# (the per-Body heartbeat and this box's published facts) still runs.
if [ "${1:-}" != "--bypass-state" ] && [ -n "${_HB_BODY_DIR:-}" ] \
        && [ -f "$_HB_BODY_DIR/working-memory.yaml" ]; then
    _HB_RUNNER_SID=""
    if [ -f "$AGENT_DIR/session/running-session-id" ]; then
        _HB_RUNNER_SID="$(tr -d '[:space:]' < "$AGENT_DIR/session/running-session-id" || true)"
    fi
    if [ "$_HB_RUNNER_SID" != "$MIND_SID" ]; then
        echo "heartbeat-tick: REFUSED — this Body is a worker (forked working memory, not the running session). Its own heartbeat is written; the runner heartbeat and claim are the reducer's." >&2
        exit 2
    fi
fi

# Pure mtime heartbeat. Content is irrelevant — only the file's mtime is read
# by heartbeat-stale.sh. DO NOT reintroduce a writer-identity check here (prior
# token-based scheme was removed 2026-04-21 after pure-mtime proved sufficient
# once interruptible-sleep.sh began ticking during B7 waits).
#
# DO NOT add a running-session-id refresh here either. running-session-id and
# latest-session-id must be written atomically as a pair under runner-legitimacy
# gates — see session-save-id.sh:127-142. Refreshing one without the other from
# heartbeat-tick desyncs the pair and re-introduces the /stop runner/observer
# misclassification class (2026-04-20 hang). Autocompact rotation is handled
# upstream by session-save-id.sh's four-witness gate. If that gate fails, fix
# the gate — do not add a defensive write here.
touch "$AGENT_DIR/session/runner-heartbeat"

# ── Per-BODY heartbeat: MOVED ABOVE THE STATE GATE () ──────────────
# The per-SID body-heartbeat write used to live HERE. It now sits above the
# state gate, because a cross-box worker Body is IDLE by design and the gate's
# `exit 2` meant this line never ran on the box it exists to protect. See the
# block above for the full rationale. Do NOT move it back down.

# The writer floors this field (): a stamp less than 600 s newer
# than the stored last_active writes nothing, so last_active advances at most
# once per 600 s while runner-heartbeat above advances every tick.
bash "$(dirname "$0")/team-state-update.sh" \
    --field "agent_status.$MIND_AGENT.last_active" \
    --value "\"$(date +%Y-%m-%dT%H:%M:%S)\"" || true

# ── Host identity (). `box` had NO PRODUCER fleet-wide: measured null
# on every agent row while `last_active` on the SAME row was fresh, so the store
# was healthy and this one field simply had nothing writing it. A null box reads
# as "no constraint" to every consumer, so locus-bound goals look routable right
# up until an agent claims one it cannot run — silent and one-directional.
# SHORT hostname, VERBATIM CASE: locus-sweep's box_profile does
# host.split(".")[0] and lowercases BOTH sides at compare time
# (locus-sweep.py:252/257), so an FQDN written here would miss every `box:`
# token and report a confident zero — the one answer nobody re-checks.
# COST, stated rather than hidden: team-state-update.sh takes ONE --field per
# call, so this is a second daemon round trip per tick. Written every tick
# rather than once per session deliberately: the value is static per process,
# but re-writing is what makes it self-healing when an agent moves boxes, and a
# conditional write would need a read first, which is not cheaper.
_box_host="${HOSTNAME:-$(hostname 2>/dev/null)}"
_box_host="${_box_host%%.*}"
bash "$(dirname "$0")/team-state-update.sh" \
    --field "agent_status.$MIND_AGENT.box" \
    --value "\"${_box_host:-unknown}\"" || true

# Live_phase mirror from execution-diary tail. The `|| true` below is the
# SINGLE fail-open boundary for this signal — DO NOT add internal fallbacks
# inside live-phase-emit.sh. Failures there must crash loudly so stderr
# surfaces the problem and the next tick retries naturally.
bash "$(dirname "$0")/live-phase-emit.sh" || true

# ── Runner-claim heartbeat (single-runner lock §4). Advances the cross-machine
# lease's heartbeat_at alongside the local mtime above so a peer machine's
# stale-lock-break (OWNERSHIP_STALE_SECONDS) never reclaims a LIVE runner.
# BACKEND-POLYMORPHIC, NO GATE (): runner-claim.sh always calls the
# localhost daemon and the DAEMON decides — DDB under own-cloud, the git-ref
# lease under the local backend (), a clean no-op where no claim store
# exists. This leg used to be gated on STORAGE_BACKEND=own-cloud, which was right
# only while own-cloud was the sole claim store:  added the local lease
# and re-keyed the READ side (`status`) on capability, while this WRITE side kept
# keying on the backend NAME — so a local-backend reducer acquired its lease at
# /start and never renewed it. Measured 2026-08-28 (coach, local backend):
# claim heartbeat 6544s old under a healthy reducer, `status` STALE, the worker
# Body parked on it. rb-9476 shape — a scoped fix present, correct-looking and
# inert. The daemon hop is the header's stated maximum; fail-open (|| true) so a
# claim-store hiccup can NEVER block an iteration.
{
    # STILL fail-open (a DDB hiccup must never block an iteration) but NO LONGER
    # SILENT. `|| true` alone discarded the rc, so this leg could die while the
    # team-state leg above kept succeeding — two legs of ONE tick failing
    # independently, with only the surviving one visible. Measured 2026-08-05
    # (): alpha's DDB leg stopped ~105 min before the agent did; the
    # claim aged past OWNERSHIP_STALE_SECONDS while the reducer was healthily
    # executing goals, so two later `/start`s each saw a "free" claim and came up
    # as REDUCERS instead of workers. Role derivation did not malfunction — it
    # was handed a stale fact. A silenced command is ZERO signals, not one
    # (verify-before-assuming.md rule 4).
    #
    # guard-775 (verified before wiring this rc branch): runner-claim.sh DOES
    # exit non-zero on the failures that matter — daemon error -> exit 1,
    # daemon unreachable -> rt_no_daemon_error, unexpected rc -> exit rc. The
    # branch is real, not a no-op against an internally-fail-open script.
    #
    # guard-772: a stderr-only warning is INVISIBLE when the tick runs inside a
    # backgrounded Bash call, which is the normal case. The durable marker file
    # is therefore the primary signal and stderr is the convenience copy.
    _HB_MARK="$AGENT_DIR/session/claim-heartbeat-failure"
    _HB_RC=0
    _HB_ERR="$(bash "$(dirname "$0")/runner-claim.sh" heartbeat --agent "$MIND_AGENT" 2>&1)" || _HB_RC=$?
    if [ "$_HB_RC" -eq 0 ]; then
        # Recovered (or never broken): clear the marker so `count` always means
        # CONSECUTIVE failures. rb-4842 — a stability signal must reset on any
        # success, else one old blip reads as an ongoing outage forever.
        rm -f "$_HB_MARK" 2>/dev/null || true
    else
        _HB_NOW="$(date +%s)"
        _HB_FIRST="$_HB_NOW"; _HB_CNT=0
        if [ -r "$_HB_MARK" ]; then
            _HB_FIRST="$(sed -n 's/^first_failed_at=//p' "$_HB_MARK" 2>/dev/null | head -1)"
            _HB_CNT="$(sed -n 's/^count=//p' "$_HB_MARK" 2>/dev/null | head -1)"
            # A corrupt/half-written marker must not crash the tick under
            # `set -euo pipefail`, nor silently poison the arithmetic below.
            case "$_HB_FIRST" in ''|*[!0-9]*) _HB_FIRST="$_HB_NOW";; esac
            case "$_HB_CNT"   in ''|*[!0-9]*) _HB_CNT=0;; esac
        fi
        _HB_CNT=$(( _HB_CNT + 1 ))
        _HB_ELAPSED=$(( _HB_NOW - _HB_FIRST ))
        printf 'first_failed_at=%s\ncount=%s\nlast_rc=%s\nlast_error=%s\n' \
            "$_HB_FIRST" "$_HB_CNT" "$_HB_RC" \
            "$(printf '%s' "$_HB_ERR" | tr '\n' ' ' | cut -c1-300)" \
            > "$_HB_MARK" 2>/dev/null || true
        # Mirrors the OWNERSHIP_STALE_SECONDS knob (default 3900s = 65min;
        # aspirations.yaml + owncloud_backend.py carry the SSOT). Warn at half
        # the window so there is runway to act BEFORE a peer may legally take
        # the claim.
        _HB_STALE="${OWNERSHIP_STALE_SECONDS:-3900}"
        case "$_HB_STALE" in ''|*[!0-9]*) _HB_STALE=3900;; esac
        if [ "$_HB_ELAPSED" -ge $(( _HB_STALE / 2 )) ]; then
            echo "[heartbeat-tick] ═══ CLAIM HEARTBEAT FAILING ${_HB_ELAPSED}s (${_HB_CNT} consecutive) ═══" >&2
            echo "[heartbeat-tick] This runner's DDB claim is NOT being renewed. At ${_HB_STALE}s any /start on" >&2
            echo "[heartbeat-tick] another box will see a STALE claim and come up as a SECOND REDUCER — while this" >&2
            echo "[heartbeat-tick] one keeps running. Fix the daemon/DDB path now, or stop this runner." >&2
            echo "[heartbeat-tick] last_rc=${_HB_RC} detail: ${_HB_ERR}" >&2
            echo "[heartbeat-tick] marker: $_HB_MARK" >&2
        else
            echo "[heartbeat-tick] WARN: DDB claim heartbeat failed (rc=${_HB_RC}, ${_HB_CNT} consecutive, ${_HB_ELAPSED}s) — claim ages out at ${_HB_STALE}s. detail: ${_HB_ERR}" >&2
        fi
        unset _HB_NOW _HB_FIRST _HB_CNT _HB_ELAPSED _HB_STALE
    fi
    unset _HB_MARK _HB_RC _HB_ERR

    # ── Reducer self-fencing (). The block above makes a renewal
    # failure VISIBLE; visibility tells a HUMAN, and this tells the SYSTEM to
    # defend itself. The lease had T_takeover=3900s and T_stepdown=INFINITY —
    # inverted from safe — so any renewal gap past T_takeover produced a zombie
    # leader instead of a clean handover (2026-08-05: claim lost at 14:38,
    # kept executing as reducer 2.5+ hours while two peers acquired it).
    #
    # Deliberately OUTSIDE the rc branch above: the decisive signal is
    # "a DIFFERENT machine holds the live claim", which is read from `status` and
    # is fully compatible with THIS box's heartbeat call having just returned 0.
    # Gating the fence on a local failure would miss exactly the case that
    # motivated it.
    #
    # Fail-open (|| true) on the same reasoning as the heartbeat leg: a fence
    # that cannot decide must never block an iteration. It is NOT silenced,
    # though — the script writes a durable marker and loud stderr before it
    # stops anything, and every internal failure path exits 0 without writing.
    bash "$(dirname "$0")/reducer-self-fence.sh" || true
}
