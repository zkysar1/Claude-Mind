#!/usr/bin/env python3
"""skill-substitute -- is a similar skill measurably better than the one picked?

/decompose's "Skill Inference Refinement" had the model, for each sub-goal with
a skill, read the skill's similar_to relations, read the whole quality summary
and swap in a similar skill whose `overall` beats the pick by more than 0.15.
This script makes that comparison from the same two reads.

Usage:
    skill-substitute.py --skill SKILL

SKILL may carry a leading "/" and arguments ("/research-topic foo"): the name
is the first word without the slash, the form both stores use.

Rules:
  - Candidates are the skills on the other end of a `similar_to` relation
    (`skill-relations.sh read --similar`).
  - Quality is `overall` from `skill-evaluate.sh read --all --summary`.
  - A skill with no evaluations has no quality evidence: an unevaluated pick is
    never replaced (there is nothing to compare against), and an unevaluated
    candidate is never chosen. A missing summary row counts as unevaluated.
    The skill text compared raw `overall`, where an unevaluated skill reads 0.0,
    so any evaluated neighbour beat it by "more than 0.15".
  - A candidate wins when its overall exceeds the pick's by more than
    MARGIN (0.15); the best such candidate is returned (ties by name).

Output: one JSON line, {skill, substitute, delta, skill_overall, reason,
candidates: [{skill, overall, evaluations}]}. substitute is null when the pick
stands. Exit 0 on an answer; 2 when a read failed (reason says which).
"""

import argparse
import json
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

MARGIN = 0.15
SUBPROCESS_TIMEOUT = 120


class ReadError(Exception):
    pass


def skill_name(raw):
    parts = (raw or "").strip().split()
    return parts[0].lstrip("/") if parts else ""


def _read_json(script, *args):
    from _runtime_bash import bash_cmd
    try:
        proc = subprocess.run(bash_cmd(SCRIPT_DIR / script, *args), capture_output=True,
                              text=True, timeout=SUBPROCESS_TIMEOUT)
    except subprocess.TimeoutExpired:
        raise ReadError(f"{script} timed out")
    if proc.returncode != 0:
        raise ReadError(f"{script} {' '.join(args)} exit {proc.returncode}")
    try:
        return json.loads(proc.stdout)
    except ValueError:
        raise ReadError(f"{script} {' '.join(args)} printed no JSON")


def similar_skills(name, relations):
    out = []
    for r in relations if isinstance(relations, list) else []:
        if not isinstance(r, dict) or r.get("type") != "similar_to":
            continue
        src, tgt = skill_name(r.get("source")), skill_name(r.get("target"))
        other = tgt if src == name else src if tgt == name else None
        if other and other != name and other not in out:
            out.append(other)
    return out


def decide(raw_skill, relations, summary):
    name = skill_name(raw_skill)
    quality = {}
    for row in summary if isinstance(summary, list) else []:
        if isinstance(row, dict) and row.get("skill"):
            quality[skill_name(row["skill"])] = row
    out = {"skill": name, "substitute": None, "delta": None, "skill_overall": None,
           "reason": "", "candidates": []}
    cands = similar_skills(name, relations)
    if not cands:
        out["reason"] = "no similar_to relation"
        return out

    def q(s):
        row = quality.get(s) or {}
        ev = row.get("total_evaluations") or 0
        ov = row.get("overall")
        ok = isinstance(ev, (int, float)) and ev > 0 and isinstance(ov, (int, float)) \
            and not isinstance(ov, bool)
        return (float(ov) if ok else None), (ev if isinstance(ev, (int, float)) else 0)

    mine, _ = q(name)
    out["skill_overall"] = mine
    for c in cands:
        ov, ev = q(c)
        out["candidates"].append({"skill": c, "overall": ov, "evaluations": ev})
    if mine is None:
        out["reason"] = "the picked skill has no evaluations to compare against"
        return out
    # Rounded before the compare: 0.65 - 0.5 is 0.15000000000000002 in floats.
    better = [(round(c["overall"] - mine, 6), c["skill"]) for c in out["candidates"]
              if c["overall"] is not None and round(c["overall"] - mine, 6) > MARGIN]
    if not better:
        out["reason"] = f"no evaluated similar skill beats it by more than {MARGIN}"
        return out
    delta, best = sorted(better, key=lambda p: (-p[0], p[1]))[0]
    out.update(substitute=best, delta=round(delta, 4),
               reason=f"{best} beats {name} by {round(delta, 4)}")
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--skill", required=True, help="the skill picked for the sub-goal")
    args = ap.parse_args(argv)
    name = skill_name(args.skill)
    try:
        relations = _read_json("skill-relations.sh", "read", "--similar", name)
        summary = _read_json("skill-evaluate.sh", "read", "--all", "--summary")
    except ReadError as e:
        print(json.dumps({"skill": name, "substitute": None, "reason": str(e)}))
        return 2
    print(json.dumps(decide(args.skill, relations, summary)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
