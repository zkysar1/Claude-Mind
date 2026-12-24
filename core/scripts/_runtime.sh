#!/usr/bin/env bash
# IRREDUCIBLY LOCAL -- per-Bash-call latency budget / hook / session-state critical path. Keep local: never add MCP or remote-service indirection here (a localhost daemon hop, where already present, is the maximum).
# Layer 1 — CLIENT: HTTP client lib. See core/BOUNDARY.md.
# Shared shell helper for daemon-aware wrappers.
#
# Every daemon-backed wrapper sources this file. The contract:
#   rt_call <method> <path> [--query "k=v&..."] [--body-string "..."] [--agent NAME] [--header "K: V"] [--mutates]
#      - tries the daemon first, and starts it when nothing answers
#      - returns 0 (answered), 2 (an error reply, or a write that may have
#        landed) or 3 (still no reply)
#
# There is no direct-python fallback (.claude/rules/no-python-cli-fallback.md).
# On 3 a wrapper tries rt_try_autospawn once, then calls rt_no_daemon_error,
# which names the daemon's state on stderr and exits 1.
#
# Why bash and not python: this code is sourced by ~120 thin wrappers. Adding
# a python helper would defeat the runtime's purpose by re-paying Python
# startup on every call. Pure bash + curl keeps the cold path at ~10ms.

# Idempotency guard — _paths.sh may already have been sourced by the caller.
# MUST gate on `agent_dir` function presence (Phase 2.5.C), NOT on PROJECT_ROOT —
# some callers (retrieve.sh) set PROJECT_ROOT directly without sourcing
# _paths.sh, which previously left agent_dir undefined when rt_session_mode
# tried to call it.
if ! declare -F agent_dir >/dev/null 2>&1; then
    _RT_SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
    # shellcheck disable=SC1091
    source "$_RT_SCRIPT_DIR/_paths.sh"
    unset _RT_SCRIPT_DIR
fi

RT_DIR="${RT_DIR:-$PROJECT_ROOT/mind_api/state}"
RT_PID_FILE="${RT_PID_FILE:-$RT_DIR/daemon.pid}"
RT_PORT_FILE="${RT_PORT_FILE:-$RT_DIR/daemon.port}"
RT_PARENT_PID_FILE="${RT_PARENT_PID_FILE:-$RT_DIR/daemon.parent.pid}"
RT_SPAWN_LOG="${RT_SPAWN_LOG:-$RT_DIR/spawn.log}"

# Tunables. Override per-invocation by exporting before sourcing.
# RT_CURL_TIMEOUT must cover the worst-case request wait. History:
#   - 15→45s (2026-05-20): false-down incident where a write slowed by OneDrive
#     _atomic_write retry-storms (WinError 5 on os.replace, ~22s worst case) was
#     misread as "daemon unreachable." See rt_no_daemon_error below.
#   - 45→90s (2026-05-31, G4): the cache moved OFF OneDrive, so the OneDrive
#     retry-storm source is gone, but two post-G4 sources remain:
#       (1) cold-cache S3 refresh after a daemon (re)start — first access to a
#           large world file (3.7MB aspirations.jsonl) pays a full S3 GET+PUT
#           (~7s observed);
#       (2) 6-agent lock-queue — concurrent writes to a SHARED world file
#           serialize on a per-file lock, so a write's HTTP duration =
#           lock-wait + write, which can stack toward 45s under heavy
#           concurrency. A stacked wait tripping rc=3 would spuriously respawn
#           the busy-but-alive daemon and ORPHAN it (the orphan-accumulation
#           failure mode). 90s gives ~2x margin over the projected worst case.
#     rt_is_up keeps its separate 1s probe, so true-down detection stays fast.
#     See mind_api/docs/lodestar-rollout-status.md (G4 / daemon-stability).
RT_CURL_TIMEOUT="${RT_CURL_TIMEOUT:-90}"     # seconds per request
RT_SPAWN_WAIT_MS="${RT_SPAWN_WAIT_MS:-5000}" # max wait for spawned daemon
RT_SPAWN_POLL_MS="${RT_SPAWN_POLL_MS:-50}"   # poll interval while waiting

# Internal: write a warning to stderr ONCE per wrapper invocation. Calling
# scripts may set RT_WARNED=1 to suppress duplicate warnings.
rt_warn() {
    if [ "${RT_WARNED:-0}" != "1" ]; then
        echo "[runtime] $*" >&2
        RT_WARNED=1
    fi
}

# Convention: value-arg parsing under set -u
# ------------------------------------------
# When a wrapper accepts `--flag VALUE` pairs and runs under `set -euo pipefail`
# (which all daemon-aware wrappers do), `$2` is "unbound variable" when the
# caller passes the flag without a value. That crashes the wrapper with a
# `set -u` error before argparse can produce its canonical "expected one
# argument" message, breaking equivalence with the pre-migration CLI.
#
# Standard pattern, applied across every PR 4/5/6 wrapper:
#
#   case "$1" in
#       --my-flag)
#           VAR="${2-}"                         # ${2-} = "" when $2 is unset
#           PASSTHROUGH+=("$1" "${2-}")          # preserve for daemon passthrough
#           shift $(( $# >= 2 ? 2 : 1 ));;       # shift 2 if available, else 1
#   esac
#
# For flags that take TWO values (rare — e.g. tree-read's --child-path,
# aspirations-query's --goal-field), the shift is three-tier:
#       shift $(( $# >= 3 ? 3 : ($# >= 2 ? 2 : 1) ))
#
# The daemon then surfaces a canonical error for the empty value instead
# of bash's "$2: unbound variable".

# rt_session_mode — read <agent>/session/agent-mode without shelling out.
# Prints the mode (reader/assistant/autonomous) or empty string when:
#   - MIND_AGENT is unset (background processes, daemon-internal callers)
#   - the file doesn't exist (UNINITIALIZED agent)
# Mirrors the inline read in session-mode-get.sh and the auto-inject block
# in retrieve.sh. Single source of truth so future mode-aware wrappers
# don't re-invent the read pattern.
#
# The bound agent's dir is $AGENT_DIR from _paths.sh, which honors the
# MIND_AGENT_DIR test-only override (; UNSET in production, where
# it is byte-identical to agent_dir "$MIND_AGENT"). Re-deriving the dir here
# from the agent NAME bypassed that override, so any test running a
# mode-aware wrapper (retrieve.sh's --read-only auto-inject) read the LIVE
# agent-mode of whatever agent this box happens to bind — green on an
# autonomous box, red on an assistant/reader one, for the same tree
# (test_retrieve_commons_hook 4x red on a fleet box in assistant mode, 2026-08-16).
rt_session_mode() {
    if [ -z "${MIND_AGENT:-}" ]; then
        return 0
    fi
    local mode_file
    if [ -n "${AGENT_DIR:-}" ]; then
        mode_file="$AGENT_DIR/session/agent-mode"
    else
        mode_file="$(agent_dir "${MIND_AGENT}")/session/agent-mode"
    fi
    if [ -f "$mode_file" ]; then
        tr -d '[:space:]' < "$mode_file" 2>/dev/null || true
    fi
}

# rt_url_encode <value>
# Percent-encode a string for safe inclusion in a URL query parameter.
# Pure bash; no subprocess. Uses RFC 3986 unreserved characters.
rt_url_encode() {
    local LC_ALL=C
    local str="$1"
    local out=""
    local i ch
    for (( i=0; i<${#str}; i++ )); do
        ch="${str:i:1}"
        case "$ch" in
            [a-zA-Z0-9.~_-]) out+="$ch" ;;
            *) printf -v out '%s%%%02X' "$out" "'$ch" ;;
        esac
    done
    printf '%s' "$out"
}

# rt_judge_provenance — resolve the CALLER's judge identity into
# RT_JUDGE_MODEL / RT_JUDGE_HARNESS (exported; empty when unresolvable).
#
# Judge provenance is a property of the process running the LLM judgment, and
# that process is the caller — never the long-lived daemon that performs the
# write. The daemon inherits the environment of whichever session spawned it
# and holds it for its whole lifetime, so an environment read inside the writer
# reports one arbitrary session's values for every agent's request: not missing,
# systematically wrong, and authoritative-looking (guard-2480). Wrappers call
# this and forward the result in the request body; the writer normalizes what it
# is given and never consults its own environment ().
#
# Empty is deliberate and load-bearing — the writer maps empty to "unknown",
# which records that the value is absent rather than inventing one (guard-2086).
rt_judge_provenance() {
    RT_JUDGE_MODEL="${MIND_JUDGE_MODEL:-}"
    if [ -n "${CLAUDECODE:-}" ]; then
        RT_JUDGE_HARNESS="claude-code"
    elif [ -n "${ZAKCODE_MODEL:-}${ZAKCODE_SESSION:-}" ]; then
        RT_JUDGE_HARNESS="zakcode"
    else
        RT_JUDGE_HARNESS=""
    fi
    export RT_JUDGE_MODEL RT_JUDGE_HARNESS
}

# rt_port — print the daemon's port, or empty string if not running.
rt_port() {
    local __rt_port
    _rt_port_into __rt_port || return 1
    printf '%s' "$__rt_port"
}

# _rt_port_into <var> — set <var> to what rt_port prints, in this shell. Every
# daemon call reads the port, so this spawns no process (it was a tr) and
# makes no $( ) fork of its own.
_rt_port_into() {
    printf -v "$1" '%s' ""
    [ -f "$RT_PORT_FILE" ] || return 0
    local __rt_p
    __rt_p="$(<"$RT_PORT_FILE")" || return 1
    printf -v "$1" '%s' "${__rt_p//[[:space:]]/}"
}

# rt_base_url — return the daemon's base URL, or empty.
rt_base_url() {
    local port
    _rt_port_into port
    [ -n "$port" ] || return 0
    echo "http://127.0.0.1:${port}"
}

# rt_is_up — fast probe. Returns 0 if a daemon answers /v1/admin/health.
rt_is_up() {
    local base
    base="$(rt_base_url)"
    [ -n "$base" ] || return 1
    # --max-time 1: don't hang the wrapper if the daemon is wedged.
    # --fail: nonzero on HTTP 4xx/5xx, so a bad daemon counts as down.
    _rt_health_curl -s -f --max-time 1 "$base/v1/admin/health" >/dev/null 2>&1
}

# rt_check_staleness — warn ONCE per shell when the running daemon's git SHA
# differs from on-disk HEAD AND the daemon's CODE SURFACE actually changed
# between the two (core/scripts/mind-api-code-changed.sh — mind_api/src/** or
# core/scripts/_*.py). Closes the  incident class where an old
# daemon serves stale routes after a framework PR lands, WITHOUT the
# false-positive churn where a docs/world/meta-only commit moves HEAD but
# leaves the daemon's loaded code current (the user-flagged "restart for
# every change in the broad directory" anti-goal). Output is a single
# stderr line; never fails the caller. ESCALATION ( Change 1): on
# a genuine daemon-code mismatch ALSO sets RT_STALENESS_RESTART_PENDING=1 so
# the next rt_ensure_running call recycles the stale process (one-shot per
# shell via RT_STALENESS_RESTARTED). Skipped (fail-open) when:
#   - not in a git repo (rt_on_disk_sha returns empty)
#   - the daemon predates this check (response lacks git_head_sha field)
#   - the field is null (read_git_head_sha returned None at startup)
rt_check_staleness() {
    [ "${RT_STALENESS_WARNED:-0}" = "1" ] && return 0
    local base
    base="$(rt_base_url)"
    [ -n "$base" ] || return 0
    local on_disk
    on_disk="$(rt_on_disk_sha)" || return 0
    [ -n "$on_disk" ] || return 0
    local response
    response=$(_rt_health_curl -s -f --max-time 1 "$base/v1/admin/health" 2>/dev/null) || return 0
    # Field-presence check FIRST. Without it, the pure-bash extract below
    # silently turns a missing field into garbage (running_sha = "{ok:true")
    # and false-warns. Bash `${var#pattern}` returns var unchanged when
    # pattern does not match — same trap. Older daemons (pre-this-fix) hit
    # this path; treat them as "can't compare" and stay silent.
    case "$response" in
        *'"git_head_sha"'*) ;;
        *) return 0;;
    esac
    # Pure-bash JSON field extract — avoids spawning python on every wrapper call.
    local running_sha="${response#*\"git_head_sha\":}"
    running_sha="${running_sha%%,*}"
    running_sha="${running_sha%%\}*}"
    running_sha="${running_sha//\"/}"
    running_sha="${running_sha// /}"
    if [ -z "$running_sha" ] || [ "$running_sha" = "null" ]; then
        return 0
    fi
    if [ "$running_sha" != "$on_disk" ]; then
        # The cheap `!=` is the fast pre-filter: in the daemon-fresh steady
        # state running_sha == on_disk and we never reach here, so the
        # subprocess below is paid ONLY in the already-stale window — never
        # on the hot path. Now ask the PRECISE question: did the daemon's
        # code surface actually change between what it loaded (running_sha)
        # and HEAD? A docs/world/meta/*.sh-only commit moves HEAD but leaves
        # the daemon current — warning + recycling it then is exactly the
        # churn the user flagged. SINGLE SOURCE OF TRUTH for the boundary is
        # mind-api-code-changed.sh (also the post-commit hook's predicate); it
        # fails toward "changed" (exit 0) on any git error, so an
        # unresolvable running_sha still arms the restart (never serve stale
        # code). Do NOT inline the pathspec here — keep it in the one script.
        # CRITICAL — resolve the sibling script via BASH_SOURCE, NOT
        # PROJECT_ROOT. Callers can pre-export PROJECT_ROOT (test harnesses
        # do this to skip _paths.sh's agent-binding side effects) at values
        # other than the true repo root; depending on it here would break
        # silently — `if bash <wrong-path>; then` evaluates false (rc 127)
        # and the staleness arming is suppressed with no diagnostic. Same
        # pure-bash dirname idiom this file's top-of-source guard uses.
        # B1: verdict cache. The (running_sha, on_disk) pair deterministically
        # decides restart-vs-not, yet in the stale window EVERY wrapper call
        # (each a fresh shell) re-ran the git diff below -> git contention +
        # the restart-churn the 6-agent soak surfaced. Cache the verdict keyed
        # on the exact pair: a new commit (on_disk moves) or a daemon restart
        # (running_sha moves) invalidates by key mismatch. Conservative — an
        # absent/malformed cache, or any key mismatch, recomputes; a hit is a
        # deterministic function of the key, so it can never mask a genuine
        # stale-code state (the never-serve-stale invariant holds).
        local _sv_cache="" _sv_key="$running_sha $on_disk" _sv=""
        [ -n "${RT_DIR:-}" ] && _sv_cache="$RT_DIR/staleness-verdict"
        if [ -n "$_sv_cache" ] && [ -r "$_sv_cache" ]; then
            case "$(cat "$_sv_cache" 2>/dev/null)" in
                "$_sv_key changed") _sv=changed ;;
                "$_sv_key current") _sv=current ;;
            esac
        fi
        if [ -z "$_sv" ]; then
            if bash "${BASH_SOURCE[0]%/*}/mind-api-code-changed.sh" "$running_sha" >/dev/null 2>&1; then
                _sv=changed
            else
                _sv=current
            fi
            if [ -n "$_sv_cache" ]; then
                printf '%s %s\n' "$_sv_key" "$_sv" > "$_sv_cache.tmp.$$" 2>/dev/null \
                    && mv -f "$_sv_cache.tmp.$$" "$_sv_cache" 2>/dev/null || true
            fi
        fi
        if [ "$_sv" = "changed" ]; then
            echo "[runtime] WARNING: daemon is running stale code (sha ${running_sha:0:8}, on-disk ${on_disk:0:8}). Auto-restart will fire on the next rt_ensure_running call (one-shot)." >&2
            export RT_STALENESS_WARNED=1
            #  Change 1: escalate from warn-only to actionable. The
            # sentinel is consumed by rt_ensure_running, which kills+respawns
            # the stale process so the retry hits fresh code. One-shot per shell.
            export RT_STALENESS_RESTART_PENDING=1
        fi
    fi
}

# rt_daemon_is_fresh — true (0) iff a daemon is up AND its reported
# git_head_sha equals on-disk HEAD. Read-only. Used by rt_ensure_running's
# stale-restart path (B2 double-checked locking) to skip a redundant restart
# when another wrapper already refreshed the daemon while we waited for the
# spawn lock. Conservative: a daemon that predates git_head_sha (no field), or
# any read failure, returns 1 (not-provably-fresh) so the caller still restarts.
rt_daemon_is_fresh() {
    local base on_disk response running_sha
    base="$(rt_base_url)"; [ -n "$base" ] || return 1
    on_disk="$(rt_on_disk_sha)" || return 1
    [ -n "$on_disk" ] || return 1
    response=$(_rt_health_curl -s -f --max-time 1 "$base/v1/admin/health" 2>/dev/null) || return 1
    case "$response" in *'"git_head_sha"'*) ;; *) return 1;; esac
    running_sha="${response#*\"git_head_sha\":}"
    running_sha="${running_sha%%,*}"
    running_sha="${running_sha%%\}*}"
    running_sha="${running_sha//\"/}"
    running_sha="${running_sha// /}"
    [ -n "$running_sha" ] && [ "$running_sha" = "$on_disk" ]
}

# rt_on_disk_sha — read git HEAD without shelling to `git`. Mirrors the
# resolution in mind_api/src/__init__.py:read_git_head_sha so wrapper and
# daemon use identical paths.
rt_on_disk_sha() {
    local git_path="$PROJECT_ROOT/.git"
    local gitdir
    # $(<file) reads without a spawn; the -f/-r tests stand in for the
    # failures `cat 2>/dev/null` used to swallow. A ref that is not a loose
    # file (packed) still yields "", which both callers treat as unknown.
    if [ -f "$git_path" ]; then
        local content=""
        [ -r "$git_path" ] && content="$(<"$git_path")"
        case "$content" in
            "gitdir:"*) gitdir="${content#gitdir:}"; gitdir="${gitdir# }";;
            *) return 1;;
        esac
    elif [ -d "$git_path" ]; then
        gitdir="$git_path"
    else
        return 1
    fi
    local head
    [ -f "$gitdir/HEAD" ] && [ -r "$gitdir/HEAD" ] || return 1
    head="$(<"$gitdir/HEAD")" || return 1
    case "$head" in
        "ref: "*)
            local ref_path="$gitdir/${head#ref: }"
            if [ ! -f "$ref_path" ] && [ -f "$gitdir/commondir" ]; then
                local common=""
                [ -r "$gitdir/commondir" ] && common="$(<"$gitdir/commondir")"
                ref_path="$gitdir/$common/${head#ref: }"
            fi
            [ -f "$ref_path" ] && [ -r "$ref_path" ] || return 1
            local sha
            sha="$(<"$ref_path")" || return 1
            printf '%s' "${sha//[[:space:]]/}"
            ;;
        *)
            printf '%s' "${head//[[:space:]]/}"
            ;;
    esac
}

# rt_python_launcher lives in _python_launcher.sh so that scripts which do not
# source this file can share it (). Located from BASH_SOURCE without
# a fork: every daemon wrapper sources this file, and dirname costs ~40 ms on
# Git Bash.
_rt_pl_dir="${BASH_SOURCE[0]%/*}"; [ "$_rt_pl_dir" = "${BASH_SOURCE[0]}" ] && _rt_pl_dir=.
source "$_rt_pl_dir/_python_launcher.sh"
unset _rt_pl_dir

# rt_shared_claim_from_pytest -- would a daemon spawn from THIS process claim the SHARED
# runtime dir on behalf of a test? ONE condition for the two places that decide it:
# rt_spawn's REFUSED gate () and rt_ensure_running's early return
# (). A test is recognised by under_pytest (PYTEST_CURRENT_TEST or a pytest
# ancestor, so a test that scrubs its env= is still seen) and the dir by comparing the
# RESOLVED paths, never env-var names (). rc 0 = yes, refuse; rc 1 = no.
# Sets _up_how (the evidence) for the caller's message. Cold path only: it sources the
# include on first use, like _protected_root_gate.sh in rt_spawn.
rt_shared_claim_from_pytest() {
    [ "${MIND_ALLOW_SHARED_DAEMON_FROM_TEST:-}" != "1" ] || return 1
    [ "$(canon_dir "$RT_DIR")" = "$(canon_dir "$PROJECT_ROOT/mind_api/state")" ] || return 1
    # shellcheck disable=SC1091
    source "${BASH_SOURCE[0]%/*}/_under_pytest.sh"
    under_pytest
}

# rt_spawn — start the daemon in the background. Same bash-native pattern on
# both POSIX and Windows (Git Bash): launch in a subshell with redirects and
# `&`, then disown so the daemon survives the wrapper exiting. Tested on
# Windows 10 + Git Bash 2.x; the `cmd /c start /B` indirection that earlier
# versions used did not always inherit cwd correctly under MSYS path
# translation, so we avoid it.
rt_spawn() {
    local stamp
    stamp="$(date +%Y-%m-%dT%H:%M:%S)"
    mkdir -p "$RT_DIR"

    # ─── No-autospawn gate () ─────────────────────────────────────
    # RT_NO_AUTOSPAWN=1 is the caller's promise that nothing may START a daemon
    # here. The callers above (rt_ensure_running, rt_try_autospawn) check it
    # unconditionally, but rt_spawn is ALSO reachable directly (and its
    # protected-workspace gate below only checks the pin inside its own
    # RT_PROTECTED_ROOT branch — inert on any box that does not set that
    # operator var). Fail closed on the pin itself, before any kill or spawn:
    # the leftover-daemon defect  ask (c) files.
    # Returns 0, not 1, per the rt_spawn contract documented under the
    # launcher ABORT below: not spawning is sufficient — rt_wait_for_ready is
    # the single source of truth and the caller reports daemon-down.
    if [ "${RT_NO_AUTOSPAWN:-0}" = "1" ]; then
        echo "[$stamp] rt_spawn — REFUSED: RT_NO_AUTOSPAWN=1 — this caller asked that no daemon be started here. Daemon NOT started; caller reports daemon-down. (g-378-19447)" >> "$RT_SPAWN_LOG"
        return 0
    fi

    # ─── Shared-runtime claim gate () ──────────────────────────────
    # Sibling of the gate in mind-api-start.sh; same condition, both chokepoints
    # now fail CLOSED. Placed before rt_daemon_kill for the same reason the
    # launcher resolution below is: never destroy a live daemon we should not be
    # replacing. The  scrub further down canonicalizes the environment
    # of a daemon this path DOES spawn, but scrubbing is fail-OPEN — the shared
    # port is still claimed and the live daemon still dies; only the
    # replacement's env is clean. When the parent process is pytest, the spawn
    # itself is the defect, not just its environment.
    #
    # A test isolates by pointing the runtime dir elsewhere — via RT_DIR here
    # (what _daemon_fixture.py sets, line 183) or RUNTIME_DIR in
    # mind-api-start.sh. The gate therefore compares the dir ACTUALLY about to
    # be claimed against the shared one, rather than enumerating env-var names:
    # an earlier draft checked `-z "$RUNTIME_DIR"` and would have refused every
    # correctly-isolated fixture test, since those set RT_DIR and never
    # RUNTIME_DIR. Comparing the resolved dir also catches RUNTIME_DIR being set
    # explicitly TO the shared path. MIND_ALLOW_SHARED_DAEMON_FROM_TEST=1 is the
    # deliberate-operator opt-in (test_daemon_orphan_prevention.py).
    #
    # Returns 0, not 1, per the rt_spawn contract documented in the launcher
    # ABORT below: a non-zero return here would trip `set -e` in a bare caller.
    # Not spawning is sufficient — rt_wait_for_ready is the single source of
    # truth for readiness and the caller surfaces a loud daemon-down error.
    if rt_shared_claim_from_pytest; then
        echo "[$stamp] rt_spawn — REFUSED: pytest parent (${_up_how}) would claim the SHARED $RT_DIR and kill the live daemon. Set RT_DIR to a tmp dir in the test env (this wrapper path reads RT_DIR alone; RUNTIME_DIR does not isolate it), or MIND_ALLOW_SHARED_DAEMON_FROM_TEST=1. Daemon NOT started. (g-115-3329, g-378-19447)" >> "$RT_SPAWN_LOG"
        return 0
    fi

    # ─── Protected-workspace autospawn gate (, ) ───────
    # A wrapper on one box reached a Mind workspace (an agent's home) as its
    # PROJECT_ROOT and auto-spawned a daemon THERE. The refusal is generic and
    # domain-free: RT_PROTECTED_ROOT names the workspace a box must never claim
    # a daemon into. When PROJECT_ROOT sits inside it, refuse instead of spawning
    # — UNLESS this box proved it IS the workspace's own vessel (the exemption
    # predicate in _protected_root_gate.sh, decided from box-known env signals
    # only, never a host name). RT_NO_AUTOSPAWN=1 is the deliberate override
    # (also honored by rt_ensure_running).
    # Returns 0, not 1, per the rt_spawn contract above: not spawning is sufficient.
    if [ -n "${RT_PROTECTED_ROOT:-}" ] && [ -n "${PROJECT_ROOT:-}" ] \
       && [ "${RT_NO_AUTOSPAWN:-0}" != "1" ]; then
        # shellcheck disable=SC1091
        source "${BASH_SOURCE[0]%/*}/_protected_root_gate.sh"
        protected_root_gate
        if [ "$_prg_state" = "refuse" ]; then
            echo "[$stamp] rt_spawn — REFUSED: PROJECT_ROOT ($PROJECT_ROOT) sits inside protected workspace $RT_PROTECTED_ROOT; refusing to auto-spawn a daemon there. Inspect read-only (cat/ls/stat), or set RT_NO_AUTOSPAWN=1 to allow an explicit spawn. (g-378-18952)" >> "$RT_SPAWN_LOG"
            return 0
        fi
    fi

    # ─── Foreign-host hold gate () ──────────────────────────────────
    # Sibling of the gate in mind-api-start.sh: ONE predicate (_daemon_host_hold.sh),
    # two callers. The pid in RT_PID_FILE can belong to a daemon on ANOTHER host that
    # shares this state dir; `kill -0` here reads it as dead and rt_daemon_kill below
    # would remove its files. Refuse while that host's heartbeat is fresh. Sourced HERE,
    # in the cold path, like _daemon_env_scrub.sh below. Returns 0 (not 1) per the
    # rt_spawn contract documented under the launcher ABORT: not spawning is sufficient,
    # rt_wait_for_ready is the single source of truth and the caller reports daemon-down.
    # shellcheck disable=SC1091
    source "$PROJECT_ROOT/core/scripts/_daemon_host_hold.sh"
    daemon_host_hold "$RT_PID_FILE"
    if [ "$_dhh_state" = "held" ]; then
        echo "[$stamp] rt_spawn — REFUSED: $RT_PID_FILE was published by host $_dhh_host, not this host; heartbeat ${_dhh_age}s old, held for ${_DHH_HOLD_SECONDS}s. Not removing its files, killing its pid or spawning over it. Give this host its own RT_DIR, or wait for the heartbeat to pass ${_DHH_HOLD_SECONDS}s if that host is gone." >> "$RT_SPAWN_LOG"
        return 0
    fi

    # Resolve the launcher BEFORE the destructive rt_daemon_kill / the
    # "attempting" log — never kill a predecessor we cannot replace.
    local py_cmd
    py_cmd="$(rt_python_launcher)"
    if [ -z "$py_cmd" ]; then
        # : Windows host without `py`. Refusing POSIX python3 (it
        # would resolve a RELATIVE WORLD_DIR -> cwd-mirror the cruft tree +
        # crash-loop). Do NOT spawn. rt_wait_for_ready is the SINGLE source
        # of truth for readiness — it times out and the caller surfaces a
        # loud daemon-down error. Return 0 (best-effort): a non-zero return
        # here would trip `set -e` in any future bare caller. Mirrors the
        # rt_call:489 discipline — guard internally, never rely on an outer
        # `if` to suppress `set -e`. DO NOT change this to `return 1`.
        echo "[$stamp] rt_spawn — ABORT: no safe Python launcher (Windows host without 'py'). Daemon NOT started; caller reports daemon-down." >> "$RT_SPAWN_LOG"
        return 0
    fi

    # : clean-stop any live predecessor BEFORE spawning a
    # replacement. rt_spawn is only reached when the daemon is down, stale,
    # or unreachable — never when a healthy daemon is serving — so the PID in
    # RT_PID_FILE is always either dead (rt_daemon_kill silently no-ops) or a
    # hung orphan (the accumulation source  swept with a one-time
    # PowerShell census). Without this single chokepoint every down-path
    # spawn (rt_ensure_running, the  staleness restart) stacked a
    # new process on top of the old one (observed 170 started / 6 stopped).
    rt_daemon_kill

    # DELIBERATELY no implicit `rt_sweep_orphan_daemons "" ""` call. An
    # empty-args sweep kills every mind_api.src process system-wide, which
    # collides with OTHER repos running their own daemons (same cmdline,
    # same regex). rt_daemon_kill's kill-by-KNOWN-PIDs is the authoritative
    # reap and is repo-safe by construction. User-invoked
    # `daemon-orphan-sweep.sh --clean` is available for explicit cleanup.
    echo "[$stamp] rt_spawn — attempting daemon start" >> "$RT_SPAWN_LOG"

    (
        # : canonicalize the daemon environment at the wrapper
        # auto-respawn chokepoint. The daemon otherwise inherits the POKING
        # process's env verbatim — observed 2026-07-16: a background pytest
        # suite's wrapper call respawned the production daemon carrying
        # STORAGE_BACKEND=local + MIND_ALLOW_TMP_OWNCLOUD_PUT=1 +
        # PYTEST_CURRENT_TEST (~6min LocalBackend split-brain, tempdir
        # tripwire dormant).
        #
        # THE LIST ITSELF LIVES IN _daemon_env_scrub.sh — one definition, two
        # spawn sites (). It is sourced HERE, inside the spawn
        # subshell, rather than at file top: this file is on the per-Bash-call
        # latency path for ~200 wrappers (see the header), while rt_spawn is
        # the cold path — reached only when the daemon is down, stale or
        # unreachable. The unsets scope to this subshell.
        #
        # CORRECTED 2026-09-02 (): this comment used to end with
        # "Deliberate env-shaping for DIRECT launches (python3 -m mind_api.src,
        # mind-api-start.sh, daemon_integration fixtures) is untouched — those
        # do not pass through rt_spawn, and there the launcher is a deliberate
        # operator, not an accidental parent." That exemption was FALSE for the
        # launcher whenever its parent is a test, which mind-api-start.sh's own
        # gate comment had already said in as many words. Read literally it also
        # TAUGHT the gap (guard-1662: a prescriptive doc naming a retired pattern
        # is an active generator), and the gap was taken: on 2026-09-02 the
        # launcher spawned the shared daemon from inside pytest with
        # STORAGE_BACKEND=local intact and six hours of world writes stayed on
        # the local mirror. mind-api-start.sh now applies this same scrub when
        # PYTEST_CURRENT_TEST is set; a genuine operator launch is still
        # unscrubbed there, which is the half of the old claim that was true.
        # shellcheck disable=SC1091
        source "$PROJECT_ROOT/core/scripts/_daemon_env_scrub.sh"
        # : fill the committed settings env this shell lacks, before
        # the scrub (why: the _daemon_env_scrub.sh header).
        daemon_overlay_settings_env "$py_cmd" >> "$RT_SPAWN_LOG" 2>&1
        daemon_scrub_inherited_env
        # guard-586: cap before the redirect creates the long-lived fd. Twin of
        # the mind-api-start.sh spawn site — the two are independent spawn paths
        # to the same file, so a cap on only one leaves the other unbounded.
        declare -F cap_log_file >/dev/null 2>&1 && cap_log_file "$RT_SPAWN_LOG"
        # guard-4452 (): `cd X && cmd &` backgrounds the WHOLE
        # AND-LIST — bash parses it as `( cd X && cmd ) &` — so it forks an
        # INTERMEDIATE SHELL that sits in do_wait for the daemon's entire life
        # holding the caller's fds, and `disown $!` disowns THAT shell, not the
        # daemon. Keeping `cd` on its own line makes `&` apply to a simple
        # command, so no wrapper is created and `$!` is the daemon itself.
        # `</dev/null` ensures the daemon inherits no caller stdin (guard-4527).
        # Twin of the mind-api-start.sh spawn site — fix both or neither.
        cd "$PROJECT_ROOT" || exit 1
        $py_cmd -m mind_api.src </dev/null >> "$RT_SPAWN_LOG" 2>&1 &
        disown $! 2>/dev/null || true
    ) >/dev/null 2>&1
}

# rt_wait_for_ready — poll up to RT_SPAWN_WAIT_MS for the daemon to appear.
# Returns 0 if ready, 1 if timed out.
rt_wait_for_ready() {
    local waited=0
    local step="$RT_SPAWN_POLL_MS"
    # Pre-compute the sleep duration in seconds once — avoids spawning awk
    # ~20×/sec inside the poll loop (200-400ms wasted per second on Windows).
    local sleep_seconds
    printf -v sleep_seconds '%d.%03d' $((step / 1000)) $((step % 1000))
    while [ "$waited" -lt "$RT_SPAWN_WAIT_MS" ]; do
        if rt_is_up; then
            return 0
        fi
        sleep "$sleep_seconds"
        waited=$((waited + step))
    done
    return 1
}

# rt_wait_for_ready_through_drain — rt_wait_for_ready for a caller that found the
# spawn lock HELD. The holder may be draining the old daemon's in-flight requests
# (, _daemon_drain_wait.sh), so the wait is widened by that window; without
# it this caller reports "daemon unreachable" for a restart that is still going to
# succeed. Cold path (a held lock), so the helper is sourced here and not at the top
# of this hot-path file; fail-open to the plain wait if it cannot be loaded.
rt_wait_for_ready_through_drain() {
    local saved="$RT_SPAWN_WAIT_MS" rc=0
    # shellcheck disable=SC1091
    source "${PROJECT_ROOT:-}/core/scripts/_daemon_drain_wait.sh" 2>/dev/null || true
    if declare -F daemon_drain_window_seconds >/dev/null 2>&1; then
        RT_SPAWN_WAIT_MS=$(( saved + $(daemon_drain_window_seconds) * 1000 ))
    fi
    rt_wait_for_ready || rc=$?
    RT_SPAWN_WAIT_MS="$saved"
    return "$rc"
}

# rt_acquire_spawn_lock / rt_release_spawn_lock — wrapper-side spawn mutex.
#
# The daemon's own _spawn_lock (mind_api/src/__main__.py) serializes the
# alive-check -> write_pid_and_port window AT BIND TIME but only AFTER
# multiple `python -m mind_api.src` processes have already been launched.
# Two concurrent rt_ensure_running calls (different Claude sessions) both
# see rt_is_up == false, both reach rt_spawn, both launch a daemon. The
# loser's _spawn_lock branch refuses ("daemon already running ... refusing
# to start") and exits — but the process started, bound briefly, and only
# the self-supersession poll (10s) converges. During that window the user
# sees N daemons on N ephemeral ports.
#
# This wrapper-side mutex prevents N rt_spawn launches in the first place.
# Uses set -o noclobber for atomic create-if-absent on POSIX + Git Bash;
# 45s stale TTL = daemon _spawn_lock TTL (30s) + spawn ready window (5s) +
# margin so a wedged spawn is recoverable. Stale-break is immediate-retry.
rt_acquire_spawn_lock() {
    local lock="$RT_DIR/daemon.wrapper.lock"
    mkdir -p "$RT_DIR" 2>/dev/null || true
    local stale_seconds=45
    local max_wait_ms=2000 step_ms=50 waited=0
    while [ "$waited" -lt "$max_wait_ms" ]; do
        if ( set -o noclobber; echo "$$:$(date +%s)" > "$lock" ) 2>/dev/null; then
            return 0
        fi
        if [ -f "$lock" ]; then
            local lock_mtime now age
            now=$(date +%s)
            # A lock that vanished between `-f` and stat (a peer released it, or
            # released and re-took it) is not stale. GNU `stat -f %m` then prints
            # a filesystem report, which died here under set -u ("File: unbound
            # variable"), and the old `|| echo 0` read as stale and removed a
            # lock another session had just taken. Non-numeric = fresh, retry.
            lock_mtime=$(stat -c %Y "$lock" 2>/dev/null || stat -f %m "$lock" 2>/dev/null)
            case "$lock_mtime" in ''|*[!0-9]*) lock_mtime=$now ;; esac
            age=$(( now - lock_mtime ))
            if [ "$age" -gt "$stale_seconds" ]; then
                rm -f "$lock" 2>/dev/null || true
                continue
            fi
        fi
        sleep 0.05
        waited=$(( waited + step_ms ))
    done
    return 1
}

rt_release_spawn_lock() {
    rm -f "$RT_DIR/daemon.wrapper.lock" 2>/dev/null || true
}

# rt_log_spawn — append a single line to spawn.log with a timestamp.
# Mirrors mind-api-start.sh _log so both kill paths produce comparable
# entries. Best-effort; never fails the caller.
rt_log_spawn() {
    local stamp
    stamp="$(date +%Y-%m-%dT%H:%M:%S 2>/dev/null || echo unknown)"
    # guard-586 inline rotation. `declare -F` guarded because this file sources
    # _paths.sh CONDITIONALLY (on agent_dir being undefined, L26) — a caller that
    # defines agent_dir by other means would leave cap_log_file undefined.
    declare -F cap_log_file >/dev/null 2>&1 && cap_log_file "$RT_SPAWN_LOG"
    echo "[$stamp] rt_runtime: $*" >> "$RT_SPAWN_LOG" 2>/dev/null || true
}

# rt_force_kill_tree CHILD_PID PARENT_PID — Windows tree reap by KNOWN PIDs.
# See mind-api-start.sh _force_kill_tree for the full rationale (
# v3 bulletproof fix). This is the sister implementation for the wrapper
# path so rt_daemon_kill behaves identically to mind-api-start.sh.
rt_force_kill_tree() {
    local child_pid="$1"
    local parent_pid="${2:-}"
    case "$(uname -s 2>/dev/null || echo unknown)" in
        MINGW*|MSYS*|CYGWIN*) ;;
        *)
            if [ -n "$child_pid" ] && kill -0 "$child_pid" >/dev/null 2>&1; then
                kill -KILL "$child_pid" 2>/dev/null || true
                rt_log_spawn "force-killed POSIX child PID $child_pid"
            fi
            return 0
            ;;
    esac
    local pp="${parent_pid:-0}"
    [ -z "$pp" ] && pp=0
    local cp="${child_pid:-0}"
    [ -z "$cp" ] && cp=0
    local ps_script="
        \$results = @()
        function Kill-Guarded(\$pid_to_kill, \$label) {
            if (-not \$pid_to_kill -or \$pid_to_kill -le 0) {
                \$script:results += \"\$label=skip(no-pid)\"
                return
            }
            \$p = Get-CimInstance Win32_Process -Filter \"ProcessId=\$pid_to_kill\" -ErrorAction SilentlyContinue
            if (-not \$p) {
                \$script:results += \"\$label=skip(already-gone PID=\$pid_to_kill)\"
                return
            }
            if (\$p.CommandLine -notmatch 'mind_api') {
                \$script:results += \"\$label=skip(cmdline-mismatch PID=\$pid_to_kill name=\$(\$p.Name))\"
                return
            }
            try {
                Stop-Process -Id \$pid_to_kill -Force -ErrorAction Stop
                \$script:results += \"\$label=killed(PID=\$pid_to_kill name=\$(\$p.Name))\"
            } catch {
                \$script:results += \"\$label=fail(PID=\$pid_to_kill err=\$(\$_.Exception.Message))\"
            }
        }
        Kill-Guarded $pp 'parent'
        Kill-Guarded $cp 'child'
        \$results -join '; '
    "
    local result
    result="$(powershell.exe -NoProfile -Command "$ps_script" 2>&1)" || true
    rt_log_spawn "force-kill-tree child=$cp parent=$pp -> ${result:-<no-output>}"
}

# rt_sweep_orphan_daemons KEEP_CHILD KEEP_PARENT — Windows orphan sweeper.
# See mind-api-start.sh _sweep_orphan_daemons for the full rationale. Used
# by rt_spawn as belt-and-suspenders before launching a new daemon.
rt_sweep_orphan_daemons() {
    local keep_child="${1:-}"
    local keep_parent="${2:-}"
    case "$(uname -s 2>/dev/null || echo unknown)" in
        MINGW*|MSYS*|CYGWIN*) ;;
        *)
            local pids
            pids="$(pgrep -f 'python.* -m mind_api\.src' 2>/dev/null | tr '\n' ' ')"
            local killed=0
            for p in $pids; do
                [ "$p" = "$keep_child" ] && continue
                [ "$p" = "$keep_parent" ] && continue
                kill -KILL "$p" 2>/dev/null && killed=$((killed + 1)) || true
            done
            [ "$killed" -gt 0 ] && rt_log_spawn "orphan-sweep POSIX killed $killed mind_api.src processes"
            return 0
            ;;
    esac
    local keep_c="${keep_child:-0}"
    [ -z "$keep_c" ] && keep_c=0
    local keep_p="${keep_parent:-0}"
    [ -z "$keep_p" ] && keep_p=0
    local ps_script="
        \$keep_child = $keep_c
        \$keep_parent = $keep_p
        \$procs = Get-CimInstance Win32_Process -Filter \"Name='py.exe' OR Name='python.exe'\" -ErrorAction SilentlyContinue | Where-Object { \$_.CommandLine -match 'mind_api\.src' }
        \$killed = @()
        \$kept = @()
        foreach (\$p in \$procs) {
            if (\$p.ProcessId -eq \$keep_child -or \$p.ProcessId -eq \$keep_parent) {
                \$kept += \"\$(\$p.Name)/\$(\$p.ProcessId)\"
                continue
            }
            try {
                Stop-Process -Id \$p.ProcessId -Force -ErrorAction Stop
                \$killed += \"\$(\$p.Name)/\$(\$p.ProcessId)\"
            } catch {
                \$killed += \"fail-\$(\$p.Name)/\$(\$p.ProcessId)\"
            }
        }
        if (\$killed.Count -gt 0) {
            Write-Output \"killed=\$(\$killed.Count) [\$(\$killed -join ',')] kept=[\$(\$kept -join ',')]\"
        } else {
            Write-Output \"clean (alive=[\$(\$kept -join ',')])\"
        }
    "
    local result
    result="$(powershell.exe -NoProfile -Command "$ps_script" 2>&1)" || true
    if [ -n "$result" ]; then
        case "$result" in
            "clean"*)
                if [ "$keep_c" != "0" ] || [ "$keep_p" != "0" ]; then
                    rt_log_spawn "orphan-sweep: $result"
                fi
                ;;
            *)
                rt_log_spawn "orphan-sweep: $result"
                ;;
        esac
    fi
}

# rt_daemon_kill — terminate the running daemon process TREE by KNOWN PIDs
# ( v3 bulletproof fix; supersedes  Change 1 + ).
#
# daemon.pid holds the python.exe CHILD PID. daemon.parent.pid holds the
# py.exe launcher PARENT PID ( v3 — written by the daemon itself
# at startup, see mind_api/src/server.py and mind_api/src/lifecycle.py).
# Killing both by known values closes the silent-failure window in the
# previous tree-kill: the old code used Get-CimInstance Win32_Process
# -Filter "ProcessId=$child" .ParentProcessId, which returns null whenever
# the child has already exited from SIGTERM — orphaning the py.exe parent
# in ~17% of recycles (35 orphan pairs over 204 spawns in 37 hours per
# the 2026-05-22 snapshot).
#
# Graceful SIGTERM is still attempted first. Wait window uses health-probe
# (curl) when port is known, falling back to kill -0. The unconditional
# force-kill-tree that follows is the authoritative reap on Windows; the
# daemon does NOT log "stopped" when external force-kill bypasses the
# Python signal handler (TerminateProcess platform limitation, not a
# regression). Fail-open at every step.
rt_daemon_kill() {
    [ -f "$RT_PID_FILE" ] || return 0
    # : a pid published by ANOTHER host is not this host's to signal (a
    # same-numbered local process is unrelated). rt_spawn refuses a live ("held") one
    # before it gets here, but this function has other callers (framework_pull), so it
    # declines too: held -> touch nothing; stale -> the pid files only, no signals.
    # shellcheck disable=SC1091
    source "$PROJECT_ROOT/core/scripts/_daemon_host_hold.sh"
    daemon_host_hold "$RT_PID_FILE"
    case "$_dhh_state" in
        held)  return 0 ;;
        stale) rm -f "$RT_PID_FILE" "$RT_PARENT_PID_FILE" 2>/dev/null || true; return 0 ;;
    esac
    local pid parent_pid port
    pid="$(cat "$RT_PID_FILE" 2>/dev/null | tr -d '[:space:]')"
    [ -n "$pid" ] || return 0
    parent_pid="$(cat "$RT_PARENT_PID_FILE" 2>/dev/null | tr -d '[:space:]' || echo "")"
    port="$(cat "$RT_PORT_FILE" 2>/dev/null | tr -d '[:space:]' || echo "")"

    # Graceful first — POSIX child logs "stopped" and exits cleanly.
    # Windows MSYS kill -TERM is best-effort (signal delivery unreliable
    # for detached native processes); the force-kill below is the safety.
    kill -TERM "$pid" >/dev/null 2>&1 || true

    # Wall-clock-bounded wait: short-timeout curl probes capped at ~1.5s.
    # --max-time 0.3 (not 1) keeps a frozen daemon from blowing past the
    # budget. 5 iters × (0.3s probe + 0.1s sleep) = ~2s absolute worst
    # case (typically <1s — probe fails fast on connection refused).
    # Mirrors mind-api-start.sh _kill_escalate.
    local waited=0
    local max_iters=5
    local stopped_answering=0
    while [ "$waited" -lt "$max_iters" ]; do
        if [ -n "$port" ]; then
            if ! _rt_health_curl -s -f --max-time 0.3 "http://127.0.0.1:${port}/v1/admin/health" >/dev/null 2>&1; then
                stopped_answering=1
                break
            fi
        else
            kill -0 "$pid" >/dev/null 2>&1 || break
        fi
        sleep 0.1
        waited=$((waited + 1))
    done

    # : the loop above bounds the time to STOP ANSWERING, not to exit. A
    # daemon that closed its socket may still be finishing the requests it was serving,
    # so wait (bounded) for the PROCESS before the force-reap below cuts them. Same
    # helper, same bound as mind-api-start.sh _kill_escalate. Fail-open: a helper that
    # will not load leaves the old behaviour.
    if [ "$stopped_answering" = "1" ]; then
        # shellcheck disable=SC1091
        source "$PROJECT_ROOT/core/scripts/_daemon_drain_wait.sh" 2>/dev/null || true
        if declare -F daemon_drain_wait >/dev/null 2>&1; then
            daemon_drain_wait "$pid" rt_log_spawn || true
        fi
    fi

    # Unconditional force-reap by KNOWN PIDs.
    rt_force_kill_tree "$pid" "$parent_pid"

    # : only while the file still names the pid just reaped. The drain wait above
    # can last seconds, and a daemon another launcher published meanwhile is not ours to
    # unpublish (guard-5681; twin of lifecycle.clear_runtime_files' ownership guard).
    local now_pid
    now_pid="$(cat "$RT_PID_FILE" 2>/dev/null | tr -d '[:space:]')"
    if [ -z "$now_pid" ] || [ "$now_pid" = "$pid" ]; then
        rm -f "$RT_PID_FILE" "$RT_PARENT_PID_FILE" 2>/dev/null || true
    else
        rt_log_spawn "daemon.pid moved to $now_pid while PID $pid was reaped; leaving the new daemon's files"
    fi
}

# rt_ensure_running — start the daemon if down. Returns 0 if (re)ready, 1 otherwise.
rt_ensure_running() {
    #  Change 1: stale-code auto-restart. If rt_check_staleness
    # flagged a SHA mismatch, the daemon is UP but serving stale code, so the
    # rt_is_up early-return below would mask the problem forever. Recycle the
    # process ONCE per shell (RT_STALENESS_RESTARTED), then fall through so
    # rt_wait_for_ready confirms the fresh daemon. Honors RT_NO_AUTOSPAWN so
    # health-probe / daemon-down test paths still observe a true down state.
    if [ "${RT_STALENESS_RESTART_PENDING:-0}" = "1" ] && \
       [ "${RT_STALENESS_RESTARTED:-0}" != "1" ] && \
       [ "${RT_NO_AUTOSPAWN:-0}" != "1" ]; then
        export RT_STALENESS_RESTARTED=1
        unset RT_STALENESS_RESTART_PENDING
        rt_warn "daemon running stale code — auto-restarting (g-115-745)"
        # : rt_spawn now clean-stops the stale predecessor itself
        # (single chokepoint). No explicit rt_daemon_kill here — coordinating
        # with  Change 1 so the restart reaps reliably on Windows.
        # Wrapper-side spawn mutex: another wrapper may already be doing the
        # stale-code restart; let them finish and reuse the fresh daemon.
        if rt_acquire_spawn_lock; then
            # B2: double-checked freshness. While we waited for the spawn lock
            # another wrapper may have already done this stale-restart. If the
            # daemon is now FRESH (running sha == on-disk HEAD), skip the
            # redundant restart that would kill a healthy daemon and open an
            # orphan window — the churn amplifier when N wrappers each detect
            # the same staleness. Mirrors the down-path rt_is_up re-check.
            if rt_daemon_is_fresh; then
                rt_release_spawn_lock
                return 0
            fi
            rt_spawn
            local rc=1
            if rt_wait_for_ready; then rc=0; fi
            rt_release_spawn_lock
            return $rc
        fi
        if rt_wait_for_ready_through_drain && rt_is_up; then
            return 0
        fi
        return 1
    fi
    if rt_is_up; then
        return 0
    fi
    # Opt-in side-effect-free guard. Callers that must observe a genuine
    # daemon-down state without spawning a daemon (health probes, the
    # daemon-down test suite, CI gates) export RT_NO_AUTOSPAWN=1. Defaults
    # OFF — normal wrappers keep auto-spawning. Mirrored in rt_try_autospawn
    # so BOTH spawn entrypoints honor the same flag.
    if [ "${RT_NO_AUTOSPAWN:-0}" = "1" ]; then
        rt_warn "daemon down; auto-spawn suppressed (RT_NO_AUTOSPAWN=1)"
        return 1
    fi
    # : a test that builds its env= from scratch carries neither the pin above nor
    # PYTEST_CURRENT_TEST, so the claim is recognised by ANCESTRY (_under_pytest.sh). rt_spawn
    # refuses the same claim () but returns 0, and the wait below would then burn
    # rt_wait_for_ready's whole window on a daemon nothing started: refuse HERE, before the
    # lock, as the pin does.
    if rt_shared_claim_from_pytest; then
        rt_warn "daemon down; auto-spawn suppressed (pytest parent (${_up_how}) would claim the SHARED $RT_DIR; set RT_DIR to a tmp dir, or RT_NO_AUTOSPAWN=1; g-378-19447)"
        return 1
    fi
    # Wrapper-side spawn mutex (). The daemon's own _spawn_lock
    # catches the race at bind time but only after multiple processes have
    # already been launched (10s self-supersession convergence window).
    # This mutex prevents the multi-daemon-launched state in the first place.
    if rt_acquire_spawn_lock; then
        # Re-check inside the lock — daemon may have come up while we waited.
        if rt_is_up; then
            rt_release_spawn_lock
            return 0
        fi
        rt_spawn
        local rc=1
        if rt_wait_for_ready; then rc=0; fi
        rt_release_spawn_lock
        return $rc
    fi
    # Lock held by another wrapper — wait for them to publish the daemon
    # instead of racing in with a parallel spawn.
    if rt_wait_for_ready_through_drain; then
        return 0
    fi
    return 1
}

# rt_curl <method> <path> [--query "k=v&k2=v2"] [--body-string "..."] [--agent NAME] [--header "K: V"]...
# Prints the response body to stdout. Returns:
#   0   — daemon responded with HTTP 2xx
#   2   — daemon responded with HTTP 4xx/5xx (body printed to stderr)
#   3   — daemon unreachable, fallback warranted
#
# --header may be repeated; each appends one curl -H. Used by writer wrappers
# that need to forward override justifications as X-Mind-Override-* headers.
# --- Measured-elapsed capture for honest failure diagnostics () ---
# rt_no_daemon_error used to assert a request "did not complete within
# RT_CURL_TIMEOUT" while holding NO measurement of how long it actually took —
# RT_CURL_TIMEOUT is an env read (line 57), so the sentence was config echoed
# back as if it were observation. Measured 2026-08-26 (foxtrot): a 97ms failure
# reported as a 90s timeout, and the rt_base_url branch below returns 3 without
# issuing a request at all.
#
# The elapsed cannot be handed over in a variable. Wrappers call rt_call inside
# `$(...)` — a SUBSHELL — and read the elapsed in rt_no_daemon_error from their
# own shell, so anything assigned during the call is discarded at that boundary.
# It must cross via a file, written ONLY on the rc=3 paths so the success path
# pays nothing. (_RT_ELAPSED_MS carries the same number INSIDE the call, for
# rt_call's own diagnostic — .)
#
# The record carries the writer's PID because one RT_DIR is shared by every
# concurrent wrapper. Inside a command substitution `$$` is the PARENT shell's
# PID (BASHPID is not), so rt_curl's write and rt_no_daemon_error's read agree
# for the same wrapper and DISAGREE across wrappers — a foreign record is then
# reported as UNMEASURED rather than as this call's time. Failing to "unknown"
# is deliberate: a wrong measured number is worse than an obviously-configured
# one, because it is credible.
RT_ELAPSED_FILE="${RT_ELAPSED_FILE:-$RT_DIR/last-curl-elapsed}"

# Microseconds since epoch via the bash-5 builtin — ZERO FORK. retrieve.sh's
# _retrieve_now_ms uses `date +%s%3N`, which forks; that is fine there (twice
# per run) but not here, where t0 is taken on EVERY daemon call and this file
# is explicitly tuned to avoid subprocesses (see the rt_curl marker comment,
# ~200-400ms/call on Windows). EPOCHREALTIME renders with the LOCALE's decimal
# separator (a comma in e.g. de_DE), so strip either form rather than splitting
# on '.'. Unset on bash < 5 -> empty -> every consumer reports "not measured".
_rt_record_elapsed() {
    local t0="$1"
    [ -n "$t0" ] && [ -n "${EPOCHREALTIME:-}" ] || return 0
    local t1="${EPOCHREALTIME/[.,]/}"
    _RT_ELAPSED_MS=$(( (t1 - t0) / 1000 ))
    mkdir -p "$RT_DIR" 2>/dev/null || return 0
    printf '%s %s\n' "$$" "$_RT_ELAPSED_MS" > "$RT_ELAPSED_FILE" 2>/dev/null || true
    return 0
}

# --- Double-timeout note () ---
# A read that times out on BOTH of rt_call's sends against a daemon that is
# alive used to be sent two MORE times: every wrapper answers rc=3 with
# rt_try_autospawn, which SUCCEEDS against a healthy daemon (mind-api-start.sh's
# fast path; see rt_no_daemon_error), and then makes a second rt_call. That is up
# to four sends and four ceilings of silence for a request the daemon had already
# failed to answer in two, and a third send to a daemon that has not answered in
# two ceilings is no faster than the second (rb-5546).
#
# The wrapper's rt_try_autospawn runs in the wrapper's shell and rt_call in a
# $(...) subshell of it, so the fact that both sends timed out crosses the same
# way the elapsed time does: through a file, written only on this rare path.
# One file PER wrapper PID ($$ is the parent shell's PID inside $(...)): a stall
# is exactly when many wrappers time out at once, and one shared file would be
# overwritten by the next of them. It holds the write time in epoch seconds; a
# note older than a minute belongs to a process that reused the PID and is
# ignored.
RT_DOUBLE_TIMEOUT_PREFIX="${RT_DOUBLE_TIMEOUT_PREFIX:-$RT_DIR/double-timeout}"

_rt_note_double_timeout() {
    mkdir -p "$RT_DIR" 2>/dev/null || return 0
    { printf '%(%s)T\n' -1 > "$RT_DOUBLE_TIMEOUT_PREFIX.$$"; } 2>/dev/null || true
    # A wrapper that never reaches rt_try_autospawn leaves its note behind.
    find "$RT_DIR" -maxdepth 1 -name "${RT_DOUBLE_TIMEOUT_PREFIX##*/}.*" -mmin +120 -delete 2>/dev/null || true
    return 0
}

# True when THIS wrapper's rt_call timed out on both sends within the last
# minute. One-shot: the note is removed whether or not it is fresh.
_rt_double_timeout_pending() {
    local note="$RT_DOUBLE_TIMEOUT_PREFIX.$$" noted_at="" now_s=""
    [ -e "$note" ] || return 1
    { read -r noted_at < "$note"; } 2>/dev/null || true
    rm -f "$note" 2>/dev/null || true
    printf -v now_s '%(%s)T' -1 2>/dev/null || return 1
    case "$noted_at" in ''|*[!0-9]*) return 1;; esac
    [ $(( now_s - noted_at )) -ge 0 ] && [ $(( now_s - noted_at )) -le 60 ]
}

# _rt_api_token — the bearer token for rt_curl: ambient env first, else the
# gitignored .env.local. Python twin: core/scripts/_rt.py::_api_token.
#
# WHY (): once MIND_API_TOKEN is set on the daemon, FR-4
# (server.py's bearer check) demands a matching bearer on EVERY request -- LOCAL
# callers included -- but an ad-hoc Bash tool call's environment carries no such
# variable, so every store call on the box would 401. The one surface that
# reaches every tool call (.claude/settings.json env) is GIT-TRACKED and must
# never hold a credential (guard-724); .env.local is the sanctioned mode-600
# gitignored store, so the CLIENT reads it instead of the token being pushed
# into every process environment.
#
# _rt_api_token caches the read in the shell that calls it, INCLUDING the
# negative result. The daemon-call path (_rt_token_into, below) reads the file
# on every call, as it always effectively did: its cache was set inside $( )
# and died there. A file that never names the key costs one read, no spawn.
# Fail-open: unreadable or token-less .env.local yields "" -> no header ->
# byte-identical to the loopback behavior of a token-less box. Never echoes the
# value.
#
# THE TOKEN IS NOT UNSET EVERYWHERE, AND THIS COMMENT USED TO SAY IT WAS
# (). It read "today's default on every box", which is a claim about the
# FLEET, not about this function -- and it is false: measured 2026-09-05, one box
# had MIND_API_TOKEN SET (every raw-urllib caller there 401'd) while another box had it
# in neither the ambient env nor .env.local. Both states are live at once.
# The fail-open design above is correct and unchanged; what the stale premise did
# was hide the consequence, because a reader checking "does my caller need a
# bearer?" was told the answer is no everywhere. Three pytest-invisible tests
# built raw urllib.request calls with no Authorization header on exactly that
# reasoning and were dark on any token-set box. Read this function as
# per-box conditional, never as a fleet default, and never treat a green run on a
# token-less box as evidence that a caller needs no bearer.
_rt_api_token() {
    if [ -n "${MIND_API_TOKEN:-}" ]; then
        printf '%s' "$MIND_API_TOKEN"
        return 0
    fi
    if [ "${_RT_ENV_TOKEN_RESOLVED:-}" != "1" ]; then
        _RT_ENV_TOKEN_RESOLVED=1
        _rt_env_local_token_into _RT_ENV_TOKEN
    fi
    printf '%s' "${_RT_ENV_TOKEN:-}"
}

# _rt_token_into <var> — set <var> to what $(_rt_api_token) prints, without
# the fork; the two daemon-call sites below use it. Same order: the ambient
# MIND_API_TOKEN, else a token this shell already cached, else .env.local read
# now and NOT cached, so a token written to .env.local reaches the next call.
_rt_token_into() {
    if [ -n "${MIND_API_TOKEN:-}" ]; then
        printf -v "$1" '%s' "$MIND_API_TOKEN"
    elif [ "${_RT_ENV_TOKEN_RESOLVED:-}" = "1" ]; then
        printf -v "$1" '%s' "${_RT_ENV_TOKEN:-}"
    else
        _rt_env_local_token_into "$1"
    fi
}

# _rt_env_local_token_into <var> — set <var> to MIND_API_TOKEN as .env.local
# gives it, or "". It was sed|head|sed|tr, four spawns on every daemon call;
# now builtins only, same result: the FIRST line that sets MIND_API_TOKEN, its
# CRLF ending dropped (as Git-Bash's text-mode sed did; a Linux sed kept the
# CR, which left the closing quote on a quoted CRLF value), the spaces around
# the = dropped, then one leading and one trailing double quote, then single
# quote, removed in that order, then every CR. A file that never names the key
# is answered from one read; only a file that does is walked line by line.
# xtrace is off inside: each line passes through a variable, and a traced
# wrapper would print them all, the file's other secrets included. No =~, so
# the caller's BASH_REMATCH is left alone.
_rt_env_local_token_into() {
    local __rt_xt=""
    case $- in *x*) __rt_xt=1; set +x;; esac
    local __rt_f="${PROJECT_ROOT:-}/.env.local" __rt_c="" __rt_l __rt_r __rt_tok=""
    if [ -r "$__rt_f" ]; then
        { __rt_c=$(<"$__rt_f"); } 2>/dev/null
        if [[ $__rt_c == *MIND_API_TOKEN* ]]; then
            {
                while IFS= read -r __rt_l || [ -n "$__rt_l" ]; do
                    [[ $__rt_l == *MIND_API_TOKEN* ]] || continue
                    __rt_l=${__rt_l%$'\r'}
                    __rt_r=${__rt_l#"${__rt_l%%[![:space:]]*}"}
                    [[ $__rt_r == MIND_API_TOKEN* ]] || continue
                    __rt_r=${__rt_r#MIND_API_TOKEN}
                    __rt_r=${__rt_r#"${__rt_r%%[![:space:]]*}"}
                    [[ $__rt_r == =* ]] || continue
                    __rt_r=${__rt_r#=}
                    __rt_r=${__rt_r#"${__rt_r%%[![:space:]]*}"}
                    __rt_r=${__rt_r#\"}; __rt_r=${__rt_r%\"}
                    __rt_r=${__rt_r#\'}; __rt_r=${__rt_r%\'}
                    __rt_tok=${__rt_r//$'\r'/}
                    break
                done < "$__rt_f"
            } 2>/dev/null
        fi
    fi
    printf -v "$1" '%s' "$__rt_tok"
    [ -z "$__rt_xt" ] || set -x
}

# _rt_curl_bearer <token> <curl args...> — run curl with the FR-4 daemon bearer
# delivered so that it is in NO process argv (). A header argument
# (-H "Authorization: Bearer $tok") is part of the child curl's command line,
# which every local process can read from /proc/<pid>/cmdline for the life of
# the call, and every wrapper call carries one once a token is set. The token
# goes to curl as a config on a private fd instead: -K /dev/fd/3, fed by a
# here-string that bash writes itself, so no process and no argv. Not stdin:
# rt_curl's request body already owns stdin (--data-binary @-, ). An
# empty token runs curl exactly as given, so a token-less box sends what it
# always sent. The value sits inside a quoted config string, so backslash,
# double quote, LF and CR are escaped; a token cannot end its string and start
# a config directive of its own. An unescaped LF is what would do that (a bare
# CR does not split a config line in curl 8.5.0, so its escape is hygiene).
# A WINDOWS-CLASS OSTYPE KEEPS THE HEADER ARGUMENT, ON PURPOSE. A native curl
# may not be able to open /dev/fd/N, and this cannot be tested from here. A
# config curl cannot read is a hard failure, not a silent one (curl 8.5.0 exits
# 26 and sends nothing), so every daemon call on such a box would fail. The
# exposure being closed is also the POSIX one, a world-readable
# /proc/<pid>/cmdline. test_core_scripts_token_not_in_curl_argv.py pins both
# branches, so lifting this is a decision and not an accident.
_rt_curl_bearer() {
    local _rt_b="$1"; shift
    if [ -z "$_rt_b" ]; then
        curl "$@"
        return
    fi
    case "${OSTYPE:-}" in
        msys*|cygwin*|win32*)
            curl -H "Authorization: Bearer ${_rt_b}" "$@"
            ;;
        *)
            _rt_b=${_rt_b//\\/\\\\}
            _rt_b=${_rt_b//\"/\\\"}
            _rt_b=${_rt_b//$'\n'/\\n}
            _rt_b=${_rt_b//$'\r'/\\r}
            curl -K /dev/fd/3 "$@" 3<<<"header = \"Authorization: Bearer ${_rt_b}\""
            ;;
    esac
}

# _rt_health_curl <curl args...> — curl for the bare /v1/admin/health probes in
# this file (). Once MIND_API_TOKEN is set the daemon answers every
# request without a matching bearer with 401, health included, so a bare probe
# read a live daemon as down: agent-watchdog --tick respawned it on every
# iteration close (one box: 2,196 in a row). The token is resolved here, so a
# token-less box sends exactly what those probes sent before.
_rt_health_curl() {
    local __rt_htok
    _rt_token_into __rt_htok
    _rt_curl_bearer "$__rt_htok" -H "X-Mind-Home: ${PROJECT_ROOT:-}" "$@"
}

# _rt_curl_capture — rt_curl's engine (). Same request, same return
# codes, but the reply is left in globals instead of printed, so rt_call can
# judge whether a second send is safe BEFORE anything reaches the caller:
#   _RT_BODY     response body ("" when none arrived)
#   _RT_STATUS   HTTP status ("" when no reply arrived)
#   _RT_CURL_RC  curl's own exit code ("" when curl never ran)
#   _RT_MUTATES  1 when the caller passed --mutates: this request writes even
#                though its method reads as a read (see _rt_resend_safe)
# It prints only its own diagnostics, to stderr. rt_curl below is the printer.
_rt_curl_capture() {
    _RT_BODY="" _RT_STATUS="" _RT_CURL_RC="" _RT_ELAPSED_MS="" _RT_MUTATES=""
    local method="$1" path="$2"; shift 2
    local _rt_t0="${EPOCHREALTIME/[.,]/}"
    local query="" body_string="" agent="${MIND_AGENT:-}"
    declare -a extra_headers=()
    while [ $# -gt 0 ]; do
        case "$1" in
            --query) query="$2"; shift $(( $# >= 2 ? 2 : 1 ));;
            --body-string) body_string="$2"; shift $(( $# >= 2 ? 2 : 1 ));;
            --agent) agent="$2"; shift $(( $# >= 2 ? 2 : 1 ));;
            --header) extra_headers+=( -H "$2" ); shift $(( $# >= 2 ? 2 : 1 ));;
            --mutates) _RT_MUTATES=1; shift;;
            *) echo "rt_curl: unknown flag: $1" >&2; return 2;;
        esac
    done

    local base
    base="$(rt_base_url)"
    if [ -z "$base" ]; then
        # No request was issued at all — record 0ms so the diagnostic can say so.
        _rt_record_elapsed "$_rt_t0"
        return 3
    fi

    local url="$base$path"
    [ -n "$query" ] && url="$url?$query"

    local headers=( -H "X-Runtime-Client: shell" -H "X-Mind-Home: ${PROJECT_ROOT:-}" )
    [ -n "$agent" ] && headers+=( -H "X-Mind-Agent: $agent" )
    headers+=( -H "X-Mind-Tenant: ${MIND_TENANT:-default}" )
    # FR-4 (BRD Shared-State-API): attach the daemon bearer token when one is
    # configured — ambient env, else .env.local (see _rt_api_token). Local file
    # read only, no remote indirection (respects the IRREDUCIBLY LOCAL contract).
    # Neither → no header → byte-identical to today's localhost-only calls. The
    # token is NOT added to headers[] (that array is curl's argv): both curl
    # calls below hand it to _rt_curl_bearer instead ().
    local _rt_tok
    _rt_token_into _rt_tok
    # Forward the calling session's SID (always-injected by bash-agent-inject,
    # guard-341/rb-386) so endpoints that record session attribution
    # (board_write reads x-mind-sid) are byte-compat with the CLI, which reads
    # MIND_SID from the env. Endpoints that ignore it are unaffected.
    [ -n "${MIND_SID:-}" ] && headers+=( -H "X-Mind-Sid: $MIND_SID" )
    if [ ${#extra_headers[@]} -gt 0 ]; then
        headers+=( "${extra_headers[@]}" )
    fi

    # Capture body + status in ONE curl call without tempfiles. Avoids:
    #   - mktemp subprocess
    #   - cygpath subprocess (needed only when -o /tmp/... is used on Windows)
    #   - cat subprocess
    #   - rm subprocess
    # Cumulative savings on Windows: ~200-400ms per call.
    #
    # We use a marker (`\n\x1f__RT_STATUS__:`) that cannot appear in JSON or
    # human-text response bodies. Curl's -w expression prints the marker AFTER
    # the response body, all to stdout. We split in bash and emit only the body.
    local RT_MARKER=$'\n\x1f__RT_STATUS__:'

    local result curl_rc
    if [ -n "$body_string" ]; then
        # --data-raw, NOT -d: curl interprets a leading "@" in a -d value as
        # "read body from this file" — a body like "@alpha — ..." (any board
        # post addressed to an agent) becomes a nonexistent-filename hard error
        # BEFORE any request is sent. With stderr swallowed below, that instant
        # rc=2 surfaces as return 3 and gets misdiagnosed as a slow daemon
        # timeout by the caller's recovery diagnostics (observed 2026-07-13,
        # : 4 consecutive "@alpha" board posts "timed out" at 60-180s
        # while every non-@ post landed instantly). --data-raw is byte-identical
        # to -d except it never file-expands @ (curl >= 7.43).
        # BODY GOES ON STDIN, NOT ARGV (). `--data-raw "$body_string"` put the
        # whole body on the command line, which CreateProcess caps at ~32,767 chars for
        # the composed total (guard-5634) and execve at MAX_ARG_STRLEN ~128KB per string
        # (guard-1187). That made any daemon write of a large field impossible from a
        # Windows box — a goal progress_note past ~32k became permanently unwritable
        # (WinError 206), with no smaller append that helps, because the bound is on the
        # whole value being re-sent. `printf` is a bash BUILTIN, so the pipe costs no
        # process and adds no argv.
        # `--data-binary`, NOT `--data-raw`: `@-` must be honored as "read stdin", and
        # --data-raw exists precisely to NOT expand @. Not a regression of the hazard
        # that chose --data-raw (: a body like "@alpha — ..." was read as a
        # filename and hard-failed before sending) — that hazard is now STRUCTURALLY
        # impossible rather than avoided by flag choice, because the only @-token here is
        # the fixed literal `@-` and no byte of the body is in argv to be expanded.
        # `--data-binary`, NOT `--data`: --data strips CR/LF when reading from a file
        # handle; --data-binary is byte-exact, which -raw's contract also was.
        result=$(printf '%s' "$body_string" | _rt_curl_bearer "$_rt_tok" -s --max-time "$RT_CURL_TIMEOUT" -X "$method" "${headers[@]}" \
            --data-binary @- -w "${RT_MARKER}%{http_code}" "$url" 2>/dev/null) || curl_rc=$?
        curl_rc=${curl_rc:-0}
    else
        result=$(_rt_curl_bearer "$_rt_tok" -s --max-time "$RT_CURL_TIMEOUT" -X "$method" "${headers[@]}" \
            -w "${RT_MARKER}%{http_code}" "$url" 2>/dev/null) || curl_rc=$?
        curl_rc=${curl_rc:-0}
    fi
    _RT_CURL_RC="$curl_rc"

    # curl prints the -w text last, so a whole reply ends in the marker plus
    # the 3-digit status. Split at that fixed position when it is there: the
    # glob forms below scan the whole reply, about 3 s for a 4.5 MB body on a
    # Windows box against about 0.5 s for these slices, and give the same two
    # strings (the marker cannot recur inside the last 3 characters). Any
    # other shape takes the glob path, unchanged.
    local status_code body _rt_n=${#result} _rt_ml=${#RT_MARKER}
    if [ "$curl_rc" -eq 0 ] && [ "$_rt_n" -ge $(( _rt_ml + 3 )) ] \
            && [[ "${result:_rt_n-_rt_ml-3:_rt_ml}" == "$RT_MARKER" ]]; then
        status_code="${result:_rt_n-3}"
        body="${result:0:_rt_n-_rt_ml-3}"
    # No marker means curl failed before writing anything (connection refused,
    # DNS failure, timeout). $() strips trailing newlines, so the marker is
    # the reliable splitter — but only if it's present.
    elif [ $curl_rc -ne 0 ] || [[ "$result" != *"${RT_MARKER}"* ]]; then
        if [ "$curl_rc" -eq 3 ]; then
            # curl rc=3 = URL MALFORMED — deterministic and LOCAL: the request
            # was never sent, so this is not "daemon unreachable" and neither
            # retry nor respawn can change the outcome (/guard-4418:
            # a justification sentence mis-bound to the agent-name positional
            # put spaces into a query param; the rc=3 was mapped to return 3,
            # rt_call respawned and retried, the wrapper burned the full
            # RT_CURL_TIMEOUT window, and rt_no_daemon_error then blamed
            # warmup/contention — the wrong tree, six times in one morning).
            # Return 2 (hard error, body-on-stderr contract) so no caller
            # retries a deterministic failure.
            echo "rt_curl: curl exit 3 (URL malformed) — request NEVER SENT: $url" >&2
            echo "  Likely cause: illegal characters (e.g. spaces) in a query or path segment —" >&2
            echo "  often a flag value or justification mis-bound to a positional argument." >&2
            return 2
        fi
        _rt_record_elapsed "$_rt_t0"
        return 3
    else
        status_code="${result##*${RT_MARKER}}"
        body="${result%${RT_MARKER}*}"
    fi
    _RT_STATUS="$status_code"
    _RT_BODY="$body"

    if [ -z "$status_code" ] || [ "$status_code" = "000" ]; then
        return 3
    fi

    if [ "$status_code" -ge 200 ] && [ "$status_code" -lt 300 ]; then
        return 0
    fi
    #  Change 2: routing-layer 404 ("no route for {method} {path}",
    # mind_api/src/server.py Response.error) means the endpoint does not exist
    # in the RUNNING daemon — typically because the route was added after the
    # daemon started (Mode 1 of ). Escalate rc 2->3 so rt_call takes
    # the auto-spawn/restart path instead of surfacing a hard 4xx to the
    # wrapper on the first call. Paired with Change 1: rt_call's rc==3 branch
    # runs rt_check_staleness, which sets RT_STALENESS_RESTART_PENDING, which
    # rt_ensure_running consumes to recycle the stale process.
    case "$body" in
        *"no route for "*) return 3;;
    esac
    return 2
}

rt_curl() {
    local rc=0
    _rt_curl_capture "$@" || rc=$?
    # Use printf %s rather than echo to avoid backslash interpretation in
    # response bodies that happen to contain escape sequences.
    case "$rc" in
        0) printf '%s' "$_RT_BODY" ;;
        2) printf '%s' "$_RT_BODY" >&2 ;;
    esac
    return "$rc"
}

# _rt_resend_safe <method> — may rt_call send this request AGAIN? ()
# Judges the outcome the last _rt_curl_capture left behind. Yes only when the
# first send provably did not apply it:
#   - a GET/HEAD/OPTIONS the caller did not mark --mutates. A GET CAN write:
#     board-read.sh --mark-read appends read receipts, and with --unread-only
#     a second send returns an EMPTY set because the lost first reply consumed
#     it — so that wrapper passes --mutates. Every other GET a core/scripts
#     wrapper sends is a read (routes and query flags checked 2026-09-23), so
#     a second send only re-reads;
#   - a 4xx refusal, including the routing-404 of a route a stale daemon lacks:
#     the daemon decides those before it writes anything;
#   - no reply because it never reached a daemon: no port file (curl never
#     ran), DNS failure (curl 6), connection refused (curl 7).
# No for everything else: a 2xx is applied, a 5xx can follow the write (a
# serialize failure does), and a timeout, reset or empty reply means only that
# the CLIENT gave up — the daemon may still apply the write.
_rt_resend_safe() {
    if [ -z "${_RT_MUTATES:-}" ]; then
        case "${1:-}" in
            GET|HEAD|OPTIONS|get|head|options) return 0 ;;
        esac
    fi
    case "${_RT_STATUS:-}" in
        4[0-9][0-9]) return 0 ;;
        '') ;;
        *) return 1 ;;
    esac
    case "${_RT_CURL_RC:-}" in
        ''|6|7) return 0 ;;
    esac
    return 1
}

# _rt_write_unknown <method> <path> — say plainly that a write got no reply,
# may already be applied, and was not sent again ().
_rt_write_unknown() {
    local how="no reply"
    case "${_RT_CURL_RC:-}" in
        28) how="no reply within RT_CURL_TIMEOUT=${RT_CURL_TIMEOUT}s" ;;
        52) how="an empty reply (connection closed)" ;;
        56) how="a reset connection" ;;
    esac
    echo "[runtime] WRITE OUTCOME UNKNOWN: $1 $2 got $how (curl exit ${_RT_CURL_RC:-?}${_RT_ELAPSED_MS:+, ${_RT_ELAPSED_MS}ms})." >&2
    echo "  The daemon may already have applied it, so it was NOT sent again (g-115-8129)." >&2
    echo "  Do NOT retry it in this turn (guard-7374): an empty read-back now cannot tell 'never landed' from 'still processing'." >&2
    echo "  Recheck later (next turn or iteration) by a key unique to this write, e.g. origin_signal or title." >&2
    echo "  Only if it is still absent then, send it again byte-identical; if both copies land, retire the extra (guard-5739)." >&2
}

# _rt_reply <method> <path> <rc> — hand the last captured reply to the caller
# exactly as rt_curl would, except that NO reply to a request that may already
# be applied comes back as 2, not 3. Every wrapper answers 3 with
# rt_try_autospawn and a SECOND rt_call; 2 is the code none of them retries.
_rt_reply() {
    case "$3" in
        0) printf '%s' "$_RT_BODY"; return 0 ;;
        2) printf '%s' "$_RT_BODY" >&2; return 2 ;;
        3) if _rt_resend_safe "$1"; then return 3; fi
           _rt_write_unknown "$1" "$2"
           return 2 ;;
    esac
    return "$3"
}

# rt_call <method> <path> [--query "..."] [--body-string "..."] [--agent NAME] [--mutates]
#
# Convenience wrapper: tries the daemon; auto-starts if down; returns the
# same exit codes as rt_curl. Wrappers usually call THIS and branch on
# exit 3: one rt_try_autospawn, then rt_no_daemon_error.
#
# A WRITE IS NEVER SENT TWICE (). rt_call sends a request again
# only when _rt_resend_safe says the first send provably did not apply it.
# A GET that writes must say so with --mutates.
# Before, both retry paths below re-sent unconditionally, and with the
# wrapper's own rc=3 retry ONE add-goal call wrote three goals (alpha,
# 2026-09-23) and another four, one RT_CURL_TIMEOUT apart (guard-7167).
#
# IMPORTANT: callers source this file under `set -euo pipefail`. A bare
# function call that returns nonzero would trip `set -e`. We guard the
# inner rt_curl calls with `|| true` so we can read $? without exiting.
rt_call() {
    local rc=0 out_rc=0 method="${1:-}" path="${2:-}"
    # Capture the first reply instead of streaming it; _rt_reply emits the
    # FINAL one. A streamed first body used to CONCATENATE with the retry
    # body on the caller's $() capture — observed 2026-07-18 as a doubled
    # goal-id ("") that made claim-liveness-check
    # INDETERMINATE and fail-opened the guard-1151 restart gate. And a first
    # ERROR body, which rt_curl prints to stderr, escaped before the retry
    # replaced it, so a 2>&1 caller read the stale verdict while rc said 0
    # (, zeta 2026-09-23).
    _rt_curl_capture "$@" || rc=$?
    if [ "$rc" -ne 3 ]; then
        # Daemon answered. If it's running stale code, rt_check_staleness
        # warns AND arms the auto-restart sentinel ( Change 1).
        rt_check_staleness
        # : the SUCCESS path must also CONSUME the sentinel. Before
        # this fix it armed RT_STALENESS_RESTART_PENDING and returned without
        # calling rt_ensure_running (the sole consumer) — and `export` scopes
        # the sentinel to THIS shell, so it died when the wrapper subprocess
        # exited and the next wrapper (a fresh process) never saw it. A
        # stale-but-RESPONSIVE daemon answers 200 (rc 0) or shape-corrupted
        # (rc 2), never rc 3, so it took this branch forever: armed a sentinel
        # no one consumed, served stale/corrupted JSON, never auto-healed
        # (the  JSONDecodeError class). Recycle in-shell NOW and retry
        # once so the caller receives fresh data. The guard mirrors
        # rt_ensure_running's own conditions so the hot path (fresh daemon →
        # PENDING unset) pays nothing, the one-shot (RESTARTED=1) is honored,
        # and RT_NO_AUTOSPAWN (health/test paths) observes true state without a
        # recycle attempt or a pointless retry against the un-recycled daemon.
        if [ "${RT_STALENESS_RESTART_PENDING:-0}" = "1" ] && \
           [ "${RT_STALENESS_RESTARTED:-0}" != "1" ] && \
           [ "${RT_NO_AUTOSPAWN:-0}" != "1" ]; then
            if rt_ensure_running; then
                if _rt_resend_safe "$method"; then
                    # REPLACE the stale reply, body and error body alike.
                    rc=0
                    _rt_curl_capture "$@" || rc=$?
                else
                    # The stale daemon already answered this write (2xx:
                    # applied; 5xx: unknown). The recycle above makes the NEXT
                    # call fresh; a second send here would write it twice.
                    echo "[runtime] $method $path was answered by the stale daemon (HTTP ${_RT_STATUS:-?}); daemon recycled, request NOT sent again (g-115-8129)" >&2
                fi
            fi
        fi
        _rt_reply "$method" "$path" "$rc" || out_rc=$?
        return "$out_rc"
    fi
    # rc==3: connection refused, no port, a routing-layer 404 escalated by
    # Change 2 (endpoint missing because the route post-dates the daemon), OR
    # a request that got no reply at all (timeout, reset, empty reply).
    # Run rt_check_staleness FIRST so the Mode-1 case (daemon up but stale,
    # missing the new route) arms RT_STALENESS_RESTART_PENDING — otherwise
    # rt_ensure_running would no-op on the still-up stale daemon and the
    # retry below would re-hit the same 404. ( Change 1 glue.)
    rt_check_staleness
    # : a write that may have landed after the client gave up is
    # not sent again, and comes back as 2 so the wrapper does not send it
    # either.
    if ! _rt_resend_safe "$method"; then
        _rt_reply "$method" "$path" 3 || out_rc=$?
        return "$out_rc"
    fi
    # : the re-send below overwrites what the first send left behind, so
    # read it now. Both sends count as "timed out twice against a live daemon" only
    # when the SAME daemon process swallowed both (the pid file did not change across
    # rt_ensure_running): a daemon respawned in between is cold, and the wrapper's
    # autospawn retry is what reaches it once it is warm.
    local first_timed_out=0 pid_before="" pid_after=""
    [ "${_RT_CURL_RC:-}" = 28 ] && first_timed_out=1
    { read -r pid_before < "$RT_PID_FILE"; } 2>/dev/null || true
    # Try to spawn / recycle and retry once.
    if rt_ensure_running; then
        { read -r pid_after < "$RT_PID_FILE"; } 2>/dev/null || true
        rc=0
        _rt_curl_capture "$@" || rc=$?
        if [ "$rc" -eq 3 ] && [ "$first_timed_out" = 1 ] && [ "${_RT_CURL_RC:-}" = 28 ] \
           && [ -n "$pid_before" ] && [ "$pid_before" = "$pid_after" ]; then
            _rt_note_double_timeout
        fi
        _rt_reply "$method" "$path" "$rc" || out_rc=$?
        return "$out_rc"
    fi
    rt_warn "daemon unreachable and auto-start failed"
    return 3
}

# DAEMON-ONLY (2026-05-14 cutover): print a loud error when the daemon is
# unreachable and the auto-spawn attempt also failed. Replaces _fallback_exec.
# See .claude/rules/no-python-cli-fallback.md.
#
# Verify-before-report (2026-05-20): rt_curl returns rc=3 on EITHER a true
# connection failure OR a request that exceeded RT_CURL_TIMEOUT.
#
# CORRECTED 2026-08-02 (, measured on a fleet box). This comment used to
# claim "the wrapper's rt_try_autospawn then fails because the daemon's port is
# still bound (so a new spawn cannot bind)". That is FALSE and was load-bearing
# misinformation: mind-api-start.sh has an explicit idempotent fast-path (its
# header line 10, and the L396 "daemon already running (fast-path...)" exit 0)
# that returns success WITHOUT attempting a bind. So against a healthy-but-slow
# daemon rt_try_autospawn SUCCEEDS, and any wrapper that retries on rc=3 issues
# the same slow request a SECOND time. Measured: RT_CURL_TIMEOUT=5 cost 20.2s
# wall (4x the ceiling), not 5s. A reader trusting the old comment would budget
# 1x the ceiling for a timeout when the real cost is ~2x — which is exactly how
# owncloud-pull.sh's ~190s silent window survived review on three boxes.
# Since  rt_try_autospawn declines for a read whose two rt_call sends both
# timed out against a live daemon, so the wrapper's retry no longer adds a third and
# fourth send to that case; any other rc=3 still costs the second send.
# Wrappers must probe rt_is_up before treating rc=3 as "absent" (guard-597).
#
# Without verification, BOTH paths surface the same
# "daemon is unreachable" message — even though in the timeout case the
# daemon is healthy and the original request was just slow (OneDrive
# write-lock contention is the canonical cause). This probe fixes the
# diagnostic: a fast /v1/admin/health hit distinguishes "truly down" from
# "slow but alive." Both paths still exit 1; only the message changes.
rt_no_daemon_error() {
    local cmd="${1:-<wrapper>}"

    # Recover the MEASURED elapsed for THIS wrapper's last failed rt_curl
    # (). Absent file, foreign PID, or a non-numeric record ALL mean
    # UNMEASURED — never substitute a guess. Read-and-remove makes it one-shot,
    # so a later failure that reaches here without an intervening rt_curl
    # reports "not measured" instead of an earlier call's time.
    local elapsed_ms="" _rec_pid="" _rec_ms=""
    if [ -n "${RT_ELAPSED_FILE:-}" ] && [ -r "$RT_ELAPSED_FILE" ]; then
        read -r _rec_pid _rec_ms < "$RT_ELAPSED_FILE" 2>/dev/null || true
        case "${_rec_ms:-}" in
            ''|*[!0-9]*) ;;
            *) [ "${_rec_pid:-}" = "$$" ] && elapsed_ms="$_rec_ms";;
        esac
        rm -f "$RT_ELAPSED_FILE" 2>/dev/null || true
    fi

    # Fast health probe (1s max) before declaring unreachable. rt_is_up uses
    # the same --max-time 1 budget as elsewhere in this file.
    if rt_is_up; then
        local port
        port="$(rt_port)"

        local bound_ms=0
        case "${RT_CURL_TIMEOUT:-}" in
            ''|*[!0-9]*) bound_ms=0;;
            *) bound_ms=$(( RT_CURL_TIMEOUT * 1000 ));;
        esac

        # A failure that never approached the bound is NOT a timeout, and every
        # cause listed further down is a SLOWNESS cause that the elapsed time
        # excludes. Follow platform-check.sh's "refusing to answer" exits: state the
        # measured fact and refuse to answer the rest rather than name a cause
        # the evidence rules out.
        if [ -n "$elapsed_ms" ] && [ "$bound_ms" -gt 0 ] \
           && [ "$elapsed_ms" -lt $(( bound_ms * 9 / 10 )) ]; then
            echo "ERROR: request FAILED after ${elapsed_ms}ms against a REACHABLE daemon." >&2
            echo "  Wrapper: $cmd" >&2
            echo "  Daemon health: OK (port ${port:-?})" >&2
            echo "  Measured: ${elapsed_ms}ms elapsed; RT_CURL_TIMEOUT=${RT_CURL_TIMEOUT}s (${bound_ms}ms) was NOT reached." >&2
            echo "  refusing to name a cause — this is NOT a timeout. Warmup, a cold request and" >&2
            echo "  lock contention are all excluded by the elapsed time." >&2
            echo "  Fact-gathering (none of these assume a cause):" >&2
            echo "    1. Inspect mind_api/state/spawn.log around this timestamp." >&2
            echo "    2. Confirm the base URL is well-formed: ${MIND_RUNTIME_URL:-<unset>} (port ${port:-?})." >&2
            echo "    3. Check http_proxy/https_proxy/all_proxy — a proxy intercepting 127.0.0.1 fails fast." >&2
            echo "  Do NOT raise RT_CURL_TIMEOUT: the bound was not reached, so it is not the constraint." >&2
            exit 1
        fi

        if [ -n "$elapsed_ms" ]; then
            echo "ERROR: daemon is REACHABLE but the request did not complete within RT_CURL_TIMEOUT=${RT_CURL_TIMEOUT}s (measured ${elapsed_ms}ms)." >&2
        else
            echo "ERROR: daemon is REACHABLE but the request FAILED; elapsed was NOT measured (RT_CURL_TIMEOUT=${RT_CURL_TIMEOUT}s is the configured bound, not an observation)." >&2
        fi
        echo "  Wrapper: $cmd" >&2
        echo "  Daemon health: OK (port ${port:-?})" >&2
        echo "  Possible causes (do not assume the first): a one-time daemon warmup on the FIRST" >&2
        echo "  request after idle (measured 73-99s across 3 boxes, 2026-08-14 g-115-6189 — retrieve.sh" >&2
        echo "  now defaults its own bound to 240s for this reason); a large/cold request; or write" >&2
        echo "  contention (sync lock on world/*.jsonl — _atomic_write retries 10x, worst case ~22s)." >&2
        echo "  Recovery options:" >&2
        echo "    1. Retry — warmup is paid once per daemon idle period; contention is transient (<30s)." >&2
        echo "    2. Raise RT_CURL_TIMEOUT (current: ${RT_CURL_TIMEOUT}s) for this call if recurrent." >&2
        echo "    3. Inspect mind_api/state/spawn.log for _atomic_write retry storms." >&2
        echo "    4. Inspect meta/file-contention-telemetry.jsonl — written ONLY on lock contention" >&2
        echo "       (_fileops.py), so its ABSENCE means no contention was recorded and rules that cause OUT." >&2
        exit 1
    fi

    echo "ERROR: daemon is unreachable and could not be auto-spawned." >&2
    echo "  Wrapper: $cmd" >&2
    echo "  Probe: GET ${MIND_RUNTIME_URL:-http://127.0.0.1:?}/v1/admin/health  failed" >&2
    echo "  Recovery options:" >&2
    echo "    1. Start the daemon manually: bash core/scripts/mind-api-start.sh" >&2
    echo "    2. Check mind_api/state/daemon.log for crash diagnostics" >&2
    echo "    3. See .claude/rules/no-python-cli-fallback.md for the rationale" >&2
    exit 1
}

# DAEMON-ONLY (2026-05-14 cutover): try to spawn the daemon, return rc=0 if
# it's now reachable, rc=1 if spawn failed. Used by wrappers on first rc=3.
# Single retry — if the second call still rc=3, wrapper calls rt_no_daemon_error.
# Declines (rc=1, nothing spawned) for a read whose two rt_call sends both timed out
# against a daemon that still answers its health check ().
rt_try_autospawn() {
    # Same opt-in guard as rt_ensure_running — the wrapper rc=3 branch calls
    # THIS function (which shells mind-api-start.sh), so it must short-circuit
    # too or RT_NO_AUTOSPAWN=1 callers still spawn a daemon via the script.
    if [ "${RT_NO_AUTOSPAWN:-0}" = "1" ]; then
        return 1
    fi
    # : this wrapper's rt_call just timed out on BOTH sends and the daemon
    # still answers its health check. The spawn below would succeed on
    # mind-api-start.sh's fast path (nothing to start) and the wrapper would send the
    # same request two more times. Decline: rc=1 takes the wrapper to
    # rt_no_daemon_error, which names the daemon as reachable but slow. A DOWN daemon
    # (the probe fails) still spawns and retries, as does every failure that was not
    # a double timeout.
    if _rt_double_timeout_pending && rt_is_up; then
        echo "[runtime] timed out on both of rt_call's sends (RT_CURL_TIMEOUT=${RT_CURL_TIMEOUT}s each) and the daemon answers its health check: the request was not sent again (g-115-13504)." >&2
        return 1
    fi
    # RT_SPAWN_SCRIPT is a test seam (): a test of this function must not
    # reach the real launcher.
    local spawn_script="${RT_SPAWN_SCRIPT:-$PROJECT_ROOT/core/scripts/mind-api-start.sh}"
    if [ ! -x "$spawn_script" ] && [ ! -f "$spawn_script" ]; then
        return 1
    fi
    # Capture the launcher's stderr and RE-EMIT it on failure ().
    # `>/dev/null 2>&1` discarded it, so the shared-runtime claim REFUSAL --
    # 542 bytes naming the cause AND the two fixes -- reached nobody: the
    # caller saw only rt_no_daemon_error's generic "daemon is unreachable".
    # Safe as a command substitution: mind-api-start.sh redirects the daemon's
    # own fds to $SPAWN_LOG inside a `>/dev/null 2>&1` subshell, so no child
    # holds this pipe open. Declared before assignment -- `local x="$(...)"`
    # would mask the exit status behind local's own rc.
    local spawn_err
    spawn_err="$(bash "$spawn_script" 2>&1 >/dev/null)" || {
        [ -n "$spawn_err" ] && printf '%s\n' "$spawn_err" >&2
        return 1
    }
    rt_wait_for_ready
}

# Silent liveness probe — used by rt_try_autospawn. Hits the health endpoint
# and treats any HTTP response as alive.
rt_curl_silent_health() {
    local port
    port="$(rt_port)"
    [ -z "$port" ] && return 1
    _rt_health_curl -s --max-time 2 -o /dev/null -w '%{http_code}' "http://127.0.0.1:${port}/v1/admin/health" 2>/dev/null | grep -qE '^(200|400|404)$'
}
