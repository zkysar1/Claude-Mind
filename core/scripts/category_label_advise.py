#!/usr/bin/env python3
"""Write-time advisory: a record's category label is not in the category registry ().

The writers of reasoning-bank entries, guardrails and goals take any text as a category. A
label the registry does not hold has no id, so a reader that goes from a category to its tree
node finds nothing for it. This says so when the record is written: it names the registered
labels that share most of their words with the label, and gives the one-line command that
registers it. It never refuses a write and it never changes a record: stored labels are not
rewritten (guard-7946).

Called by reasoning-bank-add.sh, guardrails-add.sh and aspirations-add-goal.sh with the record
on stdin, and by aspirations-update-goal.sh with --label when the field is category. It sees
what the caller wrote. A goal filed with no category gets one from the daemon afterwards; that
label is not seen here, and the call is logged as no-label.

ALWAYS exits 0. Every call that was asked about a record lands one row in the gate ledger under
GATE_ID, the silent ones too, so the share of writes it speaks on can be read: noop = nothing
to say (state says why), pass = the advisory was printed. A registry that cannot be read is a
fail_open, never a silent pass.
Convention: core/config/conventions/category-registry.md, "At write time".
"""
from __future__ import annotations

import argparse
import json
import shlex
import sys
import traceback
from pathlib import Path

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

from _category_registry import Index, RegistryError, TreeKeys, normalise, read, registry_path  # noqa: E402

GATE_ID = "category-label-advise"
STORES = ("reasoning-bank", "guardrails", "goals")
TAG = "[%s]" % GATE_ID
# A registered label is named when the two labels share at least this part of their words.
# Measured on the 61 labels that 14 days of writes added (): 16 got a name, and every
# label named was on the same subject; at 0.5, 41 got one.
NEAR_SHARE = 0.6
NEAR_TOP = 3


def _same_word(a: str, b: str) -> bool:
    """Equal, or equal up to the ending: the shared start is three quarters of the shorter word, 4 letters at least."""
    if a == b:
        return True
    shared = 0
    for x, y in zip(a, b):
        if x != y:
            break
        shared += 1
    return shared >= max(4, -(-3 * min(len(a), len(b)) // 4))


def _share(mine: list, theirs: list) -> float:
    """The part of the words of two labels that both have, word endings aside."""
    left, both = list(theirs), 0
    for word in mine:
        match = next((w for w in left if _same_word(word, w)), None)
        if match is not None:
            left.remove(match)
            both += 1
    return both / (len(mine) + len(theirs) - both)


def near(index: Index, label: str) -> list:
    """Up to NEAR_TOP registered labels that share most of their words with this one, closest first.

    Advice only: a lookup never matches a similar name (_category_registry). Compared word by
    word, because by letters framework-notification is close to framework-verification."""
    mine = sorted(set(normalise(label).split("-")))
    found = {}
    for name, rows in index.loose.items():
        if len(rows) != 1:
            continue
        share, row = _share(mine, sorted(set(name.split("-")))), rows[0]
        if share >= NEAR_SHARE and share > found.get(row["id"], (0, ""))[0]:
            found[row["id"]] = (share, row["label"])
    return [lb for _, lb in sorted(found.values(), key=lambda f: (-f[0], f[1]))[:NEAR_TOP]]


def _is_tree_key(world: Path, label: str) -> bool:
    try:
        return label in TreeKeys(world)
    except RegistryError:  # a world without a tree index has no node to link
        return False


def advisory(label: str, close: list, tree_key: bool) -> str:
    """What the writer reads: the write went through, what else the label could be, how to register it."""
    quoted = shlex.quote(label)
    lines = ["%s ADVISORY: category %s is not in the category registry. The write was NOT blocked, and the "
             "record keeps this label: stored labels are never rewritten." % (TAG, quoted)]
    if close:
        lines.append("%s   Registered labels that share most of its words: %s. If one of them is what you "
                     "meant, use that label from now on." % (TAG, ", ".join(close)))
    else:
        lines.append("%s   No registered label shares most of its words." % TAG)
    lines.append("%s   If it is a category of its own, register it%s:" % (
        TAG, " (it is the key of a tree node, and the command links that node)" if tree_key else ""))
    lines.append('%s     bash core/scripts/category-registry.sh add --label %s%s --definition "<one line: what '
                 'belongs in it>"' % (TAG, quoted, " --tree-node %s" % quoted if tree_key else ""))
    return "\n".join(lines)


def check(label, world: Path, detail: dict):
    """The advisory for this label, or None. detail takes what the ledger row says."""
    if not isinstance(label, str) or not label.strip():
        detail.update(decision="noop", state="no-label")
        return None
    label = label.strip()
    rows, state = read(registry_path(world))
    if state == "absent":  # a world that keeps no registry is not told about one on every write
        detail.update(decision="noop", state="no-registry")
        return None
    index = Index(rows)
    row, _, rivals = index.find(label)
    if row is not None or rivals:
        detail.update(decision="noop", state="registered" if row is not None else "shared-name")
        return None
    close, tree_key = near(index, label), _is_tree_key(world, label)
    detail.update(decision="pass", state="unregistered", label=label, near=close, tree_key=tree_key)
    return advisory(label, close, tree_key)


def _emit(detail: dict, store) -> None:
    """One ledger row per call. Best-effort: the writer never sees a failure to log."""
    try:
        import _gate_log
        extra = {"store": store, **detail}  # the row keeps only a hash of the payload
        decision = extra.pop("decision", "fail_open")
        _gate_log.log(GATE_ID, decision, caller="category_label_advise.main", payload={"store": store},
                      gate_error=extra.pop("gate_error", None), extra=extra)
    except Exception:
        pass


def main(argv=None) -> int:
    """ALWAYS returns 0: an advisory must not fail the write beside it."""
    detail = {"decision": "fail_open", "reason": "unreached"}
    store, asked = None, True
    try:
        ap = argparse.ArgumentParser(description="Advisory: is this category label in the registry? Never blocks.")
        ap.add_argument("--store", required=True, choices=STORES)
        ap.add_argument("--label", help="the label itself; without it the record is read from stdin as JSON")
        ap.add_argument("--world-dir", help="the world to read (tests); the resolved one when not given")
        args = ap.parse_args(argv)
        store, label = args.store, args.label
        if label is None:
            body = sys.stdin.read()
            if not body.strip():  # nobody asked about a record: no row (store_dupe_warn, )
                asked = False
                return 0
            try:
                record = json.loads(body)
            except ValueError:
                record = None
            if not isinstance(record, dict):
                detail = {"decision": "declined_bad_input", "reason": "stdin is not a JSON object"}
                return 0
            label = record.get("category")
            if store == "goals" and label == "uncategorized":
                label = None  # the daemon assigns one, as it does when there is none
        world = args.world_dir
        if world is None:
            try:
                from _paths import WORLD_DIR as world  # type: ignore
            except Exception:
                detail = {"decision": "declined_bad_input", "reason": "WORLD_DIR unresolvable"}
                return 0
        detail = {}
        text = check(label, Path(world), detail)
        if text:
            print(text, file=sys.stderr)
    except SystemExit as stop:
        if stop.code in (0, None):  # --help is not a call about a record
            asked = False
        else:
            detail = {"decision": "fail_open", "reason": "bad arguments (exit %s)" % stop.code}
    except Exception as exc:
        frames = traceback.extract_tb(exc.__traceback__)
        where = "%s:%d" % (Path(frames[-1].filename).name, frames[-1].lineno) if frames else "?"
        detail = {"decision": "fail_open", "reason": type(exc).__name__,
                  "gate_error": "%s: %s @ %s" % (type(exc).__name__, exc, where)}
    finally:
        if asked:
            _emit(detail, store)
    return 0


if __name__ == "__main__":
    sys.exit(main())
