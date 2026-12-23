#!/usr/bin/env python3
"""Spark-question review plan for /aspirations-spark (every N sessions).

The periodic review had the model read every active spark question, compare
each yield_rate and times_asked with evolution_rules in
core/config/spark-questions.yaml (retire_threshold, min_asks_before_retire),
work out which to retire, and look at the candidates for a replacement. The
comparisons are mechanical; this script prints them. Which candidate fills a
freed slot ("highest-category-need") stays with the model, and so do the
retire, promote and log writes.

Output:
  retire      -- active questions with yield_rate < retire_threshold and
                 times_asked >= min_asks_before_retire, lowest yield first
  near_retire -- below the threshold but not yet asked enough times, most
                 asked first, so the model sees what the next review may retire
  active_after, max_active, open_slots -- active count once the retirements
                 land, the cap, and how many promotions fit under it
  candidates  -- id, category and text of each candidate question
  rules       -- the thresholds used

Usage: spark-review-plan.py [--active-file F --candidates-file F] [--rules-file F]
Exit 0 with JSON; exit 2 with {"error": ...} when a store cannot be read (never
an empty plan for an unreadable store).
"""
import argparse
import json
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

RULES_FILE = SCRIPT_DIR.parent / "config" / "spark-questions.yaml"
DEFAULTS = {"retire_threshold": 0.03, "min_asks_before_retire": 20, "max_active_questions": 17}
TIMEOUT = 60


class PlanError(RuntimeError):
    pass


def _read(flag):
    from _runtime_bash import bash_cmd
    p = subprocess.run(bash_cmd(SCRIPT_DIR / "spark-questions-read.sh", flag),
                       capture_output=True, text=True, timeout=TIMEOUT)
    if p.returncode != 0:
        raise PlanError(f"spark-questions-read {flag} exit {p.returncode}: {p.stderr.strip()[:200]}")
    return p.stdout


def _rows(text, what):
    try:
        rows = json.loads(text)
    except ValueError:
        raise PlanError(f"{what}: no JSON")
    if not isinstance(rows, list):
        raise PlanError(f"{what}: expected a list, got {type(rows).__name__}")
    return [r for r in rows if isinstance(r, dict)]


def load_rules(path):
    rules = dict(DEFAULTS)
    try:
        import yaml
        data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
        er = data.get("evolution_rules") or {}
    except Exception:
        er = {}
    for k in rules:
        v = er.get(k)
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            rules[k] = v
    return rules


def _num(v, default=0.0):
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def plan(active, candidates, rules):
    thr, min_asks = rules["retire_threshold"], rules["min_asks_before_retire"]
    retire, near = [], []
    for q in active:
        if q.get("status", "active") != "active":
            continue
        y, asked = _num(q.get("yield_rate")), int(_num(q.get("times_asked")))
        if y >= thr:
            continue
        row = {"id": q.get("id"), "category": q.get("category"), "yield_rate": y, "times_asked": asked}
        (retire if asked >= min_asks else near).append(row)
    retire.sort(key=lambda r: (r["yield_rate"], -r["times_asked"], str(r["id"])))
    near.sort(key=lambda r: (-r["times_asked"], str(r["id"])))
    n_active = sum(1 for q in active if q.get("status", "active") == "active")
    after = n_active - len(retire)
    cands = [{"id": c.get("id"), "category": c.get("category"), "text": c.get("text")}
             for c in candidates if c.get("status", "candidate") == "candidate"]
    return {"retire": retire, "near_retire": near, "active_now": n_active,
            "active_after": after, "max_active": rules["max_active_questions"],
            "open_slots": max(0, int(rules["max_active_questions"]) - after),
            "candidates": cands, "rules": rules}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--active-file")
    ap.add_argument("--candidates-file")
    ap.add_argument("--rules-file", default=str(RULES_FILE))
    a = ap.parse_args(argv)
    try:
        act = Path(a.active_file).read_text(encoding="utf-8") if a.active_file else _read("--active")
        cand = Path(a.candidates_file).read_text(encoding="utf-8") if a.candidates_file else _read("--candidates")
        out = plan(_rows(act, "active"), _rows(cand, "candidates"), load_rules(a.rules_file))
    except (PlanError, OSError, subprocess.TimeoutExpired) as e:
        print(json.dumps({"error": str(e)}))
        return 2
    print(json.dumps(out, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
