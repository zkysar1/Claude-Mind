#!/usr/bin/env python3
"""daemon-rss-census.py -- the daemon's resident memory under sustained hook load (, hook-tax plan A5).

    py -3 core/scripts/daemon-rss-census.py [--dir <runtime dir>] [--seconds N] [--rps R] [--json]
        [--max-kb-per-1000 K] [--interval S] [--agent A] [--sid S] [--mix empty|production] [--target-file F]

Plan A5 makes "the RSS slope under census stays under a fixed threshold" the exit criterion that rolls a stage back, and
never numbers the threshold; the incident behind it grew 0.9 GB in 455 s. This is the instrument and the number.

THE RUN. One daemon pid (daemon.pid in the runtime dir daemon.port is in: --dir, else $RT_DIR, else mind_api/state),
three windows of --seconds each: CONTROL, LOAD, CONTROL. The pid's VmRSS is read from /proc every --interval seconds. In
the LOAD window POST /v1/hooks/eval goes out at --rps, one new connection per call as the hop client's curl makes it.
Two mixes, --mix. `empty` (the default) is context-reads-record, PostToolUse, an empty file_path: the request path of
the endpoint with no handler state behind it. `production` is the seven served pairs in the proportions a live box
counted, PRODUCTION_CYCLE (of every 22 calls 7 presence-tick Pre, 7 presence-tick Post, 4 bash-edit-record, 1
context-reads-record, 1 evolution-record, 1 lock-symmetry-lint and 1 tree-sync-check), each through its real handler, so the
presence store, the changelog, the session tracker and the edit-log cursor are written as they are in production. The one cache
those handlers keep in process that grows with traffic is capped (hooks_eval._GOAL_ID_CAP); lock-symmetry-lint keeps one verdict
per project root. bash-edit-record is sent with nothing changed under core/, so the census sees its walk and its cursor
write and never an append to the edit log, lock-symmetry-lint reads the staged project's scripts (none), and tree-sync-check
is sent the target file, a framework file, so it appends a row to the staged agent's edit log on every call.
Before its first window the production mix sends WARMUP_CYCLES passes over the cycle, one call at a time and uncounted
(the "warmup" figure in the result): the first call of each kind imports what the rest reuse, and a cold start
charged to the load reads as a leak. The empty mix imports nothing and has no warm-up. It sends ONE staged session
and ONE target file, so what it can see is retention per call; a handler that kept something per distinct path or
per session would need a mix that varies them.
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

EXIT. 0 PASS, 1 FAIL, 2 INCONCLUSIVE, 3 setup error (no pid or port, a pid with no VmRSS, no agent, a refused mix).
"""
import argparse
import collections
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
SILENT_PASS = '"exit_code": 0, "stdout": "", "stderr": ""'     # the bytes _hook_eval.sh recognises as a served call
# The mix a live box makes. Every tool call is a presence-tick Pre and a Post; the rest follow the tool: hook-eval-census.sh
# read presence-tick 897, context-reads-record 56 and evolution-record 51 of 1,004 calls (2026-10-31, before bash-edit-record
# was served), and a Body's own transcript of 3,033 tool calls (same day) read Bash 72.2%, Read 13.9%, Edit and Write 11.9%.
# Per 20 calls that is 6.7 Pre, 6.7 Post, 4.8 bash-edit-record, 0.9 context-reads-record and 0.8 evolution-record; the cycle
# is 7 / 7 / 4 / 1 / 1, which kept it at 20. The bash-edit-record share is an estimate until its own hop counter has a day behind it.
# lock-symmetry-lint and tree-sync-check run on the same Write, Edit and MultiEdit calls as evolution-record, so each takes that
# share, 1: 7 / 7 / 4 / 1 / 1 / 1 / 1 = 22.
PRODUCTION_CYCLE = ((("presence-tick", "PreToolUse"),) * 7 + (("presence-tick", "PostToolUse"),) * 7 +
                    (("bash-edit-record", "PostToolUse"),) * 4 +
                    (("context-reads-record", "PostToolUse"), ("evolution-record", "PostToolUse"),
                     ("lock-symmetry-lint", "PostToolUse"), ("tree-sync-check", "PostToolUse")))
# Passes over the cycle sent before the first window, uncounted. Two, not one: the second runs the branches that only a
# repeat reaches (the session tracker's "already recorded", the goal-id memo's hit), so their first-use allocations are
# warm too.
WARMUP_CYCLES = 2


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


def production_bodies(agent, sid, cwd, target):
    """One cycle of PRODUCTION_CYCLE. Every envelope but bash-edit-record's names `target` as its path; that one carries a
    Bash command, the tool it acts on. A Pre names a tool that is not Bash: the handler returns before it does anything for
    a Bash Pre."""
    bodies = []
    for hook_id, event in PRODUCTION_CYCLE:
        if hook_id == "bash-edit-record":
            bodies.append(envelope(agent, sid, cwd, hook_id, event, "Bash", command="true"))
        else:
            bodies.append(envelope(agent, sid, cwd, hook_id, event,
                                   "Edit" if hook_id in ("evolution-record", "lock-symmetry-lint", "tree-sync-check") else "Read",
                                   target))
    return bodies


class Load:
    """Posts `bodies` in turn at `rps` calls a second until finish(); counts what came back by outcome."""

    def __init__(self, port, agent, bodies, rps):
        self.port, self.agent, self.bodies, self.rps = port, agent, bodies, rps
        self.workers = max(1, min(16, math.ceil(rps / 50)))
        self.counts = collections.Counter()
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._threads = []
        self._turn = itertools.count()          # next() on it is one C call: no two workers take the same turn

    def _call(self):
        body = self.bodies[next(self._turn) % len(self.bodies)]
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


def run(args):
    rt = Path(args.dir)
    if args.mix == "production":
        refusal = refuse_production(args, rt)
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
    load = Load(port, agent, bodies, args.rps) if args.rps > 0 else None
    windows = [sample_window(pid, args.seconds, args.interval, during) for during in (None, load, None)]
    pid_after = read_int(rt / "daemon.pid")
    fits = [fit(w) for w in windows]
    counts = load.counts if load else collections.Counter()
    served = counts.get("served", 0)
    attempted = sum(counts.values())
    readings = [v for w in windows for _, v in w]
    carried = [v for v in readings if v is not None]
    result = {
        "dir": str(rt), "pid": pid, "port": port, "seconds": args.seconds, "interval_s": args.interval, "rps": args.rps,
        "mix": args.mix, "threshold_kb_per_1000": args.max_kb_per_1000,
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
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    if args.seconds <= 0 or args.interval <= 0 or args.rps < 0:
        ap.error("--seconds and --interval must be positive and --rps not negative")
    rc, result = run(args)
    if args.json or rc == 3:
        print(json.dumps(result, indent=1 if args.json else None), file=sys.stderr if rc == 3 else sys.stdout)
    else:
        c, r = result["calls"], result["rss_kb"]
        print(f"daemon-rss-census  dir={result['dir']} pid={result['pid']} "
              f"windows=3x{args.seconds:g}s rps={args.rps:g} mix={args.mix}")
        print("slope kB/min  " + "  ".join(f"{k}={v}" for k, v in result["slope_kb_per_min"].items()))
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
