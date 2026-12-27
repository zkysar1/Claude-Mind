#!/usr/bin/env python3
"""Skill Curation in one call (aspirations-evolve Step 9.5), the shape of skill-discovery-plan.

    bash core/scripts/skill-curation-plan.sh --aspiration <asp>          # print the plan
    bash core/scripts/skill-curation-plan.sh --aspiration <asp> --file   # file the goals too
    bash core/scripts/skill-curation-plan.sh ... --quality-bar           # then the quality bar
    (tests: --underperforming-json F --thresholds-json F --goals-json F --skill-goals-json F)

Step 9.5 had the model read quality_thresholds from skill-gaps.yaml, run
`skill-evaluate.sh underperforming --threshold <retirement_floor>`, and per
record with enough evaluations run two aspirations-query.sh probes and file a
"Retire forged skill" or "Improve forged skill" goal by hand, or flag a base
skill. Nothing checked for an open follow-up, so every evolve pass re-filed the
same Retire goal; and the endpoint returns a skill when its overall score OR any
one dimension is under the floor, so one weak dimension was enough to retire a
skill scoring 0.9 overall.

Per record (the key is `skill`, never `name`, g-115-1403; `forged` comes from
the record, g-115-6720):

* HOLD    fewer than quality_thresholds.min_evaluations evaluations;
* SKIP    an active goal (pending, in-progress, blocked, candidate) names the
          skill in its title or description (skill-discovery-plan.active_followups);
* RETIRE  forged, overall under retirement_floor, and no pending goal carries
          the skill in its `skill` field (as `s` or `/s`);
* IMPROVE forged otherwise (pending skill goals, or only a dimension is low);
* BASE    not forged: a base skill cannot be retired, so the model decides
          how to raise it (the plan files nothing).

Every line starts `SKILL CURATION:` (or `SKILL ALERT:` for BASE), the journal
words verification looks for. --file sends each RETIRE / IMPROVE goal as stdin
JSON to `aspirations-add-goal.sh --source <store> <asp>` (<store> from
_escalation_target.source_flag) and stops at the first failure.

--quality-bar (opt-in; without it nothing below runs) then makes Step 9.5's
quality-bar tightening: `skill-evaluate.sh report`; IF summary.avg_overall >
0.80 AND summary.total_skills_evaluated >= 5, `meta-read.sh
skill-quality-strategy.yaml --field review_threshold --json`; IF that is < 0.60,
meta-guarded-set's guarded_set(skill-quality-strategy.yaml, review_threshold,
0.60, "Average quality <avg> supports higher bar"), the function behind
`meta-guarded-set.sh`, with its cooldown and dead-end guards. One more line,
`SKILL CURATION: quality-bar: met|not met (<each value and comparison>)`, a met
bar followed by the guarded write's own line. A read that fails or a value that
is not a number prints `quality-bar: not evaluated (<reason>)` and writes
nothing, never "not met": the model then runs the step by hand. The bar never
changes the exit code, and it runs only after the plan printed nothing wrong.

The guard's reason, moved here from the skill with the code that applies it:

        # DEAD-END GUARD (, 2026-08-04). This write is a meta-strategy
        # threshold change like any other, so it needs the SAME guard Step 0.7
        # already applies to its own writes — it did not have one, and the value
        # it hardcodes is a REGISTERED dead end. Measured this pass: de-004
        # (skill-quality-strategy.yaml / review_threshold / 0.6) carries
        # failure_pattern "Rolled back 2 times" and times_matched 5, while the
        # live file sits at review_threshold 0.5 and avg_quality reads 0.9706 —
        # so the unguarded branch fires EVERY evolve pass and had already made
        # five attempts at a twice-reverted value. The guard is the fix; do NOT
        # "fix" this by raising the literal, which only renames the dead end.
        # It runs Step 0.7's guards itself (cooldown, then active AND reviewed dead
        # ends), since Step 0.7 is SKIPPED whole when curriculum-contract-check.sh
        # denies allow_meta_edits. Log its line as "SKILL CURATION: <line>"; a
        # blocked-dead-end leaves the bar at {review_threshold}.

Exit: 0 plan printed (and filed); 2 an input could not be read or a filing failed.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))


def _load(name, file):
    spec = importlib.util.spec_from_file_location(name, SCRIPT_DIR / file)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


sdp = _load("skill_discovery_plan", "skill-discovery-plan.py")
ReadError = sdp.ReadError
DEFAULTS = {"retirement_floor": 0.30, "min_evaluations": 5}


def load_thresholds(path=None):
    if path:
        data = sdp._json(sdp._read_file(path), "thresholds-json")
    else:
        cg = _load("config_get", "config-get.py")
        try:
            data = cg.get("skill-gaps.yaml", ["quality_thresholds"])["values"].get("quality_thresholds")
        except Exception as exc:  # noqa: BLE001
            raise ReadError(f"skill-gaps.yaml quality_thresholds: {exc}") from None
    if not isinstance(data, dict):
        raise ReadError("quality_thresholds missing")
    return {k: data.get(k, v) for k, v in DEFAULTS.items()}


def load_underperforming(floor, path=None):
    text = sdp._read_file(path) if path else sdp._run_wrapper(
        "skill-evaluate.sh", "underperforming", "--threshold", str(floor))
    data = sdp._json(text, "skill-evaluate underperforming")
    if isinstance(data, dict):
        data = data.get("skills") or data.get("results")
    if not isinstance(data, list):
        raise ReadError("skill-evaluate underperforming: not a list")
    return data


def pending_skill_goals(skill, rows=None):
    """Ids of pending goals whose `skill` field is s or /s."""
    if rows is None:
        rows = []
        for v in (skill, f"/{skill}"):
            got = sdp._json(sdp._run_wrapper("aspirations-query.sh", "--goal-status", "pending",
                                             "--goal-field", "skill", v), "aspirations-query")
            if not isinstance(got, list):
                raise ReadError("aspirations-query: not a list")
            rows += got
    else:
        rows = [r for r in rows if str(r.get("skill") or "") in (skill, f"/{skill}")
                and r.get("status") == "pending"]
    return sorted({str(r.get("goal_id") or r.get("id")) for r in rows if isinstance(r, dict)})


def build_plan(records, th, goals_rows=None, skill_rows=None):
    plan = []
    floor, min_n = float(th["retirement_floor"]), int(th["min_evaluations"])
    for rec in records:
        if not isinstance(rec, dict) or not rec.get("skill"):
            continue
        name = rec["skill"]
        overall = float(rec.get("overall") or 0.0)
        n = int(rec.get("total_evaluations") or 0)
        e = {"skill": name, "overall": overall, "evaluations": n, "forged": bool(rec.get("forged")),
             "dimensions_below": [d.get("dimension") for d in rec.get("dimensions_below") or []
                                  if isinstance(d, dict)]}
        if n < min_n:
            plan.append(dict(e, action="hold"))
            continue
        if not e["forged"]:
            plan.append(dict(e, action="base"))
            continue
        existing = sdp.active_followups(name, goals_rows)
        if existing:
            plan.append(dict(e, action="skip", existing_goals=existing))
            continue
        pend = pending_skill_goals(name, skill_rows)
        if overall < floor and not pend:
            title = f"Retire forged skill: {name}"
            action = "retire"
        else:
            low = ", ".join(e["dimensions_below"]) or "overall"
            title = f"Improve forged skill: {name} (quality {overall:.2f}; low: {low})"
            action = "improve"
        plan.append(dict(e, action=action, pending_skill_goals=pend, goal={
            "title": title,
            "description": (f"Skill curation (aspirations-evolve Step 9.5): {name} scored overall {overall:.2f} "
                            f"after {n} evaluations (retirement floor {floor}); dimensions below the floor: "
                            f"{', '.join(e['dimensions_below']) or 'none'}. "
                            + ("No pending goal uses it." if action == "retire"
                               else f"Pending goals using it: {', '.join(pend) or 'none'}.")),
            "priority": "MEDIUM", "category": "framework-meta", "participants": ["agent"],
            # the registered lane for automated detectors; gates/origin_signal.py refuses an unlisted prefix
            "origin_signal": f"detector:skill-curation:{name}:{action}"}))
    return plan


def file_plan(plan, aspiration, today):
    filed = []
    src = sdp._source_for(aspiration)
    for e in plan:
        if e["action"] not in ("retire", "improve"):
            continue
        try:
            sdp._run_wrapper("aspirations-add-goal.sh", "--source", src, aspiration,
                             stdin=json.dumps(e["goal"], ensure_ascii=False))
        except ReadError as exc:
            raise ReadError(f"filing {e['skill']} failed after {len(filed)} filed {filed}: {exc}") from None
        filed.append(e["skill"])
    return filed


def render(plan, filed):
    if not plan:
        return "SKILL CURATION: no underperforming skills"
    out = []
    for e in plan:
        q = f"quality {e['overall']:.2f} after {e['evaluations']} evaluations"
        a = e["action"]
        if a == "base":
            out.append(f"SKILL ALERT: Base skill {e['skill']} {q} — user review recommended")
        elif a == "hold":
            out.append(f"SKILL CURATION: HOLD {e['skill']} ({q}; too few evaluations)")
        elif a == "skip":
            out.append(f"SKILL CURATION: SKIP {e['skill']} ({q}): active follow-up {', '.join(e['existing_goals'])}")
        else:
            out.append(f"SKILL CURATION: {a.upper()} {e['skill']} ({q}): {e['goal']['title']}")
    if filed is not None:
        out.append(f"SKILL CURATION: filed {len(filed)} goal(s)")
    return "\n".join(out)


QB_FILE, QB_FIELD, QB_VALUE = "skill-quality-strategy.yaml", "review_threshold", "0.60"
QB_AVG_OVER, QB_MIN_SKILLS, QB_THRESHOLD_UNDER = 0.80, 5, 0.60


def _number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def quality_bar(read=None, setter=None):
    """Step 9.5's quality-bar tightening. Returns {verdict, line, compared[, write]}.

    read(wrapper, *args) -> stdout (raises ReadError); setter(file, dotpath, value, reason)
    -> guarded_set's result. Both injectable; the defaults are the live wrappers and
    meta-guarded-set.guarded_set. Nothing is written unless every read parsed and every
    comparison holds.
    """
    read = read or sdp._run_wrapper
    compared = {}

    def out(verdict, why):
        return {"verdict": verdict, "compared": compared,
                "line": f"SKILL CURATION: quality-bar: {verdict} ({why})"}

    try:
        rep = sdp._json(read("skill-evaluate.sh", "report"), "skill-evaluate report")
    except ReadError as exc:
        return out("not evaluated", str(exc))
    summ = rep.get("summary") if isinstance(rep, dict) else None
    avg = summ.get("avg_overall") if isinstance(summ, dict) else None
    n = summ.get("total_skills_evaluated") if isinstance(summ, dict) else None
    if not _number(avg) or not isinstance(n, int) or isinstance(n, bool):
        return out("not evaluated", "skill-evaluate report: summary.avg_overall or "
                                    "summary.total_skills_evaluated missing or not a number")
    compared.update(avg_overall=avg, total_skills_evaluated=n)
    why = (f"avg_overall {avg} > {QB_AVG_OVER:.2f}: {'yes' if avg > QB_AVG_OVER else 'no'}; "
           f"total_skills_evaluated {n} >= {QB_MIN_SKILLS}: {'yes' if n >= QB_MIN_SKILLS else 'no'}")
    if not (avg > QB_AVG_OVER and n >= QB_MIN_SKILLS):
        return out("not met", why)
    try:
        t = sdp._json(read("meta-read.sh", QB_FILE, "--field", QB_FIELD, "--json"), f"meta-read {QB_FIELD}")
    except ReadError as exc:
        return out("not evaluated", f"{why}; {exc}")
    if not _number(t):
        return out("not evaluated", f"{why}; {QB_FILE} {QB_FIELD} is not a number: {t!r}")
    compared[QB_FIELD] = t
    why += f"; {QB_FIELD} {t} < {QB_THRESHOLD_UNDER:.2f}: {'yes' if t < QB_THRESHOLD_UNDER else 'no'}"
    if not t < QB_THRESHOLD_UNDER:
        return out("not met", why)
    mgs = _load("meta_guarded_set", "meta-guarded-set.py")
    setter = setter or mgs.guarded_set
    try:
        res = setter(QB_FILE, QB_FIELD, QB_VALUE, f"Average quality {avg} supports higher bar")
        said = mgs.line(res)
    except Exception as exc:  # noqa: BLE001 -- the plan's exit code never depends on the bar
        res = {"result": "raised", "error": type(exc).__name__}
        said = f"guarded write raised {type(exc).__name__}; outcome unknown, read {QB_FILE} {QB_FIELD}"
    r = out("met", why)
    r["write"] = res
    r["line"] += f": {said}"
    return r


def main(argv=None):
    import datetime
    ap = argparse.ArgumentParser(description="Plan (and optionally file) aspirations-evolve Step 9.5's "
                                             "skill-curation goals.")
    ap.add_argument("--aspiration", help="the aspiration RETIRE/IMPROVE goals go into (required with --file)")
    ap.add_argument("--file", action="store_true")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--quality-bar", action="store_true",
                    help="after the plan, make the quality-bar tightening through meta-guarded-set's guards")
    ap.add_argument("--underperforming-json")
    ap.add_argument("--thresholds-json")
    ap.add_argument("--goals-json", help="goal rows with title/description/status, for the follow-up dedup")
    ap.add_argument("--skill-goals-json", help="goal rows with skill/status, for the pending-skill-goal check")
    a = ap.parse_args(argv)
    if a.file and not a.aspiration:
        print("[skill-curation-plan] --file needs --aspiration", file=sys.stderr)
        return 2
    try:
        th = load_thresholds(a.thresholds_json)
        recs = load_underperforming(th["retirement_floor"], a.underperforming_json)
        rows = sdp._json(sdp._read_file(a.goals_json), "goals-json") if a.goals_json else None
        srows = sdp._json(sdp._read_file(a.skill_goals_json), "skill-goals-json") if a.skill_goals_json else None
        plan = build_plan(recs, th, rows, srows)
    except ReadError as exc:
        print(f"[skill-curation-plan] cannot read: {exc}", file=sys.stderr)
        return 2
    filed = None
    if a.file:
        try:
            filed = file_plan(plan, a.aspiration, datetime.date.today().isoformat())
        except ReadError as exc:
            print(f"[skill-curation-plan] {exc}", file=sys.stderr)
            return 2
    qb = quality_bar() if a.quality_bar else None
    if a.json:
        doc = {"plan": plan, "filed": filed}
        if qb is not None:
            doc["quality_bar"] = qb
        print(json.dumps(doc, indent=1, ensure_ascii=False))
    else:
        print(render(plan, filed) + (f"\n{qb['line']}" if qb else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
