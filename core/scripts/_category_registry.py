#!/usr/bin/env python3
"""Category registry: one row per category, so that a label has an identity ().

Records are filed under category labels, and a label is only a spelling. The registry,
world/config/categories.yaml, gives each category an id, a label and a definition, and
optionally a parent, aliases, the tree node that holds its knowledge, and the node that takes
the accuracy of its hypotheses when that is another one. A label is turned into an id when it
is read; stored labels are never rewritten (guard-7946).

A lookup tries the id, then the exact label or alias, then the name without its case and
separators. It never matches part of a name or a similar name, and it says so when it has
no answer: no-category, no-node.

This is a store, not a setting, so it is not read through _world_config: that helper
answers an unreadable file with an empty default, and here that would read as "no category".

Schema, who may add a row and what each answer means:
core/config/conventions/category-registry.md. The command line is category-registry.py.
Importing this module loads the standard library only: the daemon does, through
coordination_merge.
"""
from __future__ import annotations

import collections
import functools
import hashlib
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

SCHEMA_VERSION = 1
NODE_KEYS = ("tree_node", "accuracy_node")
ROW_KEYS = ("id", "label", "definition", "parent", "aliases", *NODE_KEYS, "updated")
ID_RE = re.compile(r"cat-[0-9a-f]{8}")
SEPARATORS_RE = re.compile(r"[\s_\-/.:]+")
MIN_DEFINITION_WORDS = 3


class RegistryError(Exception):
    """A store this module needs cannot be read or written. Never reported as an answer."""


class Refused(Exception):
    """A change the registry does not accept. Nothing was written."""


# --- reading ------------------------------------------------------------------

def registry_path(world) -> Path:
    return Path(world) / "config" / "categories.yaml"


def normalise(label) -> str:
    """The label without its case and its separators; '' when nothing else is in it."""
    return SEPARATORS_RE.sub("-", str(label).casefold()).strip("-")


def names(row) -> list:
    return [row["label"], *(row.get("aliases") or [])]


def _usable(row) -> bool:
    if not isinstance(row, dict) or not isinstance(row.get("aliases") or [], list):
        return False
    texts = [row.get("id"), row.get("label"), *(row.get("aliases") or []),
             *(row.get(key) or "" for key in ("definition", "parent", *NODE_KEYS))]
    return all(isinstance(text, str) for text in texts) and bool(row["label"].strip())


def rows_of(doc) -> list:
    """The rows of a parsed registry. A shape this module cannot use is an error, never 0 rows."""
    rows = doc.get("categories") if isinstance(doc, dict) else None
    if not isinstance(rows, list):
        raise RegistryError("the registry has no categories list")
    for n, row in enumerate(rows, 1):
        if not _usable(row):
            raise RegistryError("row %d of the registry has no id or label, or a field that is not text" % n)
    return rows


def _text(path):
    """The text of a world file, or None when there is none. A box without a copy fetches it first."""
    try:
        if not path.exists():
            from storage_backend import get_backend
            get_backend().ensure_local(path)
        return path.read_text(encoding="utf-8") if path.exists() else None
    except Exception as exc:  # whatever the backend raises, unread is not the same as absent
        raise RegistryError("cannot read %s: %s" % (path, exc))


def read(path) -> tuple:
    """(rows, state). A registry that does not exist has no rows, and state says absent."""
    import yaml
    from _yaml_load import safe_load
    text = _text(Path(path))
    if text is None:
        return [], "absent"
    try:
        return rows_of(safe_load(text)), "present"
    except (yaml.YAMLError, ValueError) as exc:  # ValueError: a date that does not exist
        raise RegistryError("cannot parse %s: %s" % (path, exc))


def _nodes_body(text) -> str:
    """The nodes section of the tree index. Parsing that file whole takes seconds."""
    head = re.search(r"(?m)^nodes:[ ]*(?:\{\})?[ ]*$", text)
    if head is None:
        raise RegistryError("the tree index has no nodes section")
    return re.split(r"(?m)^(?=\S)", text[head.end():], maxsplit=1)[0]


def tree_keys(text) -> set:
    """The node keys in the text of the tree index."""
    return {key.strip("'\"") for key in re.findall(r"(?m)^  (\S.*):[ ]*$", _nodes_body(text))}


def tree_node(text, key) -> dict:
    """The file and the node_type that the tree index states for a node. One it does not state is None."""
    block = re.search(r"(?m)^  (['\"]?)%s\1:[ ]*\n((?:(?:    .*)?\n)*)" % re.escape(key), _nodes_body(text))
    stated = dict(re.findall(r"(?m)^    (file|node_type):[ ]*(.*?)[ ]*$", block.group(2))) if block else {}
    return {name: stated.get(name, "").strip("'\"") or None for name in ("file", "node_type")}


class TreeKeys:
    """The node keys of a world's tree index, read when the first question about one is asked."""

    def __init__(self, world):
        self.path = Path(world) / "knowledge" / "tree" / "_tree.yaml"

    @functools.cached_property
    def text(self) -> str:
        text = _text(self.path)
        if text is None:
            raise RegistryError("there is no tree index at %s" % self.path)
        return text

    @functools.cached_property
    def keys(self) -> set:
        return tree_keys(self.text)

    def __contains__(self, key) -> bool:
        return key in self.keys

    def node(self, key) -> dict:
        """The file and the node_type of a node in the index."""
        return tree_node(self.text, key)


class Index:
    """The rows by id, by exact name, and by name without case and separators."""

    def __init__(self, rows):
        self.by_id = {row["id"]: row for row in rows}
        self.exact, self.loose = {}, {}
        for row in rows:
            for name in names(row):
                for table, key in ((self.exact, name), (self.loose, normalise(name))):
                    held = table.setdefault(key, [])
                    if not held or held[-1] is not row:
                        held.append(row)
        self.loose.pop("", None)

    def find(self, query) -> tuple:
        """(row, how, rivals): the one row with this name, or no row and the rows that share it."""
        if query in self.by_id:
            return self.by_id[query], "id", []
        for how, held in (("exact", self.exact.get(query)),
                          ("normalised", self.loose.get(normalise(query)))):
            if held:
                return (held[0], how, []) if len(held) == 1 else (None, None, held)
        return None, None, []

    def parent(self, row):
        """The row's parent, or None. An absorbed parent is found in the category that took it."""
        return self.find(row["parent"])[0] if row.get("parent") else None


def _listed(rows) -> str:
    return ", ".join("%s (%s)" % (row["id"], row["label"]) for row in rows)


def _node(row, fields, nodes) -> tuple:
    """(key, None) for the first of these links that the row has, or (None, why it gives no node)."""
    field = next((name for name in fields if row.get(name)), None)
    if field is None:
        return None, "no tree node is registered for this category"
    if row[field] not in nodes:
        return None, "the registered %s %s is not in the tree index" % (field, row[field])
    return row[field], None


def resolve(index, query, nodes) -> dict:
    """What a label names. answer is node, no-node or no-category, and the last two say why.

    nodes holds the keys of the tree index. A registered node that is not among them is a
    no-node: the link is stale and the reason names it. accuracy_node is the node that takes
    the accuracy of the category's hypotheses: the one registered for that, else tree_node.
    When one of the two nodes is None, reason is there.
    """
    query = str(query or "").strip()
    row, how, rivals = index.find(query)
    out = {"query": query, "answer": "no-category", "category": None, "tree_node": None, "accuracy_node": None}
    if rivals:
        return {**out, "candidates": [{"id": r["id"], "label": r["label"]} for r in rivals],
                "reason": "%d categories share this name" % len(rivals)}
    if row is None:
        return {**out, "reason": "no category has this id, label or alias"}
    parent = index.parent(row)
    node, why = _node(row, ("tree_node",), nodes)
    scored, unscored = _node(row, ("accuracy_node", "tree_node"), nodes)
    out.update(answer="node" if node else "no-node", category=row["id"], tree_node=node, accuracy_node=scored,
               matched_by=how, label=row["label"], definition=row.get("definition"),
               definition_status="stated" if row.get("definition") else "unreviewed",
               parent=parent["id"] if parent else None)
    reasons = dict.fromkeys(reason for reason in (why, unscored) if reason)
    return {**out, "reason": "; ".join(reasons)} if reasons else out


def problems(rows, nodes=None) -> list:
    """Everything that keeps the registry from giving one answer per name."""
    index, out = Index(rows), set()
    for cid, count in collections.Counter(row["id"] for row in rows).items():
        if count > 1:
            out.add("%s is the id of %d rows" % (cid, count))
        if not ID_RE.fullmatch(cid):
            out.add("%s is not a category id" % cid)
    for name, held in index.exact.items():
        if len(held) > 1:
            out.add("%r names %s" % (name, _listed(held)))
        if name in index.by_id:
            out.add("%s is a category, and also a name of %s" % (name, _listed(held)))
    for row in rows:
        if row.get("definition") is not None and not _defines(row["definition"], row["label"]):
            out.add("%s has a definition that does not define it" % row["id"])
        if row.get("parent") and index.parent(row) is None:
            out.add("%s has the parent %s, which names no category" % (row["id"], row["parent"]))
        walked, at = set(), row
        while at is not None and at["id"] not in walked:
            walked.add(at["id"])
            at = index.parent(at)
        if at is not None:
            out.add("the parents of %s loop" % row["id"])
        for key in NODE_KEYS if nodes is not None else ():
            if row.get(key) and row[key] not in nodes:
                out.add("%s has the %s %s, which is not in the tree index" % (row["id"], key, row[key]))
    return sorted(out)


# --- changing (each function edits the list of rows it is given) ----------------

def mint_id(label, taken) -> str:
    """An id from the category's first label, so two boxes that register it agree on the id."""
    n, cid = 0, None
    while cid is None or cid in taken:
        seed_text = label if n == 0 else "%s#%d" % (label, n)
        cid, n = "cat-" + hashlib.sha256(seed_text.encode("utf-8")).hexdigest()[:8], n + 1
    return cid


def _defines(text, label) -> bool:
    return len(str(text).split()) >= MIN_DEFINITION_WORDS and normalise(text) != normalise(label)


def _definition(text, label) -> str:
    if not text or not _defines(text, label):
        raise Refused("a category needs a definition: say in one line what belongs in %r" % label)
    return " ".join(str(text).split())


def _name(text) -> str:
    text = " ".join(str(text or "").split())
    if not normalise(text) or ID_RE.fullmatch(text):
        raise Refused("%r cannot be the name of a category" % text)
    return text


def _row(rows, ref) -> dict:
    """The row a writer means. A reference that names no category, or several, is refused."""
    row, _, rivals = Index(rows).find(str(ref or "").strip())
    if row is None:
        raise Refused("%r names %s" % (ref, _listed(rivals) or "no category"))
    return row


def _refuse_taken(index, name, but=None):
    row, _, rivals = index.find(name)
    held = rivals or [r for r in (row,) if r is not None and r is not but]
    if held:
        raise Refused("%r already names %s" % (name, _listed(held)))


def _link(rows, row, nodes, parent=None, **keys):
    """Set the links that were given: parent, tree_node, accuracy_node. '' clears one, None leaves it."""
    if parent is not None:
        row["parent"] = _row(rows, parent)["id"] if parent else None
    for field, key in keys.items():
        if field not in NODE_KEYS:
            raise TypeError("a category has no link %r" % field)
        if key and key not in nodes:
            raise Refused("%s is not a key in the tree index" % key)
        if key is not None:
            row[field] = key


def add(rows, label, definition, aliases=(), nodes=(), **links) -> dict:
    """Register a category under names that nothing has yet. Refused without a definition."""
    index, label, aliases = Index(rows), _name(label), [_name(alias) for alias in aliases]
    for name in (label, *aliases):
        _refuse_taken(index, name)
    row = {"id": mint_id(label, index.by_id.keys() | index.exact.keys()), "label": label,
           "definition": _definition(definition, label), "aliases": aliases}
    _link(rows, row, nodes, **links)
    rows.append(row)
    return {"category": row["id"]}


def set_fields(rows, ref, definition=None, nodes=(), **links) -> dict:
    """Set the definition or the links of a category."""
    row = _row(rows, ref)
    if definition is not None:
        row["definition"] = _definition(definition, row["label"])
    _link(rows, row, nodes, **links)
    return {"category": row["id"]}


def add_aliases(rows, ref, new_names) -> dict:
    """Give a category more names. A category that has one of them as its label is absorbed.

    The names and the id of an absorbed category become aliases, so all of them still
    resolve, and the id in the list tells a merge that the row is gone on purpose
    (coordination_merge.merge_category_registry). The rest of the absorbed row is returned,
    not kept: whoever joins two categories decides what the result means. A name that is only
    an alias of another category is refused: it does not say that the two are the same.
    """
    row, absorbed = _row(rows, ref), []
    for name in map(_name, new_names):
        index, new = Index(rows), [name]
        other = next((r for r in rows if r["label"] == name and r is not row), None)
        if other is None:
            _refuse_taken(index, name, but=row)
        else:
            new = [*names(other), other["id"]]
            if index.parent(row) is other:
                row["parent"] = other.get("parent")
            rows[:] = [r for r in rows if r is not other]
            absorbed.append(other)
        row["aliases"] = [*(row.get("aliases") or []), *new]
    return {"category": row["id"], "absorbed": absorbed}


def seed(rows, labels, nodes) -> dict:
    """One row for each label that names no category yet, its definition unreviewed.

    It joins no two labels. A label that is itself a key in the tree index is linked to that
    node; any other link would be a guess.
    """
    index, added = Index(rows), []
    taken = index.by_id.keys() | index.exact.keys()
    for label in sorted(labels):
        if index.find(label)[0] is None:
            row = {"id": mint_id(label, taken), "label": label, "definition": None,
                   "tree_node": label if label in nodes else None}
            taken.add(row["id"])
            added.append(row)
    rows.extend(added)
    return {"labels": len(labels), "added": len(added),
            "linked": sum(1 for row in added if row["tree_node"]), "categories": len(rows)}


# --- writing ------------------------------------------------------------------

def _tidy(row) -> dict:
    """The row in schema order, its aliases sorted, its empty optional fields left out.

    A field this version does not know is kept, so an older box does not drop a newer one's.
    """
    row = {**row, "aliases": sorted(set(row.get("aliases") or []) - {row["label"], row["id"]})}
    out = {key: row.get(key) for key in ROW_KEYS if row.get(key) or key == "definition"}
    return {**out, **{key: value for key, value in row.items() if key not in ROW_KEYS}}


def in_file_order(rows) -> list:
    """The rows as the file holds them. The writer and the merge both use this form."""
    return sorted(map(_tidy, rows), key=lambda row: (row["label"].casefold(), row["id"]))


def write(path, edit) -> dict:
    """Run edit(rows) on the current registry under the store lock and write the result.

    Each row the edit changed gets a new `updated` stamp, which a merge of two boxes' copies
    goes by. Nothing is written when the edit refuses, or when it adds a problem that was not
    there before: a problem that a hand edit left does not block other changes.
    """
    from _fileops import locked_modify_yaml
    result = {}

    def cycle(doc):
        if not doc and not Path(path).exists():
            doc = {"schema_version": SCHEMA_VERSION, "categories": []}
        old = in_file_order(rows_of(doc))  # an empty file is not a new registry: it is an error
        rows = [dict(row) for row in old]
        result.clear()
        result.update(edit(rows))
        rows, known = in_file_order(rows), problems(old)
        new = [problem for problem in problems(rows) if problem not in known]
        if new:
            raise Refused("; ".join(new))
        before = {row["id"]: row for row in old}
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
        for row in rows:
            if row != before.get(row["id"]):
                row["updated"] = now
        return {**doc, "categories": rows}

    try:
        locked_modify_yaml(path, cycle, skip_if_unchanged=True)
    except (Refused, RegistryError):
        raise
    except Exception as exc:
        raise RegistryError("cannot write %s: %s" % (path, exc))
    return result
