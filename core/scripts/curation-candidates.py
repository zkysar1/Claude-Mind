#!/usr/bin/env python3
"""curation-candidates.py — the candidate gather of /reflect-maintain --curate-memory Step 1.

Step 1 had the model read the whole active guardrail and reasoning-bank stores
(thousands of records each), compute the value-density test on every record by
hand, read the pattern signatures and test three conditions on each, and join
the least-retrieved experiences to their tree nodes. Every one of those tests is
a field comparison. This script runs them and hands the model only the
candidates; Step 2's RETIRE / KEEP / REVISE judgment stays with the model.

  guardrails, rb   the active-forgetting predicate itself,
                   `_curation_predicate.is_dead_entry`, at guard-707's bar
                   (retrieval_count >= 200 AND age >= 60 days AND
                   times_helpful + times_cited + times_inferred_helpful == 0),
                   then guard-707's hard keeps from bulk-retire-dead-entries.py
                   (`_load_gate` + `_keep_reasons`: a live doc citation, an open
                   review window). A candidate with a keep reason is listed under
                   `kept`, never under `candidates`. The citation scan proves
                   itself first; when it cannot, the kind is an error.
  signatures       contradicted (accuracy < 0.30 over >= 10 outcomes), noise
                   (retrieved >= 10 times, < 2 outcomes), stale (no outcomes,
                   >= 10 sessions since created_session); session_count read once.
  experiences      the least-retrieved 10: which are unused (older than 30 days,
                   never retrieved), and which related tree nodes have not been
                   updated in 30 days (flags for /tree maintain, never a retirement).

Counters: the store readers (`guardrails-read.sh --active`,
`reasoning-bank-read.sh --active`) already return each record with its
utilization block replaced by the live sidecar view (g-115-9222, daemon
`_live_util_many`), so the predicate reads the record as served and loads no
second copy of the sidecar.

Schema probe (rb-245): for each store, every probed field is counted over the
active records with audit-schema-gate.py's own `_get_dotted` (null counts as
absent). A field present in none of N > 0 records means the field path drifted:
that kind is an error, the other kinds still run.

Output: indented, key-sorted JSON on stdout, one block per kind. A kind that
could not be read or judged carries {"error": "..."} and no candidate list, and
the exit is 2: an unread store is never reported as zero candidates. Read-only:
it writes nothing.

Usage:
  bash core/scripts/curation-candidates.sh [--kinds guardrails,rb,signatures,experiences]
                                           [--scope cat1,cat2]
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import subprocess
import sys
from datetime import date
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPTS_DIR.parent.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))
from _curation_predicate import is_dead_entry, parse_created  # noqa: E402
from _runtime_bash import BASH  # noqa: E402  guard-580

KINDS = ("guardrails", "rb", "signatures", "experiences")
READER = {"guardrails": ("guardrails-read.sh", "--active"),
          "rb": ("reasoning-bank-read.sh", "--active"),
          "signatures": ("pattern-signatures-read.sh", "--active")}
PROBE_FIELDS = {
    "guardrails": ("utilization.times_helpful", "utilization.times_cited",
                   "utilization.retrieval_count"),
    "rb": ("utilization.times_helpful", "utilization.times_cited",
           "utilization.retrieval_count"),
    "signatures": ("outcome_stats.accuracy", "outcome_stats.total",
                   "utilization.retrieval_count"),
}
TEXT_FIELD = {"guardrails": "rule", "rb": "title", "signatures": "name"}
TEXT_CHARS = 160
CONTRADICTED_ACCURACY = 0.30
CONTRADICTED_MIN_TOTAL = 10
NOISE_MIN_RETRIEVALS = 10
NOISE_MAX_TOTAL = 2          # total < 2
STALE_SESSIONS = 10
EXPERIENCE_LIMIT = 10
EXPERIENCE_AGE_DAYS = 30
NODE_AGE_DAYS = 30
WM_SLOT = "memory_curation_candidates"


def run(name, *argv):
    """Run core/scripts/<name>; returns (rc, stdout, stderr)."""
    p = subprocess.run([BASH, (SCRIPTS_DIR / name).as_posix(), *argv],
                       capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=600, cwd=str(PROJECT_ROOT))
    return p.returncode, p.stdout, p.stderr


def read_json(runner, name, *argv):
    """(data, error): the reader's parsed stdout, or why it could not be had."""
    rc, out, err = runner(name, *argv)
    if rc != 0:
        return None, "%s %s exited %s: %s" % (name, " ".join(argv), rc,
                                             (err or out or "").strip()[-200:])
    try:
        return json.loads(out), None
    except ValueError:
        return None, "%s %s printed no JSON" % (name, " ".join(argv))


def _load(alias, filename):
    spec = importlib.util.spec_from_file_location(alias, SCRIPTS_DIR / filename)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_MODULES = {}


def _module(alias, filename):
    if alias not in _MODULES:
        _MODULES[alias] = _load(alias, filename)
    return _MODULES[alias]


def bulk_retire():
    return _module("bulk_retire_dead_entries_cc", "bulk-retire-dead-entries.py")


def load_gate():
    """guard-707's keep gate, from bulk-retire-dead-entries.py: the citation scan
    (with its positive and negative controls) and `_keep_reasons`."""
    bre = bulk_retire()
    g = bre._load_gate()
    return {"ok": g["ok"], "why": g["why"],
            "keep": lambda rec, today: bre._keep_reasons(
                rec, today, g["corpus"], g["doc_referenced"])}


def fields_seen(records, fields):
    """({field: "n/N"}, [fields present in none of N > 0 records])."""
    get = _module("audit_schema_gate_cc", "audit-schema-gate.py")._get_dotted
    n = len(records)
    seen = {f: sum(1 for r in records if get(r, f)[0]) for f in fields}
    missing = [f for f in fields if n and not seen[f]]
    return {f: "%d/%d" % (seen[f], n) for f in fields}, missing


def in_scope(rec, scope):
    """No scope keeps everything; a record with no category cannot be shown out of it."""
    return not scope or not rec.get("category") or rec.get("category") in scope


def _age(rec, today):
    created = parse_created(rec)
    return None if created is None else (today - created).days


def read_active(runner, kind):
    """(records, block): the active records, or block={"error": ...}."""
    data, err = read_json(runner, *READER[kind])
    if err is None and not isinstance(data, list):
        err = "%s %s did not return a list" % READER[kind]
    if err:
        return None, {"error": err}
    seen, missing = fields_seen(data, PROBE_FIELDS[kind])
    block = {"active": len(data), "fields_seen": seen}
    if missing:
        block["error"] = ("schema probe: %s present in 0 of %d active records "
                          "(field path drifted, rb-245)" % (", ".join(missing), len(data)))
    return data, block


def dead_entries(runner, kind, today, scope, gate_box, gate_loader):
    records, block = read_active(runner, kind)
    if "error" in block:
        return block
    bre = bulk_retire()
    dead = [r for r in records if in_scope(r, scope)
            and is_dead_entry(r, bre.GUARD_707_MIN_RETRIEVALS,
                              bre.GUARD_707_MIN_AGE_DAYS, today)]
    block["candidates"], block["kept"] = [], []
    if not dead:
        return block
    if not gate_box:
        gate_box.append(gate_loader())
    gate = gate_box[0]
    block["citation_scan"] = gate["why"]
    if not gate["ok"]:
        del block["candidates"], block["kept"]
        block["error"] = "citation scan not trusted (%s): keeps unknown" % gate["why"]
        return block
    for r in sorted(dead, key=lambda r: -((r.get("utilization") or {}).get("retrieval_count") or 0)):
        util = r.get("utilization") or {}
        row = {"id": r.get("id"), "category": r.get("category"),
               "text": (r.get(TEXT_FIELD[kind]) or "")[:TEXT_CHARS],
               "retrieval_count": util.get("retrieval_count", 0),
               "times_helpful": util.get("times_helpful", 0),
               "times_cited": util.get("times_cited", 0),
               "times_inferred_helpful": util.get("times_inferred_helpful", 0),
               "age_days": _age(r, today)}
        reasons = gate["keep"](r, today)
        if reasons:
            row["keep_reasons"] = reasons
            block["kept"].append(row)
        else:
            block["candidates"].append(row)
    return block


def signature_reasons(sig, session_count):
    stats = sig.get("outcome_stats") or {}
    acc, total = stats.get("accuracy"), stats.get("total") or 0
    rc = (sig.get("utilization") or {}).get("retrieval_count") or 0
    created_session = sig.get("created_session")
    reasons = []
    if acc is not None and acc < CONTRADICTED_ACCURACY and total >= CONTRADICTED_MIN_TOTAL:
        reasons.append("contradicted")
    if rc >= NOISE_MIN_RETRIEVALS and total < NOISE_MAX_TOTAL:
        reasons.append("noise")
    if (total == 0 and created_session is not None and session_count is not None
            and session_count - created_session >= STALE_SESSIONS):
        reasons.append("stale")
    return reasons


def signatures(runner, scope):
    records, block = read_active(runner, "signatures")
    if "error" in block:
        return block
    meta, err = read_json(runner, "aspirations-read.sh", "--meta")
    session_count = meta.get("session_count") if isinstance(meta, dict) else None
    if err or not isinstance(session_count, int):
        block["error"] = err or "aspirations-read.sh --meta carried no integer session_count"
        return block
    block["session_count"] = session_count
    block["candidates"] = []
    for s in records:
        reasons = signature_reasons(s, session_count) if in_scope(s, scope) else []
        if reasons:
            stats = s.get("outcome_stats") or {}
            block["candidates"].append({
                "id": s.get("id"), "text": (s.get("name") or "")[:TEXT_CHARS],
                "reasons": reasons, "accuracy": stats.get("accuracy"),
                "total": stats.get("total"),
                "retrieval_count": (s.get("utilization") or {}).get("retrieval_count"),
                "created_session": s.get("created_session")})
    return block


def _node_age(value, today):
    d = parse_created({"created": str(value)}) if value else None
    return None if d is None else (today - d).days


def experiences(runner, scope, today):
    data, err = read_json(runner, "experience-read.sh", "--least-retrieved",
                          str(EXPERIENCE_LIMIT))
    if err is None and not isinstance(data, list):
        err = "experience-read.sh --least-retrieved did not return a list"
    if err:
        return {"error": err}
    exps = [e for e in data if in_scope(e, scope)]
    block = {"read": len(exps), "unused": [], "tree_node_flags": [], "tree_nodes_unread": []}
    related = {}
    for e in exps:
        rc = (e.get("retrieval_stats") or {}).get("retrieval_count") or 0
        age = _age(e, today)
        if rc == 0 and age is not None and age > EXPERIENCE_AGE_DAYS:
            block["unused"].append(e.get("id"))
        for key in e.get("tree_nodes_related") or []:
            related.setdefault(key, []).append(e.get("id"))
    if not related:
        return block
    tree, err = read_json(runner, "tree-read.sh", "--summary")
    nodes = tree.get("nodes") if isinstance(tree, dict) else None
    if err or not isinstance(nodes, dict):
        block["error"] = err or "tree-read.sh --summary carried no nodes map"
        return block
    for key in sorted(related):
        last = (nodes.get(key) or {}).get("last_updated")
        age = _node_age(last, today)
        if age is None:
            block["tree_nodes_unread"].append(key)
        elif age > NODE_AGE_DAYS:
            block["tree_node_flags"].append({"key": key, "last_updated": last,
                                             "age_days": age, "experiences": related[key]})
    return block


def wm_scan(runner):
    """The every-20-goals memory-curation-scan slot, counts only. Advisory: a
    failed read is reported here and never fails the run."""
    data, err = read_json(runner, "wm-read.sh", WM_SLOT, "--json")
    if err:
        return {"error": err}
    if not isinstance(data, dict):
        return None
    out = {"scanned_at": data.get("scanned_at")}
    for store in ("reasoning-bank", "guardrails"):
        s = data.get(store) or {}
        out[store] = ({"error": s["error"]} if "error" in s else
                      {k: s.get(k) for k in ("zero_hit_high_exposure_count",
                                             "never_retrieved_count")})
    return out


def gather(kinds, scope, today, runner=run, gate_loader=load_gate):
    out = {"today": today.isoformat(), "scope": sorted(scope) if scope else None}
    gate_box = []
    for kind in kinds:
        if kind in ("guardrails", "rb"):
            out[kind] = dead_entries(runner, kind, today, scope, gate_box, gate_loader)
        elif kind == "signatures":
            out[kind] = signatures(runner, scope)
        else:
            out[kind] = experiences(runner, scope, today)
    if "guardrails" in kinds or "rb" in kinds:
        out["wm_scan"] = wm_scan(runner)
    return out


def _csv(text):
    return [t.strip() for t in (text or "").split(",") if t.strip()]


def main(argv=None, runner=run, gate_loader=load_gate, today=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--kinds", default=",".join(KINDS),
                   help="comma-separated subset of %s" % ",".join(KINDS))
    p.add_argument("--scope", default="",
                   help="comma-separated categories; records in other categories are skipped")
    args = p.parse_args(argv)
    kinds = _csv(args.kinds)
    bad = [k for k in kinds if k not in KINDS]
    if bad or not kinds:
        print("curation-candidates: unknown --kinds %s (expected %s)"
              % (",".join(bad) or "(empty)", ",".join(KINDS)), file=sys.stderr)
        return 2
    out = gather(kinds, set(_csv(args.scope)), today or date.today(), runner, gate_loader)
    print(json.dumps(out, indent=1, sort_keys=True))
    return 2 if any(isinstance(out[k], dict) and "error" in out[k] for k in kinds) else 0


if __name__ == "__main__":
    sys.exit(main())
