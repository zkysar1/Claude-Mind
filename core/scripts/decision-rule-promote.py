#!/usr/bin/env python3
"""decision-rule-promote.py -- promote mature Decision Rules to guardrails
(reflect-maintain curate-memory Step 2.5; criteria: core/config/conventions/decision-rules.md).

Step 2.5 had the model read every qualifying leaf, find its `## Decision Rules` sections,
skip marked rules, judge each rule's age, write a guardrail and edit a marker onto the rule
line by hand. The criteria are field tests, so this does the bookkeeping and leaves the
model one judgment: dropping a rule from the plan that is too vague to act on.

  --plan            list each eligible rule with its id (text; --json for one JSON object)
  --apply --ids A,B promote only those ids, which a plan run in this same call must list

A rule is eligible when ALL hold:
  node     the leaf has utility_ratio >= 0.5 AND retrieval_count >= 5 in the tree index
           (tree.get_all_leaves, the reader tree-read.sh --leaves serves);
  age      the node's front-matter `session:` stamp (last_update_trigger.session, the
           predicate tree-edit-since.py reads) names a session other than this one
           ($MIND_SID). Every rule in such a node was already there in that session and is
           still there now: 2+ sessions. A rule has no session of its own, so a node last
           stamped by this session, a node with no stamp, or an unset $MIND_SID is
           `age_unknown` and nothing in it is eligible;
  form     the rule reads `IF <condition> THEN <action>` (decision-rules.md);
  unmarked no line of the rule carries `[promoted: ...]`.
A rule is the "- " line and the lines indented under it, read with decision-rule-retire.py's
own grammar (_spans) and reader (_read), so this sees exactly the rules Step 2.55 retires.

--apply, per id: guardrails-add.sh with rule, category (the node key: the tree index has no
category field), trigger_condition (the IF clause) and source "auto-promoted from tree node
<key>"; then the marker " [promoted: <id>]" goes on the rule's first line, before a trailing
`— applied: N (date)` stamp, which decision-rules-increment.py and the coverage census only
read at the end of a line. The node write follows decision-rule-retire.py's: inside that
script's lock it re-reads the node, writes atomically and reads back; then the same two
front-matter stampers, then the store land with read-back. A refusal from the store (the
daemon's near-duplicate 409, which names nearest_id) is reported per row and never retried
under another wording; the rule stays unmarked. The tree-growth bound (_tree_growth_bound)
is not asked: the marker is about 24 bytes, once per rule, and a refused marker after the
guardrail landed would leave the rule unmarked, so every later pass would add it again.

Exit codes: 0 done (or a plan), 1 bad input (an id the plan does not list; nothing written),
2 the tree index is unreadable, 3 a row was refused by the store (its rule is unmarked),
5 a guardrail was written but its marker was not written or did not land (the message names
both; the guardrail is not lost).
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))

MIN_UTILITY, MIN_RETRIEVALS = 0.5, 5
EXIT_OK, EXIT_INPUT, EXIT_TREE, EXIT_REFUSED, EXIT_HALF = 0, 1, 2, 3, 5
MARK = re.compile(r"\[promoted:\s*([^\]\s]+)\s*\]")
MARK_STRIP = re.compile(r"\s*\[promoted:[^\]]*\]")
APPLIED = re.compile(r" — applied: \d+ \(\d{4}-\d{2}-\d{2}\)$")   # decision-rules-increment.py's
SUFFIX = re.compile(r"\s+—\s+(?:source|applied):.*?(?=\s+—\s+(?:source|applied):|$)")
IF_THEN = re.compile(r"^IF\s+(.+?)\s+THEN\s+\S")
SESSION = re.compile(r"^\s*session:\s*(\S+)\s*$", re.MULTILINE)   # tree-edit-since.py's _SESSION_RE


def load_retire():
    spec = importlib.util.spec_from_file_location("decision_rule_retire",
                                                  SCRIPTS / "decision-rule-retire.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def node_session(body: str):
    """The first `session:` in the front matter, or None."""
    if not body.startswith("---"):
        return None
    end = body.find("\n---", 3)
    m = SESSION.search(body[:end] if end != -1 else "")
    return m.group(1).strip("'\"") if m else None


def rule_id(key: str, first_line: str) -> str:
    """<node key>:<10 hex>, the same before and after an applied-counter bump or the marker."""
    norm = MARK_STRIP.sub("", APPLIED.sub("", first_line.rstrip())).strip()
    return f"{key}:{hashlib.sha1(norm.encode('utf-8')).hexdigest()[:10]}"


def rule_text(rule_lines) -> str:
    """The rule without its "- ", its source/applied suffixes and its line breaks."""
    parts = [SUFFIX.sub("", line.strip()) for line in rule_lines if line.strip()]
    parts[0] = parts[0][2:].strip()
    return " ".join(p for p in parts if p)


def with_marker(line: str, guard_id: str) -> str:
    line = line.rstrip()
    m = APPLIED.search(line)
    at = m.start() if m else len(line)
    return f"{line[:at]} [promoted: {guard_id}]{line[at:]}"


def qualifies(leaf) -> bool:
    try:
        return (float(leaf.get("utility_ratio")) >= MIN_UTILITY
                and int(leaf.get("retrieval_count") or 0) >= MIN_RETRIEVALS)
    except (TypeError, ValueError):
        return False


def scan(leaves, resolve, retire, sid):
    """{rows, marked, skipped, unreadable, leaves, qualifying}: rows are the eligible rules,
    marked maps an already-promoted rule's id to its guardrail id."""
    out = {"rows": [], "marked": {}, "skipped": Counter(), "unreadable": [],
           "leaves": len(leaves), "qualifying": 0}
    seen = set()
    for leaf in sorted(leaves, key=lambda n: str(n.get("key"))):
        if not qualifies(leaf):
            continue
        out["qualifying"] += 1
        key = str(leaf.get("key"))
        try:
            path = resolve(leaf["file"])
            body = retire._read(path)[0]
        except (KeyError, TypeError, OSError, UnicodeDecodeError) as e:
            out["unreadable"].append({"node": key, "error": f"{type(e).__name__}: {e}"})
            continue
        lines = body.split("\n")
        spans = retire._spans(lines) or []
        stamp = node_session(body)
        for i, j in spans:
            rid = rule_id(key, lines[i])
            marked = next((m.group(1) for m in map(MARK.search, lines[i:j]) if m), None)
            if marked:
                out["marked"][rid] = marked
                out["skipped"]["marked"] += 1
                continue
            text = rule_text(lines[i:j])
            cond = IF_THEN.match(text)
            if not cond:
                out["skipped"]["not_if_then"] += 1
            elif not sid or not stamp:
                out["skipped"]["age_unknown"] += 1
            elif stamp == sid:
                out["skipped"]["same_session"] += 1
            elif rid not in seen:
                seen.add(rid)
                out["rows"].append({
                    "id": rid, "node": key, "path": str(path),
                    "rule_first_line": lines[i].strip(), "rule": text,
                    "trigger_condition": cond.group(1).strip(),
                    "utility_ratio": float(leaf["utility_ratio"]),
                    "retrieval_count": int(leaf["retrieval_count"]),
                    "node_session": stamp, "age_source": "node-session"})
    return out


def print_plan(res, sid, as_json):
    if as_json:
        print(json.dumps({**{k: v for k, v in res.items() if k != "marked"},
                          "skipped": dict(res["skipped"]), "sid": sid or None,
                          "eligible": len(res["rows"])}, indent=2, ensure_ascii=False, sort_keys=True))
        return
    sk = res["skipped"]
    print(f"decision-rule-promote: {len(res['rows'])} eligible rule(s) in {res['qualifying']} "
          f"qualifying of {res['leaves']} leaves; skipped marked={sk['marked']} "
          f"same_session={sk['same_session']} age_unknown={sk['age_unknown']} "
          f"not_if_then={sk['not_if_then']}; unreadable={len(res['unreadable'])}")
    if not sid:
        print("MIND_SID is unset: no rule's age can be read, so nothing is eligible.")
    for u in res["unreadable"]:
        print(f"UNREADABLE {u['node']}: {u['error']}")
    for r in res["rows"]:
        print(f"{r['id']}\tur={r['utility_ratio']} rc={r['retrieval_count']}\t{r['rule'][:200]}")


def add_guardrail(record: dict):
    """guardrails-add.sh with the record on stdin: (rc, stdout, stderr)."""
    from _runtime_bash import bash_cmd  # guard-580: never a bare "bash"
    try:
        r = subprocess.run(bash_cmd("core/scripts/guardrails-add.sh"), input=json.dumps(record),
                           capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=180, cwd=str(SCRIPTS.parents[1]))
    except subprocess.TimeoutExpired:
        return 124, "", "guardrails-add.sh timed out after 180 s; the record may have landed"
    return r.returncode, r.stdout, r.stderr


def _refusal(err: str) -> str:
    for line in reversed(err.strip().splitlines()):
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if isinstance(d, dict) and d.get("error"):
            return f"{d['error']}" + (f" of {d['nearest_id']}" if d.get("nearest_id") else "")
    return err.strip()[-300:] or "no message"


def mark(path: Path, first_line: str, guard_id: str, *, retire, hold, stamp_text, stamp_file,
         land):
    """Put the marker on the rule's first line, as decision-rule-retire.py writes a node:
    `hold(path)` gives the lock the read and write happen in. (True, verdict) once it
    lands, else (False, why)."""
    try:
        with hold(path):
            body, crlf = retire._read(path)
            lines = body.split("\n")
            hit = next((i for i, j in retire._spans(lines) or []
                        if retire._same(lines[i], first_line)
                        and not any(MARK.search(x) for x in lines[i:j])), None)
            if hit is None:
                return False, "the rule changed or went away, or is already marked"
            lines[hit] = with_marker(lines[hit], guard_id)
            new_body = stamp_text("\n".join(lines))
            data = (new_body.replace("\n", "\r\n") if crlf else new_body).encode("utf-8")
            retire.write_atomic(path, data)
            if retire.long_path(path).read_bytes() != data:
                return False, "the node read back different bytes"
    except retire.NoLock as e:
        return False, str(e)
    stamp_file(path)
    after = retire.long_path(path).read_bytes()
    if f"[promoted: {guard_id}]" not in after.decode("utf-8"):
        return False, "the marker is not in the node after the stamp"
    verdict = land(path, after)
    return (True, verdict) if retire._landed(verdict) else (False, f"not landed: {verdict}")


def apply(ids, res, *, retire, add, hold, stamp_text, stamp_file, land, log=print) -> int:
    rows = {r["id"]: r for r in res["rows"]}
    unknown = [i for i in ids if i not in rows and i not in res["marked"]]
    for i in unknown:
        log(f"REFUSED: {i} is not an eligible rule in this plan")
    if unknown:
        log("Nothing was written. Run --plan again and pass ids it lists.")
        return EXIT_INPUT
    code = EXIT_OK
    for rid in dict.fromkeys(ids):
        if rid in res["marked"]:
            log(f"ALREADY PROMOTED {rid} -> {res['marked'][rid]}")
            continue
        r = rows[rid]
        record = {"rule": r["rule"], "category": r["node"],
                  "trigger_condition": r["trigger_condition"],
                  "source": f"auto-promoted from tree node {r['node']}"}
        rc, out, err = add(record)
        if rc != 0:
            log(f"REFUSED {rid} by the guardrail store (rc {rc}: {_refusal(err)}); rule left unmarked")
            code = max(code, EXIT_REFUSED)
            continue
        try:
            gid = str(json.loads(out)["id"])
        except (ValueError, KeyError, TypeError):
            log(f"HALF {rid}: guardrails-add.sh exited 0 but its record could not be read; "
                f"the rule is unmarked. Output: {out.strip()[-300:]}")
            code = EXIT_HALF
            continue
        ok, why = mark(Path(r["path"]), r["rule_first_line"], gid, retire=retire, hold=hold,
                       stamp_text=stamp_text, stamp_file=stamp_file, land=land)
        if ok:
            log(f"DECISION RULE PROMOTED: {r['rule'][:80]} -> {gid} ({why})")
        else:
            log(f"HALF {rid}: {gid} was written but its rule is not marked ({why}). Its marker "
                f"is ` [promoted: {gid}]` on: {r['rule_first_line'][:160]}")
            code = EXIT_HALF
    return code


def _plain(p) -> Path:
    """decision-rule-retire.py main's long-path strip: the store and lock keys need the plain path."""
    s = str(p)
    return Path("\\\\" + s[8:] if s.startswith("\\\\?\\UNC\\")
                else s[4:] if s.startswith("\\\\?\\") else s)


def main(argv=None) -> int:
    from _stdio import reconfigure_stdio
    reconfigure_stdio()
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--plan", action="store_true", help="list eligible rules, write nothing")
    mode.add_argument("--apply", action="store_true", help="promote the rules named by --ids")
    ap.add_argument("--ids", default="", help="comma-separated ids from --plan (with --apply)")
    ap.add_argument("--json", action="store_true", help="--plan as one JSON object")
    args = ap.parse_args(argv)
    ids = [i.strip() for i in args.ids.split(",") if i.strip()]
    if args.apply and not ids:
        print("REFUSED: --apply needs --ids from a --plan run", file=sys.stderr)
        return EXIT_INPUT
    try:
        import tree
        leaves = tree.get_all_leaves(tree.read_tree())
    except (SystemExit, Exception) as e:  # noqa: BLE001 - read_tree exits on a missing index
        print(f"UNREADABLE: the tree index could not be read ({type(e).__name__}: {e})",
              file=sys.stderr)
        return EXIT_TREE
    retire = load_retire()
    sid = os.environ.get("MIND_SID", "").strip()
    res = scan(leaves, lambda f: _plain(tree.resolve_node_path(f)), retire, sid)
    if args.plan:
        print_plan(res, sid, args.json)
        return EXIT_OK
    from _store_land import land
    stamp_text, stamp_file = retire._stampers()
    return apply(ids, res, retire=retire, add=add_guardrail,
                 hold=lambda p: retire.file_lock(retire.lock_path(p)),
                 stamp_text=stamp_text, stamp_file=stamp_file, land=land)


if __name__ == "__main__":
    sys.exit(main())
