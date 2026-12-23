#!/usr/bin/env python3
"""What /reflect Steps 0.3, 0.35 and 0.36 decide, computed from the strategy file.

/reflect opened every run with `meta-read.sh reflection-strategy.yaml`, which
prints the whole file: roi_history (its bulk), reflection_quality_log, both
review protocols, and the tunables. The model then worked out four things by
hand from that dump:

  * which reflection types have enough data (total >= 3) to weight depth;
  * the adaptive depth multiplier (x1.5 for surprise > 7, x1.25 for a
    multi-episode goal, x1.25 for a HIGH goal, capped at max_depth_multiplier);
  * whether the adversarial review (0.35) and the two-pass review (0.36) fire:
    the first category substring found in lowercase(category + " " + text),
    and at least min_files_touched files changed;
  * the last 2-3 roi_history notes, the one place a prior cycle records what
    it found (guard-2095).

This script reads the file once and prints only those answers, the small
advisory tunables (depth_allocation, category_depth_overrides,
trigger_overrides, skip_conditions, mode_preferences), and, for a review that
fires, its protocol lines and the counter value to write next. Without
--record or --stamp it writes nothing.

Goal context is optional. Without --goal, --files-touched, --category or
--text the reviews and the multiplier report "no_goal_context", as the skill
skips them in --full-cycle.

--goal <id> reads the goal record through aspirations-query.sh (--goal-field
id <id> --full) and fills --category, --text (title + description),
--priority and --episodes (len(episode_history)); a flag given explicitly
wins. The record has no files field, so --files-touched stays the caller's.
A goal that cannot be read (query failure, no row, an evicted goal, or the id
in both queues without --source) exits 2: it never falls back to no goal context.

--record writes, for each review that fires, <review>.last_triggered (now)
and <review>.times_fired (the next value) to reflection-strategy.yaml with
meta-set.sh, and prints `recorded <review> ...`. A write is confirmed only by
exit 0 and the {"status": "set"} ack. Any other result exits 4 and names each
unconfirmed counter on stderr: that write may still have landed, so read it
before writing it once by hand, and never re-run --record (a second run bumps
times_fired again). times_caught_bug stays the reflection sub-skill's.

--stamp <mode> runs reflection-cadence-stamp.sh <mode> once (Step 0.1's
cadence stamp: wm.last_reflection_at and a world/reflection-history.jsonl
row) after the reads succeed, and prints a `stamp:` line. Written is claimed
only on that script's {"status": "stamped"} ack, which it prints after the
row is appended; anything else prints `stamp: NOT STAMPED (<reason>)` with the
command to run once. Exit 2 never stamps, and says so on stderr, so the
retry stamps once. A stamp never changes the exit code.

Usage:
    reflect-triggers.sh [--goal ID [--source world|agent]] [--category C]
                        [--text T] [--files-touched N] [--surprise N]
                        [--priority P] [--episodes N] [--record]
                        [--stamp MODE] [--notes 3] [--path PATH] [--json]

Exit codes: 0 report printed (an absent file is status "absent"); 2 the file
exists but cannot be read or parsed, the meta root cannot be resolved, or the
--goal record cannot be read; 4 --record could not confirm a counter write
(the report is still printed).
"""

import argparse
import json
import subprocess
import sys
from datetime import datetime
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ADVISORY = ("depth_allocation", "category_depth_overrides", "trigger_overrides",
            "skip_conditions", "mode_preferences")
REVIEWS = (("adversarial_review", "0.35"), ("two_pass_review", "0.36"))


SCRIPT_DIR = Path(__file__).resolve().parent
STRATEGY_FILE = "reflection-strategy.yaml"
STAMP_SCRIPT = "reflection-cadence-stamp.sh"


class ReadError(Exception):
    pass


def _run(script, *args):
    sys.path.insert(0, str(SCRIPT_DIR))
    from _runtime_bash import bash_cmd  # guard-580: never a bare "bash"
    try:
        p = subprocess.run(bash_cmd(SCRIPT_DIR / script, *args), capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=180)
    except subprocess.TimeoutExpired:  # a failed call, never a traceback that hides the writes before it
        return 124, "", "timed out after 180 s"
    return p.returncode, p.stdout, p.stderr


def read_goal(goal_id, source, run):
    """The goal's record from the goal store, or ReadError("goal unreadable ...")."""
    rc, out, err = run("aspirations-query.sh", "--goal-field", "id", goal_id, "--full")
    if rc != 0:
        raise ReadError("goal unreadable: aspirations-query.sh exit %s: %s"
                        % (rc, (err or "").strip()[:200]))
    try:
        rows = json.loads(out or "")
    except ValueError:
        raise ReadError("goal unreadable: aspirations-query.sh printed no JSON (%d bytes)" % len(out or ""))
    if not isinstance(rows, list):
        raise ReadError("goal unreadable: expected a JSON array, got %s" % type(rows).__name__)
    def queue(r):  # an evicted row's source is "world:archived_census"
        return str(r.get("source")).split(":")[0]
    rows = [r for r in rows if isinstance(r, dict) and source in (None, queue(r))]
    if not rows:
        raise ReadError("goal unreadable: no %s record for %s" % (source or "goal", goal_id))
    live = [r for r in rows if r.get("disposition") != "evicted"]
    if not live:  # the archived census keeps the id alone: no title, category or text
        raise ReadError("goal unreadable: %s is evicted, only its id is left; "
                        "pass --category and --text instead" % goal_id)
    where = sorted({queue(r) for r in rows})
    if len(live) > 1 or len(where) > 1:  # ids repeat across queues: never the other queue's goal
        raise ReadError("goal unreadable: %s is in %s; pass --source world|agent"
                        % (goal_id, ", ".join(where)))
    return live[0]


def fill_from_goal(args, goal):
    """Explicit flags win; the record fills only what was not given."""
    text = " ".join(str(goal[k]) for k in ("title", "description") if goal.get(k))
    eh = goal.get("episode_history")
    found = {"category": goal.get("category") or None, "text": text or None,
             "priority": goal.get("priority") or None,
             "episodes": len(eh) if isinstance(eh, list) else 0}
    for k, v in found.items():
        if getattr(args, k) is None:
            setattr(args, k, v)


def default_path():
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from _paths import META_DIR
    except Exception as e:  # unresolvable meta root
        raise ReadError("meta root unresolved: %s" % e)
    if not META_DIR:
        raise ReadError("meta root unresolved: no meta path configured")
    return Path(META_DIR) / "reflection-strategy.yaml"


def load(path):
    """-> (mapping, status)."""
    p = Path(path)
    if not p.exists():
        return {}, "absent"
    try:
        raw = p.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as e:
        raise ReadError("cannot read %s: %s" % (p, e))
    if "\x00" in raw:
        raise ReadError("%s: %d NUL bytes (sync corruption)" % (p.name, raw.count("\x00")))
    try:
        import yaml
    except ImportError:
        raise ReadError("PyYAML not installed")
    try:
        data = yaml.safe_load(raw)
    except yaml.YAMLError as e:
        raise ReadError("cannot parse %s: %s" % (p.name, str(e).splitlines()[0]))
    if data is None:
        return {}, "ok"
    if not isinstance(data, dict):
        raise ReadError("%s: top level is %s, expected a mapping" % (p.name, type(data).__name__))
    return data, "ok"


def number(v):
    if isinstance(v, bool):
        return None
    return float(v) if isinstance(v, (int, float)) else None


def types_with_data(data):
    eff = data.get("reflection_effectiveness_by_type")
    out = {}
    if isinstance(eff, dict):
        for t, d in eff.items():
            if isinstance(d, dict) and (number(d.get("total")) or 0) >= 3:
                out[str(t)] = {k: d.get(k) for k in ("total", "effective", "rate")}
    return out


def depth_multiplier(data, args, has_goal):
    ad = data.get("adaptive_depth")
    if not isinstance(ad, dict):
        return {"status": "no_adaptive_depth"}
    if not has_goal:
        return {"status": "no_goal_context"}
    cap = number(ad.get("max_depth_multiplier"))
    m, reasons = 1.0, []
    rules = (
        ("scale_on_surprise", args.surprise is not None and args.surprise > 7, 1.5, "surprise > 7"),
        ("scale_on_chain_length", (args.episodes or 0) > 1, 1.25, "episode_history > 1"),
        ("scale_on_importance", (args.priority or "").upper() == "HIGH", 1.25, "priority HIGH"),
    )
    for key, hit, factor, why in rules:
        if ad.get(key) and hit:
            m = m * factor
            if cap is not None:
                m = min(m, cap)
            reasons.append(why)
    return {"status": "ok", "multiplier": round(m, 4), "cap": cap, "reasons": reasons}


def review(data, key, step, args, has_goal):
    r = data.get(key)
    if not isinstance(r, dict):
        return {"step": step, "status": "absent"}
    if not has_goal:
        return {"step": step, "status": "no_goal_context"}
    trig = r.get("triggers") if isinstance(r.get("triggers"), dict) else {}
    subs = trig.get("category_substrings") or []
    combined = ((args.category or "") + " " + (args.text or "")).lower()
    matched = next((str(s) for s in subs if isinstance(s, str) and s and s.lower() in combined), None)
    minimum = number(trig.get("min_files_touched"))
    files = args.files_touched or 0
    fired = matched is not None and files >= (minimum if minimum is not None else 0)
    out = {"step": step, "status": "ok", "fired": fired, "matched": matched,
           "files_touched": files, "min_files_touched": minimum}
    if fired:
        out["protocol"] = r.get("protocol") or []
        fired_n = number(r.get("times_fired")) or 0
        out["times_fired_next"] = int(fired_n) + 1
    return out


def build(path, args):
    data, status = load(path)
    has_goal = args.goal is not None or any(
        v is not None for v in (args.category, args.text, args.files_touched))
    roi = data.get("roi_history")
    roi = roi if isinstance(roi, list) else []
    recent = roi[-args.notes:] if args.notes > 0 else []
    return {
        "status": status,
        "path": str(path),
        "goal": args.goal,
        "advisory": {k: data.get(k) for k in ADVISORY if k in data},
        "roi_history_total": len(roi),
        "roi_recent": recent,
        "types_with_data": types_with_data(data),
        "depth": depth_multiplier(data, args, has_goal),
        "reviews": {k: review(data, k, s, args, has_goal) for k, s in REVIEWS},
    }


def render(rep):
    lines = ["reflection strategy: %s (%s)" % (rep["status"], rep["path"])]
    for k, v in rep["advisory"].items():
        lines.append("  %s: %s" % (k, json.dumps(v, default=str)))
    lines.append("roi_history: %d entries; newest %d:" % (rep["roi_history_total"], len(rep["roi_recent"])))
    for e in rep["roi_recent"]:
        if isinstance(e, dict):
            head = " ".join("%s=%s" % (k, e[k]) for k in ("date", "goal_id", "roi") if k in e)
            lines.append("  - %s" % head)
            if e.get("note"):
                lines.append("    note: %s" % e["note"])
        else:
            lines.append("  - %s" % e)
    twd = rep["types_with_data"]
    lines.append("types with data (total >= 3): %s" % (json.dumps(twd) if twd else "none, keep depth_allocation"))
    d = rep["depth"]
    if d["status"] == "ok":
        lines.append("depth multiplier: %s (cap %s; %s)" % (d["multiplier"], d["cap"], ", ".join(d["reasons"]) or "no rule matched"))
    else:
        lines.append("depth multiplier: %s" % d["status"])
    for key, r in rep["reviews"].items():
        if r["status"] != "ok":
            lines.append("%s (Step %s): %s" % (key, r["step"], r["status"]))
            continue
        lines.append("%s (Step %s): %s (matched %s, files %s of min %s)" % (
            key, r["step"], "FIRED" if r["fired"] else "not fired",
            r["matched"], r["files_touched"], r["min_files_touched"]))
        if r["fired"]:
            for q in r["protocol"]:
                lines.append("  - %s" % q)
            lines.append("  times_fired next value: %d" % r["times_fired_next"])
    for w in rep.get("recorded", []):
        lines.append("recorded %s: %s=%s" % (w["review"], w["leaf"], w["value"]) if w["ok"]
                     else "NOT recorded %s: %s=%s" % (w["review"], w["leaf"], w["value"]))
    if rep.get("recorded") == []:
        lines.append("recorded: no review fired, nothing written")
    st = rep.get("stamp")
    if st and not st["written"]:
        lines.append("stamp: NOT STAMPED (%s). Run it once: %s %s" % (st["reason"], STAMP_SCRIPT, st["mode"]))
    elif st and st["wm_set"]:
        lines.append("stamp: written (%s): reflection-history.jsonl row and wm.last_reflection_at" % st["mode"])
    elif st:
        lines.append("stamp: written (%s) to reflection-history.jsonl; wm.last_reflection_at NOT set (%s). "
                     "Do not re-run the stamp: it would append a second row." % (st["mode"], st["reason"]))
    return "\n".join(lines)


def _acked(rc, out):
    if rc != 0:
        return False
    try:
        return json.loads((out or "").strip().splitlines()[-1]).get("status") == "set"
    except (ValueError, IndexError, AttributeError):
        return False


def record(rep, run, now=None):
    """Write last_triggered and times_fired for each fired review. -> list of writes."""
    stamp = now or datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    writes = []
    for key, r in rep["reviews"].items():
        if not r.get("fired"):
            continue
        for leaf, value in (("last_triggered", stamp), ("times_fired", str(r["times_fired_next"]))):
            rc, out, err = run("meta-set.sh", STRATEGY_FILE, "%s.%s" % (key, leaf), value)
            writes.append({"review": key, "leaf": leaf, "value": value, "ok": _acked(rc, out),
                           "rc": rc, "error": (err or out or "").strip()[:200]})
    return writes


def stamp(mode, run):
    """Run the cadence stamp once. Written only on its {"status": "stamped"} ack."""
    rc, out, err = run(STAMP_SCRIPT, mode)
    try:
        ack = json.loads((out or "").strip().splitlines()[-1])
    except (ValueError, IndexError):
        ack = None
    if not isinstance(ack, dict) or ack.get("status") != "stamped":
        why = "%s exit %s, no ack: %s" % (STAMP_SCRIPT, rc, (err or "").strip()[:200] or "no output")
        if rc == 124:  # _run's timeout: the row may have landed
            why += "; a row may have landed, so check the last row of reflection-history.jsonl first"
        return {"mode": mode, "written": False, "wm_set": False, "rc": rc, "reason": why}
    wm_rc = ack.get("wm_rc")
    return {"mode": mode, "written": True, "wm_set": wm_rc == 0, "rc": rc,
            "reason": None if wm_rc == 0 else ("wm.py set exit %s" % wm_rc if wm_rc is not None
                                               else "wm.py set did not run")}


def unconfirmed_note(w):
    dot = "%s.%s" % (w["review"], w["leaf"])
    return ("reflect-triggers: NOT confirmed: %s=%s (meta-set.sh exit %s: %s). It may have landed: "
            "read it first (meta-read.sh %s --field %s); if it already shows %s, do not write it again. "
            "Otherwise write it once: meta-set.sh %s %s %s. Do not re-run --record: that bumps "
            "times_fired twice." % (dot, w["value"], w["rc"], w["error"] or "no ack",
                                    STRATEGY_FILE, dot, w["value"], STRATEGY_FILE, dot, w["value"]))


def main(argv=None, run=None):
    run = run or _run
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--goal", help="goal id: read category, title+description, priority, episodes")
    ap.add_argument("--source", choices=("world", "agent"), help="the queue holding --goal")
    ap.add_argument("--record", action="store_true",
                    help="write last_triggered and times_fired for each fired review")
    ap.add_argument("--category")
    ap.add_argument("--text", help="goal description or title")
    ap.add_argument("--files-touched", type=int)
    ap.add_argument("--surprise", type=float)
    ap.add_argument("--priority")
    ap.add_argument("--episodes", type=int, help="length of goal.episode_history")
    ap.add_argument("--stamp", metavar="MODE", help="run reflection-cadence-stamp.sh MODE once (Step 0.1)")
    ap.add_argument("--notes", type=int, default=3)
    ap.add_argument("--path")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    if args.source and not args.goal:
        ap.error("--source needs --goal")
    try:
        if args.goal:
            fill_from_goal(args, read_goal(args.goal, args.source, run))
        rep = build(args.path or default_path(), args)
    except ReadError as e:
        print("reflect-triggers: %s" % e, file=sys.stderr)
        if args.stamp is not None:
            print("reflect-triggers: stamp not run (exit 2). Keep --stamp %s on the retry; with no retry, "
                  "or if it exits 2 too, run %s %s once." % (args.stamp, STAMP_SCRIPT, args.stamp),
                  file=sys.stderr)
        return 2
    if args.stamp is not None:
        rep["stamp"] = stamp(args.stamp, run)
    if args.record:
        rep["recorded"] = record(rep, run)
    print(json.dumps(rep, indent=2, default=str) if args.json else render(rep))
    bad = [w for w in rep.get("recorded", []) if not w["ok"]]
    for w in bad:
        print(unconfirmed_note(w), file=sys.stderr)
    return 4 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
