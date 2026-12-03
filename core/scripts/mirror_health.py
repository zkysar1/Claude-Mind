#!/usr/bin/env python3
"""mirror_health — detect a silent own-cloud mirror wedge ().

A both-diverged conflict freezes a file's mirror refresh (owncloud_backend
_overwrite_decision -> no_clobber): the sweep skips the file every pass and
consumers silently read stale data with no surfaced signal. Observed cost:
~21h of days-stale world reads across 30 files on this box (2026-07-16..18,
repaired by g-115-2548) — the same mirror-lie class liveness-check.sh guards
against on the read side (rb-3150 / guard-980).

The sync layer ALREADY maintains the live wedge state: every real (non-dry)
sweep rewrites RUNTIME_DIR/owncloud-conflict-streaks.json to exactly the
CURRENT conflict set ({rel_path: consecutive_sweep_count}) — a path that
stops conflicting drops out on the next sweep (owncloud_sync.py
_update_conflict_streaks). This probe CLASSIFIES that artifact instead of
grepping spawn.log (which is unbounded, rotation-fragile, and historical):

  healthy — streaks file fresh and zero entries at/over --threshold
  wedged  — >=1 entry with streak >= threshold (default 3, matching
            owncloud_sync._CONFLICT_STREAK_THRESHOLD)
  unknown — streaks file absent OR older than --max-age-min (default 30;
            sweeps rewrite it ~every 2min, so a 30min-old file means the
            sweep is not running — absence of signal, not health). A box
            not on STORAGE_BACKEND=own-cloud is also "unknown" (probe n/a).
  pull-failing — not wedged, but the last full PULL (owncloud_sync
            pull_sweep, ~every 10min) failed on >=1 file: peer writes to those
            files are not reaching this box (g-115-11323 — 14 deep tree nodes
            failed every pull for five days while this probe said healthy).
            Read from RUNTIME_DIR/owncloud-pull-errors.json; ignored when that
            is older than DEFAULT_PULL_MAX_AGE_MIN. The `pull_errors` key names
            the paths on every verdict, wedged included.

  agent queues (user directive 2026-12-01; g-115-9927). The sweeps never walk
            agents/<name>/ (owncloud_sync._BOOTSTRAP_ROOTS), so a queue there can be
            both-diverged while the streaks file reads {} and this probe read
            "healthy". Git re-imposing an older committed blob is the measured
            cause (agents/bravo/aspirations.jsonl, 2026-12-01). observe_queues()
            reads each agent's aspirations.jsonl against the store with the
            sync's own three-way rules (mirror_drift) and records the result in
            RUNTIME_DIR/owncloud-agent-queue-drift.json. probe() only READS that
            record, so it stays file-only and fast (SessionStart runs it). A queue
            both-diverged for >= DEFAULT_QUEUE_QUIET_MIN across observations is
            `wedged`; a record older than DEFAULT_QUEUE_MAX_AGE_MIN is ignored and
            the reason says the queues were NOT observed. The watchdog refreshes
            the record; `mirror-health.sh --queues` observes now, and
            `--queues --heal` adopts the store over every queue that is a stale
            copy.

Exit codes: 0 healthy, 1 wedged or pull-failing, 2 unknown. Advisory/display-first — the
REPAIR is the g-115-2548 protocol (/reconcile-owncloud-conflicts); this
probe only makes the condition visible. Consumers: mirror-health.sh (CLI),
/prime Phase 2 display line, agent-watchdog MirrorWedgeProbe (files a
deduped Investigate goal after N consecutive wedged ticks).
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

DEFAULT_THRESHOLD = 3       # align with owncloud_sync._CONFLICT_STREAK_THRESHOLD
DEFAULT_MAX_AGE_MIN = 30.0  # sweeps run ~2min; 30min stale = sweep not running
# The pull runs every OWNCLOUD_PULL_EVERY_N sweeps (default 5 x 2min = 10min).
# 18x that, so a slowed cadence still reports, while a file left by a pull that
# was since switched off stops being read as current.
DEFAULT_PULL_MAX_AGE_MIN = 180.0
# Agent queues (outside the sweep roots). A queue both-diverged this long across
# observations is a wedge, not a write in flight: the owner pushes a local-first
# append within minutes and the push lane merges a peer write.
DEFAULT_QUEUE_QUIET_MIN = 10.0
# A queue record older than this contributes nothing: the lane that wrote it is no
# longer running (the same rule as the pull-errors record).
DEFAULT_QUEUE_MAX_AGE_MIN = 30.0
# observe_queues_if_stale re-observes once the record is this old.
DEFAULT_QUEUE_REFRESH_MIN = 10.0
# One store stat per queue, plus a version listing for a both-diverged one.
DEFAULT_QUEUE_BUDGET_S = 15.0
# The healthy-verdict scope sentence from before the queue lane existed; the lane
# replaces it when it has something truer to say.
_OLD_SCOPE = ("; scope: push-side conflicts only, a peer-advanced file is"
              " not observed here (g-115-9927)")

_EXIT = {"healthy": 0, "wedged": 1, "pull-failing": 1, "unknown": 2}


def _state_dir() -> Path:
    """Mirror owncloud_sync._runtime_dir (RUNTIME_DIR-aware)."""
    rd = os.environ.get("RUNTIME_DIR")
    return Path(rd) if rd else (
        Path(__file__).resolve().parents[2] / "mind_api" / "state")


def streaks_path() -> Path:
    """Mirror owncloud_sync._conflict_streaks_path."""
    return _state_dir() / "owncloud-conflict-streaks.json"


def pull_errors_path() -> Path:
    """Mirror owncloud_sync._pull_errors_path."""
    return _state_dir() / "owncloud-pull-errors.json"


def queue_record_path() -> Path:
    """RUNTIME_DIR/owncloud-agent-queue-drift.json, written by observe_queues."""
    return _state_dir() / "owncloud-agent-queue-drift.json"


def _pull_fields(pull, pull_age_min, pull_max_age_min) -> dict:
    """The pull half of every verdict. `pull` is the parsed pull-errors file or
    None. A file older than pull_max_age_min contributes nothing: the pull that
    wrote it is no longer running, and old failures are not current ones."""
    fresh = (isinstance(pull, dict) and pull_age_min is not None
             and pull_age_min <= pull_max_age_min)
    count = pull.get("errors", 0) if fresh else 0
    paths = pull.get("error_paths", []) if fresh else []
    return {"pull_error_count": count if isinstance(count, int) else 0,
            "pull_errors": paths if isinstance(paths, list) else [],
            "pull_age_min": (round(pull_age_min, 1)
                             if pull_age_min is not None else None)}


def _classify_streaks(streaks, age_min, threshold=DEFAULT_THRESHOLD,
                      max_age_min=DEFAULT_MAX_AGE_MIN, *, pull=None,
                      pull_age_min=None,
                      pull_max_age_min=DEFAULT_PULL_MAX_AGE_MIN) -> dict:
    """Pure classification. streaks: dict|None (None = file absent/unreadable);
    age_min: float|None minutes since the file was last rewritten. pull /
    pull_age_min: the same pair for the pull-errors file."""
    pf = _pull_fields(pull, pull_age_min, pull_max_age_min)
    if streaks is None or age_min is None:
        return {"verdict": "unknown", "reason": "streaks file absent/unreadable",
                "wedged_count": 0, "files": {}, "age_min": age_min, **pf}
    if age_min > max_age_min:
        return {"verdict": "unknown",
                "reason": f"streaks file {age_min:.0f}min old (> {max_age_min:.0f}min)"
                          " — sweep not running; no live signal",
                "wedged_count": 0, "files": {}, "age_min": round(age_min, 1), **pf}
    wedged = {k: v for k, v in streaks.items()
              if isinstance(v, int) and v >= threshold}
    if wedged:
        return {"verdict": "wedged",
                "reason": f"{len(wedged)} file(s) both-diverged for >= {threshold}"
                          " consecutive sweeps — mirror refresh frozen, reads stale",
                "wedged_count": len(wedged), "files": wedged,
                "age_min": round(age_min, 1), **pf}
    if pf["pull_error_count"] > 0:
        return {"verdict": "pull-failing",
                "reason": f"{pf['pull_error_count']} file(s) failed on the last pull"
                          f" ({pf['pull_age_min']:.0f}min ago) — peer writes to"
                          " them are not reaching this box",
                "wedged_count": 0, "files": {}, "age_min": round(age_min, 1), **pf}
    sub = {k: v for k, v in streaks.items() if isinstance(v, int)}
    # Say which it is: a clean pull, or no pull to judge (guard-963).
    pull_fresh = (isinstance(pull, dict) and pull_age_min is not None
                  and pull_age_min <= pull_max_age_min)
    return {"verdict": "healthy",
            "reason": "no persistent both-diverged conflicts"
                      + (f" ({len(sub)} sub-threshold transient(s))" if sub else "")
                      + ("; last pull clean" if pull_fresh else
                         f"; pull unmeasured (no pull record in {pull_max_age_min:.0f}min)")
                      + _OLD_SCOPE,
            "wedged_count": 0, "files": {}, "age_min": round(age_min, 1), **pf}


def classify(streaks, age_min, threshold=DEFAULT_THRESHOLD,
             max_age_min=DEFAULT_MAX_AGE_MIN, *, pull=None, pull_age_min=None,
             pull_max_age_min=DEFAULT_PULL_MAX_AGE_MIN, queues=None,
             queues_age_min=None, queue_max_age_min=DEFAULT_QUEUE_MAX_AGE_MIN,
             queue_quiet_min=DEFAULT_QUEUE_QUIET_MIN) -> dict:
    """The streak and pull verdict, then the agent-queue lane over it.

    queues: None = the lane was not consulted (the verdict text is what it was
    before the lane existed); a dict = the parsed queue record; False = the lane
    was consulted and there is no record to read."""
    v = _classify_streaks(streaks, age_min, threshold, max_age_min, pull=pull,
                          pull_age_min=pull_age_min,
                          pull_max_age_min=pull_max_age_min)
    if queues is None:
        return v
    return _apply_queues(v, queues, queues_age_min, queue_max_age_min,
                         queue_quiet_min)


def _span_min(first, last):
    """Minutes between two naive-UTC ISO stamps, or None when either is unreadable."""
    import calendar
    try:
        fmt = "%Y-%m-%dT%H:%M:%S"
        a = calendar.timegm(time.strptime(first, fmt))
        b = calendar.timegm(time.strptime(last, fmt))
    except (TypeError, ValueError):
        return None
    return max(0.0, (b - a) / 60.0)


def _queue_view(queues, age_min, max_age_min, quiet_min):
    """(observed, persistent both-diverged queues, one-line note). A record that
    is absent, unreadable or older than max_age_min is NOT an observation."""
    fresh = (isinstance(queues, dict) and age_min is not None
             and age_min <= max_age_min)
    if not fresh:
        return False, {}, (
            "agent queues (agents/*, outside the sweep roots) NOT observed: no "
            f"record in {max_age_min:.0f}min; run mirror-health.sh --queues")
    persistent = {}
    for rel, d in (queues.get("diverged") or {}).items():
        if not isinstance(d, dict):
            continue
        mins = _span_min(d.get("first_seen"), d.get("last_seen"))
        if mins is not None and mins >= quiet_min:
            persistent[rel] = {"minutes": round(mins, 1),
                               "stale_copy": bool(d.get("stale_copy")),
                               "reason": d.get("reason")}
    checked = queues.get("checked", 0)
    unobs = len(queues.get("unobserved") or {})
    note = (f"agent queues: {checked} observed {age_min:.0f}min ago, "
            + (f"{len(persistent)} both-diverged" if persistent
               else "none both-diverged for long enough to count")
            + (f", {unobs} unobserved" if unobs else ""))
    return True, persistent, note


def _apply_queues(v, queues, age_min, max_age_min, quiet_min) -> dict:
    observed, persistent, note = _queue_view(queues, age_min, max_age_min,
                                             quiet_min)
    v["queues_observed"] = observed
    v["queue_files"] = persistent
    if persistent:
        stale = sum(1 for d in persistent.values() if d["stale_copy"])
        reason = (f"{len(persistent)} agent queue(s) both-diverged for >= "
                  f"{quiet_min:.0f}min ({stale} stale copies of an older store "
                  "version, the rest hold local bytes the store lacks) — reads "
                  "of them are stale or frozen (mirror-health.sh --queues; "
                  "--heal adopts the store over a stale copy)")
        if v["verdict"] == "wedged":
            v["reason"] += "; and " + reason
        else:
            v["reason"] = reason + "; " + v["reason"]
            v["verdict"] = "wedged"
        v["wedged_count"] = v.get("wedged_count", 0) + len(persistent)
    elif v["verdict"] == "healthy" and _OLD_SCOPE in v["reason"]:
        v["reason"] = v["reason"].replace(
            _OLD_SCOPE, "; scope: push-side conflicts, and " + note)
    else:
        v["reason"] += "; " + note
    return v


def agent_queue_paths() -> list:
    """Every agent's aspirations queue on this box: the files the selector reads."""
    from _paths import agents_root
    return sorted(agents_root().glob("*/aspirations.jsonl"))


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime())


def _observe(backend, paths, heal) -> dict:
    import mirror_drift as md
    if backend is None:
        import storage_backend
        backend = storage_backend.get_backend()
    name = getattr(backend, "name", "?")
    if name != "own-cloud":
        return {"observed": False,
                "reason": f"backend is {name!r}, not own-cloud: nothing to compare"}
    paths = agent_queue_paths() if paths is None else list(paths)
    prev = (_read_json(queue_record_path())[0] or {}).get("diverged") or {}
    now, t0 = _now_iso(), time.time()
    states, files, diverged, unobserved, healed = {}, {}, {}, {}, {}
    for p in paths:
        info = md.inspect_file(backend, p)
        rel, st = info.get("rel") or str(p), info["state"]
        if st == md.BOTH_DIVERGED:
            res = md.heal_stale_copy(backend, p, dry_run=not heal)
            if res["verdict"] == md.HEALED:
                healed[rel] = res["reason"]
                st = res["state"]
            else:
                before = prev.get(rel) if isinstance(prev.get(rel), dict) else {}
                diverged[rel] = {
                    "first_seen": before.get("first_seen") or now,
                    "last_seen": now,
                    "stale_copy": res["verdict"] == md.WOULD_HEAL,
                    "reason": res["reason"]}
        elif st not in (md.AGREE, md.BASELINE_DIFFERS, md.STORE_AHEAD,
                        md.LOCAL_AHEAD):
            unobserved[rel] = f"{st}: {info['reason']}"
        states[st] = states.get(st, 0) + 1
        files[rel] = st
    return {"observed": True, "observed_at": now, "checked": len(paths),
            "states": states, "files": files, "diverged": diverged,
            "unobserved": unobserved, "healed": healed,
            "elapsed_s": round(time.time() - t0, 2)}


def observe_queues(backend=None, paths=None, *, heal=False, record=True,
                   budget_s=DEFAULT_QUEUE_BUDGET_S) -> dict:
    """Compare every agent queue with the store and record the result. Never
    raises, and never blocks longer than budget_s (a hung store read is a result,
    not a stall). heal=True adopts the store over a stale copy; otherwise this
    only reads. Returns the record, or {observed: False, reason}."""
    import threading
    out = {}

    def work():
        try:
            out.update(_observe(backend, paths, heal))
        except Exception as e:  # noqa: BLE001 -- fail-open, and say why
            out.update(observed=False, reason=f"{type(e).__name__}: {e}")

    t = threading.Thread(target=work, daemon=True)
    t.start()
    t.join(budget_s)
    if t.is_alive():
        return {"observed": False, "reason": f"timed out after {budget_s:.0f}s"}
    if record and out.get("observed"):
        p = queue_record_path()
        tmp = p.with_name(p.name + f".tmp{os.getpid()}")
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, p)
        except OSError as e:
            out["record_error"] = f"{type(e).__name__}: {e}"
    return out


def observe_queues_if_stale(refresh_min=DEFAULT_QUEUE_REFRESH_MIN):
    """observe_queues when the record is missing or older than refresh_min, on an
    own-cloud box; otherwise None. The watchdog's cadence hook."""
    if os.environ.get("STORAGE_BACKEND", "own-cloud") != "own-cloud":
        return None
    rec, age = _read_json(queue_record_path())
    if rec is not None and age is not None and age < refresh_min:
        return None
    return observe_queues()


def _queues_cli(as_json, heal) -> int:
    rec = observe_queues(heal=heal)
    if as_json:
        print(json.dumps(rec, ensure_ascii=False))
    elif not rec.get("observed"):
        print(f"mirror-health --queues: NOT observed — {rec.get('reason')}")
    else:
        counts = ", ".join(f"{k} {n}" for k, n in sorted(rec["states"].items()))
        print(f"mirror-health --queues: {rec['checked']} agent queue(s) observed"
              f" — {counts}")
        for rel, st in sorted(rec["files"].items()):
            d = rec["diverged"].get(rel)
            note = ""
            if d:
                note = ("  [stale copy of an older store version: --heal, or the"
                        " selector's next read, adopts the store]"
                        if d["stale_copy"] else
                        "  [local bytes the store lacks: /reconcile-owncloud-conflicts]")
            print(f"  {st:<16} {rel}{note}")
        for rel, why in sorted(rec["unobserved"].items()):
            print(f"  UNOBSERVED       {rel}: {why}")
        for rel, why in sorted(rec["healed"].items()):
            print(f"  healed           {rel}: {why}")
    if not rec.get("observed"):
        return 2
    return 1 if rec["diverged"] else 0


def _read_json(p: Path):
    """(parsed dict or None, age in minutes or None). Never raises."""
    try:
        st = p.stat()
        raw = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None, None
    if not isinstance(raw, dict):
        return None, None
    return raw, (time.time() - st.st_mtime) / 60.0


def probe(threshold=DEFAULT_THRESHOLD, max_age_min=DEFAULT_MAX_AGE_MIN) -> dict:
    """Read the live streaks and pull-errors artifacts and classify. Never raises."""
    if os.environ.get("STORAGE_BACKEND", "own-cloud") != "own-cloud":
        return {"verdict": "unknown", "reason": "not an own-cloud box (probe n/a)",
                "wedged_count": 0, "files": {}, "age_min": None,
                **_pull_fields(None, None, DEFAULT_PULL_MAX_AGE_MIN)}
    streaks, age_min = _read_json(streaks_path())
    pull, pull_age_min = _read_json(pull_errors_path())
    queues, queues_age_min = _read_json(queue_record_path())
    return classify(streaks, age_min, threshold, max_age_min,
                    pull=pull, pull_age_min=pull_age_min,
                    queues=queues if queues is not None else False,
                    queues_age_min=queues_age_min)


def main(argv) -> int:
    threshold, max_age, as_json = DEFAULT_THRESHOLD, DEFAULT_MAX_AGE_MIN, False
    want_queues, heal = False, False
    it = iter(argv)
    for a in it:
        if a == "--json":
            as_json = True
        elif a == "--threshold":
            threshold = int(next(it, DEFAULT_THRESHOLD))
        elif a == "--max-age-min":
            max_age = float(next(it, DEFAULT_MAX_AGE_MIN))
        elif a == "--queues":
            want_queues = True
        elif a == "--heal":
            heal = True
        elif a in ("-h", "--help"):
            print(__doc__)
            return 0
    if heal and not want_queues:
        print("mirror-health: --heal needs --queues", file=sys.stderr)
        return 2
    if want_queues:
        return _queues_cli(as_json, heal)
    v = probe(threshold, max_age)
    if as_json:
        print(json.dumps(v, ensure_ascii=False))
    else:
        print(f"mirror-health: {v['verdict']} — {v['reason']}")
        for f, n in sorted((v.get("files") or {}).items()):
            print(f"  {n:>3} sweeps  {f}")
        if v.get("pull_error_count"):
            if v["verdict"] != "pull-failing":
                print(f"  and {v['pull_error_count']} file(s) failed on the"
                      " last pull:")
            for e in v.get("pull_errors") or []:
                if isinstance(e, dict):
                    print(f"  pull {e.get('phase')}  {e.get('path')}: "
                          f"{e.get('exc')}: {e.get('msg')}")
        for rel, d in sorted((v.get("queue_files") or {}).items()):
            print(f"  queue {d['minutes']:>5.0f}min  {rel}"
                  + ("  (stale copy)" if d["stale_copy"] else ""))
    return _EXIT.get(v["verdict"], 2)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
