#!/usr/bin/env python3
"""completion-contribution.py: render agent-completion-report's "Contribution" section.

The report's Recognition section (FW-5 / reward layer) followed fixed rules over numbers
Phase 2 already gathered, and the model applied them by hand on every /stop:
  - goals delivered, with ~routine_count = round(routine_ratio x goals) when routine_ratio
    is a number (else the clause is omitted);
  - up to 5 recurring goals completed this window with substantive_data runs > 0, ordered
    by runs desc, each "lifetime H catch(es) / R runs[, last catch YYYY-MM-DD]" and one of
    two fixed sentences: hits > 0 is evidence the cadence is load-bearing; hits == 0 over
    runs > 0 is a clean lifetime, the guard working (g-115-4086: that row is printed, not
    dropped). A goal with runs == 0 is never shown: no "0/0" tally (communication-clarity
    rule 6);
  - hypotheses confirmed + corrected (a correction counts equal to a confirmation);
  - debt retired, when debt_closure_events > 0;
  - outcomes moved, only on any_substantive_move (a source that merely emptied or
    refilled is not "reached the product"); outcomes flat when divergence is true;
  - the whole section omitted when nothing produced a line.

Stdin (JSON, the Phase 2 values):
  {"goals_completed_count": N, "routine_ratio": 0.4 | "N/A" | null,
   "confirmed": N, "corrected": N, "debt_closure_events": N,
   "debt_closure_node_keys": [...], "outcome_delta_available": bool,
   "any_substantive_move": bool, "divergence": bool | "UNMEASURABLE",
   "outcome_summary": "<one line from the substantive source deltas>",
   "substantive_data": {"g-...": {"hits": H, "runs": R, "last": "ISO" | null}}}
Prints the section text (nothing at all when it is omitted). --json prints
{"omitted", "text", "upkeep_rows"}. Exit 0; exit 2 on unreadable stdin.
"""
from __future__ import annotations

import argparse
import json
import sys

HEADER = "## Contribution — what your upkeep protected"
UPKEEP = ("    → Upkeep is the connective tissue the whole team relies on. A sweep that returns\n"
          "      0 today is the reason a regression didn't ship. Held cadence and clean sweeps\n"
          "      are wins, not overhead (learning-philosophy.md \"Recognition\").")
HIT = "a non-zero lifetime catch count is evidence the cadence is load-bearing, not busywork."
CLEAN = ("a clean lifetime across {runs} runs -- the sweep has held its cadence and found nothing "
         "to report, which is the guard working, not the guard idling.")


def _int(v):
    try:
        return int(v or 0)
    except (TypeError, ValueError):
        return 0


def upkeep_rows(substantive_data, limit=5):
    rows = []
    for gid, d in (substantive_data or {}).items():
        if not isinstance(d, dict):
            continue
        runs, hits = _int(d.get("runs")), _int(d.get("hits"))
        if runs > 0:
            rows.append((gid, hits, runs, d.get("last")))
    rows.sort(key=lambda r: (-r[2], r[0]))
    return rows[:limit]


def render(v):
    lines = []
    goals = _int(v.get("goals_completed_count"))
    ratio = v.get("routine_ratio")
    rows = upkeep_rows(v.get("substantive_data"))
    if goals > 0:
        clause = ""
        if isinstance(ratio, (int, float)) and not isinstance(ratio, bool):
            clause = ", of which ~%d were upkeep (sweeps, cadence, reconciliation)" % round(ratio * goals)
        lines.append("  Goals delivered: %d this window%s." % (goals, clause))
        lines.append(UPKEEP)
        for gid, hits, runs, last in rows:
            tail = ", last catch %s" % str(last)[:10] if last else ""
            sentence = HIT if hits > 0 else CLEAN.format(runs=runs)
            lines.append("      - %s: lifetime %d catch(es) / %d runs%s -- %s" % (gid, hits, runs, tail, sentence))
    confirmed, corrected = _int(v.get("confirmed")), _int(v.get("corrected"))
    if confirmed or corrected:
        lines.append("  Learning banked: %d hypotheses confirmed + %d corrected." % (confirmed, corrected))
        lines.append("    → A corrected prediction is a belief fixed before it cost the team — count it\n"
                     "      equal to a confirmation, not as a miss.")
    debt = _int(v.get("debt_closure_events"))
    if debt > 0:
        nodes = len(v.get("debt_closure_node_keys") or [])
        lines.append("  Debt retired: %d knowledge-debt item(s) closed across\n   %d node(s) — every future "
                     "retrieval is cleaner for it." % (debt, nodes))
    if v.get("outcome_delta_available") and v.get("any_substantive_move"):
        lines.append("  Outcomes moved: %s — the\n   work reached the product."
                     % (v.get("outcome_summary") or "substantive source movement"))
    elif v.get("outcome_delta_available") and v.get("divergence") is True:
        lines.append("  Outcomes flat this window — and that is stated honestly in Outcome Delta above.\n"
                     "   The counterweight: maintenance that prevents decay is value even when the needle\n"
                     "   doesn't move. The foundation held because of this window's upkeep.")
    if not lines:
        return "", rows
    return "\n".join([HEADER] + lines + ["  These wins are real. Carry them into the next session."]), rows


def main(argv=None, stdin=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    raw = stdin if stdin is not None else sys.stdin.read()
    try:
        v = json.loads(raw or "")
    except ValueError as e:
        print("ERROR: stdin is not JSON: %s" % e, file=sys.stderr)
        return 2
    if not isinstance(v, dict):
        print("ERROR: stdin must be a JSON object", file=sys.stderr)
        return 2
    text, rows = render(v)
    if a.json:
        print(json.dumps({"omitted": not text, "text": text,
                          "upkeep_rows": [{"goal_id": g, "hits": h, "runs": r, "last": l} for g, h, r, l in rows]}))
    elif text:
        print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
