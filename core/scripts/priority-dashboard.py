#!/usr/bin/env python3
"""priority-dashboard.py — /priority-review's gather, mismatch and render phases.

Phases 1, 1.5 and 2 of /priority-review are reads, sums and a fixed table. They
move here; reading the user's reorder and applying it (Phases 3 to 5) stay with
the model.

  build [--no-mismatch]
      Reads, in this order:
        aspirations-read.sh --active-compact        world queue
        agent-aspirations-read.sh --active-compact  agent-local queue
        goal-selector.sh select                     the full ranking; each
                                                    aspiration's aggregate score
                                                    is the sum of its ranked
                                                    goals' scores
        pending-questions-read.sh --type priority-review --status pending
        meta-read.sh improvement-velocity.yaml --json
                                                    OHS delta per aspiration: the
                                                    sum of numeric
                                                    ohs_delta_since_previous_ohs_run
                                                    over its completed goals, or
                                                    "n/a" when none is numeric
      Then pipes {asp_id, priority, score} for every active aspiration (both
      queues) to priority-review-mismatch.sh, which keeps its own history in
      meta/ (skipped with --no-mismatch). An all-zero payload is refused by the
      detector; that is reported as `mismatch_skipped`, not a failure. When
      either aspiration read failed (or gave no JSON list) the detector is not
      called either, also named in `mismatch_skipped`: it purges the history of
      every aspiration missing from its payload, so one queue alone would wipe
      the other queue's streaks.
      World rows sort by aggregate score (descending, then id); agent-local rows
      follow in the same order, numbered on. Source is user or agent as
      _goal_source.infer reads the record's origin_signal. A row is NEW when its created_at
      is at or after the bound session's binding.yaml started_at.

Output: JSON {world, agent, pending_question_ids, high_median,
mismatch_skipped, new_since, ranked_goals, failures, text}. `text` is the
dashboard as Phase 2 draws it. `ranked_goals` is the number of goals the
select read ranked, null when that read failed or gave no JSON list. Exit: 0
ok; 1 a read failed (`failures` says which; the dashboard still draws from what
was read); 2 usage.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPTS_DIR.parent.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))
from _runtime_bash import BASH  # noqa: E402  guard-580

TITLE_WIDTH = 44
PRIORITIES = ("HIGH", "MEDIUM", "LOW")


def _run(name, *argv, stdin=None):
    """Run core/scripts/<name> through bash, from the project root."""
    p = subprocess.run(
        [BASH, (SCRIPTS_DIR / name).as_posix(), *argv], input=stdin,
        capture_output=True, text=True, timeout=600, cwd=str(PROJECT_ROOT),
    )
    return p.returncode, p.stdout, p.stderr


def _read_json(name, *argv, failures, label):
    rc, out, err = _run(name, *argv)
    if rc != 0:
        failures.append({"read": label, "rc": rc, "stderr": (err or "").strip()[-300:]})
        return None
    try:
        return json.loads(out or "null")
    except ValueError as e:
        failures.append({"read": label, "error": f"unparseable JSON: {e}"})
        return None


def _progress(asp):
    """The stored progress dict, or the same counts from the goals when absent."""
    prog = asp.get("progress")
    if isinstance(prog, dict) and "total_goals" in prog:
        return (int(prog.get("completed_goals") or 0), int(prog.get("total_goals") or 0),
                int(prog.get("recurring_goals") or 0))
    goals = [g for g in asp.get("goals") or [] if isinstance(g, dict)]
    rec = sum(1 for g in goals if g.get("recurring"))
    nonrec = [g for g in goals if not g.get("recurring")]
    done = sum(1 for g in nonrec if g.get("status") == "completed")
    return done, len(nonrec), rec


def _goals_cell(done, total, rec):
    return f"{done}/{total}" + (f"+{rec}r" if rec else "")


def _ohs_cell(asp, velocity):
    vals = []
    for g in asp.get("goals") or []:
        if not isinstance(g, dict) or g.get("status") != "completed":
            continue
        v = velocity.get(g.get("id"))
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            vals.append(float(v))
    return f"{sum(vals):+.2f}" if vals else "n/a"


def _velocity_map(data):
    out = {}
    entries = (data or {}).get("entries") if isinstance(data, dict) else None
    for e in entries or []:
        if isinstance(e, dict) and e.get("goal_id") and "ohs_delta_since_previous_ohs_run" in e:
            out[e["goal_id"]] = e["ohs_delta_since_previous_ohs_run"]
    return out


def _session_start():
    sid = os.environ.get("MIND_SID", "").strip()
    agent = os.environ.get("MIND_AGENT", "").strip()
    if not sid or not agent:
        return None
    try:
        import yaml
        import _paths
        b = Path(_paths.agent_session_dir(agent, sid)) / "binding.yaml"
        data = yaml.safe_load(b.read_text(encoding="utf-8")) or {}
    except Exception:  # noqa: BLE001 — no binding means no NEW marks
        return None
    v = data.get("started_at")
    return str(v) if v else None


def _source(asp):
    """user or agent, as _goal_source reads the record's origin; "-" when unknown."""
    src = asp.get("goal_source")
    if not src:
        try:
            import _goal_source
            src = _goal_source.infer(asp.get("origin_signal"))
        except Exception:  # noqa: BLE001 — an unreadable origin shows as unknown
            src = None
    return "-" if not src else ("user" if src == "user" else "agent")


def _title(t):
    t = " ".join(str(t or "").split())
    return t if len(t) <= TITLE_WIDTH else t[:TITLE_WIDTH - 3] + "..."


def _rows(asps, scores, velocity, new_since):
    rows = []
    for a in asps:
        if not isinstance(a, dict) or not a.get("id"):
            continue
        done, total, rec = _progress(a)
        created = str(a.get("created_at") or "")
        rows.append({
            "id": a["id"],
            "priority": str(a.get("priority") or "MEDIUM").upper(),
            "title": str(a.get("title") or ""),
            "goals": _goals_cell(done, total, rec),
            "ohs_delta": _ohs_cell(a, velocity),
            "source": _source(a),
            "score": round(scores.get(a["id"], 0.0), 2),
            "new": bool(new_since and created and created >= new_since),
        })
    rows.sort(key=lambda r: (-r["score"], r["id"]))
    return rows


def _render(world, agent, flagged, pending_ids, agent_name):
    out = ["═══ PRIORITY REVIEW ═══════════════════════════", ""]
    if pending_ids:
        out += ["Priority review requested — your input shapes what I work on next.", ""]

    def line(r, with_source):
        pri = r["priority"].ljust(6)
        new = " NEW" if r["new"] else ""
        cells = (f"{r['rank']:>2}. {pri} {r['id']:<8} {_title(r['title']):<{TITLE_WIDTH}} "
                 f"{r['goals']:<8} {r['ohs_delta']:<7}")
        if with_source:
            cells += f" {r['source']}"
        out.append((cells + new).rstrip())
        f = flagged.get(r["id"])
        if f:
            out.append(f"    Δ priority candidate: aggregate score persistently exceeds HIGH "
                       f"median (run_count={f.get('run_count')}, score={f.get('score')} vs "
                       f"HIGH-median {f.get('high_median')})")

    out.append("World Aspirations (shared queue — all agents):")
    out.append("")
    out.append(f" #  Pri    ID       {'Title':<{TITLE_WIDTH}} Goals    OHS Δ   Source")
    for r in world:
        line(r, True)
    if not world:
        out.append(" (none active)")
    out += ["", f"Agent-Local Aspirations ({agent_name or 'this agent'} private queue):", ""]
    out.append(f" #  Pri    ID       {'Title':<{TITLE_WIDTH}} Goals    OHS Δ")
    for r in agent:
        line(r, False)
    if not agent:
        out.append(" (none active)")
    out += ["", "To reorder:",
            '  - "asp-125 should be HIGH" / "make 3 higher than 1"',
            '  - "drop asp-131 to LOW" / "swap 2 and 5"',
            '  - "looks good" to confirm current ranking',
            "═══════════════════════════════════════════════"]
    return "\n".join(out)


def build(no_mismatch=False):
    failures = []
    world_asps = _read_json("aspirations-read.sh", "--active-compact",
                            failures=failures, label="world aspirations")
    agent_asps = _read_json("agent-aspirations-read.sh", "--active-compact",
                            failures=failures, label="agent aspirations")
    ranking = _read_json("goal-selector.sh", "select",
                         failures=failures, label="goal-selector select")
    ranked_goals = len(ranking) if isinstance(ranking, list) else None
    pq = _read_json("pending-questions-read.sh", "--type", "priority-review",
                    "--status", "pending", failures=failures, label="pending questions") or []
    vel = _read_json("meta-read.sh", "improvement-velocity.yaml", "--json",
                     failures=failures, label="improvement velocity")

    scores = {}
    for g in ranking if isinstance(ranking, list) else []:
        if not isinstance(g, dict):
            continue
        aid = g.get("aspiration_id")
        try:
            s = float(g.get("score") or 0.0)
        except (TypeError, ValueError):
            continue
        if aid:
            scores[aid] = scores.get(aid, 0.0) + s

    velocity = _velocity_map(vel)
    new_since = _session_start()
    world = _rows(world_asps if isinstance(world_asps, list) else [], scores, velocity, new_since)
    agent = _rows(agent_asps if isinstance(agent_asps, list) else [], scores, velocity, new_since)
    for i, r in enumerate(world + agent, 1):
        r["rank"] = i

    flagged, high_median, mismatch_skipped = {}, None, None
    if no_mismatch:
        mismatch_skipped = "--no-mismatch"
    elif not (isinstance(world_asps, list) and isinstance(agent_asps, list)):
        mismatch_skipped = ("an aspiration read failed: the detector purges every aspiration"
                            " missing from its payload")
    else:
        payload = [{"asp_id": r["id"], "priority": r["priority"]
                    if r["priority"] in PRIORITIES else "MEDIUM", "score": r["score"]}
                   for r in world + agent]
        if not any(p["score"] for p in payload):
            mismatch_skipped = "all scores zero (the detector refuses an all-zero payload)"
        else:
            rc, out, err = _run("priority-review-mismatch.sh", stdin=json.dumps(payload))
            try:
                parsed = json.loads(out) if rc == 0 else None
            except ValueError:
                parsed = None
            if parsed is None:
                failures.append({"read": "priority-review-mismatch", "rc": rc,
                                 "stderr": (err or "").strip()[-300:]})
            else:
                flagged = {f["asp_id"]: f for f in parsed.get("flagged") or []
                           if isinstance(f, dict) and f.get("asp_id")}
                high_median = parsed.get("high_median")
    for r in world + agent:
        if r["id"] in flagged:
            r["flagged"] = flagged[r["id"]]

    pending_ids = [q.get("id") for q in pq if isinstance(q, dict) and q.get("id")]
    text = _render(world, agent, flagged, pending_ids, os.environ.get("MIND_AGENT", ""))
    return {
        "world": world, "agent": agent, "pending_question_ids": pending_ids,
        "high_median": high_median, "mismatch_skipped": mismatch_skipped,
        "new_since": new_since, "ranked_goals": ranked_goals, "failures": failures, "text": text,
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    b.add_argument("--no-mismatch", action="store_true")
    args = ap.parse_args(argv)
    result = build(no_mismatch=args.no_mismatch)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 1 if result["failures"] else 0


if __name__ == "__main__":
    sys.exit(main())
