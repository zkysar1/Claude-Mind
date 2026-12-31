#!/usr/bin/env bash
# IRREDUCIBLY LOCAL -- per-Bash-call latency budget / hook / session-state critical path. Keep local: never add MCP or remote-service indirection here (a localhost daemon hop, where already present, is the maximum).
# cleanup-stale-bindings.sh — Single writer for stale .active-agent-* cleanup.
#
# Called from stop-hook.sh (every turn end) and the detached tail of
# sessionstart-orchestrator.sh (every SessionStart), both through the cadence
# gate below. Both surfaces previously held an inline copy of the same
# 3-signal predicate — extracted here to eliminate drift risk between them.
#
# DELETE PREDICATE (ALL must hold; any single signal "live" skips):
#   0. The agent owns a local-paths.conf on THIS box (i.e. this box runs it).
#      Both signals 2 and 3 read machine_local files that are absent BY DESIGN
#      for a non-resident agent, so for one they are unanswerable, not "dead"
#      (). Refuse rather than read absence as evidence.
#   1. File mtime > 24h old (gentle TTL — recent files are obviously live)
#   2. EITHER running-session-id absent OR its content != THIS binding's SID
#      (autonomous mode writes running-session-id; observer modes don't)
#   3. runner-heartbeat is stale per heartbeat-stale.sh (canonical liveness
#      gate; only autonomous mode ticks the heartbeat)
#
# WHY all three: the old single-signal predicate {mtime>24h && no
# running-session-id-file} deleted zeta's binding on 2026-05-12T08:47 while
# zeta was actively running (running-session-id momentarily absent during a
# graceful-stop write window). That deletion opened the door for the bravo
# `claude --continue` collision at 09:56 — bravo's /start saw no binding at
# the inherited SID and silently took it. SID-content match + heartbeat
# freshness are independent signals; requiring BOTH eliminates the
# spurious-delete class.
#
# DO NOT WEAKEN BACK to a single-signal check.
# DO NOT INLINE BACK into stop-hook.sh or sessionstart-orchestrator.sh — drift
# between the two copies was the bug class this extraction prevents.
#
# ACTION (): a legacy .active-agent-<SID> file is deleted. A
# per-session dir is never deleted where it stands: it is MOVED to
# core/logs/stale-sessions/<agent>.<SID>/ with a RECEIPT listing its files and
# the mv that restores it, and deleted from there after _STALE_KEEP_DAYS, once
# every RECEIPT / RECEIPT.* inside it is logged with size and sha256 to
# core/logs/stale-session-sweep.log. Neither caller surfaces this script's
# output, so that log is the record.
#
# CALLER (): the log and the receipt say WHO swept, not only whom. A
# caller states itself in CLEANUP_STALE_CALLER (its file name) and
# CLEANUP_STALE_CALLER_SID (the session whose hook it is). Both real callers
# do; one that does not reads `unknown`, and is not guessed from the process
# tree, which a hook runner reshapes.
#
# THE CALLER'S OWN SESSION IS NEVER SWEPT (): the session named in
# CLEANUP_STALE_CALLER_SID has its hook running, so it is alive whatever its files
# say. A resumed assistant session that had idled over 24 h swept ITSELF at
# SessionStart, lost its binding, and went silent; both loops below skip it. An
# unnamed (`unknown`) caller skips nothing.
#
# OBSERVER-MODE NOTE: assistant/reader sessions write neither
# running-session-id (signal 2) nor a runner heartbeat (signal 3), so for
# them signal 1 (no file in the session dir changed in 24h) is the only
# signal. stop-hook.sh's `touch -c` refreshes only the LEGACY
# .active-agent-<SID> file, never a sessions/<SID>/ dir, so an assistant or
# reader session left open but idle for 24h reads exactly like a dead one. On
# 2026-10-05 that took bravo 1d2e91a2's binding and scratch while it was still
# open. That is why the dir is moved aside, not deleted: a person restores it
# with the mv line in its RECEIPT, within _STALE_KEEP_DAYS.

set -uo pipefail

# ─── Cadence gate () ──────────────────────────────────────────────
# A hook caller sets CLEANUP_STALE_GATED, and the sweep then starts at most once
# per _STALE_SWEEP_EVERY_S on this box, in whichever session's hook comes first.
# Before this, every turn end of every session paid for the whole sweep, a find
# per session dir plus the passes below, over a population that moves far slower:
# a binding or session dir qualifies after 24 h idle, a carrier after 60 min.
# Measured 2026-11-06 on a Windows desktop with four sessions open: one spawn took
# 0.6-1.7 s at full CPU, the Stop hook's median turn end ran 13-36 s, and 2 of its
# last 27 runs hit the 60 s timeout, which for a loop is a lost BLOCK.
# Builtins only, because a spawn is what this saves. The stamp is written before
# the sweep, so sessions ending together skip rather than pile up. A stamp that is
# missing, unusable or in the future sweeps: losing it costs one extra sweep, never
# a skipped one. Without the variable (a person, a test) the sweep always runs.
_STALE_SWEEP_EVERY_S=900
if [ -n "${CLEANUP_STALE_GATED:-}" ]; then
    _STAMP="${BASH_SOURCE[0]//\\//}"            # a Windows caller may pass backslashes
    _STAMP="${_STAMP%/*}/../logs/stale-session-sweep.stamp"
    _LAST=""
    [ -r "$_STAMP" ] && IFS= read -r _LAST < "$_STAMP"
    _NOW="${EPOCHSECONDS:-}"                     # empty before bash 5, which sweeps
    case "$_LAST" in
        ''|*[!0-9]*) ;;
        *) _AGE=$(( _NOW - 10#$_LAST ))
           [ "$_AGE" -ge 0 ] && [ "$_AGE" -lt "$_STALE_SWEEP_EVERY_S" ] && exit 0 ;;
    esac
    { printf '%s\n' "$_NOW" > "$_STAMP"; } 2>/dev/null || true
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# py -3 on Windows, python3 elsewhere: never a bare `py -3` (, guard-1098).
source "$SCRIPT_DIR/_python_launcher.sh"
PYLAUNCH="$(rt_python_launcher)" || PYLAUNCH=python3
PROJECT_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
# Phase 2.5.C: sync with _paths.sh AGENTS_PARENT_DIR
_APD="agents"
# Phase 2.6: sync with _paths.sh SESSIONS_DIRNAME
_SDN="sessions"
_agents_root() { if [ -n "$_APD" ]; then printf '%s/%s' "$PROJECT_ROOT" "$_APD"; else printf '%s' "$PROJECT_ROOT"; fi; }
_agent_dir() { if [ -n "$_APD" ]; then printf '%s/%s/%s' "$PROJECT_ROOT" "$_APD" "$1"; else printf '%s/%s' "$PROJECT_ROOT" "$1"; fi; }

# Residency marker set (). Returns 0 when ANY marker says "this box
# runs $1". Gating on ONE filename let a supported migration revoke residency
# fleet-wide: migrate-to-mind-data.sh renames agents/*/local-paths.conf -> .bak
# for EVERY agent as its default final step (--no-backup opts out), declaring
# the self-contained .mind-data end-state needs no conf. Where that ran, no
# agent satisfied Signal 0, both sweep loops reaped nothing, and the script
# still exited 0 printing nothing.
#
# The rename is not the only route, and this is the wider finding (measured
# 2026-08-04, uname -r 6.8.0-136-generic): this box has ZERO
# .bak files yet bravo — resident, and in_flight at measurement time — carries
# no conf AT ALL, because /start under .mind-data never writes one. So the
# population is every agent started on self-contained storage, not just
# migrated ones. Same run, the opposite error: dbg-attr-agent has a conf and
# no session markers, i.e. conf alone also OVER-reports residency.
#
# Every marker here is sync_tier: machine_local in core/config/session-manifest.yaml
# (verified: agent-state, agent-mode; local-paths.conf is gitignored and
# classifies machine_local), so none can materialize from the authoritative
# store and fake residency — the property the old single-marker check relied on
# is preserved, not traded away. agent-state and agent-mode are additionally
# written by /start in EVERY mode, so like the conf they are not
# observer-mode-blind the way signals 2/3 are (guard-530).
#
# Widening this gate cannot over-sweep on its own: Signal 0 only decides
# whether the liveness question is ANSWERABLE. Signals 1/2/3 are untouched and
# remain the actual delete predicate.
_has_residency_marker() {
    local _RA="$1" _AD
    _AD="$(_agent_dir "$_RA")"
    [ -f "$_AD/local-paths.conf" ] && return 0
    [ -f "$_AD/session/agent-state" ] && return 0
    [ -f "$_AD/session/agent-mode" ] && return 0
    return 1
}

# Shared predicate: should we delete the binding for (agent=$1, sid=$2)?
# Returns 0 (yes-delete) when all three signals fail; non-zero (keep) otherwise.
# The mtime test is OUTSIDE because mtime source differs per layout.
_should_delete_binding() {
    local _BA="$1"
    local _BIND_SID="$2"
    # Signal 0 — RESIDENCY (). Both signals below read machine_local
    # files under agents/$_BA/session/ (running-session-id, runner-heartbeat).
    # Those never sync, so for an agent this box does NOT RUN they are absent
    # BY DESIGN — and both absences advance toward DELETE. Neither absence is
    # evidence; both are UNANSWERABLE, so refuse (guard-2418 class).
    #
    # The marker SET is _has_residency_marker () — see its header for
    # why one filename was not enough and why every accepted marker is
    # machine_local. Measured 2026-08-03 on a fleet box: 4 local-paths.conf keys exist
    # in the authoritative store (all from one 2026-06-06T10:3x legacy bulk push
    # that predates the exclusion enforcement) yet only 1 is on disk here — the
    # pull side filters the same _EXCLUDE_DIRS/_is_machine_local set, so a
    # foreign conf cannot materialize and fake residency. That argument is what
    # the whole set must satisfy, and does.
    #
    # Fails CLOSED, matching check-upstream.sh:170-178 (missing foreign
    # agent-state => UNKNOWN => refuse) and the risk asymmetry: over-sweeping
    # moves a live session dir aside, co-located checkpoint/scratch included,
    # under-sweeping leaves a stale dir for 's lane to reap.
    _has_residency_marker "$_BA" || return 1
    # Signal 2: running-session-id absent OR doesn't match the bound SID
    local _CUR_SID
    _CUR_SID=$(cat "$(_agent_dir "$_BA")/session/running-session-id" 2>/dev/null | tr -d '\r\n')
    [ "$_CUR_SID" = "$_BIND_SID" ] && return 1
    # Signal 3: runner-heartbeat is stale
    local _HB
    _HB=$(MIND_AGENT=$_BA bash "$SCRIPT_DIR/heartbeat-stale.sh" 2>/dev/null || echo fresh)
    [ "$_HB" = "fresh" ] && return 1
    return 0
}

# : before reaping a stale Body dir, preserve its forked working-memory
# to staging so the reducer's generalize-down (body-merge.py) can still reclaim
# it (the Body closed/crashed before its WM was consolidated). Only a NON-reducer
# worker Body forks a WM file; a reducer/observer never does -> nothing to stage.
# A Body whose WM was ALREADY merged (manifest body_state == merged) is skipped
# to avoid a double-merge on the next generalize-down. Staged files:
# session/pending-body-merges/<unitKey>-wm.yaml (the WM),
# session/pending-body-merges/<unitKey>-wm.hash (: the forked_wm_hash
# from the manifest), and session/pending-body-merges/<unitKey>-wm-baseline.yaml
# (-c: the fork-time WM snapshot); body-merge._consume_staged reads the
# hash to (a) no-op a never-diverged orphan instead of merging it as if
# divergent, and (b) combined with its already-merged set, close the
# cleanup/generalize-down double-merge window -- and reads the BASELINE to do a
# true 3-way delta so a counter the worker never touched is not summed in twice.
# Without this baseline copy the reducer's 3-way branch has no producer and is
# dead code, so the two MUST ship together. body-merge.py consumes+deletes all
# three. The -wm.hash / -wm-baseline.yaml suffixes mirror body-merge.py
# _STAGED_HASH_SUFFIX / _STAGED_BASELINE_SUFFIX (bash/python boundary -- kept in
# sync by hand). -wm-baseline.yaml is deliberately NOT matched by body-merge's
# `*-wm.yaml` drain glob, so it can never be drained as if it were a staged WM.
# IRREDUCIBLY LOCAL: body_state + forked_wm_hash read via grep + bash
# param-expansion, no python3.
#
#  — WHERE THESE FILES END UP IS NO LONGER WHERE THIS FUNCTION PUTS
# THEM. Staging stays in `session/pending-body-merges/` here because this
# function has no `_paths.sh` (it hand-mirrors AGENTS_PARENT_DIR as $_APD) and
# resolving WORLD_DIR in bash would be a third reimplementation of the
# env->conf->fallback chain. But a PUSH from the agent tree is refused
# NoClaimError on any box without the live runner claim -- which is every
# worker box, i.e. exactly where dead Bodies are reaped. So the `push-staged`
# subprocess below COPIES the triple to the claim-exempt world-rooted
# `world/body-staged-wm/<agent>/` first and pushes from there
# (body-manifest.py::relocate_legacy_staging). A local write is never fenced;
# only the store PUT is. Do NOT "simplify" by making the push read this
# directory again -- that reinstates the stranding, and because
# push_staged_files skips absent files and returns True, it would do so
# SILENTLY, with the `||` warning below never firing.
_preserve_unmerged_body_wm() {
    local _BA="$1" _SD="$2" _SID="$3"
    local _WMF="$_SD/working-memory.yaml"
    [ -f "$_WMF" ] || return 0  # reducer/observer never forked a WM -> nothing to preserve
    local _STATE="" _FHASH=""
    if [ -f "$_SD/body-manifest.yaml" ]; then
        _STATE=$(grep -m1 'body_state:' "$_SD/body-manifest.yaml" 2>/dev/null || true)
        _STATE="${_STATE#*:}"
        _STATE="${_STATE//[[:space:]]/}"
        _STATE="${_STATE//\"/}"
        _STATE="${_STATE//\'/}"
        _FHASH=$(grep -m1 'forked_wm_hash:' "$_SD/body-manifest.yaml" 2>/dev/null || true)
        _FHASH="${_FHASH#*:}"
        _FHASH="${_FHASH//[[:space:]]/}"
        _FHASH="${_FHASH//\"/}"
        _FHASH="${_FHASH//\'/}"
    fi
    local _STAGE_DIR
    _STAGE_DIR="$(_agent_dir "$_BA")/session/pending-body-merges"
    # : the capture-eviction ARCHIVE (wm_write.py append_slot copies each
    # evicted capture beside the Body WM) must leave with it, because the sweep
    # after this function otherwise deletes it. Staged BEFORE the merged return:
    # a merged Body's WM is already consolidated, but nothing ever folded its
    # archive. Not a merge input — body-merge never reads it — so it only needs to
    # land before the trigger to keep "trigger last" true of everything staged.
    local _ARCH_STAGED=""
    if [ -f "$_SD/capture-evictions-archive.jsonl" ]; then
        if mkdir -p "$_STAGE_DIR" 2>/dev/null \
           && cp "$_SD/capture-evictions-archive.jsonl" \
                 "$_STAGE_DIR/${_SID}-capture-evictions-archive.jsonl" 2>/dev/null; then
            _ARCH_STAGED=1
        fi
    fi
    if [ "$_STATE" = "merged" ]; then
        # already consolidated -> no double-merge: the WM is NOT re-staged. Only a
        # staged archive still has to leave this box (push-staged relocates it).
        if [ -n "$_ARCH_STAGED" ]; then
            $PYLAUNCH "$PROJECT_ROOT/core/scripts/body-manifest.py" push-staged \
                --sid "$_SID" --agent "$_BA" >/dev/null || \
                echo "[cleanup-stale-bindings] WARN: staged capture-eviction archive for ${_SID} was NOT pushed; it is on local disk only" >&2
        fi
        return 0
    fi
    mkdir -p "$_STAGE_DIR" 2>/dev/null || return 0
    # ORDER IS LOAD-BEARING: SIDECARS FIRST, TRIGGER LAST (-c fresh-eyes).
    # body-merge._consume_staged globs `*-wm.yaml` -- so the WM file is the
    # CONSUMER'S TRIGGER, and every sidecar must already exist when it appears.
    # Writing the WM first opens a window where a concurrent generalize_down sees
    # the WM without its sidecars and SILENTLY takes a degraded path: no baseline
    # -> 2-way union+SUM (the counter double-count this goal exists to remove); no
    # hash -> guard 2's no-op short-circuit is skipped and a never-diverged orphan
    # merges as if divergent. Both degraded paths are LEGITIMATE for a genuinely
    # sidecar-less staging, so nothing distinguishes "never staged" from "not
    # copied yet" -- no error, no log, wrong number. Writing the trigger LAST makes
    # the WM's presence imply its sidecars' presence.
    #
    # Stage the fork-time BASELINE when the Body wrote one (-b). It is the
    # 3-way-delta common ancestor; without it the reducer falls back to 2-way
    # union+SUM, which double-counts counters. Same contract as
    # close_body_on_genuine -- the '-wm-baseline.yaml' suffix deliberately does NOT
    # match body-merge's '*-wm.yaml' glob, so it cannot be mis-consumed as a Body
    # WM. Absent is NORMAL and must stay silent: a pre- fork, or a
    # crash-preserve that never captured one, has no baseline and is exactly the
    # case body-merge's retained 2-way fallback exists to serve.
    if [ -f "$_SD/forked-wm-baseline.yaml" ]; then
        cp "$_SD/forked-wm-baseline.yaml" \
           "$_STAGE_DIR/${_SID}-wm-baseline.yaml" 2>/dev/null || true
    fi
    # Stage the forked_wm_hash only when it is a real value. A reducer/observer's
    # null hash never reaches here (no WM file above); a worker fork always sets it.
    if [ -n "$_FHASH" ] && [ "$_FHASH" != "null" ]; then
        printf '%s' "$_FHASH" > "$_STAGE_DIR/${_SID}-wm.hash" 2>/dev/null || true
    fi
    # TRIGGER LAST -- see the ordering note above. Best-effort like the sidecars:
    # a Body dir being reaped must never fail the sweep.
    cp "$_WMF" "$_STAGE_DIR/${_SID}-wm.yaml" 2>/dev/null || true
    # EXPLICIT push, AFTER the trigger (-b FIX 2, re-ordered by the
    # -c merge so the push carries a COMPLETE staging set rather than a
    # sidecar-only one). Staging alone strands the WM on a box holding no DDB
    # claim -- H4a makes _owned_agents() return the empty set, so the periodic
    # sweep AND owncloud-flush both push zero agent dirs. This is the one place
    # this IRREDUCIBLY LOCAL function spends a python3 subprocess, and only on the
    # rare path: the `[ -f "$_WMF" ]` guard above already returned for every Body
    # that never forked a WM, so the common sweep is unaffected. stderr is
    # deliberately NOT silenced -- its diagnostic is the only signal that a Body's
    # WM failed to reach the reducer.
    $PYLAUNCH "$PROJECT_ROOT/core/scripts/body-manifest.py" push-staged \
        --sid "$_SID" --agent "$_BA" >/dev/null || \
        echo "[cleanup-stale-bindings] WARN: staged Body WM set for ${_SID} (WM, sidecars, eviction archive) was NOT fully pushed; it is on local disk only" >&2
}

# WHO swept (). The receipt's `sid:` is the SWEPT session's, and both
# callers discard this script's output, so a sweep of a live session could not
# say whose hook ran it. Cut to a log-safe charset: the values reach a
# line-oriented log and a receipt. Set before the legacy sweep, which also needs
# the caller's session ().
_STALE_CALLER="${CLEANUP_STALE_CALLER:-unknown}"
_STALE_CALLER="${_STALE_CALLER//[^A-Za-z0-9._-]/_}"
_STALE_CALLER_SID="${CLEANUP_STALE_CALLER_SID:-unknown}"
_STALE_CALLER_SID="${_STALE_CALLER_SID//[^A-Za-z0-9._-]/_}"

# True when $1 is the session whose hook called this sweep. That session is alive
# by definition, so no loop below touches its binding or its dir ().
# Cut to the same charset as the caller's value; an unnamed caller matches nothing.
_is_caller_sid() {
    [ "$_STALE_CALLER_SID" != "unknown" ] && [ "${1//[^A-Za-z0-9._-]/_}" = "$_STALE_CALLER_SID" ]
}

# Legacy sweep: .active-agent-<SID> at PROJECT_ROOT (pre-Phase-2.6).
for _AF in "$PROJECT_ROOT"/.active-agent-*; do
    [ -f "$_AF" ] || continue
    _is_caller_sid "${_AF##*/.active-agent-}" && continue
    [ -z "$(find "$_AF" -maxdepth 0 -mmin +1440 2>/dev/null)" ] && continue
    _BA=$(cat "$_AF" 2>/dev/null | tr -d '\r\n')
    [ -n "$_BA" ] || { rm -f "$_AF"; continue; }
    _BIND_SID="${_AF##*/.active-agent-}"
    if _should_delete_binding "$_BA" "$_BIND_SID"; then
        rm -f "$_AF"
    fi
done

# ─── Session-dir move-aside () ────────────────────────────────────
# The sweep below MOVES a stale session dir out of the sessions tree and never
# deletes it where it stands; _reap_stale_sessions deletes it from the
# quarantine after _STALE_KEEP_DAYS. Why: the OBSERVER-MODE NOTE at the top
# (an idle open session reads as dead), and archive-before-delete (this sweep
# runs from OTHER sessions, so it is not an owner cleaning its own scratch).
#
# core/logs/ is gitignored, outside every synced root, and on the same volume
# as agents/, so the move is one rename: a dir is either still in place or
# fully moved, with the RECEIPT written into it first. An entry's age in the
# quarantine is its dir's mtime, which that receipt write sets; a person
# working inside an entry restarts its clock, the safe direction. The move adds
# 9 characters to every path (agents/<a>/sessions/<sid>/ becomes
# core/logs/stale-sessions/<a>.<sid>/); the deepest session path measured on
# desktop-host 2026-10-22 was 196 characters, so 205, under Windows' 260.
_STALE_ROOT="$PROJECT_ROOT/core/logs/stale-sessions"
_STALE_LOG="$PROJECT_ROOT/core/logs/stale-session-sweep.log"
_STALE_RECEIPT="RECEIPT.stale-session-sweep.txt"
_STALE_KEEP_DAYS=7

# Neither caller surfaces this script's stdout or stderr (see the inert flag
# below), so this log is the only record a reader can check. Every line ends
# with the caller, the moved line included.
_stale_log() {
    mkdir -p "$PROJECT_ROOT/core/logs" 2>/dev/null
    printf '%s %s [by %s, session %s]\n' "$(date +%Y-%m-%dT%H:%M:%S)" "$*" \
        "$_STALE_CALLER" "$_STALE_CALLER_SID" >> "$_STALE_LOG" 2>/dev/null || true
}

# Move session dir $2 (agent $1, SID $3) to the quarantine. Returns non-zero,
# with the dir left where it is, when the receipt or the move fails.
_quarantine_session_dir() {
    local _BA="$1" _SD="$2" _SID="$3" _TO _N
    _TO="$_STALE_ROOT/$_BA.$_SID"
    [ -e "$_TO" ] && _TO="$_TO.$(date +%Y%m%dT%H%M%S)"
    if ! mkdir -p "$_STALE_ROOT" 2>/dev/null; then
        _stale_log "kept $_SD: cannot create $_STALE_ROOT"; return 1
    fi
    _N="$(cd "$_SD" && find . -type f | wc -l | tr -d ' ')"
    if ! {
        printf 'what: a session dir moved aside by cleanup-stale-bindings.sh (g-115-12044)\n'
        printf 'when: %s\nagent: %s\nsid: %s\nfrom: %s\nto: %s\n' \
            "$(date +%Y-%m-%dT%H:%M:%S)" "$_BA" "$_SID" "$_SD" "$_TO"
        printf 'swept by: %s, session %s\n' "$_STALE_CALLER" "$_STALE_CALLER_SID"
        printf 'why: no file in it changed for 24h, running-session-id does not name it, and the runner heartbeat is stale or absent\n'
        printf 'deleted: %s days after the move, by the same sweep, which first logs every RECEIPT in it, with size and sha256, to %s\n' \
            "$_STALE_KEEP_DAYS" "$_STALE_LOG"
        printf 'restore: only while the session is still open: mv "%s" "%s", then delete this file. An ended session put back there is moved aside again by the next sweep.\n' \
            "$_TO" "$_SD"
        printf 'restore, worker Body: if its body_state now reads closed-stale (the sweep stamped it in the manifest and in the carrier body-heartbeat-%s.json, and the mv does not undo that), also run: bash core/scripts/body-manifest.sh set-state --sid %s --agent %s active\n' \
            "$_SID" "$_SID" "$_BA"
        printf 'files: %s\n' "$_N"
        (cd "$_SD" && find . -type f ! -path "./$_STALE_RECEIPT") | sed 's|^\./|  |'
    } > "$_SD/$_STALE_RECEIPT" 2>/dev/null; then
        rm -f "$_SD/$_STALE_RECEIPT"
        _stale_log "kept $_SD: cannot write its receipt"; return 1
    fi
    if ! mv -- "$_SD" "$_TO" 2>/dev/null; then
        rm -f "$_SD/$_STALE_RECEIPT"
        _stale_log "kept $_SD: moving it to $_TO failed"; return 1
    fi
    _stale_log "moved $_SD to $_TO ($_N files)"
}

# Delete quarantine entries older than _STALE_KEEP_DAYS. Every RECEIPT /
# RECEIPT.* file in one is logged with its size and sha256 first, so no receipt
# goes without a record (); an entry whose receipts cannot all be
# listed or hashed is kept. Receipts count at ANY depth, because sessions keep
# them inside scratch/; the name test is temp-drain-purge.sh's
# _has_archive_receipt (-iname 'RECEIPT' -o -iname 'RECEIPT.*').
_reap_stale_sessions() {
    local _E _F _L _SZ _SUM _bad _any
    for _any in "$_STALE_ROOT"/*; do break; done
    [ -e "${_any:-}" ] || return 0      # no quarantine, or an empty one: no spawn
    while IFS= read -r _E; do
        case "$_E" in "$_STALE_ROOT"/?*) ;; *) continue ;; esac
        if ! _L="$(find "$_E" -type f \( -iname 'RECEIPT' -o -iname 'RECEIPT.*' \) 2>/dev/null)"; then
            _stale_log "kept ${_E##*/}: its receipts could not all be listed"; continue
        fi
        _bad=""
        while IFS= read -r _F; do
            [ -n "$_F" ] && [ "$_F" != "$_E/$_STALE_RECEIPT" ] || continue
            if _SZ="$(wc -c < "$_F" 2>/dev/null)" && _SUM="$(sha256sum < "$_F" 2>/dev/null)"; then
                _stale_log "receipt ${_E##*/}/${_F#"$_E"/} size ${_SZ//[[:space:]]/} sha256 ${_SUM%% *}"
            else
                _bad=1
            fi
        done <<< "$_L"
        if [ -n "$_bad" ]; then
            _stale_log "kept ${_E##*/}: a receipt in it could not be read"; continue
        fi
        if rm -rf -- "$_E" 2>/dev/null && [ ! -e "$_E" ]; then
            _stale_log "deleted ${_E##*/}: moved aside more than ${_STALE_KEEP_DAYS} days ago"
        else
            _stale_log "could not fully delete ${_E##*/}; what is left is retried once it is ${_STALE_KEEP_DAYS} days old again"
        fi
    done < <(find "$_STALE_ROOT" -mindepth 1 -maxdepth 1 -type d -mmin +$((_STALE_KEEP_DAYS * 1440)) 2>/dev/null)
}

# Phase 2.6 sweep: agents/<name>/sessions/<sid>/binding.yaml.
# Same 3-signal predicate. On a match the entire per-session dir is moved
# aside (_quarantine_session_dir), so co-located scratch / iteration-checkpoint
# / watchdog-prev-state crumbs leave the sessions tree with it, and come back
# with it if a person restores it.
for _ASR in "$(_agents_root)"/*; do
    [ -d "$_ASR" ] || continue
    _BA="${_ASR##*/}"
    [ -d "$_ASR/$_SDN" ] || continue
    for _SD in "$_ASR/$_SDN"/*; do
        [ -d "$_SD" ] || continue
        # The session whose hook called this sweep is alive by definition, and its
        # files can say otherwise (: an idle assistant session resumed
        # after 24 h swept itself at SessionStart). Skipped before the admission
        # check and the activity probe, neither of which a live caller needs.
        _is_caller_sid "${_SD##*/}" && continue
        _BFILE="$_SD/binding.yaml"
        # ADMISSION, not predicate (). This check decides which dirs
        # REACH the 3-signal predicate below; it is not itself a liveness signal.
        # Keep that distinction — the header's "DO NOT WEAKEN BACK to a
        # single-signal check" governs signals 0/1/2/3, all of which still run
        # unchanged on everything admitted here.
        #
        # WAS: `[ -f "$_BFILE" ] || continue` — a bare existence test. A
        # per-session dir whose binding.yaml is GONE but whose other artifacts
        # remain was skipped on EVERY sweep, permanently, because it never got
        # as far as the predicate that would have reaped it. Measured on a fleet box
        # 2026-08-06: agents/bravo/sessions/aae8287f-… survived 29 days (702h)
        # holding only body-manifest.yaml + session-summary.yaml, with all three
        # reap signals firing the whole time.
        #
        # THE HARM IS NOT DISK. The surviving body-manifest.yaml reads
        # role=reducer, body_state=active — so during a fleet fresh-eyes sweep an
        # orphan presents as a stale ACTIVE REDUCER body for an agent that does
        # not live on that box, indistinguishable at a glance from the real
        # 3-reducer incident of 2026-08-05. Orphaned manifests manufacture false
        # anomalies in exactly the audits that matter most, and ruling one out
        # costs real triage time. (Nothing globs manifests for ROLE decisions —
        # role is derived locally from the forked per-session WM, guard-2445 —
        # so the cost is misleading humans and audits, not misrouting the loop.)
        #
        # WHY session-summary.yaml IS THE ADMISSION TICKET, and why it is a
        # STRONGER signal than the predicate it admits to: every writer of that
        # file writes it at session CLOSE and nowhere else — graceful-stop D6.5
        # via session-summary-write.py, and the zak-code SessionEnd hook
        # (zakcode-session-end-hook.sh, "Mode 1 Step 2.5, always"). Two
        # independent writers, both terminal. binding.yaml is written at ENTRY;
        # a summary therefore cannot precede a binding in a live session, so
        # "summary present AND binding absent" is proof the Body ran to a clean
        # exit and something later removed its binding. That is a CLOSURE proof,
        # which the 3-signal predicate only ever infers.
        #
        # The mid-creation race stays covered without special-casing: the 24h
        # per-session-activity check below still runs on everything admitted
        # here, before any delete.
        #
        # DELIBERATELY NOT WIDENED to every binding-less dir. The abrupt-death
        # shape (binding gone, no summary) carries no closure proof, and the risk
        # asymmetry in the header is one-directional — over-sweeping moves a
        # live session dir aside, co-located checkpoint and scratch included, while
        # under-sweeping merely leaves cruft for 's lane. When in
        # doubt, leave it. The inverse residual (binding PRESENT, nothing else
        # written) is the separate one named at the mtime check below.
        if [ ! -f "$_BFILE" ]; then
            [ -f "$_SD/session-summary.yaml" ] || continue
        fi
        # Signal 1 — PER-SESSION ACTIVITY (). WAS: binding.yaml mtime
        # alone. binding.yaml is written ONCE by /start and never touched again,
        # so its mtime is the session START time, not session ACTIVITY. For an
        # observer session that is exactly wrong: signals 2 and 3 are
        # observer-mode-blind (see the OBSERVER-MODE NOTE at the top), so mtime is
        # the sole protection, and it expires at 24h no matter how hard the
        # session is working. On a box where two agents are BOTH resident the
        # caller's `touch -c` does not help either — it refreshes only its OWN
        # binding, never a co-resident partner's.
        #
        # Test the NEWEST FILE anywhere in the per-session dir instead. The
        # tool-call hooks write into it in EVERY mode: heartbeat-tick.sh touches
        # body-heartbeat on each tool call (a closed Body skips it), and the Read
        # recorder appends body-context-reads.txt. So a session doing anything
        # keeps a file fresh — a per-session signal, not a per-agent one, and
        # purely local (no network read; the IRREDUCIBLY LOCAL annotation holds).
        # Scratch moved to temp/scratch/<SID>/ and is not part of this signal.
        #
        # `-type f` IS LOAD-BEARING: a directory's mtime is refreshed by entry
        # create/delete (and by mkdir at fixture-setup time), so matching the dir
        # itself would keep nearly everything and flips scenario 2 of
        # test-cleanup-stale-bindings-residency.sh into a false keep.
        #
        # Strictly MORE conservative than the old check — it keeps a superset —
        # which is the sanctioned direction per the risk asymmetry above:
        # over-sweeping moves a live session dir aside, under-sweeping merely leaves
        # a stale dir for 's lane to reap.
        #
        # RESIDUAL, stated rather than papered over: a session that writes NOTHING
        # into its own dir still presents only binding.yaml and stays invisible.
        # Closing that needs a session-side cadence touch (the goal's second
        # suggested shape) and is deliberately NOT built here.
        # : find's EXIT STATUS is part of the verdict. A find that fails
        # (a spawn failure under load, a signal, an unreadable dir) can print nothing,
        # exactly as an idle dir does, and here that empty output released the move
        # of a LIVE session dir (2026-10-29: 5,240 files, the newest 12 s old). Output
        # is activity whatever the status. EMPTY output means idle only when find
        # exited 0; with any other status the dir is kept and the log says so
        # (guard-7170: a probe whose zero authorizes an irreversible step fails
        # closed).
        #
        # `-print -quit`: activity needs ONE recent file, so the probe stops at the
        # first. Without it find listed every recent file and walked every dir to do
        # so. Measured 2026-11-05 on a Windows fleet box: this line cost 94 s of the
        # sweep's 106 s (one 159,301-file session scratch took 75 s alone), which put
        # session-save-id, and with it every SessionStart, past the 95 s hook timeout
        # on every start for three days. The stop must happen inside find: a
        # `| head -1` does not bound it, because $(...) waits for the whole pipeline
        # (rb-11420). An idle dir is still walked in full, which proving it idle
        # takes, and the exit-status rule above is unchanged.
        _ACT_RC=0
        _ACT_OUT=$(find "$_SD" -type f -mmin -1440 -print -quit 2>/dev/null) || _ACT_RC=$?
        [ -n "$_ACT_OUT" ] && continue
        if [ "$_ACT_RC" -ne 0 ]; then
            _stale_log "kept $_SD: its activity probe (find) exited $_ACT_RC, so idle is not proven"
            continue
        fi
        _BIND_SID="${_SD##*/}"
        if _should_delete_binding "$_BA" "$_BIND_SID"; then
            _preserve_unmerged_body_wm "$_BA" "$_SD" "$_BIND_SID"
            # Stamp the Body CLOSED before its dir goes ( item c).
            # NOT for the manifest's sake -- that file is inside $_SD and about
            # to leave with it, so closing it is pointless. The load-bearing effect
            # is the CARRIER MIRROR in session/ (singular, syncable), which
            # SURVIVES the move-aside and is what worker_stall.py actually reads.
            # Without this, every reap mints a permanent orphan carrier reading
            # `active` that the stall probe counts as a live stall forever
            # (measured: 78777e3c and a7fe3fd4 on a fleet box, which unit 1 correctly
            # noted have "no manifest left to close").
            #
            # Safe by three properties of close_body_late, each read from its
            # source rather than assumed: it NEVER deletes (its docstring: "the
            # session dir, its WM and its baseline all stay"); it returns
            # 'not-active' for a parked Body, so a late close can never convert
            # a RESUMABLE park into a close (); and where the carrier
            # push is fenced it degrades to 'marked-push-failed' rather than
            # erroring, so a worker box lands a no-op instead of a failure.
            #
            # Ordered AFTER _preserve deliberately: that is the proven
            # learning-preservation path and its trigger-last staging must not
            # be re-ordered. The manifest guard keeps this off the common path,
            # the same way the `[ -f "$_WMF" ]` guard does inside _preserve --
            # a reader/assistant session dir has no manifest and needs no
            # subprocess to tell us so.
            #  unit 23: this guard is a COST guard — a reader or
            # assistant session dir has no manifest and needs no subprocess to
            # say so — but it ALSO skipped the one population that still
            # alerts. The manifest lives inside $_SD and dies with it; the
            # CARRIER lives in session/ (singular), survives the move-aside, and is
            # what worker_stall actually reads. So a session whose manifest was
            # already gone got no carrier repair at all, which is exactly unit
            # 1's own "no manifest left to close" note (78777e3c, a7fe3fd4 on
            # a fleet box) and the 3 `active` orphans measured on another box 2026-09-12.
            # Widening to EITHER file reaches close-body-late's carrier-
            # reconcile path while keeping the cost intent: a non-Body session
            # has neither file, so it still spawns nothing.
            if [ -f "$_SD/body-manifest.yaml" ] || \
               [ -f "$(_agent_dir "$_BA")/session/body-heartbeat-${_BIND_SID}.json" ]; then
                # READ THE VERDICT, not the rc: the handler is `print(...)` and
                # exits 0 on EVERY outcome, so the `||` arm below is unreachable
                # on its own (guard-5501, measured unit 26). A `*-push-failed`
                # verdict means the carrier repair was written locally and
                # REFUSED delivery — the steady state on a box that does not
                # hold this agent's runner claim — which used to be reported as
                # success. Substring test, never equality: the suffix rides on
                # whichever base verdict the manifest state produced.
                _CBL_OUT="$($PYLAUNCH "$PROJECT_ROOT/core/scripts/body-manifest.py" close-body-late \
                    --sid "$_BIND_SID" --agent "$_BA" 2>/dev/null)" || \
                    echo "[cleanup-stale-bindings] WARN: late close failed for ${_BIND_SID}; its carrier may still read active" >&2
                # `marked-push-failed` matches too, and SHOULD: its own docstring
                # says that string exists so a silent transport failure is
                # visible rather than reading as success, and until now no
                # caller ever read it. Same failure, one verdict earlier.
                case "$_CBL_OUT" in
                    *-push-failed) echo "[cleanup-stale-bindings] WARN: ${_BIND_SID} (${_BA}) closed LOCALLY but its push did NOT reach peers (${_CBL_OUT}); peers keep reading the old state and nothing retries" >&2 ;;
                esac
            fi
            _quarantine_session_dir "$_BA" "$_SD" "$_BIND_SID"
        fi
    done
done
_reap_stale_sessions

# ─── Orphan-carrier reconcile pass ( unit 25) ──────────────────────
# The sweep above iterates SESSION DIRS, so it can only repair a carrier whose
# dir still exists at reap time. A carrier whose dir is ALREADY gone is never
# revisited by it — and that is the steady state, because the carrier lives in
# session/ (singular) and deliberately SURVIVES the move-aside. Measured on a fleet box
# 2026-09-12: 3 carriers reading `active` with no session dir, the oldest 20
# days, all three permanently invisible to the loop above while the stall probe
# counted each as a live stall. unit 24 taught close_body_late to repair them and
# then asked six other boxes to hand-run a loop; a sweep whose only call site is
# a board post is indistinguishable from one that never runs
# (reclaim-routed-work.md), so this is that call site.
#
# WHY HERE: this script already runs on every box from both session hooks and
# already owns the residency
# predicate. The repair must land on the box holding that agent's live runner
# claim — the  carve-out exempts only a session's OWN sid, so a
# foreign-sid push is refused `no_claim` from anywhere else, correctly, because
# that is the peer-clobber gate. A RESIDENT agent on its claim-holding box is
# precisely the case where the ownership consult never fires and the push lands.
#
# COST: one `[ -d ]` per carrier, ONE find and ONE grep per resident agent with
# an orphan, and a second find plus python ONLY for a carrier that genuinely
# reads `active`.
# CORRECTED 2026-11-05 (): this said the steady state spawns nothing.
# It spawned a find and a grep for EVERY carrier with no session dir, and a
# reconciled carrier is never deleted, so the cost grew with the pile: 72
# carriers took about 9 s of every session start and every turn-end on a Windows
# desktop, where one spawn costs tens of milliseconds. The find and the grep now
# run once per agent, over all its carriers, the first time an orphan turns up,
# and each carrier is looked up in their output. Both lists are read at that one
# moment, so a carrier they let through has its freshness asked again, alone,
# just before the reconcile: a write that lands during the pass is still refused,
# as it was when every carrier ran its own find. An agent whose carriers all have
# live dirs still spawns nothing.
for _ASR in "$(_agents_root)"/*; do
    [ -d "$_ASR" ] || continue
    _CA="${_ASR##*/}"
    _has_residency_marker "$_CA" || continue          # Signal 0, same gate as above
    _HB_SCANNED=0
    for _HB in "$_ASR/session"/body-heartbeat-*.json; do
        [ -f "$_HB" ] || continue
        _HB_SID="${_HB##*/body-heartbeat-}"; _HB_SID="${_HB_SID%.json}"
        # A carrier whose session dir still exists belongs to a live or parked
        # Body — that is the sweep above's business, never this pass's.
        [ -d "$_ASR/$_SDN/$_HB_SID" ] && continue
        if [ "$_HB_SCANNED" = 0 ]; then
            # Both lists are newline-framed, so a carrier matches only as a whole
            # line. find and grep print each path exactly as the glob above spells it.
            _HB_FRESH=$'\n'"$(find "$_ASR/session" -maxdepth 1 -name 'body-heartbeat-*.json' -mmin -60 -print 2>/dev/null)"$'\n'
            _HB_ACTIVE=$'\n'"$(grep -lE '"body_state"[[:space:]]*:[[:space:]]*"active"' "$_ASR/session"/body-heartbeat-*.json 2>/dev/null)"$'\n'
            _HB_SCANNED=1
        fi
        # FRESHNESS REFUSAL, and it is the safety gate, not an optimisation: a
        # live Body rewrites its carrier every tick, so a recently-written
        # carrier means something is still running even if its dir went missing
        # (the "over-sweeping moves a live session dir aside" hazard this script
        # warns about twice). Refuse it and let the next tick speak.
        case "$_HB_FRESH" in *$'\n'"$_HB"$'\n'*) continue ;; esac
        # Pre-filter so an already-reconciled carrier costs no subprocess. Only a
        # filter: close_body_late re-reads and no-ops on anything not `active`,
        # so a false positive costs one spawn and a wrong shape cannot mis-write.
        case "$_HB_ACTIVE" in *$'\n'"$_HB"$'\n'*) ;; *) continue ;; esac
        # The freshness gate again, at the point that acts (see COST above): the
        # list it read can be older than this carrier's last write.
        [ -n "$(find "$_HB" -mmin -60 -print -quit 2>/dev/null)" ] && continue
        # READ THE VERDICT ( unit 28). This is THE call site unit 26
        # measured: it fired on 3 carriers, every push was refused
        # `no_claim`, and it reported rc=0 with empty stdout and empty stderr —
        # because stdout went to /dev/null, stderr was folded into it, and the
        # handler exits 0 on every outcome. The local write then clears the
        # `active` pre-filter above, so this orphan is never revisited: the box
        # looks clean locally and is untouched authoritatively, FOREVER. That
        # silence is what this reads. Warning here does not repair it — only a
        # claim-holding box can (units 12/22) — but it makes the gap reportable
        # instead of invisible, which is the whole of this unit's scope.
        _CBL_OUT="$($PYLAUNCH "$PROJECT_ROOT/core/scripts/body-manifest.py" close-body-late \
            --sid "$_HB_SID" --agent "$_CA" 2>/dev/null)" || \
            echo "[cleanup-stale-bindings] WARN: orphan-carrier reconcile failed for ${_HB_SID} (${_CA}); it may still read active" >&2
        case "$_CBL_OUT" in
            *-push-failed) echo "[cleanup-stale-bindings] WARN: orphan carrier ${_HB_SID} (${_CA}) repaired LOCALLY but NOT delivered (${_CBL_OUT}); this box cannot push it (no runner claim for ${_CA}) and the local write means nothing will retry" >&2 ;;
        esac
    done
done

# ─── Structural-inertness surface () ────────────────────────────────
# "Nothing to sweep" and "Signal 0 refuses every candidate" were the SAME
# observable — exit 0, no output — which is what let the residency regression
# hide. This makes them distinguishable.
#
# TWO CHANNELS ON PURPOSE, and the file is the load-bearing one. stop-hook.sh
# invokes this script as `... 2>/dev/null || true`, and the session-start tail
# keeps its stderr only in core/logs/sessionstart-maintenance.log, which no
# monitor reads — shipping only stderr would reproduce the very invisibility this
# fixes (the guard-1680 class: a diagnostic on a channel its caller discards).
# stderr therefore serves the hand-run diagnosing case; the flag file is what
# survives the real call shape and is what a monitor should test.
#
# Self-healing and O(1): written only while inert, removed as soon as any agent
# qualifies, so it never accumulates and its mtime says whether the inertness is
# CURRENT rather than historical. Purely local — no python, no network — so the
# IRREDUCIBLY LOCAL annotation at the top still holds.
_RESIDENT_N=0
_AGENTDIR_N=0
for _ASR in "$(_agents_root)"/*; do
    [ -d "$_ASR" ] || continue
    _AGENTDIR_N=$((_AGENTDIR_N + 1))
    _has_residency_marker "${_ASR##*/}" && _RESIDENT_N=$((_RESIDENT_N + 1))
done
_INERT_FLAG="$PROJECT_ROOT/core/logs/stale-binding-sweep-inert"
if [ "$_AGENTDIR_N" -gt 0 ] && [ "$_RESIDENT_N" -eq 0 ]; then
    echo "[cleanup-stale-bindings] INERT: 0 of $_AGENTDIR_N agent dir(s) on this box carry a residency marker (local-paths.conf | session/agent-state | session/agent-mode) — Signal 0 refuses every candidate, so BOTH sweep loops are structurally disabled, not merely idle. See $_INERT_FLAG" >&2
    mkdir -p "$PROJECT_ROOT/core/logs" 2>/dev/null || true
    printf '%s inert: 0 of %s agent dir(s) carry a residency marker; both sweep loops structurally disabled (g-306-154)\n' \
        "$(date +%Y-%m-%dT%H:%M:%S)" "$_AGENTDIR_N" > "$_INERT_FLAG" 2>/dev/null || true
else
    rm -f "$_INERT_FLAG" 2>/dev/null || true
fi

# ─── What a person typed, after 24 h () ───────────────────────────
# A session's log of typed messages drops its old rows when the next message comes.
# Where nobody writes again they go here, in open and in moved-aside session dirs.
# Relative paths: a Windows Python cannot open this shell's own spelling of an absolute one.
if [ -f "$SCRIPT_DIR/_owner_prompt.py" ] && cd "$PROJECT_ROOT"; then
    _TYPED="$(find "${_APD:-.}"/*/"$_SDN" core/logs/stale-sessions -mindepth 2 -maxdepth 2 -name owner-prompts.jsonl -type f 2>/dev/null)"
    [ -z "$_TYPED" ] || printf '%s\n' "$_TYPED" | $PYLAUNCH "$SCRIPT_DIR/_owner_prompt.py" 2>/dev/null || true
fi

# ─── bash-inject sentinel sweep (plan v1 step 0.3, 2026-05-19) ───────────────
# Companion sweep for the bash-agent-inject.py one-shot sentinels at
# core/logs/bash-inject-sentinels/<sid>. These zero-byte files track SIDs
# that hit the PreToolUse[Bash] hook without a resolvable agent binding —
# the sentinel suppresses log-line spam (one record per unique NO_AGENT SID,
# not one per Bash call). Without a sweep they accumulate forever.
#
# TTL: 24h (matches the .active-agent-* sweep above). A SID with no agent
# binding that hasn't fired the hook in 24h is functionally dead — the
# Claude Code session is no longer active, so the log-spam-prevention
# purpose has lapsed. If the SID resumes activity tomorrow it will simply
# re-create the sentinel on its next Bash call (the file is one-shot).
#
# Predicate is SIMPLER than the .active-agent sweep above: bash-inject
# sentinels have NO associated running-session-id or heartbeat (they're
# precisely the "no agent" case). The 24h mtime threshold IS the only
# signal — same conservative-on-error pattern (a SID still active today
# has touched its sentinel within the last 24h or hasn't created one yet).
_SENTINEL_DIR="$PROJECT_ROOT/core/logs/bash-inject-sentinels"
if [ -d "$_SENTINEL_DIR" ]; then
    for _S in "$_SENTINEL_DIR"/*; do
        [ -f "$_S" ] || continue
        [ -z "$(find "$_S" -maxdepth 0 -mmin +1440 2>/dev/null)" ] && continue
        rm -f "$_S"
    done
fi

# ─── Legacy-location bash-inject sentinels at PROJECT_ROOT ───────────────────
# Pre-step-0.13 (2026-05-19), bash-agent-inject.py wrote sentinels to
# `PROJECT_ROOT/.bash-inject-no-binding-<sid>`. Any stragglers from before
# the relocation get swept here on the same 24h TTL — eventually they all
# expire and this loop can be retired (target: Phase 1 deletion after a
# week of zero legacy stragglers observed).
for _S in "$PROJECT_ROOT"/.bash-inject-no-binding-*; do
    [ -f "$_S" ] || continue
    [ -z "$(find "$_S" -maxdepth 0 -mmin +1440 2>/dev/null)" ] && continue
    rm -f "$_S"
done
