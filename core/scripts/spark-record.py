#!/usr/bin/env python3
"""spark-record — record a spark pass's counters and answers in one call.

/aspirations-spark had the model build `[id, "times_asked"]` and
`[id, "sparks_generated"]` pairs across its question loop, make one
spark-questions-increment.sh call, then (full path) derive asked and fired from
the pairs, read the goal's experience records, pick the newest, compare its
`created` with a floor that is an ISO time on the sentinel path and epoch
seconds on the normal path (converting with `date -u -d`), and write
`spark_answers` on it. All of that is fixed. Asking each question and running
its handler stay the model's.

Usage:
  spark-record.sh --goal <id> --asked sq-1,sq-2|active [--fired sq-9] [--floor auto|<iso|epoch>]
                  [--no-answers] [--log '<what changed>'] [--json]

  --asked active (item 521), the full spark's call, where every active question
     is asked: the script reads `spark-questions-read.sh --active --brief` and
     uses every id it returns, in order. If that read fails, is not a JSON list
     or names no id, nothing is incremented, logged or written: the line says
     `asked=unresolved (<why>) ... increment=skipped answers=skipped`, never
     asked=0, and the caller runs again with the ids typed.

  1. One spark-questions-increment.sh call: times_asked for each asked id and
     sparks_generated for each fired id (a fired id is also counted as asked).
  2. Unless --no-answers (the routine path): experience-read.sh --goal, keep the
     newest record whose `created` is at or after the floor (an ISO time, or
     epoch seconds read as UTC), and write
     spark_answers {"asked": [...], "fired": [...]} on it. A recurring goal's
     earlier runs match the goal too, so with no floor no record is trusted.
  --log (item 403), when something fired: between 1 and 2, the evolution-log row
     the skill had the model type, through evolution-log-append.sh:
     {"event": "spark", "details": "Goal <id> sparked: <text>", "date": <today UTC>},
     or "routine_spark" / "routine-sparked:" with --no-answers. The text stays the
     model's. Nothing fired, or no --log: no row.

The floor (item 388). `--floor auto`, the default, finds this iteration's start
for the goal itself, first source that names the goal wins:
  a. the pending_phase_6_spark slot's occurrence_started_at (the sentinel path);
  b. the iteration checkpoint's selected_at (the normal path);
  c. the newest `phase_start phase-4-execute` diary marker for the goal.
A source that names another goal, or holds no readable time, is passed over. With
none, the answers are not kept (`no floor`, naming any source whose read failed);
a floor is never guessed. Before this, aspirations-execute had the model hold
`date +%s` in context from Phase 4 to Phase 6 and type it in, and a compaction
in between lost it. An explicit time still wins.
Prints `spark: asked=N[ (active)] fired=M increment=ok|failed answers=kept <exp> |
not-kept (<why>) | skipped`, plus ` floor=<source> <time>` when auto set the
floor, and ` log=ok|none|failed (<why>)` with --log (a failed log changes
neither the counters nor the answers), then the JSON. Always exits 0
(fail-open: spark carries on), except 2 for bad arguments.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

TIMEOUT = 120
ACTIVE = "active"   # --asked's keyword for the whole active set (never a question id)


def _run(script, *args, stdin=None):
    from _runtime_bash import bash_cmd  # guard-580: never a bare "bash"
    try:
        p = subprocess.run(bash_cmd(SCRIPT_DIR / script, *args), capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=TIMEOUT, input=stdin)
    except (OSError, subprocess.TimeoutExpired) as e:   # a failed call, not a crash: the rest still runs
        return 124, "", f"{type(e).__name__}: {e}"
    return p.returncode, p.stdout, p.stderr


def _ids(csv):
    out = []
    for x in (csv or "").split(","):
        x = x.strip()
        if x and x not in out:
            out.append(x)
    return out


def active_ids(run):
    """(ids, None) from one `spark-questions-read.sh --active --brief`, in its order;
    (None, why) when the read fails, is not a JSON list, or names no id. Never []."""
    rc, so, err = run("spark-questions-read.sh", "--active", "--brief")
    if rc != 0:
        last = (err or "").strip().splitlines()
        return None, f"active read failed (rc={rc})" + (f": {last[-1][:200]}" if last else "")
    rows = _json(so)
    if not isinstance(rows, list):
        return None, "active read is not a JSON list"
    ids = _ids(",".join(r["id"] for r in rows if isinstance(r, dict) and isinstance(r.get("id"), str)))
    if not ids:
        return None, "active read named no question"
    return ids, None


def unresolved(goal, fired, why, log):
    """The result when --asked active could not be resolved: nothing was run."""
    out = {"goal": goal, "asked": "unresolved", "asked_error": why, "fired": fired,
           "increment": "skipped", "answers": "skipped"}
    if log is not None:
        out["log"] = "skipped"
    return out


def parse_floor(floor):
    """A naive-UTC datetime from an ISO time or epoch seconds; None when absent or bad."""
    if floor is None or str(floor).strip() == "":
        return None
    s = str(floor).strip()
    try:
        return datetime.fromtimestamp(float(s), tz=timezone.utc).replace(tzinfo=None)
    except (ValueError, OverflowError, OSError):
        pass
    try:
        d = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None
    return d.astimezone(timezone.utc).replace(tzinfo=None) if d.tzinfo else d


def _created(rec):
    try:
        d = datetime.fromisoformat(str(rec.get("created") or "").replace("Z", "+00:00"))
    except ValueError:
        return None
    return d.astimezone(timezone.utc).replace(tzinfo=None) if d.tzinfo else d


def current_record(records, floor):
    """The newest record created at or after the floor, else None."""
    best = None
    for r in records if isinstance(records, list) else []:
        if not isinstance(r, dict) or not r.get("id"):
            continue
        c = _created(r)
        if c is None or c < floor:
            continue
        if best is None or c > best[0]:
            best = (c, r)
    return best[1] if best else None


def _json(text):
    try:
        return json.loads(text) if text and text.strip() else None
    except ValueError:
        return None


def auto_floor(goal, run):
    """(floor, source, errors): this iteration's start for `goal`, from the first
    source that names it (see the module docstring); (None, None, errors) when
    none does. `errors` names each source whose read failed."""
    errors = []
    # (source, call, field); "null" is an empty slot / a missing checkpoint (rc 1).
    for source, call, field in (
            ("pending_phase_6_spark", ("wm-read.sh", "pending_phase_6_spark", "--json"), "occurrence_started_at"),
            ("iteration checkpoint", ("loop-state-save.sh", "read"), "selected_at")):
        rc, so, _e = run(*call)
        d = _json(so)
        if isinstance(d, dict) and rc == 0:
            if d.get("goal_id") == goal and parse_floor(d.get(field)):
                return str(d[field]).strip(), field, errors
        elif (so or "").strip() != "null" or rc not in (0, 1):
            errors.append(f"{source} read failed (rc={rc})" if rc else f"{source} unreadable")
    rc, so, _e = run("execution-diary.sh", "read", "--goal", goal, "--json")
    d = _json(so) if rc == 0 else None
    if not isinstance(d, list):
        errors.append(f"execution diary read failed (rc={rc})")
        return None, None, errors
    best = None
    for e in d:
        if (isinstance(e, dict) and e.get("entry_type") == "phase_start"
                and e.get("phase") == "phase-4-execute" and e.get("goal_id") == goal):
            t = parse_floor(e.get("timestamp"))
            if t is not None and (best is None or t > best[0]):
                best = (t, str(e["timestamp"]).strip())
    if best:
        return best[1], "phase-4-execute", errors
    return None, None, errors


def log_row(goal, fired, text, routine, run):
    """(status, error): the spark evolution-log row, written only when something fired."""
    if not fired:
        return "none", None
    event, verb = ("routine_spark", "routine-sparked") if routine else ("spark", "sparked")
    row = {"event": event, "details": f"Goal {goal} {verb}: {text}",
           "date": datetime.now(timezone.utc).strftime("%Y-%m-%d")}
    try:
        rc, _o, err = run("evolution-log-append.sh", stdin=json.dumps(row, ensure_ascii=False))
    except Exception as e:  # a log failure must never hide the counters already written
        return "failed", f"{type(e).__name__}: {e}"[:300]
    return ("ok", None) if rc == 0 else ("failed", (err or "").strip()[:300] or f"rc={rc}")


def record(goal, asked, fired, floor=None, answers=True, run=None, log=None):
    run = run or _run
    asked = list(dict.fromkeys(asked + [f for f in fired if f not in asked]))
    out = {"goal": goal, "asked": asked, "fired": fired}
    pairs = [x for q in asked for x in (q, "times_asked")] + [x for q in fired for x in (q, "sparks_generated")]
    if pairs:
        rc, _o, err = run("spark-questions-increment.sh", *pairs)
        out["increment"] = "ok" if rc == 0 else "failed"
        if rc != 0:
            out["increment_error"] = (err or "").strip()[:300]
    else:
        out["increment"] = "none"
    if log is not None:
        out["log"], err = log_row(goal, fired, log, not answers, run)
        if err:
            out["log_error"] = err
    if not answers:
        out["answers"] = "skipped"
        return out
    errors = []
    if floor == "auto":
        floor, source, errors = auto_floor(goal, run)
        if source:
            out.update(floor=floor, floor_source=source)
    fl = parse_floor(floor)
    if fl is None:
        out.update(answers="not-kept", why="no floor" + (": " + "; ".join(errors) if errors else ""))
        return out
    rc, so, err = run("experience-read.sh", "--goal", goal)
    try:
        recs = json.loads(so) if rc == 0 and so.strip() else None
    except ValueError:
        recs = None
    if isinstance(recs, dict):
        recs = recs.get("records") or recs.get("items")
    if not isinstance(recs, list):
        out.update(answers="not-kept", why=f"experience read failed (rc={rc})")
        return out
    exp = current_record(recs, fl)
    if exp is None:
        out.update(answers="not-kept", why="no current record")
        return out
    value = json.dumps({"asked": asked, "fired": fired}, ensure_ascii=False)
    rc, _o, err = run("experience-update-field.sh", exp["id"], "spark_answers", value)
    if rc != 0:
        out.update(answers="not-kept", why="write refused", experience=exp["id"],
                   write_error=(err or "").strip()[:300])
        return out
    out.update(answers="kept", experience=exp["id"])
    return out


def line(res):
    if res["asked"] == "unresolved":
        return (f"spark: asked=unresolved ({res['asked_error']}) fired={len(res['fired'])} "
                f"increment=skipped answers=skipped" + (" log=skipped" if "log" in res else ""))
    a = res["answers"]
    tail = {"kept": f"kept {res.get('experience')}", "skipped": "skipped"}.get(a, f"not-kept ({res.get('why')})")
    src = f" floor={res['floor_source']} {res['floor']}" if res.get("floor_source") else ""
    if "log" in res:
        src += f" log={res['log']}" + (f" ({res['log_error']})" if res.get("log_error") else "")
    act = " (active)" if res.get("asked_from") == ACTIVE else ""
    return (f"spark: asked={len(res['asked'])}{act} fired={len(res['fired'])} increment={res['increment']} "
            f"answers={tail}{src}")


def main(argv=None):
    ap = argparse.ArgumentParser(
        prog="spark-record.sh",
        description="Record a spark pass: one spark-questions-increment.sh call for the asked and fired "
                    "questions, then spark_answers on this iteration's experience record (unless "
                    "--no-answers). Fail-open; prints one line, then JSON.")
    ap.add_argument("--goal", required=True)
    ap.add_argument("--asked", default="",
                    help="comma-separated question ids asked, or `active` for every active question "
                         "(read by the script)")
    ap.add_argument("--fired", default="", help="comma-separated question ids that sparked")
    ap.add_argument("--floor", default="auto",
                    help="auto (default: this iteration's start for the goal, found by the script), "
                         "or an ISO time or epoch seconds")
    ap.add_argument("--no-answers", action="store_true", help="counters only (the routine path)")
    ap.add_argument("--log", default=None, metavar="TEXT",
                    help="what changed, one line: when a question fired, also write the spark "
                         "(or routine_spark) evolution-log row")
    ap.add_argument("--json", action="store_true", help="accepted for symmetry; the JSON always follows the line")
    a = ap.parse_args(argv)
    from_active = a.asked.strip() == ACTIVE
    asked, fired = ([] if from_active else _ids(a.asked)), _ids(a.fired)
    if not from_active and not asked and not fired:
        print("spark-record: --asked or --fired must name at least one question", file=sys.stderr)
        return 2
    if a.log is not None and not a.log.strip():
        print("spark-record: --log needs the text of what changed", file=sys.stderr)
        return 2
    log = None if a.log is None else a.log.strip()
    if from_active:
        asked, why = active_ids(_run)
        if asked is None:
            res = unresolved(a.goal, fired, why, log)
            print(line(res))
            print(json.dumps(res, ensure_ascii=False))
            return 0
    res = record(a.goal, asked, fired, a.floor, not a.no_answers, log=log)
    if from_active:
        res["asked_from"] = ACTIVE
    print(line(res))
    print(json.dumps(res, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
