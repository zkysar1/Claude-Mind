#!/usr/bin/env python3
"""experience-ref-resolve — find an experience record in its owner's store, in one call.

The pipeline is world state, but `experience-read.sh --id` reads only the
BOUND agent's store. A hypothesis record's `experience_ref` usually points into
another agent's store (measured 2026-08-08: 43 of 46 refs unresolvable from the
reflecting agent's binding), and a miss in the wrong store returns the same
rc and JSON as "no record". reflect-modes/outcome-hypothesis-1.md Step 1 had the
model walk a candidate chain by hand (the former, then `resolved_by`, then
itself), then sweep the team-state roster; replay Step 2 did only the bare read.

  experience-ref-resolve.sh (--ref <exp-id> | --hypothesis <pipeline-id>) [--json | --with-record]

  1. With --hypothesis, reads the record (pipeline-read.sh --id) for
     `experience_ref` (unless --ref is given), `agent`, `author` and
     `resolved_by`.
  2. Tries, in order: the former (`agent` or `author`), `resolved_by`, the bound
     agent, then every `agent_status` key from team-state not yet tried. Each
     try is one `experience-read.sh --id` with MIND_AGENT set in the child's
     environment only. The read endpoint writes nothing (no retrieval_stats
     bump), so probing another agent's store is safe.
  3. Prints `found in <agent> (tried: ...) — content_path <path>` or
     `NOT FOUND in N stores (...)`, then the JSON:
     {found, owner, tried, record, content_path, provenance_missing}.
     provenance_missing is true when only the roster sweep found it: the
     record's provenance fields need backfilling.
  4. --with-record (needs --hypothesis) first prints `=== pipeline record <id> ===`
     and pipeline-read.sh's own stdout for the record (its stderr goes to stderr),
     so a caller that needs the record makes no second read. An unreadable record
     prints `=== pipeline record <id> NOT READ: <reason> ===` instead, never an
     empty record, then the usual unreadable line, and exits 2.

Always exits 0, except 2 for bad arguments or an unreadable hypothesis record.
Reading the content file and judging the antecedent stay with the model.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

TIMEOUT = 120


def _run(script, *args, env=None):
    from _runtime_bash import bash_cmd  # guard-580: never a bare "bash"
    p = subprocess.run(bash_cmd(SCRIPT_DIR / script, *args), capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=TIMEOUT, env=env)
    return p.returncode, p.stdout, p.stderr


def _json(text):
    try:
        return json.loads((text or "").strip() or "null")
    except ValueError:
        return None


def bound_agent():
    return os.environ.get("MIND_AGENT") or os.environ.get("MIND_AGENT") or None


def read_in(agent, ref, run=_run):
    """The record from `agent`'s store, or None. The parent environment is never changed."""
    env = {**os.environ, "MIND_AGENT": agent, "MIND_AGENT": agent}
    rc, out, _err = run("experience-read.sh", "--id", ref, env=env)
    rec = _json(out)
    if rc != 0 or not isinstance(rec, dict) or rec.get("error"):
        return None
    return rec


def roster(run=_run):
    rc, out, _err = run("team-state-read.sh", "--field", "agent_status", "--json")
    data = _json(out) if rc == 0 else None
    return sorted(k for k in data if isinstance(k, str)) if isinstance(data, dict) else []


def read_hypothesis(hypothesis, run=_run):
    """(record or None, pipeline-read stdout, its stderr, why unreadable or None)."""
    rc, out, err = run("pipeline-read.sh", "--id", hypothesis)
    rec = _json(out) if rc == 0 else None
    if not isinstance(rec, dict) or rec.get("error"):
        return None, out, err, (
            (rec or {}).get("error") if isinstance(rec, dict) else (err or out).strip()[-200:])
    return rec, out, err, None


def record_block(hypothesis, read):
    rec, out, _err, why = read
    if rec is None:
        return "=== pipeline record %s NOT READ: %s ===" % (
            hypothesis, why or "pipeline-read.sh printed nothing")
    return "=== pipeline record %s ===\n%s" % (hypothesis, out.strip())


def resolve(ref=None, hypothesis=None, run=_run, me=None, read=None):
    rec = {}
    if hypothesis:
        rec, _out, _err, why = read if read is not None else read_hypothesis(hypothesis, run)
        if rec is None:
            return 2, {"error": "hypothesis %s unreadable: %s" % (hypothesis, why)}
        ref = ref or rec.get("experience_ref")
        if not ref:
            return 0, {"found": False, "ref": None, "tried": [], "note": "the record has no experience_ref"}
    me = me if me is not None else bound_agent()
    named = []
    for c in (rec.get("agent") or rec.get("author"), rec.get("resolved_by"), me):
        if c and c not in named:
            named.append(c)
    tried = []
    for c in named:
        tried.append(c)
        hit = read_in(c, ref, run)
        if hit is not None:
            return 0, _found(ref, c, tried, hit, False)
    for c in roster(run):
        if c in tried:
            continue
        tried.append(c)
        hit = read_in(c, ref, run)
        if hit is not None:
            return 0, _found(ref, c, tried, hit, True)
    return 0, {"found": False, "ref": ref, "owner": None, "tried": tried,
               "record": None, "content_path": None, "provenance_missing": False}


def _found(ref, owner, tried, rec, swept):
    return {"found": True, "ref": ref, "owner": owner, "tried": tried, "record": rec,
            "content_path": rec.get("content_path"), "provenance_missing": swept}


def summary(out):
    if "error" in out:
        return "experience-ref-resolve: %s" % out["error"]
    if out.get("note"):
        return "experience-ref-resolve: %s" % out["note"]
    tried = ", ".join(out["tried"]) or "none"
    if out["found"]:
        line = "found in %s (tried: %s) — content_path %s" % (out["owner"], tried, out["content_path"])
        return line + ("; provenance fields missing on the record" if out["provenance_missing"] else "")
    return "NOT FOUND in %d stores (%s)" % (len(out["tried"]), tried)


def main(argv=None, run=_run):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--ref")
    ap.add_argument("--hypothesis")
    ap.add_argument("--json", action="store_true", help="print only the JSON")
    ap.add_argument("--with-record", action="store_true",
                    help="print the hypothesis's pipeline record first")
    a = ap.parse_args(argv)
    if not (a.ref or a.hypothesis):
        ap.error("give --ref or --hypothesis")
    if a.with_record and (a.json or not a.hypothesis):
        ap.error("--with-record needs --hypothesis and cannot be used with --json")
    read = None
    if a.with_record:
        read = read_hypothesis(a.hypothesis, run)
        print(record_block(a.hypothesis, read), flush=True)
        if read[0] is not None and read[2]:
            sys.stderr.write(read[2])
    rc, out = resolve(a.ref, a.hypothesis, run=run, read=read)
    if not a.json:
        print(summary(out))
    print(json.dumps(out, ensure_ascii=False))
    return rc


if __name__ == "__main__":
    sys.exit(main())
