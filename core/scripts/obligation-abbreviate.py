#!/usr/bin/env python3
"""Check an obligation abbreviation BEFORE claiming it, and print the journal lines.

The four obligation sub-skills (verify, state-update, learning-gate, spark) may be
abbreviated only when a condition in core/config/obligation-schema.yaml
`obligations.<x>.abbreviated_allowed_when` holds. Each carried its own copy of the
procedure: look the condition up, run context-budget-banner.sh, check it, write
`OBLIGATION ABBREVIATED: <phase> — <condition>` and, for the tight-zone condition, the
banner line right after it. Two auditors judge those claims after the fact
(obligation-audit.py from the learning gate, abbreviated-obligation-audit.py) and 3+
false ones in a session file `Investigate: false-abbreviation-claims`.

This runs the same judgement first, with obligation-audit.py's own _validate_claim,
normalizers and schema loader (imported, never copied: test_obligation_audit_phase_
vocabulary.py pins the auditors' vocabulary together), against what the auditors will
read: the runtime zone from session/context-budget.json and outcome_class from
session/iteration-checkpoint.json. --outcome-class (this execution's, from Phase
4-post) is used only when the checkpoint holds none; a disagreement is refused,
because the auditor would call the claim false.

  allowed   prints the exact lines for the iteration journal entry, in order: the
            claim line with the schema's canonical condition, then for the tight
            zone the banner line verbatim (context-citation-audit.sh's regex reads
            it; it is never rebuilt). Write them into the NARRATIVE daily journal
            entry (.md), never journal.jsonl, whose one raw text line corrupts the
            index (2026-07-16 incident). Then satisfy minimum_inline, printed too.
  refused   prints the reason; exit 3. Run the sub-skill in full.

It writes nothing: the journal header that the auditors slice on is written at
state-update, so the model places the lines in that entry.

Exit 0 allowed, 3 refused, 2 bad arguments.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

CONDITIONS = {"tight": "context_budget.zone == tight", "routine": "outcome_class == routine"}


def _audit():
    spec = importlib.util.spec_from_file_location("obligation_audit",
                                                  SCRIPT_DIR / "obligation-audit.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _banner() -> str:
    from _runtime_bash import bash_cmd  # guard-580/581: never a bare "bash"
    try:
        proc = subprocess.run(bash_cmd(SCRIPT_DIR / "context-budget-banner.sh"),
                              capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=30)
        return proc.stdout.strip() if proc.returncode == 0 else ""
    except Exception:  # noqa: BLE001
        return ""


def decide(obligation: str, condition: str, outcome_class: str | None, audit,
           schema: dict, budget: dict | None, checkpoint: dict | None, banner) -> dict:
    phase = audit._normalize_phase(obligation, schema)
    cond = audit._normalize_condition(CONDITIONS.get(condition, condition), schema)
    zone = (budget or {}).get("zone") if budget is not None else None
    cp_class = (checkpoint or {}).get("outcome_class")
    out = {"obligation": phase, "condition": cond, "zone": zone,
           "checkpoint_outcome_class": cp_class}
    if cond == "outcome_class == routine" and cp_class and outcome_class \
            and cp_class != outcome_class:
        return {**out, "allowed": False,
                "reason": f"the auditors read checkpoint outcome_class={cp_class}, "
                          f"this claim says {outcome_class}"}
    valid, reason = audit._validate_claim(phase, cond, zone, cp_class or outcome_class, schema)
    if not valid:
        return {**out, "allowed": False, "reason": reason}
    lines = [f"OBLIGATION ABBREVIATED: {phase} — {cond}"]
    if cond == "context_budget.zone == tight":
        text = banner() if callable(banner) else banner
        if not text.startswith("CTX:") or "unavailable" in text.split("|")[0]:
            return {**out, "allowed": False,
                    "reason": f"no banner to cite: {text[:200] or 'banner script failed'}"}
        lines.append(text)
    spec = ((schema or {}).get("obligations") or {}).get(phase) or {}
    return {**out, "allowed": True, "journal_lines": lines,
            "minimum_inline": " ".join(str(spec.get("minimum_inline") or "").split())}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--obligation", required=True,
                    help="verify | state | learn | spark (state-update, learning-gate accepted)")
    ap.add_argument("--condition", required=True, help="tight | routine, or the schema token")
    ap.add_argument("--outcome-class", choices=["routine", "deep"])
    try:
        args = ap.parse_args(argv)
    except SystemExit as exc:
        return 2 if exc.code else 0
    audit = _audit()
    from _paths import AGENT_DIR
    session = Path(AGENT_DIR or ".") / "session"
    res = decide(args.obligation, args.condition, args.outcome_class, audit,
                 audit._load_schema(), audit._read_json_file(session / "context-budget.json"),
                 audit._read_json_file(session / "iteration-checkpoint.json"), _banner)
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0 if res["allowed"] else 3


if __name__ == "__main__":
    sys.exit(main())
