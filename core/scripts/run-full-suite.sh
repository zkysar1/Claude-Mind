#!/usr/bin/env bash
# run-full-suite — thin wrapper over run-full-suite.py.
#
# The ONE safe way to run the framework suite on this box. Pins
# STORAGE_BACKEND=local (guard-955), excludes daemon_integration
# (Live-Daemon Exception), and chunks into fresh processes (guard-1448).
#
# Exit: 0 clean | 1 genuine failures | 2 INVALID/contended (re-measure) | 3 setup
set -uo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

#  cygpath conversion. Under Git Bash on Windows, $(cd ... && pwd)
# returns POSIX /c/... which Windows python3 reads as drive C: plus a literal
# c/ subdir, yielding FileNotFoundError on C:\c\...\run-full-suite.py. Convert
# to Windows-native form before exec. Linux/macOS lack cygpath and fall
# through with SCRIPT_DIR unchanged (POSIX paths work natively).
if command -v cygpath >/dev/null 2>&1; then
    SCRIPT_DIR_NATIVE="$(cygpath -w "$SCRIPT_DIR")"
else
    SCRIPT_DIR_NATIVE="$SCRIPT_DIR"
fi

# ── Worker Body detached-run refusal () ──────────────────────────
# A worker Body keeps working while a detached run executes, and a unit that commits moves
# HEAD, which voids the run (VERDICT: INVALID (tree-moved)). The loop's merges are already
# held off while the Body's own live lock stands (iteration-push, ), but the lock
# consult lets the Body's own commits through by design, a launch that missed MIND_SID
# holds no lock, and a lock past its TTL holds nothing. The in-turn foreground route costs
# the same wait without those holes. See .claude/rules/run-full-suite-after-deep-code.md
# ("A WORKER MUST NOT DETACH") and core/config/rationale/suite-run-voided-by-loop-merge.md.
# Census by the alpha fleet manager, 2026-11-24: 10 of the 15 suite launches by worker
# Bodies in the prior 7 days were detached. A launch is REFUSED (rc 3, nothing run)
# when BOTH hold:
#   * BODY_ROLE=worker, which the PreToolUse bash-inject hook sets on every Bash call;
#   * the launch DETACHED this process: nohup (SIGHUP is ignored here and is NOT ignored
#     by the launching shell, so a harness that itself ignores SIGHUP is not read as a
#     choice) or setsid (this process leads its own session).
# The in-turn foreground route is not flagged: measured 2026-11-24 through both the REPL
# $ call and the Bash tool, pid != sid and neither process ignores SIGHUP.
# NOT COVERED (guard-6091: read the predicate, not the message): a trailing & with
# neither nohup nor setsid; a harness-managed background task (shape unmeasured); nohup
# on an intermediate shell; a worker whose BODY_ROLE is unset (a hook miss); reducer and
# observer Bodies. --triage runs no suite and stays open, as the lock section below
# treats it; --print-out-dir and --help are NOT exempt here: they are answered further
# down, and a refused launch runs nothing either way. Override, echoed
# into the run's own output:
# RUN_FULL_SUITE_ALLOW_WORKER_DETACH="<why>". The refusal prints to STDOUT: a signal
# carried only by stderr or the exit code is destroyed by a pipe or 2>/dev/null
# (guard-5596).
_rfs_hup_ignored() {  # $1 = pid; 0 when that process ignores SIGHUP (bit 0 of SigIgn)
    local _m
    _m="$(awk '/^SigIgn:/ { print $2 }' "/proc/$1/status" 2>/dev/null)"
    case "${_m: -1}" in 1|3|5|7|9|b|B|d|D|f|F) return 0 ;; esac
    return 1
}
if [ "${BODY_ROLE:-}" = "worker" ]; then
    _RFS_RO=0
    for _rfs_a in "$@"; do
        case "$_rfs_a" in --triage) _RFS_RO=1 ;; esac
    done
    _RFS_HOW=""
    if [ "$_RFS_RO" -eq 0 ]; then
        if _rfs_hup_ignored "$$" && ! _rfs_hup_ignored "$PPID"; then
            _RFS_HOW="nohup"
        elif [ "$(awk '{ sub(/^.*\) /, ""); print $4 }' "/proc/$$/stat" 2>/dev/null)" = "$$" ]; then
            _RFS_HOW="setsid"
        fi
    fi
    if [ -n "$_RFS_HOW" ]; then
        if [ -n "${RUN_FULL_SUITE_ALLOW_WORKER_DETACH:-}" ]; then
            echo "=== run-full-suite: worker Body, launched with $_RFS_HOW -- ALLOWED: ${RUN_FULL_SUITE_ALLOW_WORKER_DETACH} ==="
        else
            echo "=== run-full-suite: REFUSED -- a worker Body launched this run with $_RFS_HOW ==="
            echo "    A worker Body keeps working while a detached run executes, and a unit that commits moves the"
            echo "    tree, which voids the run (VERDICT: INVALID (tree-moved)). Census 2026-11-24: 10 of 15 suite"
            echo "    launches by worker Bodies in 7 days were detached (g-115-15778;"
            echo "    core/config/rationale/suite-run-voided-by-loop-merge.md)."
            echo "    Instead:"
            echo "      1. the scoped tier, self-serve and safe from a worker:  bash core/scripts/run-scoped-suite.sh"
            echo "      2. the full run IN THE FOREGROUND of the unit that needs it (no nohup, no setsid), paced with"
            echo "         EXTERNAL_WAIT=1 bash core/scripts/interruptible-sleep.sh <seconds>, and finished BEFORE the"
            echo "         unit's carrier push or the next preamble. NOTE: a REPL-launched run is CAPPED AT 2 h and the"
            echo "         chunked framework half alone measures ~3.5-4 h, so a capped run records nothing and never"
            echo "         reaches the three halves below -- see g-115-16251 and the --halves-only split below."
            echo "      3. the three shell halves only, when the unit cannot finish the full tier:  bash core/scripts/run-full-suite.sh --halves-only"
            echo "         (g-115-16251: skips the chunked framework half, records it ran=false, still takes the tree"
            echo "         lock; NOT a substitute for the full tier -- it proves nothing about the chunked pytest half)"
            echo "      4. a genuine exception: RUN_FULL_SUITE_ALLOW_WORKER_DETACH=\"<why>\" bash core/scripts/run-full-suite.sh ..."
            echo "    Nothing ran."
            echo "run-full-suite: REFUSED (worker Body, $_RFS_HOW launch); the reason is on stdout" >&2
            exit 3
        fi
    fi
fi

#  python3 resolution. _paths.sh is what puts core/scripts/.python-shim
# on PATH, and on Windows that shim IS `python3` (it is synthesized there from
# `py`/`python` when `python3 -c pass` fails — _paths.sh lines 54-68). Before this
# source existed here, the call below ran with whatever PATH the caller had: under
# any invocation the PreToolUse bash-agent-inject hook does not reach (a nohup'd or
# backgrounded run), `python3` was unresolvable and this line died rc=127 — skipping
# the ENTIRE framework half while the two halves below still ran and printed green.
#
# PLACEMENT: keep this BELOW the cygpath block above and ABOVE the call below.
# Sourcing earlier prepends .python-shim to PATH before `command -v cygpath` runs,
# which can change that probe's ANSWER — the shim dir is gitignored and per-box, so
# its contents cannot be assumed. This ordering is CONSERVATIVE, not load-bearing on
# any box measured to date, and the first revision of this comment overstated it:
# measured on a fleet box (2026-07-30) the dir holds exactly ONE file, a `cygpath` identity
# passthrough that echoes its last argument, so hoisting above the probe there would
# flip it to found with NIL effect (the passthrough returns SCRIPT_DIR unchanged —
# the same value the not-found branch assigns). On Windows that file is absent by
# construction (its own header scopes it to Linux boxes lacking real cygpath, and
# .python-shim is gitignored so it cannot travel). Keep the ordering because the
# shim dir's contents are unknowable, NOT because a live shadowing defect is known.
#
# Sourcing here is free: the domain block below already sourced this file
# unconditionally on every run, so the MIND_AGENT-unset WARN it can emit (only on
# boxes with >1 agent conf) was already being paid — this moves when it appears, it
# does not add it. The WARN is a symptom, not noise: an unset MIND_AGENT also used
# to fail 6 invisible-half files env-shaped. That half now self-resolves the bound
# agent (or SKIPs loudly) — see run-invisible-suites.sh bound-agent resolution,
# . _paths.sh sets no shell options, defines SCRIPT_DIR from its own
# BASH_SOURCE (same core/scripts dir), and is idempotent when sourced twice.
if [ -f "$SCRIPT_DIR/_paths.sh" ]; then
    # shellcheck disable=SC1091
    source "$SCRIPT_DIR/_paths.sh"
fi

# ── Question flags are answered, and nothing else runs ──────────────────────
# -h/--help (usage) and --print-out-dir (the log dir) are questions run-full-suite.py
# answers and then exits on. This wrapper used to carry on into the tree lock and every
# half, so asking one STARTED A RUN (guard-4771, guard-5127, guard-5459). Census by the
# alpha fleet manager, 2026-11-25: 28 such calls by worker Bodies in 7 days, 18 of them
# holding the Body 60 s or more. Hand the whole argv to the .py and run nothing else.
# AFTER the _paths.sh source (python3 resolves through it on Windows), BEFORE the lock.
for _rfs_a in "$@"; do
    case "$_rfs_a" in
        -h|--help|--print-out-dir) exec python3 "$SCRIPT_DIR_NATIVE/run-full-suite.py" "$@" ;;
    esac
done

# ── --halves-only () ─────────────────────────────────────────────
# A run launched from a REPL-driven unit is capped at 2 h and the chunked
# framework half alone can exceed that, so a capped run records NOTHING for the
# framework half while the three halves below it never get reached.
# --halves-only runs the invisible-suite, deferred-testpath and domain halves
# only: the chunked framework half is SKIPPED (loudly, and recorded as not run),
# the tree lock is still taken, and each half is still recorded via
# _record_half so a later --triage reads the record instead of silence.
# The flag is parsed here because the framework block below must not run the
# .py, and the --print-out-dir record call forwards "$@" to the .py, which
# declares the flag so the forward does not die on an unknown argument.
_RFS_HALVES_ONLY=0
for _rfs_a in "$@"; do
    case "$_rfs_a" in --halves-only) _RFS_HALVES_ONLY=1 ;; esac
done
if [ "$_RFS_HALVES_ONLY" -eq 1 ]; then
    for _rfs_a in "$@"; do
        case "$_rfs_a" in
            --triage)
                # --triage re-reads the chunk logs a PRIOR framework run wrote;
                # with the framework half skipped there is nothing new to
                # triage and the early exit below would report a triage verdict
                # this invocation never produced. The combination is refused.
                echo "run-full-suite: --halves-only and --triage contradict --" >&2
                echo "  triage reads the chunk logs of a framework half this mode" >&2
                echo "  does not run. Drop one flag (nothing ran)." >&2
                exit 3
                ;;
        esac
    done
fi

# ── Working-tree lock () ──────────────────────────────────────────
#
# Two Bodies of one agent share ONE checkout. iteration-push.sh does a real
# `git fetch` + `git merge` every cycle, so a peer Body can move the tree out
# from under a run that takes ~32 minutes -- and a tree move outranks every
# verdict this script can print. The lock is the ANNOUNCEMENT half of that
# contract; the CHECK half lives in iteration-push.sh, which skips its merge
# while a foreign sid holds the tree.
#
# --holder-pid is load-bearing and is the whole reason the flag exists.
# tree_lock.py must never stamp its OWN pid: it runs as a short-lived CLI, so
# a self-stamped holder is dead microseconds later, every check reads
# `dead-holder`, and the gate is silently inert while looking correct. The pid
# that matters is THIS shell -- the long-lived process the lock protects -- as
# the OS numbers it. Under Git Bash `$$` is the MSYS pid, not a Windows pid,
# so the call below translates it ().
#
# BEST-EFFORT BY DESIGN, in both directions:
#   * A refusal (rc=1, a peer already holds the tree) WARNS and PROCEEDS. That
#     peer is almost certainly another suite run, which is a hazard the reader
#     is already warned about by the pgrep check -- and refusing to run tests
#     because a sibling is testing would be a worse failure than the one this
#     lock prevents. The peer's lock stays in place, so the merge gate keeps
#     holding for whichever run owns it.
#   * A plumbing failure (rc=2, or the script missing entirely on an older
#     checkout) also proceeds. This lock protects a verdict; it must never be
#     the reason a suite does not run.
# The trap releases only OUR lock (release is a no-op on a peer's, and a second
# release is a reported no-op, so the overlapping EXIT/INT/TERM handlers below
# cannot hurt each other). INT and TERM are trapped SEPARATELY rather than
# folded into the EXIT list: bash runs a trapped INT handler and then CARRIES
# ON, so `trap ... EXIT INT TERM` would swallow Ctrl-C and keep the suite
# running. Each re-raises after releasing. They are worth the four extra lines
# because Ctrl-C is the ordinary way a 32-minute run ends early, and without
# them the lock would sit for its full TTL -- freezing a peer's framework sync
# for 90 minutes, which is the EXPENSIVE failure direction for this lock.
#
# ⚠ A TRAP IS DEFERRED WHILE BASH WAITS ON A FOREGROUND CHILD, and this script
# spends its entire runtime waiting on run-full-suite.py. Measured 2026-08-22
# (a fleet box, kernel 6.8.0-137-generic): `kill -TERM <this-shell>` alone left the
# wrapper alive and the lock held -- the handler ran, and released, only once
# the python child was also killed. So the traps cover the case that actually
# happens (Ctrl-C signals the whole foreground process group, so the child dies
# first and the handler runs immediately) and do NOT cover a signal aimed at
# this pid alone. Kill the process GROUP, not the wrapper. The TTL remains the
# backstop for that case and for a kill -9, which no trap can reach.
#
# --triage is EXCLUDED: it runs no tests, it only re-reads chunk logs a prior
# run already wrote. Taking a long tree lock for a log read would block a
# peer's framework sync for nothing.
_TL_SKIP=0
for _arg in "$@"; do
    if [ "$_arg" = "--triage" ]; then _TL_SKIP=1; fi
done
if [ "$_TL_SKIP" -eq 0 ] && [ -f "$SCRIPT_DIR/tree-lock.sh" ]; then
    # Capture the ACQUIRE's own stderr and REPRINT it on failure. Do not run a
    # second `status` call to explain the refusal: status is a fresh evaluation
    # under the same broken conditions, so it answers a different question and
    # can flatly contradict the line above it. Measured 2026-08-22 on a run whose
    # PreToolUse bash-inject hook missed (MIND_AGENT/MIND_SID both unset): the
    # acquire correctly refused `no-sid`, and the follow-up status -- also sid-less
    # -- printed "free: no lock present" directly beneath "could not take the
    # working tree". A reader gets a contradiction where the real reason was one
    # variable away.
    #
    # THE HOOK-MISS CASE IS THE ONE TO KNOW ABOUT: with no MIND_SID there is no
    # identity to lock under, so this run is UNPROTECTED and says so. That is the
    # correct fail-open behaviour -- a suite must not be refused because a hook
    # dropped an env var -- but it means the lock's coverage is exactly the set of
    # runs whose env was injected. (The miss itself is  / .)
    #
    # HOW TO LAUNCH SO THE VARS ARE ACTUALLY THERE -- AND WHY THE OBVIOUS FORM IS
    # A NO-OP (). guard-5124's remedy reads "export MIND_AGENT and
    # MIND_SID INSIDE the backgrounded command". Written literally as
    # `export MIND_AGENT MIND_SID`, that CREATES NOTHING: export on an UNSET
    # name only marks the name for export, so the child's environment still has
    # no such variable -- and unset is exactly the state a hook miss leaves you
    # in, so that form fails in precisely the case it was written for. (The
    # sibling `export STORAGE_BACKEND=local` in the same hint DOES work, because
    # it carries a VALUE -- which is why the whole line reads as correct.)
    # Measured on a fleet box 2026-09-06 with a positive control: `unset X; export X`
    # -> child sees X: False; `X=bar; export X` -> True; `env X=bar` -> True.
    # USE LITERAL VALUES:
    #     nohup env MIND_AGENT=<agent> MIND_SID=<sid> STORAGE_BACKEND=local \
    #          bash core/scripts/run-full-suite.sh > <log> 2>&1 &
    # (STORAGE_BACKEND=local is guard-955 on an own-cloud box.)
    # (A WORKER Body passes the same literal values IN THE FOREGROUND, with no nohup and no
    # trailing &: the refusal at the top of this file rejects a detached worker run.)
    #
    # DO NOT READ ANY OF THIS AS "BACKGROUNDING STRIPS THE INJECTION" -- guard-4048
    # formed that hypothesis and REFUTED it by probe: a backgrounded call measured
    # MIND_AGENT present, as did every foreground call. The hook fires PER CALL
    # and can FAIL OPEN transiently, so a FOREGROUND shell can lack the vars too.
    # That is why the remedy is to pass literal values, not to avoid `&`.
    #
    # THE DISCRIMINATOR IS TWO SIGNALS, NOT ONE. run-full-suite.py derives the log
    # dir as "ayoai-suite-run-" + (agent or "shared"), so a run that really got the
    # vars writes to <tmp>/ayoai-suite-run-<agent> while one that did not writes to
    # <tmp>/ayoai-suite-run-shared. Check the WARN line AND the log dir: a change
    # that only silences the warning has not fixed anything.
    # 2>&1 with NO `>/dev/null`: tree_lock.py `print`s its verdict to STDOUT, so
    # capturing stderr alone would yield an empty string and reprint nothing --
    # re-creating the same silent refusal in a new shape.
    #
    # The pid tree_lock probes is an OS pid, and under Git Bash $$ is not one: it
    # is the MSYS pid. OpenProcess found no such process, so a live run read as
    # dead-holder: the lock blocked nobody, and this session's own held-by-me read
    # it as stale (; measured 2026-10-28, MSYS pid 51639 while Windows
    # pid 55604 was alive). /proc/<pid>/winpid exists only under MSYS and Cygwin;
    # everywhere else $$ already is the OS pid.
    _TL_PID=$$
    [ -r "/proc/$$/winpid" ] && _TL_PID="$(cat "/proc/$$/winpid")"
    _TL_ERR="$(bash "$SCRIPT_DIR/tree-lock.sh" acquire \
                    --reason "full-suite run" --holder-pid "$_TL_PID" 2>&1)"
    if [ $? -eq 0 ]; then
        # : a run can outlast the TTL (measured 2026-10-28: one chunk of
        # four took 1 h 47 min on a contended box), so a renewer restarts the TTL
        # every TREE_LOCK_REFRESH_SECONDS (default 300) while this shell lives. It
        # stops by itself when this shell is gone, so a killed run cannot keep the
        # tree, and when a refresh is REFUSED (the lock is no longer this session's
        # live lock); a plumbing rc 2 is retried at the next tick. _tl_release
        # stops it and WAITS before releasing: the renewer's TERM trap lets an
        # in-flight refresh finish first, so no refresh can land after the release
        # and re-create the lock. `sleep & wait` rather than a bare sleep, because
        # a trapped signal interrupts `wait` at once but waits out a foreground
        # sleep. Its stdio is /dev/null so that a caller reading this script
        # through a pipe gets EOF when the script exits, not when the renewer's
        # last sleep ends.
        ( trap 'exit 0' TERM
          while sleep "${TREE_LOCK_REFRESH_SECONDS:-300}" & wait $!; do
              kill -0 $$ 2>/dev/null || exit 0
              bash "$SCRIPT_DIR/tree-lock.sh" refresh
              [ $? -eq 1 ] && exit 0
          done ) </dev/null >/dev/null 2>&1 &
        _TL_RENEWER=$!
        _tl_release() {
            kill "$_TL_RENEWER" 2>/dev/null && wait "$_TL_RENEWER" 2>/dev/null
            bash "$SCRIPT_DIR/tree-lock.sh" release >/dev/null 2>&1 || true
        }
        trap '_tl_release' EXIT
        trap '_tl_release; trap - INT;  kill -INT  $$' INT
        trap '_tl_release; trap - TERM; kill -TERM $$' TERM
    else
        echo "=== tree-lock: could not take the working tree ===" >&2
        echo "    ${_TL_ERR:-(acquire gave no reason)}" >&2
        echo "    Proceeding anyway -- this run is UNPROTECTED; a peer's merge may VOID its verdict." >&2
        # Only the no-sid refusal is a launch-shape problem; a peer HOLDING the
        # lock is a different condition and must not be answered with this advice
        # ().
        case "$_TL_ERR" in
            *no-sid*)
                echo "    REMEDY (g-115-9183): relaunch passing LITERAL values -- a bare export is a no-op here." >&2
                echo "      nohup env MIND_AGENT=<agent> MIND_SID=<sid> STORAGE_BACKEND=local \\" >&2
                echo "           bash core/scripts/run-full-suite.sh > <log> 2>&1 &" >&2
                if [ "${BODY_ROLE:-}" = "worker" ]; then
                    echo "    A WORKER Body drops the nohup and the trailing &: a detached worker run is refused (g-115-15778)." >&2
                fi
                echo "    \`export MIND_AGENT MIND_SID\` on UNSET names creates nothing, so it cannot fix this." >&2
                echo "    Confirm the relaunch worked by the LOG DIR (<tmp>/ayoai-suite-run-<agent>, not -shared)," >&2
                echo "    not by the warning going quiet." >&2
                ;;
        esac
    fi
fi

# -u is LOAD-BEARING, not a style choice (). To a redirected FILE
# CPython block-buffers stdout at 8KB, and this run takes ~12 minutes -- so a
# run KILLED before it exits (a caller's timeout, a peer's merge, Ctrl-C) loses
# the entire buffer, VERDICT included, while the chunk logs and halves.jsonl
# survive because those are explicit file writes. The result reads as a clean
# short log rather than as a truncation: measured 2026-08-26, a redirected log
# came back 342 B carrying only the banner bash itself had written, with all 4
# chunk logs present -- indistinguishable from a run that simply had little to
# say. Differential test, same script, killed at 1s of a 3s run:
# buffered -> 0 bytes, `-u` -> the pre-kill output survives.
#
# ── Framework half through the batch-offload chokepoint (, stage 2) ──
#
#  plan section 3: the full-suite runner calls the offload wrapper
# BY DEFAULT. The OFFLOADED JOB IS THE FRAMEWORK (chunked pytest) HALF ONLY:
#   * it is the load the envelope is sized for (L8 derives from the full-run
#     baseline; the chunked half is its majority) and the exact output shape
#     the wrapper's L12 last-marker count extraction is built for;
#   * the invisible half reads the agent's gitignored session WM and the domain
#     half is env-coupled to this box (.env.local, credentials) -- the baseline
#     ledger documents both as phantom-red classes in trees that lack the live
#     session state, and an offloaded job runs credential-free (L11);
#   * this script keeps the tree lock (held for the wrapper call, whose local
#     path is a foreground child), halves.jsonl, --triage and the exit
#     contract below, folding the half in as FRAMEWORK_RC exactly as before.
# The wrapper's DECISION is the single chokepoint (plan section 3): marker or
# env flag or admission refusal -> the SAME half runs locally, with a logged
# DECISION line, never skipped; admitted -> it runs on zakpod1 under the slice
# and its verified rc + streamed TOTAL/VERDICT come back here.
#
# The wrapper runs the job command in a FRESH shell -- the local path in a
# child bash, the remote path as the batch user under systemd-run, inheriting
# NONE of this box's environment -- so the command is self-contained:
#   * cd -- the only host-differentiated piece. Try the L11 checkout first
#     (remote: it exists, but it is the POD's clone, not this tree -- shape
#     note (5) below guards that), fall back to THIS tree (local: the
#     remote path does not exist). The remote checkout is a full clone with
#     the same relative layout, so everything after the cd is identical on
#     both hosts.
#   * env -- STORAGE_BACKEND=local pinned at the call (guard-955), as before.
#     MIND_AGENT/MIND_SID are restated ONLY when this box has them set: the
#     local path inherits them anyway (no-op), and the remote unit needs them
#     for the log-dir naming (the -agent vs -shared discriminator above) and
#     the void-run record. When unset here (the hook-miss case) they are
#     omitted, NEVER set empty -- `os.environ.get(name)` and
#     `os.environ.get(name, "")` disagree on unset-vs-empty for every reader
#     without a default, so "unset" must stay "unset".
#   * interpreter -- the remote's suite interpreter is the batch venv
#     (pytest 7.4.4, probe-verified); this box's python3 comes from the
#     _paths.sh PATH (inherited into the wrapper's child). A -x FILE TEST
#     picks whichever exists -- never a bare no-arg interpreter run: that
#     probes by executing, and a no-arg python on an inherited stdin hangs
#     the job until L8 kills it. If neither exists the job fails loudly,
#     rc=127 class, exactly as a missing interpreter does today.
#   * args -- forwarded with printf %q so flag values (the --override-*
#     justifications carry free text) re-parse exactly in the fresh shell.
#
# L12 count contract (why the wrapper's LAST-marker rule holds for this
# output shape): the .py prints one " %d passed, %d failed, %d errors" per
# chunk and then "TOTAL: %d passed, ..." -- the TOTAL is the last count
# marker on every normal verdict path. One shape prints a number after it:
# an rc_invalid reason line ("Its N passed below is NOT a result") rides the
# contended verdict's reason list, printed after the TOTAL. There the count
# would read one chunk's partial figure, but that run's rc is 2, which the
# wrapper passes through as the job's own verdict (since 2026-11-24 its
# verify_result no longer refuses a nonzero rc), so this script still reads
# INVALID; the count the wrapper logs for that run is informational only.
#
# --triage NEVER offloads. It re-reads THIS host's chunk logs and solo
# re-runs failing files against THIS tree; offloaded, it would triage the
# remote log dir (the wrong target) and re-run solo files in a
# credential-free tree. If the chunked half of the run under triage was
# itself offloaded, its chunk logs sit in the remote log dir and this host's
# triage reports them as NOT RECORDED -- a visible gap, recoverable by
# reading the remote logs, not a silent one.
_FRAMEWORK_TRIAGE=0
for _arg in "$@"; do
    if [ "$_arg" = "--triage" ]; then _FRAMEWORK_TRIAGE=1; fi
done
if [ "$_RFS_HALVES_ONLY" -eq 1 ]; then
    # : the chunked half does NOT run in this mode. FRAMEWORK_RC=0 is
    # not a pass claim -- the framework half ran nothing, and the record written
    # below (_record_half framework ... false) plus this banner say so. The exit
    # contract is decided by the three halves below, exactly as when the framework
    # half is clean.
    echo "=== framework half: SKIPPED (--halves-only, g-115-16251) ==="
    echo "    The chunked pytest half did NOT run. Only the invisible-suite,"
    echo "    deferred-testpath and domain halves below are evidence about this"
    echo "    invocation. For the framework half, run without --halves-only on a"
    echo "    box where the full run can finish."
    FRAMEWORK_RC=0
elif [ "$_FRAMEWORK_TRIAGE" -eq 0 ] && [ -n "${WORLD_PATH:-}" ] && [ -f "$WORLD_PATH/scripts/batch-job.sh" ]; then
    _BATCH_ENV="STORAGE_BACKEND=local"
    [ -n "${MIND_AGENT:-}" ] && _BATCH_ENV="$_BATCH_ENV MIND_AGENT=\"$MIND_AGENT\""
    [ -n "${MIND_SID:-}" ] && _BATCH_ENV="$_BATCH_ENV MIND_SID=\"$MIND_SID\""
    _BATCH_ARGS=""
    for _ba in "$@"; do _BATCH_ARGS="$_BATCH_ARGS $(printf '%q' "$_ba")"; done
    # Three measured shape defects, all caught 2026-10-18 in remote probes
    # before the pilot (the staged job.sh is the evidence each time):
    #   (1) `env A=B ( ... )` — `(` is a reserved word only at command start;
    #       in word position it is a bash syntax error ("syntax error near
    #       unexpected token `('"), so the whole job died at parse time.
    #   (2) `env A=B exec ...` — env(1) execvp's its command by name; `exec`
    #       is a shell builtin, not a command env can run (would be rc=127).
    #   (3) `( cd X )` — a subshell cd: the effect dies with the subshell, so
    #       the job runs in the runner's inherited CWD (remotely the per-job
    #       dir), and pytest fails "file or directory not found" with rootdir
    #       set to the job dir, not the checkout. The cd must be BARE.
    # Bare cd + export + if/fi, `;`-separated, is valid in every position and
    # runs the same two interpreter candidates as before.
    # (4) The FIRST live local leg (2026-10-19 pilot Run A, job
    #     full-suite-20261019-023811) measured one more shape defect: the
    #     fallback `cd "$SCRIPT_DIR/.."` lands in /opt/ayoai-mind/core, one
    #     level short of the repo root, so the job's relative
    #     core/scripts/run-full-suite.py doubled to core/core/scripts/... and
    #     the whole framework half died rc=2 before a single framework test
    #     ran (the staged job.sh + job.out are the evidence). The local
    #     fallback must be the REPO ROOT — two levels up from core/scripts —
    #     so the same relative path is valid on both hosts.
    # (5)  fix (a): the remote leg runs the POD's own checkout, which
    # holds whatever commit was last placed there -- the payload ships no tree.
    # So the job compares that checkout's code trees with THIS tree's at HEAD and,
    # on any difference or any uncommitted code change here, prints an INVALID
    # verdict and exits 2 in a second instead of testing another tree for ~2 h.
    # An unreadable pod tree (empty _have) is INVALID too, never a match: two
    # unreadable sides would otherwise compare equal. The local leg cds to THIS
    # tree and never takes that branch.
    _WANT_TREES="$(git -C "$SCRIPT_DIR/../.." rev-parse HEAD:core HEAD:.claude HEAD:mind_api HEAD:pytest.ini 2>/dev/null | tr '\n' ' ')"
    _WANT_DIRTY="$(git -C "$SCRIPT_DIR/../.." status --porcelain -- core .claude mind_api pytest.ini 2>/dev/null | wc -l | tr -d ' ')"
    _WANT_HEAD="$(git -C "$SCRIPT_DIR/../.." rev-parse --short=10 HEAD 2>/dev/null)"
    _FRAMEWORK_JOB="if cd /var/lib/batch-offload/checkout 2>/dev/null; then \
_have=\$(git rev-parse HEAD:core HEAD:.claude HEAD:mind_api HEAD:pytest.ini 2>/dev/null | tr '\\n' ' '); \
if [ -z \"\$_have\" ] || [ \"\$_have\" != \"$_WANT_TREES\" ] || [ \"$_WANT_DIRTY\" != 0 ]; then \
echo \"VERDICT: INVALID (tested-another-tree) -- the pod checkout is \$(git rev-parse --short=10 HEAD 2>/dev/null) (\$(git log -1 --format=%cI 2>/dev/null)); the requesting tree is ${_WANT_HEAD:-unreadable} with $_WANT_DIRTY uncommitted code path(s). The offload ships no tree (g-115-13123), so this run would not test the requesting tree. Nothing ran. To test this tree, re-run locally with BATCH_OFFLOAD_ENABLED=false (guard-7755).\"; \
exit 2; \
fi; \
else cd \"$SCRIPT_DIR/../..\"; fi ; \
export $_BATCH_ENV ; \
if [ -x /var/lib/batch-offload/venv/bin/python ]; then \
  exec /var/lib/batch-offload/venv/bin/python -u core/scripts/run-full-suite.py$_BATCH_ARGS; \
else \
  exec python3 -u core/scripts/run-full-suite.py$_BATCH_ARGS; \
fi"
    # (6) Until the payload ships a tree (), the remote leg can only
    #     answer (5)'s INVALID; the invisible and domain halves below still run,
    #     the run exits 2, and the caller must relaunch with
    #     BATCH_OFFLOAD_ENABLED=false (2026-11-25: five such INVALIDs on three
    #     worker Bodies, read 1 to 48 min after launch; one Body relaunched
    #     without the flag and got the same INVALID). So this caller defaults
    #     the flag to false, and the wrapper logs
    #     'DECISION: local reason=offload-disabled-env-flag'. An explicit
    #     BATCH_OFFLOAD_ENABLED=true still offers the remote leg. Drop this
    #     default when the payload ships a tree.
    echo "=== framework half: via $WORLD_PATH/scripts/batch-job.sh (batch-offload chokepoint, g-115-12645) ==="
    BATCH_OFFLOAD_ENABLED="${BATCH_OFFLOAD_ENABLED:-false}" bash "$WORLD_PATH/scripts/batch-job.sh" suite "full-suite-$(date +%Y%m%d-%H%M%S)" "$_FRAMEWORK_JOB"
    FRAMEWORK_RC=$?
else
    # No domain tree, no wrapper: the supported pre-stage-1 configuration --
    # same half, same contract, no offload to decide.
    python3 -u "$SCRIPT_DIR_NATIVE/run-full-suite.py" "$@"
    FRAMEWORK_RC=$?
fi

# --triage RUNS NOTHING -- it re-reads chunk logs a prior run already wrote, and
# solo-re-runs only the files that failed in them. The invisible-suite and domain
# halves below are full test runs: firing them here would spend minutes on suites
# triage never examined, and would fold their exit codes into a verdict that is
# about the framework chunk logs alone. Exiting here also keeps the tail banner
# below from misreading triage's rc=1 ("genuine unowned reds found" -- the
# ACTIONABLE result it exists to produce) as "the framework half did not pass".
for _arg in "$@"; do
    if [ "$_arg" = "--triage" ]; then exit "$FRAMEWORK_RC"; fi
done

# ── Per-half result record () ─────────────────────────────────────
#
# --triage globs chunk-*.log and nothing else, so its verdict covers the
# chunked half alone. It was SILENT about the three halves below, and a silent
# exclusion reads as coverage: measured 2026-08-02 (), triage printed
# "2 environmental | 0 genuine" while two shell files in the invisible half were
# red solo. The halves stream to THIS script's stdout and nothing durable is
# written -- a real log dir holds chunk-*.log, this record and the chunk-*.args
# lists (), but NOTHING FROM THESE HALVES (measured 2026-08-10) -- so
# a later triage has nothing to read unless each half's result is recorded
# HERE, at the moment it is produced.
#
# The dir comes from run-full-suite.py --print-out-dir, i.e. the SAME resolver
# the run used. Re-deriving that default in bash would be a second source of
# truth, free to drift from the one that decides where chunk-*.log actually
# land. (The default moved off the synced tree in ; asking rather
# than re-deriving is exactly why this wrapper needed no edit to follow it.)
_OUT_ERR="$(mktemp 2>/dev/null || echo /tmp/rfs-outdir-err.$$)"
_OUT_DIR="$(python3 "$SCRIPT_DIR_NATIVE/run-full-suite.py" --print-out-dir "$@" 2>"$_OUT_ERR")"
if [ $? -ne 0 ] || [ -z "${_OUT_DIR:-}" ]; then
    # Loud, never silent. Without the dir the halves below still RUN and still
    # decide this script's exit code -- only the durable record is lost, so a
    # LATER --triage will correctly say "NOT RECORDED" rather than inventing a
    # pass. Say that out loud so the gap is attributable to this failure.
    echo "=== !!! could not resolve the log dir (--print-out-dir) !!! ==="
    echo "    The halves below will run normally, but their results will NOT be"
    echo "    recorded, so a later --triage will report them as NOT RECORDED."
    sed 's/^/    /' "$_OUT_ERR" 2>/dev/null
    _OUT_DIR=""
fi
rm -f "$_OUT_ERR"

# The half's summary line. LAST LINE IS THE WRONG ANSWER, and the first version
# of this helper used it -- caught by the first live run rather than by reading.
# Both runners print their real summary and THEN a list of failing files, so on
# exactly the runs that matter the last line is a list item: the invisible half
# recorded `  - test_runner_dead_check.sh` in place of
# `invisible-suites: 95/102 files passed, 0 quarantined`. That names ONE of six
# reds while reading like the whole story -- a fragment wearing a summary's
# clothes, which is the same false-completeness this whole feature exists to
# remove, reintroduced inside its own plumbing.
#
# "Last line containing `passed`" is grounded, not guessed: measured against
# both live emitters (run-invisible-suites.sh `N/M files passed, K quarantined`
# and run-domain-tests.sh `N/M unit(s) passed, K skipped`) plus pytest's own
# `N passed`. It stays generic -- no per-runner shape is encoded here
# (guard-2676) -- and the fallback is LABELLED so a fragment is never mistaken
# for a summary a runner actually emitted.
_summary_line() {
    local s
    s="$(grep -E 'passed' "$1" 2>/dev/null | tail -1)"
    if [ -n "$s" ]; then printf '%s' "$s"; return 0; fi
    s="$(awk 'NF{l=$0} END{print l}' "$1" 2>/dev/null)"
    [ -n "$s" ] && printf 'no summary line; last output was: %s' "$s"
}

# $1=half $2=rc $3=ran(true|false) $4=summary
_record_half() {
    [ -n "${_OUT_DIR:-}" ] || return 0
    python3 - "$_OUT_DIR/halves.jsonl" "$1" "$2" "$3" "$4" <<'PYEOF' || true
import json, sys
path, half, rc, ran, summary = sys.argv[1:6]
try:
    rc = int(rc)
except ValueError:
    rc = -1
with open(path, "a", encoding="utf-8") as fh:
    fh.write(json.dumps({"half": half, "rc": rc, "ran": ran == "true",
                         "summary": summary[:400]}) + "\n")
PYEOF
}

# : in --halves-only mode the chunked framework half did NOT run.
# Record that as ran=false so a later --triage reads DID NOT RUN instead of
# silence, and so the record cannot be mistaken for the framework half passing.
# The three halves below record themselves as usual; this is the framework row.
if [ "$_RFS_HALVES_ONLY" -eq 1 ]; then
    _record_half framework 0 false "NOT RUN: --halves-only mode (g-115-16251); run without the flag for the framework half"
fi

# Pytest-invisible suites (). run-full-suite.py drives pytest, which
# by construction collects NEITHER main()-style .py files (no `def test_`) NOR
# any .sh file — so before this call site the framework half of a "full suite"
# run silently excluded 90 test files.
#
# This is the same defect the domain-hook comment below describes, and it was
# sitting in core: run-invisible-suites.sh had ZERO automated callers. Its only
# reference was an honor-system row in
# .claude/rules/run-full-suite-after-deep-code.md telling the agent to remember
# it by name. A runner with no call site is indistinguishable from one that
# always returns clean, and the cost was measured, not theoretical —
# test_iteration_commit.sh sat red for 77 days, and two of its cases passed
# vacuously against a self-disabled production filter.
#
# Existence-guarded for the same reason as the domain hook (a tree without the
# runner is a supported configuration, not a breakage). "$@" is deliberately
# NOT forwarded: those flags (--chunks etc.) belong to run-full-suite.py.
INVISIBLE_RC=0
if [ -f "$SCRIPT_DIR/tests/run-invisible-suites.sh" ]; then
    echo "=== pytest-invisible suites: core/scripts/tests/run-invisible-suites.sh ==="
    # tee, so the operator still sees it stream AND a summary survives for
    # --triage. PIPESTATUS[0] is the runner's rc, never tee's -- a trailing pipe
    # otherwise reports the pipe's success as the command's (guard-1150), which
    # here would record a red half as a pass.
    _INV_LOG="$(mktemp 2>/dev/null || echo /tmp/rfs-invisible.$$)"
    bash "$SCRIPT_DIR/tests/run-invisible-suites.sh" 2>&1 | tee "$_INV_LOG"
    INVISIBLE_RC=${PIPESTATUS[0]}
    _record_half invisible "$INVISIBLE_RC" true "$(_summary_line "$_INV_LOG")"
    rm -f "$_INV_LOG"
else
    # An ABSENT runner is not a passing one. Recording it keeps --triage able to
    # say which of the two it was, instead of printing NOT RECORDED and leaving
    # the reader to guess whether the half ran and passed or never existed.
    _record_half invisible 0 false "runner absent: core/scripts/tests/run-invisible-suites.sh"
fi

# Deferred testpaths (). run-full-suite.py's DEFERRED_TESTPATHS holds
# the pytest.ini testpaths that are COLLECTED but must not run inside the chunk
# pool -- currently mind_api/tests, which is daemon-heavy, sorts last, and fails
# en masse when it runs after ~8,000 other tests while passing 1128/1135 alone.
# See that constant for the full measurement and the revisit condition.
#
# DEFAULT IS ANNOUNCE, NOT RUN -- and that default is a measurement, not caution.
# The first version of this block RAN the deferred path here on the theory that
# "own process" was the missing ingredient. Measured on a fleet box the same day: it
# fails en masse in its own process too, at the end of a run-full-suite
# invocation. So a fresh process fixes nothing -- whatever the resource is, it is
# not process-local.
#
# BEYOND THAT, THE CAUSE IS UNMEASURED, and the honest list of live candidates is
# longer than it first looked:
#   - intra-invocation accumulation (the original reading, still unproven)
#   - contention with a CONCURRENT suite. Measured on this box 2026-07-31: two
#     run-full-suite.sh invocations ran simultaneously for ~11 min because an
#     earlier run was still in its post-chunk phases while a new one launched.
#     A reader who has only seen the chunked-half totals will believe the first
#     run finished -- that is exactly the mistake that produced the overlap.
#     If earlier ladder escalations overlapped the same way, the end-of-invocation
#     mass failure may be cross-invocation contention and not accumulation at all.
# Two further hypotheses were probed and BOTH disproved: cross-tree pollution
# (chunks 14/15 were 100% mind_api) and port/daemon exhaustion (4 live daemons,
# 206 sockets in TIME_WAIT against a 28k ephemeral range).  owns the
# cause. Note the REMEDY below is correct under every candidate above, which is
# why it ships while the cause is still open -- do not read its presence as
# evidence for any one mechanism.
#
# Running it anyway would hand every deep-code closure a ~250-failure red under
# a verdict this runner has already been measured wrong about three times. An
# alarm that is wrong every run is worse than no alarm: the code's own guard-580
# comment records where that ends (times_noise=30 / times_helpful=0).
#
# "Run it FIRST instead" was considered and rejected as unshippable on evidence:
# it is untested, and it would trade a known-bad tail for an unknown-bad head --
# where the head is core/scripts/tests, the suite every closure depends on.
#
# So the honest states are named, not silently collapsed. Before this goal the
# path was invisible AND unknown; now it is collected by _testpaths(), excluded
# by name with a reason, announced on every run, and runnable on demand. Opt in
# on a quiet box with RUN_DEFERRED=1, which folds its rc into the exit contract
# below exactly like the invisible and domain halves.
#
# STORAGE_BACKEND=local is mandatory here for the same reason the .py pins it
# (guard-955): these tests write worlds through subprocesses that inherit the
# environment, and under own-cloud a tmp write collides on the PRODUCTION S3
# key. Not optional, not inherited -- pinned at the call.
DEFERRED_RC=0
# stderr is CAPTURED, not discarded, and the rc is CHECKED. The first version of
# this block sent the resolver's stderr to /dev/null, which made it a ZERO-signal
# path (verify-before-assuming.md rule 4): if the resolver failed for any reason
# -- unimportable run-full-suite.py, a syntax error, a moved file -- DEFERRED_PATHS
# came back empty, the announce below never fired, and the runner went back to
# saying NOTHING about the deferred testpath. That is precisely the blind spot this
# goal closed (guard-1760: the runner reports what it RAN, never what it declined
# to look for), silently regenerated by its own fix. Worse under RUN_DEFERRED=1,
# where the operator believes the deferred half ran and nothing did.
# Found by the fresh-eyes pass on this same goal; reproduced before fixing.
_DEFERRED_ERR="$(mktemp 2>/dev/null || echo /tmp/deferred-resolver-err.$$)"
DEFERRED_PATHS="$(python3 - "$SCRIPT_DIR_NATIVE" <<'PYEOF' 2>"$_DEFERRED_ERR"
import importlib.util, sys
from pathlib import Path
spec = importlib.util.spec_from_file_location("rfs", Path(sys.argv[1]) / "run-full-suite.py")
m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
# ABSOLUTE paths deliberately: this script's PROJECT_ROOT comes from _paths.sh,
# whose source is existence-guarded, and `set -u` would hard-error on an unset
# one. Resolving fully on the python side removes the coupling entirely.
print("\n".join(sorted(str(m.PROJECT_ROOT / p) for p in m.DEFERRED_TESTPATHS
                       if (m.PROJECT_ROOT / p).is_dir())))
PYEOF
)"
_DEFERRED_RESOLVE_RC=$?
if [ "$_DEFERRED_RESOLVE_RC" -ne 0 ]; then
    echo "=== !!! deferred-testpath resolver FAILED (rc=$_DEFERRED_RESOLVE_RC) !!! ==="
    echo "    Could not determine which testpaths are deferred, so this run cannot"
    echo "    tell you whether any exist. Silence below about deferred paths is a"
    echo "    TOOL failure, NOT evidence they are covered. Resolver stderr:"
    sed 's/^/    /' "$_DEFERRED_ERR" 2>/dev/null
    DEFERRED_RC=1
fi
rm -f "$_DEFERRED_ERR"
if [ -n "${DEFERRED_PATHS:-}" ]; then
    while IFS= read -r _dp; do
        [ -n "$_dp" ] || continue
        if [ "${RUN_DEFERRED:-0}" = "1" ]; then
            echo "=== deferred testpath (RUN_DEFERRED=1, own process): $_dp ==="
            _DEF_LOG="$(mktemp 2>/dev/null || echo /tmp/rfs-deferred.$$)"
            # No -q: pytest.ini addopts=-q already quiets; a second -q makes -qq,
            # which suppresses the summary line _summary_line reads ().
            STORAGE_BACKEND=local python3 -m pytest "$_dp" \
                -m "not daemon_integration" 2>&1 | tee "$_DEF_LOG"
            _rc=${PIPESTATUS[0]}
            _record_half deferred "$_rc" true "$_dp: $(_summary_line "$_DEF_LOG")"
            rm -f "$_DEF_LOG"
            # `if` not `[ ] && x`: the && form evaluates to 1 when the test is
            # false, which would abort the loop under a future `set -e` (this
            # script is currently `set -uo pipefail`, so the && form is safe
            # TODAY -- that is exactly the kind of latent coupling worth not
            # leaving behind).
            if [ "$_rc" -ne 0 ]; then DEFERRED_RC=$_rc; fi
        else
            echo "=== deferred testpath NOT RUN: $_dp ==="
            echo "    Excluded from this invocation: it fails en masse after the rest of"
            echo "    the suite has run, in the pool AND in its own process, while passing"
            echo "    alone. Cause unmeasured -- g-115-4326. This run says NOTHING about it."
            echo "    Cover it separately on a quiet box:"
            # No -q here either: the operator copies this line verbatim, and
            # -q on top of pytest.ini addopts=-q makes -qq, which hides the
            # very summary line this run exists to report ().
            echo "      STORAGE_BACKEND=local python3 -m pytest $_dp -m \"not daemon_integration\""
            echo "    Or fold it into this invocation with RUN_DEFERRED=1 (expect noise)."
            # ran=false, NOT rc=0. This half is the one most easily misread as
            # covered -- it is announced on every run and executed on almost
            # none -- so --triage must be able to print DID NOT RUN rather than
            # a pass it never earned.
            _record_half deferred 0 false "NOT RUN: $_dp (RUN_DEFERRED=1 to include)"
        fi
    done <<< "$DEFERRED_PATHS"
elif [ "$_DEFERRED_RESOLVE_RC" -eq 0 ]; then
    # Empty set + healthy resolver (the designed end state since ):
    # record it explicitly, or --triage prints "NOT RECORDED -- says NOTHING"
    # forever about a half that intentionally has no members. Guarded on the
    # resolver rc: a FAILED resolve must stay unrecorded -- that silence is
    # ignorance, not coverage (guard-1947).
    _record_half deferred 0 true "deferred set empty -- all declared testpaths ran in the chunked pool"
fi

# Domain-test hook slot (). Pattern B per
# core/config/conventions/domain-hooks.md: core NAMES the slot, the world
# PROVIDES the script. Before this, the domain test dir had no runner and no
# caller — its files executed only when a human or agent remembered them by
# name, which is the invisible-suite class  already paid for in core.
#
# The existence guard is NOT the guard-139 anti-pattern. guard-139 forbids
# fallbacks that MASK A BROKEN CONTRACT; a world with no domain tests is a
# supported configuration, not a breakage. Nothing here silences the runner:
# its stdout/stderr pass through untouched, and a present-but-FAILING runner
# changes this script's exit code.
# WORLD_PATH comes from the _paths.sh source hoisted above the framework call
# (); this block no longer re-sources it. When _paths.sh is absent
# WORLD_PATH stays unset and the guard below skips the hook, exactly as before.
DOMAIN_RC=0
if [ -n "${WORLD_PATH:-}" ] && [ -f "$WORLD_PATH/scripts/run-domain-tests.sh" ]; then
    echo "=== domain test suite: $WORLD_PATH/scripts/run-domain-tests.sh ==="
    _DOM_LOG="$(mktemp 2>/dev/null || echo /tmp/rfs-domain.$$)"
    bash "$WORLD_PATH/scripts/run-domain-tests.sh" 2>&1 | tee "$_DOM_LOG"
    DOMAIN_RC=${PIPESTATUS[0]}
    _record_half domain "$DOMAIN_RC" true "$(_summary_line "$_DOM_LOG")"
    rm -f "$_DOM_LOG"
else
    # A world with no domain runner is a supported configuration, not a
    # breakage (see the existence-guard note above) -- but "supported" is not
    # "passed", and only a recorded ran=false can say which one this was.
    _record_half domain 0 false "no domain runner (world hook absent)"
fi

# Exit contract preserved exactly (0 clean | 1 genuine failures | 2
# INVALID/contended | 3 setup). The framework rc WINS when non-zero, so a
# contended run (2) is never downgraded to a plain failure by a domain red.
# An invisible-suite, deferred-testpath, or domain red surfaces as 1 only when
# the framework half was clean — none may mask a contended (2) verdict, since 2
# means "this number means NOTHING, re-measure" and must not read as a plain
# failure.
# Tail banner (). The exit code above is honest, but the LOG is what
# callers actually read — and when the framework half dies at its FIRST line, that
# error is line 1 of ~15 while the invisible-suite and domain halves still run below
# it and print green. A reader who reads the tail (or pipes through `tail -40`) sees
# a passing run in which ZERO framework tests executed: the same
# looks-like-coverage-delivers-none shape as rb-5650, inside the tool
# run-full-suite-after-deep-code.md calls "The ONE safe way to run the framework
# suite on this box". Restating the failure LAST puts it where the eye lands.
#
# rc=127 is called out separately because it is the one code meaning the suite did
# not RUN AT ALL (interpreter unresolvable) rather than ran-and-failed — that
# distinction decides whether a red is a regression to triage or a setup problem to
# fix, and collapsing them sends the reader hunting a bug that never executed.
if [ "$FRAMEWORK_RC" -ne 0 ]; then
    echo ""
    if [ "$FRAMEWORK_RC" -eq 127 ]; then
        echo "=== !!! FRAMEWORK HALF DID NOT RUN (rc=127, interpreter not found) !!! ==="
        echo "ZERO framework tests executed. Any green above covers the invisible-suite"
        echo "and domain halves ONLY -- it is NOT evidence about the framework suite."
        echo "This is a setup failure, not a test regression: do not triage it as a red."
    else
        echo "=== !!! FRAMEWORK HALF DID NOT PASS (rc=$FRAMEWORK_RC) !!! ==="
        echo "Any green printed above covers the invisible-suite and domain halves ONLY."
        echo "rc=1 genuine failures | rc=2 INVALID/contended (re-measure) | rc=3 setup."
    fi
fi

if [ "$FRAMEWORK_RC" -ne 0 ]; then exit "$FRAMEWORK_RC"; fi
if [ "$INVISIBLE_RC" -ne 0 ]; then exit 1; fi
if [ "$DEFERRED_RC" -ne 0 ]; then exit 1; fi
if [ "$DOMAIN_RC" -ne 0 ]; then exit 1; fi
exit 0
