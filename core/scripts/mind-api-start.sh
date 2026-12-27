#!/usr/bin/env bash
# mind-api-start.sh — Idempotent daemon spawn with crash recovery.
#
# Called from three sites:
#   1. SessionStart hook (sessionstart-orchestrator.sh Step 0)
#   2. /start <agent> skill (IDLE Step 3 / UNINITIALIZED Phase C / observer)
#   3. Wrapper auto-spawn on rc=3 (_runtime.sh rt_ensure_running)
#
# Behavior contract:
#   - Idempotent: if daemon is alive and responsive, exit 0 immediately.
#   - Crash recovery: stale PID file (PID dead) → clean up and respawn.
#   - Unresponsive recovery: PID alive but not responding to health probe
#     → SIGTERM → wait for it to stop answering, then for the requests it is
#     still serving to drain (MIND_API_DRAIN_SECONDS, default 10; see
#     _daemon_drain_wait.sh) → SIGKILL if still alive → clean up → respawn.
#   - Spawn: launch daemon detached, wait up to 10s for socket readiness.
#   - Exit 0 on success, exit 1 on spawn failure.
#
# This script MUST complete (exit) before the caller re-probes — it does
# NOT hold the foreground waiting on the daemon process.

set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=/dev/null
source "$SCRIPT_DIR/_paths.sh"

# : THE TEST HATCH LIFTS THE REFUSAL, NEVER THE SCRUB.
# When PYTEST_CURRENT_TEST is set this launcher is NOT the "deliberate operator"
# that _runtime.sh's rt_spawn exemption assumed — the shared-runtime gate below
# already says so in as many words. That gate REFUSES such a spawn and
# MIND_ALLOW_SHARED_DAEMON_FROM_TEST lifts the refusal; until 2026-09-02 it
# lifted the dirty ENVIRONMENT with it, because this launcher spawned with the
# caller env intact while rt_spawn scrubbed. Measured (alpha, desktop-host):
# seven --restart recycles from inside pytest spawned the SHARED daemon carrying
# guard-955's mandatory STORAGE_BACKEND=local, the daemon resolved LocalBackend
# on an own-cloud box, and every daemon-mediated world write from that box
# stayed on the local mirror for six hours (00:34:27Z -> 06:52:47Z). guard-2617:
# the DAEMON resolves the backend, so the only environment that matters is the
# one it is handed.
# : THE SCRUB IS KEYED TO THE SHARED DAEMON, NOT ONLY TO A TEST PARENT.
# The callers that start the shared daemon through this launcher are not operators
# either: the git post-merge and post-commit hooks, rt_try_autospawn, the endpoint
# flip, the SessionStart hook and framework_pull run with whatever environment
# THEIR parent carried. A loop close launched with STORAGE_BACKEND=local pinned
# reached the shared daemon through post-merge on 2026-10-28 and the box served a
# LocalBackend daemon for twelve minutes. So a spawn into the SHARED runtime dir is
# scrubbed whoever the caller is (RT_IS_SHARED below), and .env.local plus the
# environment registry decide the daemon's identity (rb-3703). The one way to hand
# the shared daemon a hand-set identity is an explicit --keep-env. A spawn into an
# ISOLATED RUNTIME_DIR from a non-test parent stays unscrubbed: hand-set env
# shaping a private daemon is what the isolation is for.
# The key list lives in _daemon_env_scrub.sh: ONE definition, TWO spawn sites.
# Sourced at top level here (this launcher is not on a hot path); rt_spawn
# sources it lazily INSIDE its subshell on purpose — _runtime.sh is declared
# IRREDUCIBLY LOCAL for the per-Bash-call latency budget. Do not "unify" those.
# shellcheck source=/dev/null
source "$SCRIPT_DIR/_daemon_env_scrub.sh"
# : who owns the pid in daemon.pid (this host or another). One definition,
# two callers (this file and _runtime.sh rt_spawn): the _daemon_host_hold.sh header.
# shellcheck source=/dev/null
source "$SCRIPT_DIR/_daemon_host_hold.sh"
# : wait for a stopping daemon to finish its in-flight requests before the
# force-kill. One definition, two callers (this file and _runtime.sh rt_daemon_kill).
# shellcheck source=/dev/null
source "$SCRIPT_DIR/_daemon_drain_wait.sh"
# : the protected-workspace vessel exemption. One definition, two callers
# (this file and _runtime.sh rt_spawn): the _protected_root_gate.sh header.
# shellcheck source=/dev/null
source "$SCRIPT_DIR/_protected_root_gate.sh"
# : is this launch beneath a pytest process, env var or not? One definition,
# two callers (this file and _runtime.sh rt_shared_claim_from_pytest): the _under_pytest.sh header.
# shellcheck source=/dev/null
source "$SCRIPT_DIR/_under_pytest.sh"

# B16: RUNTIME_DIR override isolates the daemon's runtime files so a
# daemon-integration test can spawn a daemon without hijacking the live one's
# PROJECT_ROOT/mind_api/state. Unset (production default) -> the canonical path,
# byte-identical to prior behavior. Mirrors lifecycle.runtime_dir / owncloud_sync.
RT_DIR="${RUNTIME_DIR:-$PROJECT_ROOT/mind_api/state}"
PID_FILE="$RT_DIR/daemon.pid"
PORT_FILE="$RT_DIR/daemon.port"
PARENT_PID_FILE="$RT_DIR/daemon.parent.pid"
HOST_FILE="$RT_DIR/daemon.host"
SPAWN_LOG="$RT_DIR/spawn.log"

# --restart forces a recycle even when the daemon is healthy-and-responsive.
# Plain (no-arg) mind-api-start.sh stays health-only idempotent (a responsive
# daemon exits 0 without restart) — guard-559 warns callers NOT to rely on it
# to clear a stale-but-200 daemon, which is exactly why the post-commit hook
# passes --restart-if-stale after a daemon-code commit.
# --restart-if-stale () is --restart that SKIPS the recycle when the live daemon already
# serves the on-disk HEAD. Only the two commit hooks pass it, so an operator's --restart still
# recycles unconditionally. An unknown freshness (no git_head_sha, a packed ref) recycles.
# --keep-env is an OPERATOR's explicit choice to hand the SHARED daemon the calling
# shell's environment as it stands (the spawn's scrub is skipped, ).
# Automated callers never pass it, and a pytest parent is scrubbed regardless.
FORCE_RESTART=0
RESTART_IF_STALE=0
KEEP_ENV=0
for arg in "$@"; do
    case "$arg" in
        --restart) FORCE_RESTART=1 ;;
        --restart-if-stale) FORCE_RESTART=1; RESTART_IF_STALE=1 ;;
        --keep-env) KEEP_ENV=1 ;;
        *) echo "[daemon-start] unknown arg: $arg (accepts: --restart, --restart-if-stale, --keep-env)" >&2; exit 2 ;;
    esac
done

# ─── Helpers ──────────────────────────────────────────────────────────────────

_log() {
    local stamp
    stamp="$(date +%Y-%m-%dT%H:%M:%S)"
    cap_log_file "$SPAWN_LOG"   # guard-586 inline rotation (see _paths.sh)
    echo "[$stamp] daemon-start: $*" >> "$SPAWN_LOG" 2>/dev/null || true
}

_is_pid_alive() {
    local pid="$1"
    [ "$pid" -gt 0 ] 2>/dev/null || return 1
    kill -0 "$pid" 2>/dev/null && return 0
    # : from Git Bash `kill -0` cannot see a NATIVE Windows pid. The daemon is one (its
    # pid is written by the python process itself), and `kill -0 <that pid>` read "No such process"
    # for a daemon that was alive and answering /v1/admin/health (the builtin, /usr/bin/kill and
    # kill -W alike). tasklist lists the Windows pid table, the namespace daemon.pid is written in.
    # It exists only where that table is reachable, so everywhere else `kill -0` is the whole
    # answer. MSYS_NO_PATHCONV=1 with single slashes is the ONE slash workaround (guard-5681:
    # doubling the slash as well re-breaks it). A tasklist that errors prints no row, which reads
    # as "not listed": the verdict this function gave before the fallback existed.
    command -v tasklist >/dev/null 2>&1 || return 1
    local rows
    rows="$(MSYS_NO_PATHCONV=1 tasklist /FI "PID eq $pid" 2>/dev/null | grep -cE "[[:space:]]${pid}[[:space:]]")" || rows=0
    [ "${rows:-0}" -gt 0 ]
}

_health_probe() {
    local port="$1"
    # LIVENESS, not authorization: any HTTP status proves the daemon answered.
    # `curl -f` fails on 4xx, so with MIND_API_TOKEN set (FR-4, server.py) this
    # probe read a perfectly healthy daemon as DEAD -- 401 IS a response.
    # Measured 2026-09-04 (): daemon bound and serving on
    # 0.0.0.0, `-f` rc=22, and --restart reported "did not become ready within
    # 10s". %{http_code} is "000" ONLY when no HTTP response arrived at all
    # (connection refused / timeout: rc=7), which is the real dead signal.
    # Deliberately NOT fixed by teaching this third client to attach the bearer:
    # a liveness probe needs a RESPONSE, not a credential, and keeping the token
    # out of this script keeps the delivery surface to the two rt clients.
    local code
    code="$(curl -s -o /dev/null -w '%{http_code}' --max-time 2 \
        "http://127.0.0.1:${port}/v1/admin/health" 2>/dev/null)"
    [ -n "$code" ] && [ "$code" != "000" ]
}

# _healthy_and_writable PORT — liveness AND write-path check in ONE request.
#
# Used at EVERY "the daemon is already running, exit 0" decision in this
# script — the pre-lock fast path, the came-up-during-lock-wait re-probe, and
# the in-lock recycle decision. All three are doors to the same verdict, and a
# gate is only as broad as its entry points (guard-3448): fixing one would
# leave a wedged daemon declared alive by the other two.
#
# : _health_probe above answers "did the daemon respond?" — and
# that answered 200 in 0.2ms right through a total box-wide WM-write freeze.
# A daemon can be perfectly responsive and structurally unable to write, and
# the fast path below exits 0 on exactly that daemon, so the wedge class had
# no recovery path at all: every caller was told "already running" and left.
#
# This reads the write-path verdict the daemon now reports FROM THE SAME
# SINGLE REQUEST the fast path already made — no extra round trip, and the
# verdict is process-memory only, so no store access is added either.
#
# Deliberately NOT folded into _health_probe: that one is also the
# _kill_escalate wait loop's probe, where discarding the body and failing
# fast is the correct behaviour. Liveness and readiness stay separate
# questions with separate probes.
#
# FAIL-SAFE DIRECTION IS DELIBERATE: an ABSENT write_path_wedged field (a
# daemon predating this change, or one whose diagnostic errored to null)
# reads as NOT wedged, so behaviour is unchanged rather than restart-happy.
# A wrong restart kills a daemon serving every agent on the box; a missed
# wedge only leaves today's behaviour in place.
_healthy_and_writable() {
    local port="$1"
    local body code
    body="$(_dhh_health "$port" 2 "$PROJECT_ROOT")"  # _daemon_host_hold.sh: it names this home
    code="${body##*$'\n'}"
    [ -n "$code" ] && [ "$code" != "000" ] || return 1
    [ "$code" != "421" ] || return 1  # not this home's daemon: it was renamed, or this is a copy (server.py)
    if printf '%s' "$body" \
        | grep -qE '"write_path_wedged"[[:space:]]*:[[:space:]]*true'; then
        _log "daemon on port $port is RESPONSIVE BUT ITS WRITE PATH IS WEDGED — declining the already-running verdict so the recycle path can recover it (g-115-10019)"
        _log "  verdict: $(printf '%s' "$body" | grep -oE '"write_path":[^}]*}' | head -1)"
        return 1
    fi
    return 0
}

_read_pid() {
    [ -f "$PID_FILE" ] || return 1
    local pid
    pid="$(cat "$PID_FILE" 2>/dev/null | tr -d '[:space:]')"
    [ -n "$pid" ] && echo "$pid"
}

_read_port() {
    [ -f "$PORT_FILE" ] || return 1
    local port
    port="$(cat "$PORT_FILE" 2>/dev/null | tr -d '[:space:]')"
    [ -n "$port" ] && echo "$port"
}

#  v3: read the py.exe launcher PID written by the daemon at
# startup. Returns empty string when the file is absent (older daemon
# predating the v3 fix, daemon spawned without a launcher, foreground
# debugger run) — _force_kill_tree treats empty as "skip parent kill, child
# kill alone is best-effort."
_read_parent_pid() {
    [ -f "$PARENT_PID_FILE" ] || return 1
    local pid
    pid="$(cat "$PARENT_PID_FILE" 2>/dev/null | tr -d '[:space:]')"
    [ -n "$pid" ] && echo "$pid"
}

_clean_runtime_files() {
    rm -f "$PID_FILE" "$PORT_FILE" "$PARENT_PID_FILE" "$HOST_FILE" 2>/dev/null || true
}

# : daemon.pid names a daemon on ANOTHER host that is still heartbeating.
# Cleaning the files, signalling the pid or spawning over them would take that
# daemon's files (or a same-numbered local process), so do none of it. Exit 1
# matches the shared-runtime claim gate (); the EXIT trap releases the lock.
_daemon_host_refuse() {
    _log "REFUSED: daemon.pid (PID=$1) was published by host $_dhh_host, not this host; heartbeat ${_dhh_age}s old, held for ${_DHH_HOLD_SECONDS}s. Not cleaning, signalling or spawning over it."
    echo "[daemon-start] REFUSED: $PID_FILE names a daemon on host '$_dhh_host', heartbeat ${_dhh_age}s old." >&2
    echo "[daemon-start]   A state dir shared across hosts holds ONE daemon. Give this host its own runtime dir (RUNTIME_DIR), or wait for the heartbeat to pass ${_DHH_HOLD_SECONDS}s if that host is gone." >&2
    exit 1
}

# _acquire_spawn_lock / _release_spawn_lock — wrapper-side spawn mutex.
# Mirrors _runtime.sh rt_acquire_spawn_lock / rt_release_spawn_lock; both
# call sites share the SAME lock file ($RT_DIR/daemon.wrapper.lock) so
# mind-api-start.sh and rt_ensure_running coordinate. Without this, two
# concurrent /start invocations or a /start racing a wrapper auto-spawn
# both pass the alive-check and both launch a daemon — the loser's
# _spawn_lock branch refuses at bind time but the process started, bound
# briefly, and only the 10s self-supersession poll converges.
#
# 45s stale TTL = daemon _spawn_lock TTL (30s) + spawn ready window (5s)
# + margin so a wedged spawn is recoverable. Stale-break is immediate-retry.
_acquire_spawn_lock() {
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
            # Same fix as rt_acquire_spawn_lock in _runtime.sh, which guards the
            # same lock file: a lock that vanished mid-check is not stale, and
            # GNU `stat -f %m` prints a report, not an mtime. Non-numeric = fresh.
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

_release_spawn_lock() {
    rm -f "$RT_DIR/daemon.wrapper.lock" 2>/dev/null || true
}

# _kill_escalate PID [PORT] — SIGTERM → short graceful wait → caller follows
# up with _force_kill_tree for guaranteed reap.
#
#  v3: the wait loop now uses HEALTH PROBE (curl) when PORT is
# available, falling back to _is_pid_alive only when no port is known. The
# original kill -0 loop false-negatives on MSYS Git Bash against detached
# native-Windows processes (the same fault that motivated 's
# idempotency-check fix; the wait loop was the second site that never got
# the same treatment), exiting at the first 100ms iteration and logging a
# misleading "PID X exited after SIGTERM" while the daemon was still serving.
#
# The graceful window is intentionally short (1.5s vs the old 5s). The
# daemon's signal handler runs in microseconds; if it hasn't gracefully
# exited inside 1.5s it isn't going to, and the unconditional Windows
# tree-kill that follows (in the caller) is the authoritative reap. Long
# SIGTERM windows just delay the spawn and prolong the wrapper-side lock.
#
# What the 1.5s bounds is the time to STOP ANSWERING, not the time to exit
# (). A daemon that has stopped answering may still be finishing the
# requests it was serving: it closes its socket first and exits when they are done,
# so the probe below reads "gone" while the process lives on. daemon_drain_wait then
# waits for the PROCESS, bounded by MIND_API_DRAIN_SECONDS (_daemon_drain_wait.sh),
# before the caller's force-kill cuts whatever is left.
_kill_escalate() {
    local pid="$1"
    local port="${2:-}"
    _log "sending SIGTERM to PID $pid (graceful window: ~1.5s wall, port=${port:-none})"
    kill -TERM "$pid" 2>/dev/null || true

    # Wall-clock-bounded wait: short-timeout curl probes capped at ~1.5s
    # total. The probe uses --max-time 0.3 (not 2) so a frozen daemon
    # holding the port doesn't blow past the documented budget. 5 iters
    # × (0.3s probe + 0.1s sleep) = 2s absolute worst case (typically <1s
    # when the daemon exits cleanly because the probe fails fast on
    # connection refused).
    local waited=0
    local max_iters=5
    while [ "$waited" -lt "$max_iters" ]; do
        if [ -n "$port" ]; then
            # Inline curl (NOT _health_probe — that uses --max-time 2 which
            # is appropriate for liveness checks but too slow for a tight
            # kill loop). A connection-refused returns near-instantly; only
            # a hung-but-bound daemon hits the 0.3s ceiling.
            # Same 401-is-alive correction as _health_probe (): with a
            # token set, `-f` would report a live daemon as gone and this loop
            # would declare a graceful exit that never happened.
            _kill_code="$(curl -s -o /dev/null -w '%{http_code}' --max-time 0.3 \
                "http://127.0.0.1:${port}/v1/admin/health" 2>/dev/null)"
            if [ -z "$_kill_code" ] || [ "$_kill_code" = "000" ]; then
                _log "PID $pid no longer responding on port $port (graceful exit detected in iter $((waited + 1)))"
                daemon_drain_wait "$pid" _log || true
                return 0
            fi
        else
            if ! _is_pid_alive "$pid"; then
                _log "PID $pid no longer alive (kill -0; graceful exit detected in iter $((waited + 1)))"
                return 0
            fi
        fi
        sleep 0.1
        waited=$((waited + 1))
    done
    _log "PID $pid still responding after ~1.5s — caller will force-kill the tree"
}

# _force_kill_tree CHILD_PID [PARENT_PID] — guaranteed reap of the daemon
# process tree on Windows.
#
#  v3 BULLETPROOF FIX. The previous tree-kill on Windows looked up
# the parent via Get-CimInstance Win32_Process -Filter "ProcessId=$child"
# .ParentProcessId. When the child had already exited from SIGTERM (which
# happens in ~17% of recycle cycles), Get-CimInstance returned null, the
# inner if-block was skipped, and the py.exe parent was orphaned. Empirical
# evidence: 35 orphan daemon pairs accumulated over 204 spawns in 37 hours
# (the snapshot the user surfaced 2026-05-22).
#
# v3 fix: kill BOTH PIDs by KNOWN values (read from daemon.parent.pid +
# daemon.pid). No lookup chain. PARENT_PID is optional (empty when no
# parent.pid file exists — older daemon, foreground debugger, etc.); in
# that case only the child is killed.
#
# Each Stop-Process is gated by a Get-CimInstance CommandLine sanity check
# against 'mind_api' (relaxed from 'mind_api\.src' so we still match the
# launcher's `py -3 -m mind_api.src` line under any future renaming). This
# guards against PID reuse: if the PID now names a different process, the
# CommandLine won't match and Stop-Process is skipped.
#
# Output is captured + logged (NOT silenced with >/dev/null). The previous
# code's blanket `>/dev/null 2>&1 || true` made every kill failure invisible,
# which is why this regression survived multiple "fix" attempts.
_force_kill_tree() {
    local child_pid="$1"
    local parent_pid="${2:-}"
    case "$(uname -s 2>/dev/null || echo unknown)" in
        MINGW*|MSYS*|CYGWIN*) ;;
        *)
            # POSIX: just SIGKILL the child (no py.exe launcher layer).
            if [ -n "$child_pid" ] && _is_pid_alive "$child_pid"; then
                kill -KILL "$child_pid" 2>/dev/null || true
                _log "force-killed POSIX child PID $child_pid"
            fi
            return 0
            ;;
    esac

    # Normalize empty PIDs to 0 sentinel so PowerShell sees a number.
    # Kill-Guarded checks <=0 and skips.
    local pp="${parent_pid:-0}"
    [ -z "$pp" ] && pp=0
    local cp="${child_pid:-0}"
    [ -z "$cp" ] && cp=0

    # PowerShell script: kill each known PID with CommandLine sanity check,
    # return one structured line for spawn.log.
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
    _log "force-kill-tree child=$cp parent=$pp -> ${result:-<no-output>}"
}

# _sweep_orphan_daemons CURRENT_CHILD_PID CURRENT_PARENT_PID — belt-and-suspenders
# scan for any mind_api.src processes whose PID is NOT in the current
# {child, parent} pair, and kill them. Catches orphans from past spawns
# whose kill silently failed (the residual failure mode this whole patch
# addresses). Safe to run as a no-op when no orphans exist.
#
# CURRENT_CHILD_PID + CURRENT_PARENT_PID identify the daemon we want to
# KEEP alive (the one whose PIDs are in daemon.pid + daemon.parent.pid).
# Pass empty strings to "kill them all" — used when we are about to spawn
# a fresh daemon and there should be no surviving mind_api.src processes.
_sweep_orphan_daemons() {
    local keep_child="${1:-}"
    local keep_parent="${2:-}"
    case "$(uname -s 2>/dev/null || echo unknown)" in
        MINGW*|MSYS*|CYGWIN*) ;;
        *)
            # POSIX implementation: pgrep for python processes whose cmdline
            # contains 'mind_api.src'. POSIX never had the orphan problem
            # (clean process group semantics) so this is preventive only.
            local pids
            pids="$(pgrep -f 'python.* -m mind_api\.src' 2>/dev/null | tr '\n' ' ')"
            local killed=0
            for p in $pids; do
                [ "$p" = "$keep_child" ] && continue
                [ "$p" = "$keep_parent" ] && continue
                kill -KILL "$p" 2>/dev/null && killed=$((killed + 1)) || true
            done
            [ "$killed" -gt 0 ] && _log "orphan-sweep POSIX killed $killed mind_api.src processes (kept child=${keep_child:-none} parent=${keep_parent:-none})"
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
            Write-Output \"clean (no orphans; alive=[\$(\$kept -join ',')])\"
        }
    "
    local result
    result="$(powershell.exe -NoProfile -Command "$ps_script" 2>&1)" || true
    # Always log; the "clean" line confirms the sweeper ran and saw a healthy
    # process state, which is itself valuable telemetry. Skip log when the
    # sweep saw nothing AND we have no current daemon yet (avoids noise on
    # the very first spawn after a clean repo checkout).
    if [ -n "$result" ]; then
        case "$result" in
            "clean"*)
                # Only log clean state when we have a current daemon — proves the
                # sweep matched our published PIDs. Otherwise skip.
                if [ "$keep_c" != "0" ] || [ "$keep_p" != "0" ]; then
                    _log "orphan-sweep: $result"
                fi
                ;;
            *)
                _log "orphan-sweep: $result"
                ;;
        esac
    fi
}

# _python_launcher — prefer py -3 on Windows (avoids MS Store stub), fall
# back to python3. Same logic as _runtime.sh rt_python_launcher.
_python_launcher() {
    case "$(uname -s 2>/dev/null || echo unknown)" in
        MINGW*|MSYS*|CYGWIN*)
            if py -3 --version >/dev/null 2>&1; then
                echo "py -3"
            fi
            #  v3: NO bare-python3 fallback on Windows. A
            # POSIX/MSYS-flavored Git-bash python3 makes the daemon resolve
            # a RELATIVE WORLD_DIR and mkdir-mirror the cruft tree before
            # crash-looping. Empty output -> the `[ -z "$py_cmd" ]` guard
            # at the call site aborts loudly. Symmetric with
            # _runtime.sh rt_python_launcher.
            ;;
        *)
            if python3 --version >/dev/null 2>&1; then
                echo "python3"
            fi
            ;;
    esac
}

# ─── Main ─────────────────────────────────────────────────────────────────────

mkdir -p "$RT_DIR"

# Fast-path: skip the spawn mutex when the daemon is already alive and
# responsive AND no --restart was requested. Keeps the common path
# (SessionStart hook with a live daemon) lock-free.
#
#  fix: health-probe ALONE is the authoritative liveness signal
# here. POSIX `kill -0` false-negatives on MSYS Git Bash against detached
# native-Windows processes spawned via `py -3 -m mind_api.src` — every
# invocation was falling through to the slow path and recycling a healthy
# daemon (post-commit hook + SessionStart orchestrator hit this hundreds
# of times). If the daemon is responding to /health on the published port
# AND the PID/port files are current, it IS alive, regardless of kill -0.
existing_pid="$(_read_pid || echo "")"
existing_port="$(_read_port || echo "")"
if [ -n "$existing_pid" ] && [ -n "$existing_port" ] && \
   _healthy_and_writable "$existing_port" && \
   [ "$FORCE_RESTART" != "1" ]; then
    _log "daemon already running (fast-path PID=$existing_pid, port=$existing_port)"
    exit 0
fi

# ─── No-autospawn gate () ──────────────────────────────────────────
# RT_NO_AUTOSPAWN=1 is the caller's promise that nothing may START a daemon
# here — health probes, daemon-down test suites, CI gates and the scoped-suite
# monitor all set it. The protected-workspace gate below checks the pin only
# INSIDE its RT_PROTECTED_ROOT branch, so on any box that does not set that
# operator var (every CI clone) this launcher's slow path never saw the pin
# and spawned a detached daemon into the project root despite it — the
# leftover-daemon defect  ask (c) files. This is the launcher
# sibling of _runtime.sh rt_ensure_running's UNCONDITIONAL check: fail closed
# on the pin itself, not on a condition that happens to carry it.
#
# Placed AFTER the fast path deliberately, same as the shared-runtime gate:
# the pin means "do not spawn", not "do not observe" — a live healthy daemon
# still exits 0 above. Reaching HERE means we are about to kill, clean or
# spawn, and a caller that said no-autospawn gets a loud refusal instead.
# rc=1 mirrors the protected-root refusal below and the daemon-down contract:
# rt_try_autospawn re-emits this stderr and returns 1, so the wrapper reports
# daemon-down rather than waiting on a spawn that was refused on purpose.
if [ "${RT_NO_AUTOSPAWN:-0}" = "1" ]; then
    _log "REFUSED no-autospawn (RT_NO_AUTOSPAWN=1)"
    {
        echo "[daemon-start] REFUSED: RT_NO_AUTOSPAWN=1 — this caller asked that no"
        echo "[daemon-start]   daemon be started here; not spawning, not recycling."
        echo "[daemon-start]   A live daemon was NOT found healthy on the published"
        echo "[daemon-start]   port (the fast path above exited 0 otherwise)."
    } >&2
    exit 1
fi

# ─── Shared-runtime claim gate () ───────────────────────────────────
# Placed AFTER the fast path deliberately: a test that merely pokes a HEALTHY
# daemon is harmless and must keep working (that is the common case and this
# gate must not touch it). Reaching HERE means we are about to _force_kill_tree
# the live daemon and write THIS process's pid/port into the shared
# PROJECT_ROOT/mind_api/state — repointing every agent on the box at whatever
# world the caller resolved. When the caller is pytest, that is never intended.
#
# Observed 2026-07-26: test_post_state_update_metric_gate_category.py builds a
# tmp world + tmp agent dir, touches a daemon wrapper, and the runtime recycled
# the live daemon out from under the running fleet.
#
# rt_spawn (_runtime.sh, ) already SCRUBS test env off the respawned
# daemon, but scrubbing is fail-OPEN: the shared port is still claimed and the
# live daemon still dies — only the replacement's environment is clean. That
# comment explicitly exempts this script as "a deliberate operator", which is
# false when the parent process is a test. This gate fails CLOSED instead, and
# does not depend on every future test author remembering a convention.
#
# Two sanctioned ways past it:
#   RUNTIME_DIR=<dir>  — the isolation override (B16 / lifecycle.runtime_dir).
#                        Spawning into your own runtime dir is never a hijack.
#   MIND_ALLOW_SHARED_DAEMON_FROM_TEST=1 — deliberate-operator opt-in for the
#                        one test that must use the shared dir
#                        (test_daemon_orphan_prevention.py counts system-wide
#                        mind_api.src processes, so RUNTIME_DIR isolation alone
#                        cannot make it safe — the marker plus this opt-in are).
# DELIBERATE trade-off: the gate does NOT first check whether a live daemon
# exists to protect. Consequence — on a box with NO daemon running, a test that
# relied on wrapper auto-spawn now FAILS instead of silently spawning. That is
# the intended direction: the failure is loud, names the fix (set RT_DIR), and
# costs one line in the test, whereas the alternative (refuse only when a live
# daemon would be killed) reopens the original harm on any box without the
# .mind-data/ tier — there, a test-spawned daemon can resolve the test's tmp
# world and then serve it to the whole fleet. Fail closed, per .
#
# Condition compares the dir ACTUALLY being claimed, not env-var names: the
# sibling gate in _runtime.sh must accept RT_DIR (what _daemon_fixture.py sets)
# as well as RUNTIME_DIR, and comparing the resolved path also catches
# RUNTIME_DIR pointed explicitly AT the shared dir. Keep both conditions in sync.
# RT_IS_SHARED also feeds SCRUB_SPAWN_ENV below ().
RT_IS_SHARED=0
[ "$(canon_dir "$RT_DIR")" = "$(canon_dir "$PROJECT_ROOT/mind_api/state")" ] && RT_IS_SHARED=1
# Whether the spawn below scrubs the caller's env: a pytest parent, or any spawn of the
# SHARED daemon unless --keep-env. Decided here, not inside the spawn subshell, because
# test_spawn_log_rotation.py keeps cap_log_file within 20 lines of that redirect.
SCRUB_SPAWN_ENV=0
if [ -n "${PYTEST_CURRENT_TEST:-}" ] || { [ "$RT_IS_SHARED" = "1" ] && [ "$KEEP_ENV" != "1" ]; }; then SCRUB_SPAWN_ENV=1; fi
# : "from pytest" is PYTEST_CURRENT_TEST OR a pytest ancestor (under_pytest). A test that
# runs this launcher with an env= dict has no env var to read, but its parent chain still names pytest.
if [ "$RT_IS_SHARED" = "1" ] \
   && [ "${MIND_ALLOW_SHARED_DAEMON_FROM_TEST:-}" != "1" ] \
   && under_pytest; then
    _log "REFUSED shared-runtime claim from pytest (${_up_how})"
    {
        echo "[daemon-start] REFUSED: recycle/spawn requested from inside pytest"
        echo "[daemon-start]   pytest evidence: ${_up_how}"
        echo "[daemon-start]   no runtime isolation -> would claim SHARED $RT_DIR"
        echo "[daemon-start] This would kill the live daemon and repoint every"
        echo "[daemon-start] agent on this box at the test's world resolution."
        echo "[daemon-start] Fix: set RUNTIME_DIR=<tmp dir> in the test env, or"
        echo "[daemon-start] MIND_ALLOW_SHARED_DAEMON_FROM_TEST=1 if the test"
        echo "[daemon-start] genuinely requires the shared runtime. (g-115-3329)"
    } >&2
    exit 1
fi

# ─── Protected-workspace spawn gate (, ) ───────────────
# Sibling of the gate in _runtime.sh rt_spawn: when PROJECT_ROOT sits inside a
# protected workspace (RT_PROTECTED_ROOT), refuse to spawn a daemon there. This
# launcher is also reached by wrapper auto-spawn, so it must fail closed the same
# way. RT_NO_AUTOSPAWN=1 is the deliberate override. Domain-free: the var is
# generic, no product term. The vessel exemption lives in the shared predicate
# (_protected_root_gate.sh, sourced at the top with the other siblings): a box
# that proves it IS the workspace's own environment vessel is exempt; every other
# box inside the root is still refused.
if [ -n "${RT_PROTECTED_ROOT:-}" ] && [ -n "${PROJECT_ROOT:-}" ] \
   && [ "${RT_NO_AUTOSPAWN:-0}" != "1" ]; then
    protected_root_gate
    if [ "$_prg_state" = "refuse" ]; then
        _log "REFUSED protected-workspace spawn (PROJECT_ROOT inside $RT_PROTECTED_ROOT)"
        {
            echo "[daemon-start] REFUSED: PROJECT_ROOT ($PROJECT_ROOT) sits inside"
            echo "[daemon-start]   protected workspace $RT_PROTECTED_ROOT; refusing to"
            echo "[daemon-start]   auto-spawn a daemon there."
            echo "[daemon-start] Fix: inspect read-only (cat/ls/stat), or set"
            echo "[daemon-start]   RT_NO_AUTOSPAWN=1 to allow an explicit spawn. (g-378-18952)"
        } >&2
        exit 1
    fi
fi

# _await_concurrent_spawn — another launcher owns this spawn: wait for its daemon to publish
# healthy and exit 0, or exit 1. Two callers: the mutex below is held by another spawn, and
# daemon.pid moved while this launcher decided (, before the kill and the clean).
_await_concurrent_spawn() {
    # The holder may be draining the old daemon (): wait out that window
    # on top of the 10s a plain spawn needs, or this caller exits 1 mid-drain.
    local waited=0 max_wait new_pid new_port
    max_wait=$(( 100 + $(daemon_drain_window_seconds) * 10 ))
    while [ "$waited" -lt "$max_wait" ]; do
        new_pid="$(_read_pid || echo "")"
        new_port="$(_read_port || echo "")"
        if [ -n "$new_pid" ] && [ -n "$new_port" ] && \
           _health_probe "$new_port"; then
            _log "daemon ready via concurrent spawn (PID=$new_pid port=$new_port)"
            exit 0
        fi
        sleep 0.1
        waited=$((waited + 1))
    done
    echo "[daemon-start] ERROR: concurrent spawn did not publish a healthy daemon within $((max_wait / 10))s" >&2
    exit 1
}

# Slow path: need to recycle and/or spawn. Acquire wrapper-side spawn
# mutex so a concurrent /start in another terminal (or a wrapper
# auto-spawn racing /start) doesn't also launch a daemon. The daemon's
# own _spawn_lock catches the race at bind time but only after multiple
# processes have already been launched (10s self-supersession convergence
# window). This mutex prevents the multi-daemon-launched state.
if ! _acquire_spawn_lock; then
    _log "another spawn holds the wrapper-side mutex; waiting for daemon to publish"
    _await_concurrent_spawn
fi
trap '_release_spawn_lock' EXIT

# Re-probe inside the lock — daemon may have come up while we waited.
#  fix: health-probe alone (kill -0 false-negatives on Windows).
existing_pid="$(_read_pid || echo "")"
existing_port="$(_read_port || echo "")"
if [ -n "$existing_pid" ] && [ -n "$existing_port" ] && \
   _healthy_and_writable "$existing_port" && \
   [ "$FORCE_RESTART" != "1" ]; then
    _log "daemon came up during lock wait (PID=$existing_pid, port=$existing_port)"
    exit 0
fi

#  v3: read parent_pid (py.exe launcher PID) for the kill
# path — see _force_kill_tree.
existing_parent_pid="$(_read_parent_pid || echo "")"

# : whose pid is this? On a state dir shared across hosts it can belong to a
# daemon on ANOTHER host, which `kill -0` here reads as dead. Classify it BEFORE the
# probe-then-kill/clean decision below (why: the _daemon_host_hold.sh header).
daemon_host_hold "$PID_FILE"

# 1. Check if daemon is already up and healthy.
#  fix: health-probe FIRST. POSIX `kill -0` false-negatives on
# MSYS Git Bash against detached native-Windows processes — concluding
# "stale PID, cleaning up" against a HEALTHY daemon was the root cause of
# the 112-restarts-in-24h pileup. Health-probe on the published port is
# the authoritative liveness signal; kill -0 only matters when we need
# to escalate a SIGTERM (the kill itself works fine — only `kill -0`
# false-negatives).
need_recycle=0
if [ -n "$existing_pid" ] && [ -n "$existing_port" ]; then
    if _healthy_and_writable "$existing_port"; then
        # Daemon is alive and responsive — verified by health probe,
        # regardless of what kill -0 says about the PID.
        if [ "$FORCE_RESTART" != "1" ]; then
            _log "daemon already running (PID=$existing_pid, port=$existing_port)"
            exit 0
        fi
        # : --restart recycles the pid in daemon.pid (signal it, delete its files).
        # Another host's live heartbeat means that pid is not this host's to recycle.
        if [ "$_dhh_state" = "held" ]; then
            _daemon_host_refuse "$existing_pid"
        fi
        # : a commit-triggered restart (--restart-if-stale, the two commit hooks) recycles to
        # load the new HEAD, so a daemon that already serves it is the outcome the recycle exists to
        # produce: leave it. The case this was filed for is a wrapper's rt_spawn that started a daemon
        # on the new HEAD before the hook's restart got here. The check sits AHEAD of the claim and rate
        # gates on purpose: a skip reads no store and stamps no floor. _runtime.sh is sourced in a
        # subshell and reads this launcher's RT_DIR; rt_daemon_is_fresh is false on any unknown, so an
        # unreadable sha recycles as before. A plain --restart never takes this branch.
        if [ "$RESTART_IF_STALE" = "1" ] && ( source "$SCRIPT_DIR/_runtime.sh" >/dev/null 2>&1 && rt_daemon_is_fresh ); then
            _log "restart skipped (--restart-if-stale): the daemon (PID=$existing_pid, port=$existing_port) already serves the on-disk HEAD"
            exit 0
        fi
        # --restart: healthy but a daemon-code commit landed, so the
        # in-memory code is stale. Recycle.
        #
        # Claim-liveness gate (, Layer B for guard-1151): a restart
        # of a HEALTHY daemon issued mid-goal is the redundant-restart shape —
        # canonical:  restarted 47 min after its claim was superseded
        # and released (2026-07-16, rb-3735). When the invoking agent has an
        # in_flight goal, verify the claim is still live before recycling.
        # ONLY this healthy+--restart branch is gated: the unhealthy/stale
        # recovery paths below never consult the (possibly down) daemon.
        # Fail-open on every probe error. Override: MIND_RESTART_FORCE_STALE_CLAIM=1.
        if [ -n "${MIND_AGENT:-}" ] && [ "${MIND_RESTART_FORCE_STALE_CLAIM:-0}" != "1" ]; then
            # grep -oE + head -n1 extracts exactly ONE goal-id even if the
            # transport ever emits a duplicated/concatenated body again (the
            # 2026-07-18 "" rt_call retry double-emit —
            # fixed at the source in _runtime.sh rt_call, defended here too).
            # null / absent field yields empty, caught by the -n test below.
            #
            # The trailing (-[a-z])? is LOAD-BEARING, not defensive padding: it
            # mirrors the decomposition suffix in aspirations.py GOAL_ID_RE (the
            # SSOT for goal-id shape). Without it this grep truncated every
            # decomposition child to its PARENT — '-b' -> '' —
            # and then liveness-checked the parent. A decomposed parent is by
            # definition status='decomposed', which the check reports STALE, so
            # this gate REFUSED a recycle 100% of the time for any agent working
            # any decomposition child, permanently and silently. Worse than a
            # fail-open bug: the probe SUCCEEDS against the wrong goal, so it
            # returns an authoritative-looking STALE that no fail-open path
            # catches. Measured 2026-08-02 (-b): 35 child-shaped
            # ids in the world queue, 6 non-terminal. Same defect class already
            # fixed in quiescence-gate.py (see its _GOAL_ID_TAG_RE comment) and
            # already correct in goal-pickup-coordination-check.py — this was the
            # remaining site. guard-1161: keep the digit groups open-ended.
            #
            # BOX-SCOPED, NOT AGENT-SCOPED (). The field this used to
            # read — agent_status.<agent>.in_flight — is stamped ONLY by the Body
            # holding this box's running-session-id (team-state-in-flight.sh is
            # the writer SSOT; every other Body writes in_flight_bodies.<sid>
            # instead and skips the agent row loudly). One agent NAME runs on many
            # machines, so on every worker box that row names the REDUCER's goal on
            # ANOTHER box — and this gate, whose own rationale is "do not recycle a
            # HEALTHY daemon mid-goal", a statement about THIS box's work, was
            # deciding a MACHINE-LOCAL recycle from a FLEET-WIDE claim.
            # MEASURED 2026-09-03: a restart after committing 64825ce62 was
            # refused citing , claimed by alpha on another box, while the restarting box had
            # agent-state IDLE, no running-session-id and exactly one Body.
            # RE-MEASURED 2026-09-10 (this fix, uname -r 6.8.0-139-generic):
            # the pre-fix read returned , held by sid d647fb30 on a fleet box at
            # status=pending, so claim-liveness returned STALE and --restart exited
            # 3 with the daemon untouched — while this Body's OWN claim read LIVE.
            # Same defect class as guard-1460 one layer over: exclusion keyed on the
            # AGENT NAME when the discriminator is the SID.
            #
            # The claim this gate is ABOUT is the INVOKING Body's own ("when the
            # invoking agent has an in_flight goal"), and a Body runs on exactly one
            # box, so Body-scoping IS box-scoping and needs no hostname compare.
            # Read the inverse of the writer's two branches, in the writer's order:
            #   worker Body  -> in_flight_bodies.<MIND_SID>   (keyed per Body)
            #   reducer Body -> in_flight                      (only that Body stamps it)
            # A claim belonging to NEITHER is a peer's and is ignored — no gate,
            # byte-identical to today's behaviour when the field is null. Fail-open
            # is unchanged and deliberate. Do NOT widen this back to the agent row
            # once  makes worker claims genuinely live: that is precisely
            # what would turn an accident-of-compliance refusal into a PERMANENT one.
            _clc_gid=""
            if [ -n "${MIND_SID:-}" ]; then
                _clc_gid=$(bash "$SCRIPT_DIR/team-state-read.sh" --field "agent_status.${MIND_AGENT}.in_flight_bodies.${MIND_SID}.goal_id" --json 2>/dev/null \
                    | grep -oE 'g-[0-9]+-[0-9]+(-[a-z])?' | head -n1) || _clc_gid=""
            fi
            if [ -z "$_clc_gid" ]; then
                # in_flight is the reducer's row, so read it ONLY when the reducer
                # is THIS box. running-session-id is sync_tier machine_local
                # (core/config/session-manifest.yaml), so its presence here IS the
                # locality test — a cross-box reducer leaves no copy behind. When
                # MIND_SID is unset we cannot key a body row, but a local
                # running-session-id still proves the agent row is this box's.
                _clc_rsid_file="$(agent_state_dir "$MIND_AGENT")/running-session-id"
                _clc_rsid=""
                [ -f "$_clc_rsid_file" ] && _clc_rsid="$(tr -d '[:space:]' < "$_clc_rsid_file" 2>/dev/null || true)"
                if [ -n "$_clc_rsid" ] && { [ -z "${MIND_SID:-}" ] || [ "$_clc_rsid" = "$MIND_SID" ]; }; then
                    _clc_gid=$(bash "$SCRIPT_DIR/team-state-read.sh" --field "agent_status.${MIND_AGENT}.in_flight.goal_id" --json 2>/dev/null \
                        | grep -oE 'g-[0-9]+-[0-9]+(-[a-z])?' | head -n1) || _clc_gid=""
                fi
            fi
            if [ -n "$_clc_gid" ]; then
                if ! bash "$SCRIPT_DIR/claim-liveness-check.sh" "$_clc_gid"; then
                    _log "REFUSED --restart: claim on in-flight goal $_clc_gid is STALE (superseded/released while executing — guard-1151). The daemon is HEALTHY; a recycle now is the redundant-restart shape. Re-read your goal + the coordination board. Override: MIND_RESTART_FORCE_STALE_CLAIM=1 bash core/scripts/mind-api-start.sh --restart"
                    exit 3
                fi
            fi
        fi
        # Min-interval RATE gate (, Layer C). guard-1151 above is
        # CONDITION-gated — it refuses only when the caller's in-flight claim is
        # stale, so a caller with a fresh claim, or one passing no MIND_AGENT at
        # all, was completely unbounded. Nothing else on this path bounded how
        # OFTEN a recycle could fire: grep for cooldown|rate.limit|throttle|
        # backoff|min_interval across this file returned zero before this block.
        # A caller in a retry loop recycled the daemon ~25x in 12 minutes
        # (~20s apart) and every single call was honoured.
        #
        # SCOPE IS THE LOAD-BEARING PART: this gates ONLY the healthy+--restart
        # branch, exactly like guard-1151 above. The unhealthy / stale / orphan
        # recovery paths below MUST stay unrated — those restart a daemon that is
        # already broken, and rate-limiting them would convert a transient crash
        # into an outage that heals no sooner than the interval. Recycling a
        # HEALTHY daemon is an optimisation; restarting a dead one is recovery.
        #
        # FAILS OPEN on every error (unreadable stamp, garbage contents, clock
        # skew, future timestamp) — a bug in a rate-limiter must never be able to
        # block a legitimate recycle. Same posture as the claim probe above.
        # 60s is CALIBRATED, not guessed. Measured against this box's own 131
        # historical recycles (spawn.log, 2026-07-02..08-02): median gap 6727s
        # (~1.9h), p10 1475s, min 30s. A 60s floor would have refused exactly
        # 1 of 130 gaps (0.8%) — and that one has an override — while a storm
        # firing every ~20s collapses to a single recycle. Re-run the gap
        # histogram before changing this; a floor that refuses a meaningful
        # share of real deploys will get routed around instead of tuned.
        _rr_stamp="$RT_DIR/last-restart"
        _rr_min="${MIND_RESTART_MIN_INTERVAL_S:-60}"
        if [ "${MIND_RESTART_FORCE_RATE:-0}" != "1" ] && [ "$_rr_min" -gt 0 ] 2>/dev/null; then
            _rr_last=$(cat "$_rr_stamp" 2>/dev/null) || _rr_last=""
            _rr_now=$(date +%s)
            if [ -n "$_rr_last" ] && [ "$_rr_last" -gt 0 ] 2>/dev/null; then
                _rr_age=$(( _rr_now - _rr_last ))
                # Negative age = clock skew or a future stamp: fail open.
                if [ "$_rr_age" -ge 0 ] && [ "$_rr_age" -lt "$_rr_min" ]; then
                    _log "REFUSED --restart: last recycle was ${_rr_age}s ago, under the ${_rr_min}s minimum interval (g-115-3426). The daemon is HEALTHY — a recycle this soon is the restart-storm shape, not a deploy. If you are retrying because a previous restart appeared to fail, check the daemon's health FIRST (it is up) instead of recycling again. Override: MIND_RESTART_FORCE_RATE=1 bash core/scripts/mind-api-start.sh --restart ; tune with MIND_RESTART_MIN_INTERVAL_S."
                    echo "[daemon-start] NOT restarted: the last restart was ${_rr_age}s ago, and two have to be ${_rr_min}s apart. The daemon is up. Run this again in $((_rr_min - _rr_age))s." >&2
                    exit 3
                fi
            fi
        fi
        # Stamp only on an ACTUAL recycle, never on a refusal — otherwise a
        # caller in a tight retry loop would keep pushing its own window forward
        # and could never get through, turning a rate limit into a permanent
        # lockout.
        date +%s > "$_rr_stamp" 2>/dev/null || true
        _log "daemon healthy (PID=$existing_pid parent=${existing_parent_pid:-?}) but --restart requested; recycling for fresh code"
        need_recycle=1
    elif [ "$_dhh_state" = "held" ]; then
        _daemon_host_refuse "$existing_pid"
    elif [ "$_dhh_state" = "stale" ]; then
        # Not this host's pid: the daemon that wrote it is gone (heartbeat lapsed), but a
        # same-numbered local process is unrelated, so clean the files and never signal it.
        _log "stale PID file (PID=$existing_pid was published by host $_dhh_host, heartbeat ${_dhh_age}s old), cleaning up without signalling it"
    elif _is_pid_alive "$existing_pid"; then
        # The probe above declined: the port gave no answer, OR it answered and 
        # refused the verdict because the write path is wedged. Either way the PID is alive,
        # so this is a daemon to recycle (not a Windows false-negative, not a stale file).
        _log "daemon PID $existing_pid alive but not responding on port $existing_port"
        need_recycle=1
    elif _health_probe "$existing_port"; then
        # : the port ANSWERS HTTP although neither kill -0 nor the process table lists
        # the PID. A daemon that answers is alive, whatever the pid check says (), and
        # cleaning the files of a live daemon is what hid one from every wrapper for 12 minutes.
        # Recycle it: _force_kill_tree reaps by the recorded pids, guarded by the command line.
        _log "daemon PID $existing_pid not visible to the liveness check but port $existing_port answers HTTP: treating it as alive and recycling it, not cleaning its files"
        need_recycle=1
    else
        # Health probe failed AND the PID is not on the process table AND the port is silent —
        # actually stale. This branch once assumed the probe above had caught a Windows kill -0
        # false negative. It had not:  makes that probe decline a RESPONSIVE daemon
        # whose write path is wedged, so a live native daemon fell through to here and lost its
        # pid and port files while still running (2026-11-22). Reaching here now needs both.
        _log "stale PID file (PID=$existing_pid is dead and unresponsive), cleaning up"
        # Stale: no process to kill, just clean files (below).
    fi
elif [ -n "$existing_pid" ]; then
    # PID file but no port file — partial state.
    if [ "$_dhh_state" = "held" ]; then
        _daemon_host_refuse "$existing_pid"
    elif [ "$_dhh_state" = "local" ] && _is_pid_alive "$existing_pid"; then
        _log "PID $existing_pid alive but no port file — killing orphan"
        need_recycle=1
    fi
fi

# The pid file of a copied home names the original's daemon, and one that was busy above may answer by now
# whose it is: ask once more, right before anything is signalled.
if [ "$need_recycle" = "1" ]; then daemon_host_hold "$PID_FILE"; fi

#  (fresh-eyes finding): a fresh heartbeat from ANOTHER host and no pid file at all. Every
# refusal above needs an existing_pid, so this case fell through to the clean below, which deleted
# the live peer's marker and port file, and then spawned a second daemon over them. The peer writes
# the host before the pid, so a launcher arriving inside that window lands here; so does a pid file
# something else removed. It ends on its own: the heartbeat runs only while daemon.pid names the
# daemon, so within the hold window the marker classifies `stale` and the files go as usual.
if [ "$_dhh_state" = "held" ]; then
    _daemon_host_refuse "${existing_pid:-none}"
fi

# : re-read daemon.pid before the first destructive step. The reading above was
# taken under the mutex, but the --restart gates read the store and can outlast the mutex's
# 45s stale window; a wrapper then breaks it and recycles the daemon itself. Acting on the
# old reading signalled a pid already gone and deleted the NEW daemon's files: a live daemon
# nothing could find (2026-11-23: six times on five boxes in an hour). A moved pid means
# another launcher owns this recycle.
if [ "$(_read_pid || echo "")" != "$existing_pid" ]; then
    _log "daemon.pid moved while this launcher decided (read ${existing_pid:-none}, now $(_read_pid || echo none)): another launcher owns this recycle; not killing, cleaning or spawning"
    _await_concurrent_spawn
fi

#  v3 BULLETPROOF KILL:
#   1. _kill_escalate sends SIGTERM with a SHORT graceful window. The wait
#      now uses health-probe (curl) when port is known — the  fix
#      applied to the second site (kill wait) that the original fix missed.
#   2. _force_kill_tree force-kills BOTH the child python.exe AND the py.exe
#      parent (read from daemon.parent.pid). No Win32 Get-CimInstance
#      .ParentProcessId lookup — that lookup silently no-op'd in ~17% of
#      recycles when the child had already exited, orphaning the py.exe
#      parent.
#   3. Each Stop-Process is CommandLine-guarded against 'mind_api' to defend
#      against Windows PID reuse.
#   4. Results are logged to spawn.log — no more silent >/dev/null 2>&1.
# : gate on the EFFECT. `held` never reaches here (refused above), and a `stale`
# foreign pid number may name an unrelated local process: its files go, the signal does not.
if [ "$need_recycle" = "1" ] && [ "$_dhh_state" = "local" ]; then
    _kill_escalate "$existing_pid" "$existing_port"
    _force_kill_tree "$existing_pid" "$existing_parent_pid"
elif [ "$need_recycle" = "1" ]; then
    _log "not signalling PID $existing_pid, published by host $_dhh_host: it is not this home's daemon (its files are cleaned below)"
fi

# : the kill can wait seconds for a drain. The daemon it stopped clears its own
# files (absent is fine), but a pid that is neither absent nor ours was published by another
# launcher meanwhile, and its files are not ours to delete (guard-5681).
now_pid="$(_read_pid || echo "")"
if [ -n "$now_pid" ] && [ "$now_pid" != "$existing_pid" ]; then
    _log "daemon.pid moved to $now_pid during the recycle of ${existing_pid:-none}: another launcher published it; not cleaning or spawning"
    _await_concurrent_spawn
fi

# Clean state files regardless of whether we killed. A stale PID file
# without a live process is the simplest case — no kill, just rm.
_clean_runtime_files

# DELIBERATELY no implicit `_sweep_orphan_daemons "" ""` call here. An
# empty-args sweep kills every mind_api.src process system-wide, which
# collides with OTHER repos running their own mind_api daemons (same
# cmdline, same regex — Win32_Process exposes no cwd/env discriminator).
# The `_force_kill_tree` above (kill by KNOWN PIDs from daemon.parent.pid
# + daemon.pid) is the authoritative reap and is repo-safe by construction.
# User-invoked `daemon-orphan-sweep.sh --clean` remains available for
# explicit cleanup if a regression slips through.

# 2. Spawn the daemon.
py_cmd="$(_python_launcher)"
if [ -z "$py_cmd" ]; then
    echo "[daemon-start] ERROR: no usable Python launcher (Windows: 'py' launcher not found — refusing POSIX python3 per g-115-733; POSIX: python3 not found)" >&2
    _log "ERROR: no usable Python launcher"
    exit 1
fi

_log "spawning daemon with: $py_cmd -m mind_api.src"

# guard-586: cap immediately BEFORE the redirect below. This is the load-bearing
# call site, not _log's. The daemon's inherited stdout/stderr is ~87% of this
# file's volume (measured on one box: 1579 of 1817 lines) and has no shell append site
# at all — the fd is opened once, here, and appended to for the process's whole
# life. Capping at the moment that fd is created is the only point shell code
# can bound it. Residual, stated rather than papered over: a daemon that spews
# in a hot loop grows unbounded BETWEEN restarts (the shape of the 1.31 GB
# fleet-box observation — 30000x this box's 43.9 KB/day steady state, so a burst,
# not accumulation). Bounding that needs a check inside the daemon itself.
cap_log_file "$SPAWN_LOG"

# guard-4452 (): `cd X && cmd &` backgrounds the WHOLE AND-LIST —
# bash parses it as `( cd X && cmd ) &` — so it forks an INTERMEDIATE SHELL
# that sits in do_wait for the daemon's entire life holding the caller's fds,
# and `disown $!` disowns THAT shell, not the daemon. On POSIX that wrapper is
# never reaped: _force_kill_tree's non-Windows branch kills the child and
# returns before it ever reads parent_pid. Keeping `cd` on its own line makes
# `&` apply to a simple command, so no wrapper is created and `$!` is the
# daemon itself. `</dev/null` ensures no caller stdin is inherited (guard-4527).
# Twin of the _runtime.sh rt_spawn site — fix both or neither.
(
    # : fill the committed settings env this shell lacks, before the
    # scrub (why: the _daemon_env_scrub.sh header).
    daemon_overlay_settings_env "$py_cmd" >> "$SPAWN_LOG" 2>&1
    #  /  scrub (rationale at the source line near the file head).
    if [ "$SCRUB_SPAWN_ENV" = "1" ]; then daemon_scrub_inherited_env; fi
    daemon_scrub_inherited_env credentials  # , every launch (why: the _daemon_env_scrub.sh header)
    cd "$PROJECT_ROOT" || exit 1
    $py_cmd -m mind_api.src </dev/null >> "$SPAWN_LOG" 2>&1 &
    disown $! 2>/dev/null || true
) >/dev/null 2>&1

# 3. Wait up to 10s for the daemon to become ready.
waited=0
max_wait=100  # 100 * 100ms = 10s
while [ "$waited" -lt "$max_wait" ]; do
    new_port="$(_read_port || echo "")"
    if [ -n "$new_port" ] && _health_probe "$new_port"; then
        _log "daemon ready (port=$new_port) after ~$((waited * 100))ms"
        exit 0
    fi
    sleep 0.1
    waited=$((waited + 1))
done

# 4. Timed out — daemon did not come up.
#
#  / guard-6154: separate the SELF-WEDGE from a generic slow start.
# MIND_API_PORT pins the listen port (, and that pin is correct — it
# removes a fail-OPEN bug where a client on a stale OS-assigned port silently
# missed). But a pinned port turns ONE unpublished orphan into a PERMANENT
# wedge: every later restart binds the same port, hits EADDRINUSE and dies.
# Measured 2026-09-06 (echo, Linux 6.8.0-138-generic): seven consecutive
# bind_failed on 19003 behind a 27-minute-old orphan, while the message below
# said only "did not become ready within 10s" — so the caller retried blind.
# The framework is daemon-only, so this is a total work stoppage AND the agent
# cannot use the daemon to diagnose the daemon. Naming the port and the recovery
# is what breaks the retry loop.
#
# The log scan is DIAGNOSTIC ONLY. The exit code stays 1 and the readiness
# contract above (published port + health probe) remains the sole success
# signal — never derive an rc from output markers (guard-6060).
#
# NO IMPLICIT REAP, deliberately. The in-wrapper empty-args
# _sweep_orphan_daemons kills every mind_api.src process system-wide and
# collides with sibling deployments — see the "DELIBERATELY no implicit"
# note above, which this change leaves intact. The cross-repo-safe reaper is
# the standalone daemon-orphan-sweep.sh (keep-set built from every deployment's
# published pair, ); it is NAMED here as the recovery and invoked
# explicitly, never fired from this path.
DAEMON_LOG="$RT_DIR/daemon.log"
wedged_port=""
if [ -f "$DAEMON_LOG" ]; then
    wedged_port="$(tail -n 20 "$DAEMON_LOG" 2>/dev/null \
        | grep 'bind_failed' | tail -1 \
        | sed -n 's/.*"port": *\([0-9][0-9]*\).*/\1/p')"
fi

if [ -n "$wedged_port" ]; then
    # ── OPT-IN AUTO-REAP + SINGLE RETRY ( outcome 2) ────────────
    # DEFAULT OFF. With MIND_API_AUTO_REAP=1 the wrapper reaps the orphan with
    # the CROSS-REPO-SAFE standalone sweeper and retries the spawn exactly once,
    # turning the permanent wedge into a self-clearing one on boxes that opt in.
    # With the var unset this whole block is skipped and the failure path below
    # is unchanged, byte for byte.
    #
    # It still does NOT call the in-wrapper _sweep_orphan_daemons: that one
    # takes empty args and kills every mind_api.src process box-wide, colliding
    # with sibling deployments. The "DELIBERATELY no implicit" refusal above
    # stands unmodified, and test_daemon_pinned_port_wedge.py pins it. The
    # standalone sweeper is safe here because its keep-set is built from EVERY
    # deployment's published pair (), so it never reaps a sibling.
    #
    # THE EXEC HAZARD: `exec` does NOT run the EXIT trap, and this script holds
    # `trap '_release_spawn_lock' EXIT` at the sole trap site (guard-5820 — bash
    # keeps exactly one handler per signal, so there is no second one to catch
    # this). A naive re-exec therefore LEAKS the wrapper mutex, and every later
    # spawn waits the full 10s for a lock nobody will ever release. Release it
    # explicitly and disarm the trap BEFORE exec.
    #
    # RECURSION GUARD: MIND_API_AUTO_REAP_ATTEMPTED is exported across the exec,
    # so the reap-and-retry can happen at most once no matter how deep the
    # wedge. A still-wedged port after the retry falls through to the loud
    # message below, which then also reports that the auto-reap was already
    # tried — a reader must never mistake a post-reap wedge for an un-swept one.
    if [ "${MIND_API_AUTO_REAP:-}" = "1" ] && [ -z "${MIND_API_AUTO_REAP_ATTEMPTED:-}" ]; then
        _log "port $wedged_port WEDGED; MIND_API_AUTO_REAP=1 — reaping via standalone sweeper, then retrying the spawn ONCE"
        echo "[daemon-start] port $wedged_port wedged; MIND_API_AUTO_REAP=1 — reaping orphans and retrying the spawn once." >&2
        # MIND_API_ORPHAN_SWEEP exists so a TEST can exercise this exec path
        # without firing a real `--clean` at this box's live fleet daemon.
        # Production never sets it; the default IS the real cross-repo-safe
        # sweeper. Do not repurpose it as a general "pick your reaper" knob —
        # the cross-repo safety argument above holds for THAT script only.
        _sweeper="${MIND_API_ORPHAN_SWEEP:-$PROJECT_ROOT/core/scripts/daemon-orphan-sweep.sh}"
        if bash "$_sweeper" --clean >> "$SPAWN_LOG" 2>&1; then
            _log "orphan sweep succeeded; re-exec'ing for the single retry"
        else
            _log "orphan sweep exited non-zero; re-exec'ing for the single retry anyway (the retry is the real test, not the sweep's rc)"
        fi
        _release_spawn_lock
        trap - EXIT
        export MIND_API_AUTO_REAP_ATTEMPTED=1
        exec bash "$PROJECT_ROOT/core/scripts/mind-api-start.sh" "$@"
    fi

    alive_list="$(bash "$PROJECT_ROOT/core/scripts/proc-match.sh" 'mind_api.src' 2>/dev/null || true)"
    alive_n="$(printf '%s' "$alive_list" | grep -c . || true)"
    echo "[daemon-start] ERROR: daemon did not become ready within 10s — PORT $wedged_port IS WEDGED (bind_failed: address already in use)." >&2
    if [ -n "${MIND_API_AUTO_REAP_ATTEMPTED:-}" ]; then
        echo "[daemon-start]   MIND_API_AUTO_REAP already reaped and retried once, and the port is STILL wedged — the holder is not an orphan this sweeper can reap. Diagnose the holder before retrying." >&2
    fi
    if [ -n "$alive_list" ]; then
        echo "[daemon-start]   $alive_n mind_api.src process(es) alive; one holds $wedged_port but is NOT published, so nothing can reach it and EVERY restart fails identically. Retrying this command will NOT help." >&2
    else
        echo "[daemon-start]   The pinned port is held by a process this box could not enumerate; every restart will fail identically. Retrying this command will NOT help." >&2
    fi
    echo "[daemon-start]   RECOVERY (guard-6154):" >&2
    echo "[daemon-start]     bash core/scripts/daemon-orphan-sweep.sh            # report" >&2
    echo "[daemon-start]     bash core/scripts/daemon-orphan-sweep.sh --clean    # reap (cross-repo safe)" >&2
    echo "[daemon-start]     bash core/scripts/mind-api-start.sh                 # restart" >&2
    echo "[daemon-start]   If another Mind at work here holds it (a copied home brings the MIND_API_PORT of its .env.local along), give this one another number there." >&2
    echo "[daemon-start]   Do NOT hand-kill by PID and do NOT rm the state files." >&2
    _log "ERROR: did not become ready within 10s — port $wedged_port WEDGED (bind_failed); ${alive_n:-?} mind_api.src alive; recovery: daemon-orphan-sweep.sh --clean then mind-api-start.sh"
    exit 1
fi

echo "[daemon-start] ERROR: daemon did not become ready within 10s" >&2
_log "ERROR: daemon did not become ready within 10s"
exit 1
