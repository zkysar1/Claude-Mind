#!/usr/bin/env python3
"""File a goal-generation run's survivors and build its announcement (generate-domain-goals Phases 5-6).

The skill had the model build each goal payload from the run's candidates by
hand, file them one at a time, split off the tier-2 holdback past batch_target,
read a sample back, persist the run package and compose the board post's counts.
This does that mechanical part.

  file      reads the run package the model wrote, takes the VERIFIED and PARTIAL
            candidates in order, holds back everything past --batch-target as
            tier 2, and files the rest through aspirations-file-goalset.sh as one
            plan (plan_id generation-<date>-<asp>; participants [agent], status
            pending and the run's origin_signal as defaults; verification
            outcomes from each candidate's acceptance list). That script files
            sequentially, never double-files on a re-run, and reports each
            duplication refusal with the goals it matched. Then it reads a sample
            of filed ids back with --full, writes the run package (candidates,
            verdicts, filed ids, refusals, tier 2) to the agent temp store and
            builds the announcement text.
  announce  posts that announcement to the coordination board, as its own call
            (guard-409: never chained to a state write). Fail-soft: exit 0.

Package in: {"raw_count": N, "candidates": [{"ref", "title", "description",
"priority", "category", "intended_agent", "work_class", "acceptance": [...],
"verdict", "override_duplication"?}]}.

file prints {"filed", "refused", "held_tier2", "readback", "counts", "lanes",
"id_range", "package_path", "announcement", "goalset_rc"}; exit is the goalset's
(0 every goal filed, 4 refusals to inspect, 5 interrupted: re-run later), 2 on a
bad package or failed call. The model keeps generation, the gauntlet, the verdict
on each refusal (drop it, or add override_duplication naming the matched ids and
re-run), a new aspiration, and the brief refresh.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from datetime import date
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

SURVIVING = ("VERIFIED", "PARTIAL")
HAS_ID = ("filed", "present", "landed")
READBACK_SAMPLE = 3


def _run(script, *args, stdin=None, timeout=900):
    from _runtime_bash import bash_cmd  # guard-580: never a bare "bash"
    proc = subprocess.run(bash_cmd(SCRIPT_DIR / script, *args), input=stdin,
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=timeout)
    return proc.returncode, proc.stdout, proc.stderr


def default_package_path(today):
    from _paths import agent_dir
    agent = os.environ.get("MIND_AGENT") or os.environ.get("MIND_AGENT")
    if not agent:
        raise ValueError("no agent bound: pass --package-out")
    return agent_dir(agent) / "temp" / f"goal-generation-{today}.json"


def survivors(package):
    cands = package.get("candidates")
    if not isinstance(cands, list):
        raise ValueError("package has no candidates list")
    out = []
    for i, c in enumerate(cands, 1):
        if isinstance(c, dict) and str(c.get("verdict", "")).upper() in SURVIVING:
            out.append({**c, "ref": str(c.get("ref") or f"c{i}")})
    return out


def build_plan(chosen, asp, origin, today):
    goals = []
    for c in chosen:
        g = {"ref": c["ref"], "title": c["title"], "description": c.get("description", ""),
             "verification": {"outcomes": list(c.get("acceptance") or []), "checks": []}}
        for key in ("priority", "category", "intended_agent", "work_class", "override_duplication"):
            if c.get(key):
                g[key] = c[key]
        goals.append(g)
    return {"plan_id": f"generation-{today}-{asp}", "aspiration": asp,
            "defaults": {"participants": ["agent"], "status": "pending", "origin_signal": origin},
            "goals": goals}


def _leading_json(text):
    try:
        obj, _ = json.JSONDecoder().raw_decode((text or "").lstrip())
    except ValueError:
        return None
    return obj if isinstance(obj, dict) else None


def readback(run, ids):
    sampled, missing = ids[:READBACK_SAMPLE], []
    for gid in sampled:
        rc, out, _ = run("aspirations-query.sh", "--goal-field", "id", gid, "--full", timeout=180)
        try:
            rows = json.loads(out or "") if rc == 0 else None
        except ValueError:
            rows = None
        if not rows:
            missing.append(gid)
    return {"sampled": sampled, "missing": missing}


def announcement(counts, lanes, id_range, note=None):
    lines = [f"Goal generation: {counts['raw']} raw -> {counts['verified']} verified -> {counts['filed']} filed"
             f" ({counts['refused']} refused by the duplication gate, {counts['tier2']} held as tier 2)."]
    if lanes:
        lines.append("Lanes: " + ", ".join(lanes) + ".")
    if id_range:
        lines.append(f"Goal ids: {id_range}.")
    if note:
        lines.append(str(note).strip())
    return "\n".join(lines)


def file_run(package, asp, origin, batch_target, package_out, *, source=None, dry_run=False,
             note=None, run=None, today=None):
    run = run or _run
    today = today or date.today().isoformat()
    if batch_target < 0:
        raise ValueError("--batch-target must be 0 or more")
    alive = survivors(package)
    chosen, tier2 = alive[:batch_target], alive[batch_target:]
    plan = build_plan(chosen, asp, origin, today)
    package_out = Path(package_out)
    package_out.parent.mkdir(parents=True, exist_ok=True)
    plan_path = package_out.with_suffix(".plan.json")
    plan_path.write_text(json.dumps(plan, indent=2), encoding="utf-8")
    args = [str(plan_path)] + (["--source", source] if source else []) + (["--dry-run"] if dry_run else [])
    rc, out, err = run("aspirations-file-goalset.sh", *args)
    report = _leading_json(out)
    if report is None:
        raise RuntimeError("aspirations-file-goalset failed, rc=%s: %s" % (rc, (err or out or "").strip()[:200]))
    rows = [g for g in report.get("goals") or [] if isinstance(g, dict)]
    filed = [{"ref": g.get("ref"), "goal_id": g.get("goal_id")} for g in rows
             if g.get("status") in HAS_ID and g.get("goal_id")]
    refused = [{"ref": g.get("ref"), "status": g.get("status"), "failing_checks": g.get("failing_checks"),
                "matches": g.get("matches"), "error": g.get("error")}
               for g in rows if g.get("status") not in HAS_ID + ("would-file",)]
    ids = [f["goal_id"] for f in filed]
    by_ref = {c["ref"]: c for c in chosen}
    lanes = sorted({str(by_ref[f["ref"]].get("category")) for f in filed
                    if f["ref"] in by_ref and by_ref[f["ref"]].get("category")})
    counts = {"raw": int(package.get("raw_count") or len(package.get("candidates") or [])),
              "verified": len(alive), "filed": len(filed), "refused": len(refused), "tier2": len(tier2)}
    id_range = f"{ids[0]}..{ids[-1]}" if len(ids) > 1 else (ids[0] if ids else None)
    result = {"filed": filed, "refused": refused, "held_tier2": [c["ref"] for c in tier2],
              "readback": readback(run, ids) if ids and not dry_run else {"sampled": [], "missing": []},
              "counts": counts, "lanes": lanes, "id_range": id_range, "package_path": str(package_out),
              "announcement": announcement(counts, lanes, id_range, note), "goalset_rc": rc}
    package_out.write_text(json.dumps({**package, "date": today, "aspiration": asp, "origin_signal": origin,
                                       "batch_target": batch_target, "result": result,
                                       "tier2": tier2}, indent=2), encoding="utf-8")
    return result


def announce(package_out, run=None):
    run = run or _run
    data = json.loads(Path(package_out).read_text(encoding="utf-8"))
    text = ((data.get("result") or {}).get("announcement") or "").strip()
    if not text:
        return {"posted": False, "reason": "no announcement in the package"}
    rc, out, err = run("board-post.sh", "--channel", "coordination", "--type", "status",
                       "--tags", "product,generation", stdin=text + "\n", timeout=120)
    return {"posted": rc == 0, "rc": rc, "output": ((out or err or "").strip().splitlines() or [""])[-1]}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("file")
    f.add_argument("--package", required=True, help="the run package JSON the model wrote")
    f.add_argument("--asp", required=True)
    f.add_argument("--source", choices=("world", "agent"))
    f.add_argument("--origin", required=True, help="user_directive or recurring_cadence:<goal-id>")
    f.add_argument("--batch-target", required=True, type=int)
    f.add_argument("--package-out", help="default agents/<agent>/temp/goal-generation-<date>.json")
    f.add_argument("--note", help="corrections or kills worth knowing, for the announcement")
    f.add_argument("--dry-run", action="store_true")
    n = sub.add_parser("announce")
    n.add_argument("--package-out", required=True)
    a = ap.parse_args(argv)
    if a.cmd == "announce":
        try:
            res = announce(a.package_out)
        except (OSError, ValueError, subprocess.SubprocessError) as e:
            res = {"posted": False, "reason": str(e)}
        print(json.dumps(res, indent=2))
        return 0
    try:
        package = json.loads(Path(a.package).read_text(encoding="utf-8"))
        out = a.package_out or default_package_path(date.today().isoformat())
        res = file_run(package, a.asp, a.origin, a.batch_target, out, source=a.source,
                       dry_run=a.dry_run, note=a.note)
    except (OSError, ValueError, RuntimeError) as e:
        print(json.dumps({"error": str(e)}))
        return 2
    print(json.dumps(res, indent=2))
    return res["goalset_rc"] if res["goalset_rc"] in (0, 4, 5) else 2


if __name__ == "__main__":
    sys.exit(main())
