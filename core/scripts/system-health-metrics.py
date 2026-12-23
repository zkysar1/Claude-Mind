#!/usr/bin/env python3
"""System health metrics for the completion report (agent-completion-report
Step 11, sub-steps 11a to 11f) and the report's System Health verdict.

The SKILL used to have the model gather six readings by hand and do the
arithmetic itself: count the decompose candidates, pull one counter out of
loop_state, slice the last five roi_history entries, divide two counters,
count, filter, age and sort the knowledge-debt list, and classify every active
hypothesis by its horizon window. Then it applied the template's four-way
ATTENTION test. None of that needs judgment, so this script does it and the
report renders the fields.

Two readings now come from the code the loop already trusts instead of a
second hand-written copy:
  - routine_ratio uses productivity_gate_ratios.productivity_ratios, the
    per-close ratio the productivity stop gate uses (g-115-11414): routine
    closes over goals_completed_this_session, clamped to [0, 1], falling back
    to the distinct count for a legacy loop_state.
  - The pipeline flow comes from precheck-eval's hypothesis-health
    classifier, which honours a future resolves_no_earlier_than floor and
    treats session and micro horizons as resolvable (g-115-5301). The old
    hand rule ("formed_date + horizon window > now") ignored both, so the
    report's flowing count could disagree with the loop's own flow check.
    flowing here is the classifier's resolvable_active; time_gated is its
    time_gated_active.

Knowledge debt counts only entries without resolved: true. A paid debt stays
in the slot until wm-prune retires it (working-memory.md, "Paying a debt"), and
the report heading reads "Outstanding".

Prints one JSON object:
  decompose_candidate_count  int, or null when the tree read failed
  encoding_drift             int, or "N/A (between sessions)"
  reflection_roi             list of the last 5 roi_history entries, or
                             "not initialized"
  routine_ratio              float in [0, 1], or "N/A"
  knowledge_debt_count, knowledge_debt_high, knowledge_debt_oldest_age_days,
  knowledge_debt_entries     up to 5, sessions_deferred desc then age desc,
                             each {node_key, priority, source_goal, age_days,
                             sessions_deferred}
  pipeline_flowing, pipeline_time_gated   ints, or null when the read failed
  concerns                   the template's ATTENTION reasons, in order
  overall                    "HEALTHY" or "ATTENTION NEEDED"
  errors                     one line per reading that could not be taken
Always exits 0: a reading that fails is null (or its N/A text) and listed in
errors, and the rest are still reported.
"""

import json
import subprocess
import sys
from datetime import date, datetime
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from productivity_gate_ratios import productivity_ratios  # noqa: E402

BETWEEN_SESSIONS = "N/A (between sessions)"
DECOMPOSE_LIMIT = 50       # template: decompose_candidate_count > 50
DRIFT_LIMIT = 3            # template: encoding_drift >= 3
ROUTINE_LIMIT = 0.70       # template: routine_ratio > 0.70
ROI_KEEP = 5


def _bash(script, *args):
    from _runtime_bash import bash_cmd
    return bash_cmd(script, *args)


def default_run(cmd, stdin=None):
    proc = subprocess.run(cmd, input=stdin, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=120,
                          cwd=str(SCRIPT_DIR.parents[1]))
    return proc.returncode, proc.stdout, proc.stderr


def _tail(rc, so, se):
    return (se or so).strip()[-200:] or "rc %d" % rc


def _int(v, default=0):
    """Counters ship as an int, a numeric string, or (goals_completed) a list."""
    if isinstance(v, bool):
        return default
    if isinstance(v, list):
        return len(v)
    if isinstance(v, (int, float)):
        return int(v)
    try:
        return int(str(v).strip())
    except (TypeError, ValueError):
        return default


def _read_json(run, cmd, label, errors):
    rc, so, se = run(cmd)
    if rc != 0:
        errors.append("%s: %s" % (label, _tail(rc, so, se)))
        return None
    try:
        return json.loads(so) if so.strip() else None
    except json.JSONDecodeError as e:
        errors.append("%s: unparseable output (%s)" % (label, e))
        return None


def _parse_day(v):
    if not v:
        return None
    s = str(v).strip()
    try:
        return datetime.fromisoformat(s[:19]).date() if len(s) > 10 else date.fromisoformat(s[:10])
    except ValueError:
        return None


def _hypothesis_flow():
    """precheck-eval's hypothesis-health result (the loop's own classifier).
    Imported, not run, so main()'s compact-snapshot refresh never fires; the
    hypothesis-health classifier reads the pipeline, not the snapshot."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("_precheck_eval", SCRIPT_DIR / "precheck-eval.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.cmd_hypothesis_health(None, mod._load_config(), None)


def knowledge_debt_summary(items, today):
    open_items = [i for i in (items or []) if isinstance(i, dict) and not i.get("resolved")]
    rows = []
    for i in open_items:
        created = _parse_day(i.get("created") or i.get("_item_ts"))
        age = max((today - created).days, 0) if created else 0
        rows.append({
            "node_key": i.get("node_key"),
            "priority": i.get("priority"),
            "source_goal": i.get("source_goal"),
            "age_days": age,
            "sessions_deferred": _int(i.get("sessions_deferred")),
        })
    rows.sort(key=lambda r: (r["sessions_deferred"], r["age_days"]), reverse=True)
    return {
        "knowledge_debt_count": len(rows),
        "knowledge_debt_high": sum(1 for r in rows if str(r["priority"]).upper() == "HIGH"),
        "knowledge_debt_oldest_age_days": max((r["age_days"] for r in rows), default=0),
        "knowledge_debt_entries": rows[:5],
    }


def verdict(m):
    concerns = []
    dc = m.get("decompose_candidate_count")
    if isinstance(dc, int) and dc > DECOMPOSE_LIMIT:
        concerns.append("%d decompose candidates (over %d)" % (dc, DECOMPOSE_LIMIT))
    drift = m.get("encoding_drift")
    if isinstance(drift, int) and drift >= DRIFT_LIMIT:
        concerns.append("encoding drift: %d goals since last tree update" % drift)
    rr = m.get("routine_ratio")
    if isinstance(rr, float) and rr > ROUTINE_LIMIT:
        concerns.append("routine ratio %.0f%% (over %.0f%%)" % (rr * 100, ROUTINE_LIMIT * 100))
    if m.get("knowledge_debt_high", 0) > 0:
        concerns.append("%d HIGH-priority knowledge debt item(s)" % m["knowledge_debt_high"])
    return concerns, ("ATTENTION NEEDED" if concerns else "HEALTHY")


def collect(run=default_run, flow=_hypothesis_flow, today=None):
    today = today or date.today()
    errors = []
    out = {}

    # 11a. Decompose candidates (tree.py directly, as tree-read.sh does for this flag).
    cands = _read_json(run, [sys.executable, str(SCRIPT_DIR / "tree.py"), "read", "--decompose-candidates"],
                       "decompose candidates", errors)
    out["decompose_candidate_count"] = len(cands) if isinstance(cands, list) else None
    if cands is not None and not isinstance(cands, list):
        errors.append("decompose candidates: expected a JSON array")

    # 11b + 11d. loop_state (absent between sessions).
    rc, so, se = run(_bash("core/scripts/wm-read.sh", "loop_state", "--json"))
    loop_state = None
    if rc != 0:
        errors.append("loop_state: %s" % _tail(rc, so, se))
    elif so.strip():
        try:
            loop_state = json.loads(so)
        except json.JSONDecodeError as e:
            errors.append("loop_state: unparseable output (%s)" % e)
    if not isinstance(loop_state, dict):
        out["encoding_drift"] = BETWEEN_SESSIONS
        out["routine_ratio"] = "N/A"
    else:
        signals = loop_state.get("signals") or {}
        drift = signals.get("goals_since_last_tree_update")
        out["encoding_drift"] = _int(drift) if drift is not None else BETWEEN_SESSIONS
        r = productivity_ratios(
            routine_count_total=_int(signals.get("routine_count_total")),
            weighted_artifacts=0,
            productive_goals=_int(loop_state.get("productive_goals")),
            goals_completed=_int(loop_state.get("goals_completed")),
            goals_completed_this_session=_int(loop_state.get("goals_completed_this_session")),
        )
        out["routine_ratio"] = round(r["routine_ratio"], 4) if r["closes"] > 0 else "N/A"

    # 11c. Reflection ROI.
    strat = _read_json(run, _bash("core/scripts/meta-read.sh", "reflection-strategy.yaml", "--json"),
                       "reflection-strategy.yaml", errors)
    hist = strat.get("roi_history") if isinstance(strat, dict) else None
    out["reflection_roi"] = hist[-ROI_KEEP:] if isinstance(hist, list) and hist else "not initialized"

    # 11e. Knowledge debt.
    rc, so, se = run(_bash("core/scripts/wm-read.sh", "knowledge_debt", "--json"))
    items = []
    if rc != 0:
        errors.append("knowledge_debt: %s" % _tail(rc, so, se))
    elif so.strip():
        try:
            items = json.loads(so)
        except json.JSONDecodeError as e:
            errors.append("knowledge_debt: unparseable output (%s)" % e)
    out.update(knowledge_debt_summary(items if isinstance(items, list) else [], today))

    # 11f. Hypothesis pipeline flow.
    try:
        f = flow()
        out["pipeline_flowing"] = _int(f["resolvable_active"])
        out["pipeline_time_gated"] = _int(f["time_gated_active"])
    except Exception as e:  # noqa: BLE001 — fail-open, reported
        out["pipeline_flowing"] = out["pipeline_time_gated"] = None
        errors.append("pipeline flow: %s" % str(e)[:200])

    out["concerns"], out["overall"] = verdict(out)
    out["errors"] = errors
    return out


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    try:
        result = collect()
    except Exception as e:  # noqa: BLE001 — the report must still render
        result = {"overall": "ATTENTION NEEDED", "concerns": ["health metrics could not be read"],
                  "errors": ["system-health-metrics: %s" % e]}
    print(json.dumps(result, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
