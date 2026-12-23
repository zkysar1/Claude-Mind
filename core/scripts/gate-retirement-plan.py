#!/usr/bin/env python3
"""Gate-retirement filing plan in one call (aspirations-evolve).

    bash core/scripts/gate-retirement-plan.sh --journal [--json]
    bash core/scripts/gate-retirement-plan.sh --eval-json FILE --aspirations-json FILE

aspirations-evolve's "Gate Retirement Evaluation" sub-phase runs
gate-retirement-eval.sh and then, for every actionable recommendation (retire,
tighten, widen, investigate, inert_candidate), had the model append the record
to meta/gate-eval-recommendations.jsonl by hand, look for an open goal already
naming the gate, read the evidence to pick a goal type and priority, and write a
title. This script does that bookkeeping and prints one filing plan: per gate,
either the open goal that already covers it (skip) or the goal to file (type,
priority, title, description). Filing stays with the caller.

Investigate is split by the evaluator's own evidence, never by the bare counter:

* `fail_open_recent_causes.fault > 0` (rows carry `gate_error`) -> the gate
  threw: Investigate, HIGH.
* `fail_open_recent_causes.unattributed > 0` with no fault -> the emitter
  dropped the cause: Investigate, MEDIUM ("fix the emitter").
* an all-noop gate whose false-negative side is the expensive side (the
  evaluator puts fp_cost/fn_cost in evidence) -> a working preventive guard
  whose rare condition did not occur: Idea, MEDIUM, on its scope.
* anything else, including a legacy fail_open with no cause split -> MEDIUM.
  Never HIGH on the fail_open counter alone (g-029-82).

A fail_open row that names its path (extra.decision_path or extra.reason, e.g.
a JSONDecodeError on empty stdin) and has no gate_error is a designed DECLINE;
the evaluator does not recommend investigate for those (g-115-9677), which is
what manufactured the phantom investigations g-001-292 and g-115-4180.

Dedup: a gate is skipped when a goal that is not terminal (aspirations.py
TERMINAL_GOAL_STATUSES) in the world or agent store has a title naming the gate
id as a whole token. A world read failure is fatal (rc 2), because a plan with
dedup unknown would file duplicates; an agent read failure is reported.

--journal logs every actionable record as one `gate-eval-recommendation`
event through evolution-log-append.sh (daemon-routed, fleet-shared). The skill
used to `echo >>` the record into meta/gate-eval-recommendations.jsonl, a
box-local raw append the evolve-gate-eval-raw-append-guard named check refuses
(g-115-1971, guard-996); that file stays a frozen legacy artifact.

Exit codes: 0 = plan printed. 2 = the evaluation or the world aspirations could
not be read, or an evolution-log append failed.
"""
from __future__ import annotations

import argparse
import datetime
import json
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _paths import CONFIG_DIR, PROJECT_ROOT  # type: ignore  # noqa: E402
from _runtime_bash import BASH  # type: ignore  # noqa: E402  # guard-580
from aspirations import TERMINAL_GOAL_STATUSES  # type: ignore  # noqa: E402

ACTIONABLE = ("retire", "tighten", "widen", "investigate", "inert_candidate")
JOURNAL_EVENT = "gate-eval-recommendation"


class ReadError(Exception):
    pass


def _run_wrapper(name, *argv, stdin=None):
    script = Path(PROJECT_ROOT) / "core" / "scripts" / name
    try:
        cp = subprocess.run([BASH, script.as_posix(), *argv], capture_output=True, input=stdin,
                            text=True, encoding="utf-8", timeout=300, cwd=str(PROJECT_ROOT))
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ReadError(f"{name}: {type(exc).__name__}") from None
    if cp.returncode != 0:
        raise ReadError(f"{name} rc={cp.returncode}: {cp.stderr.strip()[:160]}")
    return cp.stdout


def _json(text, where):
    try:
        return json.loads(text)
    except ValueError:
        raise ReadError(f"{where} printed {len(text)} bytes that are not JSON") from None


def _read_file(path):
    try:
        return Path(path).read_text(encoding="utf-8")
    except OSError as exc:
        raise ReadError(f"{path}: {type(exc).__name__}") from None


def load_eval(path):
    text = _read_file(path) if path else _run_wrapper("gate-retirement-eval.sh", "--output", "json")
    data = _json(text, path or "gate-retirement-eval.sh")
    if not isinstance(data, dict) or not isinstance(data.get("recommendations"), list):
        raise ReadError("evaluation has no recommendations list")
    return data


def _goals(data):
    asps = data if isinstance(data, list) else (data.get("aspirations") or [] if isinstance(data, dict) else [])
    return [g for a in asps if isinstance(a, dict) for g in (a.get("goals") or []) if isinstance(g, dict)]


def load_open_goals(path):
    """Return (open goals, note). World failure raises; agent failure is a note."""
    if path:
        return [g for g in _goals(_json(_read_file(path), path))
                if g.get("status") not in TERMINAL_GOAL_STATUSES], None
    goals = _goals(_json(_run_wrapper("aspirations-read.sh", "--source", "world", "--active"),
                         "aspirations-read.sh --source world"))
    note = None
    try:
        goals += _goals(_json(_run_wrapper("aspirations-read.sh", "--source", "agent", "--active"),
                              "aspirations-read.sh --source agent"))
    except ReadError as exc:
        note = f"agent aspirations not checked for duplicates: {exc}"
    return [g for g in goals if g.get("status") not in TERMINAL_GOAL_STATUSES], note


def load_fn_descriptions():
    try:
        import yaml  # type: ignore
        data = yaml.safe_load((Path(CONFIG_DIR) / "gates.yaml").read_text(encoding="utf-8")) or {}
    except Exception:  # noqa: BLE001 -- a hint, never a reason to fail the plan
        return {}
    return {g.get("id"): g.get("fn_description") for g in data.get("gates") or []
            if isinstance(g, dict) and g.get("id")}


def existing_goal(gid, goals):
    pat = re.compile(r"(?<![\w-])" + re.escape(gid) + r"(?![\w-])")
    for g in goals:
        if pat.search(str(g.get("title", ""))):
            return g.get("id")
    return None


def _investigate(gid, ev):
    causes = ev.get("fail_open_recent_causes")
    if isinstance(causes, dict) and causes.get("fault"):
        return "Investigate", "HIGH", f"Investigate: gate {gid} raised errors in its fail_open firings"
    if isinstance(causes, dict) and causes.get("unattributed"):
        return "Investigate", "MEDIUM", f"Investigate: gate {gid} fail_open firings record no cause"
    if "fn_cost" in ev and not ev.get("meaningful_firings"):
        return "Idea", "MEDIUM", f"Idea: is gate {gid} scoped right for a rare event?"
    return "Investigate", "MEDIUM", f"Investigate: gate-retirement-eval flags {gid}"


def goal_for(rec, fn_desc):
    gid, kind = rec["gate_id"], rec["recommendation"]
    ev = rec.get("evidence") or {}
    counts = (f"firings {ev.get('total_firings')}: pass {ev.get('pass')}, block {ev.get('block')}, "
              f"override {ev.get('override')}, noop {ev.get('noop')}, fail_open {ev.get('fail_open')}")
    desc = [rec.get("reason", ""), counts]
    if kind == "retire":
        typ, pri, title = "Investigate", "MEDIUM", f"Investigate: gate-retirement-eval recommends retiring {gid}"
        desc.append("Review downstream consumers before removing anything; do not auto-delete.")
    elif kind == "tighten":
        typ, pri, title = "Idea", "MEDIUM", f"Idea: tighten gate {gid} trigger patterns"
    elif kind == "widen":
        typ, pri, title = "Idea", "MEDIUM", f"Idea: widen gate {gid} trigger patterns"
        if fn_desc:
            desc.append(f"What may be escaping (gates.yaml fn_description): {fn_desc}")
    elif kind == "inert_candidate":
        prior = ev.get("inert_prior_recommendation", "?")
        typ, pri = "Investigate", "MEDIUM"
        title = f"Investigate: gate {gid} appears inert — stale {prior} recommendation"
        desc.append(f"last firing {ev.get('last_firing_ts')}; implementation modified "
                    f"{ev.get('gate_impl_modified_ts')}. Verify it is inert, then route it to "
                    f"retirement or telemetry re-enable; do not file the prior {prior} goal.")
    else:
        typ, pri, title = _investigate(gid, ev)
        causes = ev.get("fail_open_recent_causes")
        if isinstance(causes, dict):
            desc.append(f"recent fail_open causes: {json.dumps(causes, ensure_ascii=False)}")
    return {"type": typ, "priority": pri, "title": title, "description": " ".join(d for d in desc if d)}


def build_plan(evaluation, goals, fn_descs):
    plan = []
    for rec in evaluation["recommendations"]:
        if not isinstance(rec, dict) or rec.get("recommendation") not in ACTIONABLE or not rec.get("gate_id"):
            continue
        entry = {"gate_id": rec["gate_id"], "recommendation": rec["recommendation"]}
        have = existing_goal(rec["gate_id"], goals)
        if have:
            entry.update(action="skip", existing_goal=have)
        else:
            entry.update(action="file", **goal_for(rec, fn_descs.get(rec["gate_id"])))
        plan.append(entry)
    return plan


def journal_events(evaluation, today):
    events = []
    for rec in evaluation["recommendations"]:
        if not isinstance(rec, dict) or rec.get("recommendation") not in ACTIONABLE:
            continue
        reason = " ".join(str(rec.get("reason") or "").split())
        details = f"{rec.get('gate_id')}: {rec.get('recommendation')}"
        if reason:
            details += f" ({reason})"
        events.append({"date": today, "event": JOURNAL_EVENT, "details": details,
                       "evaluated_at": evaluation.get("evaluated_at")})
    return events


def append_journal(events):
    done = 0
    for evt in events:
        _run_wrapper("evolution-log-append.sh", stdin=json.dumps(evt, ensure_ascii=False))
        done += 1
    return done


def render(evaluation, plan, journaled, note):
    counts = {}
    for rec in evaluation["recommendations"]:
        if isinstance(rec, dict):
            counts[rec.get("recommendation")] = counts.get(rec.get("recommendation"), 0) + 1
    lines = [f"gates evaluated: {evaluation.get('gates_evaluated', len(evaluation['recommendations']))}  "
             + "  ".join(f"{k}: {v}" for k, v in sorted(counts.items(), key=lambda kv: str(kv[0])))]
    if journaled is not None:
        lines.append(f"journal: logged {journaled} {JOURNAL_EVENT} event(s)")
    if note:
        lines.append(note)
    if not plan:
        lines.append("Nothing to file.")
    for e in plan:
        if e["action"] == "skip":
            lines.append(f"SKIP {e['gate_id']} ({e['recommendation']}): open goal {e['existing_goal']} covers it")
        else:
            lines.append(f"FILE {e['gate_id']} ({e['recommendation']}): {e['type']} {e['priority']}")
            lines.append(f"  title: {e['title']}")
            lines.append(f"  description: {e['description']}")
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Build the gate-retirement filing plan.")
    ap.add_argument("--eval-json", help="gate-retirement-eval JSON (default: run the evaluator)")
    ap.add_argument("--aspirations-json", help="aspirations JSON for dedup (default: live world + agent)")
    ap.add_argument("--journal", action="store_true",
                    help=f"log each actionable record as a {JOURNAL_EVENT} event (evolution-log-append.sh)")
    ap.add_argument("--json", action="store_true", help="print JSON")
    args = ap.parse_args(argv)
    try:
        evaluation = load_eval(args.eval_json)
        goals, note = load_open_goals(args.aspirations_json)
    except ReadError as exc:
        print(f"[gate-retirement-plan] cannot read: {exc}", file=sys.stderr)
        return 2
    plan = build_plan(evaluation, goals, load_fn_descriptions())
    journaled = None
    if args.journal:
        events = journal_events(evaluation, datetime.date.today().isoformat())
        try:
            journaled = append_journal(events)
        except ReadError as exc:
            print(f"[gate-retirement-plan] evolution-log append failed: {exc}", file=sys.stderr)
            return 2
    if args.json:
        print(json.dumps({"plan": plan, "journaled": journaled, "note": note}, indent=2, ensure_ascii=False))
    else:
        print(render(evaluation, plan, journaled, note))
    return 0


if __name__ == "__main__":
    sys.exit(main())
