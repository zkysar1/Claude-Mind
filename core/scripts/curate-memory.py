#!/usr/bin/env python3
"""curate-memory.py — the mechanical half of /aspirations-curate-memory.

The daily curation sweep walks the 15 lowest-evidence guardrails and 15
lowest-evidence reasoning-bank entries and decides RETIRE / KEEP / REVISE /
SKIP for each. The judgment (is this a safety invariant? is its trigger
wrong? is it still relevant?) stays with the model. Everything around it is
mechanical and moves here:

  triage   pull both candidate lists, attach each entry's FULL record, grep
           the framework docs for live references to its id (guard-707:
           doc-referenced entries are load-bearing), mark which entries meet
           the default-RETIRE thresholds, and pre-decide the two cases the
           skill already fixes:
             - a live doc reference            -> KEEP, reviewed-valid
             - auto-flagged with evidence > 0  -> KEEP (the flag fired because
                                                  --infer could not classify)
           Every other entry comes back with `decision: null` for the model.

  apply    read the model's decisions (JSON on stdin), refuse any id that is
           not an ACTIVE record of its kind, then write them: RETIRE's three
           fields, KEEP's exemption window (90/14/30 days, chosen from the
           live evidence) and flag clear, REVISE's Maintain goal plus the
           30-day KEEP, and finally the curation-log batch and the journal
           line. SKIP writes nothing.

Decisions on stdin:
  {"decisions": [
     {"kind": "guardrails" | "rb", "id": "guard-12", "decision": "RETIRE",
      "reason": "one line"},                        # RETIRE needs reason
     {"kind": "rb", "id": "rb-40", "decision": "KEEP", "reviewed_valid": true},
     {"kind": "guardrails", "id": "guard-9", "decision": "REVISE",
      "reason": "trigger names a retired skill", "new_trigger": "..."},
     {"kind": "rb", "id": "rb-41", "decision": "SKIP"}]}
Triage output can be passed straight back: its `items` carry kind, id and the
pre-filled decision, so the model only fills the nulls. A row left null is
refused (exit 2): an undecided entry is a SKIP, and the model says so.

Exit: 0 ok; 1 a read or a write failed (the JSON names each one; nothing is
written by apply when validation fails); 2 usage or invalid decisions.
--dry-run (apply) validates and plans without writing.
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import re
import subprocess
import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPTS_DIR.parent.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))
from _runtime_bash import BASH  # noqa: E402  guard-580

KINDS = ("guardrails", "rb")
DECISIONS = ("RETIRE", "KEEP", "REVISE", "SKIP")
READER = {"guardrails": "guardrails-read.sh", "rb": "reasoning-bank-read.sh"}
UPDATER = {"guardrails": "guardrails-update-field.sh", "rb": "reasoning-bank-update-field.sh"}
TEXT_FIELD = {"guardrails": "rule", "rb": "title"}
# guard-707: where a live reference to an entry id makes it load-bearing.
DOC_ROOTS = ("CLAUDE.md", ".claude/skills", ".claude/rules", "core/config")
RETIRE_MIN_RETRIEVALS = 200
RETIRE_MIN_AGE_DAYS = 60
MAINTAIN_ASPIRATION = "asp-115"
DEFAULT_GOAL = "g-115-348"


def _run(name, *argv, stdin=None):
    """Run core/scripts/<name>; returns (rc, stdout, stderr)."""
    p = subprocess.run(
        [BASH, (SCRIPTS_DIR / name).as_posix(), *argv],
        input=stdin, capture_output=True, text=True, timeout=300,
        cwd=str(PROJECT_ROOT),
    )
    return p.returncode, p.stdout, p.stderr


def _json(rc, out):
    if rc != 0:
        return None
    try:
        return json.loads(out)
    except ValueError:
        return None


def _world_dir():
    try:
        import _paths as P  # noqa: E402
    except (Exception, SystemExit):
        return None
    w = getattr(P, "WORLD_DIR", None)
    return Path(w) if w else None


# ---------------------------------------------------------------------------
# triage
# ---------------------------------------------------------------------------

def doc_corpus(root=PROJECT_ROOT):
    """(path, text) for every live framework doc (never .history/)."""
    out = []
    for rel in DOC_ROOTS:
        base = root / rel
        paths = [base] if base.is_file() else sorted(base.rglob("*")) if base.is_dir() else []
        for p in paths:
            if not p.is_file() or ".history" in p.parts or p.suffix not in (".md", ".yaml", ".yml", ""):
                continue
            try:
                out.append((p.relative_to(root).as_posix(), p.read_text(encoding="utf-8", errors="replace")))
            except OSError:
                continue
    return out


def doc_refs(entry_id, corpus):
    """Docs naming this id exactly (guard-70 never matches guard-707)."""
    pat = re.compile(r"(?<![\w-])" + re.escape(entry_id) + r"(?![\w])")
    return [path for path, text in corpus if pat.search(text)]


def _first_record(got):
    if isinstance(got, list):
        return got[0] if got and isinstance(got[0], dict) else None
    if isinstance(got, dict):
        for key in ("record", "item", "entry"):
            if isinstance(got.get(key), dict):
                return got[key]
        return got if got.get("id") else None
    return None


def triage(limit=15, corpus=None):
    corpus = doc_corpus() if corpus is None else corpus
    res = {"items": [], "failures": [], "counts": {}}
    for kind in KINDS:
        rc, out, err = _run("utilization-stats.sh", kind, "candidates", "--limit", str(limit))
        got = _json(rc, out)
        if not isinstance(got, dict) or not isinstance(got.get("items"), list):
            res["failures"].append(f"utilization-stats.sh {kind} candidates: rc {rc} {err.strip()[:200]}")
            continue
        res["counts"][kind] = len(got["items"])
        for cand in got["items"]:
            item = {"kind": kind, **cand}
            rc, out, err = _run(READER[kind], "--id", str(cand.get("id")))
            rec = _first_record(_json(rc, out))
            if rec is None:
                res["failures"].append(f"{READER[kind]} --id {cand.get('id')}: rc {rc} {err.strip()[:200]}")
            else:
                item[TEXT_FIELD[kind]] = rec.get(TEXT_FIELD[kind], item.get(TEXT_FIELD[kind]))
                for key in ("trigger_condition", "source", "tags", "severity", "action_hint"):
                    if key in rec:
                        item[key] = rec[key]
            refs = doc_refs(str(cand.get("id")), corpus)
            item["doc_refs"] = refs
            zero = (cand.get("evidence") or 0) == 0
            item["default_retire"] = bool(
                zero and not refs
                and (cand.get("retrieval_count") or 0) >= RETIRE_MIN_RETRIEVALS
                and (cand.get("age_days") or 0) >= RETIRE_MIN_AGE_DAYS)
            if refs:
                item.update(decision="KEEP", reviewed_valid=True,
                            preset_reason="live doc reference (guard-707): " + ", ".join(refs[:3]))
            elif cand.get("auto_flagged_for_review") and not zero:
                item.update(decision="KEEP", reviewed_valid=False,
                            preset_reason="auto-flagged but has positive evidence")
            else:
                item["decision"] = None
            res["items"].append(item)
    res["undecided"] = sum(1 for i in res["items"] if i["decision"] is None)
    return res


# ---------------------------------------------------------------------------
# apply
# ---------------------------------------------------------------------------

def validate(decisions):
    """Return a list of problems with the decision list (empty when sound)."""
    bad, seen = [], set()
    if not isinstance(decisions, list):
        return ["`decisions` must be a list"]
    for n, d in enumerate(decisions):
        where = f"decision {n}"
        if not isinstance(d, dict):
            bad.append(f"{where}: not an object")
            continue
        kind, did, dec = d.get("kind"), d.get("id"), d.get("decision")
        if kind not in KINDS:
            bad.append(f"{where}: kind must be one of {KINDS}")
        if not isinstance(did, str) or not did:
            bad.append(f"{where}: id missing")
        if dec not in DECISIONS:
            bad.append(f"{where} ({did}): decision must be one of {DECISIONS}")
        if dec in ("RETIRE", "REVISE") and not str(d.get("reason") or "").strip():
            bad.append(f"{where} ({did}): {dec} needs a one-line reason")
        if dec == "REVISE" and not str(d.get("new_trigger") or "").strip():
            bad.append(f"{where} ({did}): REVISE needs new_trigger")
        if (kind, did) in seen:
            bad.append(f"{where} ({did}): decided twice")
        seen.add((kind, did))
    return bad


def window_days(evidence, reviewed_valid):
    if evidence == 0:
        return 90 if reviewed_valid else 14
    return 30


def _active_index():
    """{kind: {id: summary}} for every ACTIVE record, from the report subcommand."""
    idx, failures = {}, []
    for kind in KINDS:
        rc, out, err = _run("utilization-stats.sh", kind, "report")
        got = _json(rc, out)
        if not isinstance(got, dict) or not isinstance(got.get("items"), list):
            failures.append(f"utilization-stats.sh {kind} report: rc {rc} {err.strip()[:200]}")
            continue
        idx[kind] = {i.get("id"): i for i in got["items"] if isinstance(i, dict)}
    return idx, failures


def apply(decisions, today=None, dry_run=False, goal=DEFAULT_GOAL, world_dir=None):
    today = today or _dt.date.today()
    res = {"applied": [], "failures": [], "dry_run": dry_run}
    problems = validate(decisions)
    if problems:
        res["invalid"] = problems
        return res, 2
    idx, failures = _active_index()
    if failures:
        res["failures"] = failures
        return res, 1
    unknown = [f"{d['kind']} {d['id']}" for d in decisions if d["id"] not in idx.get(d["kind"], {})]
    if unknown:
        res["invalid"] = ["not an active record: " + u for u in unknown]
        return res, 2

    breakdown = {k: {"retired": [], "kept": [], "revised": [], "skipped": []} for k in KINDS}
    flags_cleared = 0
    for d in decisions:
        kind, did, dec = d["kind"], d["id"], d["decision"]
        live = idx[kind][did]
        writes = []
        if dec == "RETIRE":
            writes = [("status", "retired"), ("retirement_date", today.isoformat()),
                      ("retirement_reason", str(d["reason"]).strip())]
            breakdown[kind]["retired"].append(did)
        elif dec in ("KEEP", "REVISE"):
            days = 30 if dec == "REVISE" else window_days(live.get("evidence") or 0,
                                                          bool(d.get("reviewed_valid")))
            writes = [("next_review_eligible_at", (today + _dt.timedelta(days=days)).isoformat())]
            if live.get("auto_flagged_for_review"):
                writes.append(("auto_flagged_for_review", "false"))
                flags_cleared += 1
            breakdown[kind]["revised" if dec == "REVISE" else "kept"].append(did)
        else:
            breakdown[kind]["skipped"].append(did)
        step = {"kind": kind, "id": did, "decision": dec, "writes": writes}
        if dec == "REVISE":
            step["maintain_goal"] = {
                "title": f"Maintain: revise {did} trigger_condition",
                "priority": "MEDIUM", "participants": ["agent"],
                "category": "framework-maintenance", "origin_signal": "maintain:",
                "description": (f"Curation review found {did} trigger_condition needs revision: "
                                f"{str(d['reason']).strip()}. Correct to: {str(d['new_trigger']).strip()}")}
        if not dry_run:
            if dec == "REVISE":
                rc, _o, err = _run("aspirations-add-goal.sh", MAINTAIN_ASPIRATION,
                                   stdin=json.dumps(step["maintain_goal"]))
                if rc != 0:
                    res["failures"].append(f"{did}: aspirations-add-goal.sh rc {rc} {err.strip()[:200]}")
            for field, value in writes:
                rc, _o, err = _run(UPDATER[kind], did, field, value)
                if rc != 0:
                    res["failures"].append(f"{did}: {UPDATER[kind]} {field} rc {rc} {err.strip()[:200]}")
                    break
        res["applied"].append(step)

    now = _dt.datetime.now()
    batch = {"date": today.isoformat(), "batch_id": now.strftime("%Y%m%dT%H%M%S"),
             "agent": os.environ.get("MIND_AGENT", "unknown"), "kind_breakdown": breakdown}
    res["batch"] = batch
    g, r = breakdown["guardrails"], breakdown["rb"]
    summary = (f"Curation sweep {today.isoformat()}: " + (
        "caught up — no candidates." if not decisions else
        f"guard(retired {len(g['retired'])}, kept {len(g['kept'])}, revised {len(g['revised'])}, "
        f"skipped {len(g['skipped'])}), rb(retired {len(r['retired'])}, kept {len(r['kept'])}, "
        f"revised {len(r['revised'])}, skipped {len(r['skipped'])}). Auto-flagged cleared: {flags_cleared}."))
    res["summary"] = summary
    if dry_run:
        return res, 0

    world = world_dir or _world_dir()
    if world is None:
        res["failures"].append("curation-log: WORLD_DIR unresolved")
    else:
        try:
            with open(world / "curation-log.jsonl", "a", encoding="utf-8") as f:
                f.write(json.dumps(batch) + "\n")
        except OSError as exc:
            res["failures"].append(f"curation-log: {exc}")
    rc, _o, err = _run("journal-append.sh", "--goal", goal, "--outcome-class", "routine",
                       "--summary", summary)
    if rc != 0:
        res["failures"].append(f"journal-append.sh rc {rc} {err.strip()[:200]}")
    return res, (1 if res["failures"] else 0)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    t = sub.add_parser("triage", help="pull candidates, attach records and doc refs, pre-decide")
    t.add_argument("--limit", type=int, default=15)
    a = sub.add_parser("apply", help="write the decisions read from stdin")
    a.add_argument("--dry-run", action="store_true")
    a.add_argument("--goal", default=DEFAULT_GOAL, help="goal the journal line attributes to")
    args = ap.parse_args(argv)

    if args.cmd == "triage":
        res = triage(limit=args.limit)
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 1 if res["failures"] else 0
    raw = sys.stdin.read()
    try:
        payload = json.loads(raw)
    except ValueError as exc:
        print(json.dumps({"invalid": [f"stdin is not JSON: {exc}"]}))
        return 2
    decisions = payload.get("decisions", payload.get("items")) if isinstance(payload, dict) else payload
    res, code = apply(decisions, dry_run=args.dry_run, goal=args.goal)
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return code


if __name__ == "__main__":
    sys.exit(main())
