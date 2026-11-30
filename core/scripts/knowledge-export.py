"""knowledge-export — read the Mind's knowledge stores, project them safe, emit a bundle.

The store-I/O wrapper around the pure :mod:`knowledge_projection` core. Reads the tree
index + reasoning-bank + guardrails + hypotheses from ``WORLD_PATH``, builds a
:class:`~knowledge_projection.Redactor` from the box's agent names, workspace paths, and
environment secret VALUES, then writes a filtered + redacted + shape-preserving JSON
bundle (the kid-facing wiki). Intended as a PERIODIC job (PEARL §10.7 P3-4) that
regenerates the projected bundle the env-server serves read-only — NOT a request-time
endpoint.

Secret hygiene: env secret values are loaded ONLY to strip them OUT of the output
(redaction). They are never logged, echoed, or written anywhere but as the replacement
target ``[redacted]`` (guard-724).
"""

from __future__ import annotations

import datetime
import json
import os
import re
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import yaml  # noqa: E402 — PyYAML, available in the framework venv

from _paths import AGENTS_PARENT_DIR

# The SHARED atomic-write policy (tmp -> os.replace with backoff -> in-place fallback),
# taken as the LOCAL backend EXPLICITLY rather than through ``get_backend()``. The
# bundle is an export ARTIFACT at an arbitrary ``--out`` path, not a governed store:
# under an own-cloud deployment ``get_backend()`` returns a backend whose
# ``atomic_write`` does an S3 PUT of the target and hands the callback an in-memory
# buffer — so the bundle would be shipped to object storage instead of the local path
# the reader actually opens, and the fsync below would raise ``UnsupportedOperation``
# on a handle with no ``fileno``. Both were MEASURED here before this line was written.
# Never inherit the caller's storage backend for a non-store write (guard-955, rb-2983).
from storage_backend import LocalBackend  # noqa: E402
from knowledge_projection import (  # noqa: E402
    FRAMEWORK_TREE_ROOT,
    KNOWLEDGE_COUNT_KEYS,
    SEEDED_TREE_ROOTS,
    ProjectedBundle,
    Redactor,
    _node_key,
    _record_id,
    exposure_candidate,
    exposure_counts,
    handle_inputs_present,
    is_domain_tree_node,
    project,
    resolve_goal_handle,
    resolve_item_handle,
)

#: Env var name suffixes whose VALUES are stripped from exposed text (never their names).
_SECRET_SUFFIXES = ("_KEY", "_TOKEN", "_SECRET", "_PASSWORD")

#: Env var holding the per-environment secret that keys the published goal handles
#: (:func:`knowledge_projection.goal_handle`). ABSENT IS A SUPPORTED STATE: the board is
#: then published with no handles and every addressed write resolves to nothing — the
#: fail-closed degradation, which is why nothing here raises on a missing key.
#:
#: The ``_SECRET`` suffix is chosen, not incidental: it lands this value in
#: :func:`_secret_values`, so if the secret ever appears verbatim inside a projected
#: string the redactor strips it — defense in depth on top of never emitting it.
#:
#: ⚠ PROVISIONING: this is per-ENVIRONMENT, not per-box. Every box serving one
#: ``ENVIRONMENT_ID`` must hold the same value, because the export can run on one box and
#: the resolve on another. Divergent secrets fail closed and SILENTLY (writes resolve to
#: nothing); no parity check covers this today — see the goal note for .
_GOAL_HANDLE_SECRET_VAR = "KNOWLEDGE_HANDLE_SECRET"


def _generated_at() -> str:
    """Naive ISO 8601 UTC stamp — the bundle's freshness marker ().

    Without this the served bundle is a PRE-PROJECTED artifact with no age: every
    ``/knowledge/*`` route happily returns whatever the last export wrote, however
    old, and a failed or unscheduled export is indistinguishable from a current one
    from the serving side. The hourly ``mind-knowledge-export@.timer`` reduces how
    often that happens but cannot make it detectable — a timer that stops firing
    (box down, stale seed, export FATAL) leaves the previous bundle in place and
    silent. The stamp is the detection mechanism, not the timer.

    Shape matches the repo-wide naive-no-suffix convention (CLAUDE.md "Naming
    Rules"), but is derived from ``timezone.utc`` EXPLICITLY rather than from a bare
    ``now()``: this script's production caller is a systemd unit on the sidecar box,
    which does NOT inherit the ``TZ=UTC`` env that ``.claude/settings.json`` pins on
    agent boxes. A bare ``now()`` there would silently stamp box-local time and make
    every age comparison wrong by the offset.
    """
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")


def _read_jsonl(path: Path, *, malformed: list[str] | None = None) -> list[dict[str, object]]:
    """Parse a JSONL store into a list of dicts. Missing file → []; bad lines skipped.

    A skipped line (it does not parse, or it is not an object) is appended to ``malformed``
    when the caller passes a list, so the caller can tell an unreadable store from an empty
    one (:func:`world_store_evidence`).
    """
    out: list[dict[str, object]] = []
    if not path.is_file():
        return out
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            if malformed is not None:
                malformed.append(line)
            continue
        if isinstance(rec, dict):
            out.append(rec)
        elif malformed is not None:
            malformed.append(line)
    return out


def _humanize_key(key: str) -> str:
    """Turn a kebab-case node key into a readable title.

    ``"9-action-matrix-design"`` → ``"Action matrix design"``; a leading numeric segment
    (tree ordering) is dropped.
    """
    s = re.sub(r"^\d+-", "", key or "").replace("-", " ").replace("_", " ").strip()
    return s[:1].upper() + s[1:] if s else key


#: Cap on the per-node markdown body carried into the export bundle (chars). PEARL renders
#: the full article; 32K bounds the very largest nodes without truncating normal ones.
_NODE_BODY_CAP = 32_000


def _strip_front_matter(text: str) -> str:
    """Return the markdown body after a leading ``---``-fenced YAML front-matter block.

    A node ``.md`` opens with ``---\\n<yaml>\\n---\\n<body>``. Strip that block so the
    exported body is prose only — the front matter carries framework-internal fields
    (topic, last_update_trigger, agent/session ids) that must never reach the kid-facing
    UI. A file with no front matter (or an unterminated fence) is returned unchanged.
    """
    if not text.startswith("---"):
        return text
    lines = text.split("\n")
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            return "\n".join(lines[i + 1:]).lstrip("\n")
    return text  # unterminated fence → treat the whole file as body (malformed front matter)


def node_body_path(tree_dir: Path, file_rel: str) -> Path | None:
    """Where a node's ``.md`` lives on disk, or ``None`` for an empty ``file`` field.

    ``file_rel`` is the node ``file`` field — a repo-relative path shaped like
    ``world/knowledge/tree/<cat>/<node>.md``. Resolve it under ``tree_dir`` by dropping the
    ``world/knowledge/tree`` prefix. Shared by the export and the member-edit applier
    (g-335-1726), so an edit writes the same file the export publishes the body from.
    """
    if not file_rel:
        return None
    parts = file_rel.strip("/").split("/")
    if parts[:3] == ["world", "knowledge", "tree"]:
        parts = parts[3:]
    if not parts:
        return None
    return tree_dir.joinpath(*parts)


def _read_node_body(tree_dir: Path, file_rel: str) -> tuple[str, bool]:
    """Read a node's ``.md`` body (front matter stripped, capped) for the export bundle.

    Returns ``(body, truncated)``. ``truncated`` is True when the body ran past
    :data:`_NODE_BODY_CAP` and was cut to it. A cut body reads exactly like a whole one of
    the cap's length, so only this reader can say which it is (g-335-1726 finding 7). It is
    the member-edit applier's ``view_truncated`` test, applied to the same text.

    Any read failure → ``("", False)`` (a missing/unreadable body must never fail the
    export; the node still carries its summary).
    """
    path = node_body_path(tree_dir, file_rel)
    if path is None:
        return "", False
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return "", False
    body = _strip_front_matter(text)
    return body[:_NODE_BODY_CAP], len(body) > _NODE_BODY_CAP


#: Where ``_tree.yaml`` is looked for, in preference order. The FIRST entry is the
#: framework convention every other reader shares (``<world>/knowledge/tree`` — CLAUDE.md,
#: ``tree.py``, ``retrieve.sh``) and stays first so a conformant world is never ambiguous.
#: The second is the mind-sidecar layout: ``bootstrap.sh`` has set
#: ``WORLD_PATH=<workspace>/knowledge`` and created ``<workspace>/knowledge/tree`` since
#: 5996fa7 (2026-07-17) and has never written the conformant path — so ``<world>/tree`` is
#: not drift to be migrated away, it is a second live layout with 402 nodes in it.
_TREE_LAYOUTS: tuple[tuple[str, ...], ...] = (("knowledge", "tree"), ("tree",))

#: How a retained record NAMES a layout (): its path under the world, ``/``-joined. A
#: record is read back up to 30 days after it is written, so it carries neither a position (the
#: order above can change) nor a path to act on (it is data, and a damaged one must not steer a
#: write). :func:`tree_dir_for_layout` accepts only these strings.
_TREE_LAYOUT_NAMES: tuple[str, ...] = tuple("/".join(parts) for parts in _TREE_LAYOUTS)


def _tree_layouts_present(world_path: Path) -> list[tuple[int, Path]]:
    """Every layout directory that carries a ``_tree.yaml``, as ``(position, dir)``.

    Position 0 is the framework layout. The INDEX decides, never the directory (g-374-901).
    """
    found: list[tuple[int, Path]] = []
    for i, parts in enumerate(_TREE_LAYOUTS):
        candidate = world_path.joinpath(*parts)
        if (candidate / "_tree.yaml").is_file():
            found.append((i, candidate))
    return found


def _announce_non_conformant(world_path: Path, candidate: Path) -> None:
    print(
        f"[knowledge-export] WARNING: tree index found at non-conformant "
        f"{candidate} (framework layout is {world_path / 'knowledge' / 'tree'}). "
        f"Exporting it, but every OTHER framework tree reader will read it as EMPTY.",
        file=sys.stderr,
    )


def _resolve_tree_dir(world_path: Path) -> Path | None:
    """The FIRST layout directory whose ``_tree.yaml`` this world has, or ``None`` ().

    Selection is by PRESENCE OF THE INDEX, never by presence of the directory — an empty
    ``knowledge/tree/`` next to a populated ``tree/`` must not shadow it. That is the exact
    regression a "just mkdir the conformant path in the provisioner" fix would have
    introduced, so the ordering above decides which layout wins a key clash in the export,
    and which layout a retained record that names none is settled against (a record written
    before layouts were named). The export reads every layout that has an index
    (:func:`read_tree_nodes`), and each writer (member edit, forget, undo, erase) works on
    the layout its note lives in (:func:`tree_dir_for_layout`).

    Taking the non-conformant branch is announced on stderr: a compatibility fallback that
    is silent is indistinguishable from the empty world it produces, which is the whole
    defect this function exists to end (g-368-34; ``communication-clarity.md`` rule 5 —
    the objection to fallbacks is that they MASK the source of a failure).
    """
    found = _tree_layouts_present(world_path)
    if not found:
        return None
    position, candidate = found[0]
    if position:
        _announce_non_conformant(world_path, candidate)
    return candidate


def tree_dir_for_layout(world_path: Path, layout: object) -> Path | None:
    """The directory the layout called ``layout`` has in this world, or ``None`` ().

    The writers' counterpart of :func:`_resolve_tree_dir`: that one answers "the first layout
    with an index", this one answers "the layout THIS note lives in". Only a name from
    ``_TREE_LAYOUT_NAMES`` resolves, and only while that layout still has its index. Anything
    else is ``None``: an unknown name, a non-string, a path, a layout whose index is gone. A
    writer that cannot find the tree a note lived in must do nothing; falling back to the first
    layout would settle the note against a tree it was never in, which is the defect this
    function exists to end. The non-conformant layout is announced, as
    :func:`_resolve_tree_dir` announces it.
    """
    for position, candidate in _tree_layouts_present(world_path):
        if layout == _TREE_LAYOUT_NAMES[position]:
            if position:
                _announce_non_conformant(world_path, candidate)
            return candidate
    return None


def world_store_evidence(world_path: Path) -> dict[str, int]:
    """Byte counts for the stores this world holds, whatever the bundle ended up saying.

    The positive control for an all-zero bundle (``guard-2298``: print the unfiltered
    population beside the zero). A world with readable bytes here and zeros in the bundle
    is a BROKEN EXPORT; a world with zeros here is simply new, and must still export.

    Guardrail and reasoning-bank evidence counts only rows :func:`exposure_candidate` keeps,
    i.e. rows the projection could ever export. Raw file bytes were the wrong measure: a new
    world holds the provisioner's birth guardrail (cites a framework goal, hidden by design),
    so its file read as "holds knowledge" and the refusal fired on an honest empty export,
    leaving the member no bundle at all (g-386-05). Filtering by the candidacy test keeps the
    gate for the case it protects (an exposable row the projection failed to export) with no
    new refusal rule. Tree and pipeline evidence keep raw bytes.

    A line :func:`_read_jsonl` skips counts as evidence too. Whether it held an exposable row
    cannot be known, so a store whose lines do not parse is a broken store, not a new one.
    Counting only parsed candidates read a fully corrupt store as empty and exported zeros
    with rc 0 (g-386-05 close review, note 1).
    """
    out: dict[str, int] = {}
    tree_dir = _resolve_tree_dir(world_path)
    if tree_dir is not None:
        try:
            out["tree_index_bytes"] = (tree_dir / "_tree.yaml").stat().st_size
        except OSError:
            pass
    for name, kind in (
        ("reasoning-bank.jsonl", "lesson"),
        ("guardrails.jsonl", "guardrail"),
        ("pipeline.jsonl", None),
    ):
        try:
            size = (world_path / name).stat().st_size
        except OSError:
            continue
        if kind is not None:
            malformed: list[str] = []
            size = sum(
                len(json.dumps(r))
                for r in _read_jsonl(world_path / name, malformed=malformed)
                if exposure_candidate(kind, r)
            ) + sum(len(line) for line in malformed)
        if size:
            out[name] = size
    return {k: v for k, v in out.items() if v}


def _degrade(
    status: dict[str, object] | None, path: Path, error: str
) -> list[dict[str, object]]:
    """Record a tree-index read failure on ``status`` and return an empty node list.

    Called on the two unreadable-index paths in :func:`read_tree_nodes`. The message names
    the MEASURED condition (the exception class and text, or the actual root type) rather
    than a generic "could not read" — a degrade whose reason is generic is only marginally
    better than the silent failure it replaces (guard-1946).
    """
    if status is not None:
        status["degraded"] = True
        status["store"] = "tree"
        status["path"] = str(path)
        status["error"] = error
    print(
        f"[knowledge-export] WARNING: tree index at {path} is unreadable ({error}). "
        f"Exporting tree=0 and marking the bundle degraded so the failure is visible to a "
        f"reader rather than hidden behind a stale bundle.",
        file=sys.stderr,
    )
    return []


def _read_layout_nodes(
    tree_dir: Path, body_dirs: Sequence[Path], *, status: dict[str, object] | None = None
) -> list[dict[str, object]]:
    """Read ONE layout's ``_tree.yaml`` into node dicts shaped for :func:`project`.

    ``body_dirs`` are the directories a node's ``.md`` is looked for in, in order: this
    layout first, then any other layout that has an index (see :func:`read_tree_nodes`).

    Uses the index-level ``summary`` (already in the tree yaml) and a humanized key for the
    title. ``category`` is taken from the node ``file`` path so the projection's
    system/-subtree suppression works on the reliable path segment. Each DOMAIN node also
    carries its full ``.md`` ``body`` (front matter stripped, capped) so the kid-facing UI
    can render the article on click, and ``body_truncated``, which says whether the cap cut
    that body; framework (``system/``) node bodies are NOT read — the
    projection suppresses that subtree anyway, so skipping the read keeps framework bodies
    out of memory entirely (defense in depth) and halves the per-export file reads.

    Two index shapes beyond the canonical one are handled, both measured live across 18
    sidecar worlds (g-368-53, filed off g-369-49):

    * A **flat string mapping** (``<key>: "<filename>.md"``) instead of a node mapping —
      2 of 18 indexes. Coerced to ``{"file": <str>}``; everything downstream already
      derives category and body from ``file``, and ``top_level_category`` strips the
      extension, so a coerced node classifies exactly like a canonical one (verified: the
      framework root ``system.md`` still reads non-domain, so the coercion cannot leak a
      framework body).
    * An **unparseable or non-mapping index** — 5 of 18. Reported through ``status``
      rather than raised, so the caller writes a bundle that SAYS it is degraded instead
      of dying and leaving the previous (hollow) bundle in place, where a malformed index
      is byte-indistinguishable from a healthy no-op.

    A third shape, measured after those two: a **list element with no ``key:``** — what a
    resident writes by hand (``topic:``, ``file:``, ``summary:`` per entry; 12 notes in the
    internal demo env, g-374-896). Its key is the ``topic:``, else the stem of ``file:``.
    Without that every such node published ``key ''`` and ``title ''``.

    ``status``, when a dict is passed, is populated in place on the degraded path and left
    untouched on the healthy one — so ``status.get("degraded")`` is the caller's test.
    """
    tree_yaml = tree_dir / "_tree.yaml"
    # DEFECT C (). The exception classes are deliberate and narrow (guard-373 —
    # never a blanket ``except Exception``, which would mask a bug in this reader as a
    # benign degrade):
    #   * ``yaml.YAMLError``     — the ScannerError/ParserError parent (a stray backtick,
    #                              an unquoted structural marker; guard-610 is the WRITE
    #                              side of the same defect).
    #   * ``UnicodeDecodeError`` — corrupt bytes. It is a ``ValueError``, NOT an
    #                              ``OSError``, so an ``(OSError, YAMLError)`` tuple would
    #                              let it escape silently (guard-2441).
    #   * ``OSError``            — the index vanished or is unreadable between the
    #                              ``is_file()`` probe in ``_resolve_tree_dir`` and here.
    try:
        data = yaml.safe_load(tree_yaml.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        return _degrade(status, tree_yaml, f"{type(exc).__name__}: {exc}")
    # ``safe_load(x) or {}`` does NOT cover valid-YAML-that-is-not-a-mapping: ``or``
    # substitutes only on a falsey value, so a non-empty list or a bare scalar reaches
    # ``.get`` and raises ``AttributeError``. Guard it STRUCTURALLY rather than catching
    # that AttributeError — catching it would make a bug in this function
    # indistinguishable from the malformed input it guards against (guard-2441,
    # guard-1946).
    if data is None:
        data = {}
    if not isinstance(data, dict):
        return _degrade(
            status, tree_yaml, f"index root is {type(data).__name__}, expected a mapping"
        )
    # DEFECT F1/F3 (). The root guard above stopped ONE LEVEL SHORT: ``nodes``
    # itself was unguarded, so ``nodes: 42`` and ``nodes: true`` reached ``for n in
    # nodes`` and raised TypeError — the die-instead-of-degrade behaviour DEFECT C was
    # written to eliminate, surviving one level down — while ``nodes: "a-string"``
    # iterated its CHARACTERS and rendered as a clean empty world. Guard it
    # STRUCTURALLY, exactly as the root is guarded and for the same reason: catching
    # the TypeError would make a bug in this reader indistinguishable from the
    # malformed input it guards against (guard-2441, guard-1946).
    #
    # An ABSENT ``nodes`` key is NOT malformed — an index with no nodes is an honest
    # empty world — so only ``None`` becomes ``{}``. ``{}`` and ``[]`` pass the
    # isinstance check and yield zero naturally. Every other type (str, int, bool,
    # float) degrades with a NAMED cause, because those render identically to an empty
    # world and a reader has no way to tell them apart otherwise. Note ``or {}`` was
    # the original and cannot do this job: it substitutes on any falsey value, so
    # ``nodes: false`` and ``nodes: 0`` would pass as "empty" while being malformed.
    nodes = data.get("nodes")
    if nodes is None:
        nodes = {}
    if not isinstance(nodes, (dict, list)):
        return _degrade(
            status,
            tree_yaml,
            f"index `nodes` is {type(nodes).__name__}, expected a mapping or a list",
        )
    out: list[dict[str, object]] = []
    if isinstance(nodes, dict):
        items = nodes.items()
    else:  # tolerate a list-of-nodes shape
        # DEFECT F2 (): this generator used to filter with ``if isinstance(n,
        # dict)``, which dropped every element BEFORE the string coercion below could
        # reach it — so a list of filename STRINGS (the list analogue of the flat
        # mapping DEFECT B exists to handle) exported zero nodes from a perfectly
        # healthy index. Yield every element and let the ONE coercion + guard in the
        # loop body decide, so the dict and list shapes cannot diverge again.
        items = (
            (str(n.get("key") or n.get("topic") or "") if isinstance(n, dict) else "", n)
            for n in nodes
        )
    for key, node in items:
        # DEFECT B (): a flat ``<key>: "<filename>.md"`` index maps every node to a
        # STRING, so the guard below dropped all of them and the export read tree=0 while
        # the index was perfectly healthy. Coerce before the guard, not inside it.
        if isinstance(node, str):
            node = {"file": node}
            # A LIST element carries no mapping key to supply one, so derive it from
            # the filename — the list analogue of what the flat mapping gives for free
            # (F2, ). Without this every list-of-strings node falls to
            # ``_okf_safe_key``'s "node" fallback and they collide into
            # node/node-2/node-3 with empty titles, which is "not dropped" only in the
            # narrowest sense. ``key or`` so the dict branch's real key always wins.
            key = key or Path(str(node["file"])).stem
        if not isinstance(node, dict):
            continue
        file_rel = str(node.get("file") or "")  # file path → top-level category + body source
        # A dict with neither ``key:`` nor ``topic:`` still has a file, and the file's stem
        # is the key the string branch above gives its nodes ().
        key = key or (Path(file_rel).stem if file_rel else "")
        # Read the full body ONLY for domain nodes (see docstring — framework bodies are
        # suppressed downstream, so we never even load them). A body missing from this
        # layout is looked up in the others: the note was written under the other layout's
        # directory while its index entry sits here, or the reverse.
        body, body_truncated = "", False
        if is_domain_tree_node(file_rel):
            for body_dir in body_dirs:
                body, body_truncated = _read_node_body(body_dir, file_rel)
                if body:
                    break
        out.append(
            {
                "key": key,
                "title": _humanize_key(key),
                "summary": str(node.get("summary") or ""),
                "body": body,
                # True when ``body`` is the first _NODE_BODY_CAP characters of a longer one.
                # project() reads it and never marks such a row ``unredacted``.
                "body_truncated": body_truncated,
                "parent": str(node.get("parent") or ""),
                "children": [str(c) for c in (node.get("children") or []) if c],
                "category": file_rel,
                # Present on 1379/1379 nodes in the live index (measured 2026-08-12).
                # DATE-ONLY ("2026-04-28"), never an instant — so a consumer computing
                # "changed since X" has ONE-DAY granularity and must compare dates, not
                # timestamps. Treating this as midnight and comparing against an instant
                # silently drops every same-day change, which for a what-changed view
                # means hiding exactly the newest learning ().
                "last_updated": str(node.get("last_updated") or ""),
            }
        )
    return out


def _read_tree_layout_nodes(
    world_path: Path,
    *,
    status: dict[str, object] | None = None,
    warn_multiple: bool = True,
) -> list[tuple[str, dict[str, object]]]:
    """Every tree node the world holds, as ``(layout name, node)`` (, ).

    Each layout is read by :func:`_read_layout_nodes`, the framework layout first. A node
    whose key an EARLIER layout already supplied is dropped (the framework layout wins a
    clash; keys within one layout are never deduplicated, and an empty key never clashes),
    and a node whose body is missing from its own layout is looked up in the others. Before
    this the first index decided and the rest were never read, so a seeded-empty
    ``knowledge/tree/_tree.yaml`` hid a populated ``tree/``: 164 notes in 11 sidecar
    vessels and 12 in the internal demo env exported as three root headings (g-374-896).

    The ONE reader behind the export and :func:`resolve_item`. The export drops the layout
    name (:func:`read_tree_nodes`); the resolver keeps it, so a handle resolves over exactly
    the nodes the bundle published and a writer is told which layout the note lives in.
    ``warn_multiple`` is the "several layouts carry an index" notice, which is about the
    export and is not repeated by a writer.
    """
    layouts = _tree_layouts_present(world_path)
    dirs = [tree_dir for _, tree_dir in layouts]
    for position, tree_dir in layouts:
        if position:
            _announce_non_conformant(world_path, tree_dir)
    if warn_multiple and len(dirs) > 1:
        print(
            f"[knowledge-export] WARNING: {len(dirs)} tree layouts carry an index; the notes of "
            f"{', '.join(str(d) for d in dirs[1:])} are exported beside those of {dirs[0]}.",
            file=sys.stderr,
        )
    out: list[tuple[str, dict[str, object]]] = []
    claimed: set[str] = set()  # keys supplied by EARLIER layouts
    for position, tree_dir in layouts:
        body_dirs = [tree_dir, *(d for d in dirs if d != tree_dir)]
        taken: set[str] = set()
        for node in _read_layout_nodes(tree_dir, body_dirs, status=status):
            key = str(node["key"])
            if key and key in claimed:
                continue
            out.append((_TREE_LAYOUT_NAMES[position], node))
            if key:
                taken.add(key)
        claimed |= taken
    return out


def read_tree_nodes(
    world_path: Path,
    *,
    status: dict[str, object] | None = None,
) -> list[dict[str, object]]:
    """Every tree node the world holds, across the layouts that carry an index ().

    See :func:`_read_tree_layout_nodes`. The nodes are exactly what the bundle publishes: the
    layout a node was read from is not part of them.
    """
    return [node for _layout, node in _read_tree_layout_nodes(world_path, status=status)]


def _tree_note_paths(world_path: Path) -> set[str]:
    """The note files the tree layouts hold, as paths relative to their layout directory.

    A note is a ``.md`` file outside the framework subtree whose name does not start with
    ``_`` or ``.``, and which is not one of the root headings at the top of a layout: the
    seeded three (:data:`SEEDED_TREE_ROOTS`) and the framework root's own ``system.md``,
    which a seeded vessel carries beside them. Both layouts are walked whether or not they
    carry an index, so a layout of notes with no index counts, and a path both layouts hold
    counts once. Names only: no file is opened.
    """
    found: set[str] = set()
    for parts in _TREE_LAYOUTS:
        base = world_path.joinpath(*parts)
        for dirpath, dirnames, filenames in os.walk(base):
            rel_dir = Path(dirpath).relative_to(base)
            at_top = rel_dir == Path(".")
            # Pruned in place, which is how os.walk is told not to descend.
            dirnames[:] = [
                d for d in dirnames
                if not d.startswith(".") and not (at_top and d == FRAMEWORK_TREE_ROOT)
            ]
            for name in filenames:
                stem, ext = os.path.splitext(name)
                if ext != ".md" or name.startswith(("_", ".")):
                    continue
                if at_top and (stem in SEEDED_TREE_ROOTS or stem == FRAMEWORK_TREE_ROOT):
                    continue
                found.add((rel_dir / name).as_posix())
    return found


def measure_exposure_gap(
    world_path: Path,
    tree_nodes: Sequence[Mapping[str, object]],
    hypotheses: Sequence[Mapping[str, object]],
    guardrails: Sequence[Mapping[str, object]],
    reasoning: Sequence[Mapping[str, object]],
) -> dict[str, dict[str, int]]:
    """What each store holds that the bundle does not carry ().

    ``{store: {"present": n, "exported": m, "gap": n - m}}`` for the stores where ``n > m``,
    and ``{}`` when the bundle covers everything every store holds. Nothing else can tell a
    seeded vessel that exports nothing it holds from one that holds nothing: the all-zero
    refusal in :func:`main` never fires there, because the three seeded roots make
    ``counts.tree`` 3.

    The tree is counted from disk: ``present`` is the note files under both layouts
    (:func:`_tree_note_paths`) and ``exported`` is those a node of the bundle names. A note no
    index lists, or one whose key an earlier layout already took, is held and not exported.
    The other stores are counted by :func:`knowledge_projection.exposure_counts`.

    Counts only, never an item name or a path. NOT covered: a store line that does not parse
    (:func:`_read_jsonl` skips it before anything is counted) and a node exported with an
    empty body.
    """
    covered: set[str] = set()
    for node in tree_nodes:
        file_rel = str(node.get("category") or "")
        path = node_body_path(Path(), file_rel)
        if path is not None and is_domain_tree_node(file_rel):
            covered.add(path.as_posix())
    present = _tree_note_paths(world_path)
    held = {
        "tree": {"present": len(present), "exported": len(present & covered)},
        **exposure_counts(
            tree_nodes=tree_nodes, hypotheses=hypotheses, guardrails=guardrails, reasoning=reasoning
        ),
    }
    return {
        store: {**c, "gap": c["present"] - c["exported"]}
        for store, c in held.items()
        if c["present"] > c["exported"]
    }


def _agent_names(project_root: Path) -> list[str]:
    """Agent directory names under ``agents/`` — redacted to "the agent" in output."""
    agents = project_root / AGENTS_PARENT_DIR
    if not agents.is_dir():
        return []
    return [p.name for p in agents.iterdir() if p.is_dir() and not p.name.startswith(".")]


def _read_self(project_root: Path, env: Mapping[str, str]) -> tuple[dict[str, object], str]:
    """Read the bound agent's ``self.md`` -> ``(front_matter, body)``; ``({}, "")`` on any miss.

    Store I/O only -- the projection/redaction decision lives in
    :func:`knowledge_projection.project_self`, per PEARL 10.3 filter-at-the-source.

    Agent resolution is deliberately narrow and fail-closed. ``MIND_AGENT`` is the
    framework's ONE agent-resolution mechanism (CLAUDE.md "Agent-Session Binding"), so it
    wins. A sidecar environment holds exactly one agent, and that unambiguous case is the
    fallback. Two or more agent dirs with no binding is AMBIGUOUS, and guessing there
    would publish one agent's identity under another's environment -- so it returns
    nothing. An absent, empty or unreadable file returns nothing too: no identity
    published beats a wrong or a hollow one.
    """
    name = str(env.get("MIND_AGENT") or "").strip()
    agents_dir = project_root / AGENTS_PARENT_DIR
    if not name:
        try:
            candidates = [d.name for d in agents_dir.iterdir() if d.is_dir() and not d.name.startswith(".")]
        except OSError:
            return {}, ""
        if len(candidates) != 1:
            return {}, ""   # zero or ambiguous -> publish nothing
        name = candidates[0]

    try:
        text = (agents_dir / name / "self.md").read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return {}, ""

    return _split_front_matter(text)


def _split_front_matter(text: str) -> tuple[dict[str, object], str]:
    """``text`` -> ``(front_matter, body)``; ``({}, body)`` when there is no parsable block.

    Extracted from :func:`_read_self` when :func:`_read_program` needed the identical
    split -- two real call sites, not a speculative one. Malformed YAML degrades to
    ``{}`` rather than raising: a broken front-matter block must cost the dated fields,
    never the whole export.
    """
    body = _strip_front_matter(text)
    if body == text:          # no front matter at all
        return {}, body
    lines = text.split("\n")
    end = next((i for i in range(1, len(lines)) if lines[i].strip() == "---"), None)
    if end is None:
        return {}, body
    try:
        fm = yaml.safe_load("\n".join(lines[1:end])) or {}
    except yaml.YAMLError:
        fm = {}
    return (fm if isinstance(fm, dict) else {}), body


def _read_program(world_path: Path) -> tuple[dict[str, object], str]:
    """Read the world's ``program.md`` -> ``(front_matter, body)``; ``({}, "")`` on any miss.

    Store I/O only -- the projection/redaction decision lives in
    :func:`knowledge_projection.project_program`, per PEARL 10.3 filter-at-the-source.

    Deliberately far simpler than :func:`_read_self`: ``program.md`` is WORLD-level, one
    file per world, so there is no agent to resolve and no ambiguity to fail closed on.
    An absent, empty or unreadable file returns nothing -- including the zero-byte
    placeholder ``init-world.sh`` creates, which is the state of a freshly initialised
    world and must read as "no program published" rather than as an error.
    """
    try:
        text = (world_path / "program.md").read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return {}, ""
    return _split_front_matter(text)


def _read_goals(world_path: Path) -> list[dict[str, object]]:
    """Flatten the WORLD aspiration queue's nested goals -> a flat list of goal records.

    Store I/O only — the projection/redaction decision lives in
    :func:`knowledge_projection.project_goals`, per PEARL 10.3 filter-at-the-source.

    WORLD ONLY, deliberately. ``agents/<name>/aspirations.jsonl`` is each agent's private
    maintenance queue; the world queue is the shared domain work, which is the only half
    a member-facing board is asking about. Reading the agent queues here would publish
    per-agent housekeeping AND make the bundle's contents depend on which agent happened
    to run the export — the same ambiguity :func:`_read_self` refuses to guess through.

    A non-list ``goals`` value is skipped rather than raised on: one malformed aspiration
    must not zero the whole projection.
    """
    out: list[dict[str, object]] = []
    for asp in _read_jsonl(world_path / "aspirations.jsonl"):
        goals = asp.get("goals")
        if not isinstance(goals, list):
            continue
        out.extend(g for g in goals if isinstance(g, dict))
    return out


def _secret_values(env: dict[str, str]) -> list[str]:
    """Env var VALUES whose name ends in a secret suffix — stripped from output.

    Only non-trivial values (len ≥ 8) so a short placeholder like "0" can't blank the
    text. Never returns the var NAMES, never logs the values.
    """
    return [
        v
        for name, v in env.items()
        if any(name.upper().endswith(sfx) for sfx in _SECRET_SUFFIXES) and isinstance(v, str) and len(v) >= 8
    ]


def _build_redactor(
    world_path: Path,
    project_root: Path,
    extra_paths: tuple[str, ...],
    env: Mapping[str, str],
) -> Redactor:
    """The ONE Redactor construction, shared by the export and the handle resolve.

    :func:`resolve_goal_handle` re-applies the projection's exposure predicate, and that
    predicate includes "the title survives redaction" — so a resolve built on a
    differently-configured redactor could address a goal the export never published. One
    constructor makes that divergence unrepresentable rather than merely unlikely.
    """
    return Redactor(
        agent_names=tuple(_agent_names(project_root)),
        workspace_paths=(str(world_path), str(project_root), *extra_paths),
        secret_values=tuple(_secret_values(env)),
    )


def build_bundle(
    world_path: Path,
    project_root: Path,
    *,
    extra_paths: tuple[str, ...] = (),
    env: dict[str, str] | None = None,
    tree_status: dict[str, object] | None = None,
    exposure_gap: dict[str, dict[str, int]] | None = None,
) -> ProjectedBundle:
    """Read all four stores from ``world_path`` and project them into a safe bundle.

    ``tree_status`` is an opt-in out-parameter: pass a dict to learn whether the tree
    index was readable (see :func:`read_tree_nodes`). It is keyword-only and defaults to
    ``None`` so every existing caller is byte-identical; the degraded marker is a
    reporting concern of this I/O layer and deliberately does NOT enter the pure
    :class:`ProjectedBundle`, which describes the projection and not how the read went.
    ``exposure_gap`` is the same shape of out-parameter: it is filled with
    :func:`measure_exposure_gap` for the records this call read, and left empty when the
    bundle carries everything the stores hold.
    """
    env = dict(os.environ if env is None else env)
    redactor = _build_redactor(world_path, project_root, extra_paths, env)
    self_fm, self_body = _read_self(project_root, env)
    program_fm, program_body = _read_program(world_path)
    # Read from the env, never from a store: the value is a secret and the projection
    # is the one place it may be used (as an HMAC KEY, never as output). "" when
    # unprovisioned, which suppresses the handle field entirely — see
    # :data:`_GOAL_HANDLE_SECRET_VAR`.
    # An empty ENVIRONMENT_ID is as disqualifying as an empty secret. It is a MESSAGE
    # component of the handle (guard-6312), not a decoration: publishing with it empty
    # keys every environment's handles on the same empty string, retiring the
    # no-cross-environment-correlation property goal_handle's own docstring promises —
    # and it fails OPEN, with nothing logged. Suppressing the SECRET here reuses the
    # existing fail-closed path (project_goals omits the handle key entirely, leaving
    # the documented unaddressable-board shape) instead of adding a second one.
    handle_secret = (
        env.get(_GOAL_HANDLE_SECRET_VAR, "")
        if env.get("ENVIRONMENT_ID", "").strip()
        else ""
    )
    tree_nodes, hypotheses, guardrails = _read_item_stores(world_path, tree_status=tree_status)
    reasoning = _read_jsonl(world_path / "reasoning-bank.jsonl")
    if exposure_gap is not None:
        exposure_gap.update(
            measure_exposure_gap(world_path, tree_nodes, hypotheses, guardrails, reasoning)
        )
    return project(
        tree_nodes=tree_nodes,
        reasoning=reasoning,
        guardrails=guardrails,
        hypotheses=hypotheses,
        redactor=redactor,
        self_front_matter=self_fm,
        self_body=self_body,
        program_front_matter=program_fm,
        program_body=program_body,
        goals=_read_goals(world_path),
        goal_handle_secret=handle_secret,
        environment_id=env.get("ENVIRONMENT_ID", ""),
        # The same guarded secret keys the per-item handles (); item_handle's
        # kind component keeps item handles and goal handles apart.
        item_handle_secret=handle_secret,
    )


def resolve_handle(
    world_path: Path,
    project_root: Path,
    handle: str,
    *,
    extra_paths: tuple[str, ...] = (),
    env: Mapping[str, str] | None = None,
) -> str | None:
    """Box-side resolve: an inbound published handle -> the goal id it addresses.

    The store-I/O half of :func:`knowledge_projection.resolve_goal_handle`, and the entry
    point the Planned-board WRITE verbs call before touching a goal. Reads the same world
    queue the export publishes from (:func:`_read_goals`) and builds the same redactor
    (:func:`_build_redactor`), so "resolvable" and "published" are the same set.

    Returns ``None`` — never a guess — for an unknown handle, an ambiguous one, a goal
    that has stopped being exposable, an unprovisioned secret, or an unprovisioned
    ``ENVIRONMENT_ID`` (the last is enforced in :func:`knowledge_projection.goal_handle`,
    which refuses every message component that is empty — guard-6312). The caller MUST
    treat ``None`` as "do nothing"; there is no partial or best-effort match to fall back
    to, by design (a near-miss would mutate the wrong member's goal).
    """
    env = dict(os.environ if env is None else env)
    return resolve_goal_handle(
        handle,
        _read_goals(world_path),
        env.get(_GOAL_HANDLE_SECRET_VAR, ""),
        _build_redactor(world_path, project_root, extra_paths, env),
        env.get("ENVIRONMENT_ID", ""),
    )


def _read_item_stores(
    world_path: Path,
    *,
    tree_status: dict[str, object] | None = None,
    for_writer: bool = False,
) -> tuple[list[dict[str, object]], list[dict[str, object]], list[dict[str, object]]]:
    """The three member-addressable stores ``(tree_nodes, hypotheses, guardrails)``.

    ONE reader for the export and for :func:`resolve_item`, so an item handle resolves
    over exactly the records the bundle published it from (rb-10157). ``for_writer`` is the
    resolver's view of the same nodes: each carries the name of the layout it was read from
    under ``layout`` (see :func:`tree_dir_for_layout`), which the published node does not, and
    the "several layouts carry an index" notice, which is about the export, is not repeated.
    """
    pairs = _read_tree_layout_nodes(world_path, status=tree_status, warn_multiple=not for_writer)
    nodes = [{**node, "layout": layout} if for_writer else node for layout, node in pairs]
    return (
        nodes,
        _read_jsonl(world_path / "pipeline.jsonl"),
        _read_jsonl(world_path / "guardrails.jsonl"),
    )


def resolve_item(
    world_path: Path,
    handle: str,
    *,
    env: Mapping[str, str] | None = None,
) -> tuple[str, str, dict[str, object]] | None:
    """Box-side resolve: a published ITEM handle -> ``(kind, id, raw record)``, or ``None``.

    The store-I/O half of :func:`knowledge_projection.resolve_item_handle` (g-335-1726),
    and the item sibling of :func:`resolve_handle`: the member-edit applier calls it before
    touching a wiki node, hypothesis or guardrail. ``None`` carries every miss the pure
    resolver refuses — unknown, ambiguous, no longer exposed, unprovisioned secret or
    ``ENVIRONMENT_ID`` — and the caller MUST treat it as "do nothing".

    A wiki node resolves from whichever layout the export published it from (g-374-901), and
    the record it returns carries that layout's name under ``layout`` (g-374-951): the applier
    edits, forgets and restores in the directory :func:`tree_dir_for_layout` gives for it, so
    a note is never settled against a tree it is not in. A hypothesis or guardrail resolves
    over the same set the bundle published it from, including one whose category only the
    second layout's tree carries.
    """
    env = dict(os.environ if env is None else env)
    nodes, hypotheses, guardrails = _read_item_stores(world_path, for_writer=True)
    hit = resolve_item_handle(
        handle,
        tree_nodes=nodes,
        hypotheses=hypotheses,
        guardrails=guardrails,
        secret=env.get(_GOAL_HANDLE_SECRET_VAR, ""),
        environment_id=env.get("ENVIRONMENT_ID", ""),
    )
    if hit is None:
        return None
    kind, item_id = hit
    # The SAME id readers the resolver matched on, so the record returned is the one the
    # handle named.
    records, id_of = {
        "node": (nodes, _node_key),
        "hypothesis": (hypotheses, _record_id),
        "guardrail": (guardrails, _record_id),
    }[kind]
    for record in records:
        if id_of(record) == item_id:
            return kind, item_id, record
    return None


def handles_provisioned(env: Mapping[str, str] | None = None) -> bool:
    """Whether THIS process can resolve any handle: the two values :func:`resolve_handle`
    and :func:`resolve_item` read, under the rule the handle functions apply.

    Both resolvers return ``None`` for an unprovisioned box exactly as for an unknown
    handle, so a caller holding a member's queued write asks this first and leaves the
    write queued rather than refusing it over a gap on this side (the inbound drain,
    g-335-1726).
    """
    env = dict(os.environ if env is None else env)
    return handle_inputs_present(env.get(_GOAL_HANDLE_SECRET_VAR, ""), env.get("ENVIRONMENT_ID", ""))


# ── OKF markdown bundle (PEARL §10.5) ────────────────────────────────────────
# The durable, human-readable download form: a git-shippable directory of one
# concept per markdown file, each with a required `type` frontmatter discriminator
# (the OKF-aligned transfer-bundle shape, core/config/conventions/
# transfer-bundle-export-shape.md). Distinct from the JSON `/export` the daemon
# serves live — this is the "portable wiki" the box-side job zips to S3.


def _okf_frontmatter(meta: dict[str, object]) -> str:
    """A ``---``-fenced YAML frontmatter block. ``type`` is the one required key."""
    return "---\n" + yaml.safe_dump(meta, sort_keys=False, allow_unicode=True) + "---\n"


def _okf_slug(text: str, n: int) -> str:
    """A readable, collision-free filename stem for a keyless concept (hypothesis, etc.)."""
    s = re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")[:48]
    return f"{s or 'item'}-{n:03d}"


def _okf_safe_key(key: str, seen: set[str]) -> str:
    """A filesystem-safe, unique stem for a node key (keys are near-kebab already)."""
    base = re.sub(r"[^A-Za-z0-9_-]", "-", key or "node")[:80] or "node"
    stem, i = base, 2
    while stem in seen:
        stem = f"{base}-{i}"
        i += 1
    seen.add(stem)
    return stem


def write_okf_bundle(bundle: ProjectedBundle, out_dir: Path) -> dict[str, int]:
    """Write ``bundle`` as an OKF markdown directory under ``out_dir``. Returns counts.

    Layout: ``index.md`` (progressive-disclosure index) + ``nodes/<key>.md`` (the wiki
    articles) + ``hypotheses/`` + ``guardrails/`` + ``lessons/`` — one concept per file,
    each frontmatter carrying the required ``type`` discriminator. Every string is
    already redacted by :func:`project`; this writer only shapes, never re-filters.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    counts = bundle.counts()

    nodes_dir = out_dir / "nodes"
    nodes_dir.mkdir(exist_ok=True)
    seen: set[str] = set()
    node_stems: list[tuple[str, str]] = []  # (stem, title) — reused for the index links
    for n in bundle.tree:
        stem = _okf_safe_key(str(n.get("key") or ""), seen)
        title = str(n.get("title") or n.get("key") or stem)
        node_stems.append((stem, title))
        fm = {
            "type": "node",
            "key": n.get("key") or stem,
            "title": title,
            # `summary` rides in frontmatter, not only as the body fallback below
            # (). It is the ONE projected field this writer used to lose:
            # a node WITH a body rendered `body` and dropped `summary` entirely, so a
            # consumer had no short description to preview a node by without parsing
            # (and truncating) the article. In frontmatter it is machine-addressable.
            # Empty for nodes that have no summary — invariant 5 (consumers tolerate
            # missing optional fields), same as `parent` already is.
            "summary": str(n.get("summary") or ""),
            "parent": n.get("parent") or "",
            "children": list(n.get("children") or []),
            # The second field this writer lost, and it was caught by the guard the
            # first one left behind (test_okf_writer_loses_no_projected_field) rather
            # than by review — the field was invisible to that test until the fixture
            # carried it. Date-only; empty for an undated node, per invariant 5 and
            # because a consumer must be able to tell "no date" from "old" ().
            "last_updated": str(n.get("last_updated") or ""),
        }
        # Prefer the full node body (carried end-to-end for the kid-facing wiki); fall back
        # to the index summary when a node has no body. Already redacted by project().
        body = str(n.get("body") or n.get("summary") or "")
        (nodes_dir / f"{stem}.md").write_text(
            f"{_okf_frontmatter(fm)}\n# {title}\n\n{body}\n", encoding="utf-8"
        )

    hyp_dir = out_dir / "hypotheses"
    hyp_dir.mkdir(exist_ok=True)
    for i, h in enumerate(bundle.hypotheses, 1):
        statement = str(h.get("statement") or "")
        fm = {
            "type": "hypothesis",
            "horizon": h.get("horizon") or "",
            "status": h.get("status") or "",
        }
        outcome = str(h.get("outcome") or "")
        body = statement + (f"\n\n**Outcome:** {outcome}" if outcome else "")
        (hyp_dir / f"{_okf_slug(statement, i)}.md").write_text(
            f"{_okf_frontmatter(fm)}\n{body}\n", encoding="utf-8"
        )

    guard_dir = out_dir / "guardrails"
    guard_dir.mkdir(exist_ok=True)
    for i, g in enumerate(bundle.guardrails, 1):
        rule = str(g.get("rule") or "")
        (guard_dir / f"{_okf_slug(rule, i)}.md").write_text(
            f"{_okf_frontmatter({'type': 'guardrail'})}\n{rule}\n", encoding="utf-8"
        )

    lesson_dir = out_dir / "lessons"
    lesson_dir.mkdir(exist_ok=True)
    for i, lesson in enumerate(bundle.lessons, 1):
        title = str(lesson.get("title") or "")
        text = str(lesson.get("lesson") or "")
        (lesson_dir / f"{_okf_slug(title or text, i)}.md").write_text(
            f"{_okf_frontmatter({'type': 'lesson', 'title': title})}\n{text}\n", encoding="utf-8"
        )

    # self.md — the identity concept, one file like every other concept, carrying the
    # required `type` discriminator (transfer-bundle-export-shape.md invariant: one
    # concept = one md + a `type`). Written ONLY when the projection is non-empty: an
    # absent file means "no identity published", which is the same signal the JSON
    # payload's `{}` carries, in the shape this format has for absence.
    if bundle.agent_self:
        _self = bundle.agent_self
        _self_fm = {"type": "self"}
        for _k in ("created", "last_updated"):
            if _self.get(_k):
                _self_fm[_k] = str(_self[_k])
        (out_dir / "self.md").write_text(
            f"{_okf_frontmatter(_self_fm)}\n# About this agent\n\n{_self.get('purpose', '')}\n",
            encoding="utf-8",
        )

    # program.md — the "what is this FOR" concept, same one-concept-one-file shape and
    # same required `type` discriminator as self.md above. Written ONLY when the
    # projection is non-empty, so an absent file means "no program published" — the
    # shape this format has for absence, matching the JSON payload's `{}`.
    if bundle.program:
        _prog = bundle.program
        _prog_fm = {"type": "program"}
        for _k in ("created", "last_updated"):
            if _prog.get(_k):
                _prog_fm[_k] = str(_prog[_k])
        (out_dir / "program.md").write_text(
            f"{_okf_frontmatter(_prog_fm)}\n# What this agent is for\n\n{_prog.get('purpose', '')}\n",
            encoding="utf-8",
        )

    # goals.md — the "what is planned" concept. ONE file, not one per goal: a goal is a
    # roadmap line rather than a standalone concept, and 400+ near-empty concept files
    # would drown the wiki's article list. Same absence contract as self.md above —
    # written only when non-empty, so an absent file means "nothing published".
    if bundle.goals:
        _rows = "\n".join(
            f"- **{g.get('status', '')}** — {g.get('title', '')}"
            + (f" _(updated {g['updated']})_" if g.get("updated") else "")
            for g in bundle.goals
        )
        (out_dir / "goals.md").write_text(
            f"{_okf_frontmatter({'type': 'goals', 'count': len(bundle.goals)})}\n"
            f"# What's planned\n\n{_rows}\n",
            encoding="utf-8",
        )

    # index.md — the optional progressive-disclosure index (invariant 7).
    # `generated_at` rides in the frontmatter AND as a visible line: the downloadable
    # wiki outlives the box it came from, so a reader holding an unzipped copy needs
    # to know how old it is without access to the exporter ().
    # Frontmatter goes through _okf_frontmatter (the same emitter every other concept
    # file uses) rather than hand-built literal lines: safe_dump QUOTES the stamp, so a
    # consumer's yaml.safe_load gets a `str` matching the JSON payload's type. Written
    # unquoted by hand, YAML auto-types it to a `datetime` whose str() renders
    # "2026-07-26 09:15:53" — a space, not a T — so the same value would read back in a
    # different shape from the two bundle formats.
    generated_at = _generated_at()
    lines = [
        _okf_frontmatter({"type": "index", "generated_at": generated_at}).rstrip("\n"),
        "",
        "# Knowledge base",
        "",
        f"- Generated: {generated_at} UTC",
        f"- Wiki articles: {counts['tree']}",
        f"- Hypotheses: {counts['hypotheses']}",
        f"- Guardrails: {counts['guardrails']}",
        f"- Lessons: {counts['lessons']}",
    ]
    if counts.get("self"):
        lines.append("- [About this agent](self.md)")
    if counts.get("program"):
        lines.append("- [What this agent is for](program.md)")
    if counts.get("goals"):
        lines.append(f"- [What's planned](goals.md) ({counts['goals']})")
    lines += [
        "",
        "## Articles",
        "",
    ]
    lines += [f"- [{title}](nodes/{stem}.md)" for stem, title in node_stems]
    (out_dir / "index.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return counts


def _resolve_world() -> Path:
    """Resolve WORLD_PATH from the environment (set by _paths.sh) or fail loudly."""
    wp = os.environ.get("WORLD_PATH") or os.environ.get("MIND_WORLD")
    if not wp:
        raise SystemExit("WORLD_PATH not set — source core/scripts/_paths.sh first.")
    return Path(wp)


def _write_bundle_atomically(out_path: Path, text: str) -> None:
    """Write the JSON bundle tmp -> fsync -> rename, so a crash cannot truncate it.

    DEFECT F4 (g-368-55). ``Path(out_path).write_text(text)`` is an open-truncate-write:
    a process death or ENOSPC mid-write replaces a GOOD bundle with a truncated,
    unparseable one — strictly worse than the stale bundle it clobbered. The g-368-34
    all-zero refusal cannot catch this, because that refusal runs BEFORE the write
    decides anything. The window is not negligible: a 1248-node bundle carries every
    node body and the sidecar reads it over a network filesystem.

    Routed through the SHARED local-backend writer rather than a hand-rolled
    ``os.replace``, which is exactly what g-115-7257 is open about — OneDrive
    Files-On-Demand reparse points refuse the rename with WinError 5 — and that writer
    owns the retry-with-backoff plus in-place-fallback policy for the case, as a single
    source of truth (guard-1179). ``LocalBackend`` is named EXPLICITLY, never
    ``get_backend()``: see the import comment for the measured own-cloud failure.

    The ``fsync`` is the half the writer does NOT do (it closes the handle, then
    renames). NTFS journals a rename while the data blocks are still unflushed, so a
    renamed file can come back as all-0x00 content — flush+fsync pins the bytes before
    the rename can make them live (guard-1179, ``_fileops.durable_write_text``).

    NOT a claim of reader safety: an atomic rename does not make a process that is
    ALREADY reading the bundle immune to the swap, it only changes the failure
    signature (guard-4299). What it buys is that whatever is on disk is always a
    COMPLETE bundle — the old one or the new one, never a half-written one.
    """

    def _write(handle: object) -> None:
        handle.write(text)  # type: ignore[attr-defined]
        handle.flush()  # type: ignore[attr-defined]
        os.fsync(handle.fileno())  # type: ignore[attr-defined]

    LocalBackend().atomic_write(out_path, _write)


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    out_path = None
    out_dir = None
    fmt = "json"
    handle = None
    for i, a in enumerate(argv):
        if a in ("-o", "--out") and i + 1 < len(argv):
            out_path = argv[i + 1]
        elif a == "--out-dir" and i + 1 < len(argv):
            out_dir = argv[i + 1]
        elif a == "--format" and i + 1 < len(argv):
            fmt = argv[i + 1]
        elif a == "--resolve-handle":
            # NOT the `and i + 1 < len(argv)` shape the flags above use. For them a
            # missing value falls through to a default and the operation is unchanged;
            # here it would silently fall through to a full EXPORT, printing the whole
            # bundle to stdout with rc 0 — a wrong-shaped success for a caller that
            # branches on the rc and reads stdout as a goal id. Measured before this
            # guard existed: `--resolve-handle` with no value emitted 9,684,089 bytes
            # and exited 0.
            if i + 1 >= len(argv):
                print(
                    "[knowledge-export] --resolve-handle requires a handle value",
                    file=sys.stderr,
                )
                return 2
            handle = argv[i + 1]
    world = _resolve_world()
    project_root = Path(__file__).resolve().parents[2]

    # --resolve-handle is a LOOKUP, not an export: it answers here and returns, before
    # any bundle is built or written. Deliberately ahead of the all-zero refusal below —
    # that gate protects a PUBLISHED artifact, and a resolve publishes nothing, so
    # letting a hollow-world refusal swallow the answer would turn "this handle is
    # unknown" into "the exporter is unhappy" for the caller.
    # rc 0 + the goal id on stdout = resolved. rc 1 + NOTHING on stdout = not resolved,
    # which covers unknown / ambiguous / no-longer-exposed / unprovisioned-secret alike.
    # rc 2 is neither answer — it means the CALLER erred (no handle value) or the
    # exporter refused; a caller must not read it as "unknown handle".
    # The caller must branch on the rc and never on parsing stdout, and must not try to
    # tell those cases apart: distinguishing them would tell an unauthenticated caller
    # which handles exist.
    if handle is not None:
        resolved = resolve_handle(world, project_root, handle)
        if not resolved:
            return 1
        print(resolved)
        return 0
    meta = os.environ.get("META_PATH")
    tree_status: dict[str, object] = {}
    exposure_gap: dict[str, dict[str, int]] = {}
    bundle = build_bundle(
        world,
        project_root,
        extra_paths=(meta,) if meta else (),
        tree_status=tree_status,
        exposure_gap=exposure_gap,
    )

    # An all-zero bundle over a world that demonstrably HOLDS knowledge is a broken
    # export, and it is byte-indistinguishable from an honest export of a brand-new world
    # — which is why 17 sidecar envs published empty wikis for weeks with nothing raising a
    # hand. Refuse, loudly, and name the evidence; the caller (knowledge-export.sh) then
    # leaves the previous bundle in place rather than replacing it with nothing. A world
    # with no stores yet still exports its empty bundle, unchanged ().
    # A SEEDED vessel never reaches this refusal: its three seeded roots make counts.tree 3.
    # What notices a seeded vessel that exports nothing it holds is the exposure gap below.
    _counts = bundle.counts()
    hollow = not any(_counts[k] for k in KNOWLEDGE_COUNT_KEYS)
    prior_exists = bool(out_path) and Path(out_path).exists()
    # A degraded tree read used to come back all-zero, because the category allowlist is
    # derived from the tree, so the refusal below also kept a half-read tree from replacing
    # a published bundle. What the resident filed itself is now exposed without the
    # allowlist (), so a degraded read can come back with counts; it must still not
    # replace a bundle that has its whole tree.
    if hollow or (prior_exists and tree_status.get("degraded")):
        evidence = world_store_evidence(world)
        # WHEN THE REFUSAL EARNS ITS KEEP, AND WHEN IT ONLY SILENCES ().
        # The refusal and the `degraded` marker below serve DIFFERENT consumers: the
        # refusal protects the PUBLISHED artifact (knowledge-export.sh only ``mv``s on
        # rc=0, so a non-zero rc leaves the last good bundle standing), while the marker
        # tells a reader OF a hollow bundle why it is hollow. Refusing unconditionally
        # made the marker unreachable — a malformed tree index zeroes every count (the
        # non-tree stores are gated on the tree walk) and store-evidence counts that same
        # index's bytes, so evidence was truthy on exactly the inputs that set `degraded`
        # and this `return 2` fired ~30 lines above the emit, every time.
        # So refuse on either of two conditions, and only those:
        #   prior_exists — refusing PRESERVES a real previous bundle. Keep doing it; the
        #                  stale `generated_at` on that surviving bundle is itself the
        #                  staleness signal, and replacing good content with a hollow
        #                  marker would trade one detector for another, not add one.
        #   not degraded — we cannot say WHY it is hollow. That unexplained all-zero is
        #                  the silent-corruption case the refusal was built for (17 envs)
        #                  and it must keep refusing whether or not a prior bundle exists.
        # The remaining cell — hollow, cause KNOWN, and nothing to preserve — is where
        # refusing publishes NOTHING and the consumer cannot even tell an export was
        # attempted. There a bundle that names its cause is strictly better than absence,
        # so fall through and let the `degraded` emit below do its job. That is the only
        # behaviour change: a hollow export with a known cause is not an unexplained one.
        if evidence and (prior_exists or not tree_status.get("degraded")):
            cause = (
                f" CAUSE: {tree_status.get('error')} (at {tree_status.get('path')})."
                if tree_status.get("degraded")
                else ""
            )
            what = "an all-zero bundle" if hollow else "a bundle that lost its tree"
            print(
                f"[knowledge-export] REFUSING to write {what}: {world} holds "
                f"readable stores {evidence} but the projection produced "
                f"{bundle.counts()}. This is a broken export, not an empty world. "
                f"Nothing was written.{cause}",
                file=sys.stderr,
            )
            return 2

    # Before the format branch, so an OKF run says it too. The export still proceeds: the gap
    # is a finding about what the stores hold, not a reason to withhold what they yielded.
    # Counts only (no item name, no path), so the line is as safe in a journal as the bundle.
    if exposure_gap:
        held = ", ".join(f"{s} {g['gap']} of {g['present']}" for s, g in exposure_gap.items())
        print(
            f"[knowledge-export] WARNING: exposure gap: {held} held in the stores but not "
            f"exported. Counts only; the JSON bundle repeats them under exposure_gap.",
            file=sys.stderr,
        )

    if fmt == "okf":
        if not out_dir:
            raise SystemExit("--format okf requires --out-dir <dir>")
        counts = write_okf_bundle(bundle, Path(out_dir))
        print(f"wrote OKF bundle to {out_dir}: {counts}")
        return 0

    payload: dict[str, object] = {
        # First key so a consumer reading the head of the file sees the age
        # immediately. Additive — every existing key keeps its name and shape.
        "generated_at": _generated_at(),
    }
    # ABSENT on a healthy export, so a consumer testing ``"degraded" in bundle`` gets a
    # clean signal and no existing reader sees a new key. Second when present, for the
    # same head-of-file reason ``generated_at`` is first: a hollow bundle must say why it
    # is hollow, or it reads exactly like an honest export of an empty world ().
    if tree_status.get("degraded"):
        payload["degraded"] = [tree_status]
    # ABSENT on a healthy export, like ``degraded``, and placed before ``counts`` for the same
    # head-of-file reason: a reader that stops at the head learns the bundle is short of what
    # the stores hold without opening a store body. Numbers only ().
    if exposure_gap:
        payload["exposure_gap"] = exposure_gap
    payload.update(
        {
            "counts": bundle.counts(),
            "tree": bundle.tree,
            "hypotheses": bundle.hypotheses,
            "guardrails": bundle.guardrails,
            "lessons": bundle.lessons,
            # The customer-facing identity view. `{}` when nothing is exposable, so a
            # consumer can tell "no identity published" from "published and blank" -- the
            # key is always present, its emptiness is the signal (guard-5144 class: read
            # the content, never mere presence). Projection/redaction happened at the
            # source in knowledge_projection.project_self; this writer only shapes.
            "self": bundle.agent_self,
            # The customer-facing "what is planned" view — the Planned board reads FROM
            # this durable published copy. `[]` when nothing is exposable; the key is
            # always present, so emptiness is the signal rather than an absent key.
            # Projection/redaction happened at the source in
            # knowledge_projection.project_goals; this writer only shapes.
            "goals": bundle.goals,
            # The customer-facing "what is this FOR" view. `{}` when nothing is
            # exposable; the key is always present, so emptiness is the signal rather
            # than an absent key -- same contract as `self` above. Projection and
            # redaction happened at the source in
            # knowledge_projection.project_program; this writer only shapes.
            "program": bundle.program,
        }
    )
    text = json.dumps(payload, indent=2, ensure_ascii=False)
    if out_path:
        _write_bundle_atomically(Path(out_path), text)
        print(f"wrote {out_path}: {bundle.counts()}")
    else:
        print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
