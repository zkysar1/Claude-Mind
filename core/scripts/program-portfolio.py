#!/usr/bin/env python3
"""Cross-agent aspiration portfolio for /fresh-eyes-program Phase 2.4.

Phase 2.4 asked the model to read the aspirations compact and work out, by
hand, each active aspiration's completion, a category distribution, a source
distribution and a completion histogram. The skill text records what that cost:
a tally of a record's `goals[]` (an activity projection, elided entirely in the
summary file) put completion at 0.000 against a true 0.741 one field away in
`progress`. This script does the counting from the aspiration-level fields, so
the model reads numbers instead of producing them.

Input: a queue's active compact (`aspirations-read.sh --source world|agent
--active-compact`; world by default, as strategic-scan reads it), or `--path
FILE` holding the same JSON list. /fresh-eyes-review Phase 2.2 reads both queues.

Reported, over aspirations whose status is `active`:
  * per aspiration: id, title, priority, source agent, origin, completion
    (`progress.completed_goals / progress.total_goals`, never a goals[] tally)
    and its first three open goals (pending, in-progress or blocked) in store
    order, with their status;
  * completion_health: mean ratio over the aspirations that have one;
  * completion_histogram: how many sit below 20%, 20% to 80%, above 80%;
    an aspiration with no `progress` or a zero total is listed as unmeasured
    and kept out of the mean and the histogram;
  * source distribution: by the writing agent (`created_by_agent`, then
    `created_by`) and by origin (`_goal_source.infer(origin_signal)`: user,
    agent-self, ...; `unmapped` when the signal does not map);
  * category_distribution: share of pending and in-progress goals per goal
    category. An aspiration whose goals were elided carries `goals_omitted`,
    and then `categories_complete` is false.

Read-only. Exit 0 with the report; exit 2 when the input cannot be read
("portfolio UNMEASURED"), never a quiet zero.
"""

from __future__ import annotations

import argparse
import collections
import json
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

OPEN = ("pending", "in-progress")
LISTED = OPEN + ("blocked",)
LOW, HIGH = 0.2, 0.8


class ReadError(Exception):
    pass


def fetch_compact(source: str = "world") -> list:
    from _runtime_bash import bash_cmd

    try:
        proc = subprocess.run(bash_cmd(HERE / "aspirations-read.sh", "--source", source,
                                       "--active-compact"),
                              capture_output=True, text=True, timeout=180)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ReadError(f"aspirations-read.sh failed: {exc}")
    if proc.returncode != 0:
        raise ReadError(f"aspirations-read.sh rc={proc.returncode}: {(proc.stderr or '').strip()[:200]}")
    return _parse(proc.stdout, "aspirations-read.sh output")


def load_path(path: str) -> list:
    try:
        text = Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ReadError(f"cannot read {path}: {exc}")
    return _parse(text, path)


def _parse(text: str, where: str) -> list:
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise ReadError(f"{where} is not JSON: {exc}")
    if not isinstance(data, list):
        raise ReadError(f"{where} is not a JSON list of aspirations")
    return data


def _ratio(asp: dict):
    prog = asp.get("progress")
    if not isinstance(prog, dict):
        return None, None, None
    done, total = prog.get("completed_goals"), prog.get("total_goals")
    if (not isinstance(done, int) or isinstance(done, bool)
            or not isinstance(total, int) or isinstance(total, bool) or total <= 0):
        return done, total, None
    return done, total, done / total


def _origin(asp: dict) -> str:
    try:
        import _goal_source
        src = _goal_source.infer(asp.get("origin_signal"))
    except Exception:  # an import failure must not hide the rest of the report
        src = None
    return src or "unmapped"


def build(compact: list) -> dict:
    active = [a for a in compact if isinstance(a, dict) and a.get("status") == "active"]
    rows, ratios, unmeasured = [], [], []
    by_agent, by_origin, cats = collections.Counter(), collections.Counter(), collections.Counter()
    omitted = []
    for a in active:
        done, total, ratio = _ratio(a)
        agent = str(a.get("created_by_agent") or a.get("created_by") or "unrecorded")
        origin = _origin(a)
        by_agent[agent] += 1
        by_origin[origin] += 1
        rows.append({"id": a.get("id"), "title": a.get("title"), "priority": a.get("priority"),
                     "agent": agent, "origin": origin, "completed_goals": done,
                     "total_goals": total, "ratio": None if ratio is None else round(ratio, 3),
                     "top_goals": [{"id": g.get("id"), "title": g.get("title"), "status": g.get("status")}
                                   for g in (a.get("goals") or [])
                                   if isinstance(g, dict) and g.get("status") in LISTED][:3]})
        if ratio is None:
            unmeasured.append(a.get("id"))
        else:
            ratios.append(ratio)
        if "goals_omitted" in a:
            omitted.append(a.get("id"))
        for g in a.get("goals") or []:
            if isinstance(g, dict) and g.get("status") in OPEN:
                cats[str(g.get("category") or "uncategorized")] += 1
    hist = {"below_20": sum(1 for r in ratios if r < LOW),
            "20_to_80": sum(1 for r in ratios if LOW <= r <= HIGH),
            "above_80": sum(1 for r in ratios if r > HIGH)}
    open_goals = sum(cats.values())
    dist = {c: {"count": n, "share": round(n / open_goals, 3)}
            for c, n in sorted(cats.items(), key=lambda kv: (-kv[1], kv[0]))}
    return {
        "aspirations": len(compact),
        "active_aspirations": len(active),
        "completion_health": round(sum(ratios) / len(ratios), 3) if ratios else None,
        "measured": len(ratios),
        "unmeasured": unmeasured,
        "completion_histogram": hist,
        "completion_histogram_share": {k: round(v / len(ratios), 3) for k, v in hist.items()} if ratios else None,
        "source_by_agent": dict(sorted(by_agent.items())),
        "source_by_origin": dict(sorted(by_origin.items())),
        "open_goals": open_goals,
        "category_distribution": dist,
        "categories_complete": not omitted,
        "goals_omitted_in": omitted,
        "rows": rows,
    }


def render(rep: dict) -> str:
    health = "none measured" if rep["completion_health"] is None else f"{rep['completion_health']:.3f}"
    h = rep["completion_histogram"]
    out = [f"portfolio: {rep['active_aspirations']} active of {rep['aspirations']} aspirations, "
           f"completion_health {health} over {rep['measured']}",
           f"histogram: <20% {h['below_20']}, 20-80% {h['20_to_80']}, >80% {h['above_80']}",
           "by agent: " + (", ".join(f"{k} {v}" for k, v in rep["source_by_agent"].items()) or "none"),
           "by origin: " + (", ".join(f"{k} {v}" for k, v in rep["source_by_origin"].items()) or "none")]
    cats = ", ".join(f"{c} {d['count']} ({d['share']:.0%})" for c, d in rep["category_distribution"].items())
    out.append(f"open goals by category ({rep['open_goals']}): {cats or 'none'}")
    if not rep["categories_complete"]:
        out.append("categories PARTIAL: goals elided in " + ", ".join(str(i) for i in rep["goals_omitted_in"]))
    for r in rep["rows"]:
        comp = "unmeasured" if r["ratio"] is None else f"{r['completed_goals']}/{r['total_goals']} ({r['ratio']:.0%})"
        out.append(f"  {r['id']} [{r['priority']}] {comp} agent={r['agent']} origin={r['origin']}: {r['title']}")
        for g in r["top_goals"]:
            out.append(f"      {g['id']} {g['status']}: {g['title']}")
    return "\n".join(out)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--source", choices=("world", "agent"), default="world",
                    help="which live queue to read (default world)")
    ap.add_argument("--path", help="read this compact JSON list instead of a live queue")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    try:
        compact = load_path(args.path) if args.path else fetch_compact(args.source)
    except ReadError as exc:
        print(f"program-portfolio: {exc} (portfolio UNMEASURED)", file=sys.stderr)
        return 2
    rep = build(compact)
    print(json.dumps(rep, indent=2) if args.json else render(rep))
    return 0


if __name__ == "__main__":
    sys.exit(main())
