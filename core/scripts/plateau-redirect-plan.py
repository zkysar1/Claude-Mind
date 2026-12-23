#!/usr/bin/env python3
"""plateau-redirect-plan — the mechanical half of /aspirations-evolve Step 1.5.

Step 1.5 watches for aspirations that keep completing goals while their
learning yield stalls. The skill had the model pick the active aspirations with
at least plateau_detection.velocity_window completed goals, call
aspiration-trajectory.sh once for them, unwrap the single-id flat answer, then
route each one by fixed rules and fill one of two goal templates by hand. This
command does that routing. One step stays with the model: the
/create-aspiration --plan call a prolonged plateau asks for, which is a skill.

Routing, per aspiration (kept from the skill):
  plateau_detected AND goals_since_inflection >= 2 * velocity_window
      -> "redirect": archive it (aspirations-complete.sh), unless it holds a
         recurring goal, which the data layer refuses to archive; either way
         the model then plans a successor with the printed context.
  plateau_detected (more recent)
      -> "explore": add the HIGH "Investigate: Root causes of plateau" goal.
  diminishing_returns AND completed/total < 0.80
      -> "diminishing": add the MEDIUM "Investigate: Diminishing returns" goal.
  anything else -> left alone (a plateau_exempt maintenance queue never gets
      either flag from the trajectory compiler, g-115-2387).

Default prints the plan and writes nothing. --apply runs the archive and
goal-add calls (each skipped on a dry plan), and reports each call's result.

Exit: 0 planned/applied; 1 an --apply call failed (the rest still ran);
3 aspirations or trajectories unreadable (never read as "no plateau");
2 usage.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

from _runtime_bash import bash_cmd  # noqa: E402  # guard-580: never a bare "bash"

SOURCES = ("world", "agent")


class Unreadable(Exception):
    pass


def windows():
    """(velocity_window, diminishing_returns_window) from core/config/aspirations.yaml."""
    try:
        import yaml
        cfg = yaml.safe_load((SCRIPT_DIR.parent / "config" / "aspirations.yaml")
                             .read_text(encoding="utf-8")) or {}
        pd = cfg.get("plateau_detection") or {}
        return int(pd.get("velocity_window", 5)), int(pd.get("diminishing_returns_window", 5))
    except Exception:  # noqa: BLE001
        return 5, 5


def _run(script, *args, stdin=None):
    proc = subprocess.run(bash_cmd(SCRIPT_DIR / script, *args), input=stdin,
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=180)
    return proc.returncode, proc.stdout, proc.stderr


def _json(run, script, *args):
    rc, out, err = run(script, *args)
    if rc != 0 or not (out or "").strip():
        raise Unreadable("%s %s exit %s, %d bytes: %s"
                         % (script, " ".join(args), rc, len(out or ""), (err or "").strip()[:160]))
    try:
        return json.loads(out)
    except ValueError as e:
        raise Unreadable("%s %s: not JSON (%s)" % (script, " ".join(args), e))


def active(run):
    """Active aspirations from both sources, each tagged with its source."""
    rows = []
    for src in SOURCES:
        data = _json(run, "aspirations-read.sh", "--source", src, "--active")
        if isinstance(data, dict):
            data = data.get("aspirations", [data])
        for a in data or []:
            if isinstance(a, dict) and a.get("id"):
                a = dict(a)
                a.setdefault("source", src)
                rows.append(a)
    return rows


def progress(a):
    """(completed, total) from the record's progress, else counted from its goals."""
    p = a.get("progress") or {}
    goals = [g for g in a.get("goals") or [] if isinstance(g, dict)]
    done = p.get("completed_goals")
    total = p.get("total_goals")
    if done is None:
        done = sum(1 for g in goals if g.get("status") == "completed")
    if total is None:
        total = len(goals)
    return int(done or 0), int(total or 0)


def trajectories(ids, run):
    data = _json(run, "aspiration-trajectory.sh", *ids)
    if len(ids) == 1:  # a single id returns the flat object, several return a keyed one
        data = {ids[0]: data}
    return data


def plan(asps, trajs, vw, dw):
    out = []
    for a in asps:
        t = trajs.get(a["id"]) or {}
        done, total = progress(a)
        base = {"id": a["id"], "title": a.get("title"), "source": a.get("source")}
        cat = t.get("primary_category")
        if t.get("plateau_detected"):
            since = t.get("goals_since_inflection") or 0
            log = ["PLATEAU DETECTED: %s '%s' — learning velocity %.2f over last %d goals"
                   % (a["id"], a.get("title"), float(t.get("current_velocity") or 0), vw)]
            li = t.get("last_inflection_point")
            if li:
                log.append("Last inflection at %s: %s" % (li.get("goal_id"), li.get("description")))
            if since >= vw * 2:
                recurring = any(isinstance(g, dict) and g.get("recurring") for g in a.get("goals") or [])
                log.append("Cannot archive %s — contains recurring goals. Adding exploration goal instead." % a["id"]
                           if recurring else
                           "STRATEGIC REDIRECT: %s — prolonged plateau, recommending archival" % a["id"])
                out.append(dict(base, action="redirect", archive=not recurring, log=log,
                                plan_context=("Learning plateau in '%s' after %d goals. Prior trajectory: %s. FIRST: "
                                              "identify what existing work can be strengthened, deepened, or made "
                                              "more robust. Only pivot to genuinely new directions if deepening is "
                                              "exhausted." % (a.get("title"), since, t.get("summary")))))
            else:
                log.append("STRATEGIC REDIRECT: %s — adding exploration goal" % a["id"])
                out.append(dict(base, action="explore", log=log, goal={
                    "title": "Investigate: Root causes of plateau in %s" % a.get("title"),
                    "description": ("Learning velocity has plateaued. Diagnose WHY velocity dropped — is the "
                                    "approach wrong, are prerequisites missing, or is the problem harder than "
                                    "expected? Try a different approach within the same domain before pivoting "
                                    "to new directions. Prior trajectory summary: %s" % t.get("summary")),
                    "priority": "HIGH", "category": cat, "participants": ["agent"],
                    "origin_signal": "investigate:%s" % a["id"]}))
        elif t.get("diminishing_returns"):
            log = ["DIMINISHING RETURNS: %s '%s' — learning yield declining monotonically over %d goals"
                   % (a["id"], a.get("title"), dw)]
            if total and done / total < 0.80:
                out.append(dict(base, action="diminishing", log=log, goal={
                    "title": "Investigate: Diminishing returns on %s" % a.get("title"),
                    "description": ("Learning yield declining over last %d goals despite continued effort. Check "
                                    "if approach needs adjustment or if aspiration is near its knowledge frontier."
                                    % dw),
                    "priority": "MEDIUM", "category": cat, "participants": ["agent"],
                    "origin_signal": "investigate:%s" % a["id"]}))
            else:
                out.append(dict(base, action="none", log=log + ["near completion: no goal added"]))
    return out


def apply(rows, run):
    ok = True
    for r in rows:
        if r["action"] == "redirect" and r.get("archive"):
            rc, out, err = run("aspirations-complete.sh", "--source", r["source"], r["id"])
            r["applied"] = "archived" if rc == 0 else "FAILED: %s" % (err or out).strip()[:160]
        elif r.get("goal"):
            rc, out, err = run("aspirations-add-goal.sh", "--source", r["source"], r["id"],
                               stdin=json.dumps(r["goal"]))
            r["applied"] = ("added: %s" % out.strip()[:80]) if rc == 0 else "FAILED: %s" % (err or out).strip()[:160]
        else:
            continue
        ok &= not r["applied"].startswith("FAILED")
    return ok


def main(argv=None, run=None):
    ap = argparse.ArgumentParser(
        prog="plateau-redirect-plan.sh",
        description="Route each active aspiration with enough completed goals by its learning trajectory "
                    "(redirect / explore / diminishing), printing the plan; --apply archives and adds the goals.")
    ap.add_argument("--apply", action="store_true", help="run the archive and goal-add calls")
    args = ap.parse_args(argv)
    run = run or _run
    vw, dw = windows()
    try:
        asps = [a for a in active(run) if progress(a)[0] >= vw]
        trajs = trajectories([a["id"] for a in asps], run) if asps else {}
    except Unreadable as e:
        print(json.dumps({"error": str(e)}, indent=1))
        return 3
    rows = plan(asps, trajs, vw, dw)
    ok = apply(rows, run) if args.apply else True
    print(json.dumps({"velocity_window": vw, "qualifying": [a["id"] for a in asps],
                      "actions": [r for r in rows if r["action"] != "none"],
                      "noted": [r for r in rows if r["action"] == "none"]}, indent=1, ensure_ascii=False))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
