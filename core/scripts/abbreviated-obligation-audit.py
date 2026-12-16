#!/usr/bin/env python3
"""Abbreviated-obligation audit — Tier 1a hot-path extraction.

Replaces aspirations-learning-gate/SKILL.md Phase 9.5d (lines 207-330).

Validates claims like "OBLIGATION ABBREVIATED: <phase> — <condition>" in the
current iteration's journal entry. Each claim is audited against:
  - obligation-schema.yaml (is <phase> declared, is <condition> allowed?)
  - iteration-checkpoint.json (outcome_class claim verification)
  - the banner line in the journal entry (context_budget.zone claim)

Plan: ~/.claude/plans/i-had-one-agent-luminous-reddy.md (Tier 1a #6).

Appends each claim's verdict to <agent>/session/obligation-audit.jsonl.
If cumulative false-claim count hits the schema's threshold, --apply will
file ONE `Investigate: false-abbreviation-claims` goal per session
(dedup-guarded).

Exit codes: 0=all claims valid, 1=false claims found, 2=input error.
"""

import argparse
import json
import re
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

from _paths import AGENT_DIR, PROJECT_ROOT, CORE_ROOT  # type: ignore
from _runtime_bash import bash_cmd  # type: ignore

try:
    import yaml  # type: ignore
except ImportError:
    print("ERROR: PyYAML not installed", file=sys.stderr)
    sys.exit(2)

try:
    from _fileops import locked_append_jsonl  # type: ignore
except ImportError as e:
    print(f"ERROR: _fileops not importable: {e}", file=sys.stderr)
    sys.exit(2)


# Banner shape — contract with core/scripts/context-budget-banner.sh.
# Keep in sync with context-citation-audit.sh banner_re.
BANNER_RE = re.compile(
    r"^CTX:\s*raw\s*\d+%\s*\|\s*of-autocompact\s*\d+%\s*\|\s*zone\s+(fresh|normal|tight)\s*\|"
)
CLAIM_RE = re.compile(r"^OBLIGATION ABBREVIATED:\s*(\S+)\s*(?:—|-|--)\s*(.+?)\s*$")
HEADER_RE = re.compile(r"^## .*—\s*(?:Goal|Routine):")


def _now_iso():
    return datetime.now().strftime("%Y-%m-%dT%H:%M:%S")


def _load_schema():
    path = Path(PROJECT_ROOT) / "core" / "config" / "obligation-schema.yaml"
    if not path.exists():
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            return yaml.safe_load(f)
    except Exception as e:  # noqa: BLE001
        print(f"WARN: obligation-schema.yaml parse failed: {e}", file=sys.stderr)
        return None


def _load_checkpoint():
    if AGENT_DIR is None:
        return None
    cp = AGENT_DIR / "session" / "iteration-checkpoint.json"
    if not cp.exists():
        return None
    try:
        with open(cp, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:  # noqa: BLE001
        return None


def _today_journal():
    if AGENT_DIR is None:
        return None
    now = datetime.now()
    return (AGENT_DIR / "journal" / f"{now.year:04d}" / f"{now.month:02d}"
            / f"{now.strftime('%Y-%m-%d')}.md")


def _last_iteration_section(lines):
    """Slice from the last ## header matching HEADER_RE to EOF."""
    last_idx = -1
    for i, line in enumerate(lines):
        if HEADER_RE.match(line):
            last_idx = i
    return lines[last_idx:] if last_idx >= 0 else []


def _iteration_banner_zone(section_lines):
    """Return the zone from the banner line in this iteration, or None.

    context-budget-banner.sh stamps ONE banner per iteration at iteration
    start (Phase -0.5). Any OBLIGATION ABBREVIATED claim later in the same
    iteration cites the same banner. So we scan the whole section for the
    first banner match — no per-claim walk needed.

    A previous implementation walked forward/backward from each claim and
    stopped at CLAIM_RE, which missed the banner when two claims shared it
    (false-positive audit for tight-zone claims in multi-abbreviation
    iterations). Do NOT reintroduce per-claim bounding.
    """
    for ln in section_lines:
        m = BANNER_RE.match(ln)
        if m:
            return m.group(1)
    return None


# Fallback only — the map is declared in obligation-schema.yaml `phase_aliases:`, shared
# with obligation-audit.py so the two auditors cannot drift apart ().
_PHASE_ALIASES_FALLBACK = {"state-update": "state", "learning-gate": "learn"}


def _normalize_phase(phase, schema):
    """Producer label -> schema key; TOTAL onto the vocabulary (rb-1915).

    The journal writes `state-update` / `learning-gate`; the schema keys them `state` /
    `learn`. Without this, `obligations.get(phase)` was None and the `unknown obligation
    phase` arm below fired for EVERY claim on those two phases — never reading the
    condition, never reading the runtime. An unmapped label passes through unchanged and
    still fails that arm, so an unrecognised phase surfaces rather than being
    rubber-stamped.
    """
    phase = (phase or "").strip()
    aliases = ((schema or {}).get("phase_aliases") or {}) or _PHASE_ALIASES_FALLBACK
    return aliases.get(phase, phase)


def _normalize_condition(condition, schema=None):
    """Strip a TRAILING explanation from a claimed condition.

    `condition not in allowed` is exact membership, so a claim naming the canonical token
    AND recording what was done inline — the more informative claim — failed where a bare
    token passed. The explanation arrives in TWO punctuations: parenthesised, and as a
    following SENTENCE (`context_budget.zone == tight. Steps 8 and 8.5 ran in full.`).
    Only the first was stripped until 2026-09-21, and the sentence form was the live
    shape — measured over the 14-record fleet corpus that day it was the sole cause of
    2 of 13 false verdicts, both on claims whose condition was TRUE.

    Cutting at ". " (period + SPACE) is safe: no canonical token contains that pair
    (`context_budget.zone` has a period with no space after it), so a claim naming a
    genuinely different condition still fails. Keep this body identical to its twin in
    `obligation-audit.py` — which carries the full measurement —
    `test_obligation_audit_phase_vocabulary.py` pins the two together.

    THIRD CLASS, the claim's own WORDING (g-115-11622, measured 2026-10-02). The head left
    after the cut is looked up in the schema's `condition_aliases:` (compared lower-cased,
    whitespace collapsed) and replaced by the canonical token it names. A TRUE condition
    written as `zone tight` or `outcome_class routine` never reached the runtime check,
    because `condition not in allowed` is exact membership: in one corpus snapshot (the 233
    claim lines the auditor's own parser accepts, 5 agents) 12 claims scored "schema
    disallows this condition" on wording alone, and the two the goal was filed over were
    among them. The map only RENAMES; the runtime check still decides, and a head that is
    not listed passes through unchanged and still fails.
    """
    cond = (condition or "").strip()
    cut = len(cond)
    for sep in (" (", ". "):
        i = cond.find(sep)
        if i != -1:
            cut = min(cut, i)
    head = cond[:cut].strip()
    aliases = (schema or {}).get("condition_aliases") or {}
    wanted = " ".join(head.lower().split())
    for claimed, token in aliases.items():
        if " ".join(str(claimed).lower().split()) == wanted:
            return str(token).strip()
    return head


def _validate_claim(phase, condition, schema, iter_outcome_class, claim_zone):
    """Returns (valid: bool, failure_reason: str|None)."""
    obligations = (schema or {}).get("obligations") or {}
    phase = _normalize_phase(phase, schema)
    condition = _normalize_condition(condition, schema)
    spec = obligations.get(phase)
    # `not spec`, NOT `is None` — the twin uses the falsy test and a phase key
    # carrying an empty body governs nothing, so the two disagreed on a real
    # input: OA said "unknown obligation phase" where this one fell through to
    # "schema disallows this condition" (measured 2026-09-21).
    if not spec:
        return False, "unknown obligation phase"
    allowed = spec.get("abbreviated_allowed_when") or []
    if condition not in allowed:
        return False, "schema disallows this condition"
    if condition == "outcome_class == routine":
        if iter_outcome_class == "routine":
            return True, None
        return False, f"claim says routine but checkpoint says {iter_outcome_class}"
    if condition == "context_budget.zone == tight":
        # Wording kept SOURCE-NEUTRAL and identical to the twin's — see the long
        # comment on `obligation-audit.py::_validate_claim`. The reason is a
        # category key that the twin tallies into a filed goal, so "banner says…"
        # here vs "runtime zone=…" there split one category in two.
        if claim_zone is None:
            return False, "zone citation absent"
        if claim_zone != "tight":
            return False, f"observed zone={claim_zone} but claim says tight"
        return True, None
    return False, "schema allows it but no verifier"


def _count_false_claims(audit_path, window_days=None):
    """False-claim rows in the audit log. window_days (): count only rows stamped within that many days, so a long-fixed validator miss stops breaching the threshold; None counts the whole file. A row with no readable timestamp is counted (the uncertain direction keeps the signal)."""
    if not audit_path.exists():
        return 0
    cutoff = None
    if window_days:
        cutoff = (datetime.now() - timedelta(days=window_days)).strftime("%Y-%m-%dT%H:%M:%S")
    n = 0
    with open(audit_path, "r", encoding="utf-8") as f:
        for line in f:
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            if rec.get("valid") is False:
                ts = str(rec.get("timestamp") or "")
                if cutoff and len(ts) >= 19 and ts[:19] < cutoff:
                    continue
                n += 1
    return n


OPEN_STATUSES = ("candidate", "pending", "in-progress", "blocked")


def _open_goal_in_query_output(text):
    """True when aspirations-query output holds a goal whose title names false-abbreviation-claims and whose status is still open. A completed or skipped one does not count: a new breach after its investigation closed must be able to file again."""
    try:
        rows = json.loads(text)
    except (ValueError, TypeError):
        return False
    if isinstance(rows, dict):
        rows = rows.get("goals") or rows.get("results") or []
    for row in rows if isinstance(rows, list) else []:
        if isinstance(row, dict) and "false-abbreviation-claims" in str(row.get("title", "")) and row.get("status") in OPEN_STATUSES:
            return True
    return False


def _existing_investigate_goal_present():
    """True when an open Investigate: false-abbreviation-claims goal exists, in ANY open status (, guard-4938).
    The query takes no --goal-status: a status filter is blind to the candidate tier, where agent-filed goals park until a groom verdict."""
    try:
        p = subprocess.run(
            bash_cmd((Path(CORE_ROOT) / "scripts" / "aspirations-query.sh").as_posix(),
                     "--title-contains", "false-abbreviation-claims"),
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=15,
        )
        if p.returncode == 0:
            return _open_goal_in_query_output(p.stdout)
    except Exception:  # noqa: BLE001
        pass
    return False


def main():
    parser = argparse.ArgumentParser(description="Abbreviated-obligation audit (Tier 1a)")
    parser.add_argument("--apply", action="store_true",
                        help="Enable side effects (append audit, create goal on threshold).")
    args = parser.parse_args()

    if AGENT_DIR is None:
        print(json.dumps({"summary": "no agent bound", "flags": ["no_agent"]}))
        sys.exit(2)

    schema = _load_schema()
    if schema is None:
        print(json.dumps({"summary": "obligation-schema.yaml missing/unparseable",
                          "flags": ["schema_missing"]}))
        sys.exit(0)  # fail-open

    checkpoint = _load_checkpoint()
    iter_outcome_class = (checkpoint or {}).get("outcome_class")
    goal_id = (checkpoint or {}).get("goal_id")

    journal = _today_journal()
    if journal is None or not journal.exists():
        print(json.dumps({"summary": "no journal file today",
                          "flags": []}))
        sys.exit(0)

    with open(journal, "r", encoding="utf-8") as f:
        all_lines = f.read().splitlines()
    section = _last_iteration_section(all_lines)
    if not section:
        print(json.dumps({"summary": "no iteration header in today's journal",
                          "flags": []}))
        sys.exit(0)

    # Banner is stamped once per iteration at Phase -0.5; all claims in the
    # section share it. Resolve once outside the loop.
    iter_zone = _iteration_banner_zone(section)

    records = []
    false_count = 0
    for line in section:
        m = CLAIM_RE.match(line)
        if not m:
            continue
        phase = m.group(1).strip()
        condition = m.group(2).strip()
        valid, reason = _validate_claim(phase, condition, schema, iter_outcome_class, iter_zone)
        rec = {
            "timestamp": _now_iso(),
            "goal_id": goal_id,
            "phase": phase,
            "condition_claimed": condition,
            "claim_banner_zone": iter_zone,
            "runtime_outcome_class": iter_outcome_class,
            "valid": valid,
            "failure_reason": reason,
        }
        records.append(rec)
        if not valid:
            false_count += 1

    audit_path = AGENT_DIR / "session" / "obligation-audit.jsonl"
    if args.apply:
        for rec in records:
            try:
                locked_append_jsonl(audit_path, rec)
            except Exception:  # noqa: BLE001
                pass

    window_days = (schema.get("abbreviation_audit") or {}).get("false_claim_window_days", 30)
    cumulative_false = _count_false_claims(audit_path, window_days) + (
        false_count if not args.apply else 0  # in --apply we already wrote them
    )

    threshold = (schema.get("abbreviation_audit") or {}).get("false_claim_threshold", 3)
    threshold_breached = cumulative_false >= threshold
    # Filing the Investigate goal is the caller's responsibility (the script has
    # no target aspiration id). We surface threshold_breached in flags; the
    # SKILL.md orchestrator reads it and calls aspirations-add-goal with the
    # correct asp-id. Do NOT add a subprocess here — see plan Tier 1a #6.

    flags = []
    if false_count > 0:
        flags.append("false_claims")
    if threshold_breached:
        flags.append("threshold_breached")

    summary = (
        f"obligation-audit: {len(records)} claim(s), "
        f"{false_count} false this iter, {cumulative_false} cumulative "
        f"(threshold={threshold})"
    )

    print(json.dumps({
        "summary": summary,
        "flags": flags,
        "records_this_iteration": records,
        "false_count_this_iteration": false_count,
        "cumulative_false": cumulative_false,
        "threshold": threshold,
        "threshold_breached": threshold_breached,
        "investigate_goal_already_exists": (
            _existing_investigate_goal_present() if threshold_breached else False
        ),
        "apply_mode": args.apply,
    }, ensure_ascii=False, default=str))
    sys.exit(1 if flags else 0)


if __name__ == "__main__":
    main()
