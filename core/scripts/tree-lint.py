#!/usr/bin/env python3
"""Tree health lint for /reflect --full-cycle Step 7, in one call.

Step 7 had the model dump the whole _tree.yaml index twice (once for staleness,
once for the entity index), read core/config/tree.yaml for K_max, read the
knowledge_debt slot and its cap, and then hand-build up to five wm-append rows
and one tree-update call per over-wide node. This script reads the index once,
does the counting, and prints one JSON object. Without --apply it only reads.

Usage:
    tree-lint.sh [--apply] [--top 5]

What it counts, and the measured mistakes each rule guards against:
  - Staleness reads _tree.yaml, never `tree-read.sh --summary`: --summary does
    not carry retrieval_count, so a lint driven off it reports zero stale nodes
    on a tree where the true answer was 779 (g-115-4110, 2026-07-30).
  - `nodes` is a DICT (key -> node object), not a list. Iterating it as a list
    yields the keys, so every retrieval_count reads absent and the lint reports
    "present on 0 of 1407", the same structural zero one layer down (2026-08-16).
    `rc_present` counts the nodes that carry the field, so that zero is visible.
  - stale = retrieval_count > 10 and more than 14 days since last_updated; `hi`
    is retrieval_count > 10. A node whose last_updated does not parse is not
    counted stale and is counted in `hi_undated` instead.
  - BOUND THE OUTPUT: about 980 nodes match at real numbers, so only the top N
    (default 5) by retrieval_count are listed and flagged; the full count is
    printed beside them.
  - entity_index is printed with the entities that name two or more nodes
    (`xref_candidates`). It has been empty since 2026-08-16 (0 entries, 0
    cross_references against 1407 nodes), so expect none: that means the
    sub-step is inert, not that no entities are shared. Adding a "See also"
    link stays with the model.
  - K_max is NESTED at config.K_max, read through tree.py's override-aware
    reader (meta/config-overrides.yaml over core/config/tree.yaml). A node with
    more than K_max * 2 children is listed in `wide`.

--apply makes the writes the step made by hand, through the same wrappers with
the same arguments:
  - knowledge_debt: the cap is core/config/memory-pipeline.yaml
    working_memory_pruning.array_limits.knowledge_debt (NESTED; a top-level
    array_limits lookup returns nothing, 2026-09-29). An append into a FULL slot
    silently evicts the oldest unflagged entry whatever its priority: 5 appends
    into a 15/15 slot once evicted a HIGH debt and a hand-written contradiction
    to make room for lint flags this step regenerates every fire (guard-7307).
    So free = cap - len(`wm-read.sh knowledge_debt --json`), and nothing is
    appended when free is 0 or cannot be read. Each top-N node is one
        echo '<row>' | wm-append.sh knowledge_debt
    with the row {node_key, reason: "stale-high-retrieval", retrieval_count,
    days_since_update, total_stale_at_scan, priority: "MEDIUM"}.
    wm-append already UPSERTS knowledge_debt by node_key (wm.py, pinned by
    test_knowledge_debt_upsert.py): the new row REPLACES the one that is there.
    So this step renews only its own rows, in place and with no free slot
    (`refreshed`); a node that carries another writer's debt is left as it is
    (`already_owed`, guard-7585: a HIGH hand-written contradiction would become
    a MEDIUM stale flag that any later edit closes); a new node uses one free
    slot (`flagged`); new nodes past the free slots go to `skipped_full`.
  - wide nodes: `tree-update.sh --set <key> growth_state ready_to_decompose` on
    each, as the step did. (tree-growth-check.py notes that no reader acts on
    this field; dropping the write is a separate decision.)

Output keys: nodes, interior, leaves, by_depth, rc_present, hi, hi_undated,
stale, top [{key, retrieval_count, days_since_update}], entity_index,
xref_candidate_count, xref_candidates [{entity, nodes}] (first 20), k_max, wide
[{key, children}], applied (bool), errors []. With --apply also: cap, slot_len,
free, flagged, refreshed, already_owed, skipped_full, append_failed
[{key, error}], set, set_failed [{key, error}].

Failure behaviour: an unreadable _tree.yaml exits 2 and prints only
{"error": ...}, never a count (never `stale 0`). An unreadable K_max prints
k_max and wide as null with the reason in `errors`, and sets nothing. An
unreadable slot or cap prints free as null and appends nothing. A failed
append or set is listed in append_failed / set_failed and again in `errors`,
never counted as written. Exit 0 whenever the tree was read.
"""

import argparse
import json
import subprocess
import sys
from datetime import date, datetime
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parents[1]
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

PIPELINE_CONFIG = PROJECT_ROOT / "core" / "config" / "memory-pipeline.yaml"
HI_RC = 10
STALE_DAYS = 14
XREF_PRINT_CAP = 20
DEBT_REASON = "stale-high-retrieval"


def default_run(cmd, stdin=None):
    p = subprocess.run(cmd, input=stdin, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=120,
                       cwd=str(PROJECT_ROOT))
    return p.returncode, p.stdout, p.stderr


def _bash(script, *args):
    from _runtime_bash import bash_cmd
    return bash_cmd("core/scripts/" + script, *args)


def _default_tree_path():
    import tree
    return tree._tree_path()


def _default_k_max():
    import tree
    return tree._config_k_max()


def load_tree(path):
    """(data, error). The tree must parse to a dict whose `nodes` is a dict."""
    import yaml
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f)
    except Exception as e:  # noqa: BLE001
        return None, "_tree.yaml unreadable (%s): %s" % (path, e)
    if not isinstance(data, dict) or not isinstance(data.get("nodes"), dict):
        return None, "_tree.yaml at %s has no `nodes` dict" % path
    return data, None


def _as_date(value):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str) and len(value) >= 10:
        try:
            return date.fromisoformat(value[:10])
        except ValueError:
            return None
    return None


def _rc(node):
    v = node.get("retrieval_count")
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    return v


def lint_tree(data, today, top=5):
    nodes = data["nodes"]
    out = {"nodes": len(nodes), "interior": 0, "leaves": 0, "by_depth": {},
           "rc_present": 0, "hi": 0, "hi_undated": 0, "stale": 0, "top": []}
    stale = []
    for key, node in nodes.items():
        if not isinstance(node, dict):
            node = {}
        depth = str(node.get("depth", 0))
        out["by_depth"][depth] = out["by_depth"].get(depth, 0) + 1
        if node.get("children"):
            out["interior"] += 1
        else:
            out["leaves"] += 1
        if node.get("retrieval_count") is not None:
            out["rc_present"] += 1
        rc = _rc(node)
        if rc is None or rc <= HI_RC:
            continue
        out["hi"] += 1
        d = _as_date(node.get("last_updated"))
        if d is None:
            out["hi_undated"] += 1
            continue
        days = (today - d).days
        if days > STALE_DAYS:
            stale.append((key, rc, days))
    stale.sort(key=lambda r: (-r[1], str(r[0])))
    out["stale"] = len(stale)
    out["top"] = [{"key": k, "retrieval_count": rc, "days_since_update": days}
                  for k, rc, days in stale[:max(0, top)]]

    errors = []
    ei = data.get("entity_index")
    if ei is None:
        ei = {}
    if isinstance(ei, dict):
        cands = [{"entity": e, "nodes": list(v)} for e, v in sorted(ei.items(), key=lambda kv: str(kv[0]))
                 if isinstance(v, (list, tuple)) and len(set(v)) >= 2]
        out["entity_index"] = len(ei)
        out["xref_candidate_count"] = len(cands)
        out["xref_candidates"] = cands[:XREF_PRINT_CAP]
    else:
        out["entity_index"] = None
        out["xref_candidate_count"] = None
        out["xref_candidates"] = None
        errors.append("entity_index is %s, not a dict" % type(ei).__name__)
    return out, errors


def wide_nodes(data, k_max):
    wide = []
    for key, node in data["nodes"].items():
        children = node.get("children") if isinstance(node, dict) else None
        if isinstance(children, list) and len(children) > k_max * 2:
            wide.append({"key": key, "children": len(children)})
    wide.sort(key=lambda w: (-w["children"], str(w["key"])))
    return wide


def read_k_max(reader):
    try:
        k = reader()
    except Exception as e:  # noqa: BLE001
        return None, "K_max unreadable: %s" % e
    if isinstance(k, bool) or not isinstance(k, int) or k <= 0:
        return None, "K_max is %r, not a positive integer" % (k,)
    return k, None


def read_cap(path):
    import yaml
    try:
        with open(path, "r", encoding="utf-8") as f:
            cfg = yaml.safe_load(f) or {}
        cap = cfg["working_memory_pruning"]["array_limits"]["knowledge_debt"]
    except Exception as e:  # noqa: BLE001
        return None, "knowledge_debt cap unreadable (%s): %s" % (path, e)
    if isinstance(cap, bool) or not isinstance(cap, int) or cap < 0:
        return None, "knowledge_debt cap is %r, not an integer" % (cap,)
    return cap, None


def _err(rc, so, se):
    return "rc=%s: %s" % (rc, (se or so or "").strip()[-200:])


def read_slot(run):
    try:
        rc, so, se = run(_bash("wm-read.sh", "knowledge_debt", "--json"))
    except Exception as e:  # noqa: BLE001
        return None, "wm-read.sh knowledge_debt could not run: %s" % e
    if rc != 0:
        return None, "wm-read.sh knowledge_debt " + _err(rc, so, se)
    try:
        slot = json.loads(so)
    except ValueError:
        return None, "wm-read.sh knowledge_debt output did not parse"
    if slot is None:  # the slot key is absent from a readable working memory
        return [], None
    if not isinstance(slot, list):
        return None, "wm-read.sh knowledge_debt returned %s, not a list" % type(slot).__name__
    return slot, None


def _call(run, cmd, stdin=None):
    """None on success, else the error text."""
    try:
        rc, so, se = run(cmd, stdin)
    except Exception as e:  # noqa: BLE001
        return "could not run: %s" % e
    return None if rc == 0 else _err(rc, so, se)


def apply_debt(out, run, pipeline_path, errors):
    out.update({"cap": None, "slot_len": None, "free": None, "flagged": [],
                "refreshed": [], "already_owed": [], "skipped_full": [], "append_failed": []})
    cap, err = read_cap(pipeline_path)
    if err:
        errors.append(err)
    slot, err2 = read_slot(run)
    if err2:
        errors.append(err2)
    out["cap"] = cap
    if slot is not None:
        out["slot_len"] = len(slot)
    if cap is None or slot is None:
        return
    free = cap - len(slot)
    out["free"] = free
    if free <= 0:
        return
    present = {e.get("node_key") for e in slot if isinstance(e, dict)}
    others = {e.get("node_key") for e in slot if isinstance(e, dict) and e.get("reason") != DEBT_REASON}
    remaining = free
    for row in out["top"]:
        key = row["key"]
        if key in others:
            out["already_owed"].append(key)
            continue
        if key in present:
            bucket = "refreshed"
        elif remaining > 0:
            bucket = "flagged"
            remaining -= 1  # an attempted new row counts, so a partial failure never over-fills
        else:
            out["skipped_full"].append(key)
            continue
        item = {"node_key": key, "reason": DEBT_REASON,
                "retrieval_count": row["retrieval_count"],
                "days_since_update": row["days_since_update"],
                "total_stale_at_scan": out["stale"], "priority": "MEDIUM"}
        e = _call(run, _bash("wm-append.sh", "knowledge_debt"), json.dumps(item))
        if e:
            out["append_failed"].append({"key": key, "error": "wm-append.sh " + e})
        else:
            out[bucket].append(key)


def apply_wide(out, run):
    out["set"], out["set_failed"] = [], []
    for w in out["wide"] or []:
        e = _call(run, _bash("tree-update.sh", "--set", w["key"], "growth_state", "ready_to_decompose"))
        if e:
            out["set_failed"].append({"key": w["key"], "error": "tree-update.sh " + e})
        else:
            out["set"].append(w["key"])


def run_lint(apply=False, top=5, run=default_run, tree_path=None, k_max_reader=None,
             pipeline_path=None, today=None):
    """(output dict, exit code)."""
    try:
        path = tree_path if tree_path is not None else _default_tree_path()
    except Exception as e:  # noqa: BLE001
        return {"error": "tree path unresolved: %s" % e}, 2
    data, err = load_tree(path)
    if err:
        return {"error": err}, 2
    out, errors = lint_tree(data, today or date.today(), top)
    k_max, err = read_k_max(k_max_reader or _default_k_max)
    out["k_max"] = k_max
    if err:
        errors.append(err)
        out["wide"] = None
    else:
        out["wide"] = wide_nodes(data, k_max)
    out["applied"] = bool(apply)
    if apply:
        apply_debt(out, run, pipeline_path or PIPELINE_CONFIG, errors)
        apply_wide(out, run)
        errors += ["%s: %s" % (x["key"], x["error"]) for x in out["append_failed"] + out["set_failed"]]
    out["errors"] = errors
    return out, 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--apply", action="store_true",
                    help="append the top stale nodes to knowledge_debt's free slots and "
                         "set growth_state ready_to_decompose on wide nodes")
    ap.add_argument("--top", type=int, default=5, help="stale nodes to list and flag (default 5)")
    args = ap.parse_args(argv)
    if args.top < 0:
        print(json.dumps({"error": "--top must be >= 0"}))
        return 2
    out, rc = run_lint(apply=args.apply, top=args.top)
    print(json.dumps(out, ensure_ascii=False))
    return rc


if __name__ == "__main__":
    sys.exit(main())
