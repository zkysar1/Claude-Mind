#!/usr/bin/env python3
"""Shared-heartbeat tick plumbing — ONE interval, ONE pytest chokepoint, ONE spawn.

`heartbeat-tick.sh` owns every liveness leg (per-Body carrier, agent-wide
runner-heartbeat, team-state last_active, runner-claim renewal, reducer
self-fence). This module owns what a CALLER of that script needs and must not
re-derive on its own:

  * SHARED_HEARTBEAT_INTERVAL_S and the `due()` predicate over a stamp file;
  * the pytest chokepoint (g-115-5310): the tick's team-state leg is the
    phantom-shard writer, so under pytest it fires only with the explicit opt-in;
  * `spawn_detached()`, the fire-and-forget form a hook may use — a PreToolUse
    hook sits on the critical path of EVERY tool call, and a tick that waits on a
    slow daemon would time the hook out and drop the MIND_AGENT injection for
    that call (guard-1562 shape: a liveness courtesy must never block work);
  * `maybe_tick()`, the per-Body decision both tool-call hooks share, so the
    two of them tick a Body at most once per interval between them.

Callers — keep this list current, it is the caller inventory (g-115-8200):
  * core/scripts/execution-diary.py `_tick_shared_heartbeat_if_due` — on every
    diary write, synchronous (g-306-233).
  * core/scripts/bash-agent-inject.py `_maybe_tick_heartbeat` — before every
    Bash tool call, detached, via `maybe_tick()`. This is what makes a runner's
    freshness independent of its iteration length: a served 27B whose precheck
    alone ran past OWNERSHIP_STALE_SECONDS read as a crashed reducer, and its
    worker Body parked (measured 2026-08-28, coach on a fleet box).
  * core/scripts/presence-tick.py — after EVERY tool call (PostToolUse '*'),
    detached, via `maybe_tick(..., full_allowed=False)`: worker Bodies only
    (g-375-80). Before it, a worker's carrier aged through any stretch without
    a Bash call, and a slow Body's Read/Edit/Grep stretch lasted hours: the
    stranded-claim sweep released a fleet box's live claim at 04:42 on 2026-09-29.
    In an ASSISTANT session the same call renews the goal claims that session
    holds, whatever carrier it has (`_maybe_renew_seat_claims`).
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

# How long either liveness signal may go unrefreshed before a caller fires a
# tick. Must stay FAR below BOTH windows it protects, so a tick can fail several
# times over and still be retried inside the shorter one:
#   reducer — OWNERSHIP_STALE_SECONDS      3900s (peer may break the claim)
#   worker  — foreign-SID grace           7200s (sweep pops the claim)
SHARED_HEARTBEAT_INTERVAL_S = 600

# How often an assistant session at work has the claims it holds looked at.
# seat-claim-renew.py renews a claim from RENEW_AFTER_MIN (60) on, so the oldest claim such
# a session holds is 60 + 30 min: below the 120 min at which the stranded-claim sweep frees
# another session's claim, the 180 min of the abandoned-claim lane, and the 4 h timeout.
# A pass the store gave no answer to (it restarts) would let that claim reach 120: such a pass
# sets its stamp back itself, and the next one is due after SEAT_CLAIM_RETRY_S ().
SEAT_CLAIM_CHECK_S = 1800
SEAT_CLAIM_RETRY_S = 300

# Lines kept when the detached tick's log is rotated (same shape as
# bash-inject-misses.jsonl: bounded, never a growing file).
_LOG_KEEP_LINES = 200
_LOG_ROTATE_BYTES = 100_000


def pytest_suppressed() -> bool:
    """True when a tick must NOT fire because this process is a pytest test.

    The chain is heartbeat-tick.sh -> team-state-update.sh -> daemon shard
    write, and the DAEMON resolves its own world path, so no env var set in a
    test process can redirect it: a test that reaches the tick materialises a
    REAL row in the live fleet roster. The opt-in exists for the one suite that
    stages a relocated PROJECT_ROOT with a stub recorder in place of the tick.
    """
    return bool(os.environ.get("PYTEST_CURRENT_TEST")) and not os.environ.get(
        "MIND_DIARY_SHARED_TICK_TEST")


def due(*stamps: Path, now: float | None = None,
        interval: float = SHARED_HEARTBEAT_INTERVAL_S) -> bool:
    """True when EVERY stamp is at least the interval old (a missing stamp is
    infinitely old). Passing two stamps lets two callers share one window."""
    t = time.time() if now is None else now
    for stamp in stamps:
        try:
            if t - stamp.stat().st_mtime < interval:
                return False
        except OSError:
            continue
    return True


def _rotate(log_path: Path) -> None:
    try:
        if log_path.exists() and log_path.stat().st_size > _LOG_ROTATE_BYTES:
            lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
            if len(lines) > _LOG_KEEP_LINES:
                log_path.write_text("\n".join(lines[-_LOG_KEEP_LINES:]) + "\n",
                                    encoding="utf-8")
    except Exception:
        pass


def maybe_tick(agent: str, sid: str, state_dir: Path, project_root: Path,
               script_dir: Path, *, full_allowed: bool = True, via: str = "") -> None:
    """Tick THIS Body's liveness from a tool-call hook, at most once per interval.

    `state_dir` is the agent's `session/` dir, which holds the carrier.
    ROLE SPLIT: the tick's own state gate separates a cross-box worker (IDLE by
    design) from the reducer, but a same-box worker shares agent-state=RUNNING
    and would renew the reducer's lease with the shared runner-token. So:
    SID == running-session-id -> the full tick, on the diary path's own
    `claim-renewal-last` window (one tick per interval across both callers);
    any other Body -> `--body-only`, which refreshes only its carrier, on a
    per-SID stamp under core/logs that every tool-call hook shares. A caller
    passes `full_allowed=False` when its environment is not the one the full
    tick's agent-wide legs were built for; the reducer then keeps its other
    cadences. A session with NO carrier is not a Body and never ticks, and
    this never creates the carrier: /start and the tick own that. Nor does a
    session its worker /stop LANDED
    (_session_binding.landed_mode_in): its Body is closed, and a carrier it
    kept fresh would read as a live worker to the reducer's sweeps and to the
    worker-ref retire gate for as long as the session stayed open. Fail-open
    on every path.

    An ASSISTANT session may hold goals too, and no carrier keeps them for it. The hook
    that runs after every tool call (`full_allowed=False`) renews them first, whether the
    session has a carrier or not. The Bash hook leaves that alone: its fast path mirrors
    the decision to tick by hand.
    """
    try:
        if not sid or any(c in sid for c in ("/", "\\", "\n", "\r", " ")) or ".." in sid:
            return
        from _session_binding import _SESSIONS_DIRNAME, landed_mode_in
        session_dir = state_dir.parent / _SESSIONS_DIRNAME / sid
        if not full_allowed:
            try:   # a renewal that fails must not cost a Body its tick
                _maybe_renew_seat_claims(agent, sid, session_dir, project_root, script_dir, via=via)
            except Exception:
                pass
        if not (state_dir / f"body-heartbeat-{sid}.json").is_file() or landed_mode_in(session_dir):
            return
        if pytest_suppressed():
            return
        running = ""
        try:
            running = (state_dir / "running-session-id").read_text(encoding="utf-8").strip()
        except OSError:
            pass
        if running == sid:
            if not full_allowed:
                return
            body_only = False
            stamp = state_dir / "claim-renewal-last"
        else:
            body_only = True
            stamp = project_root / "core" / "logs" / "heartbeat-hook" / sid
        if not due(stamp):
            return
        # Stamp BEFORE the spawn so a slow or failing tick cannot re-fire on
        # every subsequent call (the same order execution-diary.py uses).
        stamp.parent.mkdir(parents=True, exist_ok=True)
        stamp.touch()
        spawn_detached(
            script_dir, agent, sid, body_only=body_only,
            log_path=project_root / "core" / "logs" / f"heartbeat-hook-{agent}.log",
            cwd=project_root, via=via)
    except Exception:
        pass


def _maybe_renew_seat_claims(agent: str, sid: str, session_dir: Path, project_root: Path,
                             script_dir: Path, *, via: str = "") -> None:
    """Start seat-claim-renew.py for an ASSISTANT session, at most once per SEAT_CLAIM_CHECK_S.

    No carrier keeps a claim for an assistant session: it has none, or an observer's (/start
    writes that one while the agent runs), or the closed one of its worker life. So the doors
    that judge a claim took its goals for abandoned, and a worker took over goals such a
    session was still working on (g-306-819 on 2026-12-22, 4 h 1 min after its claim; earlier:
    rb-100277, rb-101472, rb-102124; sessions with a carrier, left out until then: seven goals
    on 2026-12-25, g-353-13836). The tool call that brings us here IS the evidence that the
    session lives. One that stops calling tools renews nothing, and its claims lapse as they
    always did.
    """
    from _session_binding import binding_mode_in
    if binding_mode_in(session_dir) != "assistant" or pytest_suppressed():
        return
    stamp = project_root / "core" / "logs" / "heartbeat-hook" / f"seat-{sid}"
    if not due(stamp, interval=SEAT_CLAIM_CHECK_S):
        return
    stamp.parent.mkdir(parents=True, exist_ok=True)
    stamp.touch()   # before the spawn, as in maybe_tick
    spawn_script([sys.executable, str(Path(script_dir) / "seat-claim-renew.py"),
                  "--agent", agent, "--sid", sid, "--stamp", str(stamp)], agent, sid,
                 log_path=project_root / "core" / "logs" / f"heartbeat-hook-{agent}.log",
                 cwd=project_root, label="seat-claims", via=via)


def spawn_detached(script_dir: Path, agent: str, sid: str, *, body_only: bool,
                   log_path: Path, cwd: Path, via: str = "") -> None:
    """Fire heartbeat-tick.sh and return without waiting.

    The child runs in its own session (POSIX) / detached process group
    (Windows) so it outlives the hook process that spawned it, and its stdout +
    stderr land in `log_path` — never on the hook's stdout, which is the hook
    JSON channel. `--body-only` refreshes only this SID's per-Body carrier and
    exits before the agent-wide runner signal, which only the reducer may
    advance. `via` names the caller on the log line when it is not the Bash
    hook, whose lines keep their old shape. Fail-open on every path: a liveness
    courtesy must never block the tool call it rides on.
    """
    try:
        from _runtime_bash import bash_cmd  # guard-580: never a bare "bash" argv[0]

        argv = bash_cmd(str(Path(script_dir) / "heartbeat-tick.sh"),
                        *(["--body-only"] if body_only else []))
    except Exception:
        return
    spawn_script(argv, agent, sid, log_path=log_path, cwd=cwd,
                 label="body-only" if body_only else "full", via=via)


def spawn_script(argv: list, agent: str, sid: str, *, log_path: Path, cwd: Path,
                 label: str, via: str = "") -> None:
    """The detached start `spawn_detached` describes, for any argv. Fail-open."""
    try:
        # Imported here, not at module top: bash-agent-inject.py imports this
        # module on every Bash call, and only a due tick needs subprocess.
        import subprocess

        env = dict(os.environ)
        env["MIND_AGENT"] = agent
        env["MIND_SID"] = sid
        log_path.parent.mkdir(parents=True, exist_ok=True)
        _rotate(log_path)
        kwargs: dict = {}
        if sys.platform == "win32":
            kwargs["creationflags"] = (subprocess.CREATE_NO_WINDOW
                                       | subprocess.CREATE_NEW_PROCESS_GROUP)
        else:
            kwargs["start_new_session"] = True
        with open(log_path, "a", encoding="utf-8") as log:
            log.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} tick sid={sid} {label}"
                      f"{f' via={via}' if via else ''}\n")
            log.flush()
            subprocess.Popen(
                argv, env=env, cwd=str(cwd), stdin=subprocess.DEVNULL,
                stdout=log, stderr=subprocess.STDOUT, close_fds=True, **kwargs)
    except Exception:
        pass
