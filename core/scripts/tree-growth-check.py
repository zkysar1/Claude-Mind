#!/usr/bin/env python3
"""Growth-trigger check for one knowledge-tree node, after content was added.

Four skills ended a tree write with the same hand-run check: read
core/config/tree.yaml (about 740 lines) for split_threshold, list every
decompose candidate, then decide. This script makes that decision and prints
one short line of JSON instead.

The order is the one those skills used:
  1. Decompose is STRUCTURAL, not line-count (g-306-13; board
     msg-20260619-075228-bravo-086). tree.py get_decompose_candidates selects on
     leaves-under-node > K_max^(D_retrieval-1) and never reads
     decompose_threshold, so a line count is never computed here and
     growth_state ready_to_decompose is never set (a field no reader acts on).
     If the node is a decompose candidate, the action is `maintain`.
  2. Otherwise, if article_count > config.split_threshold, the node is ready to
     split: with --apply, growth_state is set to ready_to_split (the field the
     /tree maintain SPLIT step selects on), unless it already reads that, and
     the action is `maintain`.
  3. Otherwise the action is `none`.

Prints one JSON object:
  node                 the node key
  action               "maintain" (invoke /tree maintain) or "none"
  decompose_candidate  bool
  split                bool, article_count > split_threshold
  set                  true when --apply wrote growth_state ready_to_split
  article_count, split_threshold
  error                present only when a read or the write failed
A failed read or write never invents work: what could not be read counts as
not triggered, and the reason is in `error`. Always exits 0.
"""

import argparse
import json
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parents[1]
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

DEFAULT_SPLIT_THRESHOLD = 3


def default_run(cmd):
    p = subprocess.run(cmd, capture_output=True, text=True, cwd=str(PROJECT_ROOT))
    return p.returncode, p.stdout, p.stderr


def _bash(script, *args):
    from _runtime_bash import bash_cmd
    return bash_cmd("core/scripts/" + script, *args)


def split_threshold(config_path=None):
    """config.split_threshold from core/config/tree.yaml; the default on any error."""
    import yaml
    path = Path(config_path) if config_path else PROJECT_ROOT / "core" / "config" / "tree.yaml"
    try:
        cfg = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        v = (cfg.get("config") or {}).get("split_threshold", DEFAULT_SPLIT_THRESHOLD)
        return int(v), None
    except Exception as e:  # noqa: BLE001 - fail-open by contract
        return DEFAULT_SPLIT_THRESHOLD, "tree.yaml unreadable (%s); split_threshold %d" % (
            e, DEFAULT_SPLIT_THRESHOLD)


def _json_call(run, cmd, what):
    try:
        rc, so, se = run(cmd)
    except Exception as e:  # noqa: BLE001
        return None, "%s could not run: %s" % (what, e)
    if rc != 0:
        return None, "%s rc=%s: %s" % (what, rc, (se or so or "").strip()[:200])
    try:
        return json.loads(so), None
    except ValueError:
        return None, "%s output did not parse" % what


def check(node, apply=False, run=default_run, config_path=None):
    errors = []
    threshold, err = split_threshold(config_path)
    if err:
        errors.append(err)
    out = {"node": node, "action": "none", "decompose_candidate": False,
           "split": False, "set": False, "article_count": None,
           "split_threshold": threshold}

    cands, err = _json_call(run, _bash("tree-read.sh", "--decompose-candidates"),
                            "tree-read.sh --decompose-candidates")
    if err:
        errors.append(err)
    elif isinstance(cands, dict):
        cands = cands.get("candidates", [])
    if isinstance(cands, list):
        out["decompose_candidate"] = any(
            isinstance(c, dict) and c.get("key") == node for c in cands)

    rec, err = _json_call(run, _bash("tree-read.sh", "--node", node), "tree-read.sh --node")
    if err:
        errors.append(err)
    elif isinstance(rec, dict):
        try:
            out["article_count"] = int(rec.get("article_count", 0) or 0)
        except (TypeError, ValueError):
            errors.append("article_count is not a number")
    else:
        errors.append("tree-read.sh --node returned no node")

    if out["decompose_candidate"]:
        out["action"] = "maintain"
    elif out["article_count"] is not None and out["article_count"] > threshold:
        out["split"] = True
        out["action"] = "maintain"
        if apply and (rec or {}).get("growth_state") != "ready_to_split":
            _, err = _set_ready_to_split(run, node)
            if err:
                errors.append(err)
            else:
                out["set"] = True

    if errors:
        out["error"] = "; ".join(errors)
    return out


def _set_ready_to_split(run, node):
    cmd = _bash("tree-update.sh", "--set", node, "growth_state", "ready_to_split")
    try:
        rc, so, se = run(cmd)
    except Exception as e:  # noqa: BLE001
        return None, "tree-update.sh could not run: %s" % e
    if rc != 0:
        return None, "tree-update.sh rc=%s: %s" % (rc, (se or so or "").strip()[:200])
    return True, None


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("node", help="tree node key that just received content")
    ap.add_argument("--apply", action="store_true",
                    help="set growth_state ready_to_split when the split trigger fires")
    args = ap.parse_args(argv)
    try:
        out = check(args.node, apply=args.apply)
    except Exception as e:  # noqa: BLE001 - fail-open by contract
        out = {"node": args.node, "action": "none", "error": "check failed: %s" % e}
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
