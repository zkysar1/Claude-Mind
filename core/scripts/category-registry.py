#!/usr/bin/env python3
"""The command line of the category registry ().

Run by category-resolve.sh, which only reads, and category-registry.sh, which writes. The
registry is _category_registry.py; this file is apart from it because the daemon loads that
module and must not load the census.

Exit codes: 0 done or answered; 1 a change was refused and nothing was written, or --check
found problems; 2 usage, or a store that cannot be read or written.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

from _category_registry import (  # noqa: E402
    Index, Refused, RegistryError, TreeKeys, add, add_aliases, problems, read, registry_path, resolve, seed,
    set_fields, write)


def _parser():
    ap = argparse.ArgumentParser(prog="category-registry")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("resolve", help="which category and tree node a label names")
    what = p.add_mutually_exclusive_group(required=True)
    what.add_argument("--label", action="append", help="a label, alias or id; may be repeated")
    what.add_argument("--check", action="store_true", help="list the registry's problems")
    p = sub.add_parser("add", help="register a category")
    p.add_argument("--label", required=True)
    p.add_argument("--alias", action="append", default=[], help="another name for it; may be repeated")
    p = sub.add_parser("set", help="change a category")
    p.add_argument("--category", required=True, help="its id, label or an alias")
    for p in (sub.choices["add"], sub.choices["set"]):
        p.add_argument("--definition", help="one line: what belongs in the category")
        p.add_argument("--parent", help="the parent's id, label or an alias; '' for none")
        p.add_argument("--tree-node", help="the node that holds its knowledge, a key in the tree index; '' for none")
        p.add_argument("--accuracy-node", help="the node that takes the accuracy of its hypotheses, when that is "
                                               "not the tree node; '' for none")
    p = sub.add_parser("alias", help="give a category more names, absorbing the categories they are the labels of")
    p.add_argument("--category", required=True, help="the category that keeps its id")
    p.add_argument("--name", action="append", required=True)
    p = sub.add_parser("seed", help="one row per label in the stores, definitions unreviewed")
    p.add_argument("--apply", action="store_true", help="write; without it only the counts are printed")
    return ap


def _say(answer):
    print(json.dumps(answer, default=str))  # a timestamp typed by hand is read as a date


def _stored_labels(world) -> set:
    """Every category label on a record of the stores the census reads, retired records included,
    and on an archived hypothesis: the accuracy of a category is counted over those too."""
    from knowledge_model_census import LABEL_STORES, Unreadable, label_counts, read_jsonl, read_label_store
    try:
        stores = [read_label_store(world, store)[0] for store in LABEL_STORES]
        stores.append(read_jsonl(world / "pipeline-archive.jsonl")[0])
    except Unreadable as exc:
        raise RegistryError(str(exc))
    return {label for records in stores for label in label_counts(records)}


def _found(index, query, nodes) -> dict:
    """What the label names, with the file and the type of its tree node when it has one."""
    found = resolve(index, query, nodes)
    return {**found, **nodes.node(found["tree_node"])} if found["tree_node"] else found


def _run(args, world) -> int:
    path, nodes = registry_path(world), TreeKeys(world)
    if args.cmd != "resolve" and os.environ.get("PYTEST_CURRENT_TEST") and not os.environ.get("MIND_WORLD"):
        raise Refused("a test may only write the registry of a world that it names in MIND_WORLD")
    if args.cmd == "resolve":
        rows, state = read(path)
        if args.check:
            found = problems(rows, nodes)
            _say({"registry": state, "categories": len(rows), "problems": found})
            return 1 if found else 0
        index = Index(rows)
        for label in args.label:
            _say({**_found(index, label, nodes), "registry": state})
        return 0
    if args.cmd == "seed":
        labels = _stored_labels(world)
        result = (write(path, lambda rows: seed(rows, labels, nodes)) if args.apply
                  else seed(read(path)[0], labels, nodes))
        _say({**result, "written": args.apply})
        return 0
    links = {key: getattr(args, key, None) for key in ("parent", "tree_node", "accuracy_node")}
    edits = {
        "add": lambda rows: add(rows, args.label, args.definition, args.alias, nodes, **links),
        "set": lambda rows: set_fields(rows, args.category, args.definition, nodes, **links),
        "alias": lambda rows: add_aliases(rows, args.category, args.name),
    }
    def edit(rows):
        result = edits[args.cmd](rows)
        # The answer below names the node of this category. Asked here, a tree index that cannot
        # be read stops the command before the write; asked after it, the change had landed and
        # the exit said that it had not.
        resolve(Index(rows), result["category"], nodes)
        return result

    result = write(path, edit)
    _say({**result, **_found(Index(read(path)[0]), result["category"], nodes)})
    return 0


def main(argv=None) -> int:
    args = _parser().parse_args(argv)
    from _paths import WORLD_DIR  # type: ignore
    try:
        return _run(args, Path(WORLD_DIR))
    except Refused as exc:
        print("refused, nothing written: %s" % exc, file=sys.stderr)
        return 1
    except RegistryError as exc:
        print("error: %s" % exc, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
