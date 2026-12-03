#!/usr/bin/env python3
"""daemon-rss-census.py -- the daemon's resident memory under sustained hook load (, hook-tax plan A5).

    py -3 core/scripts/daemon-rss-census.py [--dir <runtime dir>] [--seconds N] [--rps R] [--json]
        [--max-kb-per-1000 K] [--interval S] [--agent A] [--sid S] [--mix empty|production] [--target-file F]
        [--vary none|session|path|both] [--target-dir D]
    py -3 core/scripts/daemon-rss-census.py --soak <hook-eval-soak.jsonl> [--ramp-cut-s N] [--max-kb-per-1000 K] [--exclude START END]... [--json]

Plan A5 makes "the RSS slope under census stays under a fixed threshold" the exit criterion that rolls a stage back, and
never numbers the threshold; the incident behind it grew 0.9 GB in 455 s. This is the instrument and the number.

THE RUN. One daemon pid (daemon.pid in the runtime dir daemon.port is in: --dir, else $RT_DIR, else mind_api/state),
three windows of --seconds each: CONTROL, LOAD, CONTROL. The pid's VmRSS is read from /proc every --interval seconds. In
the LOAD window POST /v1/hooks/eval goes out at --rps, one new connection per call as the hop client's curl makes it.
Two mixes, --mix. `empty` (the default) is context-reads-record, PostToolUse, an empty file_path: the request path of
the endpoint with no handler state behind it. `production` is the twelve served pairs in the proportions a live box
counted, PRODUCTION_CYCLE (of every 33 calls 7 presence-tick Pre, 7 presence-tick Post, 4 bash-edit-record, 1
context-reads-record, 1 evolution-record, 1 lock-symmetry-lint, 1 tree-sync-check and 1 of each of the eleven PreToolUse gates), each through its real handler, so the
presence store, the changelog, the session tracker and the edit-log cursor are written as they are in production. The one cache
those handlers keep in process that grows with traffic is capped (hooks_eval._GOAL_ID_CAP); lock-symmetry-lint keeps one verdict
per project root. bash-edit-record is sent with nothing changed under core/, so the census sees its walk and its cursor
write and never an append to the edit log, lock-symmetry-lint reads the staged project's scripts (none), and tree-sync-check
is sent the target file, a framework file, so it appends a row to the staged agent's edit log on every call.
Before its first window the production mix sends WARMUP_CYCLES passes over the cycle, one call at a time and uncounted
(the "warmup" figure in the result): the first call of each kind imports what the rest reuse, and a cold start
charged to the load reads as a leak. The empty mix imports nothing and has no warm-up. It sends ONE staged session
and ONE target file, so what it can see is retention per call; a handler that kept something per distinct path or
per session needs a run that varies them, --vary.
--vary session|path|both (production mix only) names a FRESH session (`<--sid>-v<k>`) and/or a fresh file (the k-th of the
files of --target-dir) in each pass over PRODUCTION_CYCLE, 33 calls, so a handler that keeps B bytes per distinct key grows by
B a cycle: about 37 B per 1000 calls, and the threshold sees a B above 3.5 kB. That is a stress, not the live rate: one agent's
presence log shows 1 session in 11,063 post-tool rows over 72 h, about 0.03 fresh sessions per 1000 hook calls, against this
run's 37. The daemon must bind the fresh sessions (the stand-in's --stage-sessions) or the handlers decline them
and the run reads INCONCLUSIVE; --target-dir must hold a file for every cycle the load starts, or the run is refused rather
than repeat a path. The result's "fresh" says how many keys the load named. What a PASS covers: the handlers that read the key
(presence-tick, bash-edit-record, context-reads-record and tree-sync-check read the session; evolution-record,
context-reads-record and tree-sync-check the path), at the rate above, and not a retention the run never reached.
What the band resolves is the window's: a staircase of per-key steps is read as wander, so each quarter of the window needs
several fresh keys. On the real handlers a 10 s window at 100 calls a second read a band of 148 to 175 kB per 1000 calls and
30 s read 90, and neither read PASS; the unvaried mix at 10 s reads 103 to 162 too, a growth of the load window's first
seconds and not retention per key.
--rps 0 runs three controls: what the instrument says when nothing was done, for checking its band.

THE PRODUCTION MIX WRITES STATE, into the world of the agent it names, so it is refused (exit 3) for anything but an
isolated daemon: --agent must be given (never read from $MIND_AGENT, which names a real one), must not be an agent dir
of this project, and --dir must not be this project's live mind_api/state; --target-file names an existing file inside
that daemon's scope, the path every Read and Edit envelope carries. The isolated daemon is
mind_api/tests/_rss_census_server.py on a root of its own with that agent staged. The live daemon serves the fleet, and
its own movement widens the band below.

THE STATISTIC. A least-squares slope per window. The load window's growth minus the mean of the two controls' growth,
per 1000 served calls: kB the daemon kept per 1000 calls. The controls bracket the load so a drift that is linear in
time (the daemon's own growth under the fleet's traffic, a start-up ramp) cancels instead of being charged to the load;
a bare number drawn between two regimes can pass on the wrong one, and only the contrast on the same pid is registered
(rb-10757, rb-12861).

THE BAND is BAND x the larger of two estimates of how far that difference moves by itself. One is the standard error of
the fits, which assumes independent readings. The other is the wander: the spread of each window's growth over four
equal stretches about that window's own mean, pooled over the three windows and scaled up to the window as a random walk
is, so a steady drift or a leak adds none and a step adds a lot. The first alone under-covers: on a process whose RSS
steps at random, 10 of 12 control-only runs read an excess outside it, up to 5 times its width. With the wander, 15 of
16 such runs fall inside (the one outside by a factor of 1.13). Neither is a guarantee for a regime nobody ran.

WHAT RSS CANNOT SEE. VmRSS moves when the process takes pages. Growth that fills heap the process already holds and
has freed does not move it, so a leak of heap blocks reads low until that free heap is used up, and a young daemon
holds more of it than an old one. Measured on the stand-in with one leak of 32 kB blocks that kept 1.5 MB: started with
no bytecode cache (about 44.5 MB at start, against 33.7 MB with one) it read 0.5 to 0.7 MB, 34 to 46%; started with
the cache it read 1.3 to 1.4 MB. The cause is inferred from the 11 MB, not isolated. The positive controls keep fresh
pages, which always show; a PASS from a window too short for the free heap to fill is a statement about that window.

THE VERDICT. PASS, FAIL or INCONCLUSIVE, and the last is an answer. PASS needs the whole band under the threshold and
FAIL the whole band at or over it; a band that straddles it is neither, so a daemon that moves a lot by itself cannot
buy a PASS. INCONCLUSIVE also when no call was sent, when more than ERROR_SHARE of the calls were not served (a refused
envelope exercises a different path), when daemon.pid changed during the run (a restarted daemon's first minutes are
start-up, not load) and when more than MISSING_SHARE of the readings found no VmRSS. A cold process charges its first
calls' allocations to the load, which can only push toward FAIL.

THE THRESHOLD, THRESHOLD_KB_PER_1000 = 128 kB per 1000 served calls, 131 bytes a call, in absolute terms and never a
share of the box's memory (guard-4043). The envelope this sends is 275 bytes, so a handler that kept every request body
it was sent fails with margin, and that is the least a per-call memo keeps (a test holds the threshold at no more than
half the envelope). A warm, quiet process reads under 10 kB per 1000 calls over 2000 calls, so a PASS is not noise.
Measured at 3 x 60 s and 120 calls a second on the stand-in (u27): a copy of every body kept read 488 +- 20 kB per 1000
calls, FAIL, where the four real handlers in the production mix read 5.0 +- 29.7 and 6.0 +- 22.9, PASS twice. It is a
rollback line for the endpoint's own growth; the daemon's other traffic is what the controls and the band absorb.

THE SOAK (--soak FILE, u40). This mode reads no daemon: it reads the rows the live daemon wrote about itself
(hooks_eval.enable_soak, mind_api/state/hook-eval-soak.jsonl), one every SOAK_INTERVAL_S seconds: its own VmRSS and VmHWM and
the hook calls it had answered, cumulative for the process. A daemon pid on the box this was written for lives a median 1.3
hours and its RSS ramps from its own loading, so the file is a set of per-process series and is read within each, never as
one slope over a week. A process is read from the ramp cut (--ramp-cut-s, default SOAK_CUT_S: a stated number, not a fitted
one; the report prints the verdict at four cuts so a reader sees whether the answer depends on it). Over the intervals past
the cut the growth of RSS is regressed on the served calls of the interval with a free drift per process, which is the
dose-response the census gets from its bracketing controls, and the standard error is taken over processes (the slope
re-fitted with each process left out in turn), so a burst that spans intervals, a step the daemon takes for its own reasons
and a drift that differs between processes widen the band instead of hiding in it. A window that was not production traffic (a
census run or a load test pointed at the live daemon) is named with --exclude START END, and every interval that overlaps it is
set aside whole, counted in the report and left out of the arrival rate as well. BAND times that error per 1000 served calls is the soak's RESOLUTION, the smallest excess it could
tell from zero, and the report prints it as a multiple of the threshold because it is the figure that says whether the soak
can adjudicate the threshold at all.

THE SOAK'S VERDICT. PASS needs the whole band under the threshold AND the band itself narrower than the threshold: a band
wider than the threshold cannot tell the threshold from zero, whatever its centre, so a quiet week cannot buy a PASS. It is
conservative, because the daemon's other traffic moves with the hook calls and can only have added growth to them. TRIPWIRE
is the whole band at or over the threshold. It is NOT a rollback: production charges that other traffic to the hook calls,
so it asks for the isolated census above to be run now, on the code that is live. INCONCLUSIVE otherwise, and also with no
row, fewer than SOAK_MIN_PIDS processes that reach the cut with SOAK_MIN_INTERVALS intervals, or served calls that do not
vary within any process.

EXIT. 0 PASS, 1 FAIL (--soak: TRIPWIRE), 2 INCONCLUSIVE, 3 setup error (no pid or port, a pid with no VmRSS, no agent, a
refused mix; --soak: no such file).
"""
import argparse
import collections
import datetime
import http.client
import itertools
import json
import math
import os
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

THRESHOLD_KB_PER_1000 = 128.0
BAND = 3.0
ERROR_SHARE = 0.01
MISSING_SHARE = 0.05
# RSS is counted in 4 kB pages: no window is steadier than one page's rounding
RSS_SD_FLOOR_KB = 4 / math.sqrt(12)
# the PreToolUse gates hooks_eval serves; each is sent a Bash call that runs `true`
# The last three read the file a call names; a Bash call names none, so the cycle sends them the same call and exercises their
# dispatch, not their file read.
_GATES = ("embedded-block-extraction-gate", "gradle-tests-gate", "mutation-proof-hand-roll-gate", "silent-zero-gate",
          "trailing-echo-exit-gate", "tree-yaml-validate-gate", "marker-placement-gate", "rule-vs-convention-gate",
          "session-manifest-write-gate-hook", "bash-path-resolution-hook", "post-recovery-edit-gate")
SILENT_PASS = '"exit_code": 0, "stdout": "", "stderr": ""'     # the bytes _hook_eval.sh recognises as a served call
# The mix a live box makes. Every tool call is a presence-tick Pre and a Post; the rest follow the tool: hook-eval-census.sh
# read presence-tick 897, context-reads-record 56 and evolution-record 51 of 1,004 calls (2026-10-31, before bash-edit-record
# was served), and a Body's own transcript of 3,033 tool calls (same day) read Bash 72.2%, Read 13.9%, Edit and Write 11.9%.
# Per 20 calls that is 6.7 Pre, 6.7 Post, 4.8 bash-edit-record, 0.9 context-reads-record and 0.8 evolution-record; the cycle
# is 7 / 7 / 4 / 1 / 1, which kept it at 20. The bash-edit-record share is an estimate until its own hop counter has a day behind it.
# lock-symmetry-lint and tree-sync-check run on the same Write, Edit and MultiEdit calls as evolution-record, so each takes that
# share, 1: 7 / 7 / 4 / 1 / 1 / 1 / 1 = 22. The five PreToolUse gates judged from the call alone (hooks_eval._GATE_HOOKS) run on a
# Bash call; each takes 1, an ESTIMATE: the hop counters of hook-eval-census.sh hold 6 to 363 served calls per gate against 198,972 for
# presence-tick, since they were wired, so no live proportion exists yet. The three file-reading gates (class A) join with 1 each:
# 22 + 8 = 30. The gate that reads PROJECT_ROOT (hooks_eval._ROOT_ENV_GATES) joins with 1, and also sees a Bash call that
# names no file, so the cycle exercises its dispatch: 22 + 9 = 31. bash-path-resolution-hook joins with 1 (a Bash call with no write verb, which it
# passes at its fast filter, so again its dispatch): 22 + 10 = 32. post-recovery-edit-gate joins with 1 (a Bash call is not
# a Write, Edit or MultiEdit, so it passes at once, again its dispatch): 22 + 11 = 33.
PRODUCTION_CYCLE = ((("presence-tick", "PreToolUse"),) * 7 + (("presence-tick", "PostToolUse"),) * 7 +
                    (("bash-edit-record", "PostToolUse"),) * 4 +
                    (("context-reads-record", "PostToolUse"), ("evolution-record", "PostToolUse"),
                     ("lock-symmetry-lint", "PostToolUse"), ("tree-sync-check", "PostToolUse")) +
                    tuple((name, "PreToolUse") for name in sorted(_GATES)))
# Passes over the cycle sent before the first window, uncounted. Two, not one: the second runs the branches that only a
# repeat reaches (the session tracker's "already recorded", the goal-id memo's hit), so their first-use allocations are
# warm too.
WARMUP_CYCLES = 2
# THE SOAK (--soak), each constant with what it rests on.
SOAK_INTERVAL_S = 300.0         # hooks_eval.SOAK_EVERY_S, the sampler's cadence; a test holds the two equal
SOAK_CUT_S = 4 * 3600.0         # where a process is read from: the one pid followed through its first hours was at 1.82 GB
                                # at 3.8 h and nothing yet says where its ramp ends, so this is a stated number, not a fit
SOAK_CUTS_S = (3600.0, 7200.0, 4 * 3600.0, 8 * 3600.0)      # the cuts the report prints a verdict at
SOAK_MIN_INTERVALS = 3          # a process is centred on its own mean growth, which needs three intervals to leave one spare
SOAK_MIN_PIDS = 8               # an error over fewer processes is not one; see test_a_week_without_a_leak_rarely_trips_the_wire
SOAK_START_TOLERANCE_S = 120.0  # a row whose up_s does not rise is a repeat, not a reused pid, when its start (ts - up_s) agrees to this
SOAK_HORIZON_H = 168.0          # the one-week soak of  outcome 3: the uptime a PASS can be waited for (one daemon process at a time)


def read_rss_kb(pid):
    """VmRSS of `pid` in kB, or None. Read, never size-tested: /proc files report a size of 0 (guard-3168)."""
    try:
        with open(f"/proc/{pid}/status", encoding="ascii", errors="replace") as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1])
    except (OSError, ValueError, IndexError):
        pass
    return None


def read_int(path):
    try:
        return int(Path(path).read_text(encoding="ascii").split()[0])
    except (OSError, ValueError, IndexError):
        return None


def envelope(agent, sid, cwd, hook_id="context-reads-record", event="PostToolUse", tool="Read", file_path="", command=None):
    return json.dumps({
        "v": 1, "agent": agent, "sid": sid, "cwd": cwd, "event": event, "hook_id": hook_id,
        "payload": {"session_id": sid, "hook_event_name": event, "tool_name": tool,
                    "tool_input": {"file_path": file_path} if command is None else {"command": command}},
    }).encode("utf-8")


def production_body(hook_id, event, agent, sid, cwd, target):
    """The envelope of one call of PRODUCTION_CYCLE. It names `target` as its path, except bash-edit-record's, which carries a
    Bash command, the tool it acts on. A Pre names a tool that is not Bash: the handler returns before it does anything for
    a Bash Pre."""
    if hook_id == "bash-edit-record" or hook_id in _GATES:
        return envelope(agent, sid, cwd, hook_id, event, "Bash", command="true")
    return envelope(agent, sid, cwd, hook_id, event,
                    "Edit" if hook_id in ("evolution-record", "lock-symmetry-lint", "tree-sync-check") else "Read", target)


def production_bodies(agent, sid, cwd, target):
    """One cycle of PRODUCTION_CYCLE."""
    return [production_body(hook_id, event, agent, sid, cwd, target) for hook_id, event in PRODUCTION_CYCLE]


def varied_bodies(agent, sid, cwd, target, session, paths):
    """turn -> envelope, for a load that names a fresh key in each cycle. Turn t is call t % len(PRODUCTION_CYCLE) of cycle
    t // len(PRODUCTION_CYCLE) = k, the (hook, event) the unvaried mix sends there, so the proportions do not move. Cycle k names
    the session `<sid>-v<k>` when `session`, else `sid`, and the file paths[k] when `paths` is given, else `target`."""
    n = len(PRODUCTION_CYCLE)

    def body_at(turn):
        k, (hook_id, event) = turn // n, PRODUCTION_CYCLE[turn % n]
        return production_body(hook_id, event, agent, f"{sid}-v{k}" if session else sid, cwd, paths[k] if paths else target)
    return body_at


class Load:
    """Posts `bodies` in turn at `rps` calls a second until finish(); counts what came back by outcome. With `body_at` (turn ->
    envelope) the envelope of each turn is that function's and `bodies` is not read."""

    def __init__(self, port, agent, bodies, rps, body_at=None):
        self.port, self.agent, self.bodies, self.rps, self.body_at = port, agent, bodies, rps, body_at
        self.workers = max(1, min(16, math.ceil(rps / 50)))
        self.counts = collections.Counter()
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._threads = []
        self._turn = itertools.count()          # next() on it is one C call: no two workers take the same turn

    def _call(self):
        turn = next(self._turn)
        body = self.body_at(turn) if self.body_at else self.bodies[turn % len(self.bodies)]
        try:
            conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
            try:
                conn.request("POST", "/v1/hooks/eval", body,
                             {"X-Mind-Agent": self.agent, "Content-Type": "application/json"})
                resp = conn.getresponse()
                text = resp.read().decode("utf-8", "replace")
                if resp.status != 200:
                    key = str(resp.status)
                else:
                    key = "served" if SILENT_PASS in text else "body"
            finally:
                conn.close()
        except (OSError, http.client.HTTPException):
            key = "error"
        with self._lock:
            self.counts[key] += 1

    def _run(self):
        period = self.workers / self.rps
        due = time.monotonic()
        while not self._stop.is_set():
            self._call()
            due += period
            wait = due - time.monotonic()
            if wait > 0:
                self._stop.wait(wait)
            else:
                due = time.monotonic()           # behind: send what the daemon will take, never a catch-up burst

    def start(self):
        self._threads = [threading.Thread(target=self._run, daemon=True) for _ in range(self.workers)]
        for t in self._threads:
            t.start()

    def finish(self):
        self._stop.set()
        for t in self._threads:
            t.join(timeout=10)


def warm_up(port, agent, bodies, cycles=WARMUP_CYCLES):
    """`cycles` passes over `bodies`, one call at a time and before any window; returns what came back by outcome. The
    calls are not part of the load: a daemon's first call of each kind imports and builds what the rest reuse, and a
    window that charged that to the load would read the start-up as a leak."""
    warm = Load(port, agent, bodies, 1)
    for _ in range(cycles * len(bodies)):
        warm._call()
    return warm.counts


def sample_window(pid, seconds, interval, load=None):
    """[(seconds into the window, VmRSS kB or None)], one reading per `interval`; `load` runs for exactly the window."""
    steps = max(2, round(seconds / interval))
    out = []
    if load:
        load.start()
    t0 = time.monotonic()
    try:
        for i in range(steps + 1):
            pause = t0 + i * interval - time.monotonic()
            if pause > 0:
                time.sleep(pause)
            out.append((time.monotonic() - t0, read_rss_kb(pid)))
    finally:
        if load:
            load.finish()
    return out


def fit(samples):
    """(slope in kB/s, its standard error, readings used) by least squares, or None when fewer than 3 readings."""
    pts = [(t, v) for t, v in samples if v is not None]
    n = len(pts)
    if n < 3:
        return None
    tb = sum(t for t, _ in pts) / n
    vb = sum(v for _, v in pts) / n
    sxx = sum((t - tb) ** 2 for t, _ in pts)
    if sxx <= 0:
        return None
    slope = sum((t - tb) * (v - vb) for t, v in pts) / sxx
    sse = sum((v - vb - slope * (t - tb)) ** 2 for t, v in pts)
    sd = max(math.sqrt(sse / (n - 2)), RSS_SD_FLOOR_KB)
    return slope, sd / math.sqrt(sxx), n


def wander_sd(windows, seconds, blocks=4):
    """kB a window of this length moves unevenly: the spread of its growth over `blocks` equal stretches about the
    window's own mean growth, pooled over the windows and scaled to the whole window as a random walk would be. A steady
    drift, or a leak, grows the same in every stretch and adds none; a step adds a lot. 0 when there are too few
    stretches to say."""
    ss, dof = 0.0, 0
    for w in windows:
        growth = []
        for k in range(blocks):
            lo, hi = seconds * k / blocks, seconds * (k + 1) / blocks
            part = fit([(t, v) for t, v in w if lo <= t <= hi])
            if part:
                growth.append(part[0] * (hi - lo))
        if len(growth) >= 2:
            mean = sum(growth) / len(growth)
            ss += sum((g - mean) ** 2 for g in growth)
            dof += len(growth) - 1
    return math.sqrt(ss / dof) * math.sqrt(blocks) if dof >= 3 else 0.0


def judge(fits, seconds, served, attempted, threshold, wander=0.0):
    """The verdict over the (control, load, control) fits: a dict with verdict, reason and the figures it rests on."""
    (s1, e1, _), (sl, el, _), (s2, e2, _) = fits
    excess = (sl - (s1 + s2) / 2) * seconds
    iid = seconds * math.sqrt(el ** 2 + (e1 ** 2 + e2 ** 2) / 4)
    band = BAND * max(iid, wander * math.sqrt(1.5))             # 1.5: the load window and the mean of two controls
    out = {"excess_kb": round(excess, 1), "band_kb": round(band, 1)}
    if attempted < 1:
        return {**out, "verdict": "INCONCLUSIVE",
                "reason": "no call was served, so there is no load to charge growth to"}
    if (attempted - served) / attempted > ERROR_SHARE:
        return {**out, "verdict": "INCONCLUSIVE",
                "reason": f"the load was not delivered: {attempted - served} of {attempted} calls were not served"}
    k = served / 1000
    ex, bd = excess / k, band / k
    out.update(excess_kb_per_1000=round(ex, 1), band_kb_per_1000=round(bd, 1))
    if ex - bd >= threshold:
        return {**out, "verdict": "FAIL",
                "reason": f"{ex - bd:.1f} kB per 1000 calls, the low end of the band, is at or over the threshold "
                          f"{threshold:g}"}
    if ex + bd < threshold:
        return {**out, "verdict": "PASS",
                "reason": f"{ex + bd:.1f} kB per 1000 calls, the high end of the band, is under the threshold "
                          f"{threshold:g}"}
    return {**out, "verdict": "INCONCLUSIVE",
            "reason": f"the band {ex - bd:.1f} to {ex + bd:.1f} kB per 1000 calls straddles the threshold "
                      f"{threshold:g}: a longer window or a higher rate narrows it"}


# --- THE SOAK: the rows the daemon wrote about itself under production traffic ------------------------------------------

def _epoch(ts):
    """Seconds since the epoch of a naive UTC timestamp, as the sampler writes it (the daemon runs with TZ=UTC)."""
    return datetime.datetime.fromisoformat(ts).replace(tzinfo=datetime.timezone.utc).timestamp()


def _iso(epoch):
    """The naive UTC timestamp, in the form the sampler writes, of `epoch` seconds."""
    return datetime.datetime.fromtimestamp(epoch, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")


def read_soak(path):
    """([row], skipped): the sampler's rows that carry every field the report reads, in file order. `skipped` counts the
    lines that are not JSON or lack one (a torn last line, a hand edit); a file the sampler wrote has none."""
    rows, skipped = [], 0
    for line in Path(path).read_text(encoding="utf-8", errors="replace").splitlines():
        if not line.strip():
            continue
        try:
            r = json.loads(line)
            rows.append({"t": _epoch(r["ts"]), "pid": int(r["pid"]), "up": float(r["up_s"]), "rss": float(r["rss_kb"]),
                         "hwm": float(r["hwm_kb"]), "calls": int(r["calls"]), "served": int(r["served"])})
        except (ValueError, KeyError, TypeError):
            skipped += 1
    return rows, skipped


def soak_segments(rows):
    """One segment per daemon process, in the order written. A row continues its pid's live segment while its up_s (a monotonic
    count from the process's start) passes the last one's, whatever the wall clock did meanwhile: ts is the wall clock, so a
    step of it (a time sync, a paused machine) moves ts - up_s inside one process. A row whose up_s does not pass the last one's
    is a repeat when its start (ts - up_s) is the segment's to within SOAK_START_TOLERANCE_S, counted and not used, and is
    otherwise a pid number the OS has handed out again, which starts a new segment."""
    segs, live = [], {}
    for r in rows:
        start = r["t"] - r["up"]
        seg = live.get(r["pid"])
        if seg is not None and r["up"] > seg["rows"][-1]["up"]:
            seg["rows"].append(r)
            continue
        if seg is not None and abs(start - seg["start"]) <= SOAK_START_TOLERANCE_S:
            seg["repeats"] += 1
            continue
        seg = {"pid": r["pid"], "start": start, "rows": [r], "repeats": 0}
        segs.append(seg)
        live[r["pid"]] = seg
    return segs


def soak_intervals(seg, cut_s, exclude=()):
    """([(growth kB, served calls)], dropped, [(seconds, served calls)]): one interval per pair of consecutive rows of the
    segment whose first row is at or past `cut_s` of uptime. A pair that overlaps one of the `exclude` windows ((start, end) in
    epoch seconds: a census run or a load test that was not production traffic) is set aside whole and returned third. Of the
    rest a pair is kept when its spacing is the sampler's cadence to within a half (a daemon that stalled, or a row that is
    missing, spans more) and its served counter did not go back; the others are counted as dropped."""
    kept, dropped, excluded = [], 0, []
    for a, b in zip(seg["rows"], seg["rows"][1:]):
        if a["up"] < cut_s:
            continue
        if any(a["t"] < end and b["t"] > start for start, end in exclude):
            excluded.append((b["up"] - a["up"], max(0, b["served"] - a["served"])))
            continue
        if not 0.5 * SOAK_INTERVAL_S <= b["up"] - a["up"] <= 1.5 * SOAK_INTERVAL_S or b["served"] < a["served"]:
            dropped += 1
            continue
        kept.append((b["rss"] - a["rss"], b["served"] - a["served"]))
    return kept, dropped, excluded


def soak_fit(groups):
    """(kB per served call, its standard error over processes, processes used, intervals used), or None when there is nothing
    to fit. `groups` is one list of (growth, served) intervals per process. The growth of each interval is regressed on its
    served calls with an intercept of its own for each process, which removes the drift each process has (what is left of its
    ramp, the daemon's own growth) as the census's bracketing controls do. That takes only the calls centred on the process's
    own mean: the growth's mean multiplies a sum of centred calls, which is zero. A process with fewer than SOAK_MIN_INTERVALS
    cannot be centred and is left out. The error is the delete-one-process jackknife: the slope is re-fitted with each process left out
    in turn and the error is the spread of those, so a burst that spans intervals counts once and a process that carries the
    estimate widens the band. It is used in place of the cluster-robust sandwich because a week holds only a handful of
    processes past the cut and the sandwich under-covers there (test_the_error_over_processes_is_wider_than_the_sandwich_...).
    None also when one process holds all the variation in served calls: leaving it out leaves nothing to fit."""
    cent = []
    for g in groups:
        if len(g) < SOAK_MIN_INTERVALS:
            continue
        cb = sum(c for _, c in g) / len(g)
        cent.append([(d, c - cb) for d, c in g])
    k = len(cent)
    sxx_p = [sum(x * x for _, x in g) for g in cent]
    sxu_p = [sum(x * u for u, x in g) for g in cent]
    sxx, sxu = sum(sxx_p), sum(sxu_p)
    if k < 2 or sxx <= 0 or any(sxx - a <= 0 for a in sxx_p):
        return None
    left_out = [(sxu - b) / (sxx - a) for a, b in zip(sxx_p, sxu_p)]
    mean = sum(left_out) / k
    return sxu / sxx, math.sqrt((k - 1) / k * sum((b - mean) ** 2 for b in left_out)), k, sum(len(g) for g in cent)


def soak_judge(fitted, threshold):
    """The soak's verdict over a soak_fit result: a dict with verdict, reason and the figures it rests on (kB per 1000 served
    calls). PASS needs the high end of the band under the threshold and the band narrower than it; TRIPWIRE the low end at or
    over the threshold, which production cannot tell from the daemon's other traffic and so asks for the isolated census.
    Under SOAK_MIN_PIDS processes the verdict is INCONCLUSIVE and the band it would have rides under `below_floor`, never as
    the estimate."""
    if fitted is None:
        return {"verdict": "INCONCLUSIVE",
                "reason": "fewer than two processes reach the cut with enough intervals, or the served calls do not vary "
                          "within any process, or one process holds all the variation: there is nothing to fit"}
    beta, se, k, n = fitted
    ex, bd = beta * 1000, BAND * se * 1000
    if k < SOAK_MIN_PIDS:
        # Not a verdict: the floor exists because an error over fewer processes is not one. The band it WOULD have is returned
        # under its own key so the report can say how far the soak is from a PASS, and no caller reads it as the band.
        more = (bd / threshold) ** 2           # the band falls with the square root of the data, so this is the data it needs
        return {"verdict": "INCONCLUSIVE",
                "reason": f"{k} process(es) reach the cut with at least {SOAK_MIN_INTERVALS} intervals; a band over "
                          f"processes needs {SOAK_MIN_PIDS}",
                "below_floor": {"processes": k, "excess_kb_per_1000": round(ex, 1), "band_kb_per_1000": round(bd, 1),
                                "resolution_x_threshold": round(bd / threshold, 2),
                                "data_x_for_pass": round(more, 1) if bd >= threshold else None,
                                "settled_h": round(n * SOAK_INTERVAL_S / 3600, 2)}}
    out = {"excess_kb_per_1000": round(ex, 1), "band_kb_per_1000": round(bd, 1),
           "resolution_x_threshold": round(bd / threshold, 2)}
    if ex - bd >= threshold:
        return {**out, "verdict": "TRIPWIRE",
                "reason": f"{ex - bd:,.0f} kB per 1000 served calls, the low end of the band, is at or over the threshold "
                          f"{threshold:g}. Production charges the daemon's other traffic that moves with the hook calls to "
                          "them, so this asks for the isolated census to be run now on the live code; it does not roll the "
                          "stage back"}
    if ex + bd < threshold and bd < threshold:
        return {**out, "verdict": "PASS",
                "reason": f"{ex + bd:,.0f} kB per 1000 served calls, the high end of the band, is under the threshold "
                          f"{threshold:g} and the band ({bd:,.0f}) is narrower than it; the daemon's other traffic can only "
                          "have added to the figure"}
    why = (f"the band {ex - bd:,.0f} to {ex + bd:,.0f} kB per 1000 served calls straddles the threshold {threshold:g}"
           if ex + bd >= threshold else
           f"the high end of the band {ex + bd:,.0f} is under the threshold {threshold:g} but the band is not")
    return {**out, "verdict": "INCONCLUSIVE",
            "reason": f"{why}: this soak resolves {bd:,.0f} kB per 1000 calls, {bd / threshold:,.1f} times the threshold"
                      + (", so no estimate it makes can pass or fail the threshold and the isolated census is the "
                         "instrument that can" if bd >= threshold else "")}


def soak_report(path, cut_s=SOAK_CUT_S, threshold=THRESHOLD_KB_PER_1000, exclude=()):
    """(exit code, result) for the soak file at `path`, read at ramp cut `cut_s`, with the `exclude` windows ((start, end) in
    epoch seconds) set aside: their intervals, calls and hours are in no figure but the "excluded" entry."""
    try:
        rows, skipped = read_soak(path)
    except OSError as e:
        return 3, {"error": f"cannot read {path}: {e}"}
    segs = soak_segments(rows)
    every = [soak_intervals(s, 0.0, exclude) for s in segs]
    steps = [iv for kept, _, _ in every for iv in kept]
    gone = [e for _, _, ex in every for e in ex]
    covered_h = (sum(s["rows"][-1]["up"] for s in segs) - sum(sec for sec, _ in gone)) / 3600
    span_h = (rows[-1]["t"] - rows[0]["t"]) / 3600 if rows else 0.0
    served = sum(s["rows"][-1]["served"] for s in segs) - sum(n for _, n in gone)
    cuts = sorted(set(SOAK_CUTS_S) | {cut_s})
    table = []
    for c in cuts:
        got = [soak_intervals(s, c, exclude) for s in segs]
        groups = [kept for kept, _, _ in got]
        fitted = soak_fit(groups)
        table.append({"cut_s": c, "processes": fitted[2] if fitted else sum(len(g) >= SOAK_MIN_INTERVALS for g in groups),
                      "intervals": sum(len(g) for g in groups if len(g) >= SOAK_MIN_INTERVALS),
                      "served": sum(d for g in groups if len(g) >= SOAK_MIN_INTERVALS for _, d in g),
                      "dropped": sum(n for _, n, _ in got), **soak_judge(fitted, threshold)})
    head = next(t for t in table if t["cut_s"] == cut_s)
    pids = []
    for s in sorted(segs, key=lambda s: -s["rows"][-1]["up"]):
        rs, late = s["rows"], [r for r in s["rows"] if r["up"] >= cut_s]
        slope = fit([(r["up"], r["rss"]) for r in late])
        pids.append({"pid": s["pid"], "start": _iso(s["start"]), "rows": len(rs), "hours": round(rs[-1]["up"] / 3600, 2),
                     "rss_first_kb": rs[0]["rss"], "rss_last_kb": rs[-1]["rss"], "hwm_kb": max(r["hwm"] for r in rs),
                     "served": rs[-1]["served"], "settled_kb_per_h": round(slope[0] * 3600) if slope else None})
    result = {"file": str(path), "threshold_kb_per_1000": threshold, "cut_s": cut_s,
              "rows": len(rows), "skipped": skipped, "repeats": sum(s["repeats"] for s in segs), "processes": len(segs),
              "covered_h": round(covered_h, 2), "span_h": round(span_h, 2),
              "coverage": round(covered_h / span_h, 3) if span_h > 0 else None,
              "intervals": {"kept": len(steps), "dropped": sum(n for _, n, _ in every),
                            "without_a_call": sum(1 for _, d in steps if d == 0)},
              "excluded": {"windows": [[_iso(lo), _iso(hi)] for lo, hi in exclude], "intervals": len(gone),
                           "served": sum(n for _, n in gone), "hours": round(sum(sec for sec, _ in gone) / 3600, 2)},
              "served": served, "served_per_h": round(served / covered_h, 1) if covered_h > 0 else None,
              "settled": {k: head[k] for k in ("processes", "intervals", "served", "dropped")},
              "sensitivity": table, "by_process": pids}
    if not rows:
        result.update(verdict="INCONCLUSIVE",
                      reason=f"no row in {path}: the sampler has not written one, or the file was removed. A reading with no "
                             "rows is not a reading of zero growth")
    else:
        result.update({k: head[k] for k in head if k in ("verdict", "reason", "excess_kb_per_1000", "band_kb_per_1000",
                                                         "resolution_x_threshold", "below_floor")})
    return {"PASS": 0, "TRIPWIRE": 1, "INCONCLUSIVE": 2}[result["verdict"]], result


def soak_text(r):
    """The soak report as lines; the last is the verdict."""
    out = [f"daemon-rss-soak  file={r['file']} rows={r['rows']} skipped={r['skipped']} repeats={r['repeats']} "
           f"processes={r['processes']}",
           f"coverage      {r['covered_h']} h of daemon uptime in rows over a {r['span_h']} h span ({r['coverage']}); "
           f"{r['intervals']['dropped']} intervals dropped for spacing or a counter that went back",
           f"arrival       {r['served']} served calls = {r['served_per_h']} an hour; "
           f"{r['intervals']['without_a_call']} of {r['intervals']['kept']} intervals saw none",
           f"ramp cut      {r['cut_s']:g} s: {r['settled']['processes']} processes with enough intervals past it, "
           f"{r['settled']['intervals']} intervals, {r['settled']['served']} served calls"]
    if r["excluded"]["windows"]:
        e = r["excluded"]
        out.append("excluded      " + "; ".join(f"{lo} .. {hi}" for lo, hi in e["windows"]) + f": {e['intervals']} intervals, "
                   f"{e['served']} served calls and {e['hours']} h set aside, and in no figure of this report")
    if r["by_process"]:
        out.append("by process    pid        start                hours   rss first->last kB       peak kB   served  settled kB/h")
        for p in r["by_process"][:12]:
            out.append(f"              {p['pid']:<10} {p['start']}  {p['hours']:>6}  {p['rss_first_kb']:>9.0f}->{p['rss_last_kb']:<9.0f}"
                       f" {p['hwm_kb']:>9.0f} {p['served']:>8}  {p['settled_kb_per_h'] if p['settled_kb_per_h'] is not None else '-':>11}")
        if len(r["by_process"]) > 12:
            out.append(f"              ... and {len(r['by_process']) - 12} shorter")
    if "excess_kb_per_1000" in r:
        out.append(f"estimate      excess {r['excess_kb_per_1000']:,.1f} +- {r['band_kb_per_1000']:,.1f} kB per 1000 served calls")
        out.append(f"resolution    the band is {r['resolution_x_threshold']:,.2f} times the threshold {r['threshold_kb_per_1000']:g}: "
                   "the smallest excess this soak could tell from zero")
    bf = r.get("below_floor")
    if bf:
        out.append(f"below floor   {bf['processes']} process(es) reach the cut, under the floor of {SOAK_MIN_PIDS}, so no verdict rests on this: "
                   f"the estimate would be excess {bf['excess_kb_per_1000']:,.1f} +- {bf['band_kb_per_1000']:,.1f} kB per 1000 served "
                   f"calls, a band {bf['resolution_x_threshold']:,.2f} times the threshold {r['threshold_kb_per_1000']:g}")
        more = bf["data_x_for_pass"]
        if more is None:
            out.append(f"pass reach    the band is already under the threshold; a PASS waits on processes ({SOAK_MIN_PIDS} needed)")
        else:
            need_h = bf["settled_h"] * more
            out.append("pass reach    the band falls at best with the square root of the data, so a PASS needs at least about "
                       + (f"{more:,.1f}" if more < 10 else f"{more:,.0f}") + f" times this soak's {bf['settled_h']:g} h of settled uptime, "
                       f"{need_h:,.0f} h, " + (f"more than the {SOAK_HORIZON_H:g} h a one-week soak holds: a PASS is unreachable inside it "
                                               "and the isolated census is the instrument that can"
                                               if need_h > SOAK_HORIZON_H else f"which the {SOAK_HORIZON_H:g} h of a one-week soak can hold "
                                               f"if the band falls that fast, and a PASS also waits on processes ({SOAK_MIN_PIDS} needed)"))
    for t in r["sensitivity"]:
        figure = (f"{t['excess_kb_per_1000']:,.1f} +- {t['band_kb_per_1000']:,.1f}" if "excess_kb_per_1000" in t else "-")
        out.append(f"cut {t['cut_s']:>7g} s  processes={t['processes']} intervals={t['intervals']} served={t['served']} "
                   f"excess={figure} -> {t['verdict']}")
    out.append(f"VERDICT: {r['verdict']} -- {r['reason']}")
    return out


def refuse_production(args, rt):
    """Why --mix production may not be sent to the daemon whose runtime dir is `rt`, or None. The mix WRITES state into
    the world of the agent it names, so what it names has to be an isolated daemon's (THE PRODUCTION MIX, above)."""
    if not args.agent:
        return "the production mix names its agent: pass --agent (never read from $MIND_AGENT, which names a real one)"
    if rt.resolve() == (ROOT / "mind_api" / "state").resolve():
        return f"{rt} is this project's live runtime dir: the production mix writes state into its agent's world"
    here = str(Path(__file__).resolve().parent)
    if here not in sys.path:
        sys.path.insert(0, here)
    from _paths import agent_dir
    if agent_dir(args.agent).exists():
        return (f"agent {args.agent!r} is an agent of this project: the production mix would write presence, changelog "
                "and tracker state for it. Name an agent that only an isolated daemon has")
    target = Path(args.target_file) if args.target_file else None
    if target is None or not target.is_absolute() or not target.is_file():
        return "the production mix needs --target-file: the absolute path of an existing file in the daemon's scope"
    return None


def vary_plan(args):
    """(paths, refusal) for --vary: `paths` is the file each cycle names when the run varies the path, else None, and
    `refusal` is why the run cannot be as fresh as it says, else None.

    A key is fresh each cycle, so a handler that keeps B bytes per distinct session or path grows by B a cycle. That holds only
    while no key repeats: a directory with fewer files than the cycles the load will start would name a path twice, and the run
    would be weaker than its name says, so it is refused with the count and not run."""
    if args.vary == "none":
        return None, None
    if args.mix != "production":
        return None, ("--vary needs --mix production: the empty mix returns before its handler keeps anything per session "
                      "or path, so varying them tests nothing")
    if args.vary == "session":
        return None, None
    where = Path(args.target_dir) if args.target_dir else None
    if where is None or not where.is_absolute() or not where.is_dir():
        return None, "--vary path needs --target-dir: the absolute path of an existing directory of files in the daemon's scope"
    skip = Path(args.target_file).resolve() if args.target_file else None
    pool = sorted(str(p) for p in where.iterdir() if p.is_file() and not p.name.startswith(".") and p.resolve() != skip)
    need = math.ceil(args.rps * args.seconds / len(PRODUCTION_CYCLE)) + 2
    if len(pool) < need:
        return None, (f"--vary path names a fresh file each cycle: {args.rps:g} calls a second for {args.seconds:g} s starts about "
                      f"{need} cycles and {where} holds {len(pool)} usable files (a hidden file and the target are not usable)")
    return pool, None


def run(args):
    rt = Path(args.dir)
    if args.mix == "production":
        refusal = refuse_production(args, rt)
        if refusal:
            return 3, {"error": refusal}
    paths, refusal = vary_plan(args)
    if refusal:
        return 3, {"error": refusal}
    pid, port = read_int(rt / "daemon.pid"), read_int(rt / "daemon.port")
    if pid is None or port is None:
        return 3, {"error": f"no daemon.pid and daemon.port in {rt}"}
    agent = args.agent or os.environ.get("MIND_AGENT")
    if not agent:
        return 3, {"error": "no agent: pass --agent or set MIND_AGENT"}
    if read_rss_kb(pid) is None:
        return 3, {"error": f"pid {pid} (from {rt / 'daemon.pid'}) has no VmRSS: not a live process on this host"}

    bodies = (production_bodies(agent, args.sid, str(ROOT), args.target_file) if args.mix == "production"
              else [envelope(agent, args.sid, str(ROOT))])
    warmup = warm_up(port, agent, bodies) if args.mix == "production" and args.rps > 0 else collections.Counter()
    body_at = (varied_bodies(agent, args.sid, str(ROOT), args.target_file, args.vary in ("session", "both"), paths)
               if args.vary != "none" else None)
    load = Load(port, agent, bodies, args.rps, body_at) if args.rps > 0 else None
    windows = [sample_window(pid, args.seconds, args.interval, during) for during in (None, load, None)]
    pid_after = read_int(rt / "daemon.pid")
    fits = [fit(w) for w in windows]
    counts = load.counts if load else collections.Counter()
    served = counts.get("served", 0)
    attempted = sum(counts.values())
    cycles = math.ceil(attempted / len(PRODUCTION_CYCLE))         # passes over the cycle the load started: one fresh key each
    readings = [v for w in windows for _, v in w]
    carried = [v for v in readings if v is not None]
    result = {
        "dir": str(rt), "pid": pid, "port": port, "seconds": args.seconds, "interval_s": args.interval, "rps": args.rps,
        "mix": args.mix, "vary": args.vary, "threshold_kb_per_1000": args.max_kb_per_1000,
        "fresh": {"sessions": cycles if args.vary in ("session", "both") else 0,
                  "paths": cycles if args.vary in ("path", "both") else 0},
        "calls": {"attempted": attempted, "served": served,
                  "other": {k: v for k, v in sorted(counts.items()) if k != "served"}},
        "warmup": {"attempted": sum(warmup.values()), "served": warmup.get("served", 0)},
        "readings": {"expected": len(readings), "carried": len(carried)},
        "rss_kb": {"first": carried[0] if carried else None, "last": carried[-1] if carried else None,
                   "peak": max(carried) if carried else None},
        "slope_kb_per_min": {name: (round(f[0] * 60, 2) if f else None)
                             for name, f in zip(("control_1", "load", "control_2"), fits)},
    }
    if pid_after != pid:
        verdict = {"verdict": "INCONCLUSIVE", "reason": f"daemon.pid changed from {pid} to {pid_after} during the run"}
    elif len(carried) < (1 - MISSING_SHARE) * len(readings) or None in fits:
        verdict = {"verdict": "INCONCLUSIVE",
                   "reason": f"{len(readings) - len(carried)} of {len(readings)} readings found no VmRSS: "
                             "the pid stopped answering"}
    else:
        wander = wander_sd(windows, args.seconds)
        verdict = {**judge(fits, args.seconds, served, attempted, args.max_kb_per_1000, wander),
                   "wander_kb": round(wander, 1)}
    result.update(verdict)
    return {"PASS": 0, "FAIL": 1, "INCONCLUSIVE": 2}[result["verdict"]], result


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--dir", default=os.environ.get("RT_DIR") or str(ROOT / "mind_api" / "state"),
                    help="runtime dir holding daemon.pid and daemon.port (default: $RT_DIR, else mind_api/state)")
    ap.add_argument("--seconds", type=float, default=90, help="length of each of the three windows")
    ap.add_argument("--interval", type=float, default=1.0, help="seconds between VmRSS readings")
    ap.add_argument("--rps", type=float, default=100, help="calls per second in the load window; 0 = three controls")
    ap.add_argument("--max-kb-per-1000", type=float, default=THRESHOLD_KB_PER_1000, help="the threshold")
    ap.add_argument("--agent", help="agent named in the envelope and the X-Mind-Agent header (default: $MIND_AGENT, "
                                    "which --mix production never reads)")
    ap.add_argument("--sid", default="daemon-rss-census", help="session id named in the envelope")
    ap.add_argument("--mix", choices=("empty", "production"), default="empty",
                    help="empty: the endpoint's request path alone; production: the five served pairs through their "
                         "handlers, which write state (isolated daemons only)")
    ap.add_argument("--target-file", help="--mix production: absolute path of an existing file in the daemon's scope")
    ap.add_argument("--vary", choices=("none", "session", "path", "both"), default="none",
                    help="--mix production: name a fresh session and/or a fresh file in every pass over the cycle, so what a "
                         "handler keeps per distinct key shows (default: one session and one file)")
    ap.add_argument("--target-dir", help="--vary path: absolute path of a directory of files in the daemon's scope, one per cycle")
    ap.add_argument("--soak", metavar="FILE",
                    help="read the rows the daemon wrote about itself (hook-eval-soak.jsonl) instead of running a census")
    ap.add_argument("--ramp-cut-s", type=float, default=SOAK_CUT_S,
                    help="--soak: the uptime a process is read from (default %(default)g)")
    ap.add_argument("--exclude", nargs=2, action="append", default=[], metavar=("START", "END"),
                    help="--soak: a window of the file's own timestamps (naive UTC, like 2026-11-03T00:00:00) that was not "
                         "production traffic, such as a census run or a load test against the live daemon; every interval "
                         "that overlaps it is set aside. Repeat for more")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    if args.seconds <= 0 or args.interval <= 0 or args.rps < 0:
        ap.error("--seconds and --interval must be positive and --rps not negative")
    if args.ramp_cut_s < 0:
        ap.error("--ramp-cut-s must not be negative")
    if args.soak and args.max_kb_per_1000 <= 0:
        ap.error("--soak: --max-kb-per-1000 must be above zero; the band is reported as a multiple of it")
    try:
        windows = [(_epoch(lo), _epoch(hi)) for lo, hi in args.exclude]
    except ValueError as e:
        ap.error(f"--exclude takes two timestamps like 2026-11-03T00:00:00: {e}")
    if any(lo >= hi for lo, hi in windows):
        ap.error("--exclude: START must be before END")
    if args.soak:
        rc, result = soak_report(args.soak, args.ramp_cut_s, args.max_kb_per_1000, windows)
        if rc == 3:
            print(json.dumps(result), file=sys.stderr)
        elif args.json:
            print(json.dumps(result, indent=1))
        else:
            print("\n".join(soak_text(result)))
        return rc
    rc, result = run(args)
    if args.json or rc == 3:
        print(json.dumps(result, indent=1 if args.json else None), file=sys.stderr if rc == 3 else sys.stdout)
    else:
        c, r = result["calls"], result["rss_kb"]
        print(f"daemon-rss-census  dir={result['dir']} pid={result['pid']} "
              f"windows=3x{args.seconds:g}s rps={args.rps:g} mix={args.mix}")
        print("slope kB/min  " + "  ".join(f"{k}={v}" for k, v in result["slope_kb_per_min"].items()))
        if args.vary != "none":
            print(f"fresh keys    sessions={result['fresh']['sessions']} paths={result['fresh']['paths']} (--vary {args.vary})")
        w = result["warmup"]
        print(f"calls         attempted={c['attempted']} served={c['served']} other={c['other']}"
              + (f" (after {w['served']}/{w['attempted']} warm-up calls, not counted)" if w["attempted"] else ""))
        print(f"rss kB        first={r['first']} last={r['last']} peak={r['peak']}")
        excess = f"{result.get('excess_kb')} kB +- {result.get('band_kb')}"
        if "excess_kb_per_1000" in result:
            excess += f" = {result['excess_kb_per_1000']} +- {result['band_kb_per_1000']} kB per 1000 calls"
        print(f"excess        {excess}")
        print(f"VERDICT: {result['verdict']} -- {result['reason']}")
    return rc


if __name__ == "__main__":
    sys.exit(main())
