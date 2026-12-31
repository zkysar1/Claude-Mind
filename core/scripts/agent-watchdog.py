#!/usr/bin/env python3
"""agent-watchdog.py — per-agent session observability probes.

WHY THIS EXISTS
---------------
Periodic diagnostic probes that watch one agent's session/ state and log
anomalies that the LLM's own loop can't catch (because the LLM can't poll
between iterations and doesn't see process-level events).

PERIODIC, NOT DAEMON
--------------------
Earlier this script ran as a detached daemon spawned by /start. That model
died on Git Bash for Windows because nohup+disown semantics there don't
reliably keep child processes alive past parent-shell exit. Even on POSIX
the daemon required PID-file lifecycle, kill ceremony, and orphan sweeps —
~250 lines of process management for a diagnostic feature.

The current model invokes this script once per iteration from
iteration-close.sh's productivity-check phase. Probe state persists across
calls via <agent>/session/watchdog-prev-state.json (atomic .tmp+replace).
No detachment, no PID file, no platform branches — pure file I/O works
identically on Windows/macOS/Linux. The trade-off: detection latency
matches iteration cadence (typically sub-minute to several minutes) instead
of the previous 5s daemon poll. Acceptable because the events being
detected (state corruption, dead background jobs, stop-hook thrash) persist
for minutes-to-hours once they fire — historical incidents (2026-04-25
alpha, 2026-05-11 bravo) stayed broken for hours.

PROBE REGISTRY
--------------
Probes are pluggable. Add a new probe by:
  1. Subclassing Probe with .name, .check(), .to_dict(), .from_dict(state).
  2. Appending it to build_probes() in this file.
  3. Adding a verify-learning Section MON check.

Active probes:
  - RunningSidProbe — running-session-id state transitions (2026-04-25 +
    2026-05-11 + 2026-05-12 incident class).
  - HeartbeatProbe — runner-heartbeat staleness during RUNNING state.
  - StalledProbe — fresh-heartbeat + stale-execution-diary wedge (loop alive
    but not progressing; the false-OK HeartbeatProbe structurally misses,
    g-328-24 / root-cause-#5 of the 2026-07-04 fleet-wedge g-328-19).
  - BackgroundJobProbe — dead-PID / max-duration in background-jobs.yaml.
  - StopHookBlockProbe — stop-hook BLOCK thrash without heartbeat
    advancement (cross-binding stomp, rb-739).
  - DaemonHealthProbe — proactive daemon-death detection + race-safe respawn
    on the tick cadence (g-240-97); guard-597 confirmation re-probe before
    declaring death so a slow-but-alive daemon is never spuriously respawned.
  - FreshnessProbe — pointer-doc freshness: deterministic content-hash
    auto-bump of stale-but-unchanged pointers; deduped Investigate goal on
    canonical drift. Replaces the clock-based recurring re-verify goal
    (logic in pointer_freshness.py).
  - GitDriftProbe — per-box ahead/behind vs origin/main, LIVE-Body carrier-ref
    unconsumed depth, and host disk used% (g-115-6128). Throttled fetch; files
    ONE box-scoped Investigate goal and retires it when the drift clears.
  - ReleaseTrainProbe — frontier-only: the newest v* tag is >= release_train.
    stale_hours old with framework commits past it on origin/main (g-115-11017).
    Files ONE fleet-wide Investigate goal per stalled tag and retires it when a
    newer tag lands; release-train-check.sh is the read-only re-measure.
  - EvolutionCollisionProbe — hourly census of the merge-registered evolution
    streams for revision_id families (rows sharing an id, distinct content)
    with no rescue twin, which the next cross-box merge collapses to one row
    (g-115-8256). Files ONE fleet-wide Investigate goal; reducer-only;
    evolution_collision_census.py is the read-only re-measure.

LOG FORMATS
-----------
Event log (core/logs/watchdog-<agent>.jsonl):
  {
    "ts": "2026-05-12T03:45:12",
    "agent": "bravo",
    "probe": "running-sid",
    "event": "deleted" | "modified" | "stale_during_running" | ...,
    "severity": "critical" | "info",
    "payload": { ...probe-specific fields... },
    "processes": "..."   # optional, only when probe asks for it
  }

Stderr: one short line per event, prefixed with "!!" for critical. When
invoked from iteration-close.sh, stderr is appended to
core/logs/iteration-close-stderr.log.

State file (<agent>/session/watchdog-prev-state.json):
  {
    "running-sid":      { "exists": bool, "mtime": float, "sid": str },
    "heartbeat":        { "last_state": "fresh|stale|missing|unknown" },
    "background-job":   { "reported": [[job_id, event_type], ...] },
    "stop-hook-block":  { "last_pos": int, "consecutive_blocks": int, ... },
    "daemon-health":    { "prev_reachable": bool|null, "consecutive_unreachable": int }
  }
First tick (file missing or corrupt) → each probe captures current state
as baseline; no events emitted. Subsequent ticks compare and emit.

USAGE
-----
Canonical: invoked once per iteration from iteration-close.sh productivity-
check. MIND_AGENT inherited from the iteration context.

Ad-hoc inspection (human or test):
  bash core/scripts/agent-watchdog.sh         # one tick, exit
  bash core/scripts/agent-watchdog.sh --once  # snapshot all probes, no diff

MIND_AGENT is REQUIRED in env. Refuses to run without it.

DESIGN NOTES
------------
- Pure file-stat polling. No inotify / ReadDirectoryChangesW dependency.
- Fail-open: any exception in a probe is caught and logged to stderr;
  other probes still run, state still saved.
- Process capture (psutil) is shared across probes via WatchdogContext —
  one process_iter() per tick, cached, only fetched when a probe asks
  (RunningSidProbe / StopHookBlockProbe critical events).
- Cross-platform: no os.fork, no nohup, no PID file. Just JSON state
  files and atomic renames.
"""

import argparse
import http.client
import json
import math
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

try:
    import psutil  # cross-platform process introspection — Windows/macOS/Linux
    _PSUTIL_AVAILABLE = True
except ImportError:
    _PSUTIL_AVAILABLE = False


# ─────────────────────────────────────────────────────────────────────────────
# Shared utilities
# ─────────────────────────────────────────────────────────────────────────────

def project_root() -> Path:
    """Resolve PROJECT_ROOT from the script location (../../ from this file)."""
    return Path(__file__).resolve().parent.parent.parent


# Import the canonical agent_dir() helper. Late import (after project_root)
# avoids load-order issues with _paths.py which uses Path.cwd-relative lookup
# in some startup paths. The helper centralizes AGENTS_PARENT_DIR resolution
# per CLAUDE.md "Agent-dir Resolution" — direct `root / "agents" / name` is
# a sync-drift landmine (fresh-eyes-code F2, 2026-05-19).
sys.path.insert(0, str(Path(__file__).resolve().parent))
from _paths import agent_dir as _paths_agent_dir  # noqa: E402
from _rt import _api_token as _rt_api_token  # noqa: E402
from _yaml_load import safe_load as _safe_load  # noqa: E402

# : never hardcode the escalation aspiration —  is the UPSTREAM
# deployment's queue and does not exist elsewhere, so a literal files nothing.
try:
    from _paths import AGENT_DIR, CORE_ROOT, WORLD_DIR  # noqa: E402
    from _escalation_target import resolve as _resolve_asp, source_flag as _asp_source
    ESCALATION_ASP, _ESCALATION_ASP_VIA = _resolve_asp(CORE_ROOT, WORLD_DIR, AGENT_DIR)
    ESCALATION_SOURCE = _asp_source(ESCALATION_ASP, WORLD_DIR, AGENT_DIR)
except Exception:
    ESCALATION_ASP, _ESCALATION_ASP_VIA, ESCALATION_SOURCE = (
        "asp-115", "fallback:import-failed", "world")


def _box_id() -> str:
    """Stable per-BOX identity, for probes whose dedup key must be box-scoped.

    Delegates to the fleet SSOT (`_session_telemetry._machine_id`: MACHINE_ID
    env, else hostname, else "unknown") rather than re-deriving it, so a box
    that renames itself in one place renames everywhere. `reducer_self_fence`
    already carries a second variant of this resolution; do not add a third.

    TOTAL BY CONTRACT — it must never raise. Both callers invoke it OUTSIDE
    their fail-open try blocks (`_file_*_goal` computes the signal before the
    try, and `_close_*_goal` does the same), so a raise here would propagate
    out of the probe and kill the whole tick.

    The "unknown" floor deliberately re-creates the pre-g-115-6369 collision
    for boxes that cannot resolve an identity at all: two such boxes share a
    key and suppress each other. That is the FAIL-SAFE direction — it degrades
    to exactly the old behaviour rather than to something worse — but it is a
    floor, not a design goal. A box reaching it has a real configuration gap
    (no MACHINE_ID and no resolvable hostname) worth fixing at the source.
    """
    try:
        from _session_telemetry import _machine_id
        return _machine_id()
    except Exception:
        return "unknown"


def _lane_pin_box_local_surface(agent_name: str, world_dir) -> Optional[str]:
    """The `work_surface` stamp for a goal this filer addresses to ONE box.

    g-115-10627. A box-local goal that names an intended_agent is work only
    that agent's box can do. When that agent is lane-PINNED, the claim gate
    (gates/lane_pin.py) reads the goal's title+category against the pin's
    columns; an UNSTAMPED goal in a framework category trips the out-of-lane
    column and the claim REFUSES — the one agent whose box can perform the
    repair cannot claim the goal that only its box can close (measured:
    g-115-10505, g-115-12285: 12 days unclaimed at HIGH, eventually only via
    an audited override of a user-directed pin).

    The gate's remedy (g-115-10225) is a declared `work_surface` tag joined
    EXACTLY against the vocabulary the pin's in-lane column already carries.
    This helper draws the tag from that same vocabulary rather than inventing
    one — it parses the live registry with the gate's own parser
    (lane_pin.parse_pins, the SSOT the claim-time join uses) and returns an
    in-lane phrase of the intended agent's pin that names a box-local
    surface (a MULTI-WORD item containing the word `box`, the framework's
    own term for a machine — the tag must be an item the gate's exact-join
    can actually land; see the candidate filter below). The live pin
    carries TWO such items (measured 2026-10-22:
    "bridge/box-local fixes only" AND "wsl/oom box infra"); the filers here
    file BOX-LOCAL goals ("the remedy must run on this box"), so a phrase
    containing `box-local` wins, and within a tier the shortest phrase — the
    most specific declared item, and a stable pick if the registry later
    carries several. No pin, no readable registry, or no such phrase -> None
    and the goal files UNSTAMPED, byte-identical to pre-g-115-10627:
    g-115-10225 deliberately makes an unstamped goal behave exactly as today,
    which is what keeps the widening delta measurable (guard-2201).

    A stamp drawn from the IN-lane column can never refuse a claim: it adds
    in-lane evidence at best, or lands both columns (ambiguous -> allow).
    It cannot turn a legal claim into an illegal one, so it is safe to apply
    unconditionally to box-local filings.
    """
    try:
        from gates import lane_pin as lp
        reg_path = Path(world_dir) / lp.REGISTRY_RELPATH
        text = reg_path.read_text(encoding="utf-8", errors="replace")
        pins = lp.parse_pins(text)
        for pin in pins:
            if str(pin.get("agent") or "").lower() != str(agent_name or "").lower():
                continue
            # Multi-word items only. A declared tag joins the gate EXACTLY
            # against the column's phrases and tokens, and a one-word item
            # can only ever be a TOKEN — one the parser may have dropped
            # (too short, a roster name, or _GENERIC). A stamp that would
            # join to nothing reads as a fix that isn't one, so the helper
            # never emits it; a multi-word phrase is always a phrase the
            # join lands.
            cands = [ph for ph in (pin.get("in_phrases") or ())
                     if "box" in ph and len(ph.split()) > 1]
            if not cands:
                return None
            local = [ph for ph in cands if "box-local" in ph]
            pool = local or cands
            return sorted(pool, key=len)[0]
        return None
    except Exception:  # noqa: BLE001 — a stamp must never kill the filing
        return None


def read_text_safe(p: Path) -> Optional[str]:
    """Read a file as text. Returns None if missing or unreadable."""
    try:
        return p.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return None


def tail_lines(p: Path, n: int) -> list[str]:
    """Return last n lines of a file as stripped strings, or [] if unreadable."""
    if not p.exists():
        return []
    try:
        with open(p, "r", encoding="utf-8", errors="replace") as f:
            return [line.rstrip("\n") for line in f.readlines()[-n:]]
    except OSError:
        return []


def tail_jsonl(p: Path, n: int) -> list[dict]:
    """Return last n parsed JSON objects from a JSONL file."""
    out = []
    for line in tail_lines(p, n):
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return out


_PROCESS_KEYWORDS = ("bash", "python", "claude", "git", "cmd", "powershell", "sh")


def capture_processes(max_records: int = 40) -> str:
    """Cross-platform process snapshot via psutil. Returns a short text capture
    filtered to forensically-relevant processes (bash, python, claude, git).

    Two-pass strategy:
      1. process_iter(['pid', 'ppid', 'name']) — cheap on Linux/macOS (<1s),
         can be slow on Windows under AV/OneDrive scanning (10-15s observed
         before Defender exclusions; sub-second after).
      2. proc.cmdline() only on the filtered subset — fast even on Windows
         because we're hitting <100 handles instead of 400+.

    Why psutil and not shell tools:
      - tasklist /FO CSV: 20s+ timeout on the Win10 dev machine before
        Defender exclusions (suspected AV scanning of the spawned process).
      - wmic: deprecated on Win11, not always installed.
      - ps -ef: POSIX-only.
      - psutil: pure Python, works on Windows 10/11, macOS, Linux; no
        deprecation horizon. Slowness on Windows is OS-level AV tax, not
        psutil's fault.

    Fail-open: returns a stub string on any error so the watchdog keeps running.
    """
    if not _PSUTIL_AVAILABLE:
        return "(psutil not installed — `pip install psutil` to enable process capture)"
    try:
        matches = []
        for proc in psutil.process_iter(["pid", "ppid", "name"]):
            info = proc.info
            name = (info.get("name") or "").lower()
            if not name:
                continue
            if any(k in name for k in _PROCESS_KEYWORDS):
                matches.append(proc)
                if len(matches) >= max_records:
                    break
        lines = []
        for proc in matches:
            try:
                cmdline = " ".join(proc.cmdline()) if proc.is_running() else ""
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                cmdline = "<no-access>"
            info = proc.info
            cmdline = cmdline.replace("\n", " ").replace("\r", " ")[:200]
            lines.append(
                f"pid={info['pid']} ppid={info['ppid']} {info['name']}: {cmdline}"
            )
        return "\n".join(lines) or "(no matching processes)"
    except Exception as e:
        return f"capture failed: {type(e).__name__}: {e}"


# ─────────────────────────────────────────────────────────────────────────────
# Context shared across probes
# ─────────────────────────────────────────────────────────────────────────────

@dataclass
class WatchdogContext:
    """State shared by all probes in one watchdog process. Lives for the life
    of the watchdog. Probes mutate their own attributes on `self`; cross-probe
    state goes here.

    Process capture caching: any probe that wants a process snapshot calls
    ctx.get_processes() — first call in a cycle pays the enumeration cost,
    subsequent calls in the same cycle reuse the cache. The cache resets at
    the top of each polling cycle via ctx.new_cycle().
    """
    agent_name: str
    agent_dir: Path
    project_root_path: Path
    cycle: int = 0
    # "reducer" (the Body holding running-session-id) or "worker". Decides which
    # probes build_probes() registers — a worker's state shape makes five of them
    # structurally unable to fire (). Defaults to reducer so every
    # existing caller and test keeps its current behaviour unchanged.
    body_role: str = "reducer"
    _process_cache: Optional[str] = field(default=None, repr=False)

    def new_cycle(self) -> None:
        self.cycle += 1
        self._process_cache = None

    def get_processes(self) -> str:
        """Lazy + cached process snapshot for the current cycle. Probes that
        need forensic context call this; probes that don't, don't pay the cost."""
        if self._process_cache is None:
            self._process_cache = capture_processes()
        return self._process_cache


# ─────────────────────────────────────────────────────────────────────────────
# Event + Probe base
# ─────────────────────────────────────────────────────────────────────────────

@dataclass
class Event:
    probe: str
    event: str
    severity: str  # "critical" or "info"
    payload: dict
    include_processes: bool = False  # probe asks watchdog to attach a snapshot
    summary: str = ""  # one-line stderr summary


def _retirement_writes(note: str) -> tuple:
    """The (field, value) writes that retire a probe's goal as `skipped`, in order.

    The note goes first, so a failed write leaves an OPEN goal carrying a true
    sentence. `skip_kind` goes before the status (goal-schemas.md "Skip Kind
    Field"): precheck-eval.py cycles counts a skipped goal with no kind as failure
    evidence, and a probe that retires its goal attempted nothing (g-378-18609).
    Every caller stops at the first failed write, so a status is never written
    without the kind.
    """
    return (("outcome_note", note), ("skip_kind", "cleared"), ("status", "skipped"))


class Probe:
    """Base class for watchdog probes.

    Contract:
      - .name: short identifier (kebab-case). Appears in event log.
      - .initialize(): one-time setup (e.g., capture initial file state). Called
                       once before the first .check(). Exceptions are fatal in
                       loop mode; in tick mode they're caught.
      - .check(): runs once per cycle. Returns a list of Events (empty on no
                  change). Exceptions are caught and logged to stderr.
      - .to_dict() / .from_dict(d): serialize probe state for tick-mode
                                    persistence across separate invocations.
                                    Default: no state to persist. Override per
                                    probe that has cross-cycle state (prev_state,
                                    counters, dedup sets, etc.).

    Probes own their own state. Cross-probe state lives in WatchdogContext.
    """
    name: str = "unnamed"

    def __init__(self, ctx: WatchdogContext) -> None:
        self.ctx = ctx

    def initialize(self) -> None:
        return None

    def check(self) -> list[Event]:
        raise NotImplementedError

    def to_dict(self) -> dict:
        """Serialize persistent state for tick mode. Default: empty (no state)."""
        return {}

    def from_dict(self, state: dict) -> None:
        """Restore persistent state from a saved dict. Default: no-op."""
        return None


# ─────────────────────────────────────────────────────────────────────────────
# RunningSidProbe — the first registered probe (formerly running-sid-watcher)
# ─────────────────────────────────────────────────────────────────────────────

def snapshot_running_sid(p: Path) -> dict:
    """Capture current state of a running-session-id file. Never raises."""
    try:
        if not p.exists():
            return {"exists": False, "mtime": None, "sid": None}
        st = p.stat()
        sid = p.read_text(encoding="utf-8", errors="replace").strip()
        return {"exists": True, "mtime": st.st_mtime, "sid": sid}
    except OSError as e:
        return {"exists": False, "mtime": None, "sid": None, "error": str(e)}


def classify_sid_transition(old: dict, new: dict) -> Optional[str]:
    """Identify the running-session-id transition. None if no change."""
    if old["exists"] and not new["exists"]:
        return "deleted"
    if not old["exists"] and new["exists"]:
        return "created"
    if old["exists"] and new["exists"]:
        old_mtime = old["mtime"] or 0
        new_mtime = new["mtime"] or 0
        if abs(new_mtime - old_mtime) > 0.001:
            return "modified"
        if (old.get("sid") or "") != (new.get("sid") or ""):
            return "content_changed_no_mtime"
    return None


class RunningSidProbe(Probe):
    """Watches <agent>/session/running-session-id for unexplained transitions.

    The canonical bug-class trigger: deletion while agent-state=RUNNING. The
    recovery-gate's Path B has fired on this twice (2026-04-25 alpha,
    2026-05-11 bravo); both times the original deleter remained unidentified
    because no watcher was running at the moment. This probe is the active
    instrumentation that catches it on the next occurrence.

    All non-deletion events are logged as "info" severity (created at /start,
    modified at session-save-id during compact, deleted at /stop graceful-stop).
    """
    name = "running-sid"

    def __init__(self, ctx: WatchdogContext) -> None:
        super().__init__(ctx)
        self.sid_path = ctx.agent_dir / "session" / "running-session-id"
        self.prev_state: dict = {"exists": False, "mtime": None, "sid": None}

    def initialize(self) -> None:
        self.prev_state = snapshot_running_sid(self.sid_path)

    def check(self) -> list[Event]:
        new = snapshot_running_sid(self.sid_path)
        transition = classify_sid_transition(self.prev_state, new)
        if transition is None:
            return []

        severity = self._classify_severity(transition)
        agent_state = read_text_safe(self.ctx.agent_dir / "session" / "agent-state")

        payload = {
            "prev": {"sid": self.prev_state.get("sid"), "mtime": self.prev_state.get("mtime")},
            "new": {"sid": new.get("sid"), "mtime": new.get("mtime")},
            "correlated": self._correlated_context(agent_state),
        }
        prev_sid = (self.prev_state.get("sid") or "")[:8] or "-"
        new_sid = (new.get("sid") or "")[:8] or "-"
        summary = (
            f"{self.name}: {transition} "
            f"(prev={prev_sid} new={new_sid} state={agent_state})"
        )

        event = Event(
            probe=self.name,
            event=transition,
            severity=severity,
            payload=payload,
            include_processes=True,
            summary=summary,
        )
        self.prev_state = new
        return [event]

    def _classify_severity(self, transition: str) -> str:
        """Deletion while RUNNING is the canonical bug. Everything else is
        normal lifecycle."""
        if transition != "deleted":
            return "info"
        state = read_text_safe(self.ctx.agent_dir / "session" / "agent-state") or ""
        return "critical" if state.strip() == "RUNNING" else "info"

    def _correlated_context(self, agent_state: Optional[str]) -> dict:
        """Snapshot related state at the moment of an event."""
        session_dir = self.ctx.agent_dir / "session"
        root = self.ctx.project_root_path
        return {
            "agent_state": agent_state,
            "latest_sid": read_text_safe(session_dir / "latest-session-id"),
            # 2026-05-12 hardening Tier 3a: include framework-owned uniqueness
            # token. SID-collision shows up as "same SID, different
            # runner_token" between consecutive RunningSidProbe events.
            "runner_token": read_text_safe(session_dir / "runner-token"),
            "stop_requested_exists": (session_dir / "stop-requested").exists(),
            "stop_loop_exists": (session_dir / "stop-loop").exists(),
            "compact_pending_exists": (session_dir / "compact-pending").exists(),
            # 2026-05-19 (plan v1 step 0.15): stop-hook log relocated to core/logs/.
            # Read new path if present; legacy path otherwise so transition
            # period still surfaces tail for diagnosis.
            "stop_hook_tail": tail_lines(
                root / "core" / "logs" / "stop-hook.log"
                if (root / "core" / "logs" / "stop-hook.log").exists()
                else root / ".stop-hook-log",
                5,
            ),
            "recent_recovery_log": tail_jsonl(session_dir / "recovery-log.jsonl", 2),
        }

    def to_dict(self) -> dict:
        return dict(self.prev_state)

    def from_dict(self, state: dict) -> None:
        if state:
            self.prev_state = {
                "exists": bool(state.get("exists", False)),
                "mtime": state.get("mtime"),
                "sid": state.get("sid"),
            }


# ─────────────────────────────────────────────────────────────────────────────
# HeartbeatProbe — runner liveness watcher
# ─────────────────────────────────────────────────────────────────────────────

def _heartbeat_stale_threshold_seconds() -> float:
    """Read runner_heartbeat.stale_minutes from aspirations.yaml. Returns the
    threshold in seconds. Falls back to 30 minutes when the config is missing
    or malformed — same fallback shape as heartbeat-stale.sh's error stderr."""
    try:
        cfg_path = Path(__file__).resolve().parent.parent / "config" / "aspirations.yaml"
        with open(cfg_path, "r", encoding="utf-8") as f:
            cfg = _safe_load(f) or {}
        m = ((cfg.get("runner_heartbeat") or {}).get("stale_minutes"))
        if isinstance(m, (int, float)) and m > 0:
            return float(m) * 60.0
    except Exception:
        pass
    return 30.0 * 60.0


class HeartbeatProbe(Probe):
    """Watches <agent>/session/runner-heartbeat mtime. Emits an event when the
    heartbeat ages past the staleness threshold while agent-state=RUNNING. A
    stale heartbeat under RUNNING means the loop is wedged or the runner died;
    recovery-gate.sh / heartbeat-stale.sh check the same threshold from the
    SessionStart hook side, but this probe catches it during an active session
    when no SessionStart event has fired.

    Transitions:
      - stale_during_running (critical): mtime crossed threshold while
        agent-state=RUNNING. Caller may use this to escalate / notify.
      - heartbeat_recovered (info): mtime returned to fresh after a prior
        stale event — runner came back to life (e.g., a long goal finished).
      - heartbeat_missing (info): file does not exist. Logged once per probe
        lifetime; common during /stop transitions or right at /start before
        the first iteration ticks.

    Dedup is by state. Once stale_during_running fires, the probe waits for
    a fresh observation before it will fire stale again (treats stale→fresh
    as a recovery transition that resets the dedup gate).
    """

    name = "heartbeat"

    def __init__(self, ctx: WatchdogContext) -> None:
        super().__init__(ctx)
        self.hb_path = ctx.agent_dir / "session" / "runner-heartbeat"
        self.state_path = ctx.agent_dir / "session" / "agent-state"
        self.threshold_seconds = _heartbeat_stale_threshold_seconds()
        self.last_state: str = "unknown"   # one of: fresh, stale, missing, unknown

    def check(self) -> list[Event]:
        agent_state = read_text_safe(self.state_path) or ""
        agent_state = agent_state.strip()
        events: list[Event] = []

        if not self.hb_path.exists():
            if self.last_state != "missing":
                self.last_state = "missing"
                events.append(self._build_event(
                    "heartbeat_missing",
                    severity="info",
                    payload={"agent_state": agent_state, "path": str(self.hb_path)},
                ))
            return events

        try:
            mtime = self.hb_path.stat().st_mtime
        except OSError:
            return events

        age_seconds = time.time() - mtime
        is_stale = age_seconds > self.threshold_seconds

        if is_stale:
            if agent_state == "RUNNING" and self.last_state != "stale":
                self.last_state = "stale"
                events.append(self._build_event(
                    "stale_during_running",
                    severity="critical",
                    payload={
                        "agent_state": agent_state,
                        "age_seconds": round(age_seconds, 1),
                        "threshold_seconds": self.threshold_seconds,
                        "heartbeat_mtime": datetime.fromtimestamp(mtime).isoformat(timespec="seconds"),
                    },
                ))
            elif agent_state != "RUNNING":
                # Stale heartbeat while IDLE is expected — the runner stopped.
                # Track state without emitting noise.
                self.last_state = "stale"
        else:
            if self.last_state == "stale":
                events.append(self._build_event(
                    "heartbeat_recovered",
                    severity="info",
                    payload={
                        "agent_state": agent_state,
                        "age_seconds": round(age_seconds, 1),
                        "heartbeat_mtime": datetime.fromtimestamp(mtime).isoformat(timespec="seconds"),
                    },
                ))
            self.last_state = "fresh"

        return events

    def _build_event(self, event_type: str, severity: str, payload: dict) -> Event:
        summary = (
            f"{self.name}: {event_type} "
            f"(state={payload.get('agent_state','?')} "
            f"age={payload.get('age_seconds','-')}s "
            f"threshold={int(self.threshold_seconds)}s)"
        )
        return Event(
            probe=self.name,
            event=event_type,
            severity=severity,
            payload=payload,
            include_processes=(severity == "critical"),
            summary=summary,
        )

    def to_dict(self) -> dict:
        return {"last_state": self.last_state}

    def from_dict(self, state: dict) -> None:
        if state and "last_state" in state:
            self.last_state = str(state["last_state"])


# ─────────────────────────────────────────────────────────────────────────────
# ClaimHeartbeatProbe — the reader for claim-heartbeat-failure ()
# ─────────────────────────────────────────────────────────────────────────────

def _claim_stale_window_seconds() -> float:
    """The claim's ownership-stale window, in seconds.

    Deliberately the SAME source heartbeat-tick.sh uses for its own banner
    (`OWNERSHIP_STALE_SECONDS`, default 3900), so writer and reader agree about
    when an outage has entered the window in which a peer may legally seize the
    claim.

    NOT an identity, and an earlier draft of this docstring wrongly claimed the
    two "can never disagree". They agree for unset and for any positive integer,
    which is every real case. They diverge on values bash accepts and this guard
    rejects — `0`, negatives, and floats: `${OWNERSHIP_STALE_SECONDS:-3900}` keeps
    a literal `0` while `isdigit() and >0` falls back to 3900 here (and bash `$((
    ))` would itself fail on a float). Rejecting those is the right call for a
    reader, since a 0-second window would make every marker instantly critical —
    but say so rather than asserting an identity that does not hold.
    """
    raw = (os.environ.get("OWNERSHIP_STALE_SECONDS") or "").strip()
    if raw.isdigit() and int(raw) > 0:
        return float(raw)
    return 3900.0


def parse_claim_heartbeat_marker(text: Optional[str]) -> Optional[dict]:
    """Parse heartbeat-tick.sh's `key=value` marker. None when absent or unusable.

    Mirrors reducer_self_fence.read_failure_elapsed's tolerance deliberately: a
    corrupt or half-written marker must never be read as a LONG outage, so a
    non-numeric first_failed_at yields None rather than a guess.
    """
    if not text:
        return None
    fields: dict = {}
    for line in text.splitlines():
        if "=" not in line:
            continue
        k, v = line.split("=", 1)
        fields[k.strip()] = v.strip()
    first = fields.get("first_failed_at", "")
    if not first.isdigit():
        return None
    count = fields.get("count", "")
    return {
        "first_failed_at": int(first),
        "count": int(count) if count.isdigit() else 0,
        "last_rc": fields.get("last_rc", ""),
        "last_error": fields.get("last_error", ""),
    }


class ClaimHeartbeatProbe(Probe):
    """Surfaces <agent>/session/claim-heartbeat-failure, which had NO reader.

    heartbeat-tick.sh (g-306-221) writes this marker when the DDB runner-claim
    heartbeat leg fails, and escalates to a loud stderr banner past half the
    ownership-stale window. But guard-772: stderr is invisible when the tick runs
    inside a backgrounded Bash call, which is the normal case — so on the box
    where it matters most (an unattended reducer) the durable marker was the only
    surviving evidence, and nothing looked at it.

    THIS PROBE MUST NEVER DELETE THE MARKER, and that is the load-bearing
    constraint rather than a style note. reducer_self_fence.read_failure_elapsed
    treats an ABSENT marker as "the last renewal SUCCEEDED" and returns 0, so a
    CONSUMING reader would reset first_failed_at at every read, elapsed could
    never accumulate, and the sustained-renewal-gap stepdown could NEVER fire —
    the gate that stops a box acting as reducer after it has lost the claim (the
    2026-08-05 dual-reducer incident this marker family exists to catch). This is
    also why /prime is the wrong host: its recovery-notice precedent is `cat + rm`.
    guard-2760 states the general form — the marker already has a consumer whose
    remedy is DESTRUCTIVE (step the reducer down); this one is deliberately
    REVERSIBLE, it reports and does not act.

    Three transitions per episode:
      - claim_heartbeat_failing (info): marker present, outage under way.
      - claim_heartbeat_stepdown_window (critical): elapsed reached half the
        ownership-stale window, so a peer may soon legally take the claim while
        this box keeps running. Same threshold expression as the writer's banner.
      - claim_heartbeat_recovered (info): marker gone after a prior failure.

    The MIDDLE transition is the point: a lone appear-time event on a 30-minute
    outage leaves the reader with a notice from half an hour ago and silence since.

    Worker-inert BY CONSTRUCTION: "claim-heartbeat" is absent from
    WORKER_SAFE_PROBES, so build_probes filters it out on a worker Body — where
    heartbeat-tick refuses on IDLE before ever reaching the DDB leg and the marker
    is sync_tier machine_local. Four probes are already worker-inert and a fifth
    should not arrive unannounced.
    """

    name = "claim-heartbeat"

    def __init__(self, ctx: WatchdogContext) -> None:
        super().__init__(ctx)
        self.marker_path = ctx.agent_dir / "session" / "claim-heartbeat-failure"
        self.stale_window_seconds = _claim_stale_window_seconds()
        # absent | failing | stepdown_window. Persisted via to_dict/from_dict:
        # --tick is a FRESH PROCESS each iteration, so "emit once per transition"
        # lives entirely in serialization. An in-process-only dedup would test
        # green and still spam every iteration in production.
        self.last_state: str = "absent"
        # Dedup for the unreadable-marker warning, kept SEPARATE from last_state
        # on purpose: an unreadable read must not overwrite our memory of whether
        # an outage was under way, or unreadable->absent would emit a recovery we
        # never observed (and absent->unreadable->absent would invent one).
        self.last_unreadable: bool = False

    def check(self) -> list[Event]:
        events: list[Event] = []
        # read_text_safe never unlinks. Do not "simplify" this to a consuming
        # read — see the class docstring.
        parsed = parse_claim_heartbeat_marker(read_text_safe(self.marker_path))

        if parsed is None and self.marker_path.exists():
            # PRESENT but unreadable or unparseable. read_text_safe collapses
            # "missing" and "unreadable" into the same None, and reducer_self_fence
            # deliberately reads both as "renewal succeeded" — correct THERE, because
            # its remedy is destructive (stepdown) and must not fire on ambiguity.
            # This probe only REPORTS, so the fail-safe direction INVERTS: silence on
            # ambiguity is the exact failure mode the probe exists to end. Surface it.
            # exists() is sound here specifically because this marker is sync_tier
            # machine_local (session-manifest.yaml) — guard-980's "never stat the
            # own-cloud mirror" does not apply, so do not "fix" this to a backend read.
            if not self.last_unreadable:
                events.append(Event(
                    probe=self.name,
                    event="claim_heartbeat_unreadable",
                    # "info", not "warn"/"warning": the declared vocabulary is
                    # exactly {"critical", "info"} (Event, ~L287) and the renderer
                    # treats every non-"critical" value identically. Informational
                    # is also the honest level — this says "I cannot tell", not
                    # "an outage is confirmed".
                    severity="info",
                    payload={"path": str(self.marker_path)},
                    summary=(
                        f"{self.name}: claim-heartbeat marker is PRESENT but "
                        f"unreadable/unparseable — a renewal outage may be in "
                        f"progress and invisible; check permissions and the file"
                    ),
                ))
            self.last_unreadable = True
            return events            # last_state deliberately UNCHANGED
        self.last_unreadable = False

        if parsed is None:
            if self.last_state != "absent":
                events.append(Event(
                    probe=self.name,
                    event="claim_heartbeat_recovered",
                    severity="info",
                    payload={"path": str(self.marker_path)},
                    summary=f"{self.name}: claim heartbeat recovered — marker cleared",
                ))
            self.last_state = "absent"
            return events

        elapsed = max(0, int(time.time()) - parsed["first_failed_at"])
        phase = ("stepdown_window" if elapsed >= self.stale_window_seconds / 2.0
                 else "failing")

        if phase != self.last_state:
            payload = {
                "elapsed_seconds": elapsed,
                "count": parsed["count"],
                "last_rc": parsed["last_rc"],
                "last_error": parsed["last_error"],
                "stale_window_seconds": int(self.stale_window_seconds),
                "path": str(self.marker_path),
            }
            if phase == "stepdown_window":
                events.append(Event(
                    probe=self.name,
                    event="claim_heartbeat_stepdown_window",
                    severity="critical",
                    payload=payload,
                    include_processes=True,
                    summary=(
                        f"{self.name}: CLAIM HEARTBEAT FAILING {elapsed}s "
                        f"({parsed['count']} consecutive) — at "
                        f"{int(self.stale_window_seconds)}s a peer /start will see a "
                        f"STALE claim and come up as a SECOND REDUCER while this one "
                        f"keeps running"
                    ),
                ))
            else:
                events.append(Event(
                    probe=self.name,
                    event="claim_heartbeat_failing",
                    severity="info",
                    payload=payload,
                    summary=(
                        f"{self.name}: DDB claim heartbeat failing {elapsed}s "
                        f"({parsed['count']} consecutive, rc={parsed['last_rc']}) — "
                        f"claim ages out at {int(self.stale_window_seconds)}s"
                    ),
                ))
        self.last_state = phase
        return events

    def to_dict(self) -> dict:
        # BOTH fields must persist. --tick is a fresh PROCESS per iteration, so
        # every "emit once" this probe promises lives entirely here; a field kept
        # only in memory dedups perfectly in-process and spams every iteration in
        # production, which is precisely the mutation MU4 caught for last_state.
        return {"last_state": self.last_state,
                "last_unreadable": self.last_unreadable}

    def from_dict(self, state: dict) -> None:
        if state and "last_state" in state:
            self.last_state = str(state["last_state"])
        if state and "last_unreadable" in state:
            self.last_unreadable = bool(state["last_unreadable"])


# ─────────────────────────────────────────────────────────────────────────────
# StalledProbe — fresh-heartbeat + frozen-diary wedge detector ()
# ─────────────────────────────────────────────────────────────────────────────

def _diary_stale_threshold_seconds() -> float:
    """Read runner_heartbeat.stalled_diary_stale_minutes from aspirations.yaml.
    Returns the threshold in seconds. Env override STALLED_DIARY_STALE_MINUTES
    (used by tests). Falls back to 180 minutes (3h) when config + env are both
    missing or malformed.

    INVARIANT (mirrors the g-328-25 wedge_stale > stale invariant): this
    threshold MUST exceed the heartbeat stale threshold
    (runner_heartbeat.stale_minutes, default 60). WHY: a FRESH heartbeat and a
    stale diary can only COEXIST when the diary threshold is the LARGER of the
    two. Deep-close LLM work legitimately freezes the diary AND ages the
    heartbeat together for 30-45 min (see the aspirations.yaml runner_heartbeat
    comment). If the diary threshold were <= the heartbeat threshold, a diary
    stale past it would imply a heartbeat also stale past ITS threshold, so
    classify_stalled's fresh-heartbeat gate fails first and the STALLED verdict
    is INERT. Only a genuine wedge — heartbeat re-ticked FRESH (loop iterating)
    while the diary stays frozen far longer — presents fresh-heartbeat WITH
    diary-stale > this threshold. 180 = 3x the 60-min heartbeat window, well
    above the 45-min deep-close gap. Guarded by
    test_agent_watchdog_stalled.py::test_config_invariant_diary_stale_exceeds_heartbeat_stale."""
    env = os.environ.get("STALLED_DIARY_STALE_MINUTES")
    if env:
        try:
            v = float(env)
            if v > 0:
                return v * 60.0
        except ValueError:
            pass
    try:
        cfg_path = Path(__file__).resolve().parent.parent / "config" / "aspirations.yaml"
        with open(cfg_path, "r", encoding="utf-8") as f:
            cfg = _safe_load(f) or {}
        m = ((cfg.get("runner_heartbeat") or {}).get("stalled_diary_stale_minutes"))
        if isinstance(m, (int, float)) and m > 0:
            return float(m) * 60.0
    except Exception:
        pass
    return 180.0 * 60.0


def classify_stalled(
    agent_state: str,
    heartbeat_age_s: Optional[float],
    diary_age_s: Optional[float],
    heartbeat_stale_threshold_s: float,
    diary_stale_threshold_s: float,
) -> Optional[str]:
    """Pure classification of the fresh-heartbeat + stale-diary wedge signature.

    Returns:
      "stalled"  — agent RUNNING, heartbeat FRESH (age <= heartbeat threshold =
                   the loop is actively re-ticking each iteration = process
                   alive), AND diary STALE (age > diary threshold = no
                   goal-execution progress). The conjunction is the wedge:
                   alive but not progressing.
      "progress" — agent RUNNING, heartbeat fresh, diary fresh (age <= diary
                   threshold). Normal healthy state; used to reset the STALLED
                   dedup gate when progress resumes.
      None       — not classifiable: not RUNNING (a stale diary while IDLE is
                   expected — the runner stopped), heartbeat missing or STALE (a
                   stale heartbeat is HeartbeatProbe's stale_during_running, NOT
                   this wedge), or a signal file is absent (fresh session before
                   the first goal executes).

    Note the asymmetry with HeartbeatProbe: THAT probe fires on a STALE heartbeat
    (loop died / wedged with no re-tick). THIS classifier fires on a FRESH
    heartbeat paired with a frozen diary (loop alive + re-ticking but not
    progressing) — the false-OK HeartbeatProbe structurally cannot see (a fresh
    heartbeat sets its last_state='fresh' and it emits nothing). g-328-24 /
    root-cause-#5 of the 2026-07-04 own-cloud fleet-wedge (g-328-19), where
    own-cloud write deadlock froze goal execution for DAYS while the loop kept
    re-entering and ticking the heartbeat, and the watchdog reported OK the whole
    time because it only ever looked at heartbeat freshness.

    The fresh-heartbeat gate is checked FIRST (mirrors the g-328-25 ordering:
    fresh-heartbeat gate before the stale-progress check) so a stale-heartbeat
    reading can never be mislabelled STALLED."""
    if agent_state != "RUNNING":
        return None
    if heartbeat_age_s is None or diary_age_s is None:
        return None
    # Heartbeat must be FRESH — a stale heartbeat is a dead / wedged-without-retick
    # loop (HeartbeatProbe's job), not the alive-but-stalled signature.
    if heartbeat_age_s > heartbeat_stale_threshold_s:
        return None
    # Strict greater (mirrors phase-wedge's strict-greater boundary): at exactly
    # the threshold the diary is not YET stalled.
    if diary_age_s > diary_stale_threshold_s:
        return "stalled"
    return "progress"


class StalledProbe(Probe):
    """Watches for the WEDGE signature the HeartbeatProbe structurally misses:
    a FRESH runner-heartbeat (the loop is alive and re-ticking every iteration)
    paired with a STALE execution-diary (no goal-execution progress for far
    longer than any legitimate gap). The conjunction is the fingerprint of a
    loop that is spinning but not progressing — root cause #5 of the 2026-07-04
    own-cloud fleet-wedge (g-328-19), where own-cloud write deadlock froze goal
    execution for DAYS while the loop kept re-entering and ticking the heartbeat,
    and the watchdog reported OK the whole time because every probe only looked
    at heartbeat freshness.

    Relationship to sibling detectors:
      - HeartbeatProbe fires on a STALE heartbeat (loop died / stopped ticking).
        A FRESH heartbeat makes it emit nothing — the false-OK this probe closes.
      - recovery-gate Path D (phase-wedge-check.py, g-328-23) catches the wedge
        sub-case where a phase_start is left UNCLOSED, but only from the
        SessionStart hook on the NEXT session. This probe runs every watchdog
        tick (in-session) and fires on TOTAL diary freeze regardless of whether
        a phase is open — catching the between-goals freeze (diary's last entry
        a clean phase_end) that Path D's unclosed-phase_start detector misses.

    Transitions (state-deduped, mirroring HeartbeatProbe):
      - stalled_during_running (critical): entered the STALLED state — fresh
        heartbeat + diary stale beyond threshold while RUNNING. Fires once per
        episode; re-arms only after a fresh-diary (progress) observation.
      - stall_recovered (info): diary advanced after a prior stalled event —
        progress resumed.
    """

    name = "stalled"

    def __init__(self, ctx: WatchdogContext) -> None:
        super().__init__(ctx)
        self.hb_path = ctx.agent_dir / "session" / "runner-heartbeat"
        self.diary_path = ctx.agent_dir / "session" / "execution-diary.jsonl"
        self.state_path = ctx.agent_dir / "session" / "agent-state"
        self.heartbeat_threshold_seconds = _heartbeat_stale_threshold_seconds()
        self.diary_threshold_seconds = _diary_stale_threshold_seconds()
        self.last_state: str = "unknown"   # one of: ok, stalled, unknown

    def _mtime_age(self, p: Path) -> Optional[float]:
        """Seconds since p was last modified, or None if missing/unreadable."""
        try:
            if not p.exists():
                return None
            return time.time() - p.stat().st_mtime
        except OSError:
            return None

    def check(self) -> list[Event]:
        agent_state = (read_text_safe(self.state_path) or "").strip()
        hb_age = self._mtime_age(self.hb_path)
        diary_age = self._mtime_age(self.diary_path)
        verdict = classify_stalled(
            agent_state, hb_age, diary_age,
            self.heartbeat_threshold_seconds, self.diary_threshold_seconds,
        )
        events: list[Event] = []
        if verdict == "stalled":
            if self.last_state != "stalled":
                self.last_state = "stalled"
                events.append(self._build_stalled_event(hb_age, diary_age, agent_state))
        elif verdict == "progress":
            if self.last_state == "stalled":
                events.append(Event(
                    probe=self.name,
                    event="stall_recovered",
                    severity="info",
                    payload={
                        "agent_state": agent_state,
                        "diary_age_seconds": round(diary_age, 1) if diary_age is not None else None,
                    },
                    include_processes=False,
                    summary=f"{self.name}: stall_recovered (diary advanced, progress resumed)",
                ))
            self.last_state = "ok"
        # verdict is None -> not classifiable (IDLE / missing signal / stale
        # heartbeat) -> leave last_state untouched, emit nothing.
        return events

    def _build_stalled_event(self, hb_age: Optional[float], diary_age: Optional[float],
                             agent_state: str) -> Event:
        try:
            diary_mtime_iso = datetime.fromtimestamp(
                self.diary_path.stat().st_mtime).isoformat(timespec="seconds")
        except OSError:
            diary_mtime_iso = None
        payload = {
            "agent_state": agent_state,
            "heartbeat_age_seconds": round(hb_age, 1) if hb_age is not None else None,
            "diary_age_seconds": round(diary_age, 1) if diary_age is not None else None,
            "heartbeat_stale_threshold_seconds": self.heartbeat_threshold_seconds,
            "diary_stale_threshold_seconds": self.diary_threshold_seconds,
            "diary_mtime": diary_mtime_iso,
            "diary_path": str(self.diary_path),
        }
        hb_s = round(hb_age, 1) if hb_age is not None else "-"
        diary_s = round(diary_age, 1) if diary_age is not None else "-"
        summary = (
            f"{self.name}: stalled_during_running "
            f"(heartbeat FRESH age={hb_s}s < {int(self.heartbeat_threshold_seconds)}s, "
            f"diary STALE age={diary_s}s > {int(self.diary_threshold_seconds)}s) "
            f"— loop alive but not progressing"
        )
        return Event(
            probe=self.name,
            event="stalled_during_running",
            severity="critical",
            payload=payload,
            include_processes=True,
            summary=summary,
        )

    def to_dict(self) -> dict:
        return {"last_state": self.last_state}

    def from_dict(self, state: dict) -> None:
        if state and "last_state" in state:
            self.last_state = str(state["last_state"])


# ─────────────────────────────────────────────────────────────────────────────
# BackgroundJobProbe — leftover-job detector
# ─────────────────────────────────────────────────────────────────────────────

def _probe_pid_alive(pid: Optional[int]) -> bool:
    """Lightweight PID liveness check for probes. False positives (live process
    reported dead) yield noisier logs but are harmless — the probe never kills
    anything. The canonical liveness check with WMI fallback lives in
    background-jobs.py; this is a smaller copy used only for observability."""
    if pid is None or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except (OSError, ProcessLookupError):
        return False


class BackgroundJobProbe(Probe):
    """Watches <agent>/session/background-jobs.yaml for stale entries.

    Two failure shapes:

      1. **dead_pid** — a registered job's PID is no longer alive but the YAML
         still lists it as running. The worker exited (clean or crashed) without
         the registering caller deregistering. Leaves bookkeeping that blocks
         /stop's Gate 2 and recovery-gate's Cond 4 from accepting the agent as
         idle, even though no real work is running.
      2. **max_duration_exceeded** — launched_at is older than the job's
         metadata.max_duration_hours (or the default ceiling). The worker is
         either hung or wildly slower than its caller assumed.

    Each (job_id, event_type) tuple is reported at most once per probe
    lifetime. When a job is deregistered (no longer in the YAML), its dedup
    keys are forgotten so a re-registration is reportable again.
    """

    name = "background-job"
    DEFAULT_MAX_DURATION_HOURS = 8.0  # ceiling when metadata does not declare one

    def __init__(self, ctx: WatchdogContext) -> None:
        super().__init__(ctx)
        self.bg_path = ctx.agent_dir / "session" / "background-jobs.yaml"
        self.reported: set = set()  # (job_id, event_type) tuples already emitted

    def check(self) -> list[Event]:
        if not self.bg_path.exists():
            if self.reported:
                self.reported.clear()
            return []
        try:
            data = _safe_load(self.bg_path.read_text(encoding="utf-8")) or {}
        except Exception:
            return []
        jobs = data.get("jobs") or []
        events: list[Event] = []
        live_ids: set = set()
        for job in jobs:
            jid = job.get("job_id")
            if not jid:
                continue
            live_ids.add(jid)
            pid = job.get("pid")
            if pid is not None and not _probe_pid_alive(pid):
                key = (jid, "dead_pid")
                if key not in self.reported:
                    self.reported.add(key)
                    events.append(self._build_event(job, "dead_pid"))
            launched = job.get("launched_at")
            metadata = job.get("metadata") or {}
            max_h = metadata.get("max_duration_hours") or self.DEFAULT_MAX_DURATION_HOURS
            try:
                elapsed_h = (datetime.now() - datetime.fromisoformat(launched)).total_seconds() / 3600
                if elapsed_h > max_h:
                    key = (jid, "max_duration_exceeded")
                    if key not in self.reported:
                        self.reported.add(key)
                        events.append(self._build_event(
                            job,
                            "max_duration_exceeded",
                            extra={"elapsed_hours": round(elapsed_h, 2), "max_duration_hours": max_h},
                        ))
            except (ValueError, TypeError):
                pass
        # Forget reports for jobs that have been deregistered.
        self.reported = {k for k in self.reported if k[0] in live_ids}
        return events

    def _build_event(self, job: dict, event_type: str, extra: Optional[dict] = None) -> Event:
        payload = {
            "job_id": job.get("job_id"),
            "type": job.get("type"),
            "pid": job.get("pid"),
            "goal_id": job.get("goal_id"),
            "launched_at": job.get("launched_at"),
        }
        if extra:
            payload.update(extra)
        severity = "critical" if event_type == "dead_pid" else "info"
        summary = (
            f"{self.name}: {event_type} job={job.get('job_id')} "
            f"pid={job.get('pid')} type={job.get('type')}"
        )
        return Event(
            probe=self.name,
            event=event_type,
            severity=severity,
            payload=payload,
            include_processes=False,
            summary=summary,
        )

    def to_dict(self) -> dict:
        # Convert set of tuples to list-of-lists for JSON.
        return {"reported": [list(t) for t in self.reported]}

    def from_dict(self, state: dict) -> None:
        if state and "reported" in state:
            try:
                self.reported = {tuple(item) for item in state["reported"]}
            except (TypeError, ValueError):
                self.reported = set()


# ─────────────────────────────────────────────────────────────────────────────
# StopHookBlockProbe — cross-binding stomp / loop-thrash detector
# ─────────────────────────────────────────────────────────────────────────────

class StopHookBlockProbe(Probe):
    """Tails core/logs/stop-hook.log for BLOCK events bound to this agent's
    runner SID and emits a 'frequency_anomaly' event when N consecutive BLOCKs
    accumulate without intervening heartbeat advancement (i.e., without proof
    that the loop produced an iteration).

    Canonical trigger: cross-binding stomp (rb-739, g-115-492, 2026-05-09).
    An observer or partner-agent session overwrites the runner's
    running-session-id; the stop hook keeps firing BLOCK against the
    no-longer-bound runner SID; the BLOCK cadence looks healthy from the log
    side but heartbeat freezes, no diary entries advance, no goal completes.
    This probe is the active detector for that shape: BLOCK count rising
    while heartbeat mtime is frozen = thrashing.

    Progress signal: <agent>/session/runner-heartbeat mtime. Phase -0.5
    heartbeat-tick.sh advances it once per iteration. If heartbeat mtime has
    not moved between BLOCK observations, no iteration ran — those BLOCKs
    are pure thrash.

    Episode dedup: at most one frequency_anomaly per (runner_sid, episode).
    Episode resets on (a) runner_sid change, (b) heartbeat advancement.
    """

    name = "stop-hook-block"
    DEFAULT_THRESHOLD = 5

    def __init__(self, ctx: WatchdogContext) -> None:
        super().__init__(ctx)
        # 2026-05-19 (plan v1 step 0.15): stop-hook log relocated to core/logs/.
        # Prefer new path; fall back to legacy PROJECT_ROOT path so probes
        # don't go blind during the transition window before Phase 1.5 cleanup.
        new_log = ctx.project_root_path / "core" / "logs" / "stop-hook.log"
        legacy_log = ctx.project_root_path / ".stop-hook-log"
        self.log_path = new_log if new_log.exists() else legacy_log
        self.runner_sid_path = ctx.agent_dir / "session" / "running-session-id"
        self.heartbeat_path = ctx.agent_dir / "session" / "runner-heartbeat"
        self.last_pos: int = 0
        self.consecutive_blocks: int = 0
        self.last_heartbeat_mtime: float = 0.0
        self.last_runner_sid: Optional[str] = None
        self.anomaly_emitted_for_sid: Optional[str] = None

    def initialize(self) -> None:
        try:
            self.last_pos = self.log_path.stat().st_size if self.log_path.exists() else 0
        except OSError:
            self.last_pos = 0
        try:
            self.last_heartbeat_mtime = (
                self.heartbeat_path.stat().st_mtime if self.heartbeat_path.exists() else 0.0
            )
        except OSError:
            self.last_heartbeat_mtime = 0.0
        self.last_runner_sid = self._current_runner_sid()

    def _current_runner_sid(self) -> Optional[str]:
        try:
            if not self.runner_sid_path.exists():
                return None
            return self.runner_sid_path.read_text(encoding="utf-8", errors="replace").strip() or None
        except OSError:
            return None

    def _current_heartbeat_mtime(self) -> float:
        try:
            return self.heartbeat_path.stat().st_mtime if self.heartbeat_path.exists() else 0.0
        except OSError:
            return 0.0

    def _read_new_lines(self) -> list[str]:
        if not self.log_path.exists():
            return []
        try:
            size = self.log_path.stat().st_size
        except OSError:
            return []
        if size < self.last_pos:
            self.last_pos = 0
        if size == self.last_pos:
            return []
        try:
            with open(self.log_path, "r", encoding="utf-8", errors="replace") as f:
                f.seek(self.last_pos)
                chunk = f.read()
                self.last_pos = f.tell()
        except OSError:
            return []
        return [line for line in chunk.splitlines() if line.strip()]

    def check(self) -> list[Event]:
        runner_sid = self._current_runner_sid()
        if runner_sid != self.last_runner_sid:
            self.consecutive_blocks = 0
            self.anomaly_emitted_for_sid = None
            self.last_runner_sid = runner_sid

        if runner_sid is None:
            self._read_new_lines()
            return []

        heartbeat_mtime = self._current_heartbeat_mtime()
        if heartbeat_mtime > self.last_heartbeat_mtime:
            self.consecutive_blocks = 0
            self.last_heartbeat_mtime = heartbeat_mtime
            self.anomaly_emitted_for_sid = None

        agent_filter = f"agent={self.ctx.agent_name}"
        sid_filter = f"sid={runner_sid}"
        for line in self._read_new_lines():
            if " BLOCK " not in line:
                continue
            if agent_filter not in line:
                continue
            if sid_filter not in line:
                continue
            self.consecutive_blocks += 1

        events: list[Event] = []
        if (
            self.consecutive_blocks >= self.DEFAULT_THRESHOLD
            and self.anomaly_emitted_for_sid != runner_sid
        ):
            self.anomaly_emitted_for_sid = runner_sid
            hb_iso = (
                datetime.fromtimestamp(self.last_heartbeat_mtime).isoformat(timespec="seconds")
                if self.last_heartbeat_mtime
                else None
            )
            short_sid = runner_sid[:8] if runner_sid else "?"
            summary = (
                f"{self.name}: frequency_anomaly "
                f"blocks={self.consecutive_blocks} sid={short_sid}..."
            )
            events.append(Event(
                probe=self.name,
                event="frequency_anomaly",
                severity="critical",
                payload={
                    "consecutive_blocks": self.consecutive_blocks,
                    "runner_sid": runner_sid,
                    "threshold": self.DEFAULT_THRESHOLD,
                    "last_heartbeat_mtime": hb_iso,
                    "log_path": str(self.log_path),
                },
                include_processes=True,
                summary=summary,
            ))
        return events

    def to_dict(self) -> dict:
        return {
            "last_pos": self.last_pos,
            "consecutive_blocks": self.consecutive_blocks,
            "last_heartbeat_mtime": self.last_heartbeat_mtime,
            "last_runner_sid": self.last_runner_sid,
            "anomaly_emitted_for_sid": self.anomaly_emitted_for_sid,
        }

    def from_dict(self, state: dict) -> None:
        if not state:
            return
        self.last_pos = int(state.get("last_pos", 0) or 0)
        self.consecutive_blocks = int(state.get("consecutive_blocks", 0) or 0)
        self.last_heartbeat_mtime = float(state.get("last_heartbeat_mtime", 0.0) or 0.0)
        self.last_runner_sid = state.get("last_runner_sid")
        self.anomaly_emitted_for_sid = state.get("anomaly_emitted_for_sid")


# ─────────────────────────────────────────────────────────────────────────────
# DaemonHealthProbe — proactive daemon-death detection + respawn ()
# ─────────────────────────────────────────────────────────────────────────────

def _rt_port_file(root: Path) -> Path:
    """Resolve the daemon port file exactly as _runtime.sh does
    (RT_PORT_FILE, else RT_DIR/daemon.port, else
    PROJECT_ROOT/mind_api/state/daemon.port). Mirrors _runtime.sh lines 33-35
    and honors the same env overrides so a relocated state dir stays in sync."""
    pf = os.environ.get("RT_PORT_FILE")
    if pf:
        return Path(pf)
    rt_dir = os.environ.get("RT_DIR")
    base = Path(rt_dir) if rt_dir else (root / "mind_api" / "state")
    return base / "daemon.port"


def _health_request(url: str):
    """The /v1/admin/health request, carrying the FR-4 bearer when one is
    configured (g-115-10650). Once MIND_API_TOKEN is set, the daemon answers
    every request without a matching bearer with 401, health included, so a bare
    probe read a live daemon as down and every tick respawned it (on a fleet box: 2,196
    daemon_unreachable rows in a row). The token comes from _rt._api_token, the
    twin of _runtime.sh's _rt_api_token. With no token this returns the bare URL,
    so a token-less box sends exactly what it sent before."""
    tok = _rt_api_token()
    if not tok:
        return url
    return urllib.request.Request(url, headers={"Authorization": "Bearer " + tok})


def daemon_health_probe(root: Path, timeout: float = 1.0) -> bool:
    """Pure-Python faithful replica of _runtime.sh rt_is_up: read the port
    file, GET http://127.0.0.1:<port>/v1/admin/health, return True iff HTTP
    2xx within `timeout` seconds (mirrors curl --max-time 1).

    WHY pure Python and not `bash -c 'source _runtime.sh && rt_is_up'`: on
    Windows, subprocess "bash" resolves to WSL bash (rb-225/rb-247), which
    cannot read the Windows RT_PORT_FILE and would false-negative — a
    spurious respawn against a live daemon (the exact guard-597 failure).
    This is the FREQUENT path (every watchdog tick), so it must be
    lottery-free and stays in-process. The coupling to _runtime.sh is only
    four things — port-file path (env-mirrored above), endpoint, timeout,
    and the FR-4 bearer (_health_request) — pinned by this comment.
    Monkeypatched in tests to simulate
    up/down without a real daemon."""
    try:
        port = _rt_port_file(root).read_text(encoding="utf-8").strip()
    except OSError:
        # No port file == daemon not running (matches rt_base_url empty -> rt_is_up rc1).
        return False
    if not port:
        return False
    url = f"http://127.0.0.1:{port}/v1/admin/health"
    try:
        with urllib.request.urlopen(_health_request(url), timeout=timeout) as resp:
            status = getattr(resp, "status", None) or resp.getcode()
            return 200 <= int(status) < 300
    except (urllib.error.URLError, OSError, ValueError):
        return False


def daemon_respawn(root: Path) -> dict:
    """Delegate respawn to _runtime.sh rt_ensure_running. NOT reimplemented:
    rt_ensure_running owns the wrapper-side spawn mutex (rt_acquire_spawn_lock),
    the already-up early-return, the detached rt_spawn, and rt_wait_for_ready.
    Reimplementing any of that in Python would duplicate the race-safety
    surface (implementation-discipline rule 3) and lose the mutex that prevents
    multi-daemon launches.

    Bash resolution: RT_BASH env (if a Git Bash invoker exports it) else "bash".
    The WSL-bash lottery (rb-225/rb-247) is contained here by (a) this being
    the RARE path — reached only on guard-597-confirmed death — and (b) the
    caller re-probing health (daemon_health_probe) afterward for the
    authoritative outcome, so a wrong-bash subprocess can never produce a
    false 'respawned' claim. Returns a result dict; never raises.
    Monkeypatched in tests so no real daemon is spawned."""
    bash = os.environ.get("RT_BASH") or "bash"
    try:
        r = subprocess.run(
            [bash, "-c", "source core/scripts/_runtime.sh && rt_ensure_running"],
            cwd=str(root), capture_output=True, text=True, timeout=60,
        )
        return {"attempted": True, "subprocess_rc": r.returncode,
                "detail": ((r.stderr or "") + (r.stdout or "")).strip()[-300:]}
    except subprocess.TimeoutExpired:
        return {"attempted": True, "subprocess_rc": None,
                "detail": "rt_ensure_running timed out (>60s)"}
    except OSError as e:
        return {"attempted": True, "subprocess_rc": None,
                "detail": f"{type(e).__name__}: {e}"}


class DaemonHealthProbe(Probe):
    """Pings the daemon health endpoint on the watchdog tick cadence and
    triggers a race-safe respawn when it is confirmed dead — so death is
    caught proactively instead of by the unlucky next wrapper call (g-240-97).

    Unlike the transition-based probes above (running-sid, background-job),
    daemon-down is an ABSOLUTE state, not a transition: a dead daemon is worth
    respawning regardless of whether this is the first observation. So this
    probe does NOT capture an initialize() baseline — a dead daemon on the
    very first tick is reported and respawned.

    guard-597 compliance: a SINGLE rt_is_up timeout does NOT establish death.
    OneDrive write-lock contention can stall a live daemon past the 1s probe
    (retry storms up to ~22s observed). On the first 'down' reading the probe
    runs CONFIRM_PROBES additional health probes; only when ALL of them also
    fail is the daemon treated as genuinely dead. A daemon that answers on any
    re-probe is logged once as daemon_slow (info) and NOT respawned —
    respawning a live-but-slow daemon is the precise false-positive guard-597
    exists to prevent.

    Respawn is delegated to rt_ensure_running (see daemon_respawn) and its
    success is VERIFIED by a fresh pure-Python health probe, so the emitted
    event reports the real post-respawn state, not a subprocess exit code.

    Observe-only: when RT_NO_AUTOSPAWN=1 the probe still detects + emits but
    does not respawn (mirrors rt_ensure_running's own opt-out; lets the
    daemon-down test suite exercise detection without spawning a daemon).

    Cross-tick state: prev_reachable (last settled reachability — None until
    the first reading) and consecutive_unreachable (count of confirmed-dead
    ticks; reset on recovery)."""

    name = "daemon-health"
    CONFIRM_PROBES = 2     # extra health probes after the first 'down' before declaring death
    CONFIRM_GAP_S = 0.5    # brief pause between confirmation probes

    def __init__(self, ctx: WatchdogContext) -> None:
        super().__init__(ctx)
        self.prev_reachable: Optional[bool] = None
        self.consecutive_unreachable: int = 0

    def check(self) -> list[Event]:
        root = self.ctx.project_root_path
        no_autospawn = os.environ.get("RT_NO_AUTOSPAWN") == "1"

        if daemon_health_probe(root):
            events: list[Event] = []
            if self.prev_reachable is False:
                events.append(Event(
                    probe=self.name, event="daemon_recovered", severity="info",
                    payload={"cleared_consecutive_unreachable": self.consecutive_unreachable},
                    summary=f"{self.name}: daemon_recovered (was unreachable x{self.consecutive_unreachable})",
                ))
            self.prev_reachable = True
            self.consecutive_unreachable = 0
            return events

        # First 'down' reading — guard-597 confirmation re-probe.
        confirmed_down = True
        for _ in range(self.CONFIRM_PROBES):
            time.sleep(self.CONFIRM_GAP_S)
            if daemon_health_probe(root):
                confirmed_down = False
                break

        if not confirmed_down:
            events = []
            if self.prev_reachable is False:
                # Was confirmed dead, now answering on re-probe — recovery.
                events.append(Event(
                    probe=self.name, event="daemon_recovered", severity="info",
                    payload={"cleared_consecutive_unreachable": self.consecutive_unreachable,
                             "note": "answered on guard-597 confirmation re-probe"},
                    summary=f"{self.name}: daemon_recovered (answered on re-probe)",
                ))
            else:
                # Previously alive (or first tick) — a transient slow blip.
                events.append(Event(
                    probe=self.name, event="daemon_slow", severity="info",
                    payload={"note": "rt_is_up timed out once then answered on re-probe — "
                                     "slow-but-alive, no respawn (guard-597)"},
                    summary=f"{self.name}: daemon_slow (timeout then alive on re-probe — no respawn)",
                ))
            self.prev_reachable = True
            self.consecutive_unreachable = 0
            return events

        # Confirmed dead across the initial probe + CONFIRM_PROBES re-probes.
        self.consecutive_unreachable += 1
        if no_autospawn:
            respawn = {"attempted": False, "reason": "RT_NO_AUTOSPAWN=1 — observe-only",
                       "verified_up": False}
        else:
            respawn = daemon_respawn(root)
            # Authoritative post-probe: the subprocess rc alone is not trusted
            # (a wrong-bash subprocess could exit 0 without spawning).
            respawn["verified_up"] = daemon_health_probe(root)

        event = Event(
            probe=self.name, event="daemon_unreachable", severity="critical",
            payload={
                "confirmation_probes": self.CONFIRM_PROBES,
                "consecutive_unreachable": self.consecutive_unreachable,
                "respawn": respawn,
            },
            include_processes=True,
            summary=(f"{self.name}: daemon_unreachable "
                     f"(confirmed x{1 + self.CONFIRM_PROBES}) "
                     f"respawn_verified_up={respawn.get('verified_up', False)}"),
        )
        # Settle reachability from the VERIFIED post-probe. If respawn brought
        # it up, the next tick sees up and won't re-emit; if still down,
        # prev_reachable stays False so the next tick re-confirms and
        # re-attempts (death persists → keep trying).
        self.prev_reachable = bool(respawn.get("verified_up", False))
        return [event]

    def to_dict(self) -> dict:
        return {"prev_reachable": self.prev_reachable,
                "consecutive_unreachable": self.consecutive_unreachable}

    def from_dict(self, state: dict) -> None:
        if state:
            self.prev_reachable = state.get("prev_reachable", None)
            self.consecutive_unreachable = int(state.get("consecutive_unreachable", 0) or 0)


# ─────────────────────────────────────────────────────────────────────────────
# Event log writer
# ─────────────────────────────────────────────────────────────────────────────

def write_log_entry(log_path: Path, entry: dict) -> None:
    """Append entry as a single JSON line."""
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with open(log_path, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def emit_event(ctx: WatchdogContext, log_path: Path, event: Event) -> None:
    """Build the JSONL record from a probe Event and append it. Stderr gets a
    short summary line per event."""
    entry = {
        "ts": datetime.now().isoformat(timespec="seconds"),
        "agent": ctx.agent_name,
        "probe": event.probe,
        "event": event.event,
        "severity": event.severity,
        "payload": event.payload,
    }
    if event.include_processes:
        entry["processes"] = ctx.get_processes()
    write_log_entry(log_path, entry)

    marker = "!!" if event.severity == "critical" else "  "
    sys.stderr.write(f"{marker} [{entry['ts']}] {ctx.agent_name} {event.summary}\n")
    sys.stderr.flush()


# ─────────────────────────────────────────────────────────────────────────────
# Watchdog modes
# ─────────────────────────────────────────────────────────────────────────────

class FreshnessProbe(Probe):
    """Pointer-doc freshness: auto-bumps stale-but-unchanged pointer docs and
    files a deduped Investigate goal when a tracked canonical has drifted.

    Heavy logic lives in pointer_freshness.py (lazy-imported inside check() so a
    syntax error there can never crash the watchdog tick). Transition semantics:
    a drift / canonical_missing / error event is emitted only when a pointer's
    status or canonical hash changes from the prior tick, so a persistent drift
    logs once per episode rather than every tick. Goal filing is deduped
    independently inside scan() via an open-goal scan, so the Investigate goal is
    filed at most once regardless of event emission.

    Unlike the liveness probes, first-tick ACTION (auto-bump / drift-escalation)
    is the intended work, not a false alarm -- so initialize() starts from an
    empty baseline instead of capturing current-as-prev.
    """
    name = "freshness"

    def __init__(self, ctx: WatchdogContext) -> None:
        super().__init__(ctx)
        self.prev: dict = {}  # {pointer_path: {"status": str, "hash": str|None}}

    def initialize(self) -> None:
        self.prev = {}

    def _world_dir(self):
        try:
            from _paths import WORLD_DIR  # type: ignore
            return WORLD_DIR
        except Exception:
            return None

    def check(self) -> list[Event]:
        world_dir = self._world_dir()
        if not world_dir:
            return []
        try:
            from pointer_freshness import scan as freshness_scan  # type: ignore
        except Exception as e:
            sys.stderr.write(
                f"agent-watchdog: freshness probe import failed: "
                f"{type(e).__name__}: {e}\n"
            )
            return []
        out = freshness_scan(
            world_dir,
            agent_dir=self.ctx.agent_dir,
            project_root=self.ctx.project_root_path,
            dry_run=False,
        )
        events: list[Event] = []
        new_prev: dict = {}
        for r in out["results"]:
            path = r["path"]
            status = r["status"]
            cur_hash = r.get("current_hash")
            new_prev[path] = {"status": status, "hash": cur_hash}
            prior = self.prev.get(path, {})
            changed = (prior.get("status") != status) or (prior.get("hash") != cur_hash)
            if status == "bumped":
                events.append(Event(
                    probe=self.name, event="auto_bumped", severity="info",
                    payload={"pointer": path, "age_days": r["age_days"],
                             "max_age_days": r["max_age_days"]},
                    summary=(f"freshness: auto-bumped {r['slug']} "
                             f"(was {r['age_days']}d stale, canonical unchanged)"),
                ))
            elif status == "drift" and changed:
                if r["goal_filed"]:
                    tail = f" (filed {r['goal_id']})"
                elif r["dedup_skipped"]:
                    tail = " (goal already open)"
                else:
                    tail = " (goal-file FAILED)"
                events.append(Event(
                    probe=self.name, event="drift", severity="info",
                    payload={"pointer": path, "canonical": r["canonical"],
                             "recorded_hash": r["recorded_hash"],
                             "current_hash": cur_hash, "goal_filed": r["goal_filed"],
                             "goal_id": r["goal_id"], "dedup_skipped": r["dedup_skipped"],
                             "error": r["error"]},
                    summary=f"freshness: DRIFT {r['slug']} -- canonical changed{tail}",
                ))
            elif status == "canonical_missing" and changed:
                events.append(Event(
                    probe=self.name, event="canonical_missing", severity="info",
                    payload={"pointer": path, "canonical": r["canonical"]},
                    summary=f"freshness: canonical missing for {r['slug']} ({r['canonical']})",
                ))
            elif status == "error" and changed:
                events.append(Event(
                    probe=self.name, event="probe_error", severity="info",
                    payload={"pointer": path, "error": r["error"]},
                    summary=f"freshness: error on {r['slug']}: {r['error']}",
                ))
        self.prev = new_prev
        return events

    def to_dict(self) -> dict:
        return {"prev": self.prev}

    def from_dict(self, state: dict) -> None:
        # `or {}` coalesces BOTH missing-key and explicit-null ({"prev": null}
        # from a torn write) to {} -- without it self.prev=None permanently
        # breaks check() (self.prev.get raises AttributeError every tick).
        self.prev = (state.get("prev") or {}) if isinstance(state, dict) else {}


class MirrorWedgeProbe(Probe):
    """Own-cloud mirror-wedge visibility (): classifies the sweep's
    conflict-streaks artifact (mirror_health.probe()) every tick. A both-
    diverged conflict silently freezes a file's mirror refresh — this box
    served days-stale world reads for ~21h (30 files, g-115-2548 wedge)
    because the skip only appeared in spawn.log. Advisory: the REPAIR is the
    g-115-2548 /reconcile-owncloud-conflicts protocol; this probe surfaces
    the condition where the agent looks (watchdog event log + a deduped
    Investigate goal).

    Transitions (state-deduped, mirroring StalledProbe episodes):
      - mirror_wedged (critical): verdict=wedged for WEDGED_HOURS_TO_FILE.
        Emits once per episode AND files an Investigate
        goal deduped by origin_signal (pointer_freshness.open_goal_exists
        scan — at most one open goal regardless of episodes).
      - mirror_wedge_cleared (info): healthy after a fired episode.
    'unknown' verdicts (sweep not running / not own-cloud) neither advance
    nor reset the streak — absence of signal is not health (guard-980 class).
    Heavy logic lazy-imports inside check() so a mirror_health syntax error
    can never crash the watchdog tick (FreshnessProbe convention).
    """

    name = "mirror-wedge"
    # Hours, not ticks: the sweeps clear most wedges themselves. All three goals of 24 to 26 December 2026 were
    # closed by this probe after 0.3 to 0.7 h with nothing done; the wedge it was built for lasted 21 h.
    # One healthy check starts the wait over, so a file that clears and freezes again files nothing here;
    # `mirror-health.sh --refreezes` lists the files that froze on two or more days.
    WEDGED_HOURS_TO_FILE = 3.0
    # Re-validation interval for the `fired` episode latch ().
    #
    # `fired` caches "an open goal already covers this box's wedge". It is
    # written False ONLY on the `healthy` branch below, so while a wedge
    # PERSISTS it never writes the negative and the cache can never invalidate
    # -- a latch by guard-4870's definition ("a store written ONLY inside its
    # own fire condition"). That is how a fleet box reached consecutive_wedged=981
    # with fired=true and ZERO open wedge goals: the covering goal was gone, the
    # box stayed wedged, and `not self.fired` short-circuited BEFORE
    # _file_wedge_goal()'s own open_goal_exists() dedup could ever run. The box
    # was left wedged, un-goaled, and un-refileable.
    #
    # Every N wedged ticks the latch re-opens and the filer re-decides. The
    # store read stays INSIDE _file_wedge_goal() where it already lives; this
    # deliberately does NOT move a store read into the fire decision. It is
    # self-limiting: if a goal IS open the filer returns dedup and `fired` goes
    # straight back to True for another N ticks. It cannot double-dispatch live
    # work (guard-1125's hazard) because the filer's dedup, not this counter,
    # decides whether anything is actually filed.
    #
    # A close-path re-arm was considered and REJECTED: _close_wedge_goal() runs
    # only on the `healthy` branch, which by definition never executes while the
    # wedge persists, so it cannot break a latch the wedge is holding open
    # (rb-6714 -- a completion signal that gates its own next cycle cannot
    # recover "next cycle").
    #
    # Why 50, stated in full because a constant must not smuggle its real reason
    # (guard-3560): (a) it bounds un-goaled wedge time to at most 50 ticks after
    # a covering goal disappears, against a condition measured persisting 981
    # ticks unnoticed; (b) it keeps the extra open_goal_exists() read to one per
    # 50 wedged ticks rather than one per tick; (c) it is 10x the longest tick
    # window any existing test in test_mirror_health.py drives (max 5), so those
    # tests keep asserting the SHORT-window semantics they were written for --
    # fires once, retries until landed, dedup does not respam -- unmodified.
    # (c) is a real reason and is disclosed rather than hidden. No test asserts
    # this value literally; the latch test reads it off the class, so correcting
    # the number never requires editing a test (guard-3560 step 3).
    WEDGED_TICKS_TO_REVALIDATE = 50

    def __init__(self, ctx: WatchdogContext) -> None:
        super().__init__(ctx)
        self.consecutive_wedged = 0
        self.wedged_since: Optional[float] = None
        self.fired = False

    def check(self) -> list[Event]:
        try:
            import mirror_health
            # The agent queues (agents/*/aspirations.jsonl) sit outside the roots the
            # sweeps walk, so no conflict streak ever names one (). Refresh
            # the record probe() reads, on its own cadence. Its own try/except: a failed
            # observation leaves probe() running exactly as it did before this lane
            # existed, and the verdict then says the queues were NOT observed.
            try:
                mirror_health.observe_queues_if_stale()
            except Exception as e:  # noqa: BLE001 — observation must never kill the tick
                sys.stderr.write(f"[mirror-wedge] queue observation error (skipped): {e}\n")
            verdict = mirror_health.probe()
        except Exception as e:  # noqa: BLE001 — probe must never kill the tick
            sys.stderr.write(f"[mirror-wedge] probe error (skipped): {e}\n")
            return []
        events: list[Event] = []
        v = verdict.get("verdict")
        if v == "wedged":
            self.consecutive_wedged += 1
            if self.wedged_since is None:
                self.wedged_since = time.time()
            if time.time() - self.wedged_since >= self.WEDGED_HOURS_TO_FILE * 3600 and (
                    not self.fired
                    or self.consecutive_wedged % self.WEDGED_TICKS_TO_REVALIDATE == 0
            ):
                goal = self._file_wedge_goal(verdict)
                # Mark the episode fired ONLY when the goal actually landed
                # (). Setting fired=True unconditionally (before this
                # fix) meant a single filing FAILURE — a gate block that the
                # --override-duplication above now prevents, or a transient
                # daemon error — permanently lost the wedge goal for the whole
                # episode while the freeze persisted (observed: working-memory.yaml
                # frozen ~411 sweeps, filed:false 2026-07-18 + 2026-07-20, never
                # queued). Leaving fired=False on failure re-attempts the filing
                # on the next wedged tick; the Event still emits each attempt so a
                # persistent failure stays loud rather than silent. The dedup
                # return (an open wedge goal ALREADY covers this box) also counts
                # as covered — else a wedge that clears then reappears while the
                # prior goal is still open would re-emit a critical event EVERY
                # tick ( review). ONLY a genuine no-goal failure keeps
                # fired=False so it retries.
                if goal.get("filed") or goal.get("dedup"):
                    self.fired = True
                events.append(Event(
                    probe=self.name, event="mirror_wedged", severity="critical",
                    payload={"wedged_count": verdict.get("wedged_count"),
                             "files": verdict.get("files"),
                             "queue_files": verdict.get("queue_files"),
                             "consecutive_ticks": self.consecutive_wedged,
                             "goal": goal},
                    summary=(f"mirror WEDGED: {verdict.get('wedged_count')} file(s) "
                             f"both-diverged {self.consecutive_wedged} ticks — "
                             f"stale reads until reconciled ({goal.get('goal_id') or goal.get('error')})"),
                ))
        elif v in ("healthy", "pull-failing"):
            # pull-failing () means the streaks are fresh and nothing
            # is at the wedge threshold, so the WEDGE has cleared: without this,
            # a pull error would hold a cleared wedge's goal open indefinitely.
            # The pull failure itself is surfaced by mirror-health and /prime.
            #
            # Deliberately NOT gated on self.fired. `fired` is per-episode and
            # lives in watchdog-prev-state.json, which is box-local and
            # ephemeral — a reset or a fresh box zeroes it, and a goal filed by
            # the previous episode would then be unclosable by this mechanism
            # forever. That is the same "filed, never closed" defect one level
            # up, so the close has to be able to run without it. Cost is one
            # local JSONL read per tick (no daemon, early-returns on no match);
            # the subprocess only runs when a closable goal actually exists.
            closed = self._close_wedge_goal(v)
            if self.fired or closed.get("closed"):
                events.append(Event(
                    probe=self.name, event="mirror_wedge_cleared", severity="info",
                    payload={"after_ticks": self.consecutive_wedged,
                             "closed": closed},
                    summary=("mirror wedge cleared — conflict streaks drained"
                             + (f" ({closed.get('detail')})" if closed.get("detail") else "")),
                ))
            self.consecutive_wedged = 0
            self.wedged_since = None
            self.fired = False
        # 'unknown': no live signal — hold state unchanged.
        return events

    def _origin_signal(self) -> str:
        """Dedup key for this probe's escalation goal. ONE builder, two callers.

        BOX-scoped, and now genuinely so: the wedge is BOX-LOCAL state, the
        repair must run ON the wedged box, and a box-agnostic key would let box
        A's open goal mask box B's simultaneous wedge.

        WHY THIS IS A METHOD RATHER THAN A LITERAL (g-115-6369): the key was
        previously written out twice — once here and once in `_close_wedge_goal`
        — and guard-3419 makes those two the SAME feature, because the file path
        takes a lease and the close path is the only thing that releases it. Two
        literals can drift apart silently, and the failure mode of that drift is
        the worst one available: goals that can be filed and never closed, i.e.
        a permanently disabled detector. GitDriftProbe already had the builder;
        this probe did not. Do not inline this back.

        WHY IT NEEDED A BOX COMPONENT AT ALL, since the old comment claimed to
        be box-scoped and was not lying when it was written: commit a6093f817
        ("box-scope the mirror-wedge Investigate signal") moved this key from
        FLEET-global to AGENT-scoped on 2026-07-18, when one agent ran on one
        box and the agent name was a faithful box proxy. The Mind/Body split
        (first live worker Body ~2026-08-05) broke that equivalence, and NOTHING
        FAILED — the code kept doing exactly what it always did; only the world
        changed underneath it. The comment silently became a false guarantee.
        """
        return (f"investigate:mirror-wedge-detected-"
                f"{self.ctx.agent_name}-on-{_box_id()}")

    def _file_wedge_goal(self, verdict: dict) -> dict:
        """File one deduped Investigate goal. Fail-open ({filed: False, error})."""
        origin_signal = self._origin_signal()
        # Name the BOX, not just the agent (). The dedup key
        # (_origin_signal) is already BOX-scoped, but the title was only
        # AGENT-scoped, so ONE agent running on TWO boxes produced two
        # byte-identical titles for two genuinely different wedges — a reader
        # could not tell which box to repair, and a fleet box's wedge was
        # indistinguishable from any other alpha wedge in a title scan.
        # guard-860 ("keep run-specific identifiers OUT of titles") points the
        # OTHER way and does not apply: its hazard is a SHARED id causing a
        # false MATCH between unrelated goals; here the box id makes
        # otherwise-identical titles DISTINCT.
        # Computed HERE, outside the fail-open try, so _box_id()'s documented
        # "both callers invoke it outside their try" invariant stays true.
        box = _box_id()
        try:
            from _paths import WORLD_DIR
            import importlib
            pf = importlib.import_module("pointer_freshness")
            if pf.open_goal_exists(origin_signal, WORLD_DIR, self.ctx.agent_dir):
                # dedup=True: an open wedge goal ALREADY covers this box, so the
                # episode is covered even though we filed nothing NOW. check()
                # treats this like a success (fired=True) — a genuine no-goal
                # FAILURE has no dedup key and retries. ( review)
                return {"filed": False, "dedup": True, "goal_id": None,
                        "error": "open goal exists (dedup)"}
            files = sorted((verdict.get("files") or {}).items())
            listing = "; ".join(f"{p} ({n} sweeps)" for p, n in files[:8])
            # Agent queues come from the queue record, not the sweeps' streaks, so
            # they carry minutes rather than a sweep count ().
            queues = sorted((verdict.get("queue_files") or {}).items())
            if queues:
                listing = "; ".join(filter(None, [listing] + [
                    f"{p} (agent queue, {d['minutes']:.0f} min)" for p, d in queues[:8]]))
            body = {
                "title": (f"Investigate: own-cloud mirror wedge on {self.ctx.agent_name}'s box "
                          f"[{box}] — both-diverged conflict-skips frozen"),
                "priority": "HIGH",
                "participants": ["agent"],
                "description": (
                    f"The watchdog mirror-wedge probe on {self.ctx.agent_name}'s box "
                    f"[{box}] found "
                    f"{verdict.get('wedged_count')} "
                    f"file(s) both-diverged for >= {mh_threshold()} consecutive sweeps "
                    f"across {self.consecutive_wedged}+ watchdog ticks — their mirror "
                    f"refresh is frozen and every consumer on THAT box reads stale data "
                    f"(repair must run ON BOX {box}, {self.ctx.agent_name}'s box) "
                    f"(the g-115-2548 class; 21h undetected last time). Files: {listing}. "
                    f"Run: bash core/scripts/mirror-health.sh for the live list, then "
                    f"repair via the /reconcile-owncloud-conflicts protocol "
                    f"(per-file direction decision + manifest rebaseline; see "
                    f"g-115-2548 + world board msg-20260718-002816). Auto-filed by "
                    f"agent-watchdog MirrorWedgeProbe (g-115-2549)."
                    + (" An 'agent queue' entry is an agents/<name>/aspirations.jsonl, "
                       "outside the roots the sweeps walk, that has stayed both-diverged "
                       "for the minutes shown: bash core/scripts/mirror-health.sh --queues "
                       "prints its three-way state; --heal adopts the store over a stale "
                       "copy (local bytes equal to an older store version, so nothing is "
                       "lost); a queue holding bytes the store lacks needs "
                       "/reconcile-owncloud-conflicts (g-115-9927)." if queues else "")
                ),
                "category": "framework-infrastructure",
                "origin_signal": origin_signal,
                # Box-scoped repair must reach the box that can perform it
                # ( defect 2, measured by zeta 2026-08-11). Without
                # this, routing falls through to `category`, which is
                # box-agnostic: every peer's wedge goal landed on ONE agent
                # (filed_by bravo/alpha/echo/foxtrot -> intended_agent zeta in
                # all four cases) who could only ever repair their own box,
                # while HIGH + role_affinity kept those goals at the top of that
                # agent's selector. Maximally attractive and structurally
                # unfinishable is the worst combination for a dedup lease — it
                # is why these aged for 7-17 days instead of closing.
                "intended_agent": self.ctx.agent_name,
            }
            # : declare the artifact surface in the pin's own
            # vocabulary so a lane-PINNED intended agent can claim this goal
            # WITHOUT an audited override of a user-directed pin. None (no
            # pin, no readable registry, no box-local term) leaves the goal
            # unstamped — byte-identical to pre- (guard-2201).
            surface = _lane_pin_box_local_surface(self.ctx.agent_name, WORLD_DIR)
            if surface:
                body["work_surface"] = surface
            # GitDriftProbe's host pin (), for the same reason:
            # `intended_agent` names the AGENT, one agent runs Bodies on many
            # boxes, and only this box can run the repair. Bodies on other boxes
            # claimed these goals and released them unmoved: 93 of 111 claims of
            # wedge goals in the 2026-12-06..08 census window came from other
            # boxes (). The pin offers the goal only on this box. An
            # unresolved identity names no box: file unpinned, as before.
            if box != "unknown":
                body["verification"] = {"preconditions": [
                    {"id": f"pc-host-{box}", "type": "host_is", "host": box,
                     "box_local": True}]}
            from _runtime_bash import BASH as _bash
            # --override-duplication (): this probe ALREADY owns exact
            # box-scoped dedup via open_goal_exists(origin_signal) above (at most
            # one OPEN wedge goal per box). The goal-dup-gate's fuzzy keyword
            # check additionally false-positives on the wedge goal's generic
            # owncloud/mirror tokens — and does so MOST during incident-heavy
            # windows when overlapping owncloud goals sit in-queue, i.e. exactly
            # when a wedge is most likely. Without the override the auto-file was
            # silently defeated (filed:false observed 2026-07-18 + 2026-07-20 on
            # zeta's box while working-memory.yaml stayed frozen ~411 sweeps).
            # The exact origin_signal dedup above remains the real guard; this
            # bypasses only the redundant fuzzy layer. Same idiom as
            # stale-sentinel-canary.py _file_investigate / cargo-cult-detector.py file_idea.
            _override_reason = (
                "MirrorWedgeProbe owns exact box-scoped dedup via "
                "open_goal_exists(origin_signal); the goal-dup-gate keyword "
                "check false-positives on generic owncloud/mirror tokens during "
                "incident-heavy windows, silently defeating the wedge auto-file.")
            proc = subprocess.run(
                [_bash, "core/scripts/aspirations-add-goal.sh", ESCALATION_ASP,
                 "--source", ESCALATION_SOURCE,
                 "--override-duplication", _override_reason],
                input=json.dumps(body, ensure_ascii=True),
                capture_output=True, text=True,
                cwd=str(self.ctx.project_root_path), timeout=60,
            )
            if proc.returncode != 0:
                return {"filed": False, "goal_id": None,
                        "error": (proc.stderr or proc.stdout or "non-zero exit").strip()[:200]}
            try:
                goal_id = json.loads(proc.stdout).get("id")
            except (json.JSONDecodeError, AttributeError):
                goal_id = None
            return {"filed": True, "goal_id": goal_id, "error": None}
        except Exception as e:  # noqa: BLE001 — filing failure must not kill the event
            return {"filed": False, "goal_id": None, "error": f"{type(e).__name__}: {e}"}

    def _close_wedge_goal(self, verdict: str = "healthy") -> dict:
        """Retire the goal THIS probe filed, once the wedge it describes is gone.

        `verdict` is the mirror-health verdict this tick observed. Both
        `healthy` and `pull-failing` clear a wedge, and the note must name the
        one actually seen (g-115-11323 fresh-eyes: it said "healthy" on every
        pull-failing close).

        The probe filed and never closed, so its goals outlived their condition:
        measured 2026-08-11, three were open fleet-wide at 7, 14 and 17 days,
        and this box's own log shows the wedge cleared 4h after filing
        (mirror_wedged 2026-08-04T03:50:37 -> mirror_wedge_cleared 07:50:52).
        Detection was never lost -- the critical event still emits on the dedup
        path -- but the queue kept a HIGH goal whose description is a snapshot of
        the OLD episode's file list and sweep counts, and a later wedge silently
        reuses it, so whoever picks it up is handed the wrong evidence.

        Closed as `skipped`, never `completed`: the investigation did not happen,
        the need evaporated. Calling that completion would buy a completion-rate
        point with a false claim.

        Two guards, both narrowing, because auto-mutating queue state from a
        background probe must only ever touch what this probe itself created:
          - origin_signal equality -- box-scoped via the shared _origin_signal()
            builder, so only goals THIS probe filed on THIS box match. A
            hand-filed wedge goal is untouched. Both this path and the file path
            MUST read the key from that one builder: they are the take and the
            release of a single lease (guard-3419), and a key they disagree on
            is a goal that can be filed and never closed.
          - pf.is_retirable: status pending or candidate AND no claimed_by -- never
            yank work a partner (or this agent) has started. guard-1007: route
            via the board instead. An in-progress goal is therefore left open BY
            DESIGN; its owner closes it, and this method reports that rather than
            forcing it.
        Fail-open throughout: a close failure degrades to a stale goal, which is
        the status quo ante, and must never kill the tick.
        """
        origin_signal = self._origin_signal()
        try:
            from _paths import WORLD_DIR
            import importlib
            pf = importlib.import_module("pointer_freshness")
            open_goals = pf.open_goal_records(origin_signal, WORLD_DIR, self.ctx.agent_dir)
            if not open_goals:
                return {"attempted": False, "detail": None}
            closed, held = [], []
            from _runtime_bash import BASH as _bash
            for g in open_goals:
                gid = g.get("id")
                if not gid:
                    continue
                if not pf.is_retirable(g):
                    held.append(f"{gid}:{g.get('status')}"
                                f"{'/claimed' if g.get('claimed_by') else ''}")
                    continue
                # Word this as an OBSERVATION, never as "auto-closed". It is written
                # BEFORE the status write (so a partial failure leaves the goal open
                # WITH an explanation) — which means a note asserting the close would
                # be a false claim sitting on a still-open goal in exactly the case
                # the write-order exists to protect. What IS true at this instant is
                # the mirror-health verdict; state that, and let `status` carry the
                # close. ( fresh-eyes.)
                note = (f"agent-watchdog MirrorWedgeProbe observed mirror-health "
                        f"{verdict} on {self.ctx.agent_name}'s box, so the wedge this "
                        f"goal was filed for is gone"
                        + (f" (cleared after {self.consecutive_wedged} wedged tick(s))"
                           if self.consecutive_wedged else "")
                        + (". pull-failing means no file is at the wedge threshold; "
                           "the pull errors it reports are a separate condition, "
                           "which mirror-health.sh names"
                           if verdict == "pull-failing" else "")
                        + ". No investigation was performed — the condition resolved on "
                          "its own. The probe is retiring this goal as `skipped`; if the "
                          "status still reads open, that write did not land and the goal "
                          "is safe to close by hand (g-115-4868).")
                ok = True
                for field, value in _retirement_writes(note):
                    proc = subprocess.run(
                        [_bash, "core/scripts/aspirations-update-goal.sh", gid,
                         field, value, "--source", g.get("_source", "world")],
                        capture_output=True, text=True,
                        cwd=str(self.ctx.project_root_path), timeout=60,
                    )
                    if proc.returncode != 0:
                        held.append(f"{gid}:close-failed")
                        ok = False
                        break
                if ok:
                    closed.append(gid)
            parts = []
            if closed:
                parts.append("closed " + ",".join(closed))
            if held:
                parts.append("held " + ",".join(held))
            return {"attempted": True, "closed": closed, "held": held,
                    "detail": "; ".join(parts) or None}
        except Exception as e:  # noqa: BLE001 — a close failure must not kill the tick
            return {"attempted": True, "closed": [], "held": [],
                    "detail": f"error: {type(e).__name__}: {e}"}

    def to_dict(self) -> dict:
        return {"consecutive_wedged": self.consecutive_wedged, "wedged_since": self.wedged_since, "fired": self.fired}

    def from_dict(self, state: dict) -> None:
        if isinstance(state, dict):
            self.consecutive_wedged = int(state.get("consecutive_wedged") or 0)
            self.wedged_since = state.get("wedged_since")
            self.fired = bool(state.get("fired"))


def mh_threshold() -> int:
    """Probe threshold for goal text — import-guarded so a mirror_health
    import error degrades to the documented default rather than crashing."""
    try:
        import mirror_health
        return mirror_health.DEFAULT_THRESHOLD
    except Exception:  # noqa: BLE001
        return 3


class PointerLossProbe(Probe):
    """Daemon.log pointer-loss visibility (): counts the
    pointers-republished / pointers-write-failed events lifecycle.PointerWatch
    writes to mind_api/state/daemon.log in a trailing window, and files a deduped
    Investigate goal when the count is nonzero.

    WHY IT EXISTS. Once a daemon carries PointerWatch (>= 2.12.129) a lost
    pointer file heals in about 20 s and nothing else records that it happened —
    the four pointer losses of 2026-11-29..12-02 were found only by sessions
    reading the log. This probe makes the condition visible: a report-only count
    (goal verification outcome 1) plus an Investigate goal so the cause is
    chased, not just healed (outcome 2).

    VERSION FLOOR. A daemon that predates PointerWatch CANNOT write these
    events, so a quiet log from an old daemon is not health: the scan reports
    "unable-to-write" and this probe announces it WITHOUT filing and WITHOUT
    claiming a clean reading (outcome 2, second clause). Same posture as
    LockStaleBreakProbe's blind state: absence of signal is not health
    (guard-980 class).

    EPISODE SEMANTICS (state-deduped, mirrors MirrorWedgeProbe): a count > 0
    files ONE box-scoped Investigate goal, deduped by origin_signal via
    open_goal_exists. When the window empties, the filed goal is retired as
    `skipped` (the condition resolved on its own; the investigation did not
    happen — calling that completion would buy a completion-rate point with a
    false claim). Heavy logic lives in pointer_loss.py, lazy-imported inside
    check() so a syntax error there can never crash the tick (FreshnessProbe
    convention).
    """

    name = "pointer-loss"

    def __init__(self, ctx: WatchdogContext) -> None:
        super().__init__(ctx)
        self.fired = False          # a pointer-loss episode has been filed/deduped
        self.unable_announced = False  # the unable-to-write state has been announced once

    def _log_path(self) -> Path:
        rt = os.environ.get("RUNTIME_DIR")
        base = Path(rt) if rt else self.ctx.project_root_path / "mind_api" / "state"
        return base / "daemon.log"

    def _origin_signal(self) -> str:
        """Dedup key for this probe's escalation goal — BOX-scoped, one builder
        for the file and close paths (guard-3419: the take and the release of a
        single lease must not disagree)."""
        return (f"investigate:pointer-loss-"
                f"{self.ctx.agent_name}-on-{_box_id()}")

    def check(self) -> list[Event]:
        try:
            import pointer_loss  # type: ignore
        except Exception as e:  # noqa: BLE001 — import failure must not kill the tick
            sys.stderr.write(
                f"agent-watchdog: pointer-loss probe import failed: "
                f"{type(e).__name__}: {e}\n"
            )
            return []
        try:
            result = pointer_loss.scan(self._log_path())
        except Exception as e:  # noqa: BLE001 — a scan error must not kill the tick
            sys.stderr.write(f"[pointer-loss] scan error (skipped): {e}\n")
            return []
        events: list[Event] = []
        v = result.get("verdict")
        if v == pointer_loss.VERDICT_POINTER_LOSS:
            count = result.get("count", 0)
            goal = self._file_pointer_loss_goal(result)
            if goal.get("filed") or goal.get("dedup"):
                self.fired = True
            events.append(Event(
                probe=self.name, event="pointer_loss", severity="info",
                payload={"count": count,
                         "events": [{k: ev.get(k) for k in ("ts", "event", "version")}
                                    for ev in result.get("events", [])][:10],
                         "goal": goal},
                summary=(f"pointer-loss: {count} pointer event(s) in the last "
                         f"{pointer_loss.WINDOW_SECONDS // 3600} h of daemon.log "
                         f"({goal.get('goal_id') or goal.get('error')})"),
            ))
        elif v == pointer_loss.VERDICT_CLEAN:
            if self.fired:
                closed = self._close_pointer_loss_goal()
                events.append(Event(
                    probe=self.name, event="pointer_loss_cleared", severity="info",
                    payload={"closed": closed},
                    summary=("pointer-loss window empty — daemon.log quiet again"
                             + (f" ({closed.get('detail')})" if closed.get("detail") else "")),
                ))
            self.fired = False
        elif v == pointer_loss.VERDICT_UNABLE_TO_WRITE:
            if not self.unable_announced:
                self.unable_announced = True
                events.append(Event(
                    probe=self.name, event="pointer_loss_unable", severity="info",
                    payload={"latest_version": result.get("latest_version")},
                    summary=(f"pointer-loss: daemon.log carries no PointerWatch-era "
                             f"version (latest {result.get('latest_version')!r}) — "
                             f"unable to read pointer health; no goal filed"),
                ))
        # VERDICT_NO_LOG: nothing to read yet — no event, no state change.
        else:
            self.unable_announced = False
        return events

    def _file_pointer_loss_goal(self, result: dict) -> dict:
        """File one deduped Investigate goal. Fail-open ({filed: False, error}).
        Mirrors LockStaleBreakProbe._file_storm_goal (box pin, intended_agent,
        work_surface, --override-duplication with the probe's own dedup reason).
        """
        origin_signal = self._origin_signal()
        box = _box_id()
        try:
            from _paths import WORLD_DIR
            import importlib
            pf = importlib.import_module("pointer_freshness")
            if pf.open_goal_exists(origin_signal, WORLD_DIR, self.ctx.agent_dir):
                return {"filed": False, "dedup": True, "goal_id": None,
                        "error": "open goal exists (dedup)"}
            import pointer_loss
            events = result.get("events", [])
            listing = "; ".join(
                f"{ev.get('event', '?')}@{ev.get('ts', '?')}"
                f"{'' if not ev.get('damaged') else ' damaged=' + ','.join(ev.get('damaged', []))}"
                for ev in events[:8])
            body = {
                "title": (f"Investigate: daemon pointer-loss events on "
                          f"{self.ctx.agent_name}'s box [{box}] — pointers went "
                          f"missing/wrong and were republished"),
                "priority": "MEDIUM",
                "participants": ["agent"],
                "description": (
                    f"The watchdog pointer-loss probe on {self.ctx.agent_name}'s box "
                    f"[{box}] counted {result.get('count')} pointer event(s) in the "
                    f"last {pointer_loss.WINDOW_SECONDS // 3600} h of "
                    f"mind_api/state/daemon.log ({listing}). PointerWatch "
                    f"(lifecycle.py) republishes daemon.pid/port/parent.pid/host "
                    f"when they go missing or wrong; the events mean the pointers "
                    f"were lost and the daemon healed them within ~20 s, so the "
                    f"underlying cause (a stale pointer, a restart race, a "
                    f"filesystem hiccup) is uninvestigated. ON BOX {box}: (1) read "
                    f"the event lines (grep -a -E 'pointers-(republished|write-failed)' "
                    f"mind_api/state/daemon.log); (2) check whether the damaged "
                    f"pointers name files that should not have gone missing "
                    f"(daemon.pid deleted by a cleanup? port file rewritten?); "
                    f"(3) correlate with spawn.log and the daemon's uptime at the "
                    f"event; (4) where events are 'pointers-write-failed', the "
                    f"daemon could NOT repair — that is the urgent variant. "
                    f"Auto-filed by agent-watchdog PointerLossProbe (g-115-16989); "
                    f"the probe retires this goal as skipped when the window "
                    f"empties."
                ),
                "category": "framework-infrastructure",
                "origin_signal": origin_signal,
                "intended_agent": self.ctx.agent_name,
            }
            surface = _lane_pin_box_local_surface(self.ctx.agent_name, WORLD_DIR)
            if surface:
                body["work_surface"] = surface
            if box != "unknown":
                body["verification"] = {"preconditions": [
                    {"id": f"pc-host-{box}", "type": "host_is", "host": box,
                     "box_local": True}]}
            from _runtime_bash import BASH as _bash
            _override_reason = (
                "PointerLossProbe owns exact box-scoped dedup via "
                "open_goal_exists(origin_signal); the goal-dup-gate keyword check "
                "false-positives on generic daemon/pointer tokens already in the "
                "queue and would silently defeat the auto-file.")
            proc = subprocess.run(
                [_bash, "core/scripts/aspirations-add-goal.sh", ESCALATION_ASP,
                 "--source", ESCALATION_SOURCE,
                 "--override-duplication", _override_reason],
                input=json.dumps(body, ensure_ascii=True),
                capture_output=True, text=True,
                cwd=str(self.ctx.project_root_path), timeout=60,
            )
            if proc.returncode != 0:
                return {"filed": False, "goal_id": None,
                        "error": (proc.stderr or proc.stdout or "non-zero exit").strip()[:200]}
            try:
                goal_id = json.loads(proc.stdout).get("id")
            except (json.JSONDecodeError, AttributeError):
                goal_id = None
            return {"filed": True, "goal_id": goal_id, "error": None}
        except Exception as e:  # noqa: BLE001 — filing failure must not kill the event
            return {"filed": False, "goal_id": None, "error": f"{type(e).__name__}: {e}"}

    def _close_pointer_loss_goal(self) -> dict:
        """Retire the goal THIS probe filed, once the window empties. Mirrors
        MirrorWedgeProbe._close_wedge_goal: origin_signal equality + is_retirable
        guard, status `skipped` with an observation-worded note, fail-open."""
        origin_signal = self._origin_signal()
        try:
            from _paths import WORLD_DIR
            import importlib
            pf = importlib.import_module("pointer_freshness")
            open_goals = pf.open_goal_records(origin_signal, WORLD_DIR, self.ctx.agent_dir)
            if not open_goals:
                return {"attempted": False, "detail": None}
            closed, held = [], []
            from _runtime_bash import BASH as _bash
            for g in open_goals:
                gid = g.get("id")
                if not gid:
                    continue
                if not pf.is_retirable(g):
                    held.append(f"{gid}:{g.get('status')}"
                                f"{'/claimed' if g.get('claimed_by') else ''}")
                    continue
                note = (f"agent-watchdog PointerLossProbe observed a clean pointer-loss "
                        f"window on {self.ctx.agent_name}'s box (no pointer events in "
                        f"the trailing {pointer_loss_window_hours()} h), so the "
                        f"condition this goal was filed for is gone. No investigation "
                        f"was performed — the window emptied on its own. The probe is "
                        f"retiring this goal as `skipped`; if the status still reads "
                        f"open, that write did not land and the goal is safe to close "
                        f"by hand.")
                ok = True
                for field, value in _retirement_writes(note):
                    proc = subprocess.run(
                        [_bash, "core/scripts/aspirations-update-goal.sh", gid,
                         field, value, "--source", g.get("_source", "world")],
                        capture_output=True, text=True,
                        cwd=str(self.ctx.project_root_path), timeout=60,
                    )
                    if proc.returncode != 0:
                        held.append(f"{gid}:close-failed")
                        ok = False
                        break
                if ok:
                    closed.append(gid)
            parts = []
            if closed:
                parts.append("closed " + ",".join(closed))
            if held:
                parts.append("held " + ",".join(held))
            return {"attempted": True, "closed": closed, "held": held,
                    "detail": "; ".join(parts) or None}
        except Exception as e:  # noqa: BLE001 — a close failure must not kill the tick
            return {"attempted": True, "closed": [], "held": [],
                    "detail": f"error: {type(e).__name__}: {e}"}

    def to_dict(self) -> dict:
        return {"fired": self.fired, "unable_announced": self.unable_announced}

    def from_dict(self, state: dict) -> None:
        if isinstance(state, dict):
            self.fired = bool(state.get("fired"))
            self.unable_announced = bool(state.get("unable_announced"))


def pointer_loss_window_hours() -> int:
    """Window hours for goal text — import-guarded so a pointer_loss import
    error degrades to the documented default rather than crashing."""
    try:
        import pointer_loss
        return pointer_loss.WINDOW_SECONDS // 3600
    except Exception:  # noqa: BLE001
        return 24


class LockStaleBreakProbe(Probe):
    """Own-cloud lock-lapse visibility ( outcome 3): counts the
    `[lock-stale-break] victim=self` lines the lock backends write to
    mind_api/state/spawn.log, so a lock storm is seen within a day. Before this
    probe nothing read those lines: the finding goal measured 47, 16 and 19 of
    them on three boxes with no reader. A holder that loses its lock mid-write
    logs the line at release; a fenced write turns the lapse into a conflict
    retry and an unfenced one into a lost update (fence audit:
    audit-reports/g-115-11695/fence-audit-2026-10-31.md), so the count is the
    one box-local signal that lapses are happening at all.

    WHY IT READS INCREMENTALLY. spawn.log is a mixed, historical sink that
    mirror_health.py declines to depend on, and the victim line carries no
    timestamp, so a 24 h window cannot be read off the lines. The probe keeps the
    byte offset it has consumed, counts only complete lines it has not yet seen,
    and stamps each with the tick that first saw it. Each counted line is keyed
    by (generation, byte offset) and the keys live in the saved state, so two
    Bodies ticking one box, or a tick replayed from an older state file, count a
    line once. The state file is box-local, and one box has one log. A line is
    stamped by the tick that first saw it, so a probe that was not ticking for
    days counts that backlog as one fresh window: a storm found late is reported,
    at worst a stale one for a day, which the clear then retires.

    WHY A ROTATION DOES NOT RESTART AT BYTE 0. cap_log_file (_paths.sh,
    guard-586) rewrites spawn.log IN PLACE once it passes 10 MiB: it keeps the
    last 2000 lines and appends a `log-cap: truncated` line. The kept lines are
    the OLD file's tail, so lines this probe already counted sit in them; reading
    the new file from byte 0 would count them again and stamp them fresh, and a
    storm that ended days ago would come back for another 24 h. Everything after
    the last cap marker was written after the rewrite, so the probe resumes there
    (`_resume_offset`). The price is bounded and stated: victim lines written
    between the previous tick and the rewrite sit inside the kept tail and are
    not counted, one tick gap's worth once per cap. A truncation with no marker,
    in the same file, resumes at its end for the same reason; a new file with no
    marker is read from byte 0, because nothing in it was seen.

    WHY A CONTROL TOKEN, AND WHAT IT PROVES. A count of zero is a reading only if
    the matcher could have seen a line. `daemon-start:` is the prefix
    mind-api-start.sh's `_log` puts on every line it writes into the same file
    (177 to 332 per MiB window across this box's 3.66 MB log, measured
    2026-11-01; the rarer `recycling` ran 13 to 45), so a log of >=
    BLIND_MIN_BYTES that never shows it is a different file, a changed format or
    a blanked one. That state is announced (lock_break_probe_blind) and the probe
    then stops CLEARING: a zero taken blind is not a reading, and absence of
    signal is not health (guard-980 class). It still FILES, because a line that
    matched the marker is positive evidence whatever the control token says, so
    blindness can cost a late clear and never a missed storm (guard-3618: the
    existential branch needs one sighting, the universal one needs full reach).
    The control proves the read path; the matcher is pinned by the test fixture
    lines and by the writers' source.

    TRANSITIONS (state-deduped, hysteresis so a count hovering at the edge does
    not file and retire in turn):
      - lock_break_storm (critical): the 24 h count reaches STORM_THRESHOLD.
        Files ONE box-scoped Investigate goal, deduped by origin_signal. The
        filer runs when the storm begins, whenever new lines arrive while it
        holds, and on every tick after a failed attempt. It does not run on a
        quiet tick of a holding storm: a storm's lines linger in the window for
        a day, and a goal an investigator closed would otherwise be refiled one
        tick later with no new evidence. The only thing carried between ticks is
        that the last attempt FAILED (`file_pending`), never that a goal covers
        the box: coverage is re-read from the store by the filer's dedup, which
        is the cache MirrorWedgeProbe let go stale (g-115-7437).
      - lock_break_storm_cleared (info): the count falls below CLEAR_BELOW.
        Retires the goal this probe filed, as `skipped`. The close runs on every
        tick below that level and is not gated on this probe's own state
        (guard-3437: a state reset must not orphan a goal). It does not run
        while the probe is blind.
      - lock_break_probe_blind / lock_break_probe_sighted (info): the control
        token is absent / has returned.

    Worker-safe: it reads this box's log and keeps a BOX-scoped lease, the same
    shape as MirrorWedgeProbe and GitDriftProbe, which are already in
    WORKER_SAFE_PROBES.
    """

    name = "lock-stale-break"
    MARKER = b"[lock-stale-break] victim=self"
    CONTROL = b"daemon-start:"
    # Written by cap_log_file (_paths.sh) as the LAST line of an in-place rewrite.
    LOG_CAP_MARKER = b"] log-cap: truncated "
    WINDOW_SECONDS = 24 * 3600
    # 5 in 24 h. Measured storms ( names the boxes): one box logged 36
    # lines in about 4.5 h and another 19 in 7 days, both above it; a third logged
    # 16 over 19 days, on three nights at about 5 a night, which is at it. The
    # quiet baseline read 2026-11-01 is 0 to 1 line per whole log on three other
    # boxes. A starting value: every event payload carries the 24 h count, so it
    # can be reset from data.
    STORM_THRESHOLD = 5
    # The storm ends below 2 (the quiet baseline above), not below the threshold,
    # so a count of 4 then 5 then 4 is one episode and not three filings.
    CLEAR_BELOW = 2
    # One tick reads at most this much. A bigger backlog skips ahead to the last
    # 16 MB and says so (skipped_bytes), because a tail capture that does not
    # report itself makes the presence of an event a proxy for how much log
    # accumulated (guard-6324). One box's whole log measured 4.8 MB.
    MAX_SCAN_BYTES = 16 * 1024 * 1024
    # 1 MiB without the control token cannot be chance when each MiB measured on
    # this box holds 177 to 332 of it.
    BLIND_MIN_BYTES = 1024 * 1024
    MAX_SEEN = 2000
    _KEY_RE = re.compile(rb"(?:lock_key|path)=(\S+)")

    def __init__(self, ctx: WatchdogContext) -> None:
        super().__init__(ctx)
        self.baselined = False
        self.inode: Optional[int] = None
        self.generation = 0
        self.offset = 0
        self.seen: list = []  # [[generation, line_offset, first_seen_epoch, lock_key], ...]
        self.control_total = 0
        self.scanned_total = 0
        self.blind = False
        self.storm = False
        self.file_pending = False  # the last filing attempt FAILED: retry next tick

    def _log_path(self) -> Path:
        rt = os.environ.get("RUNTIME_DIR")
        base = Path(rt) if rt else self.ctx.project_root_path / "mind_api" / "state"
        return base / "spawn.log"

    @staticmethod
    def _read(path: Path, start: int, stop: int) -> bytes:
        with open(path, "rb") as f:
            f.seek(start)
            return f.read(stop - start)

    def _resume_offset(self, p: Path, size: int, in_place: bool) -> int:
        """Where to resume in a file that was rotated or truncated under us (class
        docstring, "WHY A ROTATION DOES NOT RESTART AT BYTE 0"): just after the
        last cap marker if there is one, else the end of a file rewritten in
        place, else the start of a new file. The marker is appended after the
        rewrite, so a tick landing in the instant between the two sees an older
        marker inside the kept tail and may recount from there: a window of
        microseconds, once per cap."""
        base = max(0, size - self.MAX_SCAN_BYTES)
        try:
            data = self._read(p, base, size)
        except OSError:
            return size if in_place else 0
        i = data.rfind(self.LOG_CAP_MARKER)
        if i >= 0:
            le = data.find(b"\n", i)
            return base + (le + 1 if le >= 0 else len(data))
        return size if in_place else 0

    def initialize(self) -> None:
        self._baseline()

    def _baseline(self) -> None:
        """Starting reading at the CURRENT end of the log. Lines already there are
        history, not a new storm (the watchdog convention: a first tick emits
        nothing). A missing log leaves `baselined` False and check() retries."""
        p = self._log_path()
        try:
            st = os.stat(p)
            data = self._read(p, max(0, st.st_size - self.MAX_SCAN_BYTES), st.st_size)
        except OSError:
            return
        self.inode = st.st_ino
        self.offset = st.st_size
        self.control_total = data.count(self.CONTROL)
        self.scanned_total = len(data)
        self.baselined = True

    def check(self) -> list[Event]:
        if not self.baselined:
            self._baseline()
            return []
        p = self._log_path()
        try:
            st = os.stat(p)
        except OSError:
            return []  # no log, no signal: hold state
        if st.st_ino != self.inode or st.st_size < self.offset:
            # Rotated or truncated: its offsets, its control accounting and its
            # dedupe keys start over, and reading resumes where nothing already
            # counted can be read twice (_resume_offset).
            in_place = st.st_ino == self.inode
            self.generation += 1
            self.inode = st.st_ino
            self.control_total = 0
            self.scanned_total = 0
            self.offset = self._resume_offset(p, st.st_size, in_place)
        now = time.time()
        skipped = new_lines = read_bytes = 0
        if st.st_size > self.offset:
            start = self.offset
            if st.st_size - start > self.MAX_SCAN_BYTES:
                skipped = st.st_size - start - self.MAX_SCAN_BYTES
                start = st.st_size - self.MAX_SCAN_BYTES
            try:
                data = self._read(p, start, st.st_size)
            except OSError:
                return []
            # Only COMPLETE lines are consumed: a line still being written is
            # re-read whole on the next tick instead of split across two.
            cut = data.rfind(b"\n") + 1
            if cut == 0 and len(data) >= self.MAX_SCAN_BYTES:
                cut = len(data)
            chunk = data[:cut]
            read_bytes = len(chunk)
            known = {(e[0], e[1]) for e in self.seen}
            pos = 0
            while True:
                i = chunk.find(self.MARKER, pos)
                if i < 0:
                    break
                ls = chunk.rfind(b"\n", 0, i) + 1
                le = chunk.find(b"\n", i)
                line = chunk[ls:le] if le >= 0 else chunk[ls:]
                pos = le + 1 if le >= 0 else len(chunk)
                key = (self.generation, start + ls)
                if key in known:
                    continue
                m = self._KEY_RE.search(line)
                self.seen.append([self.generation, start + ls, now,
                                  m.group(1).decode("utf-8", "replace") if m else "?"])
                known.add(key)
                new_lines += 1
            self.control_total += chunk.count(self.CONTROL)
            self.scanned_total += len(chunk)
            self.offset = start + cut
        cutoff = now - self.WINDOW_SECONDS
        self.seen = [e for e in self.seen if e[2] >= cutoff]
        truncated = len(self.seen) > self.MAX_SEEN
        if truncated:
            self.seen = self.seen[-self.MAX_SEEN:]
        n24 = len(self.seen)
        by_key: dict = {}
        for e in self.seen:
            by_key[e[3]] = by_key.get(e[3], 0) + 1
        top = dict(sorted(by_key.items(), key=lambda kv: (-kv[1], kv[0]))[:8])
        payload = {
            "victim_self_24h": n24, "new_this_tick": new_lines,
            "threshold": self.STORM_THRESHOLD, "clear_below": self.CLEAR_BELOW,
            "window_hours": self.WINDOW_SECONDS // 3600, "by_lock_key": top,
            "log": str(p), "log_bytes": st.st_size, "read_bytes": read_bytes,
            "skipped_bytes": skipped, "control_token": self.CONTROL.decode(),
            "control_total": self.control_total, "scanned_total": self.scanned_total,
            "seen_truncated": truncated,
        }
        events: list[Event] = []
        blind_now = (self.scanned_total >= self.BLIND_MIN_BYTES
                     and self.control_total == 0)
        if blind_now != self.blind:
            self.blind = blind_now
            events.append(Event(
                probe=self.name,
                event="lock_break_probe_blind" if blind_now else "lock_break_probe_sighted",
                severity="info", payload=payload,
                summary=(f"lock-stale-break probe is BLIND: {self.scanned_total} bytes of "
                         f"{p.name} read without the control token "
                         f"'{self.CONTROL.decode()}' — a zero count is not a reading"
                         if blind_now else
                         f"lock-stale-break probe can see {p.name} again (control token "
                         f"'{self.CONTROL.decode()}' x{self.control_total})"),
            ))
        # Blind stops the CLEAR below, never the filing here: a zero taken blind
        # proves nothing, but a line that matched the marker is positive evidence.
        if n24 >= self.STORM_THRESHOLD:
            # File when the storm begins, when new lines arrive while it holds, and
            # on every tick after a failed attempt. NOT on every tick: the lines of
            # a storm that has ended linger in the window for a day, and a goal an
            # investigator closed would be refiled a tick later with no new evidence.
            # Nothing here remembers that a goal COVERS the box (that cache is what
            # went stale in MirrorWedgeProbe): the filer re-reads coverage itself.
            goal = {"filed": False, "goal_id": None, "error": "no new evidence"}
            if not self.storm or new_lines or self.file_pending:
                goal = self._file_storm_goal(payload)
                self.file_pending = not (goal.get("filed") or goal.get("dedup"))
            if not self.storm:
                self.storm = True
                events.append(Event(
                    probe=self.name, event="lock_break_storm", severity="critical",
                    payload={**payload, "goal": goal},
                    summary=(f"lock STORM: {n24} lost-lock line(s) in {payload['window_hours']}h "
                             f"on this box (>= {self.STORM_THRESHOLD}); "
                             f"top: {next(iter(top), 'none parsed')} "
                             f"({goal.get('goal_id') or goal.get('error')})"),
                ))
        elif n24 < self.CLEAR_BELOW and not self.blind:
            closed = self._close_storm_goal(n24)
            if self.storm or closed.get("closed"):
                events.append(Event(
                    probe=self.name, event="lock_break_storm_cleared", severity="info",
                    payload={**payload, "closed": closed},
                    summary=(f"lock storm cleared — {n24} line(s) in "
                             f"{payload['window_hours']}h"
                             + (f" ({closed.get('detail')})" if closed.get("detail") else "")),
                ))
            self.storm = False
            self.file_pending = False
        # Between CLEAR_BELOW and STORM_THRESHOLD: hold, so the count hovering at
        # the edge neither files nor retires.
        return events

    def _origin_signal(self) -> str:
        """Dedup key for this probe's goal. ONE builder, two callers (file and
        close are the take and the release of one lease, guard-3419). BOX-scoped:
        the log is box-local and a box-agnostic key would let one box's open goal
        mask another box's storm."""
        return (f"investigate:lock-stale-break-storm-"
                f"{self.ctx.agent_name}-on-{_box_id()}")

    def _file_storm_goal(self, payload: dict) -> dict:
        """File one deduped Investigate goal. Fail-open ({filed: False, error})."""
        origin_signal = self._origin_signal()
        box = _box_id()
        try:
            from _paths import WORLD_DIR
            import importlib
            pf = importlib.import_module("pointer_freshness")
            if pf.open_goal_exists(origin_signal, WORLD_DIR, self.ctx.agent_dir):
                return {"filed": False, "dedup": True, "goal_id": None,
                        "error": "open goal exists (dedup)"}
            by_key = "; ".join(f"{k} x{n}" for k, n in payload["by_lock_key"].items()) \
                or "none parsed"
            body = {
                "title": (f"Investigate: own-cloud lock lapses on {self.ctx.agent_name}'s box "
                          f"[{box}] — holders are losing their locks mid-write"),
                "priority": "MEDIUM",
                "participants": ["agent"],
                "description": (
                    f"The watchdog lock-stale-break probe on {self.ctx.agent_name}'s box "
                    f"[{box}] counted {payload['victim_self_24h']} "
                    f"'[lock-stale-break] victim=self' line(s) in the last "
                    f"{payload['window_hours']} h of {payload['log']} (storm level "
                    f"{payload['threshold']}; by lock: {by_key}). The control token "
                    f"'{payload['control_token']}' read {payload['control_total']} in "
                    f"{payload['scanned_total']} bytes, so the count reads the file. Each "
                    f"line is a holder that lost its lock mid-write (g-115-8536). A fenced "
                    f"own-cloud write turns the lapse into a conflict retry; raw local "
                    f"writes, write-all helpers with a cold fence and LocalBackend lose the "
                    f"update (fence audit: world audit-reports/g-115-11695/"
                    f"fence-audit-2026-10-31.md). ON BOX {box}: (1) re-count with "
                    f"grep -a -c '[lock-stale-break] victim=self' mind_api/state/spawn.log "
                    f"and the control grep -a -c recycling on the same file; (2) group the "
                    f"lines by lock key and read the write-queue telemetry (turn_stolen) "
                    f"for the same hours; (3) compare against the S3 stall record "
                    f"(g-115-11229 class) and the hold-time measurement owned by "
                    f"g-115-12887; (4) where the own-cloud lock lease from g-115-11695 is "
                    f"present, a victim=self line means the lease failed, was off or hit "
                    f"its cap. Auto-filed by agent-watchdog LockStaleBreakProbe "
                    f"(g-115-11695); the probe retires this goal as skipped when the "
                    f"{payload['window_hours']} h count falls below {payload['clear_below']}."
                ),
                "category": "framework-infrastructure",
                "origin_signal": origin_signal,
                "intended_agent": self.ctx.agent_name,
            }
            surface = _lane_pin_box_local_surface(self.ctx.agent_name, WORLD_DIR)
            if surface:
                body["work_surface"] = surface
            # The wedge filer's host pin, for the same reason (): only
            # this box can run the remedy, so the goal is offered only here.
            if box != "unknown":
                body["verification"] = {"preconditions": [
                    {"id": f"pc-host-{box}", "type": "host_is", "host": box,
                     "box_local": True}]}
            from _runtime_bash import BASH as _bash
            # This probe owns exact box-scoped dedup via open_goal_exists above; the
            # goal-dup-gate's fuzzy keyword check would otherwise block the filing
            # on the generic lock/own-cloud tokens of goals already in the queue
            # (automated-filer-gate-interaction: an unattended filer with upstream
            # machine-key dedup retries with an audited override).
            _override_reason = (
                "LockStaleBreakProbe owns exact box-scoped dedup via "
                "open_goal_exists(origin_signal); the goal-dup-gate keyword check "
                "false-positives on generic own-cloud/lock tokens already in the "
                "queue and would silently defeat the storm auto-file.")
            proc = subprocess.run(
                [_bash, "core/scripts/aspirations-add-goal.sh", ESCALATION_ASP,
                 "--source", ESCALATION_SOURCE,
                 "--override-duplication", _override_reason],
                input=json.dumps(body, ensure_ascii=True),
                capture_output=True, text=True,
                cwd=str(self.ctx.project_root_path), timeout=60,
            )
            if proc.returncode != 0:
                return {"filed": False, "goal_id": None,
                        "error": (proc.stderr or proc.stdout or "non-zero exit").strip()[:200]}
            try:
                goal_id = json.loads(proc.stdout).get("id")
            except (json.JSONDecodeError, AttributeError):
                goal_id = None
            return {"filed": True, "goal_id": goal_id, "error": None}
        except Exception as e:  # noqa: BLE001 — filing failure must not kill the event
            return {"filed": False, "goal_id": None, "error": f"{type(e).__name__}: {e}"}

    def _close_storm_goal(self, n24: int) -> dict:
        """Retire the goal THIS probe filed, once the storm it describes is over.

        Closed as `skipped`, never `completed`: nobody investigated, the
        condition ended. Two narrowing guards, because a background probe may
        only touch what it created itself: origin_signal equality (box-scoped, via
        the same builder the filer uses) and pf.is_retirable (pending or candidate
        and unclaimed; an in-progress goal is left to its owner and reported as
        held). Statuses come from pointer_freshness, not a private list
        (detector-dedup-lease-without-release: a `candidate` is invisible to a
        pending/in-progress list on both sides of the lease). Fail-open: a failed
        close leaves a stale goal, the status quo ante, and never kills the tick.
        """
        origin_signal = self._origin_signal()
        try:
            from _paths import WORLD_DIR
            import importlib
            pf = importlib.import_module("pointer_freshness")
            open_goals = pf.open_goal_records(origin_signal, WORLD_DIR, self.ctx.agent_dir)
            if not open_goals:
                return {"attempted": False, "detail": None}
            closed, held = [], []
            from _runtime_bash import BASH as _bash
            for g in open_goals:
                gid = g.get("id")
                if not gid:
                    continue
                if not pf.is_retirable(g):
                    held.append(f"{gid}:{g.get('status')}"
                                f"{'/claimed' if g.get('claimed_by') else ''}")
                    continue
                # An OBSERVATION, written before the status write so a partial
                # failure leaves the goal open WITH an explanation; it must not
                # assert a close that has not happened yet.
                note = (f"agent-watchdog LockStaleBreakProbe observed {n24} "
                        f"'[lock-stale-break] victim=self' line(s) in the last "
                        f"{self.WINDOW_SECONDS // 3600} h on {self.ctx.agent_name}'s box, "
                        f"under its clear level of {self.CLEAR_BELOW}, so the storm this goal "
                        f"was filed for is over. No investigation was performed. The probe "
                        f"is retiring this goal as `skipped`; if the status still reads "
                        f"open, that write did not land and the goal is safe to close by "
                        f"hand.")
                ok = True
                for field, value in _retirement_writes(note):
                    proc = subprocess.run(
                        [_bash, "core/scripts/aspirations-update-goal.sh", gid,
                         field, value, "--source", g.get("_source", "world")],
                        capture_output=True, text=True,
                        cwd=str(self.ctx.project_root_path), timeout=60,
                    )
                    if proc.returncode != 0:
                        held.append(f"{gid}:close-failed")
                        ok = False
                        break
                if ok:
                    closed.append(gid)
            parts = []
            if closed:
                parts.append("closed " + ",".join(closed))
            if held:
                parts.append("held " + ",".join(held))
            return {"attempted": True, "closed": closed, "held": held,
                    "detail": "; ".join(parts) or None}
        except Exception as e:  # noqa: BLE001 — a close failure must not kill the tick
            return {"attempted": True, "closed": [], "held": [],
                    "detail": f"error: {type(e).__name__}: {e}"}

    def to_dict(self) -> dict:
        return {"baselined": self.baselined, "inode": self.inode,
                "generation": self.generation, "offset": self.offset,
                "seen": self.seen, "control_total": self.control_total,
                "scanned_total": self.scanned_total, "blind": self.blind,
                "storm": self.storm, "file_pending": self.file_pending}

    def from_dict(self, state: dict) -> None:
        if not isinstance(state, dict):
            return
        self.baselined = bool(state.get("baselined"))
        ino = state.get("inode")
        self.inode = int(ino) if isinstance(ino, int) else None
        self.generation = int(state.get("generation") or 0)
        self.offset = int(state.get("offset") or 0)
        seen = state.get("seen")
        self.seen = [list(e) for e in seen
                     if isinstance(e, (list, tuple)) and len(e) == 4] if isinstance(seen, list) else []
        self.control_total = int(state.get("control_total") or 0)
        self.scanned_total = int(state.get("scanned_total") or 0)
        self.blind = bool(state.get("blind"))
        self.storm = bool(state.get("storm"))
        self.file_pending = bool(state.get("file_pending"))


def daemon_health_json(root: Path, timeout: float = 1.0) -> Optional[dict]:
    """Fetch the daemon's /v1/admin/health BODY (vs daemon_health_probe, which
    returns only reachability). Returns None when unreachable or unparseable —
    the caller must fail open, because reachability is DaemonHealthProbe's job
    and guard-597 forbids concluding death from a single timed-out probe."""
    try:
        port = _rt_port_file(root).read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if not port:
        return None
    url = f"http://127.0.0.1:{port}/v1/admin/health"
    try:
        with urllib.request.urlopen(_health_request(url), timeout=timeout) as resp:
            status = getattr(resp, "status", None) or resp.getcode()
            if not (200 <= int(status) < 300):
                return None
            return json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, OSError, ValueError,
            http.client.HTTPException):
        # http.client.HTTPException (IncompleteRead, BadStatusLine, ...) derives
        # from Exception ONLY — not OSError, not ValueError — so a truncated or
        # malformed response escaped this tuple and broke the docstring promise
        # above. The tick loop would have caught it, but the probe then dies
        # silently instead of failing open by contract (fresh-eyes F-003).
        return None


class ClockSkewProbe(Probe):
    """Fails loud when a naive-stamp-minting process is not on UTC ().

    THE DEFECT. A long-lived process keeps the TZ env it started with, so one
    started before the TZ=UTC posture landed mints every naive stamp at an
    offset. The whole fleet compares naive stamps (board `--since`,
    `last_active` staleness, LWW merges), so a behind-clock writer reads as
    OLDER than it is and systematically LOSES last-write-wins races: its newer
    content is discarded as stale, with no error on the losing side. Measured
    2026-07-30 on a peer deployment: a diary entry stamped 03:46:43 in a file
    written at 07:46:43 — exactly UTC-4.

    WHY A FRESH-SUBPROCESS ASSERTION CANNOT FIND THIS, and why this probe is
    shaped the way it is. The watchdog tick runs in a NEW process, which
    inherits the CURRENT environment and is therefore UTC-correct even while
    the long-lived daemon beside it is four hours behind. An assertion that
    only checked its own clock would pass on precisely the box that has the
    bug — the same hand-tested-green trap that left pre-edit-context-gate
    inert for 59 days (.claude/rules/read-before-edit.md Rule 4). So the
    load-bearing reading here is the DAEMON's self-measured `tz_offset_s`,
    not this process's.

    TWO INDEPENDENT NUMBERS, deliberately not derived from each other:
      - daemon `tz_offset_s`   — measured inside the daemon (now() - utc).
      - this process's offset  — measured here, the same way.
    Diffing the daemon's reported stamp against OUR clock would cancel to zero
    whenever both are skewed by the same amount, which is the fleet-wide case
    that matters most.

    A MISSING FIELD IS NOT A PASS. A daemon old enough to predate
    `tz_offset_s` is, by construction, a long-lived process — the exact
    population most likely to be skewed. Reporting that as clean would be a
    vacuous zero, so it emits `clock_posture_unverifiable` instead.

    Fail-open on unreachable: emits nothing and lets DaemonHealthProbe own
    reachability (guard-597).
    """

    name = "clock-skew"
    # 60s sits far above NTP jitter and far below the smallest real TZ offset
    # (15 min = 900s), so it separates "clock drift" from "wrong zone" cleanly.
    THRESHOLD_S = 60

    def __init__(self, ctx: WatchdogContext) -> None:
        super().__init__(ctx)
        self.prev_state: Optional[str] = None  # "clean" | "skewed" | "unverifiable"

    @staticmethod
    def _self_offset_s() -> int:
        now = datetime.now()
        utc = datetime.now(timezone.utc).replace(tzinfo=None)
        return round((now - utc).total_seconds())

    def check(self) -> list[Event]:
        self_off = self._self_offset_s()
        health = daemon_health_json(self.ctx.project_root_path)
        if health is None:
            return []  # unreachable — not our call to make (guard-597)

        daemon_off = health.get("tz_offset_s")
        if daemon_off is None:
            state = "unverifiable"
            payload = {
                "self_offset_s": self_off,
                "daemon_offset_s": None,
                "daemon_pid": health.get("pid"),
                "daemon_uptime_s": health.get("uptime_s"),
                "note": "daemon health has no tz_offset_s — it predates the field, "
                        "so it is a long-lived process whose clock posture cannot be "
                        "confirmed. Absence is NOT a clean reading; restart to verify.",
            }
            summary = (f"{self.name}: clock_posture_unverifiable "
                       f"(daemon pid={health.get('pid')} predates tz_offset_s)")
            event_name = "clock_posture_unverifiable"
            severity = "info"
        elif abs(int(daemon_off)) >= self.THRESHOLD_S or abs(self_off) >= self.THRESHOLD_S:
            state = "skewed"
            # Name the process that is ACTUALLY skewed. A blanket "restart the
            # daemon" is wrong advice in the daemon-clean/self-skewed case, and
            # it is wrong while the payload's own daemon_offset_s reads 0 —
            # exactly the concluding-a-cause-the-fields-contradict shape
            # guard-1955 names. That case is reachable and is the more urgent
            # one: it means the BOX TZ regressed after the daemon started
            # correctly, so every NEW process is now minting skewed stamps
            # while the daemon looks fine (fresh-eyes F-002).
            daemon_bad = abs(int(daemon_off)) >= self.THRESHOLD_S
            self_bad = abs(self_off) >= self.THRESHOLD_S
            if daemon_bad and self_bad:
                who = "both the daemon and this process"
                remedy = ("the BOX TZ posture is wrong, not just one process: fix "
                          "TZ=UTC at the environment/settings level, then restart "
                          "the daemon AND the agent session")
            elif daemon_bad:
                who = "the daemon"
                remedy = ("restart the daemon so it inherits TZ=UTC — the code is "
                          "correct, the process env is stale (same class as "
                          "guard-559 / rb-2022; no edit will fix it)")
            else:
                who = "this watchdog process (the daemon is clean)"
                remedy = ("the daemon is on UTC but freshly-spawned processes are "
                          "NOT — the box TZ regressed AFTER the daemon started. Fix "
                          "TZ=UTC in the environment; restarting the daemon would "
                          "make things WORSE by moving it onto the wrong zone too")
            payload = {
                "self_offset_s": self_off,
                "daemon_offset_s": int(daemon_off),
                "threshold_s": self.THRESHOLD_S,
                "skewed_side": ("both" if (daemon_bad and self_bad)
                                else "daemon" if daemon_bad else "self"),
                "daemon_pid": health.get("pid"),
                "daemon_uptime_s": health.get("uptime_s"),
                "daemon_naive_now": health.get("naive_now"),
                "remedy": remedy,
            }
            summary = (f"{self.name}: clock_skew_detected in {who} — "
                       f"daemon={daemon_off}s self={self_off}s "
                       f"(threshold {self.THRESHOLD_S}s) — naive stamps LOSE LWW races")
            event_name = "clock_skew_detected"
            severity = "critical"
        else:
            state = "clean"
            payload = {"self_offset_s": self_off, "daemon_offset_s": int(daemon_off)}
            # event_name/summary for this branch depend on what we are arriving
            # FROM, which is not known until the dedup step below resolves `was`.
            summary = ""
            event_name = ""
            severity = "info"

        # State-deduped: emit only on transition, so a standing skew does not
        # spam every tick but a NEW one is never missed. "clean" emits only as
        # a recovery from a prior non-clean state.
        if state == self.prev_state:
            return []
        was = self.prev_state
        self.prev_state = state
        if state == "clean" and was is None:
            return []

        if state == "clean":
            # Distinguish the two ways of arriving at clean. Emitting
            # `clock_skew_cleared` out of `unverifiable` asserts that a skew was
            # detected and then fixed, when none was ever measured — a signal
            # whose NAME carries semantics the observation does not support
            # (guard-1008). The prev_state payload disambiguated it, but the
            # event name and summary line are what a log reader sees first, and
            # the arrival from `unverifiable` is the COMMON case: it is what any
            # daemon predating tz_offset_s emits on its first post-restart tick
            # (fresh-eyes F-001).
            if was == "unverifiable":
                event_name = "clock_posture_verified"
                summary = (f"{self.name}: clock_posture_verified — daemon now reports "
                           f"tz_offset_s (daemon={daemon_off}s self={self_off}s); no "
                           f"skew was ever measured, the posture was merely unreadable")
            else:
                event_name = "clock_skew_cleared"
                summary = (f"{self.name}: clock_skew_cleared "
                           f"(daemon={daemon_off}s self={self_off}s)")

        return [Event(probe=self.name, event=event_name, severity=severity,
                      payload={**payload, "prev_state": was}, summary=summary)]

    def to_dict(self) -> dict:
        return {"prev_state": self.prev_state}

    def from_dict(self, state: dict) -> None:
        if state:
            self.prev_state = state.get("prev_state")


def _mem_headroom_threshold() -> float:
    """Fraction of MemTotal at which a single agent process is reported.
    Override with AGENT_WATCHDOG_MEM_PCT (integer percent, 1-100)."""
    raw = os.environ.get("AGENT_WATCHDOG_MEM_PCT", "").strip()
    if raw:
        try:
            v = float(raw)
            if 0 < v <= 100:
                return v / 100.0
        except ValueError:
            pass
    return 0.60


def _mem_total_kb() -> Optional[int]:
    """MemTotal in kB, or None where /proc/meminfo is absent/unreadable."""
    txt = read_text_safe(Path("/proc/meminfo"))
    if not txt:
        return None
    for line in txt.splitlines():
        if line.startswith("MemTotal:"):
            parts = line.split()
            if len(parts) >= 2 and parts[1].isdigit():
                return int(parts[1])
    return None


def _mem_available_kb() -> Optional[int]:
    """MemAvailable in kB, or None where /proc/meminfo is absent/unreadable.

    The HOST-TRUTH half of this probe. Inside an LXC/LXD container without
    lxcfs, /proc/meminfo reports the HOST's memory, so this reading reflects
    real host pressure even though `_claude_rss_kb` below can only enumerate
    this container's OWN pid namespace. That asymmetry is exactly what made
    the single-process signal blind on a container host — see the probe
    docstring's SECOND INCIDENT.
    """
    txt = read_text_safe(Path("/proc/meminfo"))
    if not txt:
        return None
    for line in txt.splitlines():
        if line.startswith("MemAvailable:"):
            parts = line.split()
            if len(parts) >= 2 and parts[1].isdigit():
                return int(parts[1])
    return None


def _mem_avail_floor() -> float:
    """Fraction of MemTotal below which FREE memory is reported, whoever is
    consuming it. Override with AGENT_WATCHDOG_MEM_AVAIL_PCT (1-100).

    Deliberately low (10%): this is the "about to have real trouble" line, not
    a capacity-planning line, and it must not compete for attention with the
    disk advisory that fires at a benign 80%.
    """
    raw = os.environ.get("AGENT_WATCHDOG_MEM_AVAIL_PCT", "").strip()
    if raw:
        try:
            v = float(raw)
            if 0 < v <= 100:
                return v / 100.0
        except ValueError:
            pass
    return 0.10


def _swap_kb() -> tuple[Optional[int], Optional[int]]:
    """(SwapTotal, SwapFree) in kB, or (None, None) where unreadable.

    THE EARLIEST SIGNAL IN THE CHAIN, and the one the 2026-08-22 zakbox1
    incident proved nothing was watching. Swap fills BEFORE MemAvailable
    moves: at the moment that box was unreachable with load 306-364, a
    contemporaneous reading called RAM healthy at 38/62 GiB while swap was
    94% consumed. Both were true. Sustained swap pressure means the kernel is
    paging to disk, and pages under reclaim are uninterruptible I/O, so the
    D-state task count — which Linux counts in load average — explodes while
    CPU looks unremarkable. That is what starves sshd's fork and drops
    tailscaled off the control plane.
    """
    txt = read_text_safe(Path("/proc/meminfo"))
    if not txt:
        return (None, None)
    total = free = None
    for line in txt.splitlines():
        for key, setter in (("SwapTotal:", "t"), ("SwapFree:", "f")):
            if line.startswith(key):
                parts = line.split()
                if len(parts) >= 2 and parts[1].isdigit():
                    if setter == "t":
                        total = int(parts[1])
                    else:
                        free = int(parts[1])
    return (total, free)


def _swap_floor() -> float:
    """Fraction of SwapTotal below which FREE swap is reported. Override with
    AGENT_WATCHDOG_SWAP_FREE_PCT (1-100).

    25% by default: routine Linux swap use is normal and must not alarm, but
    three quarters consumed means the kernel has already pushed out what it
    easily can and is working for the rest.
    """
    raw = os.environ.get("AGENT_WATCHDOG_SWAP_FREE_PCT", "").strip()
    if raw:
        try:
            v = float(raw)
            if 0 < v <= 100:
                return v / 100.0
        except ValueError:
            pass
    return 0.25


def _notify_decision_needed(subject: str, message: str, *,
                            allow_duplicate: Optional[str] = None) -> dict:
    """Best-effort human alert through the FRAMEWORK notification chokepoint.

    The decision-needed mail path, shared by MemoryHeadroomProbe (via the
    `_notify_critical_memory` name below) and PeerLivenessProbe; it and
    `_notify_requested_alert` both send through `_run_notify_user`. Routes via
    notify-user.sh, which resolves the domain's transport slot -- core never
    names an address or a transport (domain-free-examples.md, guard-945).

    Each caller's box-local alert state is the ONLY thing standing between this
    call and a per-tick mail loop: notify_dispatch's duplicate gate fingerprints
    the first 400 chars of the body, so a body whose head changes every tick
    never matches; and the category is decision-needed, which is always sent.
    Until 2026-09-02 the memory dedup rode the per-agent tick state, which is
    mirrored across boxes and re-armed on every cross-box tick -- measured
    1,696 emails in four days.

    `allow_duplicate` is the deliberate override for a RE-alert whose body head
    is identical to an earlier send by design (PeerLivenessProbe re-pages the
    same frozen episode after its re-alert window): it is forwarded verbatim as
    notify-user.sh's `--allow-duplicate '<what is new>'` and recorded in the
    outreach ledger. Never pass it on a first send.

    FAIL-OPEN, always: a watchdog that dies because email is down is worse
    than the condition it was reporting. Every failure mode is captured into
    the returned dict and folded into the event payload instead of raised.

    INERT UNDER PYTEST unless AGENT_WATCHDOG_NOTIFY_ALLOW_PYTEST is set. The
    induced-pressure tests monkeypatch _mem_total_kb/_claude_rss_kb and then
    call check() for real, so without this every suite run MAILS A HUMAN a
    fixture payload (pid 4242, 7.0/8.0 GiB, 87.5%) describing a machine that
    exists nowhere. Measured 2026-09-04 (g-115-8955): 6,042 outreach rows
    across 12 boxes, ONE distinct mem_total_gib. Sibling _box_state_path()
    already refuses under pytest for the same reason -- which is also WHY this
    never self-limited: with no box-state to load, self.over is False on every
    fresh probe, so the hysteresis that would gate a real episode re-fires on
    every run (on a fleet box: 144 rows, median gap 1.0s).
    Same PYTEST_CURRENT_TEST chokepoint as the daemon-spawn refusal
    (g-115-3329) and the _gate_log suppression (g-248-102). Emitter-side by
    guard-1041: a test-side stub alone fixes only the tests that exist today.
    """
    # decision-needed, NOT blocker. Verified by dry-run: the routing gate
    # SUPPRESSES 'blocker' as "a status report the fleet can handle itself"
    # and re-routes it to the findings board -- the same silent fate this
    # whole notification exists to escape. 'decision-needed' is an
    # ALWAYS_SEND category, and it is the honest one: the fleet cannot add
    # RAM, restart a dead peer's terminal, or reboot a host, so a human
    # genuinely has to decide.
    argv = ["--category", "decision-needed", "--subject", subject, "--message", message]
    if allow_duplicate:
        argv += ["--allow-duplicate", str(allow_duplicate)]
    return _run_notify_user(argv)


def _notify_requested_alert(subject: str, message: str, *, in_reply_to: str,
                            what_is_new: str) -> dict:
    """An alert the user ASKED for, sent as category `reply` ().

    The routing gate holds back status mail (the owner asked on 2026-08-10 for
    no mail the fleet can handle itself), and a request for an alert is the
    exception: `reply` is the ALWAYS_SEND category for answering a person, and
    notify-user.sh requires it to cite the request (`in_reply_to`), which is
    what stops it being a way around that gate. The outreach dedup compares
    subjects and body heads over a week, so a later alert reads as a duplicate
    (rc 4); each alert here carries rows that are new, so rc 4 is answered ONCE
    with `--allow-duplicate` naming them, and never on the first attempt.
    """
    argv = ["--category", "reply", "--subject", subject, "--message", message,
            "--in-reply-to", in_reply_to]
    result = _run_notify_user(argv)
    if result.get("rc") == 4:
        result = _run_notify_user(argv + ["--allow-duplicate", what_is_new])
        result["duplicate_retried"] = True
    return result


def _run_notify_user(argv: list) -> dict:
    """Run notify-user.sh with `argv`: the shared, fail-open half of every mail
    path in this file, inert under pytest (see _notify_decision_needed)."""
    if os.environ.get("PYTEST_CURRENT_TEST") and not os.environ.get(
            "AGENT_WATCHDOG_NOTIFY_ALLOW_PYTEST"):
        return {"sent": False, "reason": "suppressed under pytest"}
    try:
        from _runtime_bash import bash_cmd
        script = Path(__file__).resolve().parent / "notify-user.sh"
        if not script.is_file():
            return {"sent": False, "reason": "notify-user.sh absent"}
        # bash_cmd resolves BASH explicitly (guard-580: a bare "bash" argv[0]
        # reaches the System32 WSL stub on win32 and can HANG FOREVER -- the
        # worst possible failure for an alert path) and passes the script via
        # as_posix (guard-581: bash strips the backslashes of a str(WindowsPath)
        # and silently resolves a nonexistent file).
        proc = subprocess.run(
            bash_cmd(script, *argv),
            capture_output=True, text=True, timeout=60,
        )
        # 0 sent | 3 suppressed (re-routed to board) | 4 duplicate |
        # 5 no transport | 6 transport failed -- all are outcomes, not crashes.
        return {"sent": proc.returncode == 0, "rc": proc.returncode,
                "detail": (proc.stderr or proc.stdout or "").strip()[:300]}
    except Exception as exc:  # noqa: BLE001 - fail-open by contract
        return {"sent": False, "reason": f"{type(exc).__name__}: {exc}"[:200]}


def _notify_critical_memory(subject: str, message: str) -> dict:
    """MemoryHeadroomProbe's alert. The name is kept because the probe and its
    tests bind to it; the mechanism is the shared chokepoint above."""
    return _notify_decision_needed(subject, message)


def _claude_rss_kb() -> list[tuple[int, str, int]]:
    """(pid, comm, VmRSS_kB) for each live Claude Code process.

    Linux-only by construction: returns [] wherever /proc is absent, so a
    Windows or macOS box fails OPEN rather than emitting a false reading.
    Matches both comm spellings seen in the g-115-4699 OOM record on WSL2
    ('claude.exe' for the victim, 'claude' for a sibling).
    """
    proc = Path("/proc")
    if not proc.is_dir():
        return []
    out: list[tuple[int, str, int]] = []
    try:
        entries = list(proc.iterdir())
    except OSError:
        return []
    for entry in entries:
        if not entry.name.isdigit():
            continue
        comm = (read_text_safe(entry / "comm") or "").strip()
        if comm not in ("claude", "claude.exe"):
            continue
        for line in (read_text_safe(entry / "status") or "").splitlines():
            if line.startswith("VmRSS:"):
                parts = line.split()
                if len(parts) >= 2 and parts[1].isdigit():
                    out.append((int(entry.name), comm, int(parts[1])))
                break
    return out


class MemoryHeadroomProbe(Probe):
    """Fires BEFORE the OOM killer rather than after it ().

    THE INCIDENT. 2026-08-02T14:41:13, hostname laptop-host, uname -r
    6.6.87.2-microsoft-standard-WSL2. A Claude Code process that had run 6.5
    days held 6.06 GiB anon-rss on a 7.7 GiB box — 88.6% of all resident
    process memory in the kernel's own victim table. A global OOM fired
    (CONSTRAINT_NONE) and the kernel selected that process precisely BECAUSE
    it was the largest. systemd then marked foxtrot-tmux.service failed
    (OOMPolicy=stop, Restart=no) and restarted nothing, so the agent stayed
    dead ~76 minutes until a human reopened it.

    WHY THIS SIGNAL, AND WHY IT HAS TO BE THIS ONE. Every liveness defense the
    loop already carries — the ScheduleWakeup deadman pair, the SessionStart
    recovery-gate, the stop-hook BLOCK — executes INSIDE the Claude Code
    process. Once that process is gone, all of them are gone with it, so by
    construction none can recover it. The only defense that can act is one
    that fires while the process is still alive. RSS-as-a-fraction-of-MemTotal
    is that signal: it rises monotonically enough over a long session to give
    days of warning, and it is readable in two file reads with no daemon.

    WHY NOT oom_score_adj, which is the obvious first idea. Measured from the
    same victim table: every process OTHER than Claude summed to 0.78 GiB. So
    de-prioritising Claude as an OOM victim only makes the kernel kill all of
    that instead and then OOM again moments later, having freed under a
    gigabyte. Protecting the victim does not create headroom. Ending the
    session does — which is why this probe reports rather than re-nices.

    SECOND INCIDENT (2026-08-22, zakbox1, Ubuntu 24.04.4, 6.8.0-137-generic,
    ~64 GiB, ~17 LXD containers). `Out of memory: Killed process 279635
    (claude.exe) total-vm:25473820kB`, preceded by ~55 minutes of tasks
    blocked >368s in D state; tailscaled and ayoai-fleet-sweep.service both
    died, the host stayed pingable, and sshd accepted TCP without ever
    reaching its banner. The probe above did NOT fire, and could not have:
    it measured `max(per-process RSS) / MemTotal` against a 60% floor, so on
    a 64 GiB box ONE process had to reach ~38 GiB. Ten containers at ~6 GiB
    each sum to a fatal 60 GiB while every individual reading is ~9% — and
    worse, each container enumerates only its OWN pid namespace while
    /proc/meminfo reports the WHOLE HOST, so the numerator is container-local
    and the denominator host-wide. Every container independently concluded it
    was fine. The design was correct for the single-agent 7.7 GiB box it was
    born on, where one process IS the whole population, and silently wrong
    the moment it moved to a multi-tenant host.

    So the probe now carries TWO independent triggers and fires on either:
      - `largest_process` — the original signal, unchanged.
      - `host_available`  — MemAvailable below a floor, whoever is consuming
        it. Namespace-independent, catches non-Claude consumers, and needs no
        process enumeration, so it survives the blindness above.

    Advisory by contract: it emits an event and never mutates state. The
    remedy (a deliberate /stop + /start rotation, or a per-container memory
    limit) belongs to a human or to a later goal, not to a probe running
    inside the process it is measuring.
    """

    name = "memory-headroom"

    # Re-alert cadence while the box STAYS over: one human email per episode,
    # then at most one every REALERT window. Override (seconds, > 0) with
    # AGENT_WATCHDOG_MEM_REALERT_SECONDS.
    REALERT_ENV = "AGENT_WATCHDOG_MEM_REALERT_SECONDS"
    REALERT_DEFAULT_SECONDS = 6 * 3600
    BOX_STATE_NAME = "watchdog-memory-alert.json"

    def __init__(self, ctx: WatchdogContext) -> None:
        super().__init__(ctx)
        self.over = False
        self._last_alert_ts: Optional[float] = None
        self._load_box_state()

    # ── box-local alert state ────────────────────────────────────────────────
    # Memory pressure is a property of the BOX, but tick state is persisted
    # per AGENT (watchdog-prev-state.json under agents/<agent>/session/), and
    # that directory is mirrored across boxes. An agent whose Bodies tick on
    # two hosts alternates the file between over=True (the starved host) and
    # over=False (the healthy one), so the "emit once per episode" dedup
    # re-armed on nearly every tick. Measured 2026-09-02 (outreach ledger):
    # 1,696 "Memory pressure on <box>" decision-needed emails in four days
    # (662 / 392 / 252 / 390), 332 of one day's from a single agent, and the
    # user's real mail was buried under them. The alert state therefore lives
    # in core/logs/ (box-local, never synced) and is keyed by nothing but the
    # box. Fail-open at every step: an unreadable or unwritable state file
    # degrades to the in-process behaviour, never to a crash.
    #
    # Under pytest the file is NOT written unless BOX_STATE_DIR_ENV points at
    # a directory: the probe tests build their context on the REAL project
    # root (a tmp root does not carry the worker-shaped state they need), so
    # an induced-pressure test would otherwise stamp over=True into the live
    # box's file and silence a genuine alert for a whole re-alert window.
    # Same shape as the daemon-spawn refusal under PYTEST_CURRENT_TEST
    # (): a test that wants the file says where, loudly.
    BOX_STATE_DIR_ENV = "AGENT_WATCHDOG_BOX_STATE_DIR"

    def _box_state_path(self) -> Optional[Path]:
        override = os.environ.get(self.BOX_STATE_DIR_ENV, "").strip()
        if override:
            return Path(override) / self.BOX_STATE_NAME
        if os.environ.get("PYTEST_CURRENT_TEST"):
            return None
        root = getattr(self.ctx, "project_root_path", None)
        if root is None:
            return None
        return Path(root) / "core" / "logs" / self.BOX_STATE_NAME

    def _load_box_state(self) -> None:
        path = self._box_state_path()
        if path is None:
            return
        try:
            with open(path, "r", encoding="utf-8") as f:
                st = json.load(f) or {}
            self.over = bool(st.get("over", False))
            ts = st.get("last_alert_ts")
            self._last_alert_ts = float(ts) if isinstance(ts, (int, float)) else None
        except (OSError, ValueError, TypeError):
            return

    def _save_box_state(self, triggers: list) -> None:
        path = self._box_state_path()
        if path is None:
            return
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(path.suffix + ".tmp")
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"over": self.over, "last_alert_ts": self._last_alert_ts,
                           "triggers": triggers, "box": _box_id()}, f)
            os.replace(tmp, path)
        except OSError:
            return

    @classmethod
    def _realert_seconds(cls) -> float:
        raw = os.environ.get(cls.REALERT_ENV, "").strip()
        if raw:
            try:
                v = float(raw)
                if v > 0:
                    return v
            except ValueError:
                pass
        return float(cls.REALERT_DEFAULT_SECONDS)

    def _realert_due(self, now: float) -> bool:
        # An episode with no stamp (state restored from an older writer) is
        # NOT due: unknown must fail towards silence, since silence is bounded
        # by the recovery transition and noise is bounded by nothing.
        if self._last_alert_ts is None:
            return False
        return (now - self._last_alert_ts) >= self._realert_seconds()

    def check(self) -> list[Event]:
        total_kb = _mem_total_kb()
        if not total_kb:
            return []  # not Linux, or /proc unreadable — fail open
        procs = _claude_rss_kb()
        avail_kb = _mem_available_kb()
        # NOTE: no early return on an empty `procs`. A container that can see
        # NO claude process is precisely the pid-namespace case the second
        # incident turned on — the host can still be starved, and MemAvailable
        # is readable from inside. Bail only when NEITHER signal is available.
        swap_total_kb, swap_free_kb = _swap_kb()
        if not procs and avail_kb is None and not swap_total_kb:
            return []  # nothing measurable — fail open

        threshold = _mem_headroom_threshold()
        floor = _mem_avail_floor()
        swap_floor = _swap_floor()

        pid: Optional[int] = None
        comm: Optional[str] = None
        rss_kb = 0
        frac = 0.0
        if procs:
            pid, comm, rss_kb = max(procs, key=lambda r: r[2])
            frac = rss_kb / float(total_kb)
        rss_total_kb = sum(r[2] for r in procs)
        avail_frac = (avail_kb / float(total_kb)) if avail_kb is not None else None

        # A box with swap disabled (SwapTotal 0) must never register as
        # "no swap free" -- that is not pressure, it is a configuration.
        swap_free_frac = (swap_free_kb / float(swap_total_kb)
                          if swap_total_kb and swap_free_kb is not None else None)

        triggers = []
        if procs and frac >= threshold:
            triggers.append("largest_process")
        if avail_frac is not None and avail_frac < floor:
            triggers.append("host_available")
        if swap_free_frac is not None and swap_free_frac < swap_floor:
            triggers.append("swap_exhausted")

        payload = {
            "pid": pid,
            "comm": comm,
            "rss_kb": rss_kb,
            "rss_gib": round(rss_kb / 1048576.0, 2),
            "mem_total_kb": total_kb,
            "mem_total_gib": round(total_kb / 1048576.0, 2),
            "pct_of_memtotal": round(frac * 100.0, 1),
            "threshold_pct": round(threshold * 100.0, 1),
            "claude_process_count": len(procs),
            # Aggregate, not just the max: N sibling agents each individually
            # under threshold are what actually exhausts a multi-tenant host.
            "claude_rss_total_kb": rss_total_kb,
            "claude_rss_total_gib": round(rss_total_kb / 1048576.0, 2),
            "mem_available_kb": avail_kb,
            "mem_available_gib": (None if avail_kb is None
                                  else round(avail_kb / 1048576.0, 2)),
            "pct_available": (None if avail_frac is None
                              else round(avail_frac * 100.0, 1)),
            "avail_floor_pct": round(floor * 100.0, 1),
            "swap_total_kb": swap_total_kb,
            "swap_free_kb": swap_free_kb,
            "pct_swap_free": (None if swap_free_frac is None
                              else round(swap_free_frac * 100.0, 1)),
            "swap_floor_pct": round(swap_floor * 100.0, 1),
            "triggers": triggers,
        }

        now = time.time()
        # First tick over = a new episode; still over after the re-alert window
        # = remind. Everything in between is silent: the ledger already holds
        # the alert, and a second email teaches the reader to ignore the first.
        realert = bool(triggers and self.over and self._realert_due(now))
        if triggers and (not self.over or realert):
            self.over = True
            self._last_alert_ts = now
            payload["realert"] = realert
            if "swap_exhausted" in triggers:
                why = (f"swap {payload['pct_swap_free']}% free "
                       f"(floor {payload['swap_floor_pct']}%) — the kernel is "
                       f"paging to disk; sustained swap pressure shows up as "
                       f"D-state tasks and a load-average spike, NOT as low "
                       f"RAM. Host has {payload['pct_available']}% available")
            elif "host_available" in triggers:
                why = (f"host has {payload['mem_available_gib']} GiB available "
                       f"= {payload['pct_available']}% of "
                       f"{payload['mem_total_gib']} GiB "
                       f"(floor {payload['avail_floor_pct']}%); "
                       f"{payload['claude_process_count']} visible agent "
                       f"process(es) hold {payload['claude_rss_total_gib']} GiB")
            else:
                why = (f"{comm} pid {pid} at {payload['rss_gib']} GiB = "
                       f"{payload['pct_of_memtotal']}% of "
                       f"{payload['mem_total_gib']} GiB "
                       f"(threshold {payload['threshold_pct']}%)")
            summary = (f"{self.name}: memory_pressure [{'+'.join(triggers)}] — "
                       f"{why}. An OOM kill selects the largest process and "
                       f"NOTHING restarts it (g-115-4699) — rotate the "
                       f"session, and cap per-container memory on a shared "
                       f"host (2026-08-22 zakbox1).")
            # Reach a human. This probe logged to a box-local jsonl and nothing
            # else, which is why the 2026-08-22 escalation was invisible until
            # someone walked to the console.
            try:
                payload["notified"] = _notify_critical_memory(
                    f"Memory pressure on {_box_id()}: {'+'.join(triggers)}",
                    summary + "\n\n" + json.dumps(payload, indent=2, default=str),
                )
            except Exception as exc:  # noqa: BLE001 - fail-open at BOTH layers
                # _notify_critical_memory swallows its own failures, so reaching
                # here means the notifier itself was replaced or is broken in a
                # way it could not catch. The tick still has to finish: a
                # watchdog that dies because mail is down is strictly worse than
                # the condition it was trying to report.
                payload["notified"] = {
                    "sent": False,
                    "reason": f"{type(exc).__name__}: {exc}"[:200],
                }
            self._save_box_state(triggers)
            return [Event(
                probe=self.name, event="memory_pressure", severity="critical",
                payload=payload, include_processes=True, summary=summary,
            )]

        # Hysteresis: only clear once well back under, so a reading parked at
        # the boundary cannot flap a critical event every tick. BOTH signals
        # must have recovered — an unreadable one cannot veto the recovery.
        proc_recovered = frac < threshold * 0.9
        avail_recovered = avail_frac is None or avail_frac > floor * 1.1
        swap_recovered = swap_free_frac is None or swap_free_frac > swap_floor * 1.1
        if (self.over and not triggers and proc_recovered and avail_recovered
                and swap_recovered):
            self.over = False
            self._save_box_state([])
            return [Event(
                probe=self.name, event="memory_pressure_cleared", severity="info",
                payload=payload,
                summary=(f"{self.name}: memory_pressure_cleared — "
                         f"{payload['pct_of_memtotal']}% of MemTotal, "
                         f"{payload['pct_available']}% available"),
            )]

        return []

    def to_dict(self) -> dict:
        return {"over": self.over, "last_alert_ts": self._last_alert_ts}

    def from_dict(self, state: dict) -> None:
        # The per-agent tick state is mirrored across boxes and cannot describe
        # THIS box's memory; the box-local file (loaded in __init__) is the
        # truth wherever it exists. Honour the per-agent value only where no
        # box-local store is available (a context without a project root).
        if state and self._box_state_path() is None:
            self.over = bool(state.get("over", False))
            ts = state.get("last_alert_ts")
            self._last_alert_ts = float(ts) if isinstance(ts, (int, float)) else None


# ─────────────────────────────────────────────────────────────────────────────
# GitDriftProbe — per-box git divergence + carrier depth + host capacity
# ─────────────────────────────────────────────────────────────────────────────

_GIT_DRIFT_ENV = {
    "ahead_threshold": "GIT_DRIFT_AHEAD",
    "ahead_high_multiple": "GIT_DRIFT_AHEAD_HIGH_MULTIPLE",
    "behind_threshold": "GIT_DRIFT_BEHIND",
    "unconsumed_threshold": "GIT_DRIFT_UNCONSUMED",
    "disk_used_pct_threshold": "GIT_DRIFT_DISK_PCT",
    "disk_free_floor_gib": "GIT_DRIFT_DISK_FREE_GIB",
    "fetch_throttle_minutes": "GIT_DRIFT_FETCH_THROTTLE_MIN",
    "ticks_to_file": "GIT_DRIFT_TICKS_TO_FILE",
    "clear_ratio": "GIT_DRIFT_CLEAR_RATIO",
    "ticks_to_revalidate": "GIT_DRIFT_TICKS_TO_REVALIDATE",
    "goal_gone_ticks": "GIT_DRIFT_GOAL_GONE_TICKS",
}


def _git_drift_config() -> dict:
    """Read the `git_drift` block from aspirations.yaml; env overrides win.

    guard-308: a probe's defaults must REFERENCE the source of truth, never
    restate it. The literals below are a last-resort floor for a corrupt or
    missing config file, not a second copy of the policy — every one of them
    is the same value the YAML carries, and the YAML is what documents WHY.
    """
    cfg: dict = {}
    try:
        cfg_path = Path(__file__).resolve().parent.parent / "config" / "aspirations.yaml"
        with cfg_path.open(encoding="utf-8") as f:
            cfg = ((_safe_load(f) or {}).get("git_drift") or {})
    except Exception:  # noqa: BLE001 — a config read must never kill the tick
        cfg = {}
    out = {
        "ahead_threshold": 25,
        "ahead_high_multiple": 2,
        "behind_threshold": 500,
        "unconsumed_threshold": 100,
        "disk_used_pct_threshold": 80,
        "disk_free_floor_gib": 15,
        "fetch_throttle_minutes": 30,
        "ticks_to_file": 2,
        "clear_ratio": 0.8,
        # Re-validation interval for the `fired` latch below. GitDriftProbe
        # takes its thresholds from THIS config dict (env-overridable,
        # per-box tunable), so the interval is a config key here rather
        # than the class constant MirrorWedgeProbe uses — same defect,
        # each fix matching its own probe's idiom. Value matches the twin's
        # WEDGED_TICKS_TO_REVALIDATE so the two probes re-file on one cadence.
        "ticks_to_revalidate": 50,
        # : how many consecutive ticks of "fired but the covering
        # goal is no longer open" before the latch lets a re-file through.
        # Measured 2026-12-14 on a fleet box: behind=1492 on 12-09 with no
        # drift goal — the fired latch had suppressed re-filing while the
        # goal was closed elsewhere, and ticks_to_revalidate=50 made the
        # recovery slower than the divergence. 0 = re-file on the next tick.
        "goal_gone_ticks": 0,
    }
    for key in out:
        val = cfg.get(key)
        if isinstance(val, (int, float)) and val >= 0:
            out[key] = val
        raw = os.environ.get(_GIT_DRIFT_ENV[key], "").strip()
        if raw:
            try:
                parsed = float(raw) if "." in raw else int(raw)
            except ValueError:
                continue
            # The SAME >= 0 guard the config path uses. Without it an env typo
            # like GIT_DRIFT_AHEAD=-5 parses cleanly and makes every metric
            # breach forever — a sign error is the one malformed value that does
            # NOT look malformed, so it is the one that reaches production.
            if parsed >= 0:
                out[key] = parsed
    return out


def _git(root: Path, *args: str, timeout: float = 20.0) -> tuple[int, str, str]:
    """Run one git command in `root`. Never raises; a failure is (rc, '', err)."""
    try:
        proc = subprocess.run(
            ["git", "-C", str(root), *args],
            capture_output=True, text=True, timeout=timeout,
        )
        return proc.returncode, (proc.stdout or "").strip(), (proc.stderr or "").strip()
    except Exception as e:  # noqa: BLE001 — includes TimeoutExpired and FileNotFoundError
        return 127, "", f"{type(e).__name__}: {e}"


def _disk_used_pct(path: Path) -> Optional[float]:
    """Host filesystem usage as `df` reports Use%, or None if unreadable.

    df's Use% is used/(used+avail) — it EXCLUDES root-reserved blocks, so it
    runs a few points HIGHER than used/total and is both the number a human
    sees and the more conservative of the two (2026-08-14: 92% vs 88%).
    shutil.disk_usage is used rather than shelling out to df because guard-326
    requires a probe to be implementable on every platform the fleet runs —
    df is absent on Windows, /proc is absent on macOS, and this call is neither.
    """
    try:
        usage = shutil.disk_usage(str(path))
    except Exception:  # noqa: BLE001
        return None
    denom = usage.used + usage.free
    if denom <= 0:
        return None
    return round(100.0 * usage.used / denom, 1)


def _disk_free_gib(path: Path) -> Optional[float]:
    """Free space in GiB, or None if unreadable.

    The SCALE half of the disk breach. A percentage is scale-blind, and that is
    not a theoretical complaint: on 2026-08-22 a 905 GiB volume at 81% used --
    169 GiB free, entirely healthy -- filed five HIGH `Investigate` goals in one
    hour across four containers. Nobody actioned them, correctly, because they
    were noise; and the noise was running while the box was actually dying of
    something else. An alert that cries wolf trains its reader to ignore it.
    """
    try:
        usage = shutil.disk_usage(str(path))
    except Exception:  # noqa: BLE001
        return None
    return round(usage.free / (1024.0 ** 3), 1)


def _host_drive_free_gib(mount: str = "/mnt/c") -> Optional[float]:
    """Free GiB of the Windows drive mounted at `mount` (), or None.

    On a WSL host the drive that holds the WSL disk file bounds how far the WSL
    disk can grow, and `_disk_free_gib(root)` measures the INSIDE of that file, so
    it can read 22x more room than the drive has. None means "not measured": the
    mount is absent, is not a mounted populated drive (statvfs on an empty
    directory answers for the WSL root, a plausible number about the wrong disk),
    or statvfs failed or reported a zero size. Same gate as the doctor's
    probe_host_disk, which warns under the same 15 GiB (DOCTOR_C_FREE_FLOOR_GB).
    """
    try:
        if not (os.path.ismount(mount) and os.listdir(mount)):
            return None
        st = os.statvfs(mount)
    except Exception:  # noqa: BLE001
        return None
    if st.f_blocks * st.f_frsize <= 0:
        return None
    return round(st.f_bavail * st.f_frsize / (1024.0 ** 3), 1)


def _live_body_sids(world_dir) -> Optional[set]:
    """SIDs of Bodies the fleet currently reports as live, or None if unreadable.

    Source is team-state `in_flight_bodies`, the same store worker-ref-consume.sh
    consults before it will retire a carrier ref. None means "could not tell" and
    the caller must SKIP the carrier axis rather than assume — counting a CLOSED
    body's ref is the false positive the first draft of g-115-6128 fell into
    (that history is frozen by design, not unconsumed work).
    """
    try:
        import _team_state
        rows = _team_state.load_rows(world_dir) or {}
    except Exception:  # noqa: BLE001
        return None
    sids = set()
    for row in rows.values():
        if not isinstance(row, dict):
            continue
        for sid, body in (row.get("in_flight_bodies") or {}).items():
            if isinstance(body, dict) and sid:
                sids.add(str(sid))
    return sids


# : iteration-push.sh's dirty-tree self-heal commits, and nothing else,
# carry this subject shape: every `_heal_msg` template there reads
# `chore(<self>): pre-merge ... (iteration-push self-heal, ...)`. A git BASIC
# regex for `--grep`. It is also the one the filed goal prints for a reader to
# re-run, so the probe and its re-measure command cannot disagree.
_SELF_HEAL_SUBJECT_GREP = r"^chore([^)]*): pre-merge .*iteration-push self-heal"


class GitDriftProbe(Probe):
    """Per-box git divergence, carrier-ref depth, and host disk ().

    THE GAP. Until 2026-08-14 nothing monitored any of these three, and every
    divergence measured on 2026-08-13 was found the same way — an operator asked
    a question. One box forked at 342 ahead since 2026-08-08; a second box accumulated 223
    main-bound commits in 3 days; a third box sat DORMANT 163 behind (0 ahead, 0 dirty,
    so no launch and no loop ever fired a heal path; 163 is under the behind limit
    since 2026-12-27, aspirations.yaml says why). The companion metric is here
    for the same reason and not as scope creep: zakbox1 reached 90% of 905G with
    450G of policy-retained .history payload, and was exactly as invisible. One
    `shutil.disk_usage` call closes it while the probe is already running per-box.

    WHY ALL THREE IN ONE PROBE. They share the only expensive thing — the
    throttled fetch — and they share a single question: "is this box's work
    reaching, or able to reach, everyone else?" Splitting them would triple the
    per-tick fetch cost to report one condition each.

    THE CARRIER AXIS IS LIVENESS-GATED, and that gate is the whole correctness
    argument for it. `refs/workers/<agent>/<sid>` belongs to a Body; when that
    Body closes, its ref is frozen HISTORY, not outstanding work. Counting closed
    refs is the false positive g-115-6128's first draft fell into, so an
    unreadable liveness source SKIPS the axis (payload records why) rather than
    guessing. Absence of signal is not health — but here the fail-open direction
    is silence, because the alternative is a standing false alarm on every box.

    THE AHEAD AXIS COUNTS WORK, NOT BOOKKEEPING (g-115-13951). A worker Body runs
    `iteration-push --no-push`, so its box never publishes the shared branch, and
    raw `ahead` there grows by one integration merge per pass plus a self-heal
    commit for the churn that merge would otherwise refuse over. Measured
    2026-11-05 on one worker box: ahead 56 = 36 merges + 20 self-heal + 0 work
    commits, made over 41 h (28 of them in the last 24), and the tree diff from the
    merge base was two per-agent ledger files. `ahead` is therefore the non-merge
    commits that are not iteration-push self-heal commits (`_unlanded_ahead`) and
    the payload keeps the old count as `ahead_raw`. A box that really forks still
    counts: its commits are work.

    ADVISORY BY CONTRACT. It emits an event, files ONE deduped Investigate goal,
    and posts once to the findings board. It never pushes, never merges, never
    prunes. The remedies (push the branch, consume the carrier, reclaim disk) are
    deliberate acts with their own goals — g-306-284 owns the consume cadence.

    THE GOAL IT FILES IS A LEASE, SO IT HAS A RELEASE PATH (guard-3419). Dedup
    keyed on open-goal existence suppresses re-filing for as long as the goal is
    open, which means a dedup with no close silently disables the detector
    forever. `_close_drift_goal` retires the goal as `skipped` once every metric
    is back at or below its clear mark — never `completed`, because no investigation
    happened; the condition resolved. MirrorWedgeProbe learned this the
    expensive way (three goals open at 7, 14 and 17 days) and this probe inherits
    the fix rather than the defect.
    """

    name = "git-drift"

    def __init__(self, ctx: WatchdogContext) -> None:
        super().__init__(ctx)
        self.consecutive_breach = 0
        self.fired = False
        # The band ("HIGH"/"MEDIUM") the open goal was filed or raised at, None
        # when unknown; a later HIGH reading over "MEDIUM" raises it in place.
        self.filed_priority: Optional[str] = None
        # The carrier sid whose FLEET lease this box filed or deduped against
        # (), so the clear path can retire it by its exact key.
        self.fleet_sid: Optional[str] = None
        self.last_fetch_ts = 0.0
        # : True when BOTH fetches of the last fetch tick exited 0, so
        # refs/workers mirrors origin (the second one prunes) and origin/main is
        # current. Read only on the tick that fetched; not persisted.
        self.fetch_ok = False
        # Where this box's commits actually GO when `remote.origin.pushurl`
        # points somewhere other than the fetch URL: {"url": masked, "tip": sha}
        # resolved on the fetch cadence, or None when pushes go to origin itself.
        self.push_basis: Optional[dict] = None
        # : consecutive ticks the fired latch held a covering goal
        # that no longer exists in the queue. Reset to 0 on clear or when the
        # goal is open again.
        self.goal_gone_streak: int = 0

    # ---- measurement -----------------------------------------------------

    def _maybe_fetch(self, root: Path, cfg: dict) -> bool:
        """Throttled fetch of origin/main + the worker-ref namespace.

        Returns True when a fetch ran THIS tick. The tick runs every iteration
        and this is its only network I/O, so the throttle is what keeps the
        probe off the loop's critical path; between fetches the counts come from
        the last-known remote refs and the payload says so (stale_basis).
        """
        throttle_s = float(cfg["fetch_throttle_minutes"]) * 60.0
        now = time.time()
        if throttle_s > 0 and (now - self.last_fetch_ts) < throttle_s:
            return False
        self.last_fetch_ts = now
        rc_main = _git(root, "fetch", "--quiet", "origin", "main", timeout=30.0)[0]
        rc_refs = _git(root, "fetch", "--quiet", "--prune", "origin",
                       "+refs/workers/*:refs/workers/*", timeout=45.0)[0]
        self.fetch_ok = rc_main == 0 and rc_refs == 0
        self.push_basis = self._resolve_push_basis(root)
        return True

    def _resolve_push_basis(self, root: Path) -> Optional[dict]:
        """The tip of `main` at `remote.origin.pushurl`, when one is configured.

        `ahead` answers "is this box's work reaching everyone else?", and the
        answer lives at the URL the box PUSHES to. A deployment whose origin is
        a read-only upstream pushes elsewhere (measured 2026-08-30, coach:
        `url` = the staging repo it pulls from, `pushurl` = the box-local bare
        repo every commit lands in — HEAD was 0 ahead of that tip and 52 ahead
        of the fetch ref, so the probe fired on 28 consecutive ticks against
        work that had been delivered on every one of them). Same cadence as the
        fetch, so it adds no per-tick I/O. None = pushes go to the fetch URL.
        An unreachable pushurl is recorded, not guessed around: the caller
        falls back to the fetch ref and says so in the payload.
        """
        rc, pushurl, _ = _git(root, "config", "--get", "remote.origin.pushurl")
        pushurl = pushurl.strip()
        if rc != 0 or not pushurl:
            return None
        masked = re.sub(r"://[^/@]+@", "://***@", pushurl)
        rc, out, err = _git(root, "ls-remote", "--quiet", "--heads", pushurl, "main",
                            timeout=30.0)
        tip = out.split()[0] if rc == 0 and out.split() else None
        return {"url": masked, "tip": tip,
                "error": None if tip else (err[:160] or f"ls-remote rc={rc}")}

    def _ahead_behind(self, root: Path) -> dict:
        rc, out, err = _git(root, "rev-list", "--left-right", "--count",
                            "origin/main...HEAD")
        if rc != 0:
            return {"ahead": None, "behind": None, "ahead_basis": "origin/main",
                    "error": err[:160] or f"rc={rc}"}
        try:
            behind, ahead = (int(x) for x in out.split())
        except (ValueError, TypeError):
            return {"ahead": None, "behind": None, "ahead_basis": "origin/main",
                    "error": f"unparseable rev-list output: {out!r}"}
        basis = "origin/main"
        base = "origin/main"
        note = None
        pb = self.push_basis
        if pb:
            if pb.get("tip"):
                rc2, cnt, err2 = _git(root, "rev-list", "--count", f"{pb['tip']}..HEAD")
                if rc2 == 0 and cnt.isdigit():
                    ahead, basis, base = int(cnt), f"pushurl:{pb['url']}", pb["tip"]
                else:
                    note = (f"pushurl tip {pb['tip'][:12]} not usable locally "
                            f"({err2[:80] or f'rc={rc2}'}); ahead measured against origin/main")
            else:
                note = (f"pushurl {pb['url']} unreachable ({pb.get('error')}); "
                        f"ahead measured against origin/main")
        # : `ahead` is the work commits; the raw count rides along.
        ahead_raw = ahead
        work = self._unlanded_ahead(root, base)
        if work is None:
            note = "; ".join(filter(None, (
                note, "work-commit count unreadable; raw ahead used")))
        else:
            ahead = work
        return {"ahead": ahead, "ahead_raw": ahead_raw, "behind": behind,
                "ahead_basis": basis, "error": note}

    def _unlanded_ahead(self, root: Path, base: str) -> Optional[int]:
        """Work commits ahead of `base`: non-merge, and not iteration-push's own
        pre-merge self-heal commits (g-115-13951; the class docstring has the
        measurement). `git cherry` is no substitute: a self-heal commit has no
        patch-equivalent upstream either (rb-11701). None = unreadable, and the
        caller falls back to the raw count, the direction that keeps the alarm
        audible."""
        return self._work_commits(root, f"{base}..HEAD")

    def _work_commits(self, root: Path, rng: str) -> Optional[int]:
        """Work commits in `rng`: non-merge, and not iteration-push's own
        pre-merge self-heal commits (g-115-13951; the class docstring has the
        measurement). The ONE count both thresholded axes use — ahead (g-115-13951)
        and carrier depth (g-378-18314, which measured raw 96 against a work depth
        of 1 on one live carrier). `git cherry` is no substitute: a self-heal commit
        has no patch-equivalent upstream either (rb-11701). None = unreadable, and
        the caller falls back to the raw count, the direction that keeps the alarm
        audible. `rng` is the FULL rev-list range (`origin/main..HEAD` for the ahead
        axis, `origin/main..<carrier ref>` for the carrier axis); the ahead axis
        builds it from its base."""
        rc, cnt, _ = _git(root, "rev-list", "--count", "--no-merges", "--invert-grep",
                          "--grep", _SELF_HEAL_SUBJECT_GREP, rng)
        return int(cnt) if rc == 0 and cnt.isdigit() else None

    def _carrier_depths(self, root: Path) -> dict:
        # Local import, matching MirrorWedgeProbe: WORLD_DIR's module-level bind
        # sits inside a try/except, so a failed _paths import leaves the NAME
        # undefined rather than None — importing here turns that into a caught
        # ImportError and a clean SKIP instead of a NameError mid-probe.
        try:
            from _paths import WORLD_DIR as _world
        except Exception:  # noqa: BLE001
            _world = None
        live = _live_body_sids(_world) if _world is not None else None
        if live is None:
            return {"skipped": True,
                    "reason": "team-state in_flight_bodies unreadable — carrier "
                              "axis skipped rather than counting closed-body refs",
                    "refs": [], "max_unconsumed": None}
        rc, out, _ = _git(root, "for-each-ref", "--format=%(refname)", "refs/workers/")
        if rc != 0:
            return {"skipped": True, "reason": f"for-each-ref rc={rc}",
                    "refs": [], "max_unconsumed": None}
        refs = []
        for refname in [ln.strip() for ln in out.splitlines() if ln.strip()]:
            parts = refname.split("/")
            sid = parts[-1] if len(parts) >= 4 else ""
            if sid not in live:
                continue  # closed body — frozen history, not unconsumed work
            rc2, cnt, _ = _git(root, "rev-list", "--count", f"origin/main..{refname}")
            if rc2 != 0 or not cnt.isdigit():
                continue
            # : the axis thresholds WORK commits, not raw ones. A live
            # carrier read raw 96 against a work depth of 1 (measured 2026-12-11;
            # churn share 84-99%), so the raw count fired false drift alarms while
            # moving no work. The raw count stays a reported field (unconsumed_raw)
            # so nothing becomes invisible; an unreadable work count falls back to
            # the raw count, the direction that keeps the alarm audible.
            raw = int(cnt)
            work = self._work_commits(root, f"origin/main..{refname}")
            refs.append({"ref": refname, "sid": sid, "agent": parts[-2],
                         "unconsumed": raw if work is None else work,
                         "unconsumed_raw": raw,
                         "unconsumed_work": work})
        return {"skipped": False, "reason": None, "refs": refs,
                "max_unconsumed": max((r["unconsumed"] for r in refs), default=0),
                "max_unconsumed_raw": max((r["unconsumed_raw"] for r in refs),
                                          default=0)}

    # ---- probe -----------------------------------------------------------

    def check(self) -> list[Event]:
        root = self.ctx.project_root_path
        cfg = _git_drift_config()
        rc, _, _ = _git(root, "rev-parse", "--git-dir", timeout=10.0)
        if rc != 0:
            return []  # not a git repo — fail open, nothing to report

        fetched = self._maybe_fetch(root, cfg)
        ab = self._ahead_behind(root)
        carrier = self._carrier_depths(root)
        disk_pct = _disk_used_pct(root)
        disk_free_gib = _disk_free_gib(root)
        host_drive_free_gib = _host_drive_free_gib()

        branch = _git(root, "rev-parse", "--abbrev-ref", "HEAD")[1] or None

        breaches = []
        # : the filed goal's priority. HIGH for a behind or disk
        # breach and for ahead at ahead_high_multiple x the threshold; MEDIUM for
        # the mild ahead band and a carrier-only breach (aspirations.yaml says why).
        high = False
        # : a non-main checkout is the fleet-box shape (a box that sat
        # on a feature branch since 12-07; 1492 behind on 12-09 with no drift
        # goal). The branch is recorded in the payload but was never compared
        # against main, so a box that left main stopped integrating and stopped
        # being flagged. MEDIUM by itself — the behind breach carries the urgency
        # when the box is actually behind; this names the SILENT condition.
        if branch is not None and branch != "main":
            breaches.append(
                f"off-main-branch: checkout is on '{branch}', not main "
                f"(the fleet's integration branch; worker modes integrate "
                f"origin/main since g-378-17867, but an off-main checkout "
                f"means this box's HEAD diverges from what every other box "
                f"reads)")
        if ab["ahead"] is not None and ab["ahead"] > cfg["ahead_threshold"]:
            breaches.append(f"ahead={ab['ahead']} (>{cfg['ahead_threshold']})")
            high = ab["ahead"] >= cfg["ahead_high_multiple"] * cfg["ahead_threshold"]
        if ab["behind"] is not None and ab["behind"] > cfg["behind_threshold"]:
            breaches.append(f"behind={ab['behind']} (>{cfg['behind_threshold']})")
            high = True
        if (carrier["max_unconsumed"] is not None
                and carrier["max_unconsumed"] > cfg["unconsumed_threshold"]):
            breaches.append(f"live-carrier-unconsumed={carrier['max_unconsumed']} "
                            f"(>{cfg['unconsumed_threshold']})")
        # BOTH conditions must hold. Percentage alone is scale-blind (81% of
        # 905 GiB is 169 GiB free -- five false HIGH goals in one hour on
        # 2026-08-22); an absolute floor alone would miss a small volume at 97%
        # where the percentage is the meaningful signal. Requiring both keeps
        # the small-volume protection and drops the large-volume noise.
        # An UNREADABLE free reading does not suppress: it cannot confirm
        # headroom, so the percentage is allowed to speak alone (fail toward
        # alerting, the same direction guard-1448 argues for).
        if (disk_pct is not None and disk_pct > cfg["disk_used_pct_threshold"]
                and (disk_free_gib is None
                     or disk_free_gib < cfg["disk_free_floor_gib"])):
            # Say WHOSE filesystem this is. `shutil.disk_usage` measures the
            # filesystem CONTAINING the path, and on a shared-fs container that
            # is the HOST volume, not the container's own tree -- the docstring
            # on _disk_used_pct has always said "host filesystem" but the breach
            # string did not, and the breach string is what becomes the filed
            # goal's TITLE. Measured 2026-08-19 by omni (ZDS /529) and
            # re-confirmed on a fleet box 2026-08-23 (905G/694G/174G/80%, same device
            # as zakbox1): the LXD pool is shared by 16 containers, and one
            # agent's whole footprint is ~31G. So a goal reading "disk=81.3%"
            # filed into a container's queue is UNDISCHARGEABLE BY CONSTRUCTION:
            # deleting everything the agent owns moves the host 82% -> ~78%,
            # while the goal keeps scoring well on urgency and keeps being
            # selected. Naming the surface in the title is what lets the reader
            # route it instead of attempting it (guard-846).
            #
            # This is the SECOND half of the fix. The floor above stops the
            # large-volume false alarm from firing at all; this stops the ones
            # that DO fire from being mis-routed. Back-ported up from ZDS-Mind
            # during the 2026-08-23 Claude-Mind -> ZDS-Mind promotion reconcile
            # (guard-119): the two deployments fixed the same defect from
            # opposite ends and both halves were worth keeping.
            breaches.append(
                f"host-disk={disk_pct}% with {disk_free_gib}GiB free "
                f"(>{cfg['disk_used_pct_threshold']}% AND "
                f"<{cfg['disk_free_floor_gib']}GiB); filesystem containing "
                f"{root} -- on a shared-fs container this is the HOST volume "
                f"and is not reclaimable from inside)")
            high = True
        # : the Windows drive under a WSL host. Free space alone decides
        # (no percentage half): the floor is the one the doctor warns on, and a drive
        # under it stops the WSL disk file growing, which takes every Body on the host
        # with it. None (no such mount) adds nothing, so other boxes are unchanged.
        if (host_drive_free_gib is not None
                and host_drive_free_gib < cfg["disk_free_floor_gib"]):
            # : the old text said the drive was "not reclaimable from
            # inside WSL" flatly, and part of it IS:  measured on this
            # host class that compact.exe over Windows files older than 7 days
            # (reachable under /mnt/c) raised C: free from 10.6 to 18.7 GiB with
            # nothing deleted (procedure rb-102141). What really needs the user's
            # wsl --shutdown is only the slack inside the WSL disk file itself.
            breaches.append(
                f"host-drive /mnt/c={host_drive_free_gib}GiB free "
                f"(<{cfg['disk_free_floor_gib']}GiB); the Windows drive that bounds "
                f"this box's WSL disk file. Windows files under /mnt/c ARE "
                f"reclaimable from inside WSL (NTFS-compress files older than 7 "
                f"days, rb-102141); only the slack inside the WSL disk file itself "
                f"needs the user's wsl --shutdown")
            high = True

        # Every field a reader needs to act is in the payload, including the
        # ones that explain a SILENCE (guard-1955: a probe whose schema has no
        # field for a cause cannot be used to rule that cause out).
        payload = {
            "agent": self.ctx.agent_name,
            "branch": branch,
            "ahead": ab["ahead"], "ahead_raw": ab.get("ahead_raw"),
            "behind": ab["behind"],
            "ahead_basis": ab.get("ahead_basis"),
            "ahead_behind_error": ab["error"],
            "carrier_refs": carrier["refs"],
            "carrier_max_unconsumed": carrier["max_unconsumed"],
            "carrier_skipped": carrier["skipped"],
            "carrier_skip_reason": carrier["reason"],
            "disk_used_pct": disk_pct,
            "disk_free_gib": disk_free_gib,
            "host_drive_free_gib": host_drive_free_gib,
            "fetched_this_tick": fetched,
            "stale_basis": not fetched,
            "thresholds": cfg,
            "breaches": breaches,
            "priority": "HIGH" if high else "MEDIUM",
            "consecutive_breach": self.consecutive_breach,
        }
        # : the carrier axis is a FLEET-shared quantity (every box reads
        # the same live carriers), so a carrier-ONLY breach files one goal keyed on
        # the deepest carrier instead of one per box. Any ahead, behind or disk
        # breach is box-local and keeps the box lease.
        _deep = max(carrier["refs"], key=lambda r: r["unconsumed"], default=None)
        payload["carrier_only"] = bool(
            breaches and _deep is not None
            and all(b.startswith("live-carrier-unconsumed=") for b in breaches))
        payload["carrier_sid"] = _deep["sid"] if payload["carrier_only"] else None
        payload["carrier_agent"] = _deep.get("agent") if payload["carrier_only"] else None

        # : each fleet lease retires on its OWN carrier, read fresh, so it
        # runs only on a tick whose two fetches both succeeded. Not gated on `fired`
        # (guard-3437): any box that reads the carrier under its clear mark retires it.
        side_events: list[Event] = []
        if fetched and self.fetch_ok:
            swept = self._retire_cleared_fleet_leases(root, cfg)
            payload["fleet_lease_sweep"] = swept
            if swept.get("closed"):
                side_events.append(Event(
                    probe=self.name, event="git_drift_fleet_lease_retired",
                    severity="info", payload=dict(payload),
                    summary=(f"git drift: fleet carrier lease(s) retired, each one's own "
                             f"carrier gone or under its clear mark ({swept.get('detail')})")))

        # : the box-pinned goal is THIS box's lease and its remedy is
        # box-local; only the reducer's consume cadence lowers the fleet-wide carrier.
        # The box goal closed only when every axis, the carrier included, was under its
        # clear mark, so a clean box kept it open while any carrier stayed deep and its
        # Bodies claimed and handed it back with nothing to do. Retire it once this
        # box's own axes are clear; a carrier breach is the fleet lease's. Not gated
        # on `fired` (guard-3437): a box goal from an earlier episode must close too.
        ratio = cfg["clear_ratio"]
        box_clear = (branch == "main"
                     and all(b.startswith("live-carrier-unconsumed=") for b in breaches)
                     and ab["ahead"] is not None and ab["behind"] is not None
                     and ab["ahead"] <= cfg["ahead_threshold"] * ratio
                     and ab["behind"] <= cfg["behind_threshold"] * ratio)
        if (box_clear and carrier["max_unconsumed"] is not None
                and carrier["max_unconsumed"] > cfg["unconsumed_threshold"] * ratio):
            retired = self._close_box_goal(payload)
            payload["box_goal_closed"] = retired
            if retired.get("closed"):
                side_events.append(Event(
                    probe=self.name, event="git_drift_box_cleared", severity="info",
                    payload=dict(payload),
                    summary=(f"git drift: every box-local metric is back at or below its "
                             f"clear mark, so the box goal is retired; the fleet carrier "
                             f"depth ({carrier['max_unconsumed']}) stays with the fleet "
                             f"lease ({retired.get('detail')})")))

        if breaches:
            self.consecutive_breach += 1
            payload["consecutive_breach"] = self.consecutive_breach
            # `fired` is written ONLY in the cleared branch below, so while a
            # breach PERSISTS it never takes the negative — a latch by
            # guard-4870's definition. Once fired, if the covering goal is
            # closed (or never landed) while the breach continues, the box is
            # breached + un-goaled + UN-REFILEABLE, because `not self.fired`
            # short-circuits BEFORE _file_drift_goal's own dedup can run. A
            # latched detector has silently stopped detecting, which is worse
            # than an absent one: the fleet reads the quiet as health.
            # Re-validate on a cadence so a persistent breach can re-file.
            _revalidate = cfg.get("ticks_to_revalidate") or 0
            # : a reading that crosses from the MEDIUM band into HIGH
            # re-opens the latch once, so the filer's dedup branch raises the
            # open goal in place instead of it waiting for re-validation.
            _band_rose = payload["priority"] == "HIGH" and self.filed_priority == "MEDIUM"
            # : the covering goal can be CLOSED by something other
            # than this probe's clear path (a human retiring it, the selector's
            # own triage, a fleet-wide cleanup). The fired latch then suppressed
            # re-filing for as long as ticks_to_revalidate took, and on a fleet
            # box (behind=1492 on 12-09, no drift goal) that suppression
            # outlasted the divergence itself. Check the lease directly: once
            # the goal this latch is holding has gone, the latch must let a
            # re-file through on the next tick (goal_gone_ticks, default 0).
            if self.fired:
                if self._covering_goal_open(payload):
                    self.goal_gone_streak = 0
                else:
                    self.goal_gone_streak += 1
                payload["covering_goal_open"] = (self.goal_gone_streak == 0)
                if (self.goal_gone_streak
                        and self.goal_gone_streak >= cfg["goal_gone_ticks"]):
                    self.fired = False
                    self.filed_priority = None
            if self.consecutive_breach >= cfg["ticks_to_file"] and (
                    not self.fired or _band_rose
                    or (_revalidate and self.consecutive_breach % _revalidate == 0)
            ):
                goal = self._file_drift_goal(payload)
                # Mark fired only when the goal LANDED or an open one already
                # covers this box; a genuine filing failure retries next tick
                # rather than losing the episode (the  lesson).
                if goal.get("filed") or goal.get("dedup"):
                    self.fired = True
                    if payload["carrier_only"]:
                        self.fleet_sid = payload["carrier_sid"]
                    if not goal.get("raise_failed"):
                        self.filed_priority = payload["priority"]
                payload["goal"] = goal
                # A carrier-only breach under an already-open fleet lease was
                # announced by whichever box filed it: the other boxes posting the
                # same finding is the 14-posts-from-13-boxes noise ().
                if not (payload["carrier_only"] and goal.get("dedup")):
                    payload["board"] = self._post_board_alert(payload, goal)
                return side_events + [Event(
                    probe=self.name, event="git_drift", severity="critical",
                    payload=payload,
                    summary=(f"{self.name}: {self.ctx.agent_name}'s box breached "
                             f"{len(breaches)} threshold(s) on "
                             f"{self.consecutive_breach} consecutive ticks — "
                             f"{'; '.join(breaches)} "
                             f"({goal.get('goal_id') or goal.get('error')})"),
                )]
            return side_events

        # : the clear mark. Under every threshold but still above
        # threshold x clear_ratio on ahead, behind or live-carrier depth, the
        # streak restarts and the open goal and the latch are kept, so a box
        # hovering at a threshold does not close and re-file at each crossing.
        if any(v is not None and v > cfg[t] * ratio
               for v, t in ((ab["ahead"], "ahead_threshold"),
                            (ab["behind"], "behind_threshold"),
                            (carrier["max_unconsumed"], "unconsumed_threshold"))):
            self.consecutive_breach = 0
            return side_events

        cleared = self._close_drift_goal()
        self.fleet_sid = None
        self.consecutive_breach = 0
        was_fired = self.fired
        self.fired = False
        self.filed_priority = None
        self.goal_gone_streak = 0
        if was_fired or cleared.get("closed"):
            payload["closed"] = cleared
            return side_events + [Event(
                probe=self.name, event="git_drift_cleared", severity="info",
                payload=payload,
                summary=("git drift cleared — every metric back at or below its clear mark"
                         + (f" ({cleared.get('detail')})" if cleared.get("detail") else "")),
            )]
        return side_events

    # ---- escalation ------------------------------------------------------

    # Fleet-scoped lease for a carrier-only breach (): one goal per
    # deepest live carrier, whichever box saw it first.
    _CARRIER_SIGNAL_PREFIX = "investigate:git-drift-carrier-"
    # The sid tail of a fleet lease key, whole (rb-4012): a 36-char session uuid or
    # a 32-char hex id, the two shapes refs/workers/<agent>/<sid> carried 2026-12-16.
    _CARRIER_SID_RE = re.compile(r"[0-9a-f][0-9a-f-]{7,63}")

    def _origin_signal(self, payload: Optional[dict] = None) -> str:
        if payload and payload.get("carrier_only") and payload.get("carrier_sid"):
            return f"{self._CARRIER_SIGNAL_PREFIX}{payload['carrier_sid']}"
        # BOX-scoped, like MirrorWedgeProbe's: the drift is box-local state and
        # the remedy (push, consume, reclaim disk) must run ON this box, so a
        # box-agnostic key would let box A's open goal mask box B's divergence.
        #
        # This probe inherited BOTH the agent-name-as-box-proxy shape AND the
        # comment above from MirrorWedgeProbe, so it carried the identical
        #  defect: `agent_name` is os.environ MIND_AGENT and nothing
        # more, which stopped being a box proxy the moment one agent could run
        # two Bodies on two boxes. Fixed here in the same change, because a
        # fleet-wide assumption fixed in one of its two homes is the shape that
        # reads as fixed while still being live.
        return (f"investigate:git-drift-detected-"
                f"{self.ctx.agent_name}-on-{_box_id()}")

    def _covering_goal_open(self, payload: Optional[dict] = None) -> bool:
        """True if an open goal still covers this tick's drift signal.

        g-378-17867: the fired latch can outlast the goal it was holding when
        that goal is closed by something other than this probe's clear path
        (a human retiring it, a fleet-wide cleanup, the selector's triage).
        Checking the queue directly lets the latch know when its covering
        goal has gone so a re-file can happen.

        g-378-18904: ask under the key THIS tick's breach would file under. Asked
        about the box key alone, a latch holding a fleet carrier lease read "gone"
        on every tick and re-ran the filer's dedup; a clean box now hands its
        carrier breach to that lease, so that would be every clean box.
        """
        origin_signal = self._origin_signal(payload)
        try:
            from _paths import WORLD_DIR
            import importlib
            pf = importlib.import_module("pointer_freshness")
            # strict: open_goal_exists alone reads an unreadable queue as "no goal",
            # which released the latch, and the re-file's dedup is just as blind.
            return bool(pf.open_goal_exists(origin_signal, WORLD_DIR,
                                             self.ctx.agent_dir, strict=True))
        except Exception:  # noqa: BLE001 — fail-open to "open" so the latch
                              # does not re-file on a queue read failure
            return True

    def _file_drift_goal(self, payload: dict) -> dict:
        """File one deduped Investigate goal. Fail-open ({filed: False, error})."""
        origin_signal = self._origin_signal(payload)
        fleet_lease = bool(payload.get("carrier_only") and payload.get("carrier_sid"))
        # The title names the BOX, as MirrorWedgeProbe's does (): the
        # lease is one per box, and box-less titles read 8 boxes as 8 duplicates
        # of one goal (). Outside the try, per _box_id()'s contract.
        box = _box_id()
        try:
            from _paths import WORLD_DIR
            import importlib
            pf = importlib.import_module("pointer_freshness")
            if pf.open_goal_exists(origin_signal, WORLD_DIR, self.ctx.agent_dir):
                out = {"filed": False, "dedup": True, "goal_id": None,
                       "error": "open goal exists (dedup)"}
                # : a HIGH reading raises this box's open goal in
                # place rather than filing a twin. A payload with no grade
                # (a caller that predates it) raises nothing.
                if payload.get("priority") == "HIGH":
                    from _runtime_bash import BASH as _bash
                    raised, failed = [], []
                    for g in pf.open_goal_records(origin_signal, WORLD_DIR,
                                                  self.ctx.agent_dir):
                        gid = g.get("id")
                        if not gid or g.get("priority") == "HIGH":
                            continue
                        proc = subprocess.run(
                            [_bash, "core/scripts/aspirations-update-goal.sh", gid,
                             "priority", "HIGH", "--source", g.get("_source", "world")],
                            capture_output=True, text=True,
                            cwd=str(self.ctx.project_root_path), timeout=60,
                        )
                        (raised if proc.returncode == 0 else failed).append(gid)
                    out.update({"goal_id": raised[0] if raised else None,
                                "raised": raised, "raise_failed": failed})
                return out
            # : print BOTH counts per ref — the work count the axis
            # thresholds and the raw count it reports — so a reader re-measuring
            # from the filed goal sees the decomposition (raw = merges + self-heal
            # + work) instead of hand-deriving it.
            refs = "; ".join(
                f"{r['ref']} ({r['unconsumed']} work"
                + (f", {r['unconsumed_raw']} raw"
                   if r.get("unconsumed_raw") is not None
                   and r["unconsumed_raw"] != r["unconsumed"] else "")
                + " unconsumed)"
                for r in payload.get("carrier_refs") or []) or "none live"
            # : the remedy depends on WHO reads it. A worker Body never
            # publishes the shared branch (its loop runs `iteration-push --no-push`),
            # so "push the shared branch" handed it a step it must not take and the
            # goal was claimed and released unstarted, pass after pass.
            if is_worker_body():
                remedy = (
                    "`ahead` counts work commits only (merges and iteration-push "
                    "self-heal commits are excluded) and a WORKER Body never publishes "
                    "the shared branch: land them by pushing its carrier ref "
                    "(`bash core/scripts/iteration-push.sh --push-worker-ref`) for the "
                    "reducer to consume; merge origin/main for `behind`; carrier depth "
                    "is the reducer's `worker-ref-consume.sh` cadence (g-306-284), "
                    "never a worker's act; reclaim disk for capacity. ")
            else:
                remedy = (
                    "push the shared branch for `ahead`; merge origin/main for "
                    "`behind`; `bash core/scripts/worker-ref-consume.sh` for carrier "
                    "depth (cadence owner g-306-284); reclaim disk for capacity. ")
            raw = payload.get("ahead_raw")
            ahead_txt = (f"{payload['ahead']} work commit(s) (raw {raw}, merges and "
                         f"self-heal commits included)"
                         if raw is not None and raw != payload["ahead"]
                         else f"{payload['ahead']}")
            body = {
                "title": (f"Investigate: fleet-wide worker carrier ref "
                          f"{payload['carrier_agent']}/{payload['carrier_sid'][:8]} is "
                          f"unconsumed — {'; '.join(payload['breaches'])} "
                          f"(first seen on [{box}])"
                          if fleet_lease else
                          f"Investigate: git/capacity drift on {self.ctx.agent_name}'s box "
                          f"[{box}] — {'; '.join(payload['breaches'])}"),
                "priority": payload.get("priority") or "HIGH",
                "participants": ["agent"],
                "description": (
                    f"agent-watchdog GitDriftProbe on {self.ctx.agent_name}'s box "
                    f"[{box}] breached threshold on {payload['consecutive_breach']} consecutive "
                    f"ticks: {'; '.join(payload['breaches'])}. "
                    f"branch={payload['branch']} ahead={ahead_txt} "
                    f"behind={payload['behind']} disk_used={payload['disk_used_pct']}% "
                    f"live-carrier-refs: {refs}. "
                    f"Counts are {'FRESH (fetched this tick)' if payload['fetched_this_tick'] else 'from the LAST-KNOWN remote ref (no fetch this tick — throttled)'}. "
                    + (f"FLEET-SCOPED: every box reads the same live carriers, so this "
                       f"one goal covers the carrier for all of them; the remedy is "
                       f"the reducer's `worker-ref-consume.sh` cadence (g-306-284), "
                       f"not a box-local act. "
                       if fleet_lease else
                       f"REMEDY IS BOX-LOCAL and belongs to whoever runs on this box: "
                       f"{remedy}")
                    # Re-measure with the counters themselves. Neither watchdog flag
                    # is a re-measure: --once only snapshots RunningSidProbe, and
                    # --tick prints nothing while this probe is latched (a worker's
                    # run shows only its role banner). A command that returns
                    # silence reads as "condition gone".
                    + f"Re-measure with `git fetch -q origin main && git rev-list "
                    f"--left-right --count origin/main...HEAD` (behind, then raw "
                    f"ahead) and `git rev-list --count --no-merges --invert-grep "
                    f"--grep='{_SELF_HEAL_SUBJECT_GREP}' origin/main..HEAD` (the "
                    f"work-commit count this probe thresholds; the push "
                    f"destination's tip replaces origin/main when "
                    f"remote.origin.pushurl is set) before acting — this "
                    f"goal is a SNAPSHOT and the probe retires it automatically "
                    f"once every metric is back at or below its clear mark "
                    f"(git_drift.clear_ratio x threshold). "
                    f"Auto-filed by GitDriftProbe (g-115-6128)."
                ),
                "category": "framework-infrastructure",
                "origin_signal": origin_signal,
                # Box-scoped repair must reach the box that can perform it
                # (the  lesson MirrorWedgeProbe carries). A fleet lease
                # names the carrier's OWN agent, not the box that filed it.
                "intended_agent": (payload["carrier_agent"] if fleet_lease
                                   else self.ctx.agent_name),
            }
            # : same declared-surface stamp as the wedge filer —
            # this goal's category (framework-infrastructure) trips a pin's
            # out-of-lane column, and only the named agent's box can run the
            # remedy. None leaves the goal unstamped (guard-2201). A fleet lease
            # is not box-local, so it carries no stamp and no host pin.
            surface = (None if fleet_lease
                       else _lane_pin_box_local_surface(self.ctx.agent_name, WORLD_DIR))
            if surface:
                body["work_surface"] = surface
            # : `intended_agent` names the AGENT, and one agent runs
            # Bodies on many boxes, so any of them claimed this goal and held it
            # for hours (4 cross-box holds on 2026-11-02, the longest 7.8 h) though
            # only this box can run the remedy. The pin is a structured
            # precondition, so the selector drops the goal from every other box's
            # candidates (collect_candidates and collect_blocked alike). An
            # unresolved identity names no box: file unpinned, as before.
            if box != "unknown" and not fleet_lease:
                body["verification"] = {"preconditions": [
                    {"id": f"pc-host-{box}", "type": "host_is", "host": box,
                     "box_local": True}]}
            from _runtime_bash import BASH as _bash
            _override_reason = (
                "GitDriftProbe owns exact box-scoped dedup via "
                "open_goal_exists(origin_signal) plus a close path; the "
                "goal-dup-gate's keyword check false-positives on the generic "
                "git/drift/push tokens that every fleet-git goal shares.")
            proc = subprocess.run(
                [_bash, "core/scripts/aspirations-add-goal.sh", ESCALATION_ASP,
                 "--source", ESCALATION_SOURCE,
                 "--override-duplication", _override_reason],
                input=json.dumps(body, ensure_ascii=True),
                capture_output=True, text=True,
                cwd=str(self.ctx.project_root_path), timeout=60,
            )
            if proc.returncode != 0:
                return {"filed": False, "goal_id": None,
                        "error": (proc.stderr or proc.stdout or "non-zero exit").strip()[:200]}
            try:
                goal_id = json.loads(proc.stdout).get("id")
            except (json.JSONDecodeError, AttributeError):
                goal_id = None
            return {"filed": True, "goal_id": goal_id, "error": None}
        except Exception as e:  # noqa: BLE001 — filing must not kill the event
            return {"filed": False, "goal_id": None, "error": f"{type(e).__name__}: {e}"}

    def _post_board_alert(self, payload: dict, goal: dict) -> dict:
        """One findings post per episode — the FLEET-visible half.

        Not redundant with the goal: the goal carries intended_agent=<this
        agent> so the box that can fix it sees it, which is exactly what keeps
        it OFF every partner's selector. Divergence on this box is a fact
        partners need (they read origin/main too), and the board is where
        cross-box awareness lives.
        """
        try:
            from _runtime_bash import BASH as _bash
            text = (f"GitDriftProbe: {self.ctx.agent_name}'s box [{_box_id()}] breached "
                    f"{'; '.join(payload['breaches'])} on "
                    f"{payload['consecutive_breach']} consecutive watchdog ticks. "
                    f"branch={payload['branch']} ahead={payload['ahead']} "
                    f"behind={payload['behind']} disk={payload['disk_used_pct']}% "
                    f"live-carrier-max-unconsumed={payload['carrier_max_unconsumed']}. "
                    f"Goal: {goal.get('goal_id') or goal.get('error')}. "
                    f"Remedy is box-local (g-115-6128).")
            proc = subprocess.run(
                [_bash, "core/scripts/board-post.sh", "--channel", "findings",
                 "--type", "finding",
                 "--tags", f"git-drift,{self.ctx.agent_name},auto-probe"],
                input=text, capture_output=True, text=True,
                cwd=str(self.ctx.project_root_path), timeout=60,
            )
            if proc.returncode != 0:
                return {"posted": False,
                        "error": (proc.stderr or proc.stdout or "non-zero exit").strip()[:160]}
            return {"posted": True, "msg_id": (proc.stdout or "").strip()[:64]}
        except Exception as e:  # noqa: BLE001
            return {"posted": False, "error": f"{type(e).__name__}: {e}"}

    def _close_drift_goal(self) -> dict:
        """Release the lease this probe took (guard-3419).

        Two narrowing guards, both deliberate: origin_signal equality means only
        goals THIS probe filed on THIS box can match, and pf.is_retirable
        (pending or candidate, unclaimed) means work someone has started is
        never yanked out from under them (guard-1007 — route via the board
        instead). Closed as `skipped`, never
        `completed`: no investigation happened, the condition resolved.

        Deliberately NOT gated on self.fired. `fired` lives in
        watchdog-prev-state.json, which is box-local and ephemeral — a reset or
        a fresh box zeroes it, and a goal filed by a previous episode would then
        be unclosable by this mechanism forever, which is the same
        filed-never-closed defect one level up.
        """
        signals = [self._origin_signal()]
        # : the fleet carrier lease this box filed or deduped
        # against is retired by its exact key (no second scan on a box that
        # never had one). Every box reads the same refs, so whichever box sees
        # the carrier back under the clear mark retires it.
        if self.fleet_sid:
            signals.append(self._origin_signal(
                {"carrier_only": True, "carrier_sid": self.fleet_sid}))
        return self._retire_drift_goals(signals, (
            "agent-watchdog GitDriftProbe re-measured this box and every "
            "git/capacity metric is back at or below its clear mark, so the drift this "
            "goal was filed for is gone. No investigation was performed — the "
            "condition resolved. The probe is retiring this goal as `skipped`; "
            "if the status still reads open, that write did not land and the "
            "goal is safe to close by hand (g-115-6128)."))

    def _close_box_goal(self, payload: dict) -> dict:
        """Release the BOX lease alone while the fleet carrier stays deep ().

        The same guards as _close_drift_goal (exact box key, retirable only), and
        the fleet lease is never touched here: the carrier is still over its clear
        mark, and that lease is what covers it.
        """
        return self._retire_drift_goals([self._origin_signal()], (
            "agent-watchdog GitDriftProbe re-measured this box: ahead, behind, branch "
            "and disk are all back at or below their clear marks, so the box-local "
            "drift this goal was filed for is gone. Still over its clear mark is the "
            "fleet-wide live-carrier depth (deepest "
            f"{payload.get('carrier_max_unconsumed')} unconsumed), which no act on this "
            "box can lower: while it is over its threshold the probe keeps one "
            f"fleet-scoped goal for it (origin_signal {self._CARRIER_SIGNAL_PREFIX}"
            "<sid>), and the reducer's consume cadence clears it. No investigation was "
            "performed. The probe is retiring this box-pinned goal as `skipped`; if the "
            "status still reads open, that write did not land and the goal is safe to "
            "close by hand (g-378-18904)."))

    def _retire_cleared_fleet_leases(self, root: Path, cfg: dict) -> dict:
        """Retire each open fleet lease whose OWN carrier is gone or under its clear mark.

        A fleet lease covers one carrier, the sid at the end of its key, yet it closed
        only through _close_drift_goal: on a box that remembered that sid, once EVERY
        metric there was clear. While any carrier stayed deep that never ran, and leases
        outlived their carriers (2026-12-16: 4 of the 5 open, two carriers deleted from
        origin and two at 47 and 0 unconsumed, beside one at 195). Each lease now closes
        on the carrier it was filed for, as the box lease does (g-378-18904; this
        sweep: g-378-18930).

        The caller runs this only on a tick whose two fetches succeeded, so refs/workers
        mirrors origin. A lease retires when no ref for its sid exists, or when the
        deepest one is at or below the clear mark. It decides on the ref, never on Body
        liveness, a box-local read (rb-12126), and a depth it cannot read keeps the
        lease. Only a key the filer writes is acted on (guard-3437), and
        _retire_drift_goals closes only retirable goals.
        """
        closed, held, kept, notes = [], [], [], []
        try:
            from _paths import WORLD_DIR
            import importlib
            pf = importlib.import_module("pointer_freshness")
            leases = {}  # sid -> the lease key as stored, which the close then matches
            for g in pf.open_goal_records_with_prefix(
                    self._CARRIER_SIGNAL_PREFIX, WORLD_DIR, self.ctx.agent_dir):
                sid = g["origin_signal"][len(self._CARRIER_SIGNAL_PREFIX):]
                if self._CARRIER_SID_RE.fullmatch(sid):
                    leases[sid] = g["origin_signal"]
            if not leases:
                return {"attempted": False, "detail": None}
            rc, out, err = _git(root, "for-each-ref", "--format=%(refname)", "refs/workers/")
            if rc != 0:
                return {"attempted": False, "detail": f"for-each-ref rc={rc}: {err[:120]}"}
            refs_by_sid: dict = {}
            for refname in (ln.strip() for ln in out.splitlines() if ln.strip()):
                refs_by_sid.setdefault(refname.rsplit("/", 1)[-1], []).append(refname)
            clear_mark = cfg["unconsumed_threshold"] * cfg["clear_ratio"]
            for sid in sorted(leases):
                depths = []
                for refname in refs_by_sid.get(sid, []):
                    rc2, cnt, _ = _git(root, "rev-list", "--count", f"origin/main..{refname}")
                    raw = int(cnt) if rc2 == 0 and cnt.isdigit() else None
                    # : the clear mark reads the SAME work count the
                    # carrier axis thresholds; an unreadable work count falls back
                    # to the raw reading, which keeps the lease (the audible
                    # direction, same as the axis).
                    work = self._work_commits(root, f"origin/main..{refname}")
                    depths.append(raw if work is None else work)
                if None in depths or (depths and max(depths) > clear_mark):
                    kept.append(f"{sid[:8]}="
                                f"{'unreadable' if None in depths else max(depths)}")
                    continue
                reading = (f"its carrier ref holds {max(depths)} commit(s) origin/main does "
                           f"not, at or below the clear mark of {clear_mark:g} "
                           f"(git_drift.unconsumed_threshold x clear_ratio), so the carrier "
                           f"depth this fleet lease was filed for is gone" if depths else
                           "no ref for its carrier sid exists on origin any more, so there "
                           "is no carrier left for this fleet lease to cover")
                res = self._retire_drift_goals([leases[sid]], (
                    "agent-watchdog GitDriftProbe re-read this goal's own carrier after "
                    f"a fetch that pruned refs/workers: {reading}. No investigation was "
                    "performed. The probe is retiring this goal as `skipped`; if the "
                    "status still reads open, that write did not land and the goal is "
                    "safe to close by hand (g-378-18930)."))
                closed += res.get("closed") or []
                held += res.get("held") or []
                if res.get("detail"):
                    notes.append(f"{sid[:8]} {res['detail']}")
        except Exception as e:  # noqa: BLE001 — a sweep failure must not kill the tick
            notes.append(f"error: {type(e).__name__}: {e}")
        notes += [f"kept {k}" for k in kept]
        return {"attempted": True, "closed": closed, "held": held, "kept": kept,
                "detail": "; ".join(notes) or None}

    def _retire_drift_goals(self, signals: list, note: str) -> dict:
        """Close as `skipped` every retirable open goal under one of `signals`."""
        try:
            from _paths import WORLD_DIR
            import importlib
            pf = importlib.import_module("pointer_freshness")
            open_goals = []
            for sig in signals:
                open_goals += pf.open_goal_records(sig, WORLD_DIR, self.ctx.agent_dir)
            if not open_goals:
                return {"attempted": False, "detail": None}
            closed, held = [], []
            from _runtime_bash import BASH as _bash
            for g in open_goals:
                gid = g.get("id")
                if not gid:
                    continue
                if not pf.is_retirable(g):
                    held.append(f"{gid}:{g.get('status')}"
                                f"{'/claimed' if g.get('claimed_by') else ''}")
                    continue
                # The note is stated as an OBSERVATION and written BEFORE the status
                # write, so a partial failure leaves an open goal carrying a TRUE
                # sentence rather than a false claim that it was closed.
                ok = True
                for field, value in _retirement_writes(note):
                    proc = subprocess.run(
                        [_bash, "core/scripts/aspirations-update-goal.sh", gid,
                         field, value, "--source", g.get("_source", "world")],
                        capture_output=True, text=True,
                        cwd=str(self.ctx.project_root_path), timeout=60,
                    )
                    if proc.returncode != 0:
                        held.append(f"{gid}:close-failed")
                        ok = False
                        break
                if ok:
                    closed.append(gid)
            parts = []
            if closed:
                parts.append("closed " + ",".join(closed))
            if held:
                parts.append("held " + ",".join(held))
            return {"attempted": True, "closed": closed, "held": held,
                    "detail": "; ".join(parts) or None}
        except Exception as e:  # noqa: BLE001 — a close failure must not kill the tick
            return {"attempted": True, "closed": [], "held": [],
                    "detail": f"error: {type(e).__name__}: {e}"}

    def to_dict(self) -> dict:
        return {"consecutive_breach": self.consecutive_breach,
                "fired": self.fired,
                "filed_priority": self.filed_priority,
                "fleet_sid": self.fleet_sid,
                "last_fetch_ts": self.last_fetch_ts,
                "push_basis": self.push_basis,
                "goal_gone_streak": self.goal_gone_streak}

    def from_dict(self, state: dict) -> None:
        if isinstance(state, dict):
            self.consecutive_breach = int(state.get("consecutive_breach") or 0)
            self.fired = bool(state.get("fired"))
            fp = state.get("filed_priority")
            self.filed_priority = fp if fp in ("HIGH", "MEDIUM") else None
            fs = state.get("fleet_sid")
            self.fleet_sid = fs if isinstance(fs, str) and fs else None
            try:
                self.last_fetch_ts = float(state.get("last_fetch_ts") or 0.0)
            except (TypeError, ValueError):
                self.last_fetch_ts = 0.0
            pb = state.get("push_basis")
            self.push_basis = pb if isinstance(pb, dict) and pb.get("url") else None
            self.goal_gone_streak = int(state.get("goal_gone_streak") or 0)


# ─────────────────────────────────────────────────────────────────────────────
# SleepChildProbe — a shell under Claude Code that has slept for over an hour ()
# ─────────────────────────────────────────────────────────────────────────────

_SHELL_COMMS = frozenset({"bash", "sh", "dash", "zsh", "ksh"})
_CLAUDE_COMMS = frozenset({"claude", "claude.exe"})
_SLEEP_WORD_RE = re.compile(r"\bsleep\b")
_PROCESS_TABLE_POLL_RE = re.compile(r"\bp(?:grep|kill)\b")


def _sleep_child_threshold() -> float:
    """Seconds a sleep-containing shell child of Claude Code may live before it is
    reported. Override with AGENT_WATCHDOG_SLEEP_CHILD_SECONDS (a positive number)."""
    raw = os.environ.get("AGENT_WATCHDOG_SLEEP_CHILD_SECONDS", "").strip()
    if raw:
        try:
            v = float(raw)
            if math.isfinite(v) and v > 0:  # inf would silently switch the probe off
                return v
        except ValueError:
            pass
    return 3600.0


def _proc_stat_fields(entry: Path) -> Optional[tuple]:
    """(comm, ppid, starttime_in_clock_ticks) from /proc/<pid>/stat, else None. The
    comm sits in parentheses and may hold spaces or parentheses itself, so the split
    is at the LAST ')'; the fields after it are numbered from 3 (state)."""
    text = read_text_safe(entry / "stat")
    if not text:
        return None
    head, sep, tail = text.rpartition(")")
    if not sep:
        return None
    fields = tail.split()
    try:
        return head.partition("(")[2], int(fields[1]), int(fields[19])
    except (IndexError, ValueError):
        return None


def sleep_shell_children_of_claude(proc_root: Path = Path("/proc"), clk_tck: int = 0,
                                   now_boot: Optional[float] = None) -> list[dict]:
    """Shells whose parent is a live Claude Code process and whose command line
    mentions ``sleep``, oldest first: [{pid, ppid, started, age_seconds,
    polls_process_table}].

    THE SHAPE IT EXISTS FOR. The Bash tool's shell carries the whole command text in
    its own command line, so a ``while ...; do sleep 20; done`` that never ends is a
    shell child of claude that keeps ``sleep`` in its argv for as long as it lives
    (a pane wedged 26 h on a self-matching ``pgrep -f`` poll: g-115-3398, guard-1238).
    The stuck pane cannot tick its own watchdog, so the reader is any OTHER Body on
    the same box, which sees the same /proc.

    AGE is counted on CLOCK_BOOTTIME, the clock ``starttime`` in /proc/<pid>/stat is
    counted on. /proc/uptime is NOT that clock inside an LXD container, where lxcfs
    serves the container's uptime: measured on the box that built this probe it ran
    8035 s behind, so every age came out negative.

    Linux-only by construction: no /proc (Windows, macOS) means [] and the probe fails
    OPEN. The command text is never returned, only whether it names pgrep/pkill,
    because a command line can carry anything the agent typed.
    """
    try:
        entries = [e for e in proc_root.iterdir() if e.name.isdigit()]
        if now_boot is None:
            now_boot = time.clock_gettime(time.CLOCK_BOOTTIME)
    except (OSError, AttributeError):
        return []
    if not clk_tck:
        try:
            clk_tck = os.sysconf("SC_CLK_TCK")
        except (ValueError, OSError, AttributeError):
            clk_tck = 100
    stats = {}
    for entry in entries:
        got = _proc_stat_fields(entry)
        if got:
            stats[int(entry.name)] = got
    claude_pids = {pid for pid, (comm, _, _) in stats.items() if comm in _CLAUDE_COMMS}
    out = []
    for pid, (comm, ppid, started) in stats.items():
        if comm not in _SHELL_COMMS or ppid not in claude_pids:
            continue
        try:
            cmdline = (proc_root / str(pid) / "cmdline").read_bytes().replace(b"\0", b" ").decode("utf-8", "replace")
        except OSError:
            continue
        if not _SLEEP_WORD_RE.search(cmdline):
            continue
        out.append({"pid": pid, "ppid": ppid, "started": started,
                    "age_seconds": int(now_boot - started / clk_tck),
                    "polls_process_table": bool(_PROCESS_TABLE_POLL_RE.search(cmdline))})
    return sorted(out, key=lambda r: -r["age_seconds"])


class SleepChildProbe(Probe):
    """Reports a shell child of Claude Code that has had ``sleep`` in its command line
    for longer than the threshold (default 1 h; g-115-3398).

    BOX-LEVEL, so it is in WORKER_SAFE_PROBES: it reads /proc, which every Body on the
    box shares, and the wedged pane cannot tick itself. One event per process (keyed
    by pid + start time and persisted across ticks), so a wedge that lasts a day is
    one report, not one per tick. It reports and never kills: the shell belongs to
    another pane.
    """
    name = "sleep-child"

    def __init__(self, ctx: WatchdogContext) -> None:
        super().__init__(ctx)
        self.reported: dict = {}  # "<pid>:<starttime ticks>" -> age_seconds when first reported

    def check(self) -> list[Event]:
        threshold = _sleep_child_threshold()
        events: list[Event] = []
        live: dict = {}
        for row in sleep_shell_children_of_claude():
            if row["age_seconds"] < threshold:
                continue
            key = "%d:%d" % (row["pid"], row["started"])
            live[key] = self.reported.get(key, row["age_seconds"])
            if key in self.reported:
                continue
            hint = (" and names pgrep/pkill, so it may be polling a pattern that matches its own"
                    " command line (guard-1238)") if row["polls_process_table"] else ""
            events.append(Event(
                probe=self.name, event="sleep_child_wedged", severity="critical",
                payload={"pid": row["pid"], "ppid": row["ppid"], "age_seconds": row["age_seconds"],
                         "threshold_seconds": int(threshold),
                         "polls_process_table": row["polls_process_table"]},
                summary=(f"sleep-child: shell pid {row['pid']} (child of claude pid {row['ppid']}) has run "
                         f"{row['age_seconds'] / 3600.0:.1f} h with `sleep` in its command line{hint}; "
                         f"kill {row['pid']} to release that pane"),
            ))
        self.reported = live
        return events

    def to_dict(self) -> dict:
        return {"reported": self.reported}

    def from_dict(self, state: dict) -> None:
        rep = state.get("reported") if isinstance(state, dict) else None
        self.reported = ({str(k): v for k, v in rep.items() if isinstance(v, (int, float))}
                         if isinstance(rep, dict) else {})


# ─────────────────────────────────────────────────────────────────────────────
# HookExpiryProbe — gating hooks the dispatcher killed or never started ()
# ─────────────────────────────────────────────────────────────────────────────

class HookExpiryProbe(Probe):
    """Reports gating hooks the dispatcher killed for outliving their budget, or could not start, since
    the last tick (g-115-13874).

    A child hook that outlives its own timeout is killed and the call goes on WITHOUT it, so a gate that
    expires FAILS OPEN. core/logs/hook-dispatcher.jsonl is the only record: once a dispatcher pair is
    installed the harness records no timeout at all (it sees one slot finish), so before this probe
    nothing counted them and an installed pair could not be told from a healthy one.

    BOX-LEVEL, so it is in WORKER_SAFE_PROBES: the log is box-local and every Body on the box runs its
    calls through the same dispatcher. The offset into the log is tick state, so only the bytes appended
    since the last tick are read and a row cannot fall between two ticks however far apart they are; the
    first tick only sets the baseline, so this counts expiries going forward. It reports and changes
    nothing.

    WHAT RAISES AN EVENT: a pre-event child that expired or could not start, or a call on which the
    dispatcher ran NO registry hook. A post-event child, a child that exited non-zero and the advisory
    kinds stay in the log (`py -3 core/scripts/hook_dispatch_log.py` reads it). One event per tick,
    however many rows. An unreadable log is one info event per episode, because a reader that cannot read
    must not look like one that found nothing (guard-1753).
    """
    name = "hook-expiry"

    def __init__(self, ctx: WatchdogContext) -> None:
        super().__init__(ctx)
        self.offset = 0
        self.unreadable_reported = False

    def initialize(self) -> None:
        import importlib
        hdl = importlib.import_module("hook_dispatch_log")
        try:
            self.offset = self.ctx.project_root_path.joinpath(*hdl.LOG_REL).stat().st_size
        except OSError:
            self.offset = 0

    def check(self) -> list[Event]:
        import importlib
        hdl = importlib.import_module("hook_dispatch_log")
        log = self.ctx.project_root_path.joinpath(*hdl.LOG_REL)
        rows, _bad, self.offset, status = hdl.read_new(log, self.offset)
        if status == "unreadable":
            if self.unreadable_reported:
                return []
            self.unreadable_reported = True
            return [Event(
                probe=self.name, event="hook_expiry_log_unreadable", severity="info",
                payload={"log": "/".join(hdl.LOG_REL)},
                summary=(f"hook-expiry: {'/'.join(hdl.LOG_REL)} exists and cannot be read, so hooks the "
                         f"dispatcher kills are NOT being counted on this box"),
            )]
        self.unreadable_reported = False
        s = hdl.summarize(rows)
        expired, unstarted = s["gating_children_expired"], s["gating_children_not_started"]
        if not (expired or unstarted or s["whole_registry_skipped"]):
            return []
        parts = [f"{n} expired x{c}" for n, c in sorted(expired.items(), key=lambda kv: -kv[1])[:3]]
        parts += [f"{n} not started x{c}" for n, c in sorted(unstarted.items(), key=lambda kv: -kv[1])[:3]]
        if s["whole_registry_skipped"]:
            parts.append(f"NO registry hook ran on {s['whole_registry_skipped']} call(s)")
        return [Event(
            probe=self.name, event="hook_dispatch_failopen", severity="critical",
            payload={k: s[k] for k in ("rows", "first_ts", "last_ts", "gating_children_expired",
                                       "gating_children_not_started", "whole_registry_skipped",
                                       "calls_that_lost_a_gating_hook")},
            summary=(f"hook-expiry: since the last tick the dispatcher killed or could not run hooks on this "
                     f"box ({'; '.join(parts)}); an expired gate FAILS OPEN, the call ran without it. "
                     f"Read: py -3 core/scripts/hook_dispatch_log.py"),
        )]

    def to_dict(self) -> dict:
        return {"offset": self.offset, "unreadable_reported": self.unreadable_reported}

    def from_dict(self, state: dict) -> None:
        state = state if isinstance(state, dict) else {}
        off = state.get("offset")
        if isinstance(off, int) and not isinstance(off, bool) and off >= 0:
            self.offset = off
        else:
            self.initialize()  # a torn state is a first tick: a replay of the whole log would read as new
        self.unreadable_reported = state.get("unreadable_reported") is True


# ─────────────────────────────────────────────────────────────────────────────
# ReleaseTrainProbe — the release train's time-push trigger ()
# ─────────────────────────────────────────────────────────────────────────────

class ReleaseTrainProbe(Probe):
    """The newest v* tag is >= stale_hours old with framework commits past it.

    THE GAP. promotion-runbook.md "Who cuts, and WHEN" (g-373-82) makes this
    state a FINDING someone must dispose of rather than pass over, and nothing
    surfaced it: measured 2026-09-26, a 38.8h gap went unflagged until a goal
    that needed the cut was picked up through a directive, while two worker
    units before that re-anchored a time floor on a reason the runbook had
    already retired (g-115-11017). Measurement and verdict are
    `_release_train` — the same code `release-train-check.sh` prints, so what a
    reader re-measures is what fired.

    A FLEET-WIDE LEASE KEYED ON THE TAG. The condition lives on origin/main,
    not on a box, so the signal names the stalled tag and no box. The first
    reducer to see the stall files, and the world-queue dedup keeps the rest
    from re-filing. The board post goes out only on an actual filing, so the
    fleet reads one post per stall, not one per reducer.

    Each reducer reads its OWN refs, and the loop's fetch never brings tags, so
    a box that did not cut the newest tag reads the previous one as newest.
    Hence the discipline (g-115-11144):
      - no DUE verdict counts until the basis is refreshed from origin
        (_release_train.measure_with_basis);
      - a lease is released (guard-3419) only once a NEWER tag this basis can
        see has been cut — never the measured tag's lease, never a lease for a
        tag the basis cannot see;
      - a lease someone closed BY HAND holds re-filing of that tag fleet-wide
        for release_train.skip_hold_hours, read from the goal store rather than
        this box's latch, and the next lease quotes the closing note.

    FRONTIER ONLY, REDUCER ONLY. A deployment that is not the frontier does
    not cut releases, so the probe is inert there. It is registered for the
    reducer only (not in WORKER_SAFE_PROBES), and the goal carries
    executable_by_role=reducer, because the cut is made on main and a worker
    Body commits to its carrier ref.

    ADVISORY BY CONTRACT. It never cuts, tags, pushes or promotes: the runbook
    is explicit that time-push is "not an automatic cut". The disposal — cut
    and promote, or close the goal with why not — is a deliberate act. While
    the goal is open, iteration-close.sh prints its in-turn nudge
    (`release-train-check.py --nudge`).
    """

    name = "release-train"

    def __init__(self, ctx: WatchdogContext) -> None:
        super().__init__(ctx)
        self.consecutive_breach = 0
        self.fired = False
        self.fired_tag: Optional[str] = None
        # Why the last tick was quiet (not frontier, not due, unmeasured),
        # persisted so a reader can rule a cause in or out (guard-1955).
        self.last_reason: Optional[str] = None

    def check(self) -> list[Event]:
        import _release_train as rt
        try:
            from _paths import WORLD_DIR as _world
        except Exception:  # noqa: BLE001
            _world = None
        role = rt.self_role(_world)
        if role != "frontier":
            self.last_reason = f"not this deployment's train (self_role={role!r})"
            return []
        cfg = rt.config()
        m = rt.measure_with_basis(self.ctx.project_root_path, rt.framework_paths(),
                                  cfg["stale_hours"])
        verdict = rt.decide(m, cfg["stale_hours"])
        self.last_reason = verdict["reason"]
        if m.get("error"):
            return []  # unmeasured, a failed basis refresh included: file nothing, retire nothing
        open_goals = rt.open_release_goals(_world, self.ctx.agent_dir)
        superseded = rt.superseded_leases(open_goals, m.get("tags_merged") or [])
        newer_cut = f"a newer tag, {m['newest_tag']}, has been cut since this goal was filed"
        payload = {
            "agent": self.ctx.agent_name,
            "newest_tag": m["newest_tag"], "tag_created": m["tag_created"],
            "tag_age_hours": m["tag_age_hours"], "commits_past": m["commits_past"],
            "commit_sample": m["commit_sample"],
            "fetch_age_minutes": m["fetch_age_minutes"], "tag_basis": m.get("tag_basis"),
            "stale_hours": cfg["stale_hours"], "reason": verdict["reason"],
            "open_goals": [g.get("id") for g in open_goals],
        }

        if verdict["due"]:
            tag = m["newest_tag"]
            signal = rt.signal_for(tag)
            if self.fired_tag != tag:
                # A different tag stalled: a new episode, not a continuation.
                self.consecutive_breach = 0
                self.fired = False
            self.consecutive_breach += 1
            payload["consecutive_breach"] = self.consecutive_breach
            if superseded:
                payload["retired"] = self._retire_release_goals(superseded, newer_cut)
            # Same fired-latch re-validation as GitDriftProbe: a lease closed
            # without a cut while the gap persists must be re-fileable, or the
            # detector has silently stopped detecting (guard-4870). The latch
            # paces THIS box; the fleet-wide floor after a hand close is the
            # skip hold, read from the goal store in _file_release_goal.
            revalidate = cfg.get("ticks_to_revalidate") or 0
            if self.consecutive_breach >= cfg["ticks_to_file"] and (
                    not self.fired
                    or (revalidate and self.consecutive_breach % revalidate == 0)):
                prior = rt.last_disposal(_world, self.ctx.agent_dir, signal)
                goal = self._file_release_goal(m, cfg, open_goals, prior)
                if goal.get("filed") or goal.get("dedup") or goal.get("held"):
                    self.fired = True
                    self.fired_tag = tag
                payload["goal"] = goal
                if goal.get("held"):
                    self.last_reason = f"{verdict['reason']}; {goal['error']}"
                    return [Event(
                        probe=self.name, event="release_train_held", severity="info",
                        payload=payload,
                        summary=f"{self.name}: release train due but {goal['error']}",
                    )]
                if goal.get("filed"):
                    payload["board"] = self._post_board_alert(m, verdict, goal)
                return [Event(
                    probe=self.name, event="release_train_stalled", severity="critical",
                    payload=payload,
                    summary=(f"{self.name}: release train stalled - {verdict['reason']} "
                             f"({goal.get('goal_id') or goal.get('error')})"),
                )]
            return []

        cleared = (self._retire_release_goals(superseded, f"{newer_cut}; {verdict['reason']}")
                   if superseded else {})
        was_fired = self.fired
        self.consecutive_breach = 0
        self.fired = False
        self.fired_tag = None
        if was_fired or cleared.get("closed"):
            payload["closed"] = cleared
            return [Event(
                probe=self.name, event="release_train_cleared", severity="info",
                payload=payload,
                summary=(f"release train moving again - {verdict['reason']}"
                         + (f" ({cleared.get('detail')})" if cleared.get("detail") else "")),
            )]
        return []

    # ---- escalation ------------------------------------------------------

    def _file_release_goal(self, m: dict, cfg: dict, open_goals: list,
                           prior: Optional[dict] = None) -> dict:
        """File the one fleet-wide Investigate goal for this tag. Fail-open.

        `prior` is the latest lease for this tag someone closed by hand
        (_release_train.last_disposal). Inside release_train.skip_hold_hours of
        that close nothing is filed, whichever box asks. After it, the new lease
        quotes the closing note so the next disposer starts from it.
        """
        import _release_train as rt
        tag = m["newest_tag"]
        signal = rt.signal_for(tag)
        existing = [g.get("id") for g in open_goals if g.get("origin_signal") == signal]
        if existing:
            return {"filed": False, "dedup": True, "goal_id": existing[0],
                    "error": "open goal exists (dedup)"}
        hold_hours = cfg.get("skip_hold_hours") or 0
        until = rt.held_until(prior, hold_hours)
        if until:
            return {"filed": False, "held": True, "goal_id": prior.get("id"),
                    "error": (f"held: {prior.get('id')} for {tag} was closed "
                              f"{prior.get('status')} at {prior.get('completed_at')}, so no "
                              f"reducer re-files it before {until} "
                              f"(release_train.skip_hold_hours={hold_hours})")}
        try:
            sample = "; ".join(m["commit_sample"]) or "none listed"
            prior_note = ""
            if prior:
                note = " ".join(str(prior.get("outcome_note") or "(no outcome_note)").split())
                prior_note = (f"PRIOR DISPOSAL of {tag}: {prior.get('id')} was closed "
                              f"{prior.get('status')} at {prior.get('completed_at')} with: "
                              f"\"{note[:600]}\" - start from that reason. ")
            body = {
                "title": (f"Investigate: release train stalled - {tag} is "
                          f"{m['tag_age_hours']}h old with {m['commits_past']} framework "
                          f"commit(s) past it on origin/main; cut and promote, or record why not"),
                "priority": "HIGH",
                "participants": ["agent"],
                "category": "framework-infrastructure",
                "origin_signal": signal,
                "executable_by_role": "reducer",
                "description": (
                    f"agent-watchdog ReleaseTrainProbe measured the release train's time-push "
                    f"trigger at the frontier: the newest v* tag reachable from origin/main is "
                    f"{tag}, created {m['tag_created']} ({m['tag_age_hours']}h before the "
                    f"measurement), and {m['commits_past']} non-merge commit(s) touching the "
                    f"promotion's framework paths have landed on origin/main since (newest "
                    f"first: {sample}). Basis: origin/main and the v* tags "
                    f"({m.get('tag_basis') or 'local'}; last fetch {m['fetch_age_minutes']} "
                    f"min before the measurement). {prior_note}"
                    f"core/config/conventions/promotion-runbook.md 'Who cuts, and WHEN' "
                    f"(g-373-82) makes a gap of >= {cfg['stale_hours']}h with commits past the "
                    f"newest tag a FINDING to dispose of rather than pass over - not an "
                    f"automatic cut. WHO: any frontier reducer; the runbook retires 'waiting "
                    f"for the human to cut a tag' as a reason. FIRST re-measure - the "
                    f"condition may have cleared since this was filed (guard-5308): "
                    f"`bash core/scripts/release-train-check.sh`, which fetches origin/main AND "
                    f"the v* tags before it measures. A bare `git fetch origin main` brings no "
                    f"tags, so on a box that did not cut the newest tag it re-reads the "
                    f"previous tag as newest (g-115-11144). "
                    f"THEN DISPOSE, one of: (a) CUT AND PROMOTE per the runbook - merge "
                    f"origin/main first (guard-5583), `bash core/scripts/release.sh patch "
                    f"--summary \"...\"`, push the ONE new tag by name (`git push origin main "
                    f"vX.Y.Z`, never --tags), then run the runbook's promotion phases; or "
                    f"(b) if what landed past {tag} should not ship yet, close this goal "
                    f"`skipped` with the reason. "
                    + (f"No reducer re-files {tag} for {hold_hours}h after that close, and "
                       f"the next lease quotes your reason. " if hold_hours else
                       f"The probe may re-file {tag} at its next re-validation, quoting your "
                       f"reason. ")
                    + f"This goal is a SNAPSHOT keyed on {tag}: the probe retires it once a "
                    f"newer tag is cut. Auto-filed by ReleaseTrainProbe (g-115-11017; basis "
                    f"and skip hold g-115-11144)."
                ),
            }
            from _runtime_bash import BASH as _bash
            _override_reason = (
                "ReleaseTrainProbe owns exact fleet-wide dedup via its origin_signal "
                "(one per stalled tag) plus a retire path; the goal-dup-gate's keyword "
                "check false-positives on the release/tag/promotion tokens every "
                "release-train goal shares.")
            proc = subprocess.run(
                [_bash, "core/scripts/aspirations-add-goal.sh", ESCALATION_ASP,
                 "--source", ESCALATION_SOURCE,
                 "--override-duplication", _override_reason],
                input=json.dumps(body, ensure_ascii=True),
                capture_output=True, text=True,
                cwd=str(self.ctx.project_root_path), timeout=60,
            )
            if proc.returncode != 0:
                return {"filed": False, "goal_id": None,
                        "error": (proc.stderr or proc.stdout or "non-zero exit").strip()[:200]}
            try:
                goal_id = json.loads(proc.stdout).get("id")
            except (json.JSONDecodeError, AttributeError):
                goal_id = None
            return {"filed": True, "goal_id": goal_id, "error": None}
        except Exception as e:  # noqa: BLE001 — filing must not kill the event
            return {"filed": False, "goal_id": None, "error": f"{type(e).__name__}: {e}"}

    def _post_board_alert(self, m: dict, verdict: dict, goal: dict) -> dict:
        """One coordination post per stall, from the box that filed. Every
        reducer reads the coordination channel, and any frontier reducer can
        dispose of the finding."""
        try:
            from _runtime_bash import BASH as _bash
            text = (f"ReleaseTrainProbe: the release train is stalled - {verdict['reason']} "
                    f"(promotion-runbook.md time-push). Goal: {goal.get('goal_id')}. Any "
                    f"frontier reducer can dispose of it: cut and promote, or close the goal "
                    f"with why not.")
            proc = subprocess.run(
                [_bash, "core/scripts/board-post.sh", "--channel", "coordination",
                 "--type", "finding",
                 "--tags", f"release-train,{m['newest_tag']},auto-probe"],
                input=text, capture_output=True, text=True,
                cwd=str(self.ctx.project_root_path), timeout=60,
            )
            if proc.returncode != 0:
                return {"posted": False,
                        "error": (proc.stderr or proc.stdout or "non-zero exit").strip()[:160]}
            return {"posted": True, "msg_id": (proc.stdout or "").strip()[:64]}
        except Exception as e:  # noqa: BLE001
            return {"posted": False, "error": f"{type(e).__name__}: {e}"}

    def _retire_release_goals(self, goals: list, reason: str) -> dict:
        """Release the leases whose stall is over (guard-3419).

        Pending-or-candidate and unclaimed only (pf.is_retirable) — work someone
        has started is never yanked out from under them (guard-1007). Closed as
        `skipped`, never
        `completed`: no release work happened FROM the goal, the condition
        resolved. The note is written BEFORE the status, so a partial failure
        leaves an open goal carrying a true sentence. Deliberately NOT gated on
        self.fired, which is box-local and ephemeral: a lease filed by another
        box or an earlier episode must still be retirable here.
        """
        closed, held = [], []
        try:
            import _release_train as rt
            import pointer_freshness as pf
            from _runtime_bash import BASH as _bash
            for g in goals:
                gid = g.get("id")
                if not gid:
                    continue
                if not pf.is_retirable(g):
                    held.append(f"{gid}:{g.get('status')}"
                                f"{'/claimed' if g.get('claimed_by') else ''}")
                    continue
                # Opens with rt.PROBE_RETIRE_MARK: last_disposal() reads that
                # prefix to tell this retirement from a hand disposal.
                note = (f"{rt.PROBE_RETIRE_MARK}: "
                        f"{reason}. The stall this goal was filed for is over, so there is "
                        f"nothing left for it to dispose of. No release work was done FROM "
                        f"this goal - the condition resolved. The probe is retiring it as "
                        f"`skipped`; if the status still reads open, that write did not land "
                        f"and the goal is safe to close by hand (g-115-11017).")
                ok = True
                for field, value in _retirement_writes(note):
                    proc = subprocess.run(
                        [_bash, "core/scripts/aspirations-update-goal.sh", gid,
                         field, value, "--source", g.get("_source", "world")],
                        capture_output=True, text=True,
                        cwd=str(self.ctx.project_root_path), timeout=60,
                    )
                    if proc.returncode != 0:
                        held.append(f"{gid}:close-failed")
                        ok = False
                        break
                if ok:
                    closed.append(gid)
        except Exception as e:  # noqa: BLE001 — a close failure must not kill the tick
            return {"attempted": True, "closed": closed, "held": held,
                    "detail": f"error: {type(e).__name__}: {e}"}
        parts = []
        if closed:
            parts.append("closed " + ",".join(closed))
        if held:
            parts.append("held " + ",".join(held))
        return {"attempted": True, "closed": closed, "held": held,
                "detail": "; ".join(parts) or None}

    def to_dict(self) -> dict:
        return {"consecutive_breach": self.consecutive_breach,
                "fired": self.fired,
                "fired_tag": self.fired_tag,
                "last_reason": self.last_reason}

    def from_dict(self, state: dict) -> None:
        if isinstance(state, dict):
            self.consecutive_breach = int(state.get("consecutive_breach") or 0)
            self.fired = bool(state.get("fired"))
            tag = state.get("fired_tag")
            self.fired_tag = tag if isinstance(tag, str) and tag else None
            reason = state.get("last_reason")
            self.last_reason = reason if isinstance(reason, str) else None


# ─────────────────────────────────────────────────────────────────────────────
# DependencyFunnelProbe — the claimable frontier against the fleet
# ─────────────────────────────────────────────────────────────────────────────

def _dependency_funnel_config() -> dict:
    """Read the `dependency_funnel` block from aspirations.yaml.

    guard-308: the literals below are a last-resort floor for a missing or
    corrupt config file, never a second copy of the policy — the YAML carries
    the same values and is what documents WHY.
    """
    cfg: dict = {}
    try:
        cfg_path = Path(__file__).resolve().parent.parent / "config" / "aspirations.yaml"
        with cfg_path.open(encoding="utf-8") as f:
            cfg = ((_safe_load(f) or {}).get("dependency_funnel") or {})
    except Exception:  # noqa: BLE001 — a config read must never kill the tick
        cfg = {}
    out = {
        "min_gated": 3,
        "ticks_to_file": 1,
        "ticks_to_revalidate": 50,
        "lookback_hours": 6,
        "liveness_hours": 1,
    }
    for key in out:
        val = cfg.get(key)
        if isinstance(val, (int, float)) and val >= 0:
            out[key] = val
    return out


class DependencyFunnelProbe(Probe):
    """The claimable frontier is ZERO while pending goals wait on a live goal.

    A fleet of N Bodies is at most as parallel as its frontier is wide, and
    until this probe nothing measured the width. Measured 2026-08-29 on a live
    8-Body deployment: 15 pending goals, every one gated (directly or through
    a chain) on ONE in-progress goal — five of eight Bodies closed for lack of
    work while one Body wrote the gate's module, and each worker's own close
    message ("all goals dependency-blocked") was the only trace. The
    dependencies were over-specified: the consumers needed the module's
    INTERFACE (its public names, already on disk), not its completion.

    Fires on `claimable_count == 0 and gated_count >= min_gated`. Files ONE
    Investigate goal into the root's own aspiration — the goal prescribes the
    interface-contract relaxation with exact commands, so an idle Body can do
    it — posts a coordination alert, and RETIRES the goal itself once the
    frontier is non-zero again (guard-3419: a dedup keyed on open-goal
    existence with no release path disables the detector permanently).
    Reducer-only: the reducer owns the queue and runs this tick every
    iteration close; a worker never calls iteration-close.

    The census is `_frontier.frontier_census` — the same implementation the
    `frontier-check.sh` CLI prints, so what a reader re-measures is what fired.
    """
    name = "dependency-funnel"

    def __init__(self, ctx: WatchdogContext) -> None:
        super().__init__(ctx)
        self.consecutive = 0
        self.fired = False

    # ---- measurement -----------------------------------------------------

    def _census(self, cfg: dict) -> dict:
        from _paths import WORLD_DIR, agents_root
        import _frontier
        return _frontier.frontier_census(
            WORLD_DIR, agents_root(),
            lookback_hours=float(cfg["lookback_hours"]),
            liveness_hours=float(cfg["liveness_hours"]))

    # ---- probe -----------------------------------------------------------

    def check(self) -> list[Event]:
        cfg = _dependency_funnel_config()
        try:
            census = self._census(cfg)
        except Exception as e:  # noqa: BLE001 — a census failure is not a funnel
            return [Event(
                probe=self.name, event="dependency_funnel_unmeasured",
                severity="info",
                payload={"agent": self.ctx.agent_name,
                         "error": f"{type(e).__name__}: {e}"},
                summary=f"{self.name}: census failed — {type(e).__name__}: {e}",
            )]

        funnel = (census["claimable_count"] == 0
                  and census["gated_count"] >= cfg["min_gated"])
        roots = census.get("roots") or []
        payload = {
            "agent": self.ctx.agent_name,
            "claimable_count": census["claimable_count"],
            "gated_count": census["gated_count"],
            "gated": census["gated"],
            "roots": roots[:5],
            "unknown_blockers": census["unknown_blockers"][:10],
            "in_progress": census["in_progress"],
            "deferred": census["deferred"],
            "blocked": census["blocked"],
            "bodies": census["bodies"],
            "parse_skipped": census["parse_skipped"],
            "thresholds": cfg,
            "consecutive": self.consecutive,
        }

        if funnel:
            self.consecutive += 1
            payload["consecutive"] = self.consecutive
            if not roots:
                # Gated on ids no queue holds: a dangling-reference defect, not
                # a funnel a relaxation can open. Say so rather than filing a
                # goal that names no root (guard-1955).
                return [Event(
                    probe=self.name, event="dependency_funnel_unresolvable",
                    severity="info", payload=payload,
                    summary=(f"{self.name}: {census['gated_count']} pending goals "
                             f"gated only on ids absent from every queue — "
                             f"{payload['unknown_blockers'][:3]}"),
                )]
            root = roots[0]
            _revalidate = cfg.get("ticks_to_revalidate") or 0
            if self.consecutive >= cfg["ticks_to_file"] and (
                    not self.fired
                    or (_revalidate and self.consecutive % _revalidate == 0)
            ):
                goal = self._file_funnel_goal(census, root, cfg)
                if goal.get("filed") or goal.get("dedup"):
                    self.fired = True
                payload["goal"] = goal
                payload["board"] = self._post_board_alert(census, root, goal)
                # A goal filed for an EARLIER root is stale the moment the
                # funnel moves; retire it in the same tick (keep only this root).
                payload["retired_other_roots"] = self._retire_funnel_goals(
                    keep_roots={root["id"]})
                return [Event(
                    probe=self.name, event="dependency_funnel", severity="critical",
                    payload=payload,
                    summary=(f"{self.name}: frontier 0 — {census['gated_count']} pending "
                             f"goals gated on {root['id']} ({root['status']}"
                             f"{', claimed by ' + str(root['claimed_by']) if root.get('claimed_by') else ''}); "
                             f"bodies active={census['bodies']['active']} "
                             f"closed-recent={census['bodies']['closed_recent']} "
                             f"({goal.get('goal_id') or goal.get('error')})"),
                )]
            return []

        cleared = self._retire_funnel_goals(keep_roots=set())
        self.consecutive = 0
        was_fired = self.fired
        self.fired = False
        if was_fired or cleared.get("closed"):
            payload["closed"] = cleared
            return [Event(
                probe=self.name, event="dependency_funnel_cleared", severity="info",
                payload=payload,
                summary=(f"dependency funnel cleared — frontier "
                         f"{census['claimable_count']} claimable"
                         + (f" ({cleared.get('detail')})" if cleared.get("detail") else "")),
            )]
        return []

    # ---- escalation ------------------------------------------------------

    @staticmethod
    def _origin_signal(root_id: str) -> str:
        # ROOT-scoped: the funnel is a property of the gate goal, not of a box
        # or an agent, so any Body on any box may open it and the same root
        # must never carry two open goals.
        import _frontier
        return f"{_frontier.FUNNEL_SIGNAL_PREFIX}{root_id}"

    def _file_funnel_goal(self, census: dict, root: dict, cfg: dict) -> dict:
        """File one deduped Investigate goal into the ROOT's aspiration.
        Fail-open ({filed: False, error})."""
        origin_signal = self._origin_signal(root["id"])
        try:
            from _paths import WORLD_DIR
            import importlib
            pf = importlib.import_module("pointer_freshness")
            if pf.open_goal_exists(origin_signal, WORLD_DIR, self.ctx.agent_dir):
                return {"filed": False, "dedup": True, "goal_id": None,
                        "error": "open goal exists (dedup)"}
            gated = census["gated"]
            gated_txt = ", ".join(gated[:12]) + (" …" if census["gated_count"] > 12 else "")
            bodies = census["bodies"]
            body = {
                "title": (f"Investigate: dependency funnel — {census['gated_count']} pending "
                          f"goals gated on {root['id']} ({root['title'][:60]}); "
                          f"claimable frontier is 0"),
                "priority": "HIGH",
                "participants": ["agent"],
                "category": "framework-coordination",
                "origin_signal": origin_signal,
                "description": (
                    f"agent-watchdog DependencyFunnelProbe measured the claimable frontier "
                    f"at 0: {census['pending_total']} pending goals, {census['gated_count']} "
                    f"of them gated (directly or through a chain) on {root['id']} "
                    f"\"{root['title']}\" (status {root['status']}"
                    f"{', claimed by ' + str(root['claimed_by']) if root.get('claimed_by') else ''}), "
                    f"with {bodies['active']} Bodies active and {bodies['closed_recent']} "
                    f"closed for lack of work in the last {cfg['lookback_hours']}h. "
                    f"A fleet is at most as parallel as its frontier is wide: every Body "
                    f"beyond the frontier idles. Gated goals: {gated_txt}. "
                    f"REMEDY — relax each consumer to the root's INTERFACE, not its "
                    f"completion (rb-4003 pattern). For each gated goal: "
                    f"(1) read the root goal's description and name the artifact it "
                    f"produces (a module, script or file) and the public names it promises; "
                    f"(2) probe the artifact ON DISK — `ls <path>` and "
                    f"`grep -n '^def \\|^class ' <path>`; if the promised names exist the "
                    f"consumer needs only the interface: clear the dependency with "
                    f"`bash core/scripts/aspirations-update-goal.sh <consumer-id> blocked_by '[]'` "
                    f"and append a coordination note to its description via "
                    f"`aspirations-update-goal.sh <consumer-id> description \"<existing text> "
                    f"COORDINATION: build against <artifact>'s interface as it exists on disk; "
                    f"do NOT edit <artifact> — another Body owns it; work around locally and "
                    f"file an Idea goal for anything missing\"`; "
                    f"(3) if the artifact does not exist yet, split the root instead: file a "
                    f"small `Build: <artifact> interface stub + fixtures` goal (the promised "
                    f"names with docstrings and NotImplementedError bodies, plus the fixtures "
                    f"the consumers test against) and re-point the consumers' blocked_by at "
                    f"that stub goal; "
                    f"(4) never edit the root's artifact from a consumer goal and never mark "
                    f"the root completed to unblock — the status field is the queue's state "
                    f"(guard-2852). Re-measure with `bash core/scripts/frontier-check.sh`. "
                    f"This goal is a SNAPSHOT: the probe retires it automatically once the "
                    f"frontier is non-zero. Auto-filed by DependencyFunnelProbe."
                ),
            }
            from _runtime_bash import BASH as _bash
            _override_reason = (
                "DependencyFunnelProbe owns exact root-scoped dedup via "
                "open_goal_exists(origin_signal) plus a retire path; the "
                "goal-dup-gate's structural check false-positives on the goal ids "
                "and file paths this goal must quote to be actionable.")
            proc = subprocess.run(
                [_bash, "core/scripts/aspirations-add-goal.sh", root["asp_id"],
                 "--source", root.get("source") or "world",
                 "--override-duplication", _override_reason],
                input=json.dumps(body, ensure_ascii=True),
                capture_output=True, text=True,
                cwd=str(self.ctx.project_root_path), timeout=60,
            )
            if proc.returncode != 0:
                return {"filed": False, "goal_id": None,
                        "error": (proc.stderr or proc.stdout or "non-zero exit").strip()[:200]}
            try:
                goal_id = json.loads(proc.stdout).get("id")
            except (json.JSONDecodeError, AttributeError):
                goal_id = None
            return {"filed": True, "goal_id": goal_id, "error": None}
        except Exception as e:  # noqa: BLE001 — filing must not kill the event
            return {"filed": False, "goal_id": None, "error": f"{type(e).__name__}: {e}"}

    def _post_board_alert(self, census: dict, root: dict, goal: dict) -> dict:
        """One coordination post per episode — the FLEET-visible half. Every
        Body reads the coordination channel, and the Bodies that closed for
        lack of work are exactly the audience."""
        try:
            from _runtime_bash import BASH as _bash
            bodies = census["bodies"]
            text = (f"DependencyFunnelProbe: claimable frontier is 0 — "
                    f"{census['gated_count']} pending goals gated on {root['id']} "
                    f"({root['status']}); bodies active={bodies['active']} "
                    f"closed-recent={bodies['closed_recent']}. "
                    f"Goal: {goal.get('goal_id') or goal.get('error')}. "
                    f"Remedy: relax consumers to the root's interface (see the goal).")
            proc = subprocess.run(
                [_bash, "core/scripts/board-post.sh", "--channel", "coordination",
                 "--type", "blocked",
                 "--tags", f"dependency-funnel,{root['id']},auto-probe"],
                input=text, capture_output=True, text=True,
                cwd=str(self.ctx.project_root_path), timeout=60,
            )
            if proc.returncode != 0:
                return {"posted": False,
                        "error": (proc.stderr or proc.stdout or "non-zero exit").strip()[:160]}
            return {"posted": True, "msg_id": (proc.stdout or "").strip()[:64]}
        except Exception as e:  # noqa: BLE001
            return {"posted": False, "error": f"{type(e).__name__}: {e}"}

    def _retire_funnel_goals(self, keep_roots: set) -> dict:
        """Retire every open, unclaimed funnel goal whose root is not in
        `keep_roots` (guard-3419 release path). Closed as `skipped`, never
        `completed`: no investigation happened, the frontier reopened.

        Reads the queues directly rather than trusting `self.fired`: the flag
        lives in box-local, ephemeral tick state, and a goal filed by an
        earlier episode (or another box) must still be retirable here.
        Pending-or-candidate and unclaimed only — work someone has started is
        never yanked out from under them (guard-1007).
        """
        try:
            from _paths import WORLD_DIR, agents_root
            import _frontier
            goal_index, _asps, _stats = _frontier.load_goal_index(WORLD_DIR, agents_root())
            candidates = [g for g in _frontier.open_funnel_goals(goal_index)
                          if g["root"] not in keep_roots]
            if not candidates:
                return {"attempted": False, "detail": None}
            from _runtime_bash import BASH as _bash
            closed, held = [], []
            for g in candidates:
                gid = g["id"]
                note = ("agent-watchdog DependencyFunnelProbe re-measured the queues and the "
                        "claimable frontier is no longer 0 for this root, so the funnel this "
                        "goal was filed for is gone. No investigation was performed — the "
                        "condition resolved. The probe is retiring this goal as `skipped`; "
                        "if the status still reads open, that write did not land and the "
                        "goal is safe to close by hand.")
                ok = True
                for field, value in _retirement_writes(note):
                    proc = subprocess.run(
                        [_bash, "core/scripts/aspirations-update-goal.sh", gid,
                         field, value, "--source", g.get("source") or "world"],
                        capture_output=True, text=True,
                        cwd=str(self.ctx.project_root_path), timeout=60,
                    )
                    if proc.returncode != 0:
                        held.append(f"{gid}:close-failed")
                        ok = False
                        break
                if ok:
                    closed.append(gid)
            parts = []
            if closed:
                parts.append("closed " + ",".join(closed))
            if held:
                parts.append("held " + ",".join(held))
            return {"attempted": True, "closed": closed, "held": held,
                    "detail": "; ".join(parts) or None}
        except Exception as e:  # noqa: BLE001 — a close failure must not kill the tick
            return {"attempted": True, "closed": [], "held": [],
                    "detail": f"error: {type(e).__name__}: {e}"}

    def to_dict(self) -> dict:
        return {"consecutive": self.consecutive, "fired": self.fired}

    def from_dict(self, state: dict) -> None:
        if isinstance(state, dict):
            self.consecutive = int(state.get("consecutive") or 0)
            self.fired = bool(state.get("fired"))


def _watchdog_infra_components() -> list[dict]:
    """Components this box should poll, from the WORLD overlay
    `world/config/watchdog-infra-components.yaml`. Empty list on any failure.

    Domain-free by construction: core names no component and no endpoint. A
    deployment opts a component in by editing its own world config; a fresh
    world with no such file polls nothing and this probe is inert.

    Imported lazily so a world-resolution problem can degrade THIS probe
    rather than the whole watchdog — the other eleven probes have nothing to
    do with the world overlay and must keep running without it.

    INERT UNDER PYTEST unless MIND_WATCHDOG_INFRA_TEST is set. The role tests
    call check() on the whole reducer set against the REAL project root, so
    without this the suite would shell out to live probes, hit the network, and
    write the real world/infra-health.yaml — a unit test mutating production
    monitoring state. Same PYTEST_CURRENT_TEST chokepoint the daemon-spawn
    refusal uses (g-115-3329). It gates only the CONFIG, not the probe logic:
    a test exercising this probe sets .components directly and monkeypatches
    _infra_health_check, so the transition machinery stays fully covered.
    """
    if os.environ.get("PYTEST_CURRENT_TEST") and not os.environ.get(
            "MIND_WATCHDOG_INFRA_TEST"):
        return []
    try:
        from _world_config import load_world_config
        cfg = load_world_config("watchdog-infra-components", {})
    except Exception:
        return []
    raw = cfg.get("components")
    if not isinstance(raw, list):
        return []
    out: list[dict] = []
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        comp = str(entry.get("component") or "").strip()
        if not comp:
            continue
        try:
            interval = int(entry.get("interval_minutes",
                                     InfraComponentProbe.DEFAULT_INTERVAL_MIN))
        except (TypeError, ValueError):
            interval = InfraComponentProbe.DEFAULT_INTERVAL_MIN
        out.append({"component": comp, "interval_minutes": max(1, interval)})
    return out


def _infra_health_check(root: Path, agent: str, component: str,
                        timeout: float = 60.0) -> dict:
    """Run one `infra-health check <component>` and return its parsed JSON.

    Calls infra-health.py with THIS interpreter rather than shelling through
    the .sh wrapper. The wrapper's whole body is `exec python3 infra-health.py
    "$@"` after sourcing _paths/_platform, so bash buys nothing here — and it
    costs the CreateProcess/System32 bash lottery (rb-225/rb-247), which on
    Windows can block forever on a wedged WSL launcher. A monitoring probe
    must not be able to hang the loop it monitors.

    Returns {} when the check could not be RUN (non-zero rc, timeout,
    unparseable output). That is deliberately distinct from a check that ran
    and reported failure: the caller reports the two differently, because
    "the prober is broken" and "the target is broken" need different humans.
    """
    try:
        r = subprocess.run(
            [sys.executable, str(root / "core" / "scripts" / "infra-health.py"),
             "check", component],
            cwd=str(root), capture_output=True, text=True, timeout=timeout,
            env={**os.environ, "MIND_AGENT": agent},
        )
    except (subprocess.TimeoutExpired, OSError):
        return {}
    if r.returncode != 0:
        return {}
    try:
        parsed = json.loads((r.stdout or "").strip() or "{}")
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


class InfraComponentProbe(Probe):
    """Polls opted-in infra-health components on a cadence, so a silent
    external failure is caught by a clock instead of by someone noticing.

    WHY THIS EXISTS. infra-health carries dozens of registered components and
    nothing ran `check` on a schedule — every entry was probed only when a
    human or a goal happened to ask, so components sat unread for weeks and
    the streak-notifier downstream had nothing fresh to reason about. This
    probe is the narrow fix: a short opt-in list, polled on the tick the loop
    already pays for. The broad question (should EVERYTHING be on a cadence,
    and what owns check-all) is deliberately out of scope and tracked
    separately — a poller that checks everything is a poller someone disables.

    THE THREE OUTCOMES ARE NOT TWO. A check can report the target is broken,
    report the target is fine, or fail to reach the target at all. That last
    one — infra-health's `no_target` — is a fact about the OBSERVER, not the
    target: most boxes in a fleet have no route to a given host, and treating
    unreachable as failure would alert continuously about healthy hardware
    while training everyone to ignore the probe. So no_target is silent, and
    it does NOT clear a prior failure either (losing sight of a broken thing
    is not the same as it being fixed).

    TRANSITION-BASED, like every other probe here: an event fires when the
    condition CHANGES, not on every tick, so a component down for a day
    produces one critical event rather than a hundred.

    Not in WORKER_SAFE_PROBES, on purpose. Nothing it reads is reducer-shaped,
    so a worker COULD run it — but two Bodies polling the same endpoint on the
    same cadence means two alerts for one fault, and a duplicate alert is
    worse than a late one. One poller per agent: the reducer.

    Cross-tick state: last_polled (component -> epoch seconds of last poll)
    and condition (component -> last reported condition, for transitions).
    """

    name = "infra-component"
    DEFAULT_INTERVAL_MIN = 30
    MAX_PER_TICK = 1        # bound the cost added to any single iteration close
    CHECK_TIMEOUT_S = 60.0

    def __init__(self, ctx: WatchdogContext) -> None:
        super().__init__(ctx)
        self.components = _watchdog_infra_components()
        self.last_polled: dict = {}   # component -> epoch seconds
        self.condition: dict = {}     # component -> "ok" | "failed" | "error"

    def check(self) -> list[Event]:
        if not self.components:
            return []

        now = time.time()
        due = []
        for spec in self.components:
            last = self.last_polled.get(spec["component"])
            if last is None:
                overdue = float("inf")          # never polled — poll now
            else:
                elapsed = now - float(last)
                # A negative elapsed means the wall clock moved backwards
                # (NTP step, VM resume). Re-poll rather than wait out a
                # bogus interval.
                if 0 <= elapsed < spec["interval_minutes"] * 60:
                    continue
                overdue = elapsed
            due.append((overdue, spec))

        if not due:
            return []
        due.sort(key=lambda d: d[0], reverse=True)   # most overdue first

        events: list[Event] = []
        for _, spec in due[:self.MAX_PER_TICK]:
            comp = spec["component"]
            self.last_polled[comp] = now
            result = _infra_health_check(
                self.ctx.project_root_path, self.ctx.agent_name, comp,
                timeout=self.CHECK_TIMEOUT_S,
            )
            prev = self.condition.get(comp)

            if not result:
                # The check could not be run at all — a misconfigured
                # component name, a missing probe script, a timeout. Report
                # once so it cannot sit silently broken forever, then stay
                # quiet: an unrunnable prober is not an incident, it is
                # maintenance.
                if prev != "error":
                    self.condition[comp] = "error"
                    events.append(Event(
                        probe=self.name, event="infra_check_unrunnable",
                        severity="info",
                        payload={"component": comp},
                        summary=(f"{self.name}: infra_check_unrunnable — "
                                 f"'{comp}' could not be checked (bad component "
                                 f"name, missing probe script, or timeout). "
                                 f"Nothing is watching it until this is fixed."),
                    ))
                continue

            status = str(result.get("status") or "")

            if status == "failed":
                if prev != "failed":
                    self.condition[comp] = "failed"
                    events.append(Event(
                        probe=self.name, event="infra_component_failed",
                        severity="critical",
                        payload={"component": comp,
                                 "error": result.get("error"),
                                 "detail": result.get("detail")},
                        summary=(f"{self.name}: infra_component_failed — "
                                 f"{comp}: {result.get('error') or result.get('detail') or 'no detail'}"),
                    ))
            elif status == "ok":
                if prev == "failed":
                    events.append(Event(
                        probe=self.name, event="infra_component_recovered",
                        severity="info",
                        payload={"component": comp, "detail": result.get("detail")},
                        summary=(f"{self.name}: infra_component_recovered — "
                                 f"{comp}: {result.get('detail') or 'ok'}"),
                    ))
                self.condition[comp] = "ok"
            # no_target and any unrecognised status: silent, and the prior
            # condition is left alone (see class docstring).

        return events

    def to_dict(self) -> dict:
        return {"last_polled": self.last_polled, "condition": self.condition}

    def from_dict(self, state: dict) -> None:
        if not state:
            return
        lp = state.get("last_polled")
        if isinstance(lp, dict):
            self.last_polled = {k: v for k, v in lp.items()
                                if isinstance(v, (int, float))}
        cond = state.get("condition")
        if isinstance(cond, dict):
            self.condition = {k: str(v) for k, v in cond.items()}


def _cold_snapshot_check(root: Path, agent: str, file_: bool = False,
                         timeout: float = 50.0) -> dict:
    """Run `cold-snapshot-tick.py --check` and return its parsed JSON verdict.

    A subprocess on THIS interpreter, like _infra_health_check, so a hung
    object-store call is killed by the timeout instead of stalling the tick.
    Exit 0 (healthy) and 1 (not on cadence) both mean the check RAN; a timeout, any
    other exit code, or output that is not a JSON object returns {} -- "the prober
    is broken" is a different finding from "the backup is late".
    """
    cmd = [sys.executable,
           str(root / "core" / "scripts" / "cold-snapshot-tick.py"), "--check"]
    if file_:
        cmd.append("--file")
    try:
        r = subprocess.run(
            cmd, cwd=str(root), capture_output=True, text=True, timeout=timeout,
            env={**os.environ, "MIND_AGENT": agent},
        )
    except (subprocess.TimeoutExpired, OSError):
        return {}
    if r.returncode not in (0, 1):
        return {}
    try:
        parsed = json.loads((r.stdout or "").strip() or "{}")
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


class ColdSnapshotProbe(Probe):
    """Is the cold snapshot being taken? ()

    THE GAP. cold-snapshot-tick.py decides WHEN to snapshot, and every way the
    snapshot goes quiet is a way that script goes quiet with it: its marker read
    errors end in a fail-open `return 0`, its stuck-claim report is skipped once a
    claim is older than one interval, and when the tick is never invoked nothing
    runs to notice. A backup that stops without saying so is the failure that lane
    exists to prevent. This probe is the observer outside the script: it asks the
    script's own read-only `--check` (the verdict is assess(), unit-tested there)
    and carries a bad one to someone.

    WHY THIS SITE. It rides the watchdog tick, which iteration-close.sh fires from
    do_productivity_check on a line of its own, ~200 lines ahead of the
    cold-snapshot tick's. A break in that tick's invocation, in its script, or in
    a lane between the two leaves this poll running, which is the case (c) the
    tick cannot report on itself. It does NOT survive every loop stopping: with no
    reducer closing, neither runs. The marker is one object the whole fleet shares
    (the tested artifact and the effect have the same scope, guard-2585), so any
    reducer's poll reads the same answer, and a box that runs only workers takes no
    reading but costs the fleet nothing it needs.

    THE CONSUMER IS A GOAL. An event alone reaches core/logs/watchdog-<agent>.jsonl
    and one stderr line, which are box-local and read by nobody (g-115-11717), so a
    confirmed finding files ONE deduped Investigate through the script's own
    filing path, as HIGH, so intake commits it.

    TWO STRIKES. The first not-healthy reading only arms the probe; the finding is
    declared, and filed, when the NEXT poll (30 min later) reads the same state. A
    daily snapshot is not made later by 30 minutes, and one unreachable-store blip
    per poll would otherwise file a goal every few days (guard-5202: a signal that
    cries wolf trains its reader to skip it). A state change restarts the count, and
    the filing is a second call made only after the confirming reading, so a state
    that changed at that poll is never filed on its first reading.

    REDUCER-ONLY, EXCLUDED_DUPLICATE_SUPPRESSED's reason and true of it: one shared
    marker, so N Bodies polling it on one cadence would report one fault N times.
    The cost is stated rather than papered over: a box running only a worker takes
    no reading (the worker loop never reaches this tick), and any reducer's poll
    shows the same marker.

    Cross-tick state: last_polled, condition (the last DECLARED state: "healthy",
    an unhealthy state, or "unrunnable"), suspect + strikes (the unconfirmed
    state and its run length), last_filed (when a filing was last handled).
    """

    name = "cold-snapshot"
    INTERVAL_MIN = 30
    CONFIRM_POLLS = 2
    REFILE_HOURS = 24      # re-ask the filer while a finding stands; its own dedup decides
    # The read-only check, then (only on a confirmed finding) the check plus the
    # script's filing, which bounds its own add-goal call at 30 s: 20 + 38 stays
    # inside the 60 s per-probe deadline.
    CHECK_TIMEOUT_S = 20.0
    FILE_TIMEOUT_S = 38.0
    # The sibling filers' refusal (guard-1094): a test that ticks every probe against
    # the real project root must not read the real store or file a real goal. A test
    # of THIS probe stubs _cold_snapshot_check and turns this off explicitly.
    INERT_UNDER_PYTEST = True

    def __init__(self, ctx: WatchdogContext) -> None:
        super().__init__(ctx)
        self.last_polled: Optional[float] = None
        self.condition: Optional[str] = None
        self.suspect: Optional[str] = None
        self.strikes = 0
        self.last_filed: Optional[float] = None

    def check(self) -> list[Event]:
        if self.INERT_UNDER_PYTEST and os.environ.get("PYTEST_CURRENT_TEST"):
            return []
        now = time.time()
        if self.last_polled is not None:
            elapsed = now - self.last_polled
            # Negative elapsed means the clock moved backwards; re-poll rather
            # than trust it (the InfraComponentProbe rule).
            if 0 <= elapsed < self.INTERVAL_MIN * 60:
                return []
        self.last_polled = now
        result = _cold_snapshot_check(
            self.ctx.project_root_path, self.ctx.agent_name, False,
            self.CHECK_TIMEOUT_S)

        if not result or not result.get("state"):
            # The check could not be RUN. Report once so it cannot sit silently
            # broken, then stay quiet (the InfraComponentProbe rule).
            if self.condition != "unrunnable":
                self.condition = "unrunnable"
                return [Event(
                    probe=self.name, event="cold_snapshot_check_unrunnable",
                    severity="info", payload={},
                    summary=("cold-snapshot: check_unrunnable — `cold-snapshot-tick.py "
                             "--check` could not be run (timeout, crash or unreadable "
                             "output). Nothing is watching the cold snapshot until this "
                             "is fixed."))]
            return []

        state = str(result["state"])
        events: list[Event] = []
        if result.get("healthy"):
            if self.condition not in (None, "healthy", "unrunnable"):
                events.append(Event(
                    probe=self.name, event="cold_snapshot_recovered", severity="info",
                    payload={"state": state, "was": self.condition,
                             "detail": result.get("detail")},
                    summary=(f"cold-snapshot: recovered — {self.condition} -> {state}: "
                             f"{result.get('detail')}")))
            self.condition = "healthy"
            self.suspect, self.strikes, self.last_filed = None, 0, None
            return events

        if self.suspect == state:
            self.strikes += 1
        else:
            self.suspect, self.strikes = state, 1
        # File only a CONFIRMED state, and not again until the last handled filing is
        # REFILE_HOURS old. The filing is a second call made after the read-only
        # check above has decided, so a state that changed at this poll (its count
        # just restarted at 1) is never filed on its first reading.
        filed = None
        refile_due = (self.last_filed is None
                      or not 0 <= now - self.last_filed < self.REFILE_HOURS * 3600)
        if self.strikes >= self.CONFIRM_POLLS and refile_due:
            filed = _cold_snapshot_check(
                self.ctx.project_root_path, self.ctx.agent_name, True,
                self.FILE_TIMEOUT_S).get("filed")
            if isinstance(filed, dict):
                if filed.get("filed") or filed.get("suppressed"):
                    self.last_filed = now
                else:
                    sys.stderr.write(
                        "[watchdog] cold-snapshot: Investigate NOT filed (%s), "
                        "retrying next poll\n" % (filed.get("error")
                                                  or filed.get("stderr")
                                                  or filed.get("rc") or "no detail"))
        if self.strikes >= self.CONFIRM_POLLS and self.condition != state:
            self.condition = state
            if isinstance(filed, dict) and filed.get("filed"):
                delivery = "Investigate filed"
            elif isinstance(filed, dict) and filed.get("suppressed"):
                delivery = "Investigate already open (%s)" % filed["suppressed"]
            elif not refile_due:
                delivery = ("Investigate already handled this episode, asked again "
                            "after %dh" % self.REFILE_HOURS)
            else:
                delivery = "Investigate NOT filed yet, retrying next poll"
            events.append(Event(
                probe=self.name, event="cold_snapshot_not_on_cadence",
                severity="critical",
                payload={"state": state, "detail": result.get("detail"),
                         "age_hours": result.get("age_hours"),
                         "interval_hours": result.get("interval_hours"),
                         "marker_status": result.get("marker_status"),
                         "marker_verdict": result.get("marker_verdict"),
                         "filed": filed},
                summary=(f"cold-snapshot: NOT ON CADENCE ({state}) — "
                         f"{result.get('detail')}; {delivery}")))
        return events

    def to_dict(self) -> dict:
        return {"last_polled": self.last_polled, "condition": self.condition,
                "suspect": self.suspect, "strikes": self.strikes,
                "last_filed": self.last_filed}

    def from_dict(self, state: dict) -> None:
        if not isinstance(state, dict):
            return
        lp = state.get("last_polled")
        self.last_polled = lp if isinstance(lp, (int, float)) else None
        cond = state.get("condition")
        self.condition = cond if isinstance(cond, str) else None
        sus = state.get("suspect")
        self.suspect = sus if isinstance(sus, str) else None
        try:
            self.strikes = max(0, int(state.get("strikes") or 0))
        except (TypeError, ValueError):
            self.strikes = 0
        lf = state.get("last_filed")
        self.last_filed = lf if isinstance(lf, (int, float)) else None


class GitIndexLockProbe(Probe):
    """A `.git/index.lock` that outlived the stale bound with no git process
    (g-115-16245). Every pull and carrier push skips while it exists, and before
    this probe the only trace was one skip line per call: locks of 61 min and
    74 h were found by hand. The judgement is _git_index_lock.assess, the same
    one iteration-push and iteration-commit clear on, so this normally fires only
    where no loop script removed the lock (removal failed, or none ran). It only
    reads. A lock that some process may still hold (live-process, holder-alive,
    unknown) is reported once it is HELD_FACTOR bounds old: a hung hook or a
    reused pid wedges the box just as silently. One critical event and one
    deduped box-scoped Investigate goal per lock; a failed filing is retried on
    the next tick.

    Worker-safe: the checkout and its lock are box-local.
    """

    name = "git-index-lock"
    # A held lock is reported later than a stale one: nothing will clear it, but a
    # long live operation deserves more room. 4 x 900 s is one hour.
    HELD_FACTOR = 4
    HELD_STATES = ("live-process", "holder-alive", "unknown")

    def __init__(self, ctx: WatchdogContext) -> None:
        super().__init__(ctx)
        self.reported: Optional[list] = None  # identity of the lock already reported
        self.file_pending = False

    def check(self) -> list[Event]:
        import _git_index_lock as gil
        res = gil.assess(str(self.ctx.project_root_path))
        if res["state"] == "absent":
            self.reported, self.file_pending = None, False
        held_long = (res["state"] in self.HELD_STATES and res["age_s"] is not None
                     and res["age_s"] >= self.HELD_FACTOR * res["min_age_s"])
        if res["state"] != "stale" and not held_long:
            return []
        key = list(res["identity"])
        new = key != self.reported
        if not (new or self.file_pending):
            return []
        payload = {k: res[k] for k in ("state", "lock", "age_s", "min_age_s", "detail")}
        goal = self._file_goal(payload)
        self.reported = key
        self.file_pending = not (goal.get("filed") or goal.get("dedup"))
        if not new:
            return []
        return [Event(
            probe=self.name, event="git_index_lock_stale", severity="critical",
            payload={**payload, "goal": goal},
            summary=(f"STUCK git index.lock ({payload['state']}): {payload['lock']} - "
                     f"{payload['detail']}; "
                     f"this box cannot pull or push while it stays "
                     f"({goal.get('goal_id') or goal.get('error')})"),
        )]

    def _file_goal(self, payload: dict) -> dict:
        """File one deduped Investigate goal. Fail-open ({filed: False, error})."""
        box = _box_id()
        origin_signal = (f"investigate:git-index-lock-stale-"
                         f"{self.ctx.agent_name}-on-{box}")
        try:
            from _paths import WORLD_DIR
            import importlib
            pf = importlib.import_module("pointer_freshness")
            if pf.open_goal_exists(origin_signal, WORLD_DIR, self.ctx.agent_dir):
                return {"filed": False, "dedup": True, "goal_id": None,
                        "error": "open goal exists (dedup)"}
            body = {
                "title": (f"Investigate: stuck git index.lock on {self.ctx.agent_name}'s "
                          f"box [{box}] blocks every pull and push"),
                "priority": "HIGH",
                "participants": ["agent"],
                "description": (
                    f"The watchdog git-index-lock probe on box {box} found "
                    f"{payload['lock']} (state {payload['state']}): "
                    f"{payload['detail']}. iteration-push skips "
                    f"while it exists. ON BOX {box}: (1) read "
                    f".git/iteration-push.log and .git/index-lock-clear.log; (2) run "
                    f"python3 core/scripts/_git_index_lock.py check --repo <checkout>; "
                    f"if it reads stale, find why no loop script removed it (file "
                    f"ownership, no iteration-push call, an older checkout); if it "
                    f"reads held, identify that process and why it has not ended; "
                    f"(3) if the lock is gone, close with what removed it. Auto-filed "
                    f"by agent-watchdog GitIndexLockProbe (g-115-16245)."),
                "category": "framework-infrastructure",
                "origin_signal": origin_signal,
                "intended_agent": self.ctx.agent_name,
            }
            surface = _lane_pin_box_local_surface(self.ctx.agent_name, WORLD_DIR)
            if surface:
                body["work_surface"] = surface
            from _runtime_bash import BASH as _bash
            reason = ("GitIndexLockProbe owns exact box-scoped dedup via "
                      "open_goal_exists(origin_signal); the keyword duplication check "
                      "would match unrelated git/lock goals.")
            proc = subprocess.run(
                [_bash, "core/scripts/aspirations-add-goal.sh", ESCALATION_ASP,
                 "--source", ESCALATION_SOURCE, "--override-duplication", reason],
                input=json.dumps(body, ensure_ascii=True),
                capture_output=True, text=True,
                cwd=str(self.ctx.project_root_path), timeout=60,
            )
            if proc.returncode != 0:
                return {"filed": False, "goal_id": None,
                        "error": (proc.stderr or proc.stdout or "non-zero exit").strip()[:200]}
            try:
                goal_id = json.loads(proc.stdout).get("id")
            except (json.JSONDecodeError, AttributeError):
                goal_id = None
            return {"filed": True, "goal_id": goal_id, "error": None}
        except Exception as e:  # noqa: BLE001 — filing failure must not kill the event
            return {"filed": False, "goal_id": None, "error": f"{type(e).__name__}: {e}"}

    def to_dict(self) -> dict:
        return {"reported": self.reported, "file_pending": self.file_pending}

    def from_dict(self, state: dict) -> None:
        if not isinstance(state, dict):
            return
        rep = state.get("reported")
        self.reported = list(rep) if isinstance(rep, list) else None
        self.file_pending = bool(state.get("file_pending"))


# Probes that read ONLY box-level state — daemon port, mirror, clock, memory,
# store freshness. None of them reads agent-state, running-session-id or
# runner-heartbeat, so they are correct on a worker Body exactly as written.
# Audited by name against the class bodies (): the other five each key
# on reducer-shaped state that a worker deliberately does not have.
# NOTE THE HYPHENS. Probe.name uses hyphens ("daemon-health"), not underscores.
# The first draft of this set wrote underscores and matched exactly ONE probe
# (freshness — the only name with no separator), so a worker silently registered
# 1 probe instead of 5 while the wiring looked correct. Caught only by printing
# the registered set and diffing it against the reducer's, which is why
# test_worker_safe_probe_names_all_exist asserts every name resolves to a real
# probe: a typo'd filter is indistinguishable from a working one at the call site.
WORKER_SAFE_PROBES = frozenset({
    "daemon-health", "clock-skew", "freshness", "mirror-wedge", "memory-headroom",
    # git-drift joins the worker set deliberately, and the incident record is the
    # argument: one worker box forked at 342 ahead and another held 223 unpushed commits, and
    # neither box was the reducer. A worker Body has the same checkout, the same
    # host disk, and pushes its own carrier ref — so this probe is not merely
    # SAFE there, it is where the condition it detects actually accumulates
    # ().
    "git-drift",
    # sleep-child joins for the same reason git-drift did: the pane it detects is a
    # DIFFERENT Body's, so the reader must be any Body on the box, workers included.
    # A wedged shell cannot tick its own watchdog; /proc is shared ().
    "sleep-child",
    # lock-stale-break joins for the same reason as mirror-wedge: it reads the
    # BOX-local spawn.log and keeps a box-scoped goal lease, and a lost lock is
    # suffered by whichever Body holds it, reducer or not ().
    "lock-stale-break",
    # hook-expiry joins for the same reason: it reads the BOX-local dispatcher log, and the
    # gate that fails open when a hook child expires is skipped for whichever Body made the
    # call, reducer or not ().
    "hook-expiry",
    # git-index-lock: the lock is in this box's checkout, and a worker box that
    # does not commit is where it sat unnoticed ().
    "git-index-lock",
    # pointer-loss joins for the same reason as lock-stale-break: it reads the
    # BOX-local daemon.log (where PointerWatch writes its repair events) and
    # keeps a box-scoped goal lease, and a lost pointer is suffered by whichever
    # Body holds the daemon on this box, reducer or not ().
    "pointer-loss",
})


class WorkerStallProbe(Probe):
    """Peer-side worker-Body stall detection ().

    THE ONLY PROBE HERE THAT WATCHES A BOX OTHER THAN ITS OWN, and that is the
    whole design. Four of this file's probes are structurally INERT in worker
    shape -- a worker box is `agent-state: IDLE` BY DESIGN, so `classify_stalled`
    returns None for ANY diary age, and RunningSidProbe / StopHookBlockProbe read
    a `running-session-id` a worker is forbidden to set. So even after the tick is
    wired into the worker loop, the stall detectors do not fire there. Worse, an
    in-loop tick dies WITH the loop, and the incident that motivated this probe
    (~2h stalled on a lost login) was process death: there was no loop left
    to tick. Detection of that class has to be out-of-process, which means a peer.

    This probe therefore runs on the REDUCER, inside the tick that already fires
    every iteration from iteration-close.sh -- no new wiring, no new cron.

    Heavy logic lives in worker_stall.py, lazy-imported inside check() so a
    syntax error there can never crash the tick (FreshnessProbe's pattern).

    Transition semantics: a body's verdict is remembered across ticks, so a
    persistent stall logs ONCE per episode rather than every tick, and emits a
    `worker_stall_cleared` info event when it recovers. Without that, a genuinely
    wedged worker would produce an event every iteration until someone noticed --
    which trains the reader to filter the log (guard-2418 class).

    Advisory only: it reports and never mutates. That is deliberate and is the
    point of the goal -- `stranded-claim-sweep` ALREADY computes this exact
    signal, but only after a 120-minute grace and only to silently release the
    claim, so the condition was observable-in-principle and reported nowhere.
    """
    name = "worker-stall"

    def __init__(self, ctx: WatchdogContext) -> None:
        super().__init__(ctx)
        self.prev: dict = {}  # {sid: verdict}

    def initialize(self) -> None:
        # Start from an empty baseline rather than capturing current-as-prev:
        # a stall that is ALREADY in progress at the first tick is exactly the
        # case worth reporting, and capture-as-prev would swallow it.
        self.prev = {}

    def check(self) -> list[Event]:
        try:
            from worker_stall import (  # type: ignore
                scan, is_alerting, V_STALLED_PARKED, V_IDLE_NO_PROGRESS,
                PARK_MAX_MINUTES)
            from _paths import WORLD_DIR, agents_root  # type: ignore
        except Exception as e:
            sys.stderr.write(f"agent-watchdog: worker-stall import failed: {e}\n")
            return []
        try:
            report = scan(Path(agents_root()), Path(WORLD_DIR) / "aspirations.jsonl")
        except Exception as e:
            sys.stderr.write(f"agent-watchdog: worker-stall scan failed: {e}\n")
            return []

        events: list[Event] = []
        seen: dict = {}

        # INSTRUMENT-FAULT SIGNAL (guard-1893 caller half; guard-1977).
        # scan() now reports whether it could actually SEE the fleet. Without
        # this branch a blind scan emits zero events -- byte-identical to "all
        # bodies healthy" -- which is the exact silent-all-clear this probe
        # exists to end, reintroduced one layer up. Uses the same prev/seen
        # transition semantics as the verdicts below, so a persistent fault
        # logs ONCE per episode rather than every tick.
        enum_meta = report.get("enumeration") or {}
        # `all_carriers_unreadable` is load-bearing and was the gap ():
        # when every carrier fetch fails, the ROSTER listing still succeeds, so
        # `complete` is True, nothing raises out of the scan so `rows_dropped`
        # is 0, and the rows survive into `bodies` so `enumeration_lost_
        # everything` is False. Every term below read clean and no body alerted,
        # so this probe emitted ZERO events on a fleet it could not see at all.
        blind = (
            not enum_meta.get("complete", False)
            or report.get("enumeration_lost_everything")
            or (report.get("rows_dropped") or 0) > 0
            or report.get("all_carriers_unreadable")
        )
        # The third fallback is not padding. On the all-unreadable path `reason`
        # is None (the roster listing SUCCEEDED) and `first_drop_error` is None
        # (nothing raised), so the original two-term chain rendered this
        # diagnostic's cause as the literal string "None" -- a probe that
        # reports it cannot see, and cannot say why, is the next silent layer
        # one level up (guard-1977).
        blind_cause = (
            enum_meta.get("reason")
            or report.get("first_drop_error")
            or report.get("first_carrier_read_error")
            or "every carrier parsed to an unreadable verdict"
        )
        health = "blind" if blind else "ok"
        seen["__enumeration__"] = health
        if blind and self.prev.get("__enumeration__") != "blind":
            events.append(Event(
                probe=self.name,
                event="worker_stall_probe_blind",
                severity="warning",
                payload={
                    "enumeration": enum_meta,
                    "carriers_found": report.get("carriers_found"),
                    "rows_dropped": report.get("rows_dropped"),
                    "first_drop_error": report.get("first_drop_error"),
                    "claims_read_via": report.get("claims_read_via"),
                    "carrier_read_errors": report.get("carrier_read_errors"),
                    "first_carrier_read_error": report.get("first_carrier_read_error"),
                    "all_carriers_unreadable": report.get("all_carriers_unreadable"),
                },
                summary=(
                    f"worker-stall probe cannot bound the fleet: "
                    f"read_via={enum_meta.get('read_via')} "
                    f"complete={enum_meta.get('complete')} "
                    f"agents={enum_meta.get('agents_enumerated')} "
                    f"dropped={report.get('rows_dropped')} "
                    f"unreadable_carriers={report.get('all_carriers_unreadable')} "
                    f"carrier_read_errors={report.get('carrier_read_errors')} "
                    f"-- a zero-alert result here means UNKNOWN, not healthy "
                    f"({blind_cause})"
                ),
            ))
        elif not blind and self.prev.get("__enumeration__") == "blind":
            events.append(Event(
                probe=self.name,
                event="worker_stall_probe_blind_cleared",
                severity="info",
                payload={"enumeration": enum_meta},
                summary="worker-stall probe can bound the fleet again",
            ))

        for body in report.get("bodies") or []:
            sid = body.get("sid")
            verdict = body.get("verdict")
            seen[sid] = verdict
            was = self.prev.get(sid)
            if is_alerting(verdict) and not is_alerting(was or ""):
                events.append(Event(
                    probe=self.name,
                    event="worker_stall",
                    severity="critical",
                    payload={**body, "stale_minutes": report.get("stale_minutes"),
                             "degraded_read": report.get("degraded_read")},
                    summary=(
                        # One sentence per alerting verdict (four since
                        # ). This summary used to end "while
                        # holding {held_goal}" unconditionally -- for a Body
                        # that died BETWEEN units held_goal is None BY
                        # DEFINITION (holding no claim is the whole condition),
                        # so the single form renders "while holding None",
                        # which reads as a probe bug and hides the actionable
                        # fact: it never wrote a close.
                        f"WORKER STALL: {body.get('agent')} body {sid} on "
                        f"{body.get('host')} last ticked "
                        f"{body.get('carrier_age_minutes')}m ago while holding "
                        f"{body.get('held_goal')}"
                        if body.get("held_goal") is not None else
                        # : the third verdict is not "between units" --
                        # the Body parked, never re-entered, and the store holds
                        # no staged or consumed WM for it. Say that, and the cap
                        # it outlived.
                        f"WORKER STALL (parked past the {PARK_MAX_MINUTES / 60:g}h "
                        f"cap): {body.get('agent')} body {sid} on "
                        f"{body.get('host')} last re-entered "
                        f"{body.get('carrier_age_minutes')}m ago and its WM never "
                        f"reached the reducer (body_state='parked')"
                        if verdict == V_STALLED_PARKED else
                        # : a FRESH carrier, so "last ticked" would be
                        # false. Say what the carrier cannot: it ticks, and has
                        # made no progress.
                        f"WORKER IDLE (ticking, not working): {body.get('agent')} "
                        f"body {sid} on {body.get('host')} holds no claim and has "
                        f"made no progress for {body.get('progress_age_minutes')}m "
                        f"(last: {body.get('last_progress_kind')}), though its "
                        f"carrier is {body.get('carrier_age_minutes')}m old "
                        f"(body_state={body.get('body_state')!r})"
                        if verdict == V_IDLE_NO_PROGRESS else
                        f"WORKER STALL (died between units): {body.get('agent')} "
                        f"body {sid} on {body.get('host')} last ticked "
                        f"{body.get('carrier_age_minutes')}m ago holding no claim, "
                        f"and never recorded a close "
                        f"(body_state={body.get('body_state')!r})"
                    ),
                ))
            elif is_alerting(was or "") and not is_alerting(verdict):
                events.append(Event(
                    probe=self.name,
                    event="worker_stall_cleared",
                    severity="info",
                    payload={**body},
                    summary=(f"worker stall cleared: {body.get('agent')} body {sid} "
                             f"-> {verdict}"),
                ))
        self.prev = seen
        return events

    def to_dict(self) -> dict:
        return {"prev": self.prev}

    def from_dict(self, state: dict) -> None:
        self.prev = dict(state.get("prev") or {})


class BodyHoldCapProbe(Probe):
    """A LIVE Body that has held one goal past MAX_BODY_HOLD_HOURS ().

    THE ALERT THE CAP TURNED INTO. gates/body_hold.py used to take a goal back from its
    holder at the cap however alive that Body was: on 2026-10-16 it took g-369-369 from a
    live Body 26 h 25 m in, the Body completed it 44 minutes later, and the taker worked
    the finished goal for another 4 h. The cap now releases nothing. A Body whose carrier is live
    keeps its goal for as long as it heartbeats, and the owner accepted the cost: a Body
    that is stuck but still heartbeating keeps its goal until SOMEONE ACTS. This probe is
    how someone finds out, and it is both halves of that contract -- the alert (a critical
    event naming the goal, the holder sid and the hold age) and the consumer that decides
    on it (ONE Investigate goal per holder Body; g-353-254). That goal parks: nobody worked
    any of the 5 in the store on 2026-12-26 (2 holds cleared, 3 goals went with their
    retired aspiration). A groomer who finds the Body stuck raises the goal to HIGH: held
    work cannot finish without it. An event alone reaches only core/logs/watchdog-<agent>.jsonl,
    which is box-local and read by nobody (StoreOvercapProbe's lesson, g-115-11717).

    GOAL-KEYED, NOT ROW-KEYED. The question is whether a claim is being honoured past the
    cap, and the goal record answers it with or without an `in_flight_bodies` row (the
    claim endpoint honours a live carrier with no row too). A row can also outlive its
    goal: a taker that moved on keeps its row until its next claim, so a row-keyed scan
    would alert on a finished goal. The hold clock is `body_hold.hold_age_hours` over the
    goal's `claimed_at`, the function `body_hold.evaluate` reads off the row, and liveness
    is `body_hold.evaluate_carrier`, the one carrier verdict every door shares (g-375-50).
    A hold whose carrier is dead is not this probe's: the stranded-claim sweep owns it.

    ONCE PER HOLD, ONE GOAL PER HOLDER. Edge-triggered on (goal, holder sid): a hold
    alerts when it first appears past the cap, and a persistent hold does not re-alert, so
    an investigator who closes the goal as "still progressing" is not overruled half an
    hour later. Filing is per holder Body, not per hold (g-353-254): a Body holding
    several goals past the cap at once is ONE question ("is this Body wedged?"), and the
    2026-10-27 measurement was 18 pending probe goals for 8 Bodies, one decision on a
    Body having mooted its siblings' goals. So the first past-cap hold of a holder sid
    files ONE Investigate goal listing every past-cap hold of that Body; a later hold by
    the SAME holder still alerts (the event is per hold) but does NOT file again while
    the holder's goal is open. If the holder's goal is gone or already closed, the
    decision it carried is stale, so a new hold files a fresh goal. `unfiled` carries a
    FAILED filing to the next poll. A hold whose carrier could not be read this poll
    keeps its previous state rather than flapping.

    CLOSE-ON-CLEAR. When a holder's LAST past-cap hold clears, the probe retires that
    holder's open probe goal -- skipped, never completed, because no investigation
    happened -- through the shared predicate pointer_freshness.is_retirable (pending or
    candidate, unclaimed; guard-1007), with the clear time in the outcome_note written
    BEFORE the status, so a partial failure leaves an OPEN goal carrying a true sentence.
    A holder mid-investigation keeps its goal to close by its own hand. Emitted before
    g-353-254: the cleared arm only emitted the info event and never closed the alert
    goal (measured again at HEAD 2026-12-07), so cleared holds left their goals open for
    a worker to close by hand (g-115-14989, g-115-15187).

    REDUCER-ONLY, so NOT in WORKER_SAFE_PROBES: each reducer reads the Bodies of its own
    mind, which together cover the fleet, and a worker is not the observer of its own
    stall. PACED: the claimed-goal query returns full records, and a hold crosses 48 h
    once.
    """

    name = "body-hold-cap"
    INTERVAL_MIN = 30
    # `--start` claims land in-progress; a claim made before the start is pending. The
    # selector offers pending goals only, so it sees the second kind; the claim endpoint
    # sees both.
    CLAIMED_STATUSES = ("in-progress", "pending")
    # A test that ticks every probe against the real project root would file a real goal
    # (guard-1094): refused under pytest unless a test stubs the boundary and says so.
    REFUSE_WRITES_UNDER_PYTEST = True

    def __init__(self, ctx: WatchdogContext) -> None:
        super().__init__(ctx)
        self.last_polled: Optional[float] = None
        self.prev: list[str] = []      # hold keys past the cap at the last poll
        self.unfiled: list[str] = []   # hold keys whose goal filing failed

    @staticmethod
    def _key(goal_id: str, sid: str) -> str:
        return f"{goal_id}|{sid}"

    def _query_claimed(self, status: str) -> list:
        """This agent's claimed goals in `status`. Raises when the query cannot answer.

        The wrapper refuses `claimed_by` as an unknown goal field exactly while NO goal
        in any queue carries a claim: that is zero claims, not a failure (the same
        reading stranded-claim-sweep.py makes of the same refusal)."""
        from _runtime_bash import BASH as _bash
        proc = subprocess.run(
            [_bash, "core/scripts/aspirations-query.sh", "--goal-status", status,
             "--goal-field", "claimed_by", self.ctx.agent_name, "--full"],
            capture_output=True, text=True,
            cwd=str(self.ctx.project_root_path), timeout=90,
        )
        if proc.returncode != 0:
            if "unknown_goal_field" in (proc.stdout or "") + (proc.stderr or ""):
                return []
            raise RuntimeError("aspirations-query rc=%s: %s" % (
                proc.returncode, (proc.stderr or proc.stdout or "").strip()[:200]))
        rows = json.loads(proc.stdout or "[]")
        if not isinstance(rows, list):
            raise RuntimeError("aspirations-query returned a non-list payload")
        return rows

    def _read_carrier(self, sid: str):
        """The holder's decoded carrier, or None when it wrote none. Raises when unreadable.

        Store-routed and absolute-pathed (guard-980): a relative path maps to the local
        mirror silently (stranded-claim-sweep.py _body_carrier_verdict)."""
        from storage_backend import get_backend
        path = (_paths_agent_dir(self.ctx.agent_name) / "session"
                / f"body-heartbeat-{sid}.json").resolve()
        try:
            doc = json.loads(get_backend().read_authoritative_bytes(path).decode("utf-8"))
        except FileNotFoundError:
            return None
        return doc if isinstance(doc, dict) else None

    def _live_holds_past_cap(self, now: datetime):
        """(holds, unjudged_keys): this agent's claims older than the cap whose holder's
        carrier is live, and the claims past the cap whose carrier could not be read."""
        from gates.body_hold import (
            MAX_BODY_HOLD_HOURS, evaluate_carrier, hold_age_hours, is_past_cap)
        holds: list[dict] = []
        unjudged: set = set()
        seen: set = set()
        for status in self.CLAIMED_STATUSES:
            for goal in self._query_claimed(status):
                sid = str(goal.get("claimed_by_sid") or "")
                goal_id = str(goal.get("id") or "")
                hours = hold_age_hours(goal.get("claimed_at"), now=now)
                key = self._key(goal_id, sid)
                if not sid or not goal_id or key in seen or not is_past_cap(hours):
                    continue
                seen.add(key)
                try:
                    carrier = self._read_carrier(sid)
                except Exception as exc:  # noqa: BLE001 — cannot judge; never guess
                    unjudged.add(key)
                    sys.stderr.write("[watchdog] body-hold-cap: carrier for %s unreadable: "
                                     "%s\n" % (sid[:8], exc))
                    continue
                verdict = evaluate_carrier(carrier, sid=sid, now=now)
                if not verdict["live"]:
                    continue
                holds.append({
                    "key": key, "goal_id": goal_id, "holder_sid": sid,
                    "holder_agent": self.ctx.agent_name,
                    "holder_host": (carrier or {}).get("host"),
                    "hold_hours": round(hours, 1), "cap_hours": MAX_BODY_HOLD_HOURS,
                    "claimed_at": goal.get("claimed_at"),
                    "carrier_age_minutes": round(verdict["age_minutes"], 1),
                    "title": goal.get("title"), "source": goal.get("source") or "world",
                })
        return holds, unjudged

    def check(self) -> list[Event]:
        now_t = time.time()
        if self.last_polled is not None:
            elapsed = now_t - self.last_polled
            # Negative elapsed means the clock moved backwards; re-poll rather than
            # trust it (the StoreOvercapProbe rule).
            if 0 <= elapsed < self.INTERVAL_MIN * 60:
                return []
        self.last_polled = now_t
        try:
            # Lazy: an import or syntax error here must never crash the tick that
            # carries every other probe.
            holds, unjudged = self._live_holds_past_cap(datetime.now())
        except Exception as exc:  # advisory probe — degrade, never raise
            sys.stderr.write("[watchdog] body-hold-cap read failed: %s\n" % exc)
            return []
        by_key = {h["key"]: h for h in holds}
        prev, unfiled = set(self.prev), set(self.unfiled)
        events: list[Event] = []
        for key in sorted((set(by_key) - prev) | (unfiled & set(by_key))):
            hold = by_key[key]
            goal = self._file_goal(hold)
            if goal.get("filed") or goal.get("dedup"):
                unfiled.discard(key)
            else:
                unfiled.add(key)
            if key in prev:
                continue  # a retry of a failed filing: the event went out with the first
            if goal.get("filed"):
                delivery = "goal %s filed" % (goal.get("goal_id") or "(id unreadable)")
            elif goal.get("dedup"):
                delivery = "an open goal already covers it"
            else:
                delivery = "goal NOT filed (%s), retrying next poll" % goal.get("error")
            events.append(Event(
                probe=self.name, event="body_hold_cap", severity="critical",
                payload={**hold, "goal": goal},
                summary=("BODY HOLD PAST CAP: %s has held %s for %.1f h (cap %s h) with a "
                         "live carrier (%.0f min old) on %s; the claim is KEPT while the "
                         "holder's row or a 24 h post names it; %s" % (
                             hold["holder_sid"], hold["goal_id"], hold["hold_hours"],
                             hold["cap_hours"], hold["carrier_age_minutes"],
                             hold["holder_host"], delivery))))
        cleared_by_holder: dict[str, list] = {}
        for key in sorted(prev - set(by_key) - unjudged):
            unfiled.discard(key)
            goal_id, _, sid = key.partition("|")
            cleared_by_holder.setdefault(sid, []).append(goal_id)
            events.append(Event(
                probe=self.name, event="body_hold_cap_cleared", severity="info",
                payload={"goal_id": goal_id, "holder_sid": sid},
                summary="body-hold-cap cleared: %s no longer held past the cap by %s"
                        % (goal_id, sid)))
        # Close-on-clear (): when a holder's LAST past-cap hold clears, retire
        # that holder's open probe goal. A holder with a hold still standing keeps its
        # goal to close by its own hand.
        for sid in sorted(cleared_by_holder):
            still_held = any(k.partition("|")[2] == sid for k in by_key)
            if still_held:
                continue
            closed = self._close_holder_probe_goal(
                sid, cleared_by_holder[sid], datetime.now())
            for gid in closed.get("closed", []):
                events.append(Event(
                    probe=self.name, event="body_hold_cap_goal_closed", severity="info",
                    payload={"goal_id": gid, "holder_sid": sid},
                    summary="body-hold-cap probe goal %s retired (skipped): every "
                            "past-cap hold of %s cleared" % (gid, sid)))
            if closed.get("held"):
                sys.stderr.write("[watchdog] body-hold-cap: probe goal for %s NOT "
                                 "retired (%s)\n" % (sid[:8], closed["held"]))
        # A hold we could not judge keeps its previous state instead of flapping.
        self.prev = sorted(set(by_key) | (prev & unjudged))
        self.unfiled = sorted(unfiled & set(self.prev))
        return events

    def _file_goal(self, hold: dict) -> dict:
        """File ONE Investigate goal for the holder Body this hold belongs to.

        The goal is keyed by holder, not by (goal, holder): one Body is one question,
        so one Body holding several goals past the cap at once must not file several
        goals asking it (g-353-254; 2026-10-27: 18 pending probes for 8 Bodies). A
        second past-cap hold by the same holder dedups against the holder's OPEN goal;
        if the holder's goal is gone or already closed, the decision it carried is
        stale and a new hold files a fresh goal. Fail-open ({filed: False, error})."""
        origin_signal = "drift_detected:body-hold-cap:holder:%s" % hold["holder_sid"]
        if self.REFUSE_WRITES_UNDER_PYTEST and os.environ.get("PYTEST_CURRENT_TEST"):
            return {"filed": False, "goal_id": None,
                    "error": "refused: running under pytest (guard-1094)"}
        try:
            from _paths import WORLD_DIR
            import importlib
            pf = importlib.import_module("pointer_freshness")
            holder_open = pf.open_goal_records(origin_signal, WORLD_DIR, self.ctx.agent_dir)
            if holder_open:
                open_id = (holder_open[0].get("id") if isinstance(holder_open[0], dict)
                           else None)
                return {"filed": False, "dedup": True, "goal_id": open_id,
                        "error": "open goal exists (dedup)"}
            goal_id, sid = hold["goal_id"], hold["holder_sid"]
            body = {
                "title": ("Investigate: Body %s holds %d goal(s) past the %s h cap with a "
                          "live carrier (oldest held %.0f h)" % (
                              sid[:8], hold.get("holder_hold_count") or 1,
                              hold["cap_hours"], hold["hold_hours"])),
                "priority": "MEDIUM",
                "participants": ["agent"],
                "description": (
                    f"agent-watchdog BodyHoldCapProbe on {self.ctx.agent_name}'s box: "
                    f"Body {sid} (host {hold['holder_host']}) holds "
                    f"{hold.get('holder_hold_count') or 1} goal(s) past the "
                    f"{hold['cap_hours']} h alert threshold, and its body-heartbeat "
                    f"carrier is LIVE ({hold['carrier_age_minutes']} min old). "
                    f"Holds at filing time: {goal_id} "
                    f"({hold['title']!r}) for {hold['hold_hours']} h since "
                    f"{hold['claimed_at']}"
                    + ("; plus %d more goal(s) past the cap held by this Body -- see the "
                       "body-hold-cap events for them" % (
                           (hold.get("holder_hold_count") or 1) - 1)
                       if (hold.get("holder_hold_count") or 1) > 1 else "")
                    + ". "
                    f"WHAT THAT MEANS: gates/body_hold.py keeps a goal with a holder whose "
                    f"carrier is live, however old the claim (g-115-12671: the age cap used "
                    f"to take it back, and on 2026-10-16 took g-369-369 from a Body that "
                    f"completed it 44 minutes later). So no sibling will take these goals. "
                    f"The holder's own stranded-claim sweep releases a live holder's claim "
                    f"past its 120-min grace unless the holder's in_flight_bodies row names "
                    f"the goal or a coordination post in the last 24 h tags it (claim "
                    f"take-back change 1, 2026-11-17), so holds still standing have that "
                    f"evidence: a Body that heartbeats but never finishes while its row "
                    f"names the goal holds it until someone acts. You are that someone. "
                    f"THE DECISION IS PER BODY, NOT PER GOAL: this goal covers every "
                    f"hold past the cap by {sid} at filing time; one verdict on the "
                    f"Body decides all of them. "
                    f"DECIDE FROM EVIDENCE, NOT FROM THE AGE. "
                    f"(1) Is the holder progressing? Read the goal's progress_note, the "
                    f"holder's rows in its Body diary carrier "
                    f"(`backend-cat.sh cat world/body-diaries/{self.ctx.agent_name}/"
                    f"{sid}.jsonl` -- `execution-diary.sh read --goal` reads only the "
                    f"LOCAL agent diary and returns 0 rows across boxes), the holder's "
                    f"board posts since its first claim, the worker ref tip, and PRs on "
                    f"the held goal ids. (2) Progressing: leave the claims, and close "
                    f"this goal as skipped with the evidence you read. (3) Stuck (a "
                    f"wedged loop still laps its cycles and keeps the carrier fresh): "
                    f"release through the holder-scoped path -- "
                    f"`py -3 core/scripts/body-claims-release.py --agent "
                    f"{self.ctx.agent_name} --sid {sid} --dry-run`, then the same "
                    f"command without --dry-run. Do NOT run `aspirations-release.sh` "
                    f"with --reason yourself: the picker is not the holder, a bare "
                    f"non-holder release clears a claim another Body may have taken in "
                    f"between (guard-7486), and a release reason records a failure of "
                    f"THIS box against a goal that never ran here. "
                    f"body-claims-release.py selects by claimed_by_sid at query time, "
                    f"clears the holder's in_flight_bodies row, and reads back clean. "
                    f"After the release, re-read the claim store and the carrier ~30 "
                    f"minutes later before predicting what the Body does next. Filed "
                    f"once per holder Body while the goal is open (a later hold by the "
                    f"same Body still alerts, without re-filing); when every past-cap "
                    f"hold of the holder clears, the probe retires this goal as skipped "
                    f"with the clear time in the note. Auto-filed by BodyHoldCapProbe "
                    f"(g-115-12671, procedure corrected by g-353-254)."
                ),
                "category": "coordination",
                "origin_signal": origin_signal,
                "intended_agent": self.ctx.agent_name,
            }
            from _runtime_bash import BASH as _bash
            _override_reason = (
                "BodyHoldCapProbe owns exact per-holder dedup via open_goal_exists"
                "(holder-scoped origin_signal); the prose-overlap dup gate would "
                "refuse this goal against the goal it is about, whose vocabulary it "
                "shares, and an unattended filer has no reader to surface that "
                "refusal (guard-1173).")
            proc = subprocess.run(
                [_bash, "core/scripts/aspirations-add-goal.sh", ESCALATION_ASP,
                 "--source", ESCALATION_SOURCE,
                 "--override-duplication", _override_reason],
                input=json.dumps(body, ensure_ascii=True),
                capture_output=True, text=True,
                cwd=str(self.ctx.project_root_path), timeout=60,
            )
            if proc.returncode != 0:
                return {"filed": False, "goal_id": None,
                        "error": (proc.stderr or proc.stdout or "non-zero exit").strip()[:200]}
            try:
                filed_id = json.loads(proc.stdout).get("id")
            except (json.JSONDecodeError, AttributeError):
                filed_id = None
            return {"filed": True, "goal_id": filed_id, "error": None}
        except Exception as e:  # noqa: BLE001 — filing must not kill the event
            return {"filed": False, "goal_id": None, "error": f"{type(e).__name__}: {e}"}

    def _close_holder_probe_goal(self, sid: str, cleared_goal_ids: list,
                                 now: datetime) -> dict:
        """Retire the holder's open probe goal once every one of its past-cap holds
        has cleared (g-353-254).

        The StoreOvercapProbe._close_overcap_goal pattern with holder-scoped equality:
        the goal family's own predicate pointer_freshness.is_retirable (pending or
        candidate, unclaimed — guard-1007), the outcome_note written BEFORE the status
        so a partial failure leaves an OPEN goal carrying a true sentence, and
        `skipped`, never `completed`, because no investigation happened. A goal someone
        has claimed is theirs to close; it is listed in `held`, not yanked."""
        origin_signal = "drift_detected:body-hold-cap:holder:%s" % sid
        if self.REFUSE_WRITES_UNDER_PYTEST and os.environ.get("PYTEST_CURRENT_TEST"):
            return {"attempted": False, "closed": [], "held": [],
                    "detail": "refused: running under pytest (guard-1094)"}
        try:
            from _paths import WORLD_DIR
            import importlib
            pf = importlib.import_module("pointer_freshness")
            open_goals = pf.open_goal_records(origin_signal, WORLD_DIR, self.ctx.agent_dir)
            if not open_goals:
                return {"attempted": False, "closed": [], "held": [], "detail": None}
            closed, held = [], []
            from _runtime_bash import BASH as _bash
            note = ("agent-watchdog BodyHoldCapProbe re-measured the claim store at %s: "
                    "every past-cap hold of Body %s has cleared (%s), so the hold this "
                    "goal was filed for no longer exists. No investigation was performed "
                    "-- the condition resolved. The probe is retiring this goal as "
                    "`skipped`; if the status still reads open, that write did not land "
                    "and the goal is safe to close by hand. A fresh body-hold-cap alert "
                    "for this Body files a NEW goal rather than reopening this one "
                    "(g-353-254)."
                    % (now.strftime("%Y-%m-%dT%H:%M:%S"), sid,
                       ",".join(cleared_goal_ids) or "(none recorded)"))
            for g in open_goals:
                gid = g.get("id")
                if not gid:
                    continue
                if not pf.is_retirable(g):
                    held.append(f"{gid}:{g.get('status')}"
                                f"{'/claimed' if g.get('claimed_by') else ''}")
                    continue
                ok = True
                for field, value in _retirement_writes(note):
                    proc = subprocess.run(
                        [_bash, "core/scripts/aspirations-update-goal.sh", gid,
                         field, value, "--source", g.get("_source", "world")],
                        capture_output=True, text=True,
                        cwd=str(self.ctx.project_root_path), timeout=60,
                    )
                    if proc.returncode != 0:
                        held.append(f"{gid}:close-failed")
                        ok = False
                        break
                if ok:
                    closed.append(gid)
            parts = []
            if closed:
                parts.append("closed " + ",".join(closed))
            if held:
                parts.append("held " + ",".join(held))
            return {"attempted": True, "closed": closed, "held": held,
                    "detail": "; ".join(parts) or None}
        except Exception as e:  # noqa: BLE001 — a close failure must not kill the tick
            return {"attempted": True, "closed": [], "held": [],
                    "detail": f"error: {type(e).__name__}: {e}"}

    def to_dict(self) -> dict:
        return {"last_polled": self.last_polled, "prev": list(self.prev),
                "unfiled": list(self.unfiled)}

    def from_dict(self, state: dict) -> None:
        lp = state.get("last_polled")
        self.last_polled = lp if isinstance(lp, (int, float)) else None
        for attr in ("prev", "unfiled"):
            val = state.get(attr)
            setattr(self, attr, sorted(str(k) for k in val) if isinstance(val, list) else [])


class RetrievalIndexProbe(Probe):
    """Fleet-wide retrieval-index model drift () — the SCOPE leg.

    A per-box embedding index whose model disagrees with the configured one
    answers queries WRONG while every liveness signal stays green: the index is
    fresh, the daemon is up, the channel reads 'alive'. Measured 2026-09-03
    (g-115-8779): a box ran a bge-small index against MiniLM-calibrated cosine
    floors, 98.9-100% of nodes cleared the floor, ranking collapsed to the
    static terms (hit@1 0), and it had been that way for five weeks. Nothing
    compared the index's model to the configured one, so nothing could see it.

    The DATA leg is heartbeat-tick.sh, which publishes each box's block from
    EVERY box (above its agent-state gate). This is the other half: one reader
    that iterates every agent row. Both are required — guard-1414: fixing either
    alone still shows nothing, and each is individually verifiable, so a one-leg
    close can honestly report success while the reader stays blind.

    NOT IN WORKER_SAFE_PROBES, on purpose, and for the reason InfraComponentProbe
    already records: nothing it reads is reducer-shaped, so a worker COULD run
    it — but this is a FLEET condition, so N Bodies polling it on the same
    cadence means N alerts for one fault, and a duplicate alert is worse than a
    late one. One reader per agent: the reducer. Note the asymmetry with the
    DATA leg is deliberate rather than an oversight — publishing must happen on
    every box precisely because a worker box is the one least likely to be
    watched, while REPORTING must happen on one.

    PACED, NOT PER-TICK. census() reads every peer shard from the AUTHORITATIVE
    store (own-cloud's local mirror is conflict-frozen for peer shards, so a
    mirror read is stale-or-absent and a mirror-vs-mirror census passes while
    blind). Measured 2.7s on a fleet box for 15 shards. The watchdog tick runs every
    iteration, so an unpaced census would spend ~2.7s per iteration restating a
    value that changes when someone rebuilds an index — i.e. rarely.

    FIRES ON DRIFT ONLY. `missing` (a live agent with no published block) rides
    in the payload but never triggers, because during rollout EVERY row is
    missing until its box ticks the new code — an alert that cannot be driven to
    zero on the day it ships is one people learn to skip. Drift is the condition
    that is always actionable and always wrong.

    Transitions (state-deduped across ticks, the InfraComponentProbe shape):
      - retrieval_index_drift (critical): the drifted set became non-empty or
        changed membership.
      - retrieval_index_drift_cleared (info): a previously-drifted fleet is clean.
    """

    name = "retrieval-index"
    INTERVAL_MIN = 60

    def __init__(self, ctx: WatchdogContext) -> None:
        super().__init__(ctx)
        self.last_polled: Optional[float] = None
        self.drifted: list = []

    def check(self) -> list[Event]:
        now = time.time()
        if self.last_polled is not None:
            elapsed = now - self.last_polled
            # A negative elapsed means the clock moved backwards; re-poll rather
            # than trust it (same tolerance InfraComponentProbe applies).
            if 0 <= elapsed < self.INTERVAL_MIN * 60:
                return []
        self.last_polled = now
        try:
            # Lazy import inside check(), the FreshnessProbe convention: a
            # syntax or import error in the census must never crash the tick
            # that carries eleven other probes.
            import retrieval_index_status as ris
            rep = ris.census()
        except Exception as exc:  # advisory probe — degrade, never raise
            sys.stderr.write("[watchdog] retrieval-index census failed: %s\n" % exc)
            return []
        if rep.get("error"):
            return []
        drifted = sorted(rep.get("drifted") or [])
        if drifted == self.drifted:
            return []
        prev, self.drifted = self.drifted, drifted
        payload = {
            "drifted": drifted,
            "previous_drifted": prev,
            "configured_model": rep.get("configured_model"),
            "missing_block": rep.get("missing"),
            "channel_not_alive": rep.get("channel_not_alive"),
            "live_count": rep.get("live_count"),
            "agent_count": rep.get("agent_count"),
            "shard_count": rep.get("shard_count"),
            "checked_from_box": rep.get("checked_from_box"),
        }
        if drifted:
            detail = ", ".join(
                "%s(box=%s model=%s)" % (
                    a,
                    ((rep["agents"].get(a) or {}).get("block") or {}).get("box"),
                    ((rep["agents"].get(a) or {}).get("block") or {}).get("model"))
                for a in drifted)
            return [Event(
                probe=self.name, event="retrieval_index_drift", severity="critical",
                payload=payload,
                summary=("retrieval-index DRIFT: %s built against a model other "
                         "than the configured %s — cosine floors are calibrated on "
                         "the configured model, so ranking is degraded on that box"
                         % (detail, rep.get("configured_model"))))]
        return [Event(
            probe=self.name, event="retrieval_index_drift_cleared", severity="info",
            payload=payload,
            summary="retrieval-index drift cleared (was: %s)" % ", ".join(prev))]

    def to_dict(self) -> dict:
        return {"last_polled": self.last_polled, "drifted": self.drifted}

    def from_dict(self, state: dict) -> None:
        lp = state.get("last_polled")
        self.last_polled = lp if isinstance(lp, (int, float)) else None
        d = state.get("drifted")
        self.drifted = sorted(d) if isinstance(d, list) else []


class StoreOvercapProbe(Probe):
    """Line-bounded stores drifting past their cap ().

    THE CLOCK IS THE POINT. `jsonl_hygiene.detect_overcap` shipped working and
    with ZERO production callers -- measured 2026-09-17 across core/scripts,
    .claude/, mind_api/src and $WORLD_PATH/scripts, and across the goal queue
    (guard-1067): the only store-hygiene recurring goal is g-115-1651, the sweep
    itself. With no caller it recorded no run, and because it fires only on a
    store over cap on the PREVIOUS recorded run too, it could never fire at all.

    It must not be hung off that sweep. The drift it exists to catch comes from
    the sweep NOT RUNNING -- g-115-1651 declares interval_hours 16 and had gone
    ~38.5h when this was filed -- and a detector invoked from the process it
    monitors goes silent exactly when that process starves (guard-1962). So it
    rides the tick that already fires from iteration-close.sh: a LOOP clock,
    which is running whenever anything is running. detect_overcap does its own
    `sweep(apply=False)`, so it needs nothing from g-115-1651 to take a reading.

    What it would have caught: the coordination board channel object reached
    10,799,074 B on 2026-09-15, ~2.5x its at-cap size, before rotation cut it
    back. Every board post re-PUTs the whole object, so that multiple was paid
    as churn bytes on every write in the window.

    FIRES ON `surfaced`, NOT ON `repeat_offenders`. The ratchet lives in the
    detector (its per-box log is the single source of truth, so there is no
    second copy here to drift), and it is what makes this wiring survivable:
    four machine-local stores sit permanently over cap on an unswept box, and
    an alarm that names them every run is one readers learn to skip (guard-6508,
    rb-8533). `ratcheted_quiet` rides in the payload so the carried debt stays
    visible without being the alarm.

    REDUCER-ONLY, so NOT in WORKER_SAFE_PROBES. Not for RetrievalIndexProbe's
    reason -- this is a per-BOX condition, not a fleet one, so a worker could
    legitimately read it. The constraint is the WRITE: `record=True` appends to
    one per-box state log, and two Bodies on the same box ticking it would
    interleave runs into a single consecutive-run history, corrupting the very
    comparison the ratchet is computed from. One writer per box. The honest
    cost: a worker-only box takes no reading at all, because the worker loop
    skips iteration-close (g-306-240) -- that is a gap, not coverage, and it is
    recorded here rather than papered over.

    PACED. detect_overcap sweeps every registered store; the tick fires every
    iteration, and cap drift is a slow condition, so an unpaced probe would
    re-sweep the whole registry every few minutes to restate a number that moves
    over hours. The interval is well inside any cadence the loop actually meets,
    so it does not become a declared cadence the fleet never reaches (guard-5202).

    THE CONSUMER (g-115-11717). Until then a surfaced store went only to
    core/logs/watchdog-<agent>.jsonl and one stderr line -- box-local,
    git-ignored, never synced -- and because the ratchet then keeps that store
    quiet, that one line WAS the whole alarm: on 2026-09-30 four shared stores
    sat 1.25-1.32x over cap for 20+ h with no agent told. A SHARED store
    (`machine_local` not True; an unclassifiable one counts as shared, since a
    false alarm costs one goal and a missed one costs that incident) now files
    ONE Investigate goal:

      - fleet-wide key, no agent or box in it (guard-2107): the condition and the
        goal queue are both fleet-scoped, so a box-scoped key would let every
        reducer file its own copy. One open goal covers every store that
        surfaces while it is open, and its description is a snapshot.
      - filed on `surfaced` ONLY, so the ratchet keeps its once-per-episode
        meaning: a store carried quietly never re-files. `unfiled` carries a
        filing that FAILED to the next poll, because the ratchet has already
        marked the store and will never surface it again (the g-115-2803
        lesson, as GitDriftProbe's `fired`).
      - GATED on the sweep goal's own cadence (g-115-15114): a store over cap
        between HEALTHY sweeps is the normal state of a store that bounds by
        lines -- the sweep cuts it back every cycle -- so a filing there is a
        cry-wolf, not an alarm. Measured (progress note 2026-12-15): g-115-1651
        lands every ~16.5-17.3h, yet world/board/coordination-reads.jsonl grows
        ~1000-2575 rows/day against a 5000-line bound, so it crosses 1.25x
        mid-cycle and the probe filed HIGH g-378-18231 and HIGH g-378-18505 in
        three days -- each costing a Body pass to investigate a store the next
        sweep was already about to cut back. The gate keys on the sweep goal's
        OWN record, not on this probe's state: it files only when the sweep goal
        g-115-1651 is overdue past the recorded p50 of its recent
        actual_elapsed_hours gaps (recurring-starvation-check._load_break_actuals
        -- the same basis rule, max(declared interval, demonstrated p50), that
        the starvation sweep uses so a chronically-late cadence is not read as
        starved), or when the goal is `blocked` (visibly stalled), or when the
        sweep cannot act on the store at all (a `refused-no-recovery-layer`
        store, which no sweep cadence can fix). Unreadable / never-landed /
        unreadable-cadence bases FAIL OPEN to filing, matching the probe's
        existing posture that an unclassifiable store is filed, not assumed
        local. The ratchet still marks a suppressed store, so `surfaced` will
        not name it again; the probe keeps it in `held` and re-gates it on every
        poll while it stays over cap, so it files on the first poll past the
        basis -- the alarm is delayed, never lost. A suppressed filing emits an `info` event (never `critical`, which
        would page) carrying the basis, so the log answers "was it suppressed
        and why".
      - closed when no shared store is over cap, LEVEL-triggered and not gated
        on `unfiled` or any episode flag (guard-3437).
      - no board post: the board channel is itself one of the stores this alarm
        names, and every post re-PUTs the whole object.

    Machine-local stores stay quiet, as before. `ratcheted_quiet` still rides in
    the payload so the carried debt is visible without being the alarm.
    """

    name = "store-overcap"
    INTERVAL_MIN = 60
    # One key for the whole fleet (guard-2107), under a sanctioned head
    # (gates/origin_signal.py rewrites any other, which would break exact dedup).
    # What puts the goal in the queue is its HIGH, not the head.
    GOAL_ORIGIN_SIGNAL = "drift_detected:store-overcap-shared-stores"
    # A test that ticks every probe against the real project root reaches the
    # filing and closing below: the first version of this consumer filed a real
    # goal from test_agent_watchdog_worker_role.py (guard-1094). So both refuse
    # under pytest by default; a test that stubs the boundary turns this off
    # explicitly, and one that forgets to is refused, not written.
    REFUSE_WRITES_UNDER_PYTEST = True
    # Stores named in the goal title before it elides the rest; the description
    # always names them all.
    TITLE_STORES = 3
    # The sweep goal whose cadence gates filing (): the ONLY
    # store-hygiene recurring goal (guard-1067), so naming it here is naming the
    # single process the alarm is about. A store over cap while this goal is
    # between its own cycles is the normal state of a line-bounded store, not a
    # sweep that is falling behind.
    SWEEP_GOAL_ID = "g-115-1651"

    def __init__(self, ctx: WatchdogContext) -> None:
        super().__init__(ctx)
        self.last_polled: Optional[float] = None
        # Shared stores whose goal filing failed on an earlier poll (see the
        # class docstring); persisted so a retry survives the process.
        self.unfiled: list[str] = []
        # Shared stores whose filing the cadence gate held back. The ratchet
        # has already marked them, so `surfaced` will not name them again while
        # they stay over cap; they are re-gated on every poll until they file
        # or fall back under cap, so the alarm is delayed, never lost.
        self.held: list[str] = []

    def check(self) -> list[Event]:
        now = time.time()
        if self.last_polled is not None:
            elapsed = now - self.last_polled
            # Negative elapsed means the clock moved backwards; re-poll rather
            # than trust it (the InfraComponentProbe/RetrievalIndexProbe rule).
            if 0 <= elapsed < self.INTERVAL_MIN * 60:
                return []
        self.last_polled = now
        try:
            # Lazy import inside check(), the FreshnessProbe convention: an
            # import or syntax error in the hygiene module must never crash the
            # tick that carries every other probe.
            import body_manners
            import jsonl_hygiene
            in_home = body_manners.body_present(self.ctx.project_root_path)
            rep = jsonl_hygiene.detect_overcap(record=True)
        except Exception as exc:  # advisory probe — degrade, never raise
            sys.stderr.write("[watchdog] store-overcap detect failed: %s\n" % exc)
            return []

        surfaced = list(rep.get("surfaced") or [])
        cleared = list(rep.get("ratchet_cleared") or [])
        over_now = rep.get("over_now") or {}

        # THE CONSUMER (class docstring). `machine_local is not True` is the
        # SHARED test, so an unclassifiable store (None) is filed, not assumed
        # local. In a home nothing is shared, no resident can trim a log, and
        # nothing trims its stores yet, so it is logged and not filed ().
        shared_over = [] if in_home else sorted(
            p for p, row in over_now.items()
            if (row or {}).get("machine_local") is not True)
        shared_new = [p for p in surfaced if p in shared_over]
        # A filing that failed on an earlier poll: the ratchet already marked
        # the store, so `surfaced` will never name it again. Retried only while
        # the store is still over cap.
        retry = [p for p in self.unfiled if p in shared_over and p not in shared_new]
        # A store the gate held back on an earlier poll, still over cap.
        held = [p for p in self.held
                if p in shared_over and p not in shared_new and p not in retry]
        # THE CADENCE GATE (). A store over cap between HEALTHY
        # sweeps is the normal state of a line-bounded store -- the sweep cuts
        # it back every cycle -- so filing there is a cry-wolf. The gate keys
        # on the sweep goal's OWN record (freshness + its demonstrated p50 gap),
        # not on this probe's state, and FAILS OPEN: an unreadable or
        # never-landed sweep goal, or an unreadable cadence basis, files. A
        # `refused-no-recovery-layer` store is exempt too -- no sweep cadence
        # can fix a store the sweep is structurally unable to act on.
        gate = self._sweep_gate(sorted(set(shared_new + retry + held)), rep)
        gate_ok = bool(gate["ok"])
        goal = None
        if gate_ok and (shared_new or retry or held):
            # A held store that now passes the gate files like a retry.
            retry = sorted(set(retry + held))
            goal = self._file_overcap_goal(sorted(shared_new + retry), rep)
            # Forget the stores only once the goal LANDED or an open one already
            # covers them; a genuine failure retries next poll.
            self.unfiled = ([] if goal.get("filed") or goal.get("dedup")
                            else sorted(shared_new + retry))
            self.held = []
        else:
            # Gate suppressed the filing, or nothing to file. The ratchet has
            # already marked any suppressed store, so `surfaced` will not name
            # it again: it is kept in `held` and re-gated on every poll while it
            # stays over cap, so it files on the first poll past the basis --
            # the alarm is delayed, never lost. A gate-suppressed store is NOT
            # carried in `unfiled` (that is for FAILED filings only), so it
            # cannot be double-counted.
            self.unfiled = []
            self.held = sorted(set(shared_new + retry + held))
        # Level-triggered and never gated on `unfiled` or any episode flag
        # (guard-3437): that state is box-local and ephemeral, and the box that
        # sees a store clear need not be the one that filed. It needs a real
        # measurement: `line_bounded` 0 means detect_overcap looked at nothing,
        # and an empty `over_now` over no population is not "back under cap"
        # (guard-2273).
        # In a home an old goal waits until the stores are back under cap, or its closing note would not be true yet.
        closed = None
        if not shared_over and rep.get("line_bounded") and not (in_home and over_now):
            closed = self._close_overcap_goal(rep)

        if (not surfaced and not cleared and not retry
                and not (closed or {}).get("closed")):
            return []

        # A gate-suppressed filing is an `info` event, never `critical`: it is
        # the log answering "was a filing held back, and why", not a page.
        suppressed = (not gate_ok) and bool(shared_new or retry)

        payload = {
            "surfaced": surfaced,
            "newly_over": rep.get("newly_over"),
            "regressed": rep.get("regressed"),
            "ratcheted_quiet": rep.get("ratcheted_quiet"),
            "ratchet_cleared": cleared,
            "repeat_offenders": rep.get("repeat_offenders"),
            "threshold": rep.get("threshold"),
            "regress_factor": rep.get("regress_factor"),
            "line_bounded": rep.get("line_bounded"),
            "swept": rep.get("swept"),
            "recorded": rep.get("recorded"),
            "record_error": rep.get("record_error"),
            "ratios": {p: (over_now.get(p) or {}).get("ratio")
                       for p in sorted(set(surfaced) | set(retry))},
            # Both caveats the detector attaches travel with the alarm: a
            # non-machine-local ratio is one box's reading of a shared object,
            # and a refused store is one no sweep can bring down.
            "caveat": rep.get("caveat"),
            "unbounded_by_refusal": rep.get("unbounded_by_refusal"),
            # The delivery half, so the log answers "did anyone get told".
            "shared_surfaced": shared_new,
            "retried": retry,
            "unfiled": list(self.unfiled),
            "goal": goal,
            "closed": closed,
            # The cadence gate (): why a filing was held back, or
            # the basis it keyed on when it was not.
            "sweep_gate": gate,
            "suppressed": suppressed,
        }
        if suppressed:
            return [Event(
                probe=self.name, event="store_overcap_suppressed", severity="info",
                payload=payload,
                summary=("store-overcap: %s over cap but the sweep goal %s is "
                         "between its own cycles (basis %s); no goal filed -- "
                         "the ratchet marks the store and files on the first poll "
                         "past the basis"
                         % (", ".join(sorted(set(shared_new + retry))) or "(none)",
                            self.SWEEP_GOAL_ID, gate.get("basis") or "n/a")))]
        if surfaced or retry:
            detail = ", ".join(
                "%s(%.2fx)%s" % (p, (over_now.get(p) or {}).get("ratio") or 0.0,
                                 " [retry]" if p in retry else "")
                for p in sorted(set(surfaced) | set(retry)))
            if goal is None:
                delivery = "machine-local only, no goal filed"
            elif goal.get("filed"):
                delivery = "goal %s filed" % (goal.get("goal_id") or "(id unreadable)")
            elif goal.get("dedup"):
                delivery = "an open goal already covers it"
            else:
                delivery = "goal NOT filed (%s), retrying next poll" % goal.get("error")
            return [Event(
                probe=self.name, event="store_overcap", severity="critical",
                payload=payload,
                summary=("store-overcap: %s at/past %sx cap on consecutive runs "
                         "and new-or-regressed against the ratchet (%d known "
                         "over-cap store(s) carried quietly); %s"
                         % (detail, rep.get("threshold"),
                            len(rep.get("ratcheted_quiet") or []), delivery)))]
        what = ("%s back under cap — ratchet mark dropped, so a recurrence will "
                "surface again" % ", ".join(cleared)
                if cleared else "no shared store is over cap")
        close_note = (closed or {}).get("detail")
        return [Event(
            probe=self.name, event="store_overcap_cleared", severity="info",
            payload=payload,
            summary="store-overcap cleared: %s%s" % (
                what, " (%s)" % close_note if close_note else ""))]

    def _sweep_gate(self, stores: list, rep: dict) -> dict:
        """Should a surfaced/retried store file? The cadence gate ().

        A store over cap BETWEEN healthy sweeps is the normal state of a
        line-bounded store -- the sweep cuts it back every cycle -- so filing
        there is a cry-wolf (measured: HIGH g-378-18231 + g-378-18505 in three
        days, each a Body pass to investigate a store the next sweep was about
        to cut back). The gate keys on the sweep goal's OWN record, not on this
        probe's state, so it cannot be defeated by a state reset.

        Files (ok=True) when ANY of:
          - the sweep goal g-115-1651 is `blocked` (visibly stalled, not between
            cycles);
          - a `refused-no-recovery-layer` store is in the set -- no sweep cadence
            can fix a store the sweep is structurally unable to act on;
          - the sweep goal record is unreadable, never-landed, or its cadence
            basis is unreadable -- FAIL OPEN, matching the probe's posture that
            an unclassifiable store is filed, not assumed local.

        Suppresses (ok=False) only when the sweep goal is readable, has landed at
        least once, has a readable p50 of its recent actual_elapsed_hours gaps,
        and is NOT overdue past max(declared interval_hours, that p50) -- i.e. it
        is between its own cycles, which is the healthy case.

        The p50 basis is the SAME rule recurring-starvation-check uses
        (max(declared interval, demonstrated p50), BASIS_WINDOW=5,
        BASIS_MIN_SAMPLES=3) so a chronically-late cadence is not read as
        starved. Fail-open on every error: a gate that cannot answer files.
        """
        if not stores:
            return {"ok": True, "basis": None, "reason": "no stores to gate"}
        over_now = rep.get("over_now") or {}
        refused = sorted(p for p in stores
                         if (over_now.get(p) or {}).get("action")
                         == "refused-no-recovery-layer")
        if refused:
            return {"ok": True, "basis": None,
                    "reason": "refused-no-recovery-layer store(s): %s -- no sweep "
                              "cadence can fix these" % ", ".join(refused)}
        try:
            from _paths import WORLD_DIR
            goal = self._read_sweep_goal(WORLD_DIR)
            if goal is None:
                return {"ok": True, "basis": None,
                        "reason": "sweep goal %s unreadable/never-landed -- "
                                  "fail-open (file)" % self.SWEEP_GOAL_ID}
            if goal.get("status") == "blocked":
                return {"ok": True, "basis": None,
                        "reason": "sweep goal %s is blocked -- visibly stalled"
                                  % self.SWEEP_GOAL_ID}
            last = goal.get("lastAchievedAt")
            if not last:
                return {"ok": True, "basis": None,
                        "reason": "sweep goal %s has never landed -- fail-open "
                                  "(file)" % self.SWEEP_GOAL_ID}
            interval = goal.get("interval_hours")
            interval = float(interval) if isinstance(interval, (int, float)) else None
            p50 = self._sweep_goal_p50(self.SWEEP_GOAL_ID)
            if p50 is None and interval is None:
                return {"ok": True, "basis": None,
                        "reason": "sweep goal %s has no readable cadence basis -- "
                                  "fail-open (file)" % self.SWEEP_GOAL_ID}
            basis = max(x for x in (interval, p50) if x is not None)
            from _dt import parse_naive_iso
            last_dt = parse_naive_iso(last)
            if last_dt is None:
                return {"ok": True, "basis": None,
                        "reason": "sweep goal %s lastAchievedAt unparseable -- "
                                  "fail-open (file)" % self.SWEEP_GOAL_ID}
            age_h = (datetime.now() - last_dt).total_seconds() / 3600.0
            if age_h >= basis:
                return {"ok": True, "basis": basis,
                        "reason": "sweep goal %s is %.1fh old, past its %.1fh "
                                  "basis (interval %s, p50 %s) -- overdue, file"
                                  % (self.SWEEP_GOAL_ID, age_h, basis,
                                     interval, p50)}
            return {"ok": False, "basis": basis,
                    "reason": "sweep goal %s is %.1fh old, inside its %.1fh "
                              "basis (interval %s, p50 %s) -- between healthy "
                              "cycles, suppress"
                              % (self.SWEEP_GOAL_ID, age_h, basis, interval, p50)}
        except Exception as e:  # noqa: BLE001 -- a gate that cannot answer files
            return {"ok": True, "basis": None,
                    "reason": "gate error %s: %s -- fail-open (file)"
                              % (type(e).__name__, e)}

    def _read_sweep_goal(self, world_dir):
        """The sweep goal record, or None when unreadable/never-landed.

        Direct JSONL read of the world queue (the same daemon-free posture
        pointer_freshness.open_goal_records takes), matching the goal's shape:
        `find_goal_in_aspirations` over the parsed queue, first non-superseded
        copy. Fail-open to None on any read error -- the caller treats None as
        "file".
        """
        path = Path(world_dir) / "aspirations.jsonl"
        if not path.exists():
            return None
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError:
            return None
        for ln in lines:
            ln = ln.strip()
            if not ln:
                continue
            try:
                rec = json.loads(ln)
            except json.JSONDecodeError:
                continue
            for goal in (rec.get("goals") or []):
                if goal.get("id") == self.SWEEP_GOAL_ID:
                    return goal
        return None

    @staticmethod
    def _sweep_goal_p50(goal_id: str):
        """Median of the last 5 actual_elapsed_hours gaps for goal_id, or None.

        Fleet-wide (every agent's session/streak-breaks.jsonl), the same source
        recurring-starvation-check._load_break_actuals reads, so a world goal
        closed by whichever agent picks it is not undercounted. None below 3
        samples (BASIS_MIN_SAMPLES) or on any read error -- the caller fails open.
        """
        import statistics
        try:
            from _paths import agents_root
            root = agents_root()
        except Exception:
            return None
        vals: list[float] = []
        try:
            agent_dirs = sorted(p for p in root.iterdir() if p.is_dir())
        except OSError:
            return None
        for adir in agent_dirs:
            path = adir / "session" / "streak-breaks.jsonl"
            try:
                lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
            except OSError:
                continue
            for ln in lines:
                ln = ln.strip()
                if not ln:
                    continue
                try:
                    rec = json.loads(ln)
                except json.JSONDecodeError:
                    continue
                if rec.get("goal_id") == goal_id:
                    val = rec.get("actual_elapsed_hours")
                    if isinstance(val, (int, float)) and not isinstance(val, bool) and val > 0:
                        vals.append(float(val))
        if len(vals) < 3:
            return None
        return statistics.median(vals[-5:])

    def _file_overcap_goal(self, stores: list, rep: dict) -> dict:
        """File one deduped Investigate goal. Fail-open ({filed: False, error})."""
        origin_signal = self.GOAL_ORIGIN_SIGNAL
        if self.REFUSE_WRITES_UNDER_PYTEST and os.environ.get("PYTEST_CURRENT_TEST"):
            return {"filed": False, "goal_id": None,
                    "error": "refused: running under pytest (guard-1094)"}
        try:
            from _paths import WORLD_DIR
            import importlib
            pf = importlib.import_module("pointer_freshness")
            if pf.open_goal_exists(origin_signal, WORLD_DIR, self.ctx.agent_dir):
                return {"filed": False, "dedup": True, "goal_id": None,
                        "error": "open goal exists (dedup)"}
            over_now = rep.get("over_now") or {}
            row_texts = []
            for p in stores:
                row = over_now.get(p) or {}
                # An unreadable classifier is filed as shared (check() says why),
                # so the goal must not state it as a fact.
                unread = (", machine-local classification UNREADABLE (%s), treated "
                          "as shared" % (row.get("machine_local_error") or "no reason given")
                          if row.get("machine_local") is None else "")
                row_texts.append(
                    "%s %.2fx (%s lines against a bound of %s, mode %s, dry-run sweep "
                    "action %s, owner goal %s%s)"
                    % (p, row.get("ratio") or 0.0, row.get("total"), row.get("bound"),
                       row.get("mode"), row.get("action"),
                       row.get("owner_goal") or "none declared", unread))
            rows = "; ".join(row_texts)
            shown = ", ".join(
                "%s %.2fx" % (p, (over_now.get(p) or {}).get("ratio") or 0.0)
                for p in stores[:self.TITLE_STORES])
            if len(stores) > self.TITLE_STORES:
                shown += ", +%d more" % (len(stores) - self.TITLE_STORES)
            refused = [p for p in stores if p in (rep.get("unbounded_by_refusal") or [])]
            refusal = ""
            if refused:
                refusal = ("Refused by the sweep's recovery-layer gate: %s. %s "
                           % (", ".join(refused),
                              rep.get("unbounded_by_refusal_note") or ""))
            body = {
                # Observed facts only: the cause is inferred, so it lives in the
                # description under its own label, not in the title.
                "title": ("Investigate: shared store(s) over cap on consecutive "
                          "watchdog runs — " + shown),
                "priority": "HIGH",
                "participants": ["agent"],
                "description": (
                    f"agent-watchdog StoreOvercapProbe on {self.ctx.agent_name}'s box "
                    f"found {len(stores)} SHARED line-bounded store(s) at/past "
                    f"{rep.get('threshold')}x their cap on two consecutive recorded "
                    f"runs, new or worse against its ratchet. Observed: {rows}. "
                    f"Plausible mechanism (inferred, not verified): the store-hygiene "
                    f"sweep (g-115-1651) is overdue, or cannot act on the store -- the "
                    f"dry-run action above says which when it has one. {refusal}"
                    f"This goal is the consumer the alarm lacked: before g-115-11717 a "
                    f"store_overcap event reached only a box-local log "
                    f"(core/logs/watchdog-<agent>.jsonl) that no agent reads. "
                    f"Each ratio is ONE box's reading of a shared object, and a "
                    f"read-through copy can mis-state it: re-measure with "
                    f"`bash core/scripts/jsonl-hygiene.sh detect-overcap --no-record` "
                    f"(read-only) before acting. This goal is a SNAPSHOT: the probe "
                    f"files at most one while one is open, names only the stores that "
                    f"surfaced when it was filed, and retires it once no shared store "
                    f"is over cap. Machine-local stores are carried quietly and not "
                    f"named here. Auto-filed by StoreOvercapProbe (g-115-11717)."
                ),
                "category": "framework-infrastructure",
                "origin_signal": origin_signal,
                # No intended_agent: the remedy is fleet-wide, so any Body may take it.
            }
            from _runtime_bash import BASH as _bash
            _override_reason = (
                "StoreOvercapProbe owns exact fleet-wide dedup via "
                "open_goal_exists(origin_signal) plus a close path; the "
                "prose-overlap dup gate would refuse this goal against the "
                "store-hygiene goals that share its vocabulary, and an unattended "
                "filer has no reader to surface that refusal (guard-1173).")
            proc = subprocess.run(
                [_bash, "core/scripts/aspirations-add-goal.sh", ESCALATION_ASP,
                 "--source", ESCALATION_SOURCE,
                 "--override-duplication", _override_reason],
                input=json.dumps(body, ensure_ascii=True),
                capture_output=True, text=True,
                cwd=str(self.ctx.project_root_path), timeout=60,
            )
            if proc.returncode != 0:
                return {"filed": False, "goal_id": None,
                        "error": (proc.stderr or proc.stdout or "non-zero exit").strip()[:200]}
            try:
                goal_id = json.loads(proc.stdout).get("id")
            except (json.JSONDecodeError, AttributeError):
                goal_id = None
            return {"filed": True, "goal_id": goal_id, "error": None}
        except Exception as e:  # noqa: BLE001 — filing must not kill the event
            return {"filed": False, "goal_id": None, "error": f"{type(e).__name__}: {e}"}

    def _close_overcap_goal(self, rep: dict) -> dict:
        """Retire the goal this probe filed once no shared store is over cap.

        GitDriftProbe._close_drift_goal's three narrowing guards, for the same
        reasons (guard-3437): origin_signal EQUALITY, so only goals this probe
        family filed can match; pending-or-candidate-and-unclaimed, so work someone has
        started is never yanked out from under them (guard-1007); and `skipped`,
        never `completed`, because no investigation happened. The outcome_note
        goes in BEFORE the status, so a partial failure leaves an open goal
        carrying a TRUE sentence rather than a closed one with no explanation.
        """
        origin_signal = self.GOAL_ORIGIN_SIGNAL
        if self.REFUSE_WRITES_UNDER_PYTEST and os.environ.get("PYTEST_CURRENT_TEST"):
            return {"attempted": False, "detail": "refused: running under pytest (guard-1094)"}
        try:
            from _paths import WORLD_DIR
            import importlib
            pf = importlib.import_module("pointer_freshness")
            open_goals = pf.open_goal_records(origin_signal, WORLD_DIR, self.ctx.agent_dir)
            if not open_goals:
                return {"attempted": False, "detail": None}
            closed, held = [], []
            from _runtime_bash import BASH as _bash
            note = ("agent-watchdog StoreOvercapProbe re-measured this box "
                    "(%s line-bounded stores, threshold %sx) and no shared store is "
                    "at or past its cap, so the overcap this goal was filed for is "
                    "gone on this box's reading. No investigation was performed -- "
                    "the condition resolved. The probe is retiring this goal as "
                    "`skipped`; if the status still reads open, that write did not "
                    "land and the goal is safe to close by hand. A fresh "
                    "`bash core/scripts/jsonl-hygiene.sh detect-overcap --no-record` "
                    "that still shows a shared store over cap means this box read a "
                    "stale copy: file a new goal rather than reopening this one "
                    "(g-115-11717)."
                    % (rep.get("line_bounded"), rep.get("threshold")))
            for g in open_goals:
                gid = g.get("id")
                if not gid:
                    continue
                if not pf.is_retirable(g):
                    held.append(f"{gid}:{g.get('status')}"
                                f"{'/claimed' if g.get('claimed_by') else ''}")
                    continue
                ok = True
                for field, value in _retirement_writes(note):
                    proc = subprocess.run(
                        [_bash, "core/scripts/aspirations-update-goal.sh", gid,
                         field, value, "--source", g.get("_source", "world")],
                        capture_output=True, text=True,
                        cwd=str(self.ctx.project_root_path), timeout=60,
                    )
                    if proc.returncode != 0:
                        held.append(f"{gid}:close-failed")
                        ok = False
                        break
                if ok:
                    closed.append(gid)
            parts = []
            if closed:
                parts.append("closed " + ",".join(closed))
            if held:
                parts.append("held " + ",".join(held))
            return {"attempted": True, "closed": closed, "held": held,
                    "detail": "; ".join(parts) or None}
        except Exception as e:  # noqa: BLE001 — a close failure must not kill the tick
            return {"attempted": True, "closed": [], "held": [],
                    "detail": f"error: {type(e).__name__}: {e}"}

    def to_dict(self) -> dict:
        return {"last_polled": self.last_polled, "unfiled": list(self.unfiled),
                "held": list(self.held)}

    def from_dict(self, state: dict) -> None:
        lp = state.get("last_polled")
        self.last_polled = lp if isinstance(lp, (int, float)) else None
        uf = state.get("unfiled")
        self.unfiled = sorted(str(p) for p in uf) if isinstance(uf, list) else []
        hd = state.get("held")
        self.held = sorted(str(p) for p in hd) if isinstance(hd, list) else []


class EvolutionCollisionProbe(Probe):
    """Colliding revision_id families in the evolution streams ().

    THE DEFECT IS SILENT AND ITS CLOCK IS SHORT. merge_evolution_stream keeps ONE
    row per revision_id, so rows that share an id with distinct content lose all
    but one of them at the next cross-box merge. 120 rows of one stream went that
    way over ~9 days and were found by forensics, not by any monitor; the only
    recovery source, a box's own .history, turns metadata-only after 7 days. The
    census is evolution_collision_census.py (read-only, and the re-measure the
    goal below cites); this probe is its CLOCK and its CONSUMER.

    WHY THIS SITE. It rides the tick iteration-close.sh already fires, the loop
    clock StoreOvercapProbe rides, for the same reason: the writers whose rows
    collide run only while a loop runs, so that clock is running whenever a
    collision can be created. Nothing the census reads is produced by the
    watchdog, so it does not go silent with the thing it monitors. Hourly is far
    inside the 7-day recovery window and far outside the census's cost (six
    streams, ~30 MB, 0.3 s measured).

    THE CONSUMER IS A GOAL. An event alone reaches core/logs/watchdog-<agent>.jsonl
    and one stderr line, which are box-local and read by nobody (a store_overcap
    event sat there 20+ h, g-115-11717), so a hit files ONE fleet-wide Investigate
    goal. Level-triggered with no episode flag: every poll re-reads the streams
    and, while a family stands and no goal is open, files again -- which is also
    the retry for a filing that failed. An OPEN goal is the dedup, so a standing
    family neither re-files nor re-emits. There is deliberately no auto-retire:
    the Body that takes the goal re-measures, and a goal that outlives its
    families costs one census run to close.

    A BLIND census is not a clean one. The census reports `blind` when it
    enumerated nothing, could not read a stream, or met a line that is not a JSON
    object; that is logged to stderr every poll and files nothing, because the
    population a family would be found in was not read.

    REDUCER-ONLY, EXCLUDED_DUPLICATE_SUPPRESSED's reason and true of it: the
    streams are a FLEET store, so N Bodies ticking this would report one
    collision N times. The cost is stated rather than papered over: a box running
    only a worker takes no reading (the worker loop never reaches the tick,
    g-306-240), and any reducer's copy of the shared store shows the same families.
    """

    name = "evolution-collision"
    INTERVAL_MIN = 60
    # One key for the whole fleet (guard-2107), under a sanctioned head. What puts
    # the goal in the queue is its HIGH, as for StoreOvercapProbe.
    GOAL_ORIGIN_SIGNAL = "drift_detected:evolution-stream-colliding-revision-ids"
    # The sibling filers' refusal (guard-1094): a test that ticks every probe
    # against the real project root must not file a real goal.
    REFUSE_WRITES_UNDER_PYTEST = True
    TITLE_FAMILIES = 2
    DESCRIBE_FAMILIES = 12

    def __init__(self, ctx: WatchdogContext) -> None:
        super().__init__(ctx)
        self.last_polled: Optional[float] = None

    def check(self) -> list[Event]:
        now = time.time()
        if self.last_polled is not None:
            elapsed = now - self.last_polled
            # Negative elapsed means the clock moved backwards; re-poll rather
            # than trust it (the StoreOvercapProbe rule).
            if 0 <= elapsed < self.INTERVAL_MIN * 60:
                return []
        self.last_polled = now
        try:
            # Lazy import inside check(), the FreshnessProbe convention: an import
            # error in the census must never crash the tick that carries every
            # other probe.
            import evolution_collision_census
            rep = evolution_collision_census.census()
        except Exception as exc:  # advisory probe -- degrade, never raise
            sys.stderr.write("[watchdog] evolution-collision census failed: %s\n" % exc)
            return []
        if rep.get("verdict") == "blind":
            sys.stderr.write(
                "[watchdog] evolution-collision census is BLIND (not a clean reading): "
                "enumerated=%s read=%s unreadable=%s partial=%s\n"
                % (rep.get("streams_enumerated"), rep.get("streams_read"),
                   rep.get("unreadable"), rep.get("partial")))
            return []
        families = rep.get("unrescued_families") or []
        if not families:
            return []
        goal = self._file_collision_goal(rep)
        if goal.get("dedup"):
            return []    # an open goal already covers the episode
        if goal.get("filed"):
            delivery = "goal %s filed" % (goal.get("goal_id") or "(id unreadable)")
        else:
            delivery = "goal NOT filed (%s), retrying next poll" % goal.get("error")
        return [Event(
            probe=self.name, event="evolution_collision", severity="critical",
            payload={
                "families": families[:self.DESCRIBE_FAMILIES],
                "family_count": len(families),
                "unrescued_contents": rep.get("unrescued_contents"),
                "streams_read": rep.get("streams_read"),
                "rows": rep.get("rows"),
                "goal": goal,
            },
            summary=("evolution-collision: %d unrescued colliding famil%s (%s content(s) "
                     "destroyed at the next cross-box merge unless rescued); %s"
                     % (len(families), "y" if len(families) == 1 else "ies",
                        rep.get("unrescued_contents"), delivery)))]

    def _file_collision_goal(self, rep: dict) -> dict:
        """File one deduped Investigate goal. Fail-open ({filed: False, error})."""
        origin_signal = self.GOAL_ORIGIN_SIGNAL
        if self.REFUSE_WRITES_UNDER_PYTEST and os.environ.get("PYTEST_CURRENT_TEST"):
            return {"filed": False, "goal_id": None,
                    "error": "refused: running under pytest (guard-1094)"}
        try:
            from _paths import WORLD_DIR
            import importlib
            pf = importlib.import_module("pointer_freshness")
            if pf.open_goal_exists(origin_signal, WORLD_DIR, self.ctx.agent_dir):
                return {"filed": False, "dedup": True, "goal_id": None,
                        "error": "open goal exists (dedup)"}
            fams = rep["unrescued_families"]
            shown = fams[:self.DESCRIBE_FAMILIES]
            rows = "; ".join(
                "%s :: %s (%d rows, %d distinct contents, %d with no rescue twin, differs in %s)"
                % (Path(f["stream"]).name, f["revision_id"], f["rows"],
                   f["distinct_contents"], f["unrescued_contents"],
                   ",".join(f["differing_fields"]) or "no top-level field")
                for f in shown)
            more = (" (+%d more not listed; the census names them all)"
                    % (len(fams) - len(shown)) if len(fams) > len(shown) else "")
            head = ", ".join("%s::%s" % (Path(f["stream"]).name, f["revision_id"])
                             for f in fams[:self.TITLE_FAMILIES])
            n = len(fams)
            body = {
                # Observed facts only; the cause is inferred and labelled below.
                "title": ("Investigate: %d evolution-stream revision_id %s hold content "
                          "with no rescue twin -- %s%s"
                          % (n, "family" if n == 1 else "families", head,
                             " (+%d more)" % (n - self.TITLE_FAMILIES)
                             if n > self.TITLE_FAMILIES else "")),
                "priority": "HIGH",
                "participants": ["agent"],
                "description": (
                    f"agent-watchdog EvolutionCollisionProbe on {self.ctx.agent_name}'s box "
                    f"read {rep.get('streams_read')} evolution stream(s) "
                    f"({rep.get('rows')} rows) and found {n} revision_id famil"
                    f"{'y' if n == 1 else 'ies'}: rows that share one id with DISTINCT "
                    f"content, at least one content of which has no rescue twin (a row "
                    f"whose _collision_rescue_of names the id, under another revision_id, "
                    f"with equal content). merge_evolution_stream keeps ONE row per id, so "
                    f"at the next cross-box merge up to {rep.get('unrescued_contents')} "
                    f"content(s) are destroyed silently. Observed: {rows}{more}. "
                    f"DEADLINE: .history is box-local and turns metadata-only after 7 "
                    f"days, so the box that WROTE the colliding rows holds the recovery "
                    f"source and its window closes on that clock -- find that box first. "
                    f"REMEDY (reasoned from the 2026-08-29 recovery, not measured on "
                    f"these rows): append each unrescued content under revision_id "
                    f"'<id>-rescue-<first 12 hex of sha256 of the row minus revision_id, "
                    f"_collision_rescue_of and _rescue_source>' with _collision_rescue_of "
                    f"set to the id, one locked_append_jsonl call per record (guard-5469), "
                    f"and verify by running merge_evolution_stream(raw, raw) over the live "
                    f"bytes and diffing content sets, never by row count (guard-5474); the "
                    f"tree node evolution-stream-union-by-id-collapse has the recipe. Then "
                    f"find the cause: inferred, not verified, it is one of a regression in "
                    f"make_revision_id, a new writer, or a peer on an older commit. "
                    f"RE-MEASURE (read-only): py -3 core/scripts/evolution_collision_census.py "
                    f"(exit 0 clean, 1 families, 2 blind). This goal is a SNAPSHOT: the "
                    f"probe files at most one while one is open, and does not retire it, "
                    f"so re-measure before acting and close it once the census exits 0. "
                    f"Auto-filed by EvolutionCollisionProbe (g-115-8256)."
                ),
                "category": "framework-infrastructure",
                "origin_signal": origin_signal,
                "verification": {"outcomes": [
                    "py -3 core/scripts/evolution_collision_census.py exits 0, and the "
                    "closure note names the cause of the collision",
                ]},
                # No intended_agent: the remedy is fleet-wide, so any Body may take it.
            }
            from _runtime_bash import BASH as _bash
            _override_reason = (
                "EvolutionCollisionProbe owns exact fleet-wide dedup via "
                "open_goal_exists(origin_signal); the prose-overlap dup gate would refuse "
                "this goal against the evolution-stream goals that share its vocabulary, "
                "and an unattended filer has no reader to surface that refusal "
                "(guard-1173).")
            proc = subprocess.run(
                [_bash, "core/scripts/aspirations-add-goal.sh", ESCALATION_ASP,
                 "--source", ESCALATION_SOURCE,
                 "--override-duplication", _override_reason],
                input=json.dumps(body, ensure_ascii=True),
                capture_output=True, text=True,
                cwd=str(self.ctx.project_root_path), timeout=60,
            )
            if proc.returncode != 0:
                return {"filed": False, "goal_id": None,
                        "error": (proc.stderr or proc.stdout or "non-zero exit").strip()[:200]}
            try:
                goal_id = json.loads(proc.stdout).get("id")
            except (json.JSONDecodeError, AttributeError):
                goal_id = None
            return {"filed": True, "goal_id": goal_id, "error": None}
        except Exception as e:  # noqa: BLE001 -- filing must not kill the event
            return {"filed": False, "goal_id": None, "error": f"{type(e).__name__}: {e}"}

    def to_dict(self) -> dict:
        return {"last_polled": self.last_polled}

    def from_dict(self, state: dict) -> None:
        lp = state.get("last_polled")
        self.last_polled = lp if isinstance(lp, (int, float)) else None


class CapabilityAlertProbe(Probe):
    """Alert when one of THIS agent's boxes runs with an important feature off
    (g-115-13675).

    The REPORT leg of box_capabilities.py, whose docstring has the measured gap
    (10 of 21 live Bodies with no embedding search, 2026-10-30, and no alert)
    and the other two legs. Every Body publishes its box's capability line in
    its own carrier; this reads the agent's carriers from the store of record
    and acts per (box, feature):

      - FILES one goal when a LIVE box has reported the feature off on
        POLLS_TO_ALERT consecutive polls and no open goal covers it. The goal
        store is the alert state, so the dedup survives a reset of this probe's
        box-local state. Box-scoped key, like MirrorWedgeProbe: the repair runs
        on that box, and one box's goal must not mask another's.
      - CLOSES it, level-triggered and never gated on an episode flag
        (guard-3437), when the box reports the feature on again, or has had no
        fresh carrier for a day (it left, and nothing there could ever clear
        the goal; guard-3419). Pending, unclaimed goals only, as `skipped`,
        with the observation written first (MirrorWedgeProbe's rules). Never
        on an incomplete read: a box that could not be read has not recovered.
      - EMAILS the user when something newly goes off, and once more when it
        comes back on; the user asked for both on 2026-10-30, the second
        overriding for this probe the owner's 2026-08-10 wish for no mail the
        fleet can handle itself. A box that left is closed without mail.
        Which goals have been mailed, off and back on, is part of the state, so
        a mail that an abandoned check never sent is re-derived from the goals
        still open on the next poll.

    `unknown` and stale readings neither advance nor reset a streak: absence of
    signal is not health (MirrorWedgeProbe's rule).

    REDUCER-ONLY, so NOT in WORKER_SAFE_PROBES: it keeps one lease per (box,
    feature) in the goal queue, filing and retiring it, so two Bodies ticking it
    would race those leases (the dependency-funnel and release-train reason), and
    each would mail too. The CHECK runs on every box; the report runs once per
    agent.

    PACED: one read is ~200 store reads (8.2 s measured from one box,
    2026-10-30), and the line it reads refreshes every 30 minutes. BUDGETED:
    run_tick abandons a check past its per-probe deadline and discards its
    event, so the slow writes stop short of it (FILE_BUDGET_SHARE), the mail
    goes out before the closes, and work left over is done by the next poll.
    One write can still outrun every share (a single close took 40 s on
    alpha's reducer at 14:05Z, 2026-10-30), so an overrun may cost a poll's
    event; the mailed sets keep it from costing a mail.
    """

    name = "capability-alert"
    INTERVAL_MIN = 30
    POLLS_TO_ALERT = 2
    # Same reason as StoreOvercapProbe's (guard-1094): a test that ticks every
    # probe against the real root must not file, close or mail for real.
    REFUSE_WRITES_UNDER_PYTEST = True
    # Alert rows kept for a resend after a failed delivery.
    MAX_UNSENT = 40
    # Work budget, as shares of run_tick's per-probe deadline: no filing starts
    # past FILE_BUDGET_SHARE of it and no close past CLOSE_BUDGET_SHARE.
    # Measured on alpha's reducer 2026-10-30: the read ~8 s, a filing ~10 s, a
    # close ~11 s; the poll that filed 3 goals and closed 2 overran 60 s and was
    # abandoned, and its mail landed 1 s after the cutoff.
    FILE_BUDGET_SHARE = 0.5
    CLOSE_BUDGET_SHARE = 0.6
    IN_REPLY_TO = ('2026-10-30, in chat: "I want to be alerted when an agent is '
                   'running with embedding search, other important features, '
                   'turned off"')

    def __init__(self, ctx: WatchdogContext) -> None:
        super().__init__(ctx)
        self.last_polled: Optional[float] = None
        # "<host-slug>|<feature>" -> consecutive polls that read it off.
        self.streaks: dict = {}
        # Mail rows whose mail did not go out: {kind: off, host, feature, status,
        # goal_id} or {kind: on, host, feature, goal_ids}.
        self.unsent: list = []
        # origin_signals of open goals already mailed as off / as back on. None
        # until the first poll seeds it (state written by older code has none).
        self.mailed_off: Optional[set] = None
        self.mailed_on: set = set()

    def check(self) -> list[Event]:
        now = time.time()
        if self.last_polled is not None:
            elapsed = now - self.last_polled
            # Negative elapsed means the clock moved backwards; re-poll rather
            # than trust it (the InfraComponentProbe/RetrievalIndexProbe rule).
            if 0 <= elapsed < self.INTERVAL_MIN * 60:
                return []
        self.last_polled = now
        t0 = self._clock()
        budget = _tick_deadline_env("AGENT_WATCHDOG_PROBE_DEADLINE_S", 60.0)
        try:
            # Lazy imports, the FreshnessProbe convention: an error in either
            # module must never crash the tick that carries every other probe.
            import body_manners
            import box_capabilities as bc
            import worker_stall as ws
            from _paths import WORLD_DIR, agents_root
            has_body = body_manners.body_present(self.ctx.project_root_path)
            rows, meta = ws.enumerate_carriers(Path(agents_root()))
            open_goals = bc.open_capability_goals(
                self.ctx.agent_name, WORLD_DIR, self.ctx.agent_dir)
        except Exception as exc:  # advisory probe — degrade, never raise
            sys.stderr.write("[watchdog] capability-alert read failed: %s\n" % exc)
            return []
        if open_goals is None:
            # This read is the dedup (filing passes --override-duplication), so
            # a queue it could not read must not let it file every box again.
            sys.stderr.write("[watchdog] capability-alert: goal queue unreadable, "
                             "nothing filed or closed this poll\n")
            return []
        agent = self.ctx.agent_name
        states = bc.box_states(rows, agent)
        # A partial read can still FILE (what it saw is real) but must not CLOSE.
        complete = bool(meta.get("complete")) and not meta.get("carrier_read_errors")

        off_now: dict = {}
        streaks: dict = {}
        for slug, st in states.items():
            fresh = st["live"] and st["reported"]
            for key in bc.FEATURE_KEYS:
                k = "%s|%s" % (slug, key)
                status = (st["caps"] or {}).get(key) if fresh else None
                if status is None or status == "unknown":
                    if k in self.streaks:
                        streaks[k] = self.streaks[k]
                elif status.startswith("off:"):
                    streaks[k] = self.streaks.get(k, 0) + 1
                    off_now[(slug, key)] = status
                # `ok` drops the streak.
        self.streaks = streaks

        open_now = set(open_goals)
        if self.mailed_off is None:
            # First poll on this state: the goals already open were mailed when
            # they were filed.
            self.mailed_off = set(open_now)
        # The release path (guard-3419): a goal that closed drops out, so the
        # next episode on that box is mailed again.
        self.mailed_off &= open_now
        self.mailed_on &= open_now

        filed, failed, deferred = [], [], 0
        for (slug, key), status in sorted(off_now.items()):
            if streaks.get("%s|%s" % (slug, key), 0) < self.POLLS_TO_ALERT:
                continue
            signal = bc.signal_for(key, agent, slug)
            if open_goals.get(signal):
                continue
            if has_body:
                # : this Mind's queue is its own, and the fix (an index, a library) is the
                # work of whoever builds its box. Filed HIGH here, the goal ranked first in a new
                # resident's queue. The closes below still run, so one already open can end.
                continue
            if self._clock() - t0 >= self.FILE_BUDGET_SHARE * budget:
                deferred += 1  # still off with no goal, so the next poll files it
                continue
            goal = self._file_goal(bc, key, states[slug], status, signal)
            row = {"host": states[slug]["host"], "feature": key, "status": status,
                   "goal_id": goal.get("goal_id"), "goal": goal}
            if goal.get("filed"):
                filed.append(row)
                # Queue the mail row now, not after the send: a check abandoned
                # between this filing and the send keeps the row in its state.
                self.unsent.append(dict({k: row[k] for k in ("host", "feature", "status", "goal_id")},
                                        kind="off"))
                self.mailed_off.add(signal)
            else:
                failed.append(row)

        # What the open goals say is still owed: an off mail for a goal whose
        # filing was cut off before its row was saved, and one back-on mail per
        # recovery, sent before the close (which may wait a poll or be held by a
        # claim) and only on the complete read a close needs.
        recovered = []
        for signal, goals in sorted(open_goals.items()):
            parsed = bc.parse_signal(signal, agent)
            st = states.get(parsed[1]) if parsed else None
            if not (st and st["live"] and st["reported"]):
                continue
            key = parsed[0]
            status = (st["caps"] or {}).get(key) or ""
            if status.startswith("off:") and signal not in self.mailed_off:
                self.mailed_off.add(signal)
                self.unsent.append({"kind": "off", "host": st["host"], "feature": key,
                                    "status": status, "goal_id": goals[0].get("id")})
            elif status == "ok" and complete and signal not in self.mailed_on:
                self.mailed_on.add(signal)
                row = {"kind": "on", "host": st["host"], "feature": key,
                       "goal_ids": [g.get("id") for g in goals if g.get("id")]}
                self.unsent.append(row)
                recovered.append(row)

        # Mail before the closes: they are the slow part. Fenced, so a mail that
        # raises cannot take the closes with it (guard-7699); its rows stay
        # queued for the next poll.
        notify = None
        if self.unsent:
            pending = list(self.unsent)
            try:
                notify = self._send(bc, pending, len(off_now))
            except Exception as exc:  # noqa: BLE001 — degrade, never raise
                sys.stderr.write("[watchdog] capability-alert mail failed: %s\n" % exc)
                notify = {"sent": False, "done": False,
                          "error": ("%s: %s" % (type(exc).__name__, exc))[:200]}
            self.unsent = [] if notify.get("done") else pending[-self.MAX_UNSENT:]

        closed = []
        if complete:
            for signal, goals in sorted(open_goals.items()):
                parsed = bc.parse_signal(signal, agent)
                if not parsed:
                    continue
                key, slug = parsed
                st = states.get(slug)
                if st is None or st["gone"]:
                    why = "gone"
                elif st["live"] and st["reported"] and (st["caps"] or {}).get(key) == "ok":
                    why = "ok"
                else:
                    continue
                if self._clock() - t0 >= self.CLOSE_BUDGET_SHARE * budget:
                    deferred += 1  # still recovered or gone, so the next poll closes it
                    continue
                res = self._close_goals(bc, goals, key, slug, st, why)
                closed.append({"host": (st or {}).get("host") or slug, "feature": key,
                               "why": why, "result": res})

        if not (filed or failed or closed or notify or deferred):
            return []
        payload = {
            "filed": filed, "failed": failed, "closed": closed, "notify": notify,
            "recovered": ["%s %s" % (r["host"], r["feature"]) for r in recovered],
            "deferred": deferred, "unsent": len(self.unsent), "off_now": len(off_now),
            "boxes": len(states), "complete": complete,
            "read_via": meta.get("read_via"),
            "carrier_read_errors": meta.get("carrier_read_errors"),
        }
        left = "; %d step(s) left to the next poll" % deferred if deferred else ""
        if filed or failed:
            detail = ", ".join("%s %s (%s)" % (r["host"], r["feature"], r["status"])
                               for r in filed + failed)
            return [Event(
                probe=self.name, event="capability_off", severity="critical",
                payload=payload,
                summary=("capability-alert: %s; %d filed, %d NOT filed (retrying "
                         "next poll); mail %s%s" % (
                             detail, len(filed), len(failed),
                             "sent" if (notify or {}).get("done") else "pending", left)))]
        if closed or recovered:
            back = ["%s %s %s" % (c["host"], c["feature"],
                                  "back on" if c["why"] == "ok" else "box gone")
                    for c in closed]
            shut = {(c["host"], c["feature"]) for c in closed}
            back += ["%s %s back on, goal still open" % (r["host"], r["feature"])
                     for r in recovered if (r["host"], r["feature"]) not in shut]
            mailed = ("; mail %s" % ("sent" if (notify or {}).get("done") else "pending")
                      if recovered else "")
            return [Event(
                probe=self.name, event="capability_restored", severity="info",
                payload=payload,
                summary="capability-alert: " + ", ".join(back) + mailed + left)]
        if notify:
            return [Event(
                probe=self.name, event="capability_alert_resent", severity="info",
                payload=payload,
                summary="capability-alert: resent %d alert row(s), mail %s%s" % (
                    len(pending), "sent" if notify.get("done") else "still pending", left))]
        return [Event(
            probe=self.name, event="capability_alert_deferred", severity="info",
            payload=payload,
            summary="capability-alert: %d filing or closing step(s) left to the next "
                    "poll (work budget)" % deferred)]

    def _clock(self) -> float:
        """Monotonic seconds for the work budget (a seam for tests)."""
        return time.monotonic()

    def _file_goal(self, bc, key: str, st: dict, status: str, signal: str) -> dict:
        """File one goal for (box, feature). Fail-open ({filed: False, error})."""
        if self.REFUSE_WRITES_UNDER_PYTEST and os.environ.get("PYTEST_CURRENT_TEST"):
            return {"filed": False, "goal_id": None,
                    "error": "refused: running under pytest (guard-1094)"}
        f = bc.feature(key)
        agent = self.ctx.agent_name
        host = st.get("host") or "?"
        reason = bc.reason_text(status)
        caps_at = st["caps_at"].strftime("%Y-%m-%dT%H:%M:%S") if st.get("caps_at") else "?"
        # Outside the fail-open try: _box_id() is total and must stay there.
        reducer_box = _box_id()
        try:
            from _paths import WORLD_DIR
            body = {
                "title": "Investigate: %s is off on %s's box %s (%s)" % (
                    f.label, agent, host, reason),
                "priority": "HIGH",
                "participants": ["agent"],
                "description": (
                    f"agent-watchdog CapabilityAlertProbe, on {agent}'s reducer box "
                    f"[{reducer_box}], read {agent}'s carriers and found box {host} "
                    f"reporting {f.label} as `{status}` ({reason}) on "
                    f"{self.POLLS_TO_ALERT} polls in a row, {self.INTERVAL_MIN} minutes "
                    f"apart. The line was computed at {caps_at}Z by "
                    f"core/scripts/box_capabilities.py on that box. The fix runs ON "
                    f"box {host}: a Body on another box cannot apply it, so leave this "
                    f"goal to the Body on {host} or a session that can reach that box. "
                    f"Fix: {f.remedy}. Check it on {host} with "
                    f"`python3 core/scripts/box_capabilities.py show` (the `now` "
                    f"block). This goal closes itself, as skipped, when {host} reports "
                    f"{f.label} ok again or has published no carrier for a day. The "
                    f"user asked for this alert on {self.IN_REPLY_TO}. Auto-filed by "
                    f"agent-watchdog CapabilityAlertProbe (g-115-13675)."),
                "category": "framework-infrastructure",
                "origin_signal": signal,
                # The box-local repair must reach the agent whose box it is
                # (MirrorWedgeProbe's  reason).
                "intended_agent": agent,
            }
            surface = _lane_pin_box_local_surface(agent, WORLD_DIR)
            if surface:
                body["work_surface"] = surface
            from _runtime_bash import BASH as _bash
            # The fuzzy duplicate gate would refuse box 2's goal against box 1's,
            # whose title differs only in the host. The exact origin_signal read
            # in check() is the real dedup, and the close path releases it.
            _override_reason = (
                "CapabilityAlertProbe owns exact per-box dedup via the open goals it "
                "reads by origin_signal, plus a close path; the prose-overlap gate "
                "would refuse one box's goal against another box's goal that differs "
                "only in the host.")
            proc = subprocess.run(
                [_bash, "core/scripts/aspirations-add-goal.sh", ESCALATION_ASP,
                 "--source", ESCALATION_SOURCE,
                 "--override-duplication", _override_reason],
                input=json.dumps(body, ensure_ascii=True),
                capture_output=True, text=True,
                cwd=str(self.ctx.project_root_path), timeout=60,
            )
            if proc.returncode != 0:
                return {"filed": False, "goal_id": None,
                        "error": (proc.stderr or proc.stdout or "non-zero exit").strip()[:200]}
            try:
                goal_id = json.loads(proc.stdout).get("id")
            except (json.JSONDecodeError, AttributeError):
                goal_id = None
            return {"filed": True, "goal_id": goal_id, "error": None}
        except Exception as e:  # noqa: BLE001 — filing must not kill the event
            return {"filed": False, "goal_id": None, "error": f"{type(e).__name__}: {e}"}

    def _close_goals(self, bc, goals: list, key: str, slug: str, st: Optional[dict],
                     why: str) -> dict:
        """Retire this probe's goals for one (box, feature): MirrorWedgeProbe's
        _close_wedge_goal guards (pending-or-candidate and unclaimed only,
        outcome_note before status, `skipped` never `completed`)."""
        if self.REFUSE_WRITES_UNDER_PYTEST and os.environ.get("PYTEST_CURRENT_TEST"):
            return {"attempted": False, "detail": "refused: running under pytest (guard-1094)"}
        f = bc.feature(key)
        host = (st or {}).get("host") or slug
        if why == "ok":
            caps_at = st["caps_at"].strftime("%Y-%m-%dT%H:%M:%S")
            seen = (f"box {host} reports {f.label} as ok (line computed {caps_at}Z), "
                    f"so the condition this goal was filed for is gone")
        else:
            seen = (f"box {host} has published no carrier for {self.ctx.agent_name} "
                    f"in over a day, so it has left or stopped running a Body and "
                    f"nothing there can clear this goal")
        note = (f"agent-watchdog CapabilityAlertProbe observed that {seen}. The probe "
                f"did not investigate. It is retiring this goal as `skipped`; if the "
                f"status still reads open, that write did not land and the goal is "
                f"safe to close by hand (g-115-13675).")
        try:
            import importlib
            pf = importlib.import_module("pointer_freshness")
            from _runtime_bash import BASH as _bash
            closed, held = [], []
            for g in goals:
                gid = g.get("id")
                if not gid:
                    continue
                if not pf.is_retirable(g):
                    held.append(f"{gid}:{g.get('status')}"
                                f"{'/claimed' if g.get('claimed_by') else ''}")
                    continue
                ok = True
                for field_name, value in _retirement_writes(note):
                    proc = subprocess.run(
                        [_bash, "core/scripts/aspirations-update-goal.sh", gid,
                         field_name, value, "--source", g.get("_source", "world")],
                        capture_output=True, text=True,
                        cwd=str(self.ctx.project_root_path), timeout=60,
                    )
                    if proc.returncode != 0:
                        held.append(f"{gid}:close-failed")
                        ok = False
                        break
                if ok:
                    closed.append(gid)
            return {"attempted": True, "closed": closed, "held": held}
        except Exception as e:  # noqa: BLE001 — a close failure must not kill the tick
            return {"attempted": True, "closed": [], "held": [],
                    "detail": f"error: {type(e).__name__}: {e}"}

    def _send(self, bc, rows: list, off_count: int) -> dict:
        """One email for the rows that went off or came back on. `done` means
        stop resending: sent, or refused for a reason a resend cannot fix."""
        agent = self.ctx.agent_name
        offs = [r for r in rows if r.get("kind", "off") == "off"]  # pre-kind rows were off
        ons = [r for r in rows if r.get("kind") == "on"]
        parts = []
        for key in bc.FEATURE_KEYS:
            these = [r for r in offs if r["feature"] == key]
            if not these:
                continue
            f = bc.feature(key)
            boxes = "; ".join("%s (%s, goal %s)" % (
                r["host"], bc.reason_text(r["status"]), r.get("goal_id") or "id unreadable")
                for r in these)
            parts.append("%s is OFF on: %s.\nFix, on each box: %s." % (f.label, boxes, f.remedy))
        for key in bc.FEATURE_KEYS:
            these = [r for r in ons if r["feature"] == key]
            if not these:
                continue
            boxes = "; ".join("%s (goal %s closes itself)" % (
                r["host"], ", ".join(r.get("goal_ids") or []) or "id unreadable")
                for r in these)
            parts.append("%s is back ON on: %s." % (bc.feature(key).label, boxes))
        message = (
            "You asked to hear when an agent runs with embedding search or another "
            "important feature turned off, and when it comes back on. %s's watchdog "
            "found:\n\n%s\n\n"
            "Off right now across %s's boxes: %d box/feature pair(s). Each pair has a "
            "goal, and the goal closes itself when its box reports the feature on "
            "again." % (agent, "\n\n".join(parts), agent, off_count))
        what = "; ".join(
            "%s: %s" % (label, ", ".join("%s %s" % (r["host"], r["feature"]) for r in these))
            for label, these in (("newly off", offs), ("back on", ons)) if these)
        subject = ("Feature alert: %s boxes running with a feature off" % agent if offs
                   else "Feature alert: %s boxes back on" % agent)
        res = _notify_requested_alert(
            subject, message, in_reply_to=self.IN_REPLY_TO, what_is_new=what[:300])
        # 0 sent, 3 re-routed to the board, 4 still a duplicate after the
        # retry, 2/7 refused as built: a resend cannot change any of them.
        # Everything else (no transport, transport failed, an exception, the
        # pytest refusal) is kept for the next poll.
        res["done"] = res.get("rc") in (0, 2, 3, 4, 7)
        return res

    def to_dict(self) -> dict:
        return {"last_polled": self.last_polled, "streaks": dict(self.streaks),
                "unsent": list(self.unsent),
                "mailed_off": None if self.mailed_off is None else sorted(self.mailed_off),
                "mailed_on": sorted(self.mailed_on)}

    def from_dict(self, state: dict) -> None:
        lp = state.get("last_polled")
        self.last_polled = lp if isinstance(lp, (int, float)) else None
        s = state.get("streaks")
        self.streaks = ({str(k): int(v) for k, v in s.items() if isinstance(v, int)}
                        if isinstance(s, dict) else {})
        u = state.get("unsent")
        self.unsent = [r for r in u if isinstance(r, dict)] if isinstance(u, list) else []
        mo, mn = state.get("mailed_off"), state.get("mailed_on")
        self.mailed_off = {x for x in mo if isinstance(x, str)} if isinstance(mo, list) else None
        self.mailed_on = {x for x in mn if isinstance(x, str)} if isinstance(mn, list) else set()


class PeerLivenessProbe(Probe):
    """Cross-agent liveness paging (owner directive 2026-09-05; foxtrot ~9h dark).

    THE SECOND probe here that watches boxes other than its own, and the only
    one that PAGES. foxtrot (a Windows/WSL2 tmux session, not an LXC container)
    died on an API error at 2026-09-04T22:25 and nobody was told until the owner
    restarted it by hand ~9h later: the fleet sweeper enumerates `lxc list` and
    cannot see that machine, and every in-loop detector dies with the loop it
    watches. So the reducers watch EACH OTHER from the tick that already fires
    every iteration (iteration-close.sh) -- no new cron, no new daemon, and it
    keeps working for any agent as long as ONE other reducer is alive.

    The decision table and the store reads live in peer_liveness.py (lazy-
    imported inside check() so a syntax error there can never crash the tick,
    the WorkerStallProbe pattern). What this class owns is the TRANSITION and
    PAGING policy:

      - verdict transitions are remembered across ticks in the per-agent tick
        state, so a persistent stall logs ONCE per episode and emits
        `peer_liveness_cleared` on recovery (guard-2418 class);
      - the PAGE dedup rides BOX-LOCAL state (core/logs/, never the mirrored
        tick state -- MemoryHeadroomProbe's lesson: 1,696 emails in four days
        when the dedup was re-armed by every cross-box tick), keyed by the
        peer's frozen `last_active`, so one episode pages once per box and
        re-pages only after REALERT_DEFAULT_SECONDS -- and the first page AND
        every re-page ask the fleet breadcrumb first, so the fleet sends one of
        each per window, not one per live reducer (g-115-9520);
      - the email body's first 400 chars are deterministic per episode (frozen
        stamps only, detector identity at the END), so notify_dispatch's
        fleet-wide fingerprint gate collapses the same episode seen from several
        reducers into ONE mail; a deliberate re-alert passes --allow-duplicate.

    A `slow` peer (heartbeat stale, but its diary / board / goal records moved)
    is REPORTED as an info event and never paged (guard-4180). A blind roster
    is reported as a warning, never as "all healthy" (guard-1977).

    Advisory otherwise: it never mutates any store or state.
    """
    name = "peer-liveness"
    BOX_STATE_DIR_ENV = "AGENT_WATCHDOG_PEER_BOX_STATE_DIR"
    BOX_STATE_NAME = "watchdog-peer-liveness-alert.json"
    REALERT_ENV = "AGENT_WATCHDOG_PEER_REALERT_SECONDS"
    REALERT_DEFAULT_SECONDS = 6 * 3600

    def __init__(self, ctx: WatchdogContext) -> None:
        super().__init__(ctx)
        self.prev: dict = {}  # {peer_or_"__roster__": verdict}

    def initialize(self) -> None:
        # Empty baseline on purpose: a stall already in progress at the first
        # tick is exactly the case worth reporting (WorkerStallProbe's reasoning).
        self.prev = {}

    # ── box-local paging state ────────────────────────────────────────────
    def _box_state_path(self) -> Optional[Path]:
        override = os.environ.get(self.BOX_STATE_DIR_ENV, "").strip()
        if override:
            return Path(override) / self.BOX_STATE_NAME
        if os.environ.get("PYTEST_CURRENT_TEST"):
            return None
        root = getattr(self.ctx, "project_root_path", None)
        if root is None:
            return None
        return Path(root) / "core" / "logs" / self.BOX_STATE_NAME

    def _load_box_state(self) -> dict:
        path = self._box_state_path()
        if path is None:
            return {}
        try:
            with open(path, "r", encoding="utf-8") as f:
                st = json.load(f) or {}
            return st if isinstance(st, dict) else {}
        except (OSError, ValueError, TypeError):
            return {}

    def _save_box_state(self, state: dict) -> None:
        path = self._box_state_path()
        if path is None:
            return
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(path.suffix + ".tmp")
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(state, f, indent=2, sort_keys=True)
            os.replace(tmp, path)
        except OSError:
            return

    @classmethod
    def _realert_seconds(cls) -> float:
        raw = os.environ.get(cls.REALERT_ENV, "").strip()
        if raw:
            try:
                v = float(raw)
                if v >= 0:
                    return v
            except ValueError:
                pass
        return float(cls.REALERT_DEFAULT_SECONDS)

    # ── the tick ──────────────────────────────────────────────────────────
    def check(self) -> list[Event]:
        try:
            import peer_liveness as pl  # type: ignore
            from _paths import WORLD_DIR  # type: ignore
        except Exception as e:
            sys.stderr.write(f"agent-watchdog: peer-liveness import failed: {e}\n")
            return []
        try:
            report = pl.scan(Path(WORLD_DIR), self.ctx.agent_name)
        except Exception as e:
            sys.stderr.write(f"agent-watchdog: peer-liveness scan failed: {e}\n")
            return []

        events: list[Event] = []
        seen: dict = {}

        blind = bool(report.get("blind"))
        seen["__roster__"] = "blind" if blind else "ok"
        if blind and self.prev.get("__roster__") != "blind":
            events.append(Event(
                probe=self.name, event="peer_liveness_probe_blind", severity="warning",
                payload={"blind_cause": report.get("blind_cause"),
                         "roster_provenance": report.get("roster_provenance")},
                summary=(f"peer-liveness probe cannot see the fleet "
                         f"({report.get('blind_cause')}) -- a zero-alert result here "
                         f"means UNKNOWN, not healthy"),
            ))
        elif not blind and self.prev.get("__roster__") == "blind":
            events.append(Event(
                probe=self.name, event="peer_liveness_probe_blind_cleared", severity="info",
                payload={"roster_provenance": report.get("roster_provenance")},
                summary="peer-liveness probe can see the fleet again",
            ))

        stalled_now: dict = {}
        for peer in report.get("peers") or []:
            agent = peer.get("agent")
            verdict = peer.get("verdict") or ""
            seen[agent] = verdict
            was = self.prev.get(agent) or ""
            if pl.is_alerting(verdict) and not pl.is_alerting(was):
                events.append(Event(
                    probe=self.name, event="peer_stalled", severity="critical",
                    payload={**peer, "stale_hours": report.get("stale_hours")},
                    summary=(f"PEER STALLED: {agent} -- {peer.get('reason')} "
                             f"(in_flight={peer.get('in_flight')}, phase={peer.get('live_phase')})"),
                ))
            elif verdict == pl.V_SLOW and was != pl.V_SLOW:
                events.append(Event(
                    probe=self.name, event="peer_slow", severity="info",
                    payload={**peer, "stale_hours": report.get("stale_hours")},
                    summary=f"peer slow (not paged): {agent} -- {peer.get('reason')}",
                ))
            elif pl.is_alerting(was) and not pl.is_alerting(verdict):
                events.append(Event(
                    probe=self.name, event="peer_liveness_cleared", severity="info",
                    payload={**peer},
                    summary=f"peer liveness cleared: {agent} -> {verdict}",
                ))
            if pl.is_alerting(verdict):
                stalled_now[agent] = peer

        self._page(stalled_now, report, events)
        self.prev = seen
        return events

    def _page(self, stalled: dict, report: dict, events: list) -> None:
        """Page the owner once per (peer, frozen last_active) episode per box."""
        state = self._load_box_state()
        now_ts = time.time()
        realert = self._realert_seconds()
        changed = False
        for agent, peer in stalled.items():
            since = str(peer.get("last_active") or "")
            prior = state.get(agent) if isinstance(state.get(agent), dict) else {}
            new_episode = prior.get("since") != since
            last_ts = prior.get("last_alert_ts")
            last_ts = float(last_ts) if isinstance(last_ts, (int, float)) else 0.0
            if not new_episode and (now_ts - last_ts) < realert:
                continue
            episode = _peer_stall_episode_key(agent, since)
            # FLEET-SHARED dedup (the infra-streak-notify pattern): every live
            # reducer sees the same stalled peer on the same tick, and the
            # outreach ledger is a plain local file under own-cloud, so without
            # this each box would mail the same episode once. A breadcrumb on
            # the coordination board (written through the daemon, so every box
            # reads it within seconds) means only the FIRST reducer mails; the
            # rest record `peer_stall_paged_elsewhere` and arm their own
            # re-alert clock. Fail-open: an unreadable board pages anyway.
            # A RE-ALERT asks the same question, scoped to the window
            # (): it passes --allow-duplicate below, which bypasses
            # the only other fleet-level dedup, so without this every reducer
            # that saw the episode re-paged on its own 6h clock -- 4 owner
            # pages in 19 minutes for one episode, measured 2026-09-21.
            if new_episode:
                paged_elsewhere = _peer_stall_breadcrumb_seen(episode)
            else:
                paged_elsewhere = _peer_stall_breadcrumb_seen(episode, newer_than=now_ts - realert)
            if paged_elsewhere:
                why = "paged by another box" if new_episode else "re-alerted by another box inside the window"
                state[agent] = {"since": since, "last_alert_ts": now_ts, "box": _box_id(),
                                "notified": {"sent": False, "reason": why}}
                changed = True
                events.append(Event(
                    probe=self.name, event="peer_stall_paged_elsewhere", severity="info",
                    payload={"agent": agent, "since": since, "episode": episode,
                             "new_episode": new_episode},
                    summary=(f"peer-liveness: {agent} episode {episode} was already {why} "
                             f"-- not mailing again from {_box_id()}"),
                ))
                continue
            subject, body = _peer_stall_message(peer, report, self.ctx.agent_name)
            allow = None if new_episode else (
                f"{agent} still stalled after the re-alert window; last_active unchanged at {since}")
            result = _notify_decision_needed(subject, body, allow_duplicate=allow)
            if result.get("sent"):
                _peer_stall_breadcrumb_post(agent, episode, subject)
            # Stamped AFTER the post, not at now_ts: this box's own breadcrumb
            # must predate its own clock, or its next re-alert window would
            # count that post as another box's page and suppress itself.
            state[agent] = {"since": since, "last_alert_ts": time.time(), "box": _box_id(),
                            "notified": result}
            changed = True
            events.append(Event(
                probe=self.name, event="peer_stall_paged", severity="info",
                payload={"agent": agent, "since": since, "new_episode": new_episode,
                         "episode": episode, "notified": result},
                summary=(f"peer-liveness paged the owner about {agent} "
                         f"(sent={result.get('sent')}, rc={result.get('rc')}, "
                         f"{'new episode' if new_episode else 're-alert'})"),
            ))
        for agent in list(state):
            if agent not in stalled:
                del state[agent]
                changed = True
        if changed:
            self._save_box_state(state)

    def to_dict(self) -> dict:
        return {"prev": self.prev}

    def from_dict(self, state: dict) -> None:
        prev = state.get("prev")
        self.prev = dict(prev) if isinstance(prev, dict) else {}


PEER_STALL_BREADCRUMB_TAG = "peer-stall-sent"


def _peer_stall_episode_key(agent: str, since: str) -> str:
    """Board-tag-safe episode key: one per (peer, frozen last_active)."""
    stamp = re.sub(r"[^0-9A-Za-z]+", "-", str(since or "unknown")).strip("-")
    return f"peer-stall-{agent}-{stamp}"


def _peer_stall_breadcrumb_seen(episode: str, newer_than: Optional[float] = None) -> bool:
    """True when ANY box already posted the breadcrumb for this episode.

    Reads the coordination board through board-read.sh (daemon-backed, so a
    peer box's post is visible fleet-wide within seconds). Inert under pytest
    unless AGENT_WATCHDOG_NOTIFY_ALLOW_PYTEST is set, like the mail path.
    FAIL-OPEN TOWARD PAGING: any error reads as "not seen" -- a duplicate mail
    is cheaper than a stalled agent nobody hears about.

    `newer_than` (epoch seconds) is the re-alert question (g-115-9520): only a
    breadcrumb stamped AFTER that instant counts. Board stamps are naive UTC,
    the fleet's one wall clock; a line whose stamp does not parse is skipped,
    which reads as "not seen" -- the same fail-open direction.
    """
    if os.environ.get("PYTEST_CURRENT_TEST") and not os.environ.get(
            "AGENT_WATCHDOG_NOTIFY_ALLOW_PYTEST"):
        return False
    try:
        from _runtime_bash import bash_cmd
        script = Path(__file__).resolve().parent / "board-read.sh"
        if not script.is_file():
            return False
        proc = subprocess.run(
            bash_cmd(script, "--channel", "coordination", "--tag", episode,
                     "--since", "48h", "--json"),
            capture_output=True, text=True, timeout=60,
        )
        if proc.returncode != 0:
            return False
        if newer_than is None:
            return episode in (proc.stdout or "")
        for line in (proc.stdout or "").splitlines():
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                post = json.loads(line)
                stamp = datetime.fromisoformat(str(post.get("timestamp")))
            except (ValueError, TypeError):
                continue
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=timezone.utc)
            if episode in (post.get("tags") or []) and stamp.timestamp() > newer_than:
                return True
        return False
    except Exception:  # noqa: BLE001 -- fail-open toward paging
        return False


def _peer_stall_breadcrumb_post(agent: str, episode: str, subject: str) -> dict:
    """Post the fleet-shared 'already paged' breadcrumb. Best-effort, never raises."""
    if os.environ.get("PYTEST_CURRENT_TEST") and not os.environ.get(
            "AGENT_WATCHDOG_NOTIFY_ALLOW_PYTEST"):
        return {"posted": False, "reason": "suppressed under pytest"}
    try:
        from _runtime_bash import bash_cmd
        script = Path(__file__).resolve().parent / "board-post.sh"
        if not script.is_file():
            return {"posted": False, "reason": "board-post.sh absent"}
        text = (f"PAGED THE OWNER about {agent} (episode {episode}) from {_box_id()}: {subject}. "
                f"Other reducers: do not mail this episode again; your peer-liveness probe reads "
                f"this breadcrumb by tag.")
        proc = subprocess.run(
            bash_cmd(script, "--channel", "coordination", "--type", "status",
                     "--tags", f"{PEER_STALL_BREADCRUMB_TAG},{agent},{episode}"),
            input=text, capture_output=True, text=True, timeout=60,
        )
        return {"posted": proc.returncode == 0, "rc": proc.returncode,
                "detail": (proc.stdout or proc.stderr or "").strip()[:200]}
    except Exception as exc:  # noqa: BLE001
        return {"posted": False, "reason": f"{type(exc).__name__}: {exc}"[:200]}


def _peer_stall_message(peer: dict, report: dict, detector: str) -> tuple:
    """(subject, body) for a stalled peer.

    THE FIRST 400 CHARACTERS OF THE BODY ARE THE DEDUP KEY (notification_outreach
    BODY_FP_CHARS): they carry only the peer's FROZEN stamps, so every reducer
    that sees the same episode renders the same head and the fleet-wide gate
    sends one mail. The detecting agent, box and clock go at the very end.
    """
    agent = peer.get("agent")
    sig = peer.get("signals") or {}

    def _stamp(name: str) -> str:
        s = sig.get(name) or {}
        if s.get("ts"):
            return str(s["ts"])
        return "none found" if s.get("readable") else "unreadable"

    since = str(peer.get("last_active") or "unknown")
    hours = report.get("stale_hours")
    subject = f"Fleet: {agent} looks STALLED since {since[:16]} UTC (no heartbeat, diary, board or goal activity)"
    body = (
        f"PEER STALL: {agent} has shown no sign of life for over {hours}h while its session is marked running.\n"
        f"heartbeat last_active: {since}\n"
        f"execution diary head: {_stamp('diary')}\n"
        f"last board post: {_stamp('board')}\n"
        f"last goal claim/completion: {_stamp('goals')}\n"
        f"in flight: {peer.get('in_flight')} | phase: {peer.get('live_phase')}\n"
        f"\n"
        f"WHAT TO DO: open that agent's terminal or tmux session. If it shows an API error, a dead prompt, "
        f"or a login screen, restart it with /start {agent}. If it is genuinely mid-way through a long goal, "
        f"nothing is needed; this alert re-arms after {int(PeerLivenessProbe.REALERT_DEFAULT_SECONDS // 3600)}h "
        f"and clears itself when the agent moves again.\n"
        f"\n"
        f"WHY YOU ARE HEARING THIS FROM A PEER: the fleet sweep only sees LXC containers, and an agent's own "
        f"watchdog dies with its loop. The reducers now watch each other on every iteration (probe peer-liveness, "
        f"core/scripts/agent-watchdog.py; classifier core/scripts/peer_liveness.py).\n"
        f"--\n"
        f"detected by {detector} on {_box_id()} at {report.get('checked_at')} UTC; "
        f"verdict reason: {peer.get('reason')}\n"
    )
    return subject, body


def build_probes(ctx: WatchdogContext) -> list[Probe]:
    """Single registration point. Add new probes here.

    On a worker Body the set is FILTERED, not merely reordered — see
    `WORKER_SAFE_PROBES` and the audit in `is_worker_body`. Enabling the whole
    set on a worker would install five probes that are structurally incapable
    of firing there, which reads as coverage and is not (g-306-240).

    WorkerStallProbe is deliberately NOT in WORKER_SAFE_PROBES, and that is the
    seam where the two halves of g-306-240 meet. It is the PEER-side half: it
    watches OTHER boxes and must run on the reducer, because the class it exists
    to catch (process death, lost auth) kills the in-loop tick along with the
    loop. Registering it on a worker would have each worker watching itself with
    a probe whose entire premise is out-of-process observation — coverage in
    appearance only, which is the same defect the filter below prevents.

    PeerLivenessProbe (2026-09-05) is the second peer-side probe and the only
    one that PAGES the owner; same reducer-only reasoning, same exclusion.

    BodyHoldCapProbe (g-115-12671) is reducer-only for the same reason: each
    reducer reads the Bodies of its own mind, and a worker is not the observer
    of its own stall.
    """
    probes = [
        WorkerStallProbe(ctx),
        BodyHoldCapProbe(ctx),
        PeerLivenessProbe(ctx),
        RunningSidProbe(ctx),
        HeartbeatProbe(ctx),
        ClaimHeartbeatProbe(ctx),
        StalledProbe(ctx),
        BackgroundJobProbe(ctx),
        StopHookBlockProbe(ctx),
        DaemonHealthProbe(ctx),
        ClockSkewProbe(ctx),
        FreshnessProbe(ctx),
        MirrorWedgeProbe(ctx),
        PointerLossProbe(ctx),
        LockStaleBreakProbe(ctx),
        GitIndexLockProbe(ctx),
        MemoryHeadroomProbe(ctx),
        GitDriftProbe(ctx),
        SleepChildProbe(ctx),
        HookExpiryProbe(ctx),
        ReleaseTrainProbe(ctx),
        InfraComponentProbe(ctx),
        ColdSnapshotProbe(ctx),
        DependencyFunnelProbe(ctx),
        RetrievalIndexProbe(ctx),
        StoreOvercapProbe(ctx),
        EvolutionCollisionProbe(ctx),
        CapabilityAlertProbe(ctx),
    ]
    if ctx.body_role == "worker":
        return [p for p in probes if p.name in WORKER_SAFE_PROBES]
    return probes


def is_worker_body(env: Optional[dict] = None) -> bool:
    """True when this process is a worker Body rather than the reducer.

    Reads BODY_ROLE, which the PreToolUse bash hook injects on every Bash call
    (bash-agent-inject.py) and which six other scripts already consume — an
    established signal, not a new one invented here.

    WHY THE ROLE SPLIT EXISTS AT ALL. Until g-306-240, `agent-watchdog.py --tick`
    had exactly ONE caller in the tree — iteration-close.sh — and the worker
    loop deliberately skips iteration-close. So NO probe had ever executed on a
    worker box: not StalledProbe, not HeartbeatProbe, none. Same structural fact
    behind g-306-233 (workers never pulled) and g-306-235.

    WHY FIVE PROBES ARE EXCLUDED RATHER THAN FIXED — measured on a live worker
    (2026-08-06), not inferred:
      - A worker is `agent-state=IDLE` + `agent-mode=autonomous` BY DESIGN, and
        it writes NO `runner-heartbeat` and NO `running-session-id`; its liveness
        files are `sessions/<SID>/body-heartbeat` and the syncable
        `session/body-heartbeat-<SID>.json`.
      - So `classify_stalled` returns None on a worker at its FIRST guard
        (`agent_state != "RUNNING"`), and would return None at the second anyway
        (`runner-heartbeat` absent → hb_age is None). StalledProbe is doubly
        dead here; enabling it would add a permanent no-op.
      - RunningSidProbe, HeartbeatProbe, BackgroundJobProbe and StopHookBlockProbe
        read the same reducer-shaped files and either no-op or false-fire.

    WHY StalledProbe IS NOT SIMPLY TAUGHT THE WORKER SHAPE — the measurement that
    decided it. On a worker the execution-diary records ONE entry per GOAL, at
    claim time; there is no mid-unit progress write. So diary-staleness and
    unit-duration are the SAME quantity. Measured consecutive gaps on a fleet box:
    34min, 56min, 92min, 28min, 15min — and the 92min one was a real stall while
    the others were healthy work. No threshold separates them, so a diary-based
    stall detector on a worker is a false-positive generator, and the goal's
    load-bearing negative (a healthy worker must not false-fire) is exactly what
    it would violate. Detecting a stalled worker needs a signal that advances
    DURING a unit; the diary is not one.
    """
    e = os.environ if env is None else env
    return (e.get("BODY_ROLE") or "").strip().lower() == "worker"


def run_once(ctx: WatchdogContext, log_path: Path) -> int:
    """Single snapshot — initializes each probe and emits a 'snapshot' event
    capturing current state. Useful for ad-hoc inspection or building a
    baseline before --loop. Returns number of probes inspected."""
    ctx.new_cycle()
    probes = build_probes(ctx)
    for probe in probes:
        try:
            probe.initialize()
            # Synthetic snapshot event: report current state without diff.
            if isinstance(probe, RunningSidProbe):
                snap = probe.prev_state
                event = Event(
                    probe=probe.name,
                    event="snapshot",
                    severity="info",
                    payload={
                        "current": {
                            "exists": snap.get("exists"),
                            "sid": snap.get("sid"),
                            "mtime": snap.get("mtime"),
                        }
                    },
                    include_processes=False,
                    summary=f"{probe.name}: snapshot (exists={snap.get('exists')} "
                            f"sid={(snap.get('sid') or '')[:8] or '-'})",
                )
                emit_event(ctx, log_path, event)
        except Exception as e:
            sys.stderr.write(
                f"agent-watchdog: {probe.name} initialize/snapshot failed: "
                f"{type(e).__name__}: {e}\n"
            )
    return len(probes)


def _tick_deadline_env(name: str, default: float) -> float:
    """Seconds for one tick deadline, env-overridable, invalid -> default.

    Same fail-open shape as the other AGENT_WATCHDOG_* knobs: a bad value
    degrades to the built-in default rather than refusing the tick."""
    raw = (os.environ.get(name) or "").strip()
    if raw:
        try:
            v = float(raw)
            # math.isfinite, not a bare > 0: "1e999" parses to inf, which is
            # > 0 but would silently disable the bound. A typo must degrade
            # to the default, never to unbounded.
            if math.isfinite(v) and v > 0:
                return v
        except ValueError:
            pass
    return default


def _check_with_deadline(ctx: WatchdogContext, log_path: Path,
                         probe: Probe, deadline: float) -> list:
    """Run probe.check() with a per-probe WALL-CLOCK bound ().

    A hung probe must degrade the tick (skip + log), not the close. This is
    the in-process twin of the incident the goal records: 2026-09-26T00:09-
    00:20Z, --tick ran 11 min on 5 s of CPU holding sockets to the
    own-cloud S3 endpoint — the call site's `|| true` is fail-open for
    ERRORS but had no bound on TIME, so the hang blocked the whole close
    until a manual SIGTERM.

    WHY A WORKER THREAD, NOT signals.alarm: --tick must work on Windows and
    macOS, where SIGALRM does not exist; a join(timeout) is the portable
    ceiling. WHY A THREAD AT ALL, not a lower client read_timeout: the
    hanging read (git-drift -> _team_state._backend_rows -> own-cloud
    list_dir + read_text(force_fresh=True)) already carries per-operation
    botocore bounds (connect 10 s / read 30 s / max_attempts=3, g-115-5853),
    yet the tick still hung ~11 min — the bound was per-OPERATION and the
    probe issues MANY operations per tick (list + one read per row, no
    aggregate deadline anywhere in the chain). Only a cap on the WHOLE
    probe run closes that gap, and a cap inside one probe would leave every
    future backend-reading probe unbounded again: run_tick is the single
    choke point every probe's check() passes through.

    FAULT SEMANTICS (measured, not asserted):
      - Bounded: when the deadline elapses the check is ABANDONED — its
        events are discarded and an info `tick_probe_deadline` event is
        emitted (once per deadline, never per iteration, so a persistently
        wedged probe cannot train the log reader to filter it, guard-2418
        class). The probe's in-memory state is left as the thread left it —
        possibly mid-update — but that is fail-open by construction: the
        next tick's from_dict re-seeds from the LAST SAVED state file, and
        a probe that hangs once in a row is already reporting degraded.
      - Fail-open: a raised exception or a deadlined probe is logged and
        skipped; every other probe still runs and the state file is still
        saved (the caller's contract, unchanged).
      - The hung thread is abandoned, not killed: Python threads cannot be
        stopped. A hung own-cloud read terminates on its own per-operation
        transport bound (~120 s worst case) or when the process exits —
        --tick is a FRESH PROCESS every iteration (iteration-close.sh), so
        no abandoned thread survives past this tick.
    """
    box: dict = {"events": None, "error": None}

    def _run() -> None:
        try:
            box["events"] = probe.check()
        except BaseException as e:  # noqa: BLE001 — boundary: thread -> main
            box["error"] = e

    t = threading.Thread(target=_run,
                         name=f"wd-check-{probe.name}", daemon=True)
    t.start()
    t.join(deadline)
    if t.is_alive():
        now_s = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        sys.stderr.write(
            f"agent-watchdog: {probe.name} check exceeded wall-clock bound "
            f"({deadline:.0f}s) — skipped this tick "
            f"(fail-open; hung read abandoned, dies with this process)\n"
        )
        emit_event(ctx, log_path, Event(
            probe="tick", event="tick_probe_deadline", severity="info",
            payload={
                "probe": probe.name,
                "deadline_s": deadline,
                "time": now_s,
                "reason": "check() exceeded the per-probe wall-clock bound — "
                          "skipped this tick (fail-open; state file still "
                          "saved, other probes unaffected)",
            },
            include_processes=False,
            summary=f"{probe.name}: check deadlined at {deadline:.0f}s — "
                    f"skipped this tick (fail-open)",
        ))
        return []
    err = box["error"]
    if err is not None:
        # Same stderr line the old inline try/except wrote; the test surface
        # greps it, so keep the byte shape.
        sys.stderr.write(
            f"agent-watchdog: {probe.name} check raised "
            f"{type(err).__name__}: {err}\n"
        )
        return []
    return box["events"]


def run_tick(ctx: WatchdogContext, log_path: Path, state_path: Path) -> int:
    """Single tick — load prev state, run each probe.check(), emit transitions,
    save new state. Designed for periodic invocation from iteration-close.sh.

    WALL-CLOCK BOUND (g-115-10979): each probe.check() runs under a per-probe
    deadline (_check_with_deadline, default AGENT_WATCHDOG_PROBE_DEADLINE_S
    = 60 s) and the whole loop under an aggregate budget
    (AGENT_WATCHDOG_TICK_DEADLINE_S = 120 s). A degraded own-cloud endpoint
    must degrade the tick — skip and log the hung probe — never the close.
    Both deadlines only SKIP work; the state file is still saved afterwards,
    so the tick stays fail-open, never fail-closed.

    Replaces the daemon model (run_loop) with an iteration-cadence check that
    needs no detached process and works identically on Windows/macOS/Linux.

    State file schema: {probe_name: probe.to_dict()}. Atomic .tmp + replace so
    a torn write never corrupts a future tick. Missing or corrupt file → empty
    state (first-tick baseline, no events emitted because each probe.initialize
    captures current = prev).

    Returns the number of transition events emitted. Used only for the stderr
    summary line; the script's exit code is unaffected by transition count.
    """
    ctx.new_cycle()

    # Load prior state. Missing or corrupt → empty (treat as first tick).
    prior: dict = {}
    if state_path.exists():
        try:
            with open(state_path, "r", encoding="utf-8") as f:
                prior = json.load(f) or {}
        except (json.JSONDecodeError, OSError) as e:
            sys.stderr.write(
                f"agent-watchdog: prev-state read failed ({type(e).__name__}: "
                f"{e}) — treating as first tick\n"
            )
            prior = {}

    probes = build_probes(ctx)

    # Seed each probe from prior state if available; otherwise call its
    # initialize() so it captures current state as baseline. First tick after
    # a fresh install (or after recovery clears the state file) emits no
    # events because prev == current after initialize.
    for probe in probes:
        try:
            saved = prior.get(probe.name)
            if saved is not None:
                probe.from_dict(saved)
            else:
                probe.initialize()
        except Exception as e:
            sys.stderr.write(
                f"agent-watchdog: {probe.name} seed raised "
                f"{type(e).__name__}: {e} — skipping this probe\n"
            )

    # Run each probe's check(); emit transitions. Per-probe fail-open — one
    # broken probe must not silence the others — AND wall-clock bounded
    # (): one hung own-cloud read must skip + log, never stall
    # the close. The per-probe deadline is enforced from run_tick, the single
    # choke point every probe's check() passes through, so no probe can be
    # registered unbounded again.
    per_probe_deadline = _tick_deadline_env("AGENT_WATCHDOG_PROBE_DEADLINE_S", 60.0)
    tick_deadline = _tick_deadline_env("AGENT_WATCHDOG_TICK_DEADLINE_S", 120.0)
    tick_start = time.monotonic()
    transitions = 0
    for probe in probes:
        # Aggregate budget: what this tick may still spend. A value <= 0 means
        # the loop itself has exhausted the budget — the remaining probes are
        # skipped as a GROUP (one log line, no per-probe events), which is the
        # same fail-open degradation, and it keeps a pathological tick from
        # emitting one deadline event per remaining probe.
        remaining = tick_deadline - (time.monotonic() - tick_start)
        if remaining <= 0:
            sys.stderr.write(
                f"agent-watchdog: tick wall-clock budget "
                f"({tick_deadline:.0f}s) exhausted — skipping {probe.name} "
                f"and the remaining probes this tick (fail-open; state "
                f"file still saved)\n"
            )
            continue
        probe_deadline = min(per_probe_deadline, remaining)
        # check AND emit share one try, as before the deadline wrapper: a
        # failed event write (log dir unwritable, disk full) must skip this
        # probe, not the tick or its state save.
        try:
            events = _check_with_deadline(ctx, log_path, probe, probe_deadline)
            for event in events:
                emit_event(ctx, log_path, event)
                transitions += 1
        except Exception as e:
            sys.stderr.write(
                f"agent-watchdog: {probe.name} check raised "
                f"{type(e).__name__}: {e}\n"
            )

    # Save new state atomically. .tmp + os.replace is cross-platform safe.
    new_state: dict = {}
    for probe in probes:
        try:
            new_state[probe.name] = probe.to_dict()
        except Exception as e:
            sys.stderr.write(
                f"agent-watchdog: {probe.name} to_dict raised "
                f"{type(e).__name__}: {e}\n"
            )
    try:
        state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = state_path.with_suffix(state_path.suffix + ".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(new_state, f, ensure_ascii=False, indent=2)
        os.replace(tmp, state_path)
    except OSError as e:
        sys.stderr.write(
            f"agent-watchdog: state save to {state_path} failed: {e}\n"
        )

    return transitions


# ─────────────────────────────────────────────────────────────────────────────
# Entry point
# ─────────────────────────────────────────────────────────────────────────────

def main() -> int:
    ap = argparse.ArgumentParser(
        description="Per-agent session observability probes (periodic check)."
    )
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument(
        "--tick",
        action="store_true",
        help="Periodic tick (default): load prev state, run probes, emit "
             "transitions, save new state. Invoked from iteration-close.sh.",
    )
    mode.add_argument(
        "--once",
        action="store_true",
        help="Single snapshot without diff — ad-hoc inspection only.",
    )
    ap.add_argument(
        "--log",
        type=Path,
        default=None,
        help="Override event-log path. Default: "
             "<project>/core/logs/watchdog-<agent>.jsonl",
    )
    ap.add_argument(
        "--state",
        type=Path,
        default=None,
        help="Override tick-state path. Default: "
             "<agent>/session/watchdog-prev-state.json",
    )
    args = ap.parse_args()

    agent_name = os.environ.get("MIND_AGENT", "").strip()
    if not agent_name:
        sys.stderr.write(
            "agent-watchdog: MIND_AGENT is required — refusing to run.\n"
            "  Invoke via iteration-close.sh productivity-check, or set "
            "MIND_AGENT explicitly.\n"
        )
        return 2

    root = project_root()
    # Phase 2.5.D: agent dirs live under agents/ parent — routed through the
    # canonical _paths.agent_dir() helper so AGENTS_PARENT_DIR stays in sync
    # across all 5 declared sync sites + this file (CLAUDE.md "Agent-dir
    # Resolution"). Direct `root / "agents" / name` is the sync-drift
    # landmine fresh-eyes-code F2 surfaced 2026-05-19.
    agent_dir = _paths_agent_dir(agent_name)
    if not agent_dir.exists():
        sys.stderr.write(
            f"agent-watchdog: agent directory does not exist: {agent_dir}\n"
        )
        return 3

    log_path = args.log or (root / "core" / "logs" / f"watchdog-{agent_name}.jsonl")
    state_path = args.state or (agent_dir / "session" / "watchdog-prev-state.json")
    ctx = WatchdogContext(
        agent_name=agent_name,
        agent_dir=agent_dir,
        project_root_path=root,
        body_role="worker" if is_worker_body() else "reducer",
    )
    if ctx.body_role == "worker":
        # Say so on stderr. A filtered run must never be mistaken for a full one:
        # this tick is the FIRST watchdog coverage a worker box has ever had, and
        # silence about the filtering is how partial coverage gets read as total.
        sys.stderr.write(
            "agent-watchdog: BODY_ROLE=worker — running box-level probes only "
            "(%s). The five reducer-shaped probes are SKIPPED because a worker is "
            "IDLE+autonomous by design and writes no runner-heartbeat, so they "
            "cannot fire here; see is_worker_body(). Stall/auth-death of a worker "
            "is NOT covered by this tick.\n" % ", ".join(sorted(WORKER_SAFE_PROBES))
        )

    if args.once:
        n = run_once(ctx, log_path)
        sys.stderr.write(
            f"agent-watchdog: snapshotted {n} probes for agent={agent_name} → {log_path}\n"
        )
        return 0

    # Default mode: --tick. Periodic check from iteration-close.sh; no daemon,
    # no PID file, no detachment. State persists across calls via state_path.
    transitions = run_tick(ctx, log_path, state_path)
    if transitions > 0:
        sys.stderr.write(
            f"agent-watchdog: tick agent={agent_name} → "
            f"{transitions} transition(s) logged to {log_path}\n"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
