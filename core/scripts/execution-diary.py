#!/usr/bin/env python3
"""Execution diary — append-only reasoning breadcrumb trail.

Captures key decision points, failures, findings, and approach changes during
goal execution. Unlike WM slots (which are overwritten), the diary is cumulative.
It survives autocompact because it's on disk, and the postcompact restore reads
the last N entries to inject into fresh context.

Subcommands:
  append       — Add a diary entry from stdin JSON
  read         — Read recent entries (--limit, --since, --goal)
  summary      — Generate compressed summary for post-compact injection
  trim         — Remove entries older than N hours
  phase-start  — Emit a phase-start marker (Tier 0 token-cost telemetry)
  phase-end    — Emit a phase-end marker (Tier 0 token-cost telemetry)

Phase markers (Tier 0, plan: i-had-one-agent-luminous-reddy.md):
  Each phase-start/phase-end pair brackets a loop phase. phase-cost-report.py
  consumes these to compute per-phase wall-clock duration (token-cost proxy).
  Pairing is greedy by time order on (phase_name, iteration) key.
  Nested phases are allowed — a sub-phase can start while its parent is open.
  Name convention: "phase-<num>[-<sub>]" chosen by the emitting SKILL.md.
"""

import argparse
import json
import os
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path

# : force utf-8 on stdin/stdout/stderr (covers Windows cp1252 fallback
# when callers bypass the _platform.sh PYTHONIOENCODING=utf-8 shim).
from _stdio import reconfigure_stdio  # noqa: E402
reconfigure_stdio()

from _paths import AGENT_DIR, SESSIONS_DIRNAME, assert_agent_dir
from _runtime_bash import bash_cmd  # guard-580: never a bare "bash" argv[0]

# : fail loud at import time if MIND_AGENT unset; replaces the
# opaque `None / "session"` TypeError class the next line would otherwise raise.
assert_agent_dir("execution-diary")

DIARY_PATH = AGENT_DIR / "session" / "execution-diary.jsonl"


def _advance_heartbeat():
    """Sync the runner-heartbeat with this diary write.

    Recovery-gate.sh Condition 2 (heartbeat-stale) and Condition 2.7 (diary-
    stale) are designed as independent multi-signal liveness probes. They
    drifted apart in practice: heartbeat-tick fires ONLY at Phase -0.5 of each
    iteration, but diary appends fire at every phase boundary and finding
    emission. A single goal spanning >30 min between iteration boundaries
    (zeta g-271-19 took 75 min on 2026-05-13) staled heartbeat while diary
    appends kept happening, triggering false-positive recovery.

    Re-sync mechanism: every successful diary write ticks the heartbeat by
    direct file touch. The two staleness signals now move together.

    Why direct touch (not heartbeat-tick.sh subprocess): on Windows + Git
    Bash, Python's subprocess.run cannot propagate env vars (including
    MIND_AGENT) reliably to the bash child — empirically verified
    2026-05-14. Calling heartbeat-tick.sh that way produces an empty
    AGENT_DIR and a touch failure. The state gate below (refuse when
    state=IDLE) mirrors heartbeat-tick.sh's guard, so the contract is
    preserved. team-state.agent_status.last_active is not synced from
    here — Phase -0.5 (the canonical heartbeat-tick caller) covers that on
    each iteration boundary, and team-state staleness has its own thresholds.

    Fail-open: any error swallowed. A diary write must NEVER fail because
    heartbeat propagation had an opinion.
    """
    # DO NOT add a mkdir(parents=True) call here — every caller of this
    # function (cmd_append, _emit_phase_marker) has already created the
    # session/ parent dir before its diary write. Adding it here would be
    # cognitive-load dead code: the second writer never observes the dir
    # absent.
    try:
        state = ""
        state_file = AGENT_DIR / "session" / "agent-state"
        if state_file.exists():
            state = state_file.read_text(encoding="utf-8").strip()
        if state != "IDLE" and not _is_worker_body():
            # The agent-WIDE heartbeat stays gated — a fresh runner-heartbeat
            # against agent-state=IDLE is the 2026-05-13 desync class (guard-543).
            # A worker Body never touches it either: that file is the REDUCER's
            # liveness, and a worker refreshing it would mask a dead reducer
            # (the Body-writes-while-the-Mind-is-dead class, guard-3604). The
            # shared tick below writes the per-Body heartbeat instead.
            (AGENT_DIR / "session" / "runner-heartbeat").touch()
        # The shared tick fires on BOTH roles, deliberately OUTSIDE the gate
        # above. It carries its own gate and splits the two signals correctly:
        # the per-Body heartbeat is written ABOVE it, the claim renewal BELOW.
        # A WORKER is IDLE by design, so gating this call on RUNNING is exactly
        # what left a long worker unit with no liveness refresh at all.
        _tick_shared_heartbeat_if_due()
    except Exception:
        pass


# The interval and the pytest chokepoint live in _shared_tick, shared with the
# hook caller (bash-agent-inject.py, ) so the two rate limits cannot
# drift apart. Imported by name so this module's public constant stays.
from _shared_tick import SHARED_HEARTBEAT_INTERVAL_S, pytest_suppressed  # noqa: E402

# One-shot latch for the under-pytest suppression notice below. Module level so
# the notice is emitted once per PROCESS; a suite makes thousands of diary writes.
_SHARED_TICK_PYTEST_NOTICE = False


def _tick_shared_heartbeat_if_due():
    """Keep BOTH liveness signals on the same cadence as the local heartbeat.

    Serves the two roles at once, because the tick it calls already separates
    them and neither role may do the other's job:

      * REDUCER (RUNNING) — renews the cross-machine DDB lease, and runs the
        self-fence. Both live BELOW heartbeat-tick's state gate.
      * WORKER (IDLE by design) — the tick writes the per-Body heartbeat, which
        sits ABOVE that gate (g-306-208), then exits 2 before reaching the claim.
        So a worker refreshes its own liveness and provably cannot renew or
        touch the reducer's claim. rc=2 here is EXPECTED and must never be
        branched on.

    The worker half matters on the same measurement the reducer half does:
    per-Body liveness ticked only once per worker-loop CYCLE, so a single long
    unit left it frozen. Measured 2026-08-06 on a fleet box, 11 minutes into an active
    unit: body-heartbeat 7.6 minutes stale and not advancing, against
    stranded-claim-sweep's 120-minute foreign-SID grace. A unit longer than that
    grace gets its claim popped mid-execution while the Body is healthy and
    working — and the previous unit ran ~140 minutes.

    `_advance_heartbeat` above exists because the two LOCAL staleness signals
    drifted apart. The same drift then reopened one level up, between the local
    signal and the distributed one, and this time the fast half is the half that
    makes everything LOOK healthy:

      * runner-heartbeat  — touched here, on every diary write (continuous)
      * DDB claim renewal — inside heartbeat-tick.sh, Phase -0.5 only (per-iteration)
      * reducer self-fence — also inside heartbeat-tick.sh (per-iteration)

    So a single goal running longer than OWNERSHIP_STALE_SECONDS lets the lease
    expire while the reducer is perfectly healthy and every local probe reports
    fresh. A peer then sees a free claim and comes up as a SECOND REDUCER, and
    the self-fence that would catch it is behind the same slow cadence.

    Measured 2026-08-06 on a fleet box (live reducer, healthily executing goals):
    runner-heartbeat 6s old while the DDB claim heartbeat was 2794s old and
    aging 1:1 with wall clock. An invoked-by-hand renewal reset it to 0s, so the
    renewal path was never broken — only unreached. Note the failure marker from
    g-306-221 stays ABSENT throughout, because a leg that never RUNS never
    fails: that visibility fix cannot see this mode, and reports healthy.

    The docstring above already cites a 75-minute goal as a real event, so the
    exposure is not hypothetical — it is the same goal length, measured against
    a 65-minute window.

    Calls the shared tick rather than `runner-claim.sh heartbeat` directly: the
    tick owns the failure-marker accounting AND the self-fence, and both belong
    on this cadence too. A direct renewal here would be a transcription of one
    of its legs and would silently drift from the other (guard-2676).

    Rate-limited by a stamp file, touched BEFORE the call so a slow or failing
    tick cannot re-fire on every subsequent diary write. Fail-open on every
    path — a diary write must never fail because lease renewal had an opinion.
    """
    import subprocess
    import time

    #  / : THIS SUBPROCESS IS THE PHANTOM-SHARD WRITER, so it
    # refuses under pytest unless a test explicitly opts in. The chain is
    # heartbeat-tick.sh -> team-state-update.sh -> daemon shard write, and the
    # DAEMON resolves its own world path — so no env var set in the test process
    # can redirect it (measured; see the  block in tests/conftest.py,
    # which falsifies both STORAGE_BACKEND=local and an MIND_WORLD tmp pin). A
    # test binding a fake MIND_AGENT such as "alpha-test" therefore materialises
    # a REAL row in the live fleet roster, which liveness-check.sh then certifies
    # as "alive"; the graveyard holds seven alpha-test retirements across two days
    # and the pollution has recurred at least four times.
    #
    # A CHOKEPOINT, not per-test discipline — the same shape as 's
    # daemon-spawn refusal. The two existing defences are both partial by
    # construction: a pre-touched claim-renewal-last stamp only protects tests that
    # remember to write one, and the conftest purge fixture only tombstones the
    # residue AFTER it has already landed in production. This holds for every
    # future test that reaches this emitter, which is the class the goals ask for.
    #
    # ESCAPE HATCH: a test that legitimately exercises the tick sets
    # MIND_DIARY_SHARED_TICK_TEST — but only after staging a relocated
    # PROJECT_ROOT whose heartbeat-tick.sh is a stub recorder, as
    # test_lease_renewal_cadence.py does. Setting it against the real core/scripts
    # re-opens exactly this hole.
    if pytest_suppressed():
        global _SHARED_TICK_PYTEST_NOTICE
        if not _SHARED_TICK_PYTEST_NOTICE:
            _SHARED_TICK_PYTEST_NOTICE = True
            # Announced ONCE per process, not per call: a suite makes thousands of
            # diary writes, and a per-call notice would bury real output. Silence
            # entirely would trade one invisible behaviour for another (the
            # goal-selector suppression makes the same argument).
            print(
                "[execution-diary] shared heartbeat tick SUPPRESSED under pytest "
                "(set MIND_DIARY_SHARED_TICK_TEST=1 with a stubbed "
                "heartbeat-tick.sh to exercise it) — g-115-5310",
                file=sys.stderr,
            )
        return

    stamp = AGENT_DIR / "session" / "claim-renewal-last"
    try:
        if time.time() - stamp.stat().st_mtime < SHARED_HEARTBEAT_INTERVAL_S:
            return
    except FileNotFoundError:
        pass  # never renewed from here — fire now
    stamp.touch()

    script_dir = Path(__file__).resolve().parent
    agent = os.environ.get("MIND_AGENT") or AGENT_DIR.name
    # Explicit env: the 2026-05-14 note above is right that a bash child does not
    # inherit the hook-injected MIND_AGENT, which is why the local touch is done
    # inline. Passing it explicitly is what makes the subprocess viable here, and
    # bash_cmd keeps argv[0] off the bare-"bash" path that reaches the WSL
    # launcher on win32 (guard-580).
    env = dict(os.environ)
    env["MIND_AGENT"] = agent
    # guard-918: NEVER a hardcoded short cap here. The tick shells out to
    # team-state-update.sh, which is an own-cloud world write whose latency
    # regularly exceeds 60s; a fixed cap raises TimeoutExpired and would kill a
    # curl still inside its own window. Derive from the knob the inner curl
    # honors, plus headroom, so the outer cap always exceeds the inner one.
    timeout_s = int(os.environ.get("RT_CURL_TIMEOUT", "150")) + 30
    subprocess.run(
        bash_cmd(str(script_dir / "heartbeat-tick.sh")),
        env=env, capture_output=True, text=True, timeout=timeout_s,
    )


VALID_ENTRY_TYPES = {
    "decision", "failure", "finding", "approach_change",
    "observation", "state_update",
    "phase_start", "phase_end",
    # Scorer Sovereignty Layer B (): a sanctioned deviation from the
    # scorer's top pick, logged by scorer_verdict_gate.py. Distinct type so the
    # Layer C audit can filter overrides via `read --entry-type scorer_override`
    # rather than grepping content (esp. the audited force-override safety valve).
    "scorer_override",
}


def _is_worker_body(sid=None):
    """True when THIS session is a forked worker Body of the agent (g-306).

    Keyed on the same activation signal `_paths.body_state_path` uses: the
    per-session dir `sessions/<sid>/` holds a forked `working-memory.yaml`.
    Only a non-reducer Body ever forks one, so the reducer, an observer session
    (assistant/reader beside the runner) and a no-SID caller all read False.
    DIR-based — composed from AGENT_DIR, never rebuilt from the agent NAME —
    so the `MIND_AGENT_DIR` test seam is honoured, for the reason
    `_paths.retrieval_session_path` gives.
    """
    if sid is None:
        sid = (os.environ.get("MIND_SID") or "").strip()
    if not sid:
        return False
    return (AGENT_DIR / SESSIONS_DIRNAME / sid / "working-memory.yaml").exists()


def _is_observer_session():
    """Return True if MIND_SID is set and differs from running-session-id.

    Parallel to guard-135, guard-340, guard-517 and the 7th witness in
    session-save-id.sh: observer sessions (assistant/reader coexisting with
    the autonomous runner on the same agent) must not write to runner-owned
    diary entries — their phase markers create dangling pairs and their
    writes interleave with the runner's stream (canonical incident:
    2026-05-10 bravo observer phase_start phase-4-execute for g-001-01).

    Fail-open at every degraded condition (MIND_SID empty, file absent,
    file unreadable) to match stop-hook.sh Gate 0 / session-save-id.sh
    witness fallbacks. Bootstrap (no runner yet) is fall-through.

    A forked worker Body is a CO-RUNNER, not an observer (g-353-71). Its SID
    differs from running-session-id by construction — that file names the
    reducer — so the comparison below read every worker as an observer and
    dropped its writes SILENTLY (exit 0, no "ok:" line). Measured 2026-08-29
    on an 8-Body fleet: the agent-wide diary stalled 6h while seven workers
    closed goals through iteration-close.sh, whose `|| true` hid it;
    recovery-gate Condition 2.7 and the watchdog read the same file as
    "diary stale", and stranded-claim-sweep's keep-signal
    (`_diary_has_entry_after`) could never see a worker's claim-time
    breadcrumb. Workers emit findings and breadcrumbs, never phase markers,
    so the dangling-pair hazard that motivated the gate does not apply; a
    Body's entries carry `body_sid` for attribution.
    """
    sid = os.environ.get("MIND_SID", "")
    if not sid:
        return False
    if _is_worker_body(sid):
        return False
    runner_file = AGENT_DIR / "session" / "running-session-id"
    if not runner_file.exists():
        return False
    try:
        runner_sid = runner_file.read_text(encoding="utf-8").strip()
    except OSError:
        return False
    return bool(runner_sid) and runner_sid != sid


def _is_off_runner_session(sid=None):
    """True for a session with a SID that is neither a worker Body nor its box's runner.

    The owner seat is the case that needed it (g-115-16255): an assistant session on
    a box where this agent's loop does not run. Its diary rows strand box-local
    exactly as a worker Body's do (the agent-tree claim fence refuses a push from a
    box without the runner claim, g-306-555), and it writes no Body heartbeat, so both
    claim sweeps read its claims as abandoned. Measured 2026-11-29 (bravo, one fleet box):
    three of the seat's claims were released in one day while it wrote diary rows
    for them; its local diary held 201012 bytes against the store's 32498.

    The runner is excluded by agent-state: a box whose agent is RUNNING pushes its own
    diary. An observer beside a runner never gets here, because its writes are
    dropped before the append (`_is_observer_session`).
    """
    if sid is None:
        sid = (os.environ.get("MIND_SID") or "").strip()
    if not sid or _is_worker_body(sid):
        return False
    try:
        state = (AGENT_DIR / "session" / "agent-state").read_text(encoding="utf-8").strip()
    except OSError:
        state = ""
    return state != "RUNNING"


def now_iso():
    return datetime.now().strftime("%Y-%m-%dT%H:%M:%S")


def read_entries():
    """Read all diary entries."""
    if not DIARY_PATH.exists():
        return []
    entries = []
    # errors="replace": one line cut mid-codepoint (a test fixture or a crash can
    # leave one) must not abort the whole read. The torn bytes decode to U+FFFD, the
    # line then fails json.loads below and is skipped like any other unparseable line.
    # Strict decoding made read, summary and trim all raise on it, so the 8-hour trim
    # in iteration-close.sh never applied (; guard-2441).
    with open(DIARY_PATH, "r", encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                entries.append(json.loads(line))
            except json.JSONDecodeError:
                pass
    return entries


def _carry_worker_diary_line(line: str) -> None:
    """Best-effort delivery of one worker-Body diary line to the store of record.

    A worker Body's local diary write never reaches the agent-wide diary in the
    store (the agent-tree claim fence refuses a non-claim box's push — g-306-555),
    so this mirrors the line to the Body-owned carrier
    `world/body-diaries/<agent>/<sid>.jsonl`, which `_fleet_diary.read_fleet_diaries`
    unions back into the agent's stream for every consumer. FAIL-OPEN BY
    CONTRACT: a carrier problem must never fail the diary write that produced the
    line — the local diary is the durable record, the carrier is a delivery
    accelerator in front of it.

    An off-runner session's rows ride the same carrier (g-115-16255,
    `_is_off_runner_session`): it is the row stranded-claim-sweep and the
    abandoned-claim lane read as the holder's own liveness. Not under pytest unless
    a test opts in with MIND_DIARY_SEAT_CARRY_TEST: a test process inherits the real
    MIND_SID, and the row would land in whatever world its environment resolves,
    the live one included.
    """
    if not _is_worker_body():
        if not _is_off_runner_session():
            return
        if os.environ.get("PYTEST_CURRENT_TEST") and not os.environ.get(
                "MIND_DIARY_SEAT_CARRY_TEST"):
            return
    try:
        import body_diary_carrier as _bdc
        _sid = os.environ.get("MIND_SID", "").strip()
        if not _sid:
            return
        _bdc.append_row(AGENT_DIR.name, _sid, line)
    except Exception:  # noqa: BLE001 — delivery must never fail a diary append
        pass


def cmd_append(args):
    """Add a diary entry from stdin JSON."""
    if _is_observer_session():
        sys.exit(0)
    raw = sys.stdin.read().strip()
    if not raw:
        print("ERROR: No input on stdin", file=sys.stderr)
        sys.exit(1)

    try:
        entry = json.loads(raw)
    except json.JSONDecodeError as e:
        print(f"ERROR: Invalid JSON: {e}", file=sys.stderr)
        sys.exit(1)

    if not isinstance(entry, dict):
        print("ERROR: Entry must be a JSON object", file=sys.stderr)
        sys.exit(1)

    # Validate entry_type — fail-close (). Previously fail-open (WARN + write)
    # let coop_stop slip through in session 54. rb-387 captured the pattern; this flip
    # makes the allow-list authoritative at write time, matching the defence-in-depth
    # verify-learning lint at .claude/skills/verify-learning/SKILL.md Section 308.
    etype = entry.get("entry_type", "")
    if etype not in VALID_ENTRY_TYPES:
        # Missing entry_type fails too (-adjacent, 2026-07-17): an
        # entry keyed "type" instead of "entry_type" previously passed this
        # gate and crashed live-phase-emit.sh on every heartbeat tick until
        # the tail advanced.
        print(f"ERROR: Unknown entry_type '{etype}' — valid types: {', '.join(sorted(VALID_ENTRY_TYPES))}",
              file=sys.stderr)
        sys.exit(1)

    # Auto-add timestamp if missing
    if "timestamp" not in entry:
        entry["timestamp"] = now_iso()

    # A worker Body's entry names its session: seven Bodies share one stream,
    # and a reader pairing an entry with a claim needs the identity at the
    # granularity the claim carries (guard-2474), not just the agent name.
    if _is_worker_body():
        entry.setdefault("body_sid", os.environ.get("MIND_SID", "").strip())

    # Ensure required fields
    if "content" not in entry:
        print("ERROR: Entry must have 'content' field", file=sys.stderr)
        sys.exit(1)

    # Append atomically
    DIARY_PATH.parent.mkdir(parents=True, exist_ok=True)
    _line = json.dumps(entry, ensure_ascii=False, default=str)
    with open(DIARY_PATH, "a", encoding="utf-8") as f:
        f.write(_line + "\n")

    # A worker Body's row would otherwise strand box-local ().
    _carry_worker_diary_line(_line)
    _advance_heartbeat()
    print(f"ok: {entry.get('entry_type', '?')} @ {entry['timestamp']}")


def cmd_read(args):
    """Read recent diary entries."""
    entries = read_entries()

    # Filter by goal
    if args.goal:
        entries = [e for e in entries if e.get("goal_id") == args.goal]

    # Filter by time. Parse first so an invalid --since fails fast instead of
    # silently returning the unfiltered list (violates caller intent — see 
    # audit,  fix). Exit 2 follows the "usage error" convention.
    if args.since:
        try:
            since_dt = datetime.fromisoformat(args.since)
        except ValueError:
            print(
                f"ERROR: Invalid --since timestamp: {args.since}. "
                "Use ISO format (e.g., 2026-04-17T12:00:00).",
                file=sys.stderr,
            )
            sys.exit(2)
        entries = [e for e in entries if _parse_ts(e) and _parse_ts(e) >= since_dt]

    # Apply limit (from the end)
    if args.limit and args.limit > 0:
        entries = entries[-args.limit:]

    if args.json:
        print(json.dumps(entries, ensure_ascii=False, default=str))
    else:
        for entry in entries:
            ts = entry.get("timestamp", "")
            time_part = ts[11:16] if len(ts) >= 16 else ts
            goal = entry.get("goal_id", "")
            etype = entry.get("entry_type", "")
            content = str(entry.get("content", ""))[:200]
            print(f"[{time_part}] {goal} {etype}: {content}")


def cmd_summary(args):
    """Generate compressed summary of recent entries."""
    entries = read_entries()
    if not entries:
        print("no diary entries")
        return

    # Last N entries
    limit = args.limit or 10
    recent = entries[-limit:]

    # Group by goal
    by_goal = {}
    for e in recent:
        gid = e.get("goal_id", "unknown")
        by_goal.setdefault(gid, []).append(e)

    lines = []
    for gid, goal_entries in by_goal.items():
        types = {}
        for e in goal_entries:
            etype = e.get("entry_type", "?")
            types[etype] = types.get(etype, 0) + 1
        type_str = ", ".join(f"{k}:{v}" for k, v in types.items())
        last_content = str(goal_entries[-1].get("content", ""))[:100]
        lines.append(f"{gid}: {len(goal_entries)} entries ({type_str}) — last: {last_content}")

    print(f"Diary: {len(entries)} total, {len(recent)} recent")
    for line in lines:
        print(f"  {line}")


def cmd_trim(args):
    """Remove entries older than N hours."""
    entries = read_entries()
    if not entries:
        print("no entries to trim")
        return

    hours = args.hours or 8
    cutoff = datetime.now() - timedelta(hours=hours)
    kept = []
    removed = 0

    for entry in entries:
        ts = _parse_ts(entry)
        if ts and ts < cutoff:
            removed += 1
        else:
            kept.append(entry)

    if removed == 0:
        print(f"no entries older than {hours}h")
        return

    # Rewrite file with kept entries
    tmp = DIARY_PATH.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        for entry in kept:
            f.write(json.dumps(entry, ensure_ascii=False, default=str) + "\n")
    os.replace(str(tmp), str(DIARY_PATH))

    print(f"trimmed {removed} entries older than {hours}h, {len(kept)} remaining")


# POST_RECOVERY_EDIT_OVERRIDE="User-directed framework fix for hung-autocompact false-positive recovery; implementing before /start delta to prevent immediate repeat."
def _maintain_execute_in_flight(kind, phase):
    """Write/clear the execute-in-flight sentinel based on phase transitions.

    The sentinel marks "agent is mid-Phase-4-execute" for recovery-gate.sh
    Path A and Path C suppressors. Deep code work can run >60 min without a
    phase boundary or diary write (canonical incident: 2026-05-22 delta
    g-115-1017 Phase 4 = 1h 31m), staling all liveness signals. Without the
    sentinel, recovery-gate false-positive-fires on actively-working agents.

    Lifecycle:
      - phase_start phase-4-execute  → write sentinel
      - phase_end   phase-4-execute  → delete sentinel
      - phase_start of any other phase → delete sentinel (defensive)

    Fail-open: any error swallowed. Diary writes must NEVER fail because
    sentinel maintenance had an opinion.
    """
    try:
        sentinel = AGENT_DIR / "session" / "execute-in-flight"
        if kind == "phase_start" and phase == "phase-4-execute":
            sentinel.parent.mkdir(parents=True, exist_ok=True)
            sentinel.write_text(now_iso(), encoding="utf-8")
        elif kind == "phase_end" and phase == "phase-4-execute":
            sentinel.unlink(missing_ok=True)
        elif kind == "phase_start":
            sentinel.unlink(missing_ok=True)
    except Exception:
        pass


# Goal-shaped token, e.g.  / g-xw-20260730T020622-01 / pt-003.
# Used only for malformed-call adoption below — deliberately narrow.
_GOAL_TOKEN_RE = re.compile(r"^(?:g|pt)-[A-Za-z0-9][A-Za-z0-9-]*$")


def _emit_phase_marker(kind, phase, iteration, goal_id, note):
    """Shared implementation for phase-start / phase-end markers."""
    if _is_observer_session():
        sys.exit(0)
    phase = (phase or "").strip()
    if not phase:
        print("ERROR: --phase (or positional name) is required", file=sys.stderr)
        sys.exit(2)
    # Malformed-call adoption (): a phase quoted together with extra
    # tokens ("phase-4-execute ") used to be accepted VERBATIM — the
    # goal id landed in the phase string, goal_id stayed empty, and every
    # goal_id-keyed consumer broke at once: stranded-claim-sweep's
    # _diary_has_entry_after keep-signal found no post-claim entry and released
    # a live mid-execution claim (the completed-without-claim incident), the
    # exact-match _maintain_execute_in_flight below never armed the recovery
    # suppressor, and phase-cost pairing keyed on the padded name. Split the
    # string: first token is the phase; a goal-shaped token becomes goal_id
    # (an explicit --goal always wins); anything else folds into the note.
    tokens = phase.split()
    if len(tokens) > 1:
        phase = tokens[0]
        extras = []
        for tok in tokens[1:]:
            if not goal_id and _GOAL_TOKEN_RE.match(tok):
                goal_id = tok
                print(f"note: adopted goal_id={tok} from space-embedded phase "
                      f"argument (pass --goal {tok} instead)", file=sys.stderr)
            else:
                extras.append(tok)
        if extras:
            note = f"{note} {' '.join(extras)}" if note else " ".join(extras)
    entry = write_phase_marker(kind, phase, iteration, goal_id, note)
    if entry is None:  # the observer gate, re-read inside the writer
        sys.exit(0)
    print(f"ok: {kind} {phase} @ {entry['timestamp']}")


def write_phase_marker(kind, phase, iteration=None, goal_id=None, note=None):
    """Append one phase marker and run its side effects; return the entry written.

    The one writer of a marker row, shared by the CLI above and by
    iteration-open.py, which writes the loop's phase-0-precheck start in its own
    process (item 368) so the row cannot differ from the one this CLI writes.
    Returns None when the observer gate drops the write. Never prints and never
    exits; a failed write raises to the caller.
    """
    if _is_observer_session():
        return None
    entry = {
        "entry_type": kind,
        "phase": phase,
        "timestamp": now_iso(),
        "content": note or f"{kind} {phase}",
    }
    if iteration is not None:
        entry["iteration"] = iteration
    if goal_id:
        entry["goal_id"] = goal_id
    if _is_worker_body():
        entry["body_sid"] = os.environ.get("MIND_SID", "").strip()
    DIARY_PATH.parent.mkdir(parents=True, exist_ok=True)
    _line = json.dumps(entry, ensure_ascii=False, default=str)
    with open(DIARY_PATH, "a", encoding="utf-8") as f:
        f.write(_line + "\n")
    # A worker Body's row would otherwise strand box-local ().
    _carry_worker_diary_line(_line)
    _advance_heartbeat()
    _maintain_execute_in_flight(kind, phase)
    return entry


def cmd_phase_start(args):
    _emit_phase_marker("phase_start", args.phase, args.iter, args.goal, args.note)


def cmd_phase_end(args):
    _emit_phase_marker("phase_end", args.phase, args.iter, args.goal, args.note)


def _parse_ts(entry):
    """Parse timestamp from entry, return datetime or None."""
    ts = entry.get("timestamp", "")
    if not ts:
        return None
    try:
        return datetime.fromisoformat(ts)
    except (ValueError, TypeError):
        return None


def build_parser():
    parser = argparse.ArgumentParser(description="Execution diary — append-only reasoning trail")
    sub = parser.add_subparsers(dest="command", required=True)

    # append
    sub.add_parser("append", help="Add entry from stdin JSON")

    # read
    p_read = sub.add_parser("read", help="Read recent entries")
    p_read.add_argument("--limit", type=int, default=None, help="Max entries to return (from end)")
    p_read.add_argument("--since", type=str, default=None, help="Only entries after this ISO timestamp")
    p_read.add_argument("--goal", type=str, default=None, help="Filter by goal_id")
    p_read.add_argument("--json", action="store_true", help="Output as JSON array")

    # summary
    p_sum = sub.add_parser("summary", help="Compressed summary of recent entries")
    p_sum.add_argument("--limit", type=int, default=10, help="Max entries to summarize")

    # trim
    p_trim = sub.add_parser("trim", help="Remove entries older than N hours")
    p_trim.add_argument("--hours", type=int, default=8, help="Hours threshold (default: 8)")

    # phase-start / phase-end (Tier 0 telemetry)
    for name, helptxt in (
        ("phase-start", "Emit a phase-start marker"),
        ("phase-end", "Emit a phase-end marker"),
    ):
        p = sub.add_parser(name, help=helptxt)
        p.add_argument("phase", type=str, help="Canonical phase name, e.g. phase-0 or phase-0-zombies")
        p.add_argument("--iter", type=int, default=None, help="Iteration id (optional; for pairing across nested phases)")
        p.add_argument("--goal", type=str, default=None, help="Current goal_id (optional)")
        p.add_argument("--note", type=str, default=None, help="Optional short note")

    return parser


DISPATCH = {
    "append": cmd_append,
    "read": cmd_read,
    "summary": cmd_summary,
    "trim": cmd_trim,
    "phase-start": cmd_phase_start,
    "phase-end": cmd_phase_end,
}


def main():
    parser = build_parser()
    args = parser.parse_args()
    DISPATCH[args.command](args)


if __name__ == "__main__":
    main()
