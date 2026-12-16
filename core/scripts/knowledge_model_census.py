#!/usr/bin/env python3
"""Knowledge-model census: the numbers the knowledge-model plan rests on, in one read-only run.

Goal g-395-01 (aspiration asp-395). Plan and rationale: knowledge-tree node
category-fact-attribute-knowledge-model-plan.

    knowledge-model-census.sh [--sections a,b,...] [--pretty]

WHAT IT PRINTS (one JSON document; every count sits beside its denominator)
  levels      tree nodes that carry a capability level and no confidence value, split by
              level, leaf or interior, and top-level domain; nodes sitting on the two
              creation pairs (declared, not measured); the per-node sample-size histogram
  emitter     source sites that turn a missing confidence into 0 (display and scoring),
              and how many nodes that makes retrieval print as 0
  labels      per store, how many free-text category labels file the records, how many
              are used once, and how many are also a tree node key (exact match); per store
              and over all of them, how many the category registry knows, and as how many
              categories
  reach       children the engine's own category matcher does not return for the key of
              their own parent, and how many of those the embedding channel adds at the
              tree-lane cosine floor (the matched set retrieval holds before its depth cap)
  callsites   skill and script steps that pick a tree node by fuzzy text from a category
              (every line of each scanned file is read, prose and comments included)
  dead_slots  fields and files that have a reader and no writer
  ledger      truth events in the confidence ledger, by store

READ-ONLY. It opens files for reading and writes nothing: no store, no baseline, no
counter. It reads the local copy of each store and prints each file's size and mtime,
so a stale copy is visible in the output. The two counts that can only fall are
recorded by a separate script, knowledge-model-ratchet.sh.

A ZERO IS NEVER PRINTED FOR SOMETHING THAT COULD NOT BE READ. A missing or unparseable
source puts the section under "errors" and the run exits 2. A file with bytes that
parses to no records is treated as unreadable, because that pairing refutes itself.

EXIT CODES  0 every requested section was read; 2 at least one could not be; 3 usage.
"""
from __future__ import annotations

import argparse
import ast
import collections
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import _category_registry as registry  # noqa: E402

SCHEMA_VERSION = 2
SECTIONS = ("levels", "emitter", "labels", "reach", "callsites", "dead_slots", "ledger")
# The level and confidence a node is created with when no evidence exists yet
# (core/config/rationale/tree-node-initial-level.md). Declared values, not measurements.
CREATION_PAIRS = (("EXPLORE", 0.30), ("CALIBRATE", 0.55))
SAMPLE_BUCKETS = (("0", 0, 0), ("1-2", 1, 2), ("3-4", 3, 4), ("5-9", 5, 9),
                  ("10-19", 10, 19), ("20+", 20, None))
FINDER_RE = re.compile(r"tree-find-node\.sh")
# What the node finder is given after --text: a quoted string, or one bare token.
TEXT_ARG_RE = re.compile(r"""tree-find-node\.sh.*?--text(?:=|\s+)(?:"([^"]*)"|'([^']*)'|(\S+))""", re.S)
# A placeholder that names a category, in each spelling the instruction files use: braces, angle
# brackets, or a shell variable (bare or braced).
CATEGORY_PLACEHOLDER_RE = re.compile(r"\{[^{}]*categor[^{}]*\}|<[^<>]*categor[^<>]*>|\$\{?\w*categor\w*\}?", re.I)
SCAN_GLOBS = (".claude/skills/*/SKILL.md", ".claude/rules/*.md", "core/scripts/*.py",
              "core/scripts/*.sh", "core/config/**/*.md")
# The directories those globs read, and the two files the emitter scan reads. The baseline
# recorder (knowledge-model-ratchet.py) compares exactly these directories with origin/main.
SCAN_ROOTS = (".claude/skills", ".claude/rules", "core/scripts", "core/config")
EMITTER_FILES = ("core/scripts/retrieve.py", "core/scripts/tree_match.py")
# The stores whose records carry a category label: the file in the world store, and whether
# the census counts active records only.
LABEL_STORES = {"reasoning_bank": ("reasoning-bank.jsonl", True), "guardrails": ("guardrails.jsonl", True),
                "hypotheses": ("pipeline.jsonl", False), "goals": ("aspirations.jsonl", False)}


class Unreadable(Exception):
    """A source could not be read. Never reported as a zero."""


def _as_int(value, default=0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _child_keys(node) -> list:
    out = []
    for child in node.get("children") or []:
        key = child if isinstance(child, str) else (child.get("key") if isinstance(child, dict) else None)
        if key:
            out.append(key)
    return out


def _top_ancestor(nodes: dict, key: str, max_hops: int = 40):
    seen, cur = set(), key
    for _ in range(max_hops):
        node = nodes.get(cur)
        if not isinstance(node, dict):
            return None
        parent = node.get("parent")
        if not parent or parent not in nodes or parent in seen:
            return cur
        seen.add(cur)
        cur = parent
    return None


def _domain_of(nodes: dict, key, shared_root):
    """The top-level domain a node sits under.

    A tree with one shared root keeps its domains one step below that root. A
    tree with several top-level nodes has no such root, and the top ancestor is
    the domain.
    """
    seen = set()
    cur = key
    while cur not in seen:
        seen.add(cur)
        node = nodes.get(cur)
        if not isinstance(node, dict):
            break
        parent = node.get("parent")
        if shared_root is not None and parent == shared_root:
            return cur
        if not parent or parent not in nodes:
            return cur
        cur = parent
    return _top_ancestor(nodes, key)


def level_stats(nodes: dict) -> dict:
    """Levels that carry no confidence, the creation pairs, and sample sizes."""
    total = with_level = with_conf = 0
    unmeasured = []
    pairs = {"%s@%.2f" % (lv, val): 0 for lv, val in CREATION_PAIRS}
    buckets = collections.OrderedDict((name, 0) for name, _, _ in SAMPLE_BUCKETS)
    with_sample = 0
    for key, node in nodes.items():
        if not isinstance(node, dict):
            continue
        total += 1
        level = node.get("capability_level")
        conf = node.get("confidence")
        if level:
            with_level += 1
        if conf is None:
            if level:
                unmeasured.append(key)
        else:
            with_conf += 1
            for lv, val in CREATION_PAIRS:
                try:
                    if level == lv and abs(float(conf) - val) < 1e-9:
                        pairs["%s@%.2f" % (lv, val)] += 1
                except (TypeError, ValueError):
                    pass
        if node.get("sample_size") is not None:
            with_sample += 1
            size = _as_int(node.get("sample_size"))
            for name, lo, hi in SAMPLE_BUCKETS:
                if size >= lo and (hi is None or size <= hi):
                    buckets[name] += 1
                    break
    tops = [k for k, n in nodes.items() if isinstance(n, dict) and not n.get("parent")]
    shared_root = tops[0] if len(tops) == 1 else None
    by_level = collections.Counter()
    by_domain = collections.Counter()
    leaves = interior = interior_all_children_unmeasured = retrieved_20 = 0
    for key in unmeasured:
        node = nodes[key]
        by_level[str(node.get("capability_level"))] += 1
        by_domain[str(_domain_of(nodes, key, shared_root))] += 1
        kids = [c for c in _child_keys(node) if isinstance(nodes.get(c), dict)]
        if kids:
            interior += 1
            if all(nodes[c].get("confidence") is None for c in kids):
                interior_all_children_unmeasured += 1
        else:
            leaves += 1
        if _as_int(node.get("retrieval_count")) >= 20:
            retrieved_20 += 1
    return {
        "nodes": total,
        "with_level": with_level,
        "with_confidence": with_conf,
        "level_without_confidence": len(unmeasured),
        "level_without_confidence_by_level": dict(by_level.most_common()),
        "level_without_confidence_by_domain": dict(by_domain.most_common()),
        "level_without_confidence_leaves": leaves,
        "level_without_confidence_interior": interior,
        "interior_whose_children_all_lack_confidence": interior_all_children_unmeasured,
        "level_without_confidence_retrieved_20_plus": retrieved_20,
        "creation_pairs": pairs,
        "nodes_with_sample_size": with_sample,
        "sample_size_histogram": dict(buckets),
    }


def _constant(node):
    return node.value if isinstance(node, ast.Constant) else None


def _zero(node) -> bool:
    return type(_constant(node)) in (int, float) and node.value == 0


def _subscript_key(node):
    """The constant a subscript is indexed with, or None (Python 3.8 wraps it in ast.Index)."""
    inner = node.slice
    return _constant(inner.value if inner.__class__.__name__ == "Index" else inner)


def _stored_as_confidence(expr, parents) -> bool:
    """True when the expression becomes the value of a "confidence" entry: a dict value under that key,
    an assignment to a subscript of that key or a keyword argument of that name, through any calls that
    wrap it."""
    child, parent = expr, parents.get(expr)
    while parent is not None:
        if isinstance(parent, ast.Dict):
            return any(value is child and _constant(key) == "confidence"
                       for key, value in zip(parent.keys, parent.values))
        if isinstance(parent, (ast.Assign, ast.AnnAssign)):
            targets = parent.targets if isinstance(parent, ast.Assign) else [parent.target]
            return any(isinstance(target, ast.Subscript) and _subscript_key(target) == "confidence"
                       for target in targets)
        if isinstance(parent, ast.keyword) and parent.arg == "confidence":
            return True
        if not isinstance(parent, (ast.Call, ast.keyword)):
            return False
        child, parent = parent, parents.get(parent)
    return False


def _as_zero_reads(sources: dict) -> tuple:
    """(reads of the confidence key, [(site, emitted, null_too)]) over {relative path: Python source}.

    The sources are parsed, so a comment or a string that quotes a read is not one. A read turns an
    unknown confidence into 0 in two shapes: .get("confidence", 0) leaves an explicit null as null, and
    .get("confidence") or 0 turns a null into 0 as well (null_too). It is emitted when its value is
    stored under a confidence key, and computed with otherwise."""
    reads, zeros = 0, []
    for rel, text in sorted(sources.items()):
        try:
            tree = ast.parse(text)
        except (SyntaxError, ValueError) as exc:
            raise Unreadable("cannot parse %s: %s" % (rel, exc))
        parents = {child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}
        found = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.Subscript):
                reads += int(isinstance(node.ctx, ast.Load) and _subscript_key(node) == "confidence")
                continue
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "get" and node.args and _constant(node.args[0]) == "confidence"):
                continue
            reads += 1
            parent = parents.get(node)
            or_zero = isinstance(parent, ast.BoolOp) and isinstance(parent.op, ast.Or) and _zero(parent.values[-1])
            if or_zero or (len(node.args) > 1 and _zero(node.args[1])):
                expr = parent if or_zero else node
                found[id(expr)] = (expr.lineno, _stored_as_confidence(expr, parents), or_zero)
        zeros.extend(("%s:%d" % (rel, line), emitted, null_too) for line, emitted, null_too in sorted(found.values()))
    return reads, zeros


def emitter_sites(sources: dict) -> tuple:
    """sources: {relative path: Python source}. Returns (sites that emit an unknown confidence as 0,
    sites that compute with it as 0, reads of the confidence key)."""
    reads, zeros = _as_zero_reads(sources)
    return ([site for site, emitted, _ in zeros if emitted],
            [site for site, emitted, _ in zeros if not emitted], reads)


def read_emitter_sources(root) -> dict:
    """{relative path: text} for the files the emitter scan reads; a missing one is unreadable."""
    sources = {}
    for rel in EMITTER_FILES:
        path = Path(root) / rel
        if not path.is_file():
            raise Unreadable("missing: %s" % rel)
        sources[rel] = path.read_text(encoding="utf-8", errors="replace")
    return sources


def emitter_stats(sources: dict, absent: int, null: int) -> dict:
    """Reads that turn an unknown confidence into 0, and how many nodes retrieval then prints as 0.
    absent: nodes with no confidence key. null: nodes whose confidence is an explicit null."""
    reads, zeros = _as_zero_reads(sources)
    emitted = [site for site, is_emitted, _ in zeros if is_emitted]
    null_prints_zero = any(is_emitted and null_too for _, is_emitted, null_too in zeros)
    return {
        "files": sorted(sources),
        "reads_of_the_confidence_key": reads,
        "emitted_as_zero_sites": emitted,
        "computed_as_zero_sites": [site for site, is_emitted, _ in zeros if not is_emitted],
        "nodes_without_confidence": absent + null,
        "nodes_with_null_confidence": null,
        "nodes_retrieval_prints_as_zero": (absent + (null if null_prints_zero else 0)) if emitted else 0,
        "scope": ("parsed Python, so comments and strings are not read. A read turns an unknown confidence "
                  "into 0 with a default of 0 in the get call, which leaves an explicit null as null, or "
                  "with 'or 0' after it, which turns a null into 0 too. Emitted: the value is stored under "
                  "a confidence key (a dict entry, a subscript assignment or a keyword of that name), "
                  "through any calls that wrap it. Computed with: every other such read"),
    }


def label_counts(rows: list, active_only: bool = False) -> collections.Counter:
    """How many records carry each category label. A record without a label is not counted."""
    labels = (rec.get("category") for rec in _counted(rows, active_only))
    return collections.Counter(lb.strip() for lb in labels if isinstance(lb, str) and lb.strip())


def _counted(rows: list, active_only: bool) -> list:
    return [r for r in rows if isinstance(r, dict) and (not active_only or r.get("status") in (None, "active"))]


def registry_stats(labels, index) -> dict:
    """How many of these labels the category registry knows, and as how many categories."""
    known = {lb: row["id"] for lb, row in ((lb, index.find(lb)[0]) for lb in labels) if row is not None}
    return {"labels_with_a_category": len(known),
            "records_with_a_category": sum(labels[lb] for lb in known),
            "distinct_categories": len(set(known.values()))}


def label_stats(rows: list, node_keys, active_only: bool = True) -> dict:
    """Category labels over one store's records."""
    node_keys = set(node_keys)
    norm_keys = {registry.normalise(k) for k in node_keys}
    records, counted = _counted(rows, False), _counted(rows, active_only)
    labels = label_counts(rows, active_only)
    labelled = sum(labels.values())
    exact = [lb for lb in labels if lb in node_keys]
    normalised = [lb for lb in labels if lb not in node_keys and registry.normalise(lb) in norm_keys]
    top = labels.most_common(1)
    unresolved = [(lb, n) for lb, n in labels.most_common() if lb not in node_keys][:5]
    return {
        "records": len(records),
        "records_counted": len(counted),
        "records_without_label": len(counted) - labelled,
        "distinct_labels": len(labels),
        "labels_used_once": sum(1 for n in labels.values() if n == 1),
        "top_label": top[0][0] if top else None,
        "top_label_records": top[0][1] if top else 0,
        "top_label_share": round(top[0][1] / labelled, 4) if top and labelled else None,
        "labels_that_are_node_keys": len(exact),
        "records_under_node_key_labels": sum(labels[lb] for lb in exact),
        "labels_that_are_not_node_keys": len(labels) - len(exact),
        "labels_matching_a_node_key_after_normalising": len(normalised),
        "largest_labels_that_are_not_node_keys": [{"label": lb, "records": n} for lb, n in unresolved],
    }


def reach_stats(nodes: dict, match_fn, embed_fn=None, floor=None) -> dict:
    """Children the category matcher does not return for the key of their own parent.

    match_fn(key) -> iterable of matched node keys. The self-match count is the positive
    control: a matcher that returns nothing would otherwise read as 100 percent unreachable.

    embed_fn(key) -> {node key: cosine} from the engine's embedding channel, or None to
    leave the channel out. A node at or above floor joins the matched set, as it does in
    retrieval. The embedding counts are printed only when the channel answered for every
    parent: where it stayed silent, its silence would be counted as children out of reach.

    A child key that names no node is left out of every count and reported apart.
    """
    parents = children = reachable = self_match = dangling = 0
    scored = own_entry = near_self = in_index = by_embedding_only = reachable_with = 0
    for key, node in nodes.items():
        if not isinstance(node, dict):
            continue
        named = list(_child_keys(node))
        kids = [c for c in named if c in nodes]
        dangling += len(named) - len(kids)
        if not kids:
            continue
        parents += 1
        matched = set(match_fn(key))
        if key in matched:
            self_match += 1
        children += len(kids)
        reachable += sum(1 for c in kids if c in matched)
        if embed_fn is None:
            continue
        scores = embed_fn(key) or {}
        if scores:
            scored += 1
        if key in scores:
            own_entry += 1
        near = {k for k, cosine in scores.items() if cosine >= floor}
        if key in near:
            near_self += 1
        in_index += sum(1 for c in kids if c in scores)
        by_embedding_only += sum(1 for c in kids if c in near and c not in matched)
        reachable_with += sum(1 for c in kids if c in near or c in matched)
    unreachable = children - reachable
    out = {
        "parents": parents,
        "parents_matching_their_own_key": self_match,
        "children": children,
        "children_reachable": reachable,
        "children_unreachable": unreachable,
        "unreachable_share": round(unreachable / children, 4) if children else None,
        "children_named_but_absent": dangling,
    }
    if embed_fn is None:
        return out
    if not parents or scored != parents:
        out["embedding"] = {"available": False,
                            "reason": "the embedding channel answered for %d of %d parents" % (scored, parents)}
        return out
    left = children - reachable_with
    out["embedding"] = {
        "available": True,
        "cosine_floor": floor,
        "parents_scored": scored,
        "parents_with_an_index_entry": own_entry,
        "parents_at_or_above_the_floor_for_their_own_key": near_self,
        "children_with_an_index_entry": in_index,
        "children_reachable_by_embedding_only": by_embedding_only,
        "children_unreachable": left,
        "unreachable_share": round(left / children, 4),
    }
    return out


def tree_embedding_floor(cfg: dict) -> float:
    """The cosine a node needs to join the matched set on the embedding channel: the
    tree-lane key, else the shared key, else 0.35 (the fallback chain retrieval uses)."""
    try:
        return float(cfg.get("embedding_tree_min_cosine", cfg.get("embedding_min_cosine", 0.35)))
    except (TypeError, ValueError):
        return 0.35


def embedding_silence(retrieve) -> str:
    """Why the embedding channel returned no scores, in the engine's own words where it has any."""
    try:
        if not retrieve._load_retrieval_config().get("embedding_tree_channel_enabled", False):
            return "embedding_tree_channel_enabled is off"
        if retrieve._freeze_on_model_drift():
            return "the channel is frozen: the index was built by another model"
        import _embedding_retrieval  # type: ignore
        last = _embedding_retrieval.last_degradation() or {}
        if last.get("reason"):
            return ("%s %s" % (last["reason"], last.get("detail") or "")).strip()
    except Exception as exc:  # the reason is a courtesy; the unavailability is the finding
        return "no scores, and the reason could not be read (%s)" % type(exc).__name__
    return "the channel returned no scores"


def reach_section(nodes: dict, entity_index: dict) -> dict:
    """The reach counts over the engine's own category matcher and embedding channel."""
    import retrieve  # type: ignore
    import tree_match  # type: ignore
    concept_index = tree_match.build_concept_index(nodes)

    def match_fn(key):
        matched, _matched_keys, _channels = tree_match._match_nodes(key, nodes, entity_index, concept_index)
        return [k for k, _node in matched]

    def embed_fn(key):
        return retrieve._tree_embedding_scores([key], nodes)

    # One query first: a box with no index answers nothing, and asking every parent
    # would spend the whole pass to learn that.
    first = next((k for k, n in nodes.items() if isinstance(n, dict) and _child_keys(n)), None)
    if first is not None and embed_fn(first):
        stats = reach_stats(nodes, match_fn, embed_fn, tree_embedding_floor(retrieve._load_retrieval_config()))
    else:
        stats = reach_stats(nodes, match_fn)
        stats["embedding"] = {"available": False, "reason": embedding_silence(retrieve)}
    stats["scope"] = ("top-level counts: the lexical matcher (_match_nodes) alone. embedding: the same pass "
                      "with every node at or above the tree-lane cosine floor added, which is the matched "
                      "set retrieval holds before its whole-branch, sibling and depth-cap steps")
    return stats


def callsite_scan(root, globs=SCAN_GLOBS) -> dict:
    """Lines that pass the fuzzy node finder a --text argument holding a category placeholder."""
    root = Path(root)
    files = set()
    for pattern in globs:
        files.update(p for p in root.glob(pattern) if p.is_file())
    sites, naming, passing, scanned = [], 0, 0, 0
    for path in sorted(files):
        rel = path.relative_to(root).as_posix()
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError as exc:
            raise Unreadable("cannot read %s: %s" % (rel, exc))
        scanned += 1
        at = 0
        while at < len(lines):
            line, lineno = lines[at], at + 1
            at += 1
            if not FINDER_RE.search(line):
                continue
            while line.rstrip().endswith("\\") and at < len(lines):  # a continued shell call is one call
                line += "\n" + lines[at]
                at += 1
            naming += 1
            arguments = [next(group for group in found.groups() if group is not None)
                         for found in TEXT_ARG_RE.finditer(line)]
            if not arguments:
                continue
            passing += 1
            if any(CATEGORY_PLACEHOLDER_RE.search(argument) for argument in arguments):
                sites.append("%s:%d" % (rel, lineno))
    if not scanned:
        raise Unreadable("no skill or script files found under %s" % root)
    return {
        "files_scanned": scanned,
        "lines_naming_the_node_finder": naming,
        "lines_passing_text_to_the_node_finder": passing,
        "fuzzy_category_to_node_sites": len(sites),
        "sites": sites,
        "scope": ("lines of the scanned instruction and script files, prose and comments included, so a "
                  "line that warns against the shape counts too. A site passes the node finder a --text "
                  "argument holding a category placeholder: braces, angle brackets or a shell variable "
                  "whose text contains 'categor'. Not read: core/scripts/tests/, and code that reaches "
                  "the matcher without the shell wrapper"),
    }


def dead_slot_stats(nodes: dict, beliefs_doc, transitions_doc) -> dict:
    """Fields and files with a reader and no writer. A doc of None means the file is absent."""
    records = [n for n in nodes.values() if isinstance(n, dict)]
    tagged = sum(1 for n in records if n.get("provenance"))

    def _entries(doc):
        if doc is None:
            return None
        if isinstance(doc, list):
            return len(doc)
        if isinstance(doc, dict):
            return sum(len(v) for v in doc.values() if isinstance(v, (list, dict)))
        return 0

    return {
        "nodes": len(records),
        "nodes_with_provenance_tag": tagged,
        "nodes_with_confidence": sum(1 for n in records if n.get("confidence") is not None),
        "belief_file_entries": _entries(beliefs_doc),
        "transition_file_entries": _entries(transitions_doc),
    }


def ledger_stats(rows: list) -> dict:
    records = [r for r in rows if isinstance(r, dict)]
    by_store = collections.Counter(str(r.get("store")) for r in records)
    tree_verdicts = collections.Counter(str(r.get("verdict")) for r in records if r.get("store") == "tree")
    return {
        "events": len(records),
        "events_by_store": dict(by_store.most_common()),
        "tree_events": by_store.get("tree", 0),
        "tree_events_by_verdict": dict(tree_verdicts.most_common()),
    }


# ---------------------------------------------------------------------------
# Loading (read-only)
# ---------------------------------------------------------------------------

def _file_facts(path) -> dict:
    stat = os.stat(path)
    return {"bytes": stat.st_size,
            "mtime": datetime.fromtimestamp(stat.st_mtime, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")}


def read_jsonl(path) -> tuple:
    """(records, facts). Plain read; never repairs, never writes."""
    path = str(path)
    if not os.path.exists(path):
        raise Unreadable("missing: %s" % path)
    records, bad = [], 0
    with open(path, "r", encoding="utf-8", errors="replace") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                records.append(json.loads(line))
            except ValueError:
                bad += 1
    facts = _file_facts(path)
    facts["unparseable_lines"] = bad
    if facts["bytes"] > 0 and not records:
        raise Unreadable("%s: %d bytes parsed to 0 records" % (path, facts["bytes"]))
    return records, facts


def read_label_store(world, store: str) -> tuple:
    """(records, facts) of one store whose records carry a category label."""
    rows, facts = read_jsonl(Path(world) / LABEL_STORES[store][0])
    if store == "goals":
        goals = [g for asp in rows if isinstance(asp, dict) for g in (asp.get("goals") or [])]
        if not goals:
            raise Unreadable("aspirations.jsonl: no goals found in %d aspirations" % len(rows))
        rows = goals
    return rows, facts


def read_yaml(path):
    """Parsed document, or None when the file is absent. A file that fails to parse is unreadable."""
    path = str(path)
    if not os.path.exists(path):
        return None
    import yaml  # type: ignore
    try:
        with open(path, "r", encoding="utf-8") as handle:
            return yaml.safe_load(handle)
    except (OSError, yaml.YAMLError) as exc:
        raise Unreadable("cannot parse %s: %s" % (path, exc))


def _load_tree() -> dict:
    import tree  # type: ignore
    data = tree.safe_read_tree()
    if not isinstance(data, dict) or not isinstance(data.get("nodes"), dict) or not data["nodes"]:
        raise Unreadable("tree index missing, invalid or empty")
    return data


def _git_head(root):
    try:
        out = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=str(root),
                             capture_output=True, text=True, timeout=20)
        return out.stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        return None


def run(sections) -> tuple:
    from _paths import WORLD_DIR, PROJECT_ROOT  # type: ignore
    world, root = Path(WORLD_DIR), Path(PROJECT_ROOT)
    started = time.time()
    doc = {"schema_version": SCHEMA_VERSION,
           "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S"),
           "git_head": _git_head(root), "sections": {}, "sources": {}, "errors": {}}
    try:
        tree_data = _load_tree()
        nodes = tree_data["nodes"]
        doc["sources"]["tree_index"] = _file_facts(world / "knowledge" / "tree" / "_tree.yaml")
    except (Unreadable, OSError) as exc:
        doc["errors"]["tree_index"] = str(exc)
        return doc, 2

    def section(name, fn):
        if name not in sections:
            return
        t0 = time.time()
        try:
            result = fn()
        except Unreadable as exc:
            doc["errors"][name] = str(exc)
            return
        except Exception as exc:  # an engine internal changed shape: say so, never print a zero
            doc["errors"][name] = "%s: %s" % (type(exc).__name__, exc)
            return
        result["elapsed_s"] = round(time.time() - t0, 2)
        doc["sections"][name] = result

    section("levels", lambda: level_stats(nodes))

    def _emitter():
        known = [n for n in nodes.values() if isinstance(n, dict)]
        null = sum(1 for n in known if "confidence" in n and n["confidence"] is None)
        absent = sum(1 for n in known if "confidence" not in n)
        return emitter_stats(read_emitter_sources(root), absent, null)

    section("emitter", _emitter)

    def _labels():
        try:
            categories, state = registry.read(world / "config" / "categories.yaml")
        except registry.RegistryError as exc:
            raise Unreadable(str(exc))
        doc["sources"]["category_registry"] = {"state": state, "categories": len(categories),
                                               "problems": len(registry.problems(categories, nodes))}
        index, out, everywhere = registry.Index(categories), {}, collections.Counter()
        for store, (_rel, active_only) in LABEL_STORES.items():
            rows, doc["sources"][store] = read_label_store(world, store)
            labels = label_counts(rows, active_only)
            everywhere.update(labels)
            out[store] = {**label_stats(rows, nodes.keys(), active_only=active_only),
                          **registry_stats(labels, index)}
        out["all_stores"] = {"distinct_labels": len(everywhere), **registry_stats(everywhere, index)}
        out["scope"] = "live file of each store; archives are not unioned"
        return out

    section("labels", _labels)

    section("reach", lambda: reach_section(nodes, tree_data.get("entity_index") or {}))
    section("callsites", lambda: callsite_scan(root))
    section("dead_slots", lambda: dead_slot_stats(
        nodes, read_yaml(world / "knowledge" / "beliefs.yaml"),
        read_yaml(world / "knowledge" / "transitions.yaml")))

    def _ledger():
        rows, facts = read_jsonl(world / "confidence-calibration-ledger.jsonl")
        doc["sources"]["confidence_ledger"] = facts
        return ledger_stats(rows)

    section("ledger", _ledger)
    doc["elapsed_s"] = round(time.time() - started, 2)
    return doc, (2 if doc["errors"] else 0)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Read-only census for the knowledge-model plan.")
    parser.add_argument("--sections", default=",".join(SECTIONS),
                        help="comma-separated subset of: " + ", ".join(SECTIONS))
    parser.add_argument("--pretty", action="store_true", help="indent the JSON")
    args = parser.parse_args(argv)
    wanted = [s.strip() for s in args.sections.split(",") if s.strip()]
    unknown = [s for s in wanted if s not in SECTIONS]
    if unknown or not wanted:
        print("unknown section(s): %s" % ", ".join(unknown or ["<none>"]), file=sys.stderr)
        return 3
    doc, code = run(wanted)
    print(json.dumps(doc, indent=2 if args.pretty else None, sort_keys=False))
    return code


if __name__ == "__main__":
    sys.exit(main())
