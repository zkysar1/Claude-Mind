#!/usr/bin/env bash
# DAEMON-ONLY. No Python CLI fallback. See:
#   .claude/rules/no-python-cli-fallback.md
#   world/knowledge/tree/system/daemon-only-architecture.md
#
# owncloud-flush.sh — force an immediate own-cloud mirror sweep via the daemon.
#
# Pushes every governed-dir file this machine owns (world, meta, owned-agent
# dirs INCLUDING session/ continuity files) to S3 NOW, instead of waiting for
# the daemon's periodic sweep thread's next tick (default 120s). Called by
# /stop's graceful handler (aspirations-graceful-stop D6.7) so a machine-move
# right after a clean /stop cannot strand the session's last continuity writes
# (handoff.yaml, working-memory.yaml, execution-diary.jsonl, ...) on the local
# disk where the next machine would never see them.
#
# Why a daemon endpoint and NOT `py -3 owncloud_sync.py --all`: only the daemon
# has the scoped MIND_AWS_* creds + governed roots loaded in its environment
# (via _load_env_local at daemon start). A bare CLI sweep from the loop would
# lack creds and silently no-op. The endpoint calls the SAME owncloud_sync.sweep()
# the periodic thread calls — one sweep code path, no drift.
#
# Output: a one-line summary on stdout (backend, pushed, errors).
# Exit codes:
#   0  — flush succeeded (incl. local-backend no-op, or call OK but unparseable)
#   1  — daemon returned an error, OR the sweep reported per-file errors>0
#        (so /stop D6.7's `|| echo WARN` fires and the user is told)
#
# Optional --agent <name> (design §6 /stop flush): narrow the flush to
# agents/<name>/ with full re-HEAD, so the stopping agent's dir is guaranteed
# complete in S3 before its claim is released. Absent => full owned-set flush
# (world/meta/all owned agents) — the periodic-sweep race-closer. The endpoint's
# ownership filter prunes the dir if this machine does NOT own it, so --agent can
# never push a peer's cache.
#
# Usage: bash core/scripts/owncloud-flush.sh [--agent <name>]
set -euo pipefail

_RUNTIME_SELF="$(cd "$(dirname "$0")" && pwd)"
PROJECT_ROOT="$(cd "$_RUNTIME_SELF/../.." && pwd)"
CORE_ROOT="$PROJECT_ROOT/core"

AGENT=""
while [ $# -gt 0 ]; do
    case "$1" in
        --agent) AGENT="${2-}"; shift $(( $# >= 2 ? 2 : 1 ));;
        *) echo "[owncloud-flush] unknown arg: $1" >&2; exit 2;;
    esac
done

source "$CORE_ROOT/scripts/_runtime.sh"

# rt_url_encode is defined by _runtime.sh (sourced above) — build the query only
# after the source so the helper exists.
if [ -n "$AGENT" ]; then
    _FLUSH_QUERY="agent=$(rt_url_encode "$AGENT")"
    _do_call() { rt_call POST /v1/admin/owncloud-flush --query "$_FLUSH_QUERY"; }
else
    _do_call() { rt_call POST /v1/admin/owncloud-flush; }
fi

# Capture STDOUT only (no 2>&1). rt_call routes the JSON body to stdout on
# success; rt_check_staleness warnings ("[runtime] WARNING: daemon is running
# stale code ...") and rc=2 error bodies go to STDERR. Merging stderr into
# RESPONSE would prepend non-JSON to the body and break the parser below — and
# a stale daemon is the COMMON case right after a framework edit. Leaving stderr
# unredirected lets those messages flow to the user's terminal harmlessly.
rc=0
RESPONSE="$(_do_call)" || rc=$?

if [ "$rc" = "3" ]; then
    # DAEMON-ONLY (2026-05-14 cutover): no Python CLI fallback. One spawn try.
    if rt_try_autospawn; then
        rc=0
        RESPONSE="$(_do_call)" || rc=$?
    fi
fi

case $rc in
    0) ;;  # fall through to summary
    # rc=2: rt_curl already printed the error body to stderr (visible above), so
    # RESPONSE is empty here — do not interpolate it.
    2) echo "[owncloud-flush] daemon returned an error (detail on stderr above)" >&2; exit 1;;
    3) rt_no_daemon_error "owncloud-flush.sh";;
    *) echo "[owncloud-flush] unexpected rc=$rc" >&2; exit "$rc";;
esac

# Summarize the JSON body. python exits 0 (clean / no-op) or 2 (sweep errors>0);
# any other rc means python is unavailable or the body was unparseable -> the
# rt_call itself returned 0, so the flush request succeeded; degrade to echoing
# the raw response and exit 0 (do NOT fail a clean stop on a pretty-print hiccup).
# rt_python_launcher is the SSOT for the inline-python launcher (every other
# daemon-aware wrapper uses it): "py -3" on Windows, "python3" on POSIX, empty
# on a Windows box without the `py` launcher. UNQUOTED below so "py -3" splits
# into two words. RESPONSE is passed via env (NOT interpolated into the
# single-quoted source) per guard-165.
PYLAUNCH="$(rt_python_launcher 2>/dev/null || true)"
if [ -z "$PYLAUNCH" ]; then
    # No python launcher: the flush already succeeded; degrade to raw echo.
    echo "[owncloud-flush] (raw) $RESPONSE"
    exit 0
fi
pyrc=0
SUMMARY="$(RESPONSE="$RESPONSE" $PYLAUNCH - <<'PYEOF'
import json, os, sys
try:
    r = json.loads(os.environ["RESPONSE"])
except Exception:
    sys.exit(3)  # unparseable -> bash degrades to raw echo
backend = r.get("backend", "?")
if not r.get("flushed"):
    if "error" in r:
        print(f"[owncloud-flush] FAILED (backend={backend}): {r['error']}")
        sys.exit(2)
    print(f"[owncloud-flush] no-op (backend={backend}; {r.get('reason','')})")
    sys.exit(0)
errs = r.get("errors", 0)
# pruned_agents / skipped_unchanged are BOTH computed by sweep() and BOTH
# returned by the daemon endpoint, and both used to be dropped here. The
# pruned one is the load-bearing omission (guard-1579): on a box holding no
# live RUNNING claim every agent dir is pruned, so the flush pushes nothing
# agent-scoped and printed `pushed=0 ... errors=0` — byte-identical to a
# healthy no-op. An assistant-mode session then believes its agent-private
# encodings propagated when they never left the disk.
pruned = r.get("pruned_agents", 0)
scope = r.get("scope", "all-owned")
print(f"[owncloud-flush] backend={backend} scope={scope} "
      f"pushed={r.get('pushed',0)} in_sync={r.get('in_sync',0)} "
      f"scanned={r.get('scanned',0)} conflicts={r.get('conflicts',0)} "
      f"skipped_unchanged={r.get('skipped_unchanged',0)} "
      f"pruned_agents={pruned} "
      f"errors={errs} "
      f"manifest_saves_lost={r.get('manifest_saves_lost',0)}")
if pruned:
    # stderr, so a caller parsing the single summary line above is unaffected.
    # `pruned_agent_names` may be ABSENT against a daemon that has not been
    # restarted since it started returning names — degrade to the count rather
    # than printing an empty list, which would read as "no dirs named".
    names = r.get("pruned_agent_names") or []
    which = ", ".join(names) if names else "(names unavailable — daemon predates this field)"
    # pruned_agents has TWO causes and the count CONFLATES them (owncloud_sync
    # sweep: the owned-prune, then the only_agent narrowing, both feeding one
    # counter). Attributing every prune to missing ownership is FALSE under
    # --agent: that scope drops every OTHER agent dir even ones this box fully
    # owns — test_sweep_only_agent_scopes_to_one_owned_dir asserts
    # pruned_agents==1 with own-all, i.e. a prune with zero ownership involved.
    # That matters because `--agent <name>` is the confirm-recipe guard-1579
    # itself recommends, so the wrong attribution would land exactly where an
    # operator is looking for a trustworthy answer. `scope` is the discriminator
    # and the endpoint already returns it.
    if scope.startswith("agent:"):
        why = (f"scope is {scope}, so sibling dirs are pruned BY THE NARROWING "
               f"regardless of ownership — this says nothing about whether this "
               f"box holds their claims. Re-run without --agent to test ownership")
    else:
        why = ("this machine holds no live RUNNING claim for them; encode to "
               "world/ or meta/ stores if the artifact must reach the fleet")
    print(f"[owncloud-flush] WARN: {pruned} agent dir(s) pruned — NOT pushed, "
          f"and writes under them are local-only from this box: {which}. "
          f"{why} (guard-1579).", file=sys.stderr)
if errs:
    # WHICH files failed and why, mirroring the pruned block above ().
    # The endpoint reported `errors=N` and named nothing, four lines below a
    # `pruned_agent_names` list that exists for exactly this reason. The
    # identities were recorded by _record_error the whole time and dropped by
    # the payload whitelist. Degrade to the count rather than printing an empty
    # list against a daemon predating the field -- an empty list would read as
    # "no files named", the same false-clean this fixes.
    eps = r.get("error_paths") or []
    if eps:
        for e in eps:
            print(f"[owncloud-flush] error [{e.get('phase')}] {e.get('path')}: "
                  f"{e.get('exc')}: {e.get('msg')}", file=sys.stderr)
        more = r.get("error_paths_truncated", 0)
        if more:
            print(f"[owncloud-flush] ... and {more} more error(s) not named",
                  file=sys.stderr)
    else:
        print(f"[owncloud-flush] WARN: {errs} error(s) with no identities returned "
              f"-- daemon predates the error_paths field (restart it to see WHICH "
              f"files are unpushable).", file=sys.stderr)
# Exit semantics deliberately UNCHANGED: pruning is normal and expected on any
# box that does not own a dir, so it must not fail /stop's D6.7 flush.
sys.exit(2 if errs else 0)
PYEOF
)" || pyrc=$?

case $pyrc in
    0) echo "$SUMMARY"; exit 0;;
    2) echo "$SUMMARY"
       echo "[owncloud-flush] WARN: sweep reported errors — periodic sweep will retry; avoid an immediate machine-move" >&2
       exit 1;;
    *) # python unavailable / unparseable: the call succeeded, just echo raw.
       echo "[owncloud-flush] (raw) $RESPONSE"; exit 0;;
esac
