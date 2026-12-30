#!/usr/bin/env python3
"""ANNECS counter update for /aspirations-evolve Step 6.

ANNECS = Accumulated Novel aspirations Created and Solved (OMNI-EPIC-inspired).
Evolve Step 6 had the model do the bookkeeping by hand: read annecs_created and
annecs_solved from the aspirations meta, add this cycle's counts, SET both back
(aspirations-meta-update is a set, not an increment), compute solved/created,
judge the trend over the last evolution cycles and append an annecs_update
entry to the evolution log. Counting what was created and solved THIS cycle
stays with the model (it alone knows which aspirations passed the
interestingness filter and which completions produced learning artifacts); it
passes the two counts here.

Trend: the ratios of the last two annecs_update log entries plus this one.
Strictly rising -> improving; strictly falling -> declining, which also sets
`stagnation` (the "ANNECS STAGNATION" signal); anything else, or fewer than two
earlier entries -> stable (with `history` saying how many there were). A cycle
with nothing created or solved writes nothing and logs nothing.

--stamp-last-evolution also sets the meta's last_evolution to today, Step 6's
date stamp (it was a separate aspirations-meta-update.sh call), through the same
wrapper and --source. It runs first, before the meta read, so an unreadable meta
still gets the stamp, and it runs on a 0-and-0 cycle too: the stamp is not an
ANNECS write. Not on --dry-run. A stamp that does not land sets `error` and
exits 2, and the ANNECS writes are still made; `written` names what landed.

Usage: annecs-update.py --created N --solved M [--source world|agent]
                        [--stamp-last-evolution] [--dry-run]
Exit 0 with JSON; exit 2 with {"error": ...} when the meta cannot be read or a
write fails (the output says which writes landed).
"""
import argparse
import datetime as dt
import json
import re
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

RATIO_RE = re.compile(r"\bratio=([0-9]*\.?[0-9]+)")
TIMEOUT = 60


class AnnecsError(RuntimeError):
    pass


def _run(script, *args, stdin=None):
    from _runtime_bash import bash_cmd
    return subprocess.run(bash_cmd(SCRIPT_DIR / script, *args), input=stdin,
                          capture_output=True, text=True, timeout=TIMEOUT)


def read_meta(source):
    p = _run("aspirations-read.sh", "--source", source, "--meta")
    if p.returncode != 0:
        raise AnnecsError(f"aspirations-read --meta exit {p.returncode}: {p.stderr.strip()[:200]}")
    try:
        meta = json.loads(p.stdout)
    except ValueError:
        raise AnnecsError("aspirations-read --meta printed no JSON")
    return meta if isinstance(meta, dict) else {}


def prior_ratios(log_path, n=2):
    """Ratios from the last n annecs_update entries of the evolution log, oldest first."""
    out = []
    try:
        lines = Path(log_path).read_text(encoding="utf-8").splitlines()
    except OSError:
        return out
    for line in reversed(lines):
        if len(out) >= n:
            break
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if isinstance(rec, dict) and rec.get("event") == "annecs_update":
            m = RATIO_RE.search(str(rec.get("details", "")))
            if m:
                out.append(float(m.group(1)))
    return list(reversed(out))


def plan(meta, created, solved, history):
    cur_c = int(meta.get("annecs_created") or 0)
    cur_s = int(meta.get("annecs_solved") or 0)
    new_c, new_s = cur_c + created, cur_s + solved
    ratio = round(new_s / new_c, 3) if new_c else None
    seq = history + ([ratio] if ratio is not None else [])
    trend = "stable"
    if ratio is not None and len(seq) >= 3:
        a, b, c = seq[-3:]
        if a < b < c:
            trend = "improving"
        elif a > b > c:
            trend = "declining"
    return {"annecs_created": new_c, "annecs_solved": new_s, "previous": {"created": cur_c, "solved": cur_s},
            "ratio": ratio, "trend": trend, "stagnation": trend == "declining", "history": len(history)}


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--created", type=int, required=True, help="novel aspirations created this cycle")
    ap.add_argument("--solved", type=int, required=True, help="aspirations completed this cycle with learning artifacts")
    ap.add_argument("--source", default="world", choices=("world", "agent"))
    ap.add_argument("--stamp-last-evolution", action="store_true",
                    help="also set the meta's last_evolution to today (Step 6's date stamp)")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    if a.created < 0 or a.solved < 0:
        print(json.dumps({"error": "counts must be >= 0"}))
        return 2
    written, stamp_error = [], None
    if a.stamp_last_evolution and not a.dry_run:
        try:
            p = _run("aspirations-meta-update.sh", "--source", a.source, "last_evolution",
                     dt.date.today().isoformat())
            if p.returncode != 0:
                stamp_error = f"meta-update last_evolution exit {p.returncode}: {p.stderr.strip()[:200]}"
        except (OSError, subprocess.TimeoutExpired) as e:
            stamp_error = f"meta-update last_evolution: {e}"
        if stamp_error is None:
            written.append("last_evolution")
    try:
        meta = read_meta(a.source)
        from _paths import META_DIR
        out = plan(meta, a.created, a.solved, prior_ratios(Path(META_DIR) / "evolution-log.jsonl"))
    except (AnnecsError, OSError, subprocess.TimeoutExpired) as e:
        fail = {"error": "; ".join(x for x in (stamp_error, str(e)) if x)}
        if a.stamp_last_evolution:
            fail["written"] = written
        print(json.dumps(fail))
        return 2
    out["written"] = written
    if a.created == 0 and a.solved == 0:
        out["note"] = ("nothing created or solved this cycle: no "
                       + ("ANNECS " if a.stamp_last_evolution else "") + "write, no log entry")
    elif not a.dry_run:
        for field, value, delta in (("annecs_created", out["annecs_created"], a.created),
                                    ("annecs_solved", out["annecs_solved"], a.solved)):
            if delta == 0:
                continue
            p = _run("aspirations-meta-update.sh", "--source", a.source, field, str(value))
            if p.returncode != 0:
                out["error"] = "; ".join(x for x in (stamp_error, f"meta-update {field} exit {p.returncode}: "
                                                     f"{p.stderr.strip()[:200]}") if x)
                print(json.dumps(out))
                return 2
            out["written"].append(field)
        entry = {"date": dt.date.today().isoformat(), "event": "annecs_update",
                 "details": (f"created={out['annecs_created']} solved={out['annecs_solved']} "
                             f"ratio={out['ratio']} trend={out['trend']}"),
                 "trigger_reason": "evolve-annecs"}
        p = _run("evolution-log-append.sh", stdin=json.dumps(entry))
        if p.returncode != 0:
            out["error"] = "; ".join(x for x in (stamp_error, f"evolution-log-append exit {p.returncode}: "
                                                 f"{p.stderr.strip()[:200]}") if x)
            print(json.dumps(out))
            return 2
        out["written"].append("evolution-log")
    if stamp_error:
        out["error"] = stamp_error
        print(json.dumps(out))
        return 2
    print(json.dumps(out, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
