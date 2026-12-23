#!/usr/bin/env python3
"""curriculum-cadence.py — render the precheck curriculum-cadence line.

aspirations-precheck Phase 0.5e dispatches the `curriculum` cadence to
`curriculum-cadence.sh`, which runs `curriculum-evaluate.sh`, stamps the
`last_curriculum_eval` working-memory slot, and pipes the evaluate JSON here.
This script prints exactly one `▸ CURRICULUM:` line. When every gate passes and
a next stage exists, that line contains `routing to /curriculum-gates`, and the
skill then invokes /curriculum-gates (guard-33: promotion routes ONLY through
that skill; nothing here promotes).

Before this script the model branched on the response shape itself, in skill
pseudocode. evaluate has FOUR response shapes and only `gates` is in every
non-error one (g-115-3607):

  unconfigured  -> configured:false, all_passed, gates
  stage-missing -> error (no `configured` key at all)
  terminal      -> configured, current_stage, all_passed:true,
                   terminal_stage:true, gates:[]
                   (omits stage_name, gates_total, gates_passed_count, next_stage)
  full          -> + stage_name, gates_total, gates_passed_count, next_stage

So the counts are derived from `gates`, never from the branch-local scalars,
and the terminal shape gets its own line: all_passed:true with zero gates is
the correct end state, not a pending promotion.

Input that is not a JSON object prints a line saying so, writes the reason to
stderr, and exits 0: the cadence never blocks the loop.

Usage: bash core/scripts/curriculum-evaluate.sh | python3 curriculum-cadence.py
       python3 curriculum-cadence.py --selftest
"""
import json
import sys

ROUTE = "routing to /curriculum-gates"


def render(d):
    """Return the one `▸ CURRICULUM:` line for an evaluate response dict."""
    if d.get("error"):
        return (f"▸ CURRICULUM: evaluate returned an error ({d['error']}) "
                "— snapshot NOT refreshed")
    if d.get("configured") is False:
        return "▸ CURRICULUM: no curriculum configured for this agent — nothing to evaluate"
    stage = d.get("current_stage")
    if d.get("terminal_stage") is True:
        return (f"▸ CURRICULUM: {stage} is the TERMINAL stage (no graduation gates) "
                "— all_passed=true is the correct end state, nothing to promote; "
                "snapshot refreshed")
    gates = d.get("gates") or []
    total = len(gates)
    passed = sum(1 for g in gates if isinstance(g, dict) and g.get("passed") is True)
    name = d.get("stage_name") or stage
    nxt = d.get("next_stage")
    if d.get("all_passed") is True and nxt:
        return (f"▸ CURRICULUM: all gates pass at {name} — {ROUTE} for promotion "
                f"to {nxt} (guard-33, register+defer)")
    if d.get("all_passed") is True:
        return (f"▸ CURRICULUM: all {total} gates pass at {name} but no next stage "
                "is listed — nothing to promote; snapshot refreshed")
    return (f"▸ CURRICULUM: re-evaluated {name} — {passed}/{total} gates pass "
            "(not yet promotable); snapshot refreshed")


def main(stdin_text):
    try:
        d = json.loads(stdin_text)
    except ValueError as e:
        d, why = None, f"not JSON ({e})"
    else:
        why = "not a JSON object"
    if not isinstance(d, dict):
        print("▸ CURRICULUM: evaluate output was unreadable — snapshot state unknown")
        print(f"curriculum-cadence: {why}", file=sys.stderr)
        return 0
    print(render(d))
    return 0


def _selftest():
    full = {"configured": True, "current_stage": "cur-01", "stage_name": "First",
            "all_passed": False, "next_stage": "cur-02",
            "gates": [{"passed": True}, {"passed": True}, {"passed": False}]}
    assert "2/3 gates pass" in render(full)
    assert ROUTE not in render(full)
    full2 = dict(full, all_passed=True, gates=[{"passed": True}])
    assert ROUTE in render(full2) and "cur-02" in render(full2)
    term = {"configured": True, "current_stage": "cur-03", "all_passed": True,
            "terminal_stage": True, "gates": []}
    assert "TERMINAL" in render(term) and "None" not in render(term)
    assert "NOT refreshed" in render({"error": "Stage 'x' not found"})
    assert "no curriculum" in render({"configured": False, "all_passed": False, "gates": []})
    last = dict(full2, next_stage=None)
    assert ROUTE not in render(last) and "no next stage" in render(last)
    print("curriculum-cadence selftest: ok")
    return 0


if __name__ == "__main__":
    if "--selftest" in sys.argv[1:]:
        sys.exit(_selftest())
    sys.exit(main(sys.stdin.read()))
