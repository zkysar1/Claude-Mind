#!/usr/bin/env python3
"""Pre-pass for /fresh-eyes-tree --cadence: decide `no_change` from counts alone.

The full review loads the series memory, five instruments and a synthesis step
every 200 world goals. When none of the instruments has anything to say, the
model's only output is "no change". This script checks that case first, from the
same instruments the review reads, and prints one verdict line:

    PREPASS: no_change  -- every check below is quiet; skip the briefing
    PREPASS: review     -- at least one check fired or could not be read

`no_change` needs ALL of:
  1. l1-skew-check: `any_flagged` is false.
  2. l1-emergence-detector: no S4 candidate, no S6 leak, and S7 either
     `balanced` or `imbalanced` with only `stable-reference` findings
     (the healthy signal; `hot` and `stagnating` go to review, and so do
     `no_data`, `no_tree` and `data_sparse`, where the instrument is blind).
  3. tree_growth_log: no L1_* row dated on or after the last team fire.
  4. Lost-window join (Phase 2.0b): the team stamp's world count minus the
     newest assessment heading's world count is below the cadence.
  5. The assessments child is under 70% of the Read cap (the cap step's
     trigger), so no archive is due this pass.

Anything unreadable is a `review`, never a `no_change`: a blind check must not
render as a quiet one (guard-1974). With --json the script prints the inputs,
the reasons and, on `no_change`, the assessment entry to append.

Exit 0 on both verdicts; read the PREPASS line, not the exit code.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))
from _runtime_bash import bash_cmd  # noqa: E402  (guard-580: never a bare "bash" argv[0])

SLOT = "last_fresh_eyes_tree_review"
ASSESSMENTS_KEY = "l1-taxonomy-health-assessments"
CAP_TOKENS = 25000
CAP_TRIGGER = 0.70
HEADING_RE = re.compile(
    r"^###\s+(\d{4}-\d{2}-\d{2})\s+\S+\s+world-count\s+(\d+)", re.MULTILINE)


def decide(inp: dict) -> dict:
    """Pure decision over gathered inputs. Missing input -> review."""
    reasons = []
    skew = inp.get("skew")
    if not isinstance(skew, dict):
        reasons.append("skew check unreadable")
    elif skew.get("any_flagged") is not False:
        reasons.append("L1 skew flagged")

    em = inp.get("emergence")
    if not isinstance(em, dict):
        reasons.append("emergence detector unreadable")
        s7_status = None
    else:
        if em.get("s4_new_l1_candidates") != []:
            reasons.append("S4 new-L1 candidate")
        if em.get("s6_cross_domain_leaks") != []:
            reasons.append("S6 cross-domain leak")
        s7 = em.get("s7_reparent_signals")
        s7_status = s7.get("status") if isinstance(s7, dict) else None
        if s7_status == "imbalanced":
            sigs = {f.get("signal") for f in s7.get("findings") or []}
            if sigs - {"stable-reference"}:
                reasons.append("S7 " + ",".join(sorted(s for s in sigs if s)))
        elif s7_status != "balanced":
            reasons.append("S7 status " + str(s7_status))

    stamp = inp.get("stamp")
    stamp_date = None
    stamp_count = None
    if not isinstance(stamp, dict):
        reasons.append("no team stamp")
    else:
        stamp_date = str(stamp.get("timestamp") or "")[:10] or None
        stamp_count = stamp.get("world_goals_count_at_last_fire")
        if stamp_date is None or not isinstance(stamp_count, int):
            reasons.append("team stamp incomplete")

    log = inp.get("growth_log")
    if not isinstance(log, list):
        reasons.append("growth log unreadable")
    elif stamp_date:
        new_l1 = [r for r in log if isinstance(r, dict)
                  and str(r.get("op", "")).startswith("L1_")
                  and str(r.get("date", "")) >= stamp_date]
        if new_l1:
            reasons.append("L1 op since last fire")

    entry_count = inp.get("entry_count")
    cadence = inp.get("cadence")
    if not isinstance(entry_count, int):
        reasons.append("no world-count assessment heading")
    elif isinstance(stamp_count, int) and isinstance(cadence, int):
        if stamp_count - entry_count >= cadence:
            reasons.append("lost window: last fire left no entry")
    else:
        reasons.append("cadence unreadable")

    pct = inp.get("cap_pct")
    if not isinstance(pct, (int, float)):
        reasons.append("assessments size unreadable")
    elif pct >= CAP_TRIGGER * 100:
        reasons.append("assessments over 70% of cap")

    out = {"verdict": "review" if reasons else "no_change", "reasons": reasons,
           "s7_status": s7_status, "stamp_date": stamp_date,
           "stamp_count": stamp_count, "entry_count": entry_count,
           "cap_pct": pct}
    if not reasons:
        out["entry"] = (
            "### {d} -- world-count {w}\n"
            "Pre-pass no_change ({a}): L1 skew unflagged; S4 0, S6 0, S7 {s7}; "
            "no L1 op since {sd}; series continuous (last entry {ec}, last fire "
            "{sc}); this child at {p:.1f}% of the Read cap. Briefing not assembled."
        ).format(d=inp.get("today"), w=inp.get("world_count"),
                 a=inp.get("agent") or "unknown", s7=s7_status, sd=stamp_date,
                 ec=entry_count, sc=stamp_count, p=pct)
    return out


def _run_json(cmd):
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    return json.loads(r.stdout) if r.returncode == 0 and r.stdout.strip() else None


def gather() -> dict:
    import os
    inp = {"today": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
           "agent": os.environ.get("MIND_AGENT") or os.environ.get("MIND_AGENT")}
    for key, cmd in (("skew", bash_cmd(SCRIPTS / "l1-skew-check.sh")),
                     ("emergence", bash_cmd(SCRIPTS / "l1-emergence-detector.sh"))):
        try:
            inp[key] = _run_json(cmd)
        except Exception:
            inp[key] = None
    try:
        spec = importlib.util.spec_from_file_location(
            "fecc", SCRIPTS / "fresh-eyes-cadence-check.py")
        fecc = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(fecc)
        inp["stamp"] = fecc.team_stamp_value(SLOT)
        inp["world_count"] = fecc.count_completed_goals(world_only=True)
        import yaml
        cfg = yaml.safe_load((SCRIPTS.parent / "config" / "aspirations.yaml")
                             .read_text(encoding="utf-8"))
        inp["cadence"] = int(cfg["fresh_eyes_tree"]["goal_cadence"])
    except Exception:
        inp.setdefault("stamp", None)
    try:
        from tree import safe_read_tree, resolve_node_path, CHARS_PER_TOKEN
        tree = safe_read_tree()
        inp["growth_log"] = tree.get("tree_growth_log") or []
        node = (tree.get("nodes") or {}).get(ASSESSMENTS_KEY) or {}
        text = resolve_node_path(node["file"]).read_text(encoding="utf-8")
        heads = HEADING_RE.findall(text)
        if heads:
            inp["entry_count"] = int(heads[-1][1])  # oldest-first: newest is last
        inp["cap_pct"] = 100.0 * (len(text) / CHARS_PER_TOKEN) / CAP_TOKENS
    except Exception:
        pass
    return inp


def selftest() -> int:
    quiet = {"skew": {"any_flagged": False},
             "emergence": {"s4_new_l1_candidates": [], "s6_cross_domain_leaks": [],
                           "s7_reparent_signals": {"status": "imbalanced", "findings": [
                               {"signal": "stable-reference"}]}},
             "stamp": {"timestamp": "2026-12-10T01:00:00",
                       "world_goals_count_at_last_fire": 9000},
             "growth_log": [{"op": "DECOMPOSE", "date": "2026-12-11"},
                            {"op": "L1_ADD", "date": "2026-04-04"}],
             "entry_count": 9000, "cadence": 200, "cap_pct": 40.0,
             "today": "2026-12-18", "world_count": 9210, "agent": "t"}
    r = decide(quiet)
    assert r["verdict"] == "no_change", r
    assert r["entry"].startswith("### 2026-12-18 -- world-count 9210"), r
    assert HEADING_RE.findall(r["entry"]) == [("2026-12-18", "9210")]
    assert "at 40.0% of the Read cap" in r["entry"], r
    r = decide(dict(quiet, cap_pct=69.88))  # just under the 70% trigger must not read as 70%
    assert r["verdict"] == "no_change" and "at 69.9% of the Read cap" in r["entry"], r
    cases = [
        ("skew", {"any_flagged": True}, "L1 skew flagged"),
        ("skew", None, "skew check unreadable"),
        ("emergence", dict(quiet["emergence"], s4_new_l1_candidates=[{}]), "S4 new-L1 candidate"),
        ("emergence", dict(quiet["emergence"], s7_reparent_signals={"status": "data_sparse"}), "S7 status data_sparse"),
        ("emergence", dict(quiet["emergence"], s7_reparent_signals={"status": "imbalanced", "findings": [{"signal": "hot"}]}), "S7 hot"),
        ("growth_log", [{"op": "L1_RENAME", "date": "2026-12-10"}], "L1 op since last fire"),
        ("entry_count", 8700, "lost window: last fire left no entry"),
        ("entry_count", None, "no world-count assessment heading"),
        ("cap_pct", 71.0, "assessments over 70% of cap"),
        ("stamp", None, "no team stamp"),
    ]
    for key, val, reason in cases:
        r = decide(dict(quiet, **{key: val}))
        assert r["verdict"] == "review" and reason in r["reasons"], (key, r)
        assert "entry" not in r
    print("fresh-eyes-tree-prepass selftest: OK ({} cases)".format(len(cases) + 1))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--json", action="store_true", help="print inputs and verdict as JSON")
    ap.add_argument("--selftest", action="store_true")
    args = ap.parse_args()
    if args.selftest:
        return selftest()
    inp = gather()
    out = decide(inp)
    if args.json:
        print(json.dumps({"inputs": {k: v for k, v in inp.items()
                                     if k not in ("growth_log", "emergence")},
                          **out}, indent=2, default=str))
    else:
        line = "PREPASS: " + out["verdict"]
        if out["reasons"]:
            line += " -- " + "; ".join(out["reasons"])
        print(line)
        if out.get("entry"):
            print(out["entry"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
