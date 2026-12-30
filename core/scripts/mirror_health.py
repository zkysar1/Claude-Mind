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

  agent stores (g-115-16885). `--agent-stores [--agent NAME]...` compares every
            file under agents/<name>/ that the sync ships (session/, temp/ and
            machine-local files apart) with the store: one listing per agent dir,
            one stat per file whose ETag is not its local md5, then the same
            three-way rules. It prints what it covered. agree (exit 0); differs
            (1: a mirrored file differs from the store); unknown (2: not observed,
            an empty listing over local files, or nothing mirrored). Reads only;
            on demand, never part of probe().

  re-freezes (item 57 of the research hub's LLM-call inventory). `--refreezes`
            reads RUNTIME_DIR/owncloud-freeze-tally.jsonl, one line per path each
            time its streak reaches the threshold (owncloud_sync._record_freezes),
            and lists the paths that froze on >= 2 distinct days, saying whether
            coordination_merge.merge_handler_for registers a handler for each.
            An unregistered one is where the next merge handler goes: the cure
            /reconcile-owncloud-conflicts' Aftermath names. Reads only; exit 0
            with candidates or none, 2 when the tally is unreadable.

  classify (item 358 of the same inventory). `--classify [--path P]...` asks
            merge_handler_for about every int-valued entry of the streaks file
            (or only the --path paths) in one process: handler name, class a
            (registered), b (None) or unknown (the lookup raised), and
            refusing_handler, read from the handler's own code (an explicit
            `return None`, the refusal _merge_reconcile_put honours as a
            freeze). /reconcile-owncloud-conflicts Steps 0 and 1 read it.
            Reads only; exit 0 printed, 2 when the streaks file or
            coordination_merge cannot be read (no list is printed then).

Exit codes: 0 healthy, 1 wedged or pull-failing, 2 unknown. Advisory/display-first — the
REPAIR is the g-115-2548 protocol (/reconcile-owncloud-conflicts); this
probe only makes the condition visible. Consumers: mirror-health.sh (CLI),
/prime Phase 2 display line, agent-watchdog MirrorWedgeProbe (files a
deduped Investigate goal once a wedge has lasted three hours).
"""

from __future__ import annotations

import hashlib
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


def freeze_tally_path() -> Path:
    """Mirror owncloud_sync._freeze_tally_path."""
    return _state_dir() / "owncloud-freeze-tally.jsonl"


def refreeze_candidates(lines, min_days=2) -> list:
    """PURE. The tally's lines (strings) -> paths that froze on >= min_days
    distinct days, most days first: [{"path", "days", "freezes", "last"}].
    A line that is not a JSON object with string `path` and `at` is skipped."""
    seen = {}
    for ln in lines:
        try:
            rec = json.loads(ln)
        except ValueError:
            continue
        if not isinstance(rec, dict):
            continue
        path, at = rec.get("path"), rec.get("at")
        if not isinstance(path, str) or not isinstance(at, str) or len(at) < 10:
            continue
        d = seen.setdefault(path, {"days": set(), "freezes": 0, "last": ""})
        d["days"].add(at[:10])
        d["freezes"] += 1
        d["last"] = max(d["last"], at)
    out = [{"path": k, "days": len(v["days"]), "freezes": v["freezes"],
            "last": v["last"]} for k, v in seen.items()
           if len(v["days"]) >= min_days]
    return sorted(out, key=lambda r: (-r["days"], -r["freezes"], r["path"]))


def _merge_lookup():
    """coordination_merge.merge_handler_for, the one lookup --refreezes and
    --classify share. Raises when the module cannot be imported."""
    sd = str(Path(__file__).resolve().parent)
    if sd not in sys.path:
        sys.path.insert(0, sd)
    from coordination_merge import merge_handler_for
    return merge_handler_for


def _handler_registered(path):
    """True/False from coordination_merge.merge_handler_for, None when it cannot
    be asked (import or call failed)."""
    try:
        return _merge_lookup()(path) is not None
    except Exception:  # noqa: BLE001 — a label, never a reason to fail
        return None


def _can_refuse(handler):
    """True when the handler's own body returns None (a refusal: the backend's
    _merge_reconcile_put freezes the path instead of writing), False when it
    never does, None when its source cannot be read. Read from the code, so a
    handler that adopts a refusal later needs no list here. Nested defs are
    skipped; a None passed through from a delegate is not seen."""
    import ast
    import inspect
    import textwrap
    try:
        fn = ast.parse(textwrap.dedent(inspect.getsource(handler))).body[0]
    except (OSError, TypeError, SyntaxError, IndexError):
        return None
    if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return None
    stack = list(fn.body)
    while stack:
        n = stack.pop()
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        if isinstance(n, ast.Return) and (
                n.value is None or (isinstance(n.value, ast.Constant)
                                    and n.value.value is None)):
            return True
        stack.extend(ast.iter_child_nodes(n))
    return False


def classify_paths(entries, lookup, can_refuse=_can_refuse) -> list:
    """(path, count) pairs -> one row each: {path, count, handler, class,
    refusing_handler}, class "a" (a handler), "b" (None) or "unknown" (the
    lookup raised; the row carries `error`)."""
    rows = []
    for path, count in entries:
        row = {"path": path, "count": count}
        try:
            h = lookup(path)
        except Exception as e:  # noqa: BLE001 — one path's failure is its label
            row.update(handler=None, refusing_handler=None, error=str(e))
            row["class"] = "unknown"
        else:
            row.update(handler=getattr(h, "__name__", repr(h)) if h else None,
                       refusing_handler=can_refuse(h) if h else False)
            row["class"] = "a" if h else "b"
        rows.append(row)
    return rows


def _classify_cli(as_json, paths) -> int:
    age = None
    if paths:
        entries = [(p, None) for p in paths]
    else:
        p = streaks_path()
        try:
            st = p.stat()
            raw = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            print(f"mirror-health --classify: streaks file unreadable ({e});"
                  " nothing classified", file=sys.stderr)
            return 2
        if not isinstance(raw, dict):
            print(f"mirror-health --classify: {p} is not a JSON object;"
                  " nothing classified", file=sys.stderr)
            return 2
        age = round((time.time() - st.st_mtime) / 60.0, 1)
        # Int values only: the sync keeps a reserved alert key beside the streaks.
        entries = sorted(((k, v) for k, v in raw.items() if isinstance(v, int)),
                         key=lambda e: (-e[1], e[0]))
    try:
        lookup = _merge_lookup()
    except Exception as e:  # noqa: BLE001
        print(f"mirror-health --classify: cannot import coordination_merge ({e});"
              " nothing classified", file=sys.stderr)
        return 2
    rows = classify_paths(entries, lookup)
    counts = {c: sum(r["class"] == c for r in rows) for c in ("a", "b", "unknown")}
    if as_json:
        print(json.dumps({"source": "paths" if paths else "streaks",
                          "age_min": age, "counts": counts, "paths": rows},
                         ensure_ascii=False))
        return 0
    print(f"mirror-health --classify: {len(rows)} path(s)"
          + ("" if paths else f" in the streaks file ({age}min old)")
          + f"; class a {counts['a']}, b {counts['b']},"
          f" unknown {counts['unknown']}")
    for r in rows:
        n = "" if r["count"] is None else f"{r['count']:>4} sweeps  "
        if r["class"] == "unknown":
            what = f"unknown ({r['error']})"
        elif r["class"] == "b":
            what = "b  no handler"
        else:
            what = f"a  {r['handler']}" + {
                True: " (can refuse)", None: " (refusal unknown)"}.get(
                    r["refusing_handler"], "")
        print(f"  {n}{what}  {r['path']}")
    return 0


def _refreezes_cli(as_json, min_days=2) -> int:
    p = freeze_tally_path()
    try:
        lines = p.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        lines = []
    except OSError as e:
        print(f"mirror-health: freeze tally unreadable ({e})", file=sys.stderr)
        return 2
    rows = refreeze_candidates(lines, min_days)
    for r in rows:
        r["handler_registered"] = _handler_registered(r["path"])
    if as_json:
        print(json.dumps({"tally_lines": len(lines), "min_days": min_days,
                          "candidates": rows}, ensure_ascii=False))
        return 0
    print(f"mirror-health: {len(rows)} path(s) froze on >= {min_days} days"
          f" ({len(lines)} tally line(s) in {p.name})")
    for r in rows:
        h = {True: "handler registered", False: "NO handler registered",
             None: "handler unknown"}[r["handler_registered"]]
        print(f"  {r['days']:>3} days  {r['freezes']:>3} freezes  {r['path']}"
              f"  ({h}; last {r['last']})")
    return 0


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


# Agent-dir files left to per-box staging by the git untrack ().
_STAGING_DIRS = ("session", "temp")
_AGREEING = ("AGREE", "BASELINE-DIFFERS")  # mirror_drift keys: bytes equal the store


def _agent_covered(root: Path, path: Path) -> bool:
    """True for a file under agents/<name>/ that the sync ships to the store,
    per-box staging apart. The skip rules are the sync's own (guard-4327)."""
    import owncloud_sync as osy
    parts = path.relative_to(root).parts
    if len(parts) > 2 and parts[1] in _STAGING_DIRS:
        return False
    if any(osy._is_excluded_dir(d) for d in parts[1:-1]):
        return False
    return not osy._is_machine_local(path.name, "agents", full_path=path,
                                     root_path=root)


def _local_agent_files(root: Path, agent: str) -> dict:
    """{path inside the agent dir: Path} for the covered local files."""
    import owncloud_sync as osy
    base = root / agent
    out = {}
    for dirpath, dirs, names in os.walk(base):
        top = Path(dirpath) == base
        dirs[:] = [d for d in dirs if not osy._is_excluded_dir(d)
                   and not (top and d in _STAGING_DIRS)]
        for name in names:
            p = Path(dirpath) / name
            if _agent_covered(root, p):
                out[p.relative_to(base).as_posix()] = p
    return out


def _agent_file_state(backend, manifest, path: Path, etag) -> str:
    """The mirror_drift state of one local file against its listed ETag (None =
    the listing holds no object). An ETag equal to the local md5 settles it; any
    other costs one stat, because an encoded object keeps its plaintext md5 in
    metadata that a listing does not return."""
    import mirror_drift as md
    import owncloud_sync as osy
    if etag is None:
        return md.NO_STORE
    local = hashlib.md5(path.read_bytes()).hexdigest()
    baseline = osy._manifest_entry(manifest.get(backend._rel(path)))[1]
    if etag.strip('"') != local:
        st = backend.stat(path)
        if st is None:
            return md.NO_STORE
        if not osy._content_matches(st, local):
            if not baseline:
                return md.NO_BASELINE
            return md.three_way(local, baseline, False,
                                osy._content_matches(st, baseline))
    return md.BASELINE_DIFFERS if baseline and baseline != local else md.AGREE


def observe_agent_stores(backend=None, agents=None, root=None) -> dict:
    """Compare every covered agent-dir file with the store. Reads only, never
    raises. verdict: agree | differs | unknown (see the module docstring)."""
    try:
        import mirror_drift as md
        import owncloud_sync as osy
        if backend is None:
            import storage_backend
            backend = storage_backend.get_backend()
        name = getattr(backend, "name", "?")
        if name != "own-cloud":
            return {"observed": False, "verdict": "unknown", "reason":
                    f"backend is {name!r}, not own-cloud: nothing to compare"}
        if root is None:
            from _paths import agents_root
            root = agents_root()
        root = Path(root)
        names = (list(agents) if agents
                 else sorted(d.name for d in root.iterdir() if d.is_dir()))
        manifest = osy._load_manifest_strict()
        owned = osy._owned_agents(be=backend)
    except Exception as e:  # noqa: BLE001 -- fail-open, and say why
        return {"observed": False, "verdict": "unknown",
                "reason": f"{type(e).__name__}: {e}"}
    t0 = time.time()
    rows, states, kinds, differing, unobserved = {}, {}, {}, {}, {}
    for agent in names:
        try:
            local = _local_agent_files(root, agent)
            listed = backend.list_objects(root / agent)
            store = {rel: etag for rel, etag, _size in listed
                     if _agent_covered(root, root / agent / rel)}
        except Exception as e:  # noqa: BLE001
            unobserved[agent] = f"{type(e).__name__}: {e}"
            continue
        if local and not listed:
            # An empty listing over local files is a failed read, not "no store".
            unobserved[agent] = (f"the store listing is empty while {len(local)}"
                                 " local file(s) exist")
            continue
        row = {"owned": owned is None or agent in owned, "mirrored": len(local),
               "differ": 0, "store_only": len(set(store) - set(local))}
        for rel, path in sorted(local.items()):
            try:
                state = _agent_file_state(backend, manifest, path, store.get(rel))
            except Exception as e:  # noqa: BLE001
                state = md.INDETERMINATE
                unobserved[f"{agent}/{rel}"] = f"{type(e).__name__}: {e}"
            states[state] = states.get(state, 0) + 1
            head, sep, _tail = rel.partition("/")
            kind = kinds.setdefault(head + sep, {"mirrored": 0, "differ": 0})
            kind["mirrored"] += 1
            # An unread file is neither: it is in unobserved, not in differing.
            if state not in _AGREEING + (md.INDETERMINATE,):
                kind["differ"] += 1
                row["differ"] += 1
                differing[f"{agent}/{rel}"] = state
        rows[agent] = row
    mirrored = sum(r["mirrored"] for r in rows.values())
    verdict = ("differs" if differing
               else "unknown" if unobserved or not mirrored else "agree")
    return {"observed": True, "verdict": verdict, "agents": rows,
            "mirrored": mirrored,
            "store_only": sum(r["store_only"] for r in rows.values()),
            "states": states, "kinds": kinds, "differing": differing,
            "unobserved": unobserved, "elapsed_s": round(time.time() - t0, 1)}


def _agent_stores_cli(as_json, agents) -> int:
    rec = observe_agent_stores(agents=agents or None)
    if as_json:
        print(json.dumps(rec, ensure_ascii=False))
    elif not rec.get("observed"):
        print(f"mirror-health --agent-stores: NOT observed — {rec.get('reason')}")
    else:
        differ = len(rec["differing"])
        agree = sum(rec["states"].get(k, 0) for k in _AGREEING)
        held = sum(1 for r in rec["agents"].values()
                   if r["mirrored"] or r["store_only"])
        print(f"mirror-health --agent-stores: {rec['verdict']} — covered "
              f"{held} agent dir(s), {rec['mirrored']} mirrored "
              f"file(s): {agree} agree with the store, "
              f"{differ} differ; {rec['store_only']} store object(s) not "
              f"mirrored here ({rec['elapsed_s']}s; not covered: session/, "
              "temp/ and machine-local files such as changelog.jsonl)")
        print("  states: " + ", ".join(
            f"{k} {n}" for k, n in sorted(rec["states"].items())))
        for agent, r in sorted(rec["agents"].items()):
            print(f"  {agent:<10} {'owned' if r['owned'] else 'not owned'}: "
                  f"{r['mirrored']} mirrored, {r['differ']} differ, "
                  f"{r['store_only']} store-only")
        shown = sorted(rec["differing"].items())[:20]
        for rel, state in shown:
            print(f"  {state:<16} {rel}")
        if differ > len(shown):
            print(f"  ... and {differ - len(shown)} more (--json lists all)")
        for rel, why in sorted(rec["unobserved"].items()):
            print(f"  UNOBSERVED       {rel}: {why}")
    return {"agree": 0, "differs": 1}.get(rec.get("verdict"), 2)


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
    want_stores, agents = False, []
    want_refreezes, min_days = False, 2
    want_classify, paths = False, []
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
        elif a == "--agent-stores":
            want_stores = True
        elif a == "--agent":
            agents.append(next(it, ""))
        elif a == "--refreezes":
            want_refreezes = True
        elif a == "--min-days":
            min_days = int(next(it, 2))
        elif a == "--classify":
            want_classify = True
        elif a == "--path":
            paths.append(next(it, ""))
        elif a in ("-h", "--help"):
            print(__doc__)
            return 0
    if heal and not want_queues:
        print("mirror-health: --heal needs --queues", file=sys.stderr)
        return 2
    if agents and not want_stores:
        print("mirror-health: --agent needs --agent-stores", file=sys.stderr)
        return 2
    if paths and not want_classify:
        print("mirror-health: --path needs --classify", file=sys.stderr)
        return 2
    if want_classify:
        return _classify_cli(as_json, [p for p in paths if p])
    if want_refreezes:
        return _refreezes_cli(as_json, max(1, min_days))
    if want_stores:
        return _agent_stores_cli(as_json, [a for a in agents if a])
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
