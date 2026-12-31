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

--gather DIR [--outcome-summary TEXT] [--fill]: read those values from the index.json that
`completion-report.sh gather` wrote in DIR (its `dir`), instead of stdin. Each step's `out`, or
its `out_file`, gives: goals_completed_count = len(step 1's goals_completed);
debt_closure_events / debt_closure_node_keys = step 1's debt_closures events / node_keys;
confirmed / corrected = step 4's counts.by_outcome CONFIRMED / CORRECTED; routine_ratio = step
11's; outcome_delta_available = step 12_outcome_metrics out == "exists"; any_substantive_move
and divergence = step 12_outcome_delta's (needed only when available); substantive_data = step
13's map. outcome_summary is never derived: it is the model's sentence, given by
--outcome-summary, and needed only when the "Outcomes moved" line prints. A value it cannot read
(its step failed or was skipped, its output is missing or does not parse, its field is absent)
is never taken as 0 or empty: stderr names each one with why, nothing is printed, exit 3. Re-run
with --fill and those values as a JSON object on stdin, copied from Phase 2 by hand; --fill
supplies only values the gather did not give. Exit 2 also when DIR/index.json is missing or
unreadable, or the --fill input is not a JSON object.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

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


def _path(p, root):
    p = Path(p)
    return p if p.is_absolute() else Path(root) / p


def _step_out(steps, key, root):
    """(output, None) for a step that read cleanly, else (None, why)."""
    s = steps.get(key)
    if not isinstance(s, dict):
        return None, "step %s is not in the index" % key
    if s.get("status") != "ok":
        why = s.get("reason") or s.get("parse_error") or "rc %s" % s.get("rc")
        return None, "step %s is %s (%s)" % (key, s.get("status"), why)
    if "out" in s:
        out = s["out"]
    elif s.get("out_file"):
        try:
            out = _path(s["out_file"], root).read_text(encoding="utf-8")
        except OSError as e:
            return None, "step %s's out_file is unreadable: %s" % (key, e)
    else:
        return None, "step %s kept no output" % key
    if isinstance(out, str):
        try:
            out = json.loads(out)
        except ValueError:
            return None, "step %s's output is not JSON" % key
    return out, None


def gather_values(index, root, outcome_summary=None):
    """(values, unread): what the gather's index gives, and {key: why} for each value it does not."""
    steps = index.get("steps") if isinstance(index.get("steps"), dict) else {}
    v, unread = {}, {}

    def miss(keys, why):
        for k in keys:
            unread[k] = why

    p1, err = _step_out(steps, "1_completions", root)
    goals = p1.get("goals_completed") if isinstance(p1, dict) else None
    debt = p1.get("debt_closures") if isinstance(p1, dict) else None
    if isinstance(goals, list):
        v["goals_completed_count"] = len(goals)
    else:
        miss(["goals_completed_count"], err or "step 1's packet has no goals_completed list")
    if isinstance(debt, dict) and isinstance(debt.get("events"), int) and isinstance(debt.get("node_keys"), list):
        v["debt_closure_events"], v["debt_closure_node_keys"] = debt["events"], debt["node_keys"]
    else:
        miss(["debt_closure_events", "debt_closure_node_keys"], err or "step 1's packet has no debt_closures")
    p4, err = _step_out(steps, "4_hypotheses", root)
    by = (p4.get("counts") or {}).get("by_outcome") if isinstance(p4, dict) and isinstance(p4.get("counts"), dict) \
        else None
    if isinstance(by, dict):
        v["confirmed"], v["corrected"] = by.get("CONFIRMED", 0), by.get("CORRECTED", 0)
    else:
        miss(["confirmed", "corrected"], err or "step 4 has no counts.by_outcome")
    h, err = _step_out(steps, "11_health", root)
    if isinstance(h, dict) and "routine_ratio" in h:
        v["routine_ratio"] = h["routine_ratio"]
    else:
        miss(["routine_ratio"], err or "step 11 has no routine_ratio")
    om = steps.get("12_outcome_metrics")
    if isinstance(om, dict) and om.get("status") == "ok" and om.get("out") in ("exists", "absent"):
        v["outcome_delta_available"] = om["out"] == "exists"
    else:
        miss(["outcome_delta_available"], "step 12_outcome_metrics did not say exists or absent")
    if v.get("outcome_delta_available"):
        d, err = _step_out(steps, "12_outcome_delta", root)
        # Only a bool (divergence: or "UNMEASURABLE") counts as read: the delta returns divergence null when it
        # ran without step 1's goal count, and null must not pass as "not flat".
        for k, ok in (("any_substantive_move", (True, False)), ("divergence", (True, False, "UNMEASURABLE"))):
            if isinstance(d, dict) and any(d.get(k) is x if isinstance(x, bool) else d.get(k) == x for x in ok):
                v[k] = d[k]
            elif isinstance(d, dict) and k in d:
                miss([k], "step 12_outcome_delta gives %s = %s" % (k, json.dumps(d[k])))
            else:
                miss([k], err or "step 12_outcome_delta has no %s" % k)
    s13, err = _step_out(steps, "13_recurring_hits", root)
    if isinstance(s13, dict):
        v["substantive_data"] = s13
    else:
        miss(["substantive_data"], err or "step 13's output is not a {goal_id: ...} map")
    if outcome_summary:
        v["outcome_summary"] = outcome_summary
    return v, unread


def main(argv=None, stdin=None, root=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--gather", metavar="DIR")
    ap.add_argument("--outcome-summary", default="")
    ap.add_argument("--fill", action="store_true")
    a = ap.parse_args(argv)
    if (a.outcome_summary or a.fill) and not a.gather:
        ap.error("--outcome-summary and --fill go with --gather")
    if a.gather:
        if root is None:
            sys.path.insert(0, str(Path(__file__).resolve().parent))
            from _paths import PROJECT_ROOT as root
        try:
            index = json.loads(_path(a.gather, root).joinpath("index.json").read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            print("ERROR: no readable index.json in %s: %s" % (a.gather, e), file=sys.stderr)
            return 2
        if not isinstance(index, dict):
            print("ERROR: %s/index.json is not a JSON object" % a.gather, file=sys.stderr)
            return 2
        v, unread = gather_values(index, root, a.outcome_summary)
        if a.fill:
            try:
                extra = json.loads((stdin if stdin is not None else sys.stdin.read()) or "{}")
            except ValueError as e:
                print("ERROR: --fill input is not JSON: %s" % e, file=sys.stderr)
                return 2
            if not isinstance(extra, dict):
                print("ERROR: --fill input must be a JSON object", file=sys.stderr)
                return 2
            for k, val in extra.items():
                if k in v:
                    print("contribution: %s was read from the gather; the --fill value is not used" % k,
                          file=sys.stderr)
                else:
                    v[k] = val
                    unread.pop(k, None)
        if v.get("outcome_delta_available") and v.get("any_substantive_move") and "outcome_summary" not in v:
            unread["outcome_summary"] = "it is your sentence: pass --outcome-summary"
        if unread:
            for k, why in unread.items():
                print("contribution: %s not read: %s" % (k, why), file=sys.stderr)
            print("contribution: nothing printed. Copy those values from Phase 2 by hand and re-run with "
                  "--fill and them as a JSON object on stdin.", file=sys.stderr)
            return 3
    else:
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
    # The section prints an arrow (UPKEEP), which a Windows pipe's default cp1252 cannot encode when the wrapper's
    # PYTHONIOENCODING (_platform.sh) is not set: UTF-8, as the other core scripts set it. Here, not at import,
    # so the tests' captured stdout is left alone.
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    # stdin too (the section's JSON, or --fill's): a Windows pipe reads a dash in it as cp1252 and prints it garbled.
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
