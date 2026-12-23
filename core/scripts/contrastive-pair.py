#!/usr/bin/env python3
"""contrastive-pair — find hypothesis reflection Step 2.6's CONFIRMED/CORRECTED pair in one call.

reflect-modes/outcome-hypothesis-1.md Step 2.6 had the model read
`pipeline-read.sh --stage resolved` and `pipeline-read.sh --stage archived`
(archived is far past 1 MB, more than a REPL keeps), find the most recent
CONFIRMED and the most recent CORRECTED in the hypothesis's category over the
union of both stages, then read the active reasoning bank to see whether that
pair was already extracted. A filter and a max over a store the model cannot
hold whole.

  contrastive-pair.sh (--hypothesis <id> | --category <c>) [--json]

  1. Reads both stages and de-duplicates on id, the archive copy winning (the
     rule pipeline.py compute_meta uses).
  2. With --hypothesis, that record is one side: the other is the newest record
     in its category with the opposite outcome (by outcome_date, then
     formed_date). With --category, the newest CONFIRMED against the newest
     CORRECTED. EXPIRED and UNRESOLVABLE are never a side.
  3. Looks for an active reasoning-bank entry tagged `contrastive` whose
     confirmed_source and corrected_source name the same two ids (each field
     holds one id, or a list of ids for a census entry).
  4. Prints `pair: CONFIRMED <id> (<date>) vs CORRECTED <id> (<date>) in <cat>;
     not paired before`, `no pair: ...` or `already paired: <rb-id>`, then the
     JSON (verdict, confirmed, corrected with their abc_chain, n_resolved,
     n_archived, n_in_category).

Read-only. Exits 0, or 2 when a stage or the hypothesis is unreadable: a partial
read never prints "no pair". The comparison and the lesson stay with the model.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

TIMEOUT = 300
SIDES = ("CONFIRMED", "CORRECTED")


def _run(script, *args):
    from _runtime_bash import bash_cmd  # guard-580: never a bare "bash"
    p = subprocess.run(bash_cmd(SCRIPT_DIR / script, *args), capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=TIMEOUT)
    return p.returncode, p.stdout, p.stderr


def _rows(text):
    """A list of records from a reader's JSON (a list, or a dict holding one)."""
    try:
        data = json.loads((text or "").strip() or "null")
    except ValueError:
        return None
    if isinstance(data, dict):
        for k in ("records", "hypotheses", "items", "results"):
            if isinstance(data.get(k), list):
                data = data[k]
                break
    if not isinstance(data, list):
        return None
    return [r for r in data if isinstance(r, dict)]


def read_stage(stage, run=_run):
    rc, out, err = run("pipeline-read.sh", "--stage", stage)
    rows = _rows(out) if rc == 0 else None
    if rows is None:
        raise OSError("pipeline-read --stage %s unreadable: %s" % (stage, (err or out).strip()[-200:] or "rc %d" % rc))
    return rows


def union(resolved, archived):
    by_id, order = {}, []
    for r in list(resolved) + list(archived):  # archive last, so its copy wins
        rid = r.get("id")
        if not rid:
            continue
        if rid not in by_id:
            order.append(rid)
        by_id[rid] = r
    return [by_id[i] for i in order]


def _key(r):
    return (str(r.get("outcome_date") or ""), str(r.get("formed_date") or ""), str(r.get("id") or ""))


def newest(records, category, outcome, exclude=None):
    pool = [r for r in records if r.get("category") == category and r.get("outcome") == outcome
            and r.get("id") != exclude]
    return max(pool, key=_key) if pool else None


def _ids(v):
    """The ids one source field of a contrast entry names: one id (a pair) or a list of ids (a census entry)."""
    if isinstance(v, (list, tuple, set, frozenset)):
        return {str(x) for x in v if x is not None}
    return set() if v is None else {str(v)}


def already_paired(a, b, run=_run):
    rc, out, _err = run("reasoning-bank-read.sh", "--tag", "contrastive")
    for e in (_rows(out) or []) if rc == 0 else []:
        if e.get("status") not in (None, "active"):
            continue
        conf, corr = _ids(e.get("confirmed_source")), _ids(e.get("corrected_source"))
        if (a in conf and b in corr) or (b in conf and a in corr):
            return e.get("id") or "?"
    return None


def _side(r):
    return {"id": r.get("id"), "outcome": r.get("outcome"), "outcome_date": r.get("outcome_date"),
            "formed_date": r.get("formed_date"), "title": r.get("title"), "abc_chain": r.get("abc_chain")}


def find(hypothesis=None, category=None, run=_run):
    try:
        resolved = read_stage("resolved", run)
        archived = read_stage("archived", run)
    except OSError as exc:
        return 2, {"error": str(exc)}
    records = union(resolved, archived)
    out = {"n_resolved": len(resolved), "n_archived": len(archived)}
    if hypothesis:
        me = next((r for r in records if r.get("id") == hypothesis), None)
        if me is None:
            rc, text, _err = run("pipeline-read.sh", "--id", hypothesis)
            try:
                me = json.loads(text) if rc == 0 else None
            except ValueError:
                me = None
            if not isinstance(me, dict) or me.get("error"):
                return 2, dict(out, error="hypothesis %s unreadable" % hypothesis)
        category = me.get("category")
        if me.get("outcome") not in SIDES:
            return 0, dict(out, verdict="no_pair", category=category,
                           reason="outcome %r is never a side of a pair" % me.get("outcome"))
        other = newest(records, category, SIDES[1 - SIDES.index(me["outcome"])], exclude=hypothesis)
        sides = {me["outcome"]: me}
        if other:
            sides[other["outcome"]] = other
    else:
        sides = {o: r for o in SIDES for r in [newest(records, category, o)] if r}
    out["category"] = category
    out["n_in_category"] = sum(1 for r in records if r.get("category") == category and r.get("outcome") in SIDES)
    if len(sides) < 2:
        have = next(iter(sides), None)
        return 0, dict(out, verdict="no_pair",
                       reason="every scored record in this category is %s" % have if have
                       else "no scored record in this category")
    c, k = sides["CONFIRMED"], sides["CORRECTED"]
    out.update(confirmed=_side(c), corrected=_side(k))
    rb = already_paired(c.get("id"), k.get("id"), run)
    out["verdict"] = "already_paired" if rb else "pair"
    if rb:
        out["rb_id"] = rb
    return 0, out


def summary(out):
    if "error" in out:
        return "contrastive-pair: %s (no verdict)" % out["error"]
    n = "n_resolved=%d, n_archived=%d" % (out["n_resolved"], out["n_archived"])
    if out["verdict"] == "no_pair":
        return "no pair in %s: %s (%s)" % (out.get("category"), out["reason"], n)
    c, k = out["confirmed"], out["corrected"]
    head = "CONFIRMED %s (%s) vs CORRECTED %s (%s) in %s" % (
        c["id"], c["outcome_date"], k["id"], k["outcome_date"], out["category"])
    if out["verdict"] == "already_paired":
        return "already paired: %s — %s (%s)" % (out["rb_id"], head, n)
    return "pair: %s; not paired before (%s)" % (head, n)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--hypothesis")
    g.add_argument("--category")
    ap.add_argument("--json", action="store_true", help="print only the JSON")
    a = ap.parse_args(argv)
    rc, out = find(a.hypothesis, a.category)
    if not a.json:
        print(summary(out))
    print(json.dumps(out, ensure_ascii=False))
    return rc


if __name__ == "__main__":
    sys.exit(main())
