#!/usr/bin/env python3
"""Bump `retrieval_count` on every tree node a goal loaded, in one tree write.

The execute digest's Intelligent Retrieval Step 3 (and Step 5's extra reads)
had the model run `tree-update.sh --increment <key> retrieval_count` once per
node it read. Each call is its own daemon write: one locked rewrite of
`_tree.yaml` and a whole node echoed back as indented JSON. The daemon's
`batch` op already applies a list of increments under one lock and one rewrite,
with the same `_apply_increment` the single op uses (`tree_write.py`, the
`batch` branch). This script sends that batch once, through the same wrapper
(`tree-update.sh --batch`), so the write keeps the daemon's lock, validation
and history snapshot. It never writes `_tree.yaml` itself.

ONE UNKNOWN KEY MUST NOT STOP THE OTHERS. Each per-node call was independent;
a batch is refused whole when any op names a missing node (404
`node_not_found`, "operation <i> references non-existent node <key>", checked
before any mutation, so nothing was written). That key moves to `not_found` and
the rest are sent again, at most once per dropped key. A refusal whose
operation index does not name a key this script sent is not guessed at: it is
reported as `refused`.

NO KEY IS REPORTED BUMPED WITHOUT ITS NEW COUNT IN THE REPLY. Exit codes:

  0  every key bumped (`bumped` maps key -> new retrieval_count)
  3  some keys `not_found`; every other key bumped and listed
  1  `refused`: the wrapper exited non-zero for another reason; `stderr`
     carries its stderr verbatim and no key is listed as bumped
  4  `unknown`: the reply could not be read (not JSON, a sent key missing from
     it, no count) or the call itself failed; the batch may have landed, so do
     not resend it; no key is listed as bumped
  2  bad arguments

Usage:
  bash core/scripts/tree-retrieval-bump.sh --keys k1,k2,k3
"""
import argparse
import json
import os
import re
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from _runtime_bash import bash_cmd  # noqa: E402  (guard-580)
from _stdio import reconfigure_stdio  # noqa: E402

SCRIPTS = os.path.dirname(os.path.abspath(__file__))
FIELD = "retrieval_count"
_NOT_FOUND = re.compile(r"operation (\d+) references non-existent node (.+)$")


def _run(argv, stdin):
    # The wrapper prints UTF-8 with node summaries unescaped; a box whose locale is not UTF-8
    # must not fail to read the reply to a batch that has landed.
    p = subprocess.run(argv, input=stdin, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=120)
    return p.returncode, p.stdout, p.stderr


def parse_keys(text):
    """Comma-separated keys, stripped, empties dropped, first occurrence kept."""
    seen = []
    for part in (text or "").split(","):
        k = part.strip()
        if k and k not in seen:
            seen.append(k)
    return seen


def _error_objects(stderr):
    """Every JSON object with an `error` key the wrapper printed to stderr."""
    out = []
    for line in (stderr or "").splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if isinstance(obj, dict) and "error" in obj:
            out.append(obj)
    return out


def missing_key(stderr, sent):
    """The sent key a `node_not_found` refusal names, or None.

    The daemon names the operation by its index in the batch and the key by
    its repr; both must agree with what was sent before a key is dropped.
    """
    for obj in _error_objects(stderr):
        if obj.get("error") != "node_not_found":
            continue
        m = _NOT_FOUND.search(str(obj.get("detail") or ""))
        if not m:
            continue
        i = int(m.group(1))
        if 0 <= i < len(sent) and m.group(2).strip() == repr(sent[i]):
            return sent[i]
    return None


def read_counts(stdout, sent):
    """{key: new count} for every sent key, or None when the reply is unreadable."""
    try:
        reply = json.loads(stdout)
    except (TypeError, ValueError):
        return None
    if isinstance(reply, dict):  # batch with propagate ops; none are sent here
        reply = reply.get("updated_nodes")
    if not isinstance(reply, list):
        return None
    counts = {}
    for node in reply:
        if isinstance(node, dict) and node.get("key") in sent:
            v = node.get(FIELD)
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                counts[node["key"]] = v
    if set(counts) != set(sent):
        return None
    return counts


def bump(keys, runner=_run):
    """(exit code, result dict) after sending the keys' increments as batches."""
    pending = list(keys)
    not_found = []
    result = {"bumped": {}, "not_found": not_found}
    while pending:
        body = json.dumps({"operations": [
            {"op": "increment", "key": k, "field": FIELD} for k in pending]})
        try:
            rc, out, err = runner(
                bash_cmd(os.path.join(SCRIPTS, "tree-update.sh"), "--batch"),
                body)
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            result.update(result="unknown", sent=pending,
                          detail="call failed: %s" % exc)
            return 4, result
        if rc != 0:
            gone = missing_key(err, pending)
            if gone is not None:
                not_found.append(gone)
                pending.remove(gone)
                continue
            result.update(result="refused", sent=pending, rc=rc,
                          stderr=err or "")
            return 1, result
        counts = read_counts(out, pending)
        if counts is None:
            result.update(result="unknown", sent=pending,
                          detail="reply unreadable or missing a sent key's "
                                 "count; the batch may have landed")
            return 4, result
        result["bumped"] = {k: counts[k] for k in pending}
        break
    result["result"] = "partial" if not_found else "ok"
    return (3 if not_found else 0), result


def main(argv=None, runner=_run):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--keys", required=True,
                    help="comma-separated node keys the goal loaded")
    args = ap.parse_args(argv)
    keys = parse_keys(args.keys)
    if not keys:
        code, result = 0, {"result": "ok", "bumped": {}, "not_found": []}
    else:
        code, result = bump(keys, runner)
    print(json.dumps(result, sort_keys=True, ensure_ascii=False))
    return code


if __name__ == "__main__":
    reconfigure_stdio()
    sys.exit(main())
