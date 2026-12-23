#!/usr/bin/env python3
"""negation-gates — run the three negative-conclusion gates on one claim, in one call.

/aspirations-verify Q2 has the model extract any negation claim from the result
and send it to the right gates: exhaustive-search-gate for knowledge claims
("doesn't exist"), verify-before-assuming-gate for infrastructure claims ("is
down"), and zero-count-gate for statistical claims ("0 records have"), which
needs a jsonl-field-probe run first. The skill had the model classify the claim,
remember to call the .py files with python (a `bash <gate>.py` exits 2 with empty
stdout and reads as no result), sequence the probe before the zero-count gate,
and read three JSON verdicts. Each gate already detects whether its own trigger
matched and is a no-op otherwise, so the classification is not needed: this
command runs all three and combines them.

  exhaustive-search-gate      always, with --tiers-used / --queries-count.
  verify-before-assuming-gate only for an infrastructure claim, as the skill
                              applies it: the claim is classified with the gate's
                              own _detect_trigger and is_infra_trigger_text, so a
                              knowledge claim never logs an infra-gate firing (its
                              trigger set is a superset of the knowledge gate's).
  zero-count-gate             with --probe-file and --probe-field, the probe runs
                              first and its field_present becomes --probe-result
                              found|missing; without them the gate runs unprobed
                              and, if it triggers, blocks asking for the probe.

--override GATE=JUSTIFICATION (GATE: knowledge, infra, zero-count) passes a known
false positive's justification to that one gate, which logs it.

Output: one VERDICT line (PASS | FAIL) and one line per gate: triggered or not,
whether it counts, and its reason when it blocks. Exit 0 PASS (no counted gate
blocks, including no trigger at all); 1 FAIL; 2 usage; 3 a gate or the probe
printed no readable JSON, so run that one by hand.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
GATES = {"knowledge": "exhaustive-search-gate.py",
         "infra": "verify-before-assuming-gate.py",
         "zero-count": "zero-count-gate.py"}


def _infra_classifier():
    """The infra gate's own trigger detection and classification, imported."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("_vba_gate", SCRIPT_DIR / GATES["infra"])
    mod = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(SCRIPT_DIR))
    spec.loader.exec_module(mod)

    def classify(claim):
        t = mod._detect_trigger(claim)
        return t, bool(t) and mod.is_infra_trigger_text(t)
    return classify


class Unreadable(Exception):
    """A gate or the probe printed no readable JSON."""


def _run_py(script, args):
    """The script's JSON output; raises Unreadable."""
    try:
        proc = subprocess.run([sys.executable, str(SCRIPT_DIR / script), *args, "--output", "json"],
                              capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=120)
        data = json.loads(proc.stdout)
    except Exception as e:  # noqa: BLE001
        raise Unreadable("%s: %s" % (script, e))
    if not isinstance(data, dict):
        raise Unreadable("%s: output is not a JSON object" % script)
    return data


def run_gates(claim, tiers="", queries=None, signals=0, signal_sources="", infra_check=False,
              probe_file="", probe_field="", overrides=None, run=None, classify=None):
    """(rows, probe) where each row is {gate, triggered, counts, blocks, reason}."""
    run = run or _run_py
    classify = classify or _infra_classifier()
    overrides = overrides or {}
    rows, probe = [], None

    def args_with(gate, base):
        return base + (["--override", overrides[gate]] if gate in overrides else [])

    k = ["--claim-text", claim, "--tiers-used", tiers]
    if queries is not None:
        k += ["--queries-count", str(queries)]
    knowledge = run(GATES["knowledge"], args_with("knowledge", k))
    rows.append(_row("knowledge", knowledge, counts=True))

    trigger, is_infra = classify(claim)
    if is_infra:
        i = ["--claim-text", claim, "--signals-count", str(signals), "--signal-sources", signal_sources]
        if infra_check:
            i.append("--infra-check-run")
        rows.append(_row("infra", run(GATES["infra"], args_with("infra", i)), counts=True))
    else:
        rows.append({"gate": "infra", "triggered": False, "trigger": trigger, "counts": False,
                     "blocks": False, "reason": None, "gate_error": None,
                     "not_run": "a knowledge claim" if trigger else "no infrastructure trigger"})

    z = ["--claim-text", claim]
    if probe_file and probe_field:
        probe = run("jsonl-field-probe.py", ["--file", probe_file, "--field", probe_field])
        if "field_present" not in probe:
            raise Unreadable("jsonl-field-probe.py: no field_present in its output")
        z += ["--file-probed", probe_file, "--field-probed", probe_field,
              "--probe-result", "found" if probe["field_present"] else "missing"]
    zero = run(GATES["zero-count"], args_with("zero-count", z))
    rows.append(_row("zero-count", zero, counts=True))
    return rows, probe


def _row(gate, data, counts):
    triggered = bool(data.get("trigger_matched"))
    return {"gate": gate, "triggered": triggered, "trigger": data.get("trigger_matched"),
            "counts": counts and triggered, "blocks": bool(counts and data.get("would_block")),
            "reason": data.get("reason") if data.get("would_block") else None,
            "gate_error": data.get("gate_error")}


def verdict(rows):
    return "FAIL" if any(r["blocks"] for r in rows) else "PASS"


def main(argv=None):
    ap = argparse.ArgumentParser(
        prog="negation-gates.sh",
        description="Run the knowledge, infrastructure and zero-count negation gates on one claim "
                    "and combine their verdicts.")
    ap.add_argument("--claim-text", required=True, help="the negation claim, verbatim")
    ap.add_argument("--tiers-used", default="", help="knowledge gate: CSV of search tiers used")
    ap.add_argument("--queries-count", type=int, help="knowledge gate: distinct queries run")
    ap.add_argument("--signals-count", type=int, default=0,
                    help="infra gate: independent non-silent signals")
    ap.add_argument("--signal-sources", default="", help="infra gate: CSV of the signals")
    ap.add_argument("--infra-check-run", action="store_true", help="infra gate: infra-health.sh check ran")
    ap.add_argument("--probe-file", default="", help="zero-count gate: the JSONL the claim counts over")
    ap.add_argument("--probe-field", default="", help="zero-count gate: the dotted field the claim names")
    ap.add_argument("--override", action="append", default=[], metavar="GATE=JUSTIFICATION",
                    help="a known false positive for one gate (knowledge, infra, zero-count)")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    overrides = {}
    for o in args.override:
        gate, _, why = o.partition("=")
        if gate not in GATES or not why.strip():
            print("negation-gates: --override takes GATE=JUSTIFICATION, GATE one of %s"
                  % ", ".join(GATES), file=sys.stderr)
            return 2
        overrides[gate] = why.strip()
    if bool(args.probe_file) != bool(args.probe_field):
        print("negation-gates: --probe-file and --probe-field go together", file=sys.stderr)
        return 2
    try:
        rows, probe = run_gates(args.claim_text, args.tiers_used, args.queries_count,
                                args.signals_count, args.signal_sources, args.infra_check_run,
                                args.probe_file, args.probe_field, overrides)
    except Unreadable as e:
        print(json.dumps({"verdict": "UNREADABLE", "why": str(e)}))
        return 3
    v = verdict(rows)
    if args.json:
        out = {"verdict": v, "gates": rows}
        if probe is not None:
            out["probe_field_present"] = probe.get("field_present")
        print(json.dumps(out, indent=1))
    else:
        print("VERDICT: %s" % v)
        for r in rows:
            state = ("BLOCKS" if r["blocks"] else "ok") if r["counts"] else (
                "not run (%s)" % r["not_run"] if r.get("not_run") else "no trigger")
            print("  %-10s %s%s" % (r["gate"], state, (": " + r["reason"]) if r["blocks"] else ""))
    return 1 if v == "FAIL" else 0


if __name__ == "__main__":
    sys.exit(main())
