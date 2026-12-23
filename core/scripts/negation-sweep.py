#!/usr/bin/env python3
"""Run every search surface of the exhaustive-search protocol in one read-only call.

core/config/conventions/exhaustive-search-before-negation.md asks for a fixed
fan-out before any "isn't built / doesn't exist / nothing invokes X / no prior
decision" claim: three or more tree queries, one blended read of the adjacent
stores, the codebase and world conventions, the goal queue, the test tree, the
per-goal evidence directories and the peer worlds. Typed by hand that is 8 to 11
calls, and its goal-queue step was an inline program over aspirations.jsonl that
the store-write guard refuses (g-115-15057). This runs them all.

  tree           tree-find-node.sh --text <term> --top N, once per --term
  adjacent       retrieve.sh --category "<terms>" --depth shallow --read-only:
                 reasoning_bank, guardrails, pattern_signatures, experiences
  code           grep over .claude/skills, core/config and core/scripts
  conventions    grep over world/conventions
  goal_queue     aspirations-query.sh --title-contains and --description-contains,
                 per noun, every status, both queues (step 6: the invocation or the
                 decision lives in a goal's description)
  tests          grep over core/scripts/tests, mind_api/tests, core/tests/gates (step 7)
  audit_reports  grep over world/audit-reports, *.py and *.sh only (step 8)
  peer           peer-retrieve.sh --json "<first term>" (step 5)

Each surface is "hit", "empty" or "blind". A failed call, an unparseable reply or
a missing directory is "blind", never "empty" (verify-before-assuming rule 4: a
silent failure is zero signals). The peer surface is "partial" when any world
could not be fully read; only "empty" at complete licenses a negative there.

--term phrases go to the tree, adjacent and peer surfaces; --noun words (the
defect's, store's or field's own vocabulary, never a goal id) go to the greps and
the goal queue, and default to the terms. Prints JSON with tiers_used and
queries_count for exhaustive-search-gate.py, and negative_licensed: true only
when every surface came back empty and none was blind. Reading hit nodes in full
and judging what a hit means stay with the model. Exit 0 always (it is a probe);
2 on bad arguments.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parent.parent
sys.path.insert(0, str(SCRIPT_DIR))

CODE_DIRS = (".claude/skills", "core/config", "core/scripts")
TEST_DIRS = ("core/scripts/tests", "mind_api/tests", "core/tests/gates")
GOAL_STATUSES = "pending,in-progress,blocked,candidate,completed,skipped,expired,decomposed,superseded"
ADJACENT_KEYS = ("reasoning_bank", "guardrails", "pattern_signatures", "experiences")


def _run(argv, script=False, timeout=180):
    if script:
        from _runtime_bash import bash_cmd  # guard-580: never a bare "bash"
        argv = bash_cmd(SCRIPT_DIR / argv[0], *argv[1:])
    try:
        proc = subprocess.run(argv, cwd=str(PROJECT_ROOT), capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as e:
        return None, "", str(e)
    return proc.returncode, proc.stdout, proc.stderr


def _json(out):
    try:
        return json.loads(out or "")
    except ValueError:
        return None


def tree(run, terms, top):
    hits, blind = {}, []
    for t in terms:
        rc, out, err = run(["tree-find-node.sh", "--text", t, "--top", str(top)], script=True)
        data = _json(out) if rc == 0 else None
        rows = data if isinstance(data, list) else (data or {}).get("results") if isinstance(data, dict) else None
        if not isinstance(rows, list):
            blind.append(f"{t}: rc={rc} {(err or '').strip()[:80]}")
            continue
        for r in rows:
            if isinstance(r, dict) and r.get("key"):
                hits.setdefault(r["key"], {"key": r["key"], "file": r.get("file", ""), "score": r.get("score")})
    status = "blind" if blind and not hits else ("hit" if hits else "empty")
    return {"status": status, "queries": len(terms), "hits": list(hits.values()), "blind": blind}


def adjacent(run, terms):
    rc, out, err = run(["retrieve.sh", "--category", " ".join(terms), "--depth", "shallow", "--read-only"], script=True)
    data = _json(out) if rc == 0 else None
    if not isinstance(data, dict):
        return {"status": "blind", "error": f"retrieve.sh rc={rc}: {(err or '').strip()[:120]}"}
    res = {k: data.get(k) or [] for k in ADJACENT_KEYS}
    ids = {k: [(e.get("id") if isinstance(e, dict) else e) for e in v][:10] for k, v in res.items()}
    return {"status": "hit" if any(res.values()) else "empty", **ids}


def grep(run, nouns, dirs, root, includes=()):
    present = [d for d in dirs if (Path(root) / d).is_dir()]
    if not present:
        return {"status": "blind", "error": "no searchable directory: " + ", ".join(dirs)}
    argv = ["grep", "-rIl", "-F"] + [f"--include={g}" for g in includes]
    for n in nouns:
        argv += ["-e", n]
    rc, out, err = run(argv + [str(Path(root) / d) for d in present])
    if rc not in (0, 1):
        return {"status": "blind", "error": f"grep rc={rc}: {(err or '').strip()[:120]}"}
    paths = sorted({os.path.relpath(p, root) for p in (out or "").splitlines() if p.strip()})
    res = {"status": "hit" if paths else "empty", "paths": paths[:25], "count": len(paths)}
    missing = [d for d in dirs if d not in present]
    if missing:
        res["not_present"] = missing
    return res


def goal_queue(run, nouns):
    goals, blind = {}, []
    for n in nouns:
        for flag in ("--title-contains", "--description-contains"):
            rc, out, err = run(["aspirations-query.sh", "--goal-status", GOAL_STATUSES, flag, n], script=True)
            rows = _json(out) if rc == 0 else None
            if not isinstance(rows, list):
                blind.append(f"{flag} {n}: rc={rc} {(err or '').strip()[:80]}")
                continue
            for g in rows:
                gid = isinstance(g, dict) and (g.get("id") or g.get("goal_id"))
                if gid:
                    goals.setdefault(gid, {"goal_id": gid, "source": g.get("source"), "status": g.get("status"),
                                           "title": str(g.get("title") or "")[:90]})
    status = "hit" if goals else ("blind" if blind else "empty")
    return {"status": status, "goals": list(goals.values())[:25], "blind": blind}


def peer(run, query):
    rc, out, err = run(["peer-retrieve.sh", "--json", query], script=True)
    data = _json(out)
    if not isinstance(data, dict):
        return {"status": "blind", "rc": rc, "error": (err or "").strip()[:120]}
    worlds = [w for w in data.get("worlds") or [] if isinstance(w, dict)]
    if any(w.get("role") == "peer" and w.get("status") == "hit" for w in worlds):
        status = "hit"
    elif data.get("verdict") != "complete" or rc == 3:
        status = "partial"
    else:
        status = "empty"
    return {"status": status, "rc": rc, "partial_envs": data.get("partial_envs") or [],
            "hit_envs": [w.get("env_id") for w in worlds if w.get("status") == "hit"]}


def sweep(terms, nouns=None, top=3, run=None, world_dir=None, project_root=PROJECT_ROOT, with_peer=True):
    run = run or _run
    terms = [t for t in (terms or []) if str(t).strip()]
    if not terms:
        raise ValueError("give at least one --term")
    nouns = [n for n in (nouns or terms) if str(n).strip()]
    if world_dir is None:
        from _paths import WORLD_DIR
        world_dir = WORLD_DIR
    s = {"tree": tree(run, terms, top), "adjacent": adjacent(run, terms),
         "code": grep(run, nouns, CODE_DIRS, project_root),
         "conventions": grep(run, nouns, ("conventions",), world_dir) if world_dir else {"status": "blind", "error": "WORLD_DIR unresolved"},
         "goal_queue": goal_queue(run, nouns),
         "tests": grep(run, nouns, TEST_DIRS, project_root),
         "audit_reports": (grep(run, nouns, ("audit-reports",), world_dir, ("*.py", "*.sh")) if world_dir
                           else {"status": "blind", "error": "WORLD_DIR unresolved"})}
    if with_peer:
        s["peer"] = peer(run, terms[0])
    tiers = []
    if s["tree"]["status"] != "blind":
        tiers.append("tree")
    if s["adjacent"]["status"] != "blind":
        tiers.append("adjacent")
    if any(s[k]["status"] != "blind" for k in ("code", "conventions", "goal_queue", "tests", "audit_reports")):
        tiers.append("codebase")
    blind = [k for k, v in s.items() if v["status"] in ("blind", "partial")]
    queries = len(terms) + 1 + 4 + 2 * len(nouns) + (1 if with_peer else 0)
    return {"terms": terms, "nouns": nouns, "surfaces": s, "tiers_used": ",".join(tiers),
            "queries_count": queries, "blind_surfaces": blind,
            "negative_licensed": not blind and all(v["status"] == "empty" for v in s.values()),
            "advice": [] if len(terms) >= 3 else ["fewer than 3 tree phrasings: add rephrasings (step 1)"]}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--term", action="append", default=[], help="a phrasing of the concept (give 3 or more)")
    ap.add_argument("--noun", action="append", default=[], help="defect, store or field vocabulary for the greps")
    ap.add_argument("--top", type=int, default=3)
    ap.add_argument("--no-peer", action="store_true")
    a = ap.parse_args(argv)
    try:
        res = sweep(a.term, a.noun or None, a.top, with_peer=not a.no_peer)
    except ValueError as e:
        print(json.dumps({"error": str(e)}))
        return 2
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
