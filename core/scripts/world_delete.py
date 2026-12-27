#!/usr/bin/env python3
"""world_delete.py -- delete world files so the deletion sticks (tree-conservation plan, Phase 3).

WHY THIS EXISTS. On own-cloud a plain delete does not stick. The sync sweep reads
"store copy absent" as new local content and pushes it back, so any box that still
holds a copy re-creates the file (guard-7748). That is why retired tree nodes were
blanked in place instead of deleted. A deletion has to be RECORDED where every box
reads it, and ARCHIVED where a restore can find it.

WHAT IT DOES, for a batch of world-relative paths:
  1. REFUSE what is never deleted as a file (the record itself, the tree index, any
     JSONL store, a history snapshot, a node _tree.yaml still indexes) and anything
     live text still cites: tree bodies through tree._iter_body_md_refs, every other
     world text file (by path, or by a markdown link relative to the file), and the
     git-tracked framework, its JSONL included, in either form: the world-relative path
     or the short L1-first tree path. A mention in an event record (a receipt, an audit,
     runtime state: HISTORY_ROOTS) or a frozen archive (knowledge/archive/, a node's
     .archive/ twins) does not block; it lands in the row as mentioned_by. A tree node
     deleted with a successor must have each of its
     blocks (paragraph, list item, table row, fenced code line, a heading of 3+ words) in
     the successor's store copy, as whole sentences, because the archive keeps the bytes,
     not the recall (guard-7756); a reason per
     path (--allow-uncontained, or "allow_uncontained" in a --from-file row) says why
     not, and lands in the row. One refusal stops the whole batch unless --skip-refused.
  2. READ the store copy at a pinned version (rb-100176) and require this box's copy,
     when it has one, to match it byte for byte.
  3. ARCHIVE every file to the pinned cold target, outside the live store's blast
     radius (cold_snapshot.resolve_cold_target; graveyard/ stays off the live store,
     cutover runbook 13.6a), then GET each one back and compare md5
     (archive-before-delete steps 3-4).
  4. RECORD one row per file in world/deletions.jsonl in ONE locked append, then read
     every row back from the store copy.
  5. DELETE both lanes through backend.delete() (guard-1493) and read back. Just before
     each delete the bytes are read again: a file that changed since step 2 is kept, a
     restore row lifts its row, and it counts as a failure.
  6. Write RECEIPT.json beside the archived files.
Every step finishes for the whole batch before the next one starts, so a failure
leaves nothing deleted that is not archived and recorded.

The default is a DRY RUN (guard-1301): the resolved targets print first (guard-5551),
then the plan. --apply acts, and refuses until this box's sync declares
HONORS_DELETION_RECORD AND `store-cutover-check.sh --store deletion_record` reads SAFE
(every live box runs a sync that honors the record); until then a peer's stale copy
pushes the file straight back.

RESTORE (--restore PATH; a dry run unless --apply). Appends a row with "op": "restore"
that lifts the newest delete for PATH, and reads it back from the store. With
--from-archive it then GETs the row's archive.locator from the cold target, checks the
md5 against the row, writes the bytes back and lands them. The row goes FIRST: the sync
withholds a copy whose md5 equals a delete row's, so bytes written before the row would
never push. A different file at the path, or different bytes in the store, refuse.
Running it again finishes a restore that stopped after its row. There is no fleet gate:
a restore asks no peer to drop anything.

CHECK (--check, read-only). Which files the record says were deleted on purpose does
the store hold again? Reads the STORE's copy of the record and HEADs every path whose
newest row is a delete. A file comes back when a box whose sync predates the record
pushes its copy, which store-cutover-check cannot see on a box that runs a daemon but
no Body, or when a delete failed midway. The tree accounting census runs this daily.

--agents (g-399-12). The same command on agent files: each path is an agents-root
relative path ("alpha/journal/x.jsonl"), the record is written to the agents root's
own deletions.jsonl (the file the scheduled agent-file pull reads through
_deletion_record.agent_rows), and the archive lands under graveyard/agent-deletions.
The agents-side refusals are narrower than the world's: the agents record itself, a
JSONL store, a machine-local or session name, a temp dir the sync never pulls, and a
file the pull never lists (session/, sessions/, temp/, excluded dirs, machine-local
names -- pull_agent_scheduled skips those anyway). The store-copy-vs-this-box rule and
the archive-then-record-then-delete order are the same.

Exit codes: 0 ok (or a clean dry run), 2 refused, 3 archive failed, 4 record failed,
5 delete or read-back failed, 6 environment (no store, no cold target, sync not ready).
--restore: 0 lifted (and restored), 2 refused, 3 the archived copy did not read back,
4 the row did not read back, 5 the write did not land in the store (or the run stopped:
run it again), 6 environment.
--check: 0 nothing recorded deleted is in the store (or n/a: no own-cloud store on this
box, which then records no delete and syncs none back), 1 something is, 6 blind (the
store did not answer, does not hold the tree index under this prefix, or a HEAD went
unanswered).
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import posixpath
import re
import socket
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import yaml

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

import _deletion_record  # noqa: E402
from _long_path import long_path  # noqa: E402

RECORD = "deletions.jsonl"
TREE_INDEX = "knowledge/tree/_tree.yaml"
TREE_PREFIX = "knowledge/tree/"
ARCHIVE_ROOT = "graveyard/world-deletions"
ARCHIVE_ROOT_AGENTS = "graveyard/agent-deletions"
FRAMEWORK_PATHS = ("core", ".claude", "CLAUDE.md")
TEXT_SUFFIXES = {".md", ".py", ".sh", ".yaml", ".yml", ".json", ".txt", ".toml", ".cfg", ".ini"}
# Tracked framework JSONL is config a reader follows, not a store: the verify-learning check
# registry names node paths, and skipping it let a delete strand 5 of its rows (Phase 4).
FRAMEWORK_SUFFIXES = TEXT_SUFFIXES | {".jsonl"}
PRUNE_DIRS = {".history", "__pycache__", ".pytest_cache", "node_modules", ".git"}
# World roots that hold RECORDS OF EVENTS (receipts, audits, runtime state), not text a
# reader navigates by. A mention there is provenance: it lands in the row as
# mentioned_by and never blocks, because the record itself answers anyone who follows
# it. A DENYLIST on purpose: a root added later blocks until someone classifies it.
HISTORY_ROOTS = {"audit-reports", "board", "body-carriers", "body-diaries", "body-staged-wm",
                 "presence", "program-evolution-proposals", "team-state", "telemetry"}
# Frozen archives are records too: the dated snapshots under knowledge/archive/ and a node's
# .archive/ twins keep the paths they were written with, and the redirect advisory answers a
# reader who follows one. Matched as a path PREFIX and a path COMPONENT, never a substring.
ARCHIVE_PREFIX = "knowledge/archive/"
HISTORY = "history:"
EXIT_OK, EXIT_REFUSED, EXIT_ARCHIVE, EXIT_RECORD, EXIT_DELETE, EXIT_ENV = 0, 2, 3, 4, 5, 6
EXIT_PRESENT = 1
# --apply writes every row before it deletes anything, so a batch in flight reads as
# "recorded deleted, still in the store". The check skips rows younger than this.
CHECK_GRACE_MINUTES = 60
CHECK_WORKERS = 8


class ArchiveError(RuntimeError):
    pass


class RecordError(RuntimeError):
    pass


def _md5(data: bytes) -> str:
    return hashlib.md5(data).hexdigest()


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")


def normalize(arg: str, world_root: Path) -> str:
    """The world-relative POSIX path for `arg`: "world/x", "x", or an absolute path
    under the world root. ValueError for anything that leaves the world root."""
    s = arg.replace("\\", "/").strip()
    if not s:
        raise ValueError("empty path")
    if s.startswith("/") or re.match(r"^[A-Za-z]:/", s):
        root = world_root.resolve().as_posix().rstrip("/") + "/"
        p = Path(s).resolve().as_posix()
        if not p.startswith(root):
            raise ValueError(f"{arg}: not under the world root {root}")
        s = p[len(root):]
    elif s.startswith("world/"):
        s = s[len("world/"):]
    if any(part in ("", ".", "..") for part in s.split("/")):
        raise ValueError(f"{arg}: not a clean world-relative path")
    return s


def refusal(rel: str, indexed: set) -> str | None:
    """Why `rel` must never be deleted as a file, or None."""
    if rel == RECORD:
        return "the deletion record itself"
    if rel == TREE_INDEX:
        return "the tree index"
    if rel.endswith(".jsonl"):
        return "a JSONL store: retire its rows through the store's own script, never the file"
    if ".history" in rel.split("/"):
        return "a history snapshot: history-vacuum owns those"
    if f"world/{rel}" in indexed:
        return "a node _tree.yaml still indexes: retire it from the index first"
    return None


def refusal_agents(rel: str, *, pull_lists=None, machine_local=None) -> str | None:
    """Why an agents-root-relative `rel` must never be deleted as a file, or None
    (g-399-12). Narrower than the world's refusal(): the agents record itself, a
    JSONL store, and anything the scheduled pull never lists -- a skip top
    (session/, sessions/, temp/), an excluded dir, or a machine-local name. The
    pull-side predicates arrive from owncloud_sync when available and stay None in
    unit tests, which then check only the shape rules."""
    if rel == RECORD:
        return "the agents deletion record itself"
    if rel.endswith(".jsonl"):
        return "a JSONL store: retire its rows through the store's own script, never the file"
    if ".history" in rel.split("/"):
        return "a history snapshot: history-vacuum owns those"
    parts = rel.split("/")
    if len(parts) < 2:
        return ("the agents root itself: name one file under an agent directory "
                "(<agent>/<path>)")
    tops = set(parts[:-1])
    if tops & {"session", "sessions", "temp"}:
        return ("a session/scratch temp name the scheduled pull never lists: the "
                "sync never pushes it, so there is no shared copy to delete")
    if pull_lists is not None:
        if any(pull_lists(seg) for seg in parts[:-1]):
            return "an excluded directory segment: the sync walk prunes it, so it never syncs"
        if machine_local is not None and machine_local(parts[-1]):
            return "a machine-local name: the sync never pushes it, so it never comes back"
    return None


def normalize_agent(arg: str, agents_root: Path) -> str:
    """The agents-root-relative POSIX path for `arg`: "<agent>/<path>", or an
    absolute path under the agents root (ValueError for anything that leaves it).
    g-399-12: the key space the scheduled pull's deletion check reads."""
    s = arg.replace("\\", "/").strip()
    if not s:
        raise ValueError("empty path")
    if s.startswith("/") or re.match(r"^[A-Za-z]:/", s):
        root = agents_root.resolve().as_posix().rstrip("/") + "/"
        p = Path(s).resolve().as_posix()
        if not p.startswith(root):
            raise ValueError(f"{arg}: not under the agents root {root}")
        s = p[len(root):]
    if any(part in ("", ".", "..") for part in s.split("/")):
        raise ValueError(f"{arg}: not a clean agents-root-relative path")
    return s


def _is_history(rel: str) -> bool:
    return (rel.split("/", 1)[0] in HISTORY_ROOTS or rel.rsplit("/", 1)[-1].upper().startswith("RECEIPT")
            or rel.startswith(ARCHIVE_PREFIX) or ".archive" in rel.split("/"))


def citing_files(world_root: Path, project_root: Path | None, skip: set):
    """(path, label) for every text file that can cite a world path: all world text
    files except JSONL stores and history snapshots, plus the git-tracked framework,
    JSONL included. A label starting "history:" is an event record (HISTORY_ROOTS,
    RECEIPT*, a frozen archive). Files in
    `skip` (the batch itself) never count: they are going too."""
    for dirpath, dirnames, filenames in os.walk(world_root):
        dirnames[:] = [d for d in dirnames if d not in PRUNE_DIRS]
        for name in filenames:
            p = Path(dirpath) / name
            if p.suffix.lower() not in TEXT_SUFFIXES:
                continue
            rel = p.relative_to(world_root).as_posix()
            if rel not in skip:
                yield p, (HISTORY if _is_history(rel) else "") + f"world/{rel}"
    if project_root is None:
        return
    out = subprocess.run(["git", "-C", str(project_root), "ls-files", "-z", "--", *FRAMEWORK_PATHS],
                         capture_output=True, check=True).stdout
    for name in out.decode("utf-8", "replace").split("\0"):
        if name and Path(name).suffix.lower() in FRAMEWORK_SUFFIXES:
            yield project_root / name, name


def find_citations(rels, *, tree_refs, files, nodes) -> dict:
    """rel -> sorted citers. `tree_refs` yields tree._iter_body_md_refs tuples
    (key, raw, tree_rel, body_abs), which also resolve the short L1-first form; every
    file in `files` gets a fixed-string scan for the world-relative path, which also
    matches the "world/..." form, and a lookup of every whole path-shaped token for the
    short L1-first form, which only tree bodies resolved before (a longer path that
    merely ends with it is a different token). A world file's markdown links are read relative to
    its own directory: a parent's "[child](execution/child.md)" names neither form, and
    117 live nodes link that way (reviewer C F2). A tree citer inside the batch does not
    count."""
    cited = {r: set() for r in rels}
    by_tree_rel = {r[len(TREE_PREFIX):]: r for r in rels if r.startswith(TREE_PREFIX)}
    batch = {f"world/{r}" for r in rels}
    for key, _raw, tree_rel, _abs in tree_refs:
        if tree_rel in by_tree_rel and (nodes.get(key) or {}).get("file") not in batch:
            cited[by_tree_rel[tree_rel]].add(f"tree:{key}")
    if rels:
        pattern = re.compile("|".join(re.escape(r) for r in sorted(rels, key=len, reverse=True)))
        for path, label in files:
            try:
                text = long_path(path).read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            for hit in set(pattern.findall(text)):
                cited[hit].add(label)
            # The short form: each whole path-shaped token, looked up. _MD_PATH backtracks
            # across every path-like run, so it runs only on the runs holding ".md": a token
            # ends with it and cannot cross a run, so the tokens are the same, ~70x faster.
            i, end = text.find(".md"), 0
            while i != -1:
                if i >= end:
                    start, end = i, i + 3
                    while start and _PATH_CHAR.match(text, start - 1):
                        start -= 1
                    while end < len(text) and _PATH_CHAR.match(text, end):
                        end += 1
                    for token in _MD_PATH.findall(text, start, end):
                        if token in by_tree_rel:
                            cited[by_tree_rel[token]].add(label)
                i = text.find(".md", i + 3)
            src = label[len(HISTORY):] if label.startswith(HISTORY) else label
            if src.startswith("world/"):
                here = posixpath.dirname(src[len("world/"):])
                for target in set(_MD_LINK.findall(text)):
                    rel = posixpath.normpath(posixpath.join(here, target))
                    if rel in cited:
                        cited[rel].add(label)
    return {r: sorted(v) for r, v in cited.items() if v}


_FENCE = re.compile(r" {0,3}(`{3,}|~{3,})")
_HEADING = re.compile(r" {0,3}#{1,6}(?:\s|$)")
_HEADING_MARKS = re.compile(r"^#{1,6}|\s#+$")  # a stripped heading's opening and closing marks
_ITEM = re.compile(r"\s*(?:[-*+]|\d{1,9}[.)])\s+")
_WORD = re.compile(r"\w+")
_MD_REF = re.compile(r"`([^`\n]+?\.md)`")  # tree._iter_body_md_refs' ref shape
_MD_PATH = re.compile(r"[\w.-]+(?:/[\w.-]+)+\.md")  # a whole slash-joined .md token (the short form)
_PATH_CHAR = re.compile(r"[\w./-]")  # what a path-shaped run is made of
_MD_LINK = re.compile(r"\]\(\s*<?([^)\s>]+?\.md)>?(?:#[^)\s]*)?(?:\s+\"[^\"\n]*\")?\s*\)")  # ](x.md)
_CLOSERS = ")]}\"'’”*_`"  # what may follow a sentence's closing stop


def _body_lines(text: str) -> list:
    """`text`'s lines after its front matter: an opening "---" line closed by the next
    "---" line, around a YAML mapping (the test tree_match.parse_front_matter applies).
    When a line before that closer starts with "---" (a "----" closer), nothing closes it,
    or what it closes is not a mapping (a "---" break opening a node that has no front
    matter), every line is body, so no body line is hidden from the check (reviewer C F8g;
    0 of 3,517 store nodes read otherwise)."""
    lines = (text[1:] if text.startswith("\ufeff") else text).split("\n")
    if lines and lines[0].rstrip() == "---":
        for j in range(1, len(lines)):
            s = lines[j].rstrip()
            if s == "---":
                try:
                    fm = yaml.safe_load("\n".join(lines[1:j]))
                except yaml.YAMLError:
                    fm = None
                return lines[j + 1:] if isinstance(fm, dict) else lines
            if s.startswith("---"):
                break
    return lines


def recall_blocks(text: str) -> list:
    """The blocks a reader recalls from a tree node's text, in order, as (shown, needle): a
    paragraph, a list item with its continuation lines, a table row, or one line of fenced
    code. A block, not a line, is the unit because a wrapped line can split "never" from
    the words it negates (guard-2190). A heading of 3 or more words outside a fence is a
    block of its own, its "#" marks dropped from the needle: a heading can carry a rule
    ("Never run the migration on the primary host"). Skipped: the front matter, shorter
    headings, and lines with no word character (rules, breaks, fence markers). `shown` is
    the block's lines stripped and joined by one space; `needle` is that without its list
    marker, its whitespace collapsed."""
    blocks, cur, fence = [], [], None

    def close():
        if cur:
            shown = " ".join(cur)
            item = _ITEM.match(shown)
            blocks.append((shown, " ".join(shown[item.end() if item else 0:].split())))
            cur.clear()

    for line in _body_lines(text):
        s = line.strip()
        f = _FENCE.match(line)
        if fence:
            if f and f.group(1)[0] == fence[0] and len(f.group(1)) >= len(fence) \
                    and not s[len(f.group(1)):].strip():
                fence = None
            elif _WORD.search(s):
                blocks.append((s, " ".join(s.split())))
            continue
        if f or not _WORD.search(s) or _HEADING.match(line):
            close()
            fence = f.group(1) if f else None
            words = _HEADING_MARKS.sub("", s) if not f and _HEADING.match(line) else ""
            if len(_WORD.findall(words)) >= 3:
                blocks.append((s, " ".join(words.split())))
            continue
        if s.startswith("|") or _ITEM.match(line):
            close()
        cur.append(s)
        if s.startswith("|"):
            close()
    close()
    return blocks


def canon_refs(text: str, moves: dict) -> str:
    """`text` with every backtick .md ref to a path of `moves` ({old: new}, world-relative),
    in any spelling tree-inbound-ref-fix reads or writes (world/<path>, or the
    tree-relative form), rewritten to `world/<new>`. The fixer rewrites refs inside the
    moved copy too, so without this a node and its copy compare unequal once the store
    holds the repointed copy."""
    spell = {}
    for old, new in moves.items():
        for p in (old, new):
            spell["world/" + p] = new
            if p.startswith(TREE_PREFIX):
                spell[p[len(TREE_PREFIX):]] = new
    if not spell:
        return text
    return _MD_REF.sub(lambda m: f"`world/{spell[m.group(1)]}`" if m.group(1) in spell
                       else m.group(0), text)


def _ends_sentence(word: str) -> bool:
    """Whether `word` closes a sentence: its last stop is ".", "!" or "?", read past any
    closing bracket, quote or emphasis mark ("g-1.)" closes one)."""
    return word.rstrip(_CLOSERS).endswith((".", "!", "?"))


def _held(needle: str, stream: str, whole: set) -> bool:
    """Whether a successor holds a block. `whole` is the successor's block needles, and
    `stream` is the same needles, each space-padded, joined by NUL, so a match never
    spans two of its blocks. A block of fewer than 3 words is held only by an equal
    block: as a substring, one word is held by any mention. A longer one is held where it
    stands as whole sentences inside one block: it starts that block or follows a word
    that closes a sentence, and it ends the block or closes its own last sentence (a block
    with no closing stop is also held where the successor closes it with "." or "!").
    So the successor must carry the block's sentences, not words inside one of its own:
    "Use the cache." is not held by "Do not use the cache.", "Avoid this: Use the cache."
    or "Use the cache only when warm." (reviewer C, 2026-10-23). The cost is a label
    before it ("Rule: Use the cache."), which the reader then settles. A sentence beside
    it is the successor's own and does not unhold it: "Use the cache. That was wrong."
    holds "Use the cache." Words compare as written (case, punctuation): a looser match
    would hold more, and holding is the direction that loses recall."""
    if needle in whole:
        return True
    if len(_WORD.findall(needle)) < 3:
        return False
    closed = _ends_sentence(needle)
    probes = [(f" {needle} ", closed)] + ([] if closed else [(f" {needle}{p} ", True) for p in ".!"])
    for probe, ends in probes:
        i = stream.find(probe)
        while i != -1:
            j = i + len(probe)
            head = stream[stream.rfind("\0", 0, i) + 1:i].split()
            if (not head or _ends_sentence(head[-1])) and (ends or not stream[j:stream.find("\0", j)].strip()):
                return True
            i = stream.find(probe, i + 1)
    return False


def uncontained(rel, data, succ, store, bodies, moves=None) -> list:
    """The blocks of tree node `rel` that its successor's store copy does not hold, in order
    (`shown` form, recall_blocks): what deleting it as superseded would take out of
    recall. The archive keeps the bytes, not the recall (guard-7756), so the copy that
    stays must hold each block (guard-5296). A block is held when the successor carries it
    as whole sentences inside one of its blocks (_held): a successor that re-wrapped,
    re-indented or merged it into a longer paragraph holds it; one changed word, or its
    words inside a longer sentence, does not. Refs to the paths of `moves` compare in one
    spelling (canon_refs).
    A tombstone is checked like any node: its marker vouches for its pointer, not for the
    rest of its body, and one tombstone held a decision rule written two months after it
    was retired, in no live node (2026-10-23 audit; rb-5742). A template tombstone's
    blocks are its pointer and its retirement notes: give its path an allow_uncontained
    reason. Not checked: a file that is not a tree .md. `bodies` caches each successor's
    blocks for the batch."""
    if not (rel.startswith(TREE_PREFIX) and rel.endswith(".md")):
        return []
    moves = moves or {}
    if succ not in bodies:
        got = store.read(succ)
        text = canon_refs(got[0].decode("utf-8", errors="replace"), moves) if got else ""
        needles = [n for _, n in recall_blocks(text)]
        bodies[succ] = (" \0 " + " \0 ".join(needles) + " \0 ", set(needles))
    stream, whole = bodies[succ]
    lost = []
    for shown, needle in recall_blocks(canon_refs(data.decode("utf-8", errors="replace"), moves)):
        if shown not in lost and not _held(needle, stream, whole):
            lost.append(shown)
    return lost


def plan(rels, *, store, world_root: Path, indexed: set, cited: dict, allow_cited: str | None,
         successors=None, allow_uncontained=None):
    """One item per path: action delete / refuse / skip, with the bytes to archive.

    A named successor must be in the store. The row points every later reader of the old
    path at it, and rows are appended, never edited, so a wrong successor is a dead end
    nobody can correct. A tree node's successor must also hold every block of it, unless
    `allow_uncontained` ({path: reason}) gives that path a reason (uncontained(), which
    reads refs to any path of `successors` in one spelling)."""
    successors, held, bodies = successors or {}, {}, {}
    allow_uncontained = allow_uncontained or {}
    items = []
    for rel in rels:
        it = {"path": rel}
        why = refusal(rel, indexed)
        succ = successors.get(rel)
        if why is None and succ is not None:
            if succ in rels:
                why = f"its successor world/{succ} is in this same batch"
            else:
                if succ not in held:
                    held[succ] = store.head(succ) is not None
                if not held[succ]:
                    why = f"its successor world/{succ} is not in the store"
        labels = cited.get(rel) or []
        blocking = [c for c in labels if not c.startswith(HISTORY)]
        mentions = [c[len(HISTORY):] for c in labels if c.startswith(HISTORY)]
        if mentions:
            it["mentioned_by"] = mentions
        if why is None and blocking:
            it["cited_by"] = blocking
            if not allow_cited:
                more = " ..." if len(blocking) > 5 else ""
                why = "still cited by live text: " + ", ".join(blocking[:5]) + more
        if why:
            it.update(action="refuse", why=why)
            items.append(it)
            continue
        got = store.read(rel)
        local = long_path(world_root / rel)
        mine = local.read_bytes() if local.is_file() else None
        if got is None:
            if mine is None:
                it.update(action="skip", why="absent from the store and from this box")
            else:
                it.update(action="refuse", why="the store has no copy but this box does: deleted "
                          "elsewhere or never pushed -- resolve it before deleting")
        elif mine is not None and _md5(mine) != _md5(got[0]):
            it.update(action="refuse", why="this box's copy differs from the store copy: sync first")
        else:
            data, version = got
            lost = uncontained(rel, data, succ, store, bodies, successors) if succ else []
            if lost and not allow_uncontained.get(rel):
                more = f"\n    | ... and {len(lost) - 10} more" if len(lost) > 10 else ""
                it.update(action="refuse", uncontained=lost, why=(
                    f"{len(lost)} block(s) of it are not in its successor world/{succ}: fold them "
                    f"into a live node, or give this path a reason (--allow-uncontained '<why>', "
                    f"or \"allow_uncontained\" in its --from-file row) (guard-7756)"
                    + "".join(f"\n    | {block[:160]}" for block in lost[:10]) + more))
            else:
                if lost:
                    it.update(uncontained=lost, uncontained_override=allow_uncontained[rel])
                it.update(action="delete", md5=_md5(data), bytes=len(data), store_version=version,
                          local_copy=mine is not None, data=data)
        items.append(it)
    return items


def make_row(it, *, stamp, reason, goal, successor, by, sid, allow_cited):
    row = {
        "id": f"del-{stamp}-{hashlib.sha1(it['path'].encode('utf-8')).hexdigest()[:10]}",
        "ts": _now(), "op": "delete", "path": it["path"], "md5": it["md5"], "bytes": it["bytes"],
        "store_version": it.get("store_version"), "reason": reason, "goal": goal,
        "successor": successor, "by": by, "sid": sid, "archive": it["archive"],
    }
    if it.get("cited_by"):
        row["cited_by"] = it["cited_by"]
        row["cited_override"] = allow_cited
    if it.get("mentioned_by"):
        row["mentioned_by"] = it["mentioned_by"]
    if it.get("uncontained"):
        row["uncontained"] = len(it["uncontained"])
        row["uncontained_override"] = it.get("uncontained_override")
    return row


def apply_plan(items, *, store, archive, append_rows, stamp, reason, goal, successors,
               by, sid, allow_cited, log=print, agents=False):
    """Archive all, record all, then delete all. Raises ArchiveError / RecordError
    before anything is deleted; returns the receipt.

    Each file's bytes are read again just before its delete: a version pushed after
    plan() read them is not in the archive, so that file is KEPT, a restore row lifts its
    delete row (its bytes are new content, not the deleted file), and it counts as a
    failure. A push landing between that read and the delete is the window that
    remains.

    `agents` (g-399-14): the receipt and the lift hint name the command that brings
    the file back. The world's restore is world-delete.sh --restore world/<path>; an
    agent file's is agent-delete.sh --restore <agent>/<path> (the agents root's own
    record). Naming the world's command for an agent file answers "world/deletions.jsonl
    holds no delete for ...", which is the fault this flag repairs."""
    todo = [it for it in items if it["action"] == "delete"]
    for it in todo:
        it["archive"] = archive.put_verified(it["path"], it["data"])
        log(f"ARCHIVED {it['path']} -> {it['archive']['locator']}")
    rows = [make_row(it, stamp=stamp, reason=reason, goal=goal, successor=successors.get(it["path"]),
                     by=by, sid=sid, allow_cited=allow_cited) for it in todo]
    if rows:
        append_rows(rows)
        held = {r.get("id") for r in store.read_record()}
        missing = [r["id"] for r in rows if r["id"] not in held]
        if missing:
            raise RecordError(f"{len(missing)} row(s) not in the store copy of {RECORD} after the append: "
                              + ", ".join(missing[:5]))
        log(f"RECORDED {len(rows)} row(s) in {RECORD}, read back from the store")
    failures, kept = [], []
    for it, row in zip(todo, rows):
        moved = False
        try:
            head = store.head(it["path"])
            same = head is None or (head.get("VersionId") not in (None, "null")
                                    and head.get("VersionId") == it.get("store_version"))
            if not same:
                got = store.read(it["path"])
                same = got is None or _md5(got[0]) == it["md5"]
            local = long_path(store.root / it["path"])
            moved = not same or (local.is_file() and _md5(local.read_bytes()) != it["md5"])
            if moved:
                it["gone"] = False
                kept.append((it, row))
            else:
                store.delete(it["path"])
                it["gone"] = store.gone(it["path"])
        except Exception as e:  # a permission gap or a half-delete: report it, keep going
            it["gone"] = False
            it["delete_error"] = f"{type(e).__name__}: {e}"
        if not it["gone"]:
            failures.append(it["path"])
        log(f"{'DELETED' if it['gone'] else 'KEPT' if moved else 'NOT GONE'} {it['path']} (row {row['id']})"
            + (": its bytes changed after the archive read them" if moved else ""))
    if agents:
        restore_cmd = ("bash core/scripts/agent-delete.sh --restore <agent>/<path> --from-archive "
                       "--reason \"<why>\" (a dry run; add --apply). It writes the restore row first, "
                       "then the archived bytes, md5-checked. Never copy the bytes back by hand: the "
                       "sync withholds a copy whose md5 equals a delete row's.")
        lift_cmd = ("bash core/scripts/agent-delete.sh --restore <agent>/<path> --reason '<why>' --apply")
        what = "agent files deleted through world_delete.py --agents"
        record = f"agents/{RECORD}"
    else:
        restore_cmd = ("bash core/scripts/world-delete.sh --restore world/<path> --from-archive "
                       "--reason \"<why>\" (a dry run; add --apply). It writes the restore row first, "
                       "then the archived bytes, md5-checked. Never copy the bytes back by hand: the "
                       "sync withholds a copy whose md5 equals a delete row's.")
        lift_cmd = "bash core/scripts/world-delete.sh --restore world/<path> --reason '<why>' --apply"
        what = "world files deleted through world_delete.py"
        record = f"world/{RECORD}"
    if kept:
        lifts = []
        for it, row in kept:
            floor = (datetime.strptime(row["ts"], "%Y-%m-%dT%H:%M:%S")
                     + timedelta(seconds=1)).strftime("%Y-%m-%dT%H:%M:%S")
            lift = make_restore_row(row, ts=max(_now(), floor), stamp=stamp, goal=goal, by=by,
                                    sid=sid, content="new",
                                    reason="kept by world-delete: the bytes changed after it archived them")
            it["kept"] = lift["id"]
            lifts.append(lift)
        try:
            append_rows(lifts)
            held = {r.get("id") for r in store.read_record()}
            unheld = [lift for lift in lifts if lift["id"] not in held]
        except Exception as e:  # noqa: BLE001 -- said below; the files are kept either way
            log(f"LIFT FAILED: {type(e).__name__}: {e}")
            unheld = lifts
        for lift in unheld:
            log(f"NOT LIFTED {lift['path']}: its delete row stands over a kept file; lift it: {lift_cmd}")
        if lifts and not unheld:
            log(f"LIFTED {len(lifts)} kept file(s) with restore rows, read back from the store")
    receipt = {
        "what": what, "when": _now(), "by": by, "sid": sid,
        "reason": reason, "goal": goal, "record": record,
        "files": [{k: it.get(k) for k in ("path", "md5", "bytes", "store_version", "archive", "gone",
                                          "kept", "delete_error") if k in it}
                  for it in todo],
        "restore": restore_cmd,
    }
    if todo:
        receipt["receipt"] = archive.put_receipt(receipt)
        log(f"RECEIPT {receipt['receipt']}")
    receipt["failures"] = failures
    return receipt


def restore_rows(rel, record_rows):
    """(newest row, newest DELETE row) for `rel` among the record's rows. The second is
    None when no delete row names `rel`, which leaves nothing to restore."""
    mine = [r for r in record_rows if isinstance(r, dict) and r.get("path") == rel]
    deletes = [r for r in mine if r.get("op") == "delete"]
    return (_deletion_record.newest(mine).get(rel),
            _deletion_record.newest(deletes).get(rel) if deletes else None)


def read_archived(s3, bucket, key, version) -> bytes:
    """The bytes at an archive key, pinned to `version` where the target lets this principal
    read versions. An agent principal cannot on the cold target (s3:GetObjectVersion is
    AccessDenied bucket-wide, guard-2464), so a denied pinned read falls back to the key's
    current version. The key is write-once and unique per run, and each caller compares the
    md5 it expects, so a different object at the key still fails loudly."""
    from botocore.exceptions import ClientError
    pin = {"VersionId": version} if version and version != "null" else {}
    try:
        return s3.get_object(Bucket=bucket, Key=key, **pin)["Body"].read()
    except ClientError as e:
        if not pin or e.response.get("Error", {}).get("Code") != "AccessDenied":
            raise
    return s3.get_object(Bucket=bucket, Key=key)["Body"].read()


def fetch_archived(cold_be, delete_row) -> bytes:
    """The bytes `delete_row` archived, read raw (as ColdArchive wrote them) from the cold
    target (read_archived) and checked against the row's md5 (ArchiveError)."""
    arch = delete_row.get("archive") or {}
    loc = str(arch.get("locator") or "")
    bucket, _, key = loc[len("s3://"):].partition("/") if loc.startswith("s3://") else ("", "", "")
    if not key:
        raise ArchiveError(f"row {delete_row.get('id')} names no s3:// archive locator ({loc!r})")
    endpoint = cold_be.s3_endpoint_url or "aws-regional"
    if bucket != cold_be.bucket or arch.get("endpoint") not in (None, endpoint):
        raise ArchiveError(f"the archive is s3://{bucket} at {arch.get('endpoint')}; this box's "
                           f"cold target is s3://{cold_be.bucket} at {endpoint}")
    data = read_archived(cold_be.s3, bucket, key, arch.get("version"))
    want = arch.get("md5") or delete_row.get("md5")
    if _md5(data) != want:
        raise ArchiveError(f"{loc} reads back md5 {_md5(data)}; the row says {want}")
    return data


def make_restore_row(delete_row, *, ts, stamp, reason, goal, by, sid, content):
    """The row that lifts `delete_row`. `content` says what the path holds next:
    "archived" (the deleted bytes, brought back) or "new" (whatever is written there)."""
    return {"id": f"res-{stamp}-{hashlib.sha1(delete_row['path'].encode('utf-8')).hexdigest()[:10]}",
            "ts": ts, "op": "restore", "path": delete_row["path"], "restores": delete_row.get("id"),
            "content": content, "reason": reason, "goal": goal, "by": by, "sid": sid}


def write_back(world_root: Path, rel: str, data: bytes) -> None:
    """Atomic write. The temp name ends in .tmp, which the sync never pushes."""
    dest = long_path(world_root / rel)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".restore.tmp")
    tmp.write_bytes(data)
    os.replace(tmp, dest)
    if dest.read_bytes() != data:
        raise OSError(f"{rel}: read back different bytes after the write")


def restore(rel, *, store, append_rows, world_root: Path, stamp, reason, goal, by, sid,
            fetch=None, land=None, apply=False, log=print) -> int:
    """--restore for one path: lift the newest delete with a restore row, then, given
    `fetch`, bring back the archived bytes. Returns an exit code.

    The row goes FIRST. The sync withholds a copy whose md5 equals a delete row's
    (_deletion_record.withhold_push), and the restored bytes are exactly those, so bytes
    written before the row would never push. Everything that can refuse is checked
    before anything is written, so a dry run proves the restore can work, and a run
    that stopped after its row resumes when run again."""
    newest_row, delete_row = restore_rows(rel, store.read_record())
    if delete_row is None:
        log(f"REFUSED: world/{RECORD} holds no delete for {rel}, so there is nothing to restore")
        return EXIT_REFUSED
    lifted = newest_row.get("op") != "delete"
    log(f"RESTORE {rel}: lifts {delete_row.get('id')} ({delete_row.get('ts')}Z by "
        f"{delete_row.get('by')}); the newest row is {newest_row.get('op')} {newest_row.get('id')}")
    data = local = None
    if fetch is not None:
        data = fetch(delete_row)
        log(f"ARCHIVE {delete_row['archive'].get('locator')} md5={_md5(data)} bytes={len(data)} "
            f"(read back, md5 match)")
        p = long_path(world_root / rel)
        local = p.read_bytes() if p.is_file() else None
        if local is not None and local != data:
            log(f"REFUSED: this box holds a different file at world/{rel}; move it aside first")
            return EXIT_REFUSED
        got = store.read(rel)
        if got is not None and got[0] != data:
            log(f"REFUSED: the store holds different bytes at world/{rel}: someone wrote it again "
                f"after the delete")
            return EXIT_REFUSED
    ts = _now()
    if not lifted and ts <= str(delete_row.get("ts")):
        log(f"REFUSED: this box's clock reads {ts}Z, not after the delete's {delete_row.get('ts')}Z; "
            f"a restore row must be newer than the delete it lifts")
        return EXIT_REFUSED
    if not apply:
        log("(dry run: nothing written)")
        return EXIT_OK
    if lifted:
        log("the newest row already lifts the delete; no row written")
    else:
        row = make_restore_row(delete_row, ts=ts, stamp=stamp, reason=reason, goal=goal, by=by,
                               sid=sid, content="archived" if fetch is not None else "new")
        append_rows([row])
        if row["id"] not in {r.get("id") for r in store.read_record()}:
            raise RecordError(f"{row['id']} is not in the store copy of {RECORD} after the append")
        log(f"RECORDED {row['id']} in {RECORD}, read back from the store")
    if fetch is None:
        log(f"LIFTED {rel}: whatever is written there now pushes like any new file")
        return EXIT_OK
    if local is None:
        write_back(world_root, rel, data)
    verdict = land(world_root / rel, data)
    ok = verdict.startswith(("in the store", "local backend"))
    log(f"{'RESTORED' if ok else 'NOT LANDED'} world/{rel}: {verdict}")
    if ok and rel.startswith(TREE_PREFIX):
        log("A tree file is deleted only once nothing indexes it: index it again, or the tree "
            "accounting census counts it as unaccounted.")
    return EXIT_OK if ok else EXIT_DELETE


class LiveStore:
    """The live own-cloud store, addressed by world-relative path."""

    def __init__(self, be, world_root: Path):
        self.be, self.root = be, world_root

    def describe(self):
        return (f"[live] bucket={self.be.bucket} endpoint={self.be.s3_endpoint_url or 'aws-regional'} "
                f"prefix={self.be._customer_prefix()}{self.be.env_id}/")

    def head(self, rel):
        """The store's HEAD response for `rel`, or None when it holds no object there."""
        from botocore.exceptions import ClientError
        from owncloud_backend import _NOT_FOUND
        try:
            return self.be.s3.head_object(Bucket=self.be.bucket,
                                          Key=self.be._s3_key(self.root / rel))
        except ClientError as e:
            if e.response.get("Error", {}).get("Code") in _NOT_FOUND:
                return None
            raise

    def read(self, rel):
        """(bytes, version) at the version HEAD names, or None. The bytes are the plaintext,
        decoded as the backend decodes (_owncloud_codec): an object the codec wrote is gzip."""
        from _owncloud_codec import decode_response
        head = self.head(rel)
        if head is None:
            return None
        version = head.get("VersionId")
        pin = {"VersionId": version} if version and version != "null" else {}
        key = self.be._s3_key(self.root / rel)
        return decode_response(self.be.s3.get_object(Bucket=self.be.bucket, Key=key, **pin), key), version

    def delete(self, rel):
        self.be.delete(self.root / rel)

    def gone(self, rel):
        return self.read(rel) is None and not long_path(self.root / rel).exists()

    def read_record(self):
        got = self.read(RECORD)
        return _rows_of(got[0]) if got else []


def _rows_of(data: bytes) -> list:
    """The record's rows from its bytes; a line that is not JSON is skipped."""
    rows = []
    for line in data.decode("utf-8", "replace").splitlines():
        try:
            rows.append(json.loads(line))
        except ValueError:
            continue
    return rows


class ColdArchive:
    """Write-once copies on the pinned cold target, verified by a GET. Written raw and read
    raw: no codec writes this prefix, so a GET returns the very bytes the PUT sent, and a
    decode would gunzip a file whose own bytes begin with the gzip magic."""

    def __init__(self, be, stamp: str, archive_root: str = ARCHIVE_ROOT):
        self.be = be
        self.base = f"{be._customer_prefix()}{be.env_id}/{archive_root}/{stamp}/"

    def describe(self):
        return (f"[archive] bucket={self.be.bucket} endpoint={self.be.s3_endpoint_url or 'aws-regional'} "
                f"base={self.base}")

    def _put(self, key, data):
        digest = hashlib.md5(data)
        resp = self.be.s3.put_object(Bucket=self.be.bucket, Key=key, Body=data,
                                     ContentMD5=base64.b64encode(digest.digest()).decode("ascii"))
        return digest.hexdigest(), resp.get("VersionId")

    def put_verified(self, rel, data):
        key = self.base + "files/" + rel
        want, version = self._put(key, data)
        got = read_archived(self.be.s3, self.be.bucket, key, version)
        if _md5(got) != want or len(got) != len(data):
            raise ArchiveError(f"{rel}: the archived copy reads back {len(got)} B md5 {_md5(got)}, "
                               f"expected {len(data)} B md5 {want}")
        return {"locator": f"s3://{self.be.bucket}/{key}",
                "endpoint": self.be.s3_endpoint_url or "aws-regional",
                "version": version, "md5": want, "bytes": len(data)}

    def put_receipt(self, receipt):
        key = self.base + "RECEIPT.json"
        self._put(key, json.dumps(receipt, indent=1, ensure_ascii=False).encode("utf-8"))
        return f"s3://{self.be.bucket}/{key}"


def _read_batch(args):
    """[(path, successor, allow_uncontained)] from positional paths and/or --from-file JSONL
    rows. A row's own "allow_uncontained" is that path's reason, and --allow-uncontained
    is the positional paths' reason, so one flag never waives the check for a whole file
    of rows. ValueError, naming the row, for one that is not JSON, names no path, or gives
    a path or successor that is not a string (guard-4813)."""
    batch = [(p, args.successor, args.allow_uncontained) for p in args.paths]
    if args.from_file:
        for line in Path(args.from_file).read_text(encoding="utf-8").splitlines():
            if line.strip():
                try:
                    row = json.loads(line)
                except ValueError as e:
                    raise ValueError(f"--from-file row is not JSON ({e}): {line[:120]}") from None
                if not isinstance(row, dict) or not row.get("path"):
                    raise ValueError(f"--from-file row names no path: {line[:120]}")
                if not all(isinstance(row.get(k) or "", str) for k in ("path", "successor")):
                    raise ValueError(f"--from-file row's path and successor must be strings: "
                                     f"{line[:120]}")
                batch.append((row["path"], row.get("successor"), row.get("allow_uncontained")))
    return batch


def fleet_verdict(timeout=900):
    """(safe, why) from store-cutover-check --store deletion_record: SAFE only when
    every live box's sync honors the record. UNSAFE, an error, and a store the check
    does not know (before the seam is registered) all refuse."""
    try:
        r = subprocess.run([sys.executable, str(SCRIPT_DIR / "store-cutover-check.py"),
                            "--store", "deletion_record"], capture_output=True, text=True,
                           timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, f"the fleet check did not run: {e}"
    try:
        doc = json.loads(r.stdout)
    except ValueError:
        doc = {}
    if r.returncode == 0 and doc.get("verdict") == "SAFE":
        return True, "SAFE"
    why = (doc.get("reason") or doc.get("detail")
           or (r.stderr.strip().splitlines() or ["no output"])[-1])
    return False, f"{doc.get('verdict') or f'rc={r.returncode}'}: {why}"


def check_present(store, rows, *, now: datetime, grace_minutes: int = CHECK_GRACE_MINUTES,
                  workers: int = CHECK_WORKERS) -> dict:
    """Which files the record says were deleted on purpose does the store hold again?

    `rows` is the STORE's copy of the record; a box's own copy can lag it. A path whose
    newest row is a delete is HEADed unless that row is younger than the grace (a batch
    in flight); a row whose ts does not parse is HEADed, never skipped. "present" when
    any object is back, "blind" when a HEAD went unanswered and nothing was found (an
    unanswered HEAD is not an absent object), else "clean".

    archived_bytes is True when the store's plaintext has the row's md5 (the plaintext md5
    an object the codec wrote records, else a single-part ETag): the bytes the delete
    archived, pushed back by a stale copy. False is "not provably": new content, or a
    store whose ETag is not a plain md5 (multipart or encrypted objects)."""
    from _owncloud_codec import content_matches, head_plain_md5
    cutoff = now - timedelta(minutes=grace_minutes)
    due, in_grace = [], 0
    for rel, row in sorted(_deletion_record.newest(rows).items()):
        if row.get("op") != "delete":
            continue
        try:
            ts = datetime.strptime(str(row.get("ts")), "%Y-%m-%dT%H:%M:%S")
        except ValueError:
            ts = None
        if ts is not None and ts > cutoff:
            in_grace += 1
            continue
        due.append((rel, row))

    def probe(item):
        try:
            return store.head(item[0]), None
        except Exception as e:  # noqa: BLE001 -- counted as unanswered, never as absent
            return None, f"{type(e).__name__}: {e}"

    present, errors = [], []
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        for (rel, row), (head, err) in zip(due, pool.map(probe, due)):
            if err:
                errors.append({"path": rel, "error": err[:300]})
            elif head is not None:
                etag = str(head.get("ETag") or "").strip('"')
                present.append({"path": rel, "id": row.get("id"), "deleted_at": row.get("ts"),
                                "by": row.get("by"),
                                "last_modified": str(head.get("LastModified") or ""),
                                "etag": etag,
                                "archived_bytes": content_matches(etag.lower(), head_plain_md5(head),
                                                                  str(row.get("md5") or "").lower())})
    return {"verdict": "present" if present else ("blind" if errors else "clean"),
            "checked": len(due), "in_grace": in_grace, "grace_minutes": grace_minutes,
            "present": present, "errors": errors}


def _check_report(args, report: dict) -> int:
    rc = {"clean": EXIT_OK, "n/a": EXIT_OK, "present": EXIT_PRESENT}.get(report["verdict"],
                                                                          EXIT_ENV)
    if args.json:
        print(json.dumps(report, indent=1, ensure_ascii=False))
        return rc
    if report.get("store"):
        print(report["store"])
    if "checked" in report:
        print(f"CHECKED {report['checked']} recorded delete(s) from {report['record_rows']} "
              f"row(s); {report['in_grace']} inside the {report['grace_minutes']}-min grace"
              + ("" if report.get("record_in_store", True)
                 else f"; the store holds no {RECORD} yet (nothing deleted through world-delete)"))
    for p in report.get("present", []):
        same = "the archived bytes" if p.get("archived_bytes") else "not provably the archived bytes"
        print(f"PRESENT {p['path']}  deleted as {p['id']} at {p['deleted_at']}Z by {p['by']}; "
              f"store copy last modified {p['last_modified']}; {same}")
    for e in report.get("errors", []):
        print(f"UNANSWERED {e['path']}  {e['error']}")
    print(f"VERDICT {report['verdict']}" + (f": {report['why']}" if report.get("why") else ""))
    return rc


def run_check(args) -> int:
    """--check against the live store. The record is read from the STORE. The tree index
    is this check's positive control: every world store holds it, and every HEAD derives
    its key the same way, so a wrong prefix reads as blind here instead of reading every
    path as absent (rb-6653). A store with no record yet has deleted nothing through
    world-delete (the first --apply creates it), so that reads as clean with 0 checked."""
    from storage_backend import _bootstrap_env_defaults, get_backend
    _bootstrap_env_defaults()
    from _paths import WORLD_DIR
    be = get_backend()
    if not hasattr(be, "s3"):
        # --apply refuses here as well, so blind would be a daily alarm with no danger
        # behind it (guard-6508).
        return _check_report(args, {"verdict": "n/a",
                                    "why": "no own-cloud store backend on this box, so it "
                                           "records no delete and syncs none back"})
    store = LiveStore(be, Path(WORLD_DIR))
    try:
        control = store.head(TREE_INDEX)
        got = store.read(RECORD)
    except Exception as e:  # noqa: BLE001 -- blind, said as blind
        return _check_report(args, {"verdict": "blind", "store": store.describe(),
                                    "why": f"the store did not answer: {type(e).__name__}: {e}"})
    if control is None:
        return _check_report(args, {"verdict": "blind", "store": store.describe(),
                                    "why": f"the store holds no {TREE_INDEX} under this prefix, "
                                           f"so an absent object proves nothing here"})
    rows = _rows_of(got[0]) if got else []
    report = check_present(store, rows, now=datetime.now(timezone.utc).replace(tzinfo=None),
                           grace_minutes=args.grace_minutes)
    report.update(store=store.describe(), record_rows=len(rows), record_in_store=got is not None)
    return _check_report(args, report)


def run_restore(args) -> int:
    """--restore against the live store and, with --from-archive, the cold target."""
    from storage_backend import _bootstrap_env_defaults, get_backend
    _bootstrap_env_defaults()
    from _paths import WORLD_DIR
    world_root = Path(WORLD_DIR)
    try:
        rel = normalize(args.restore, world_root)
    except ValueError as e:
        print(f"REFUSED: {e}", file=sys.stderr)
        return EXIT_REFUSED
    be = get_backend()
    if not hasattr(be, "s3"):
        print("REFUSED: no own-cloud store backend, so no delete was recorded here to lift",
              file=sys.stderr)
        return EXIT_ENV
    store = LiveStore(be, world_root)
    print(store.describe())
    fetch = None
    if args.from_archive:
        import cold_snapshot
        target = cold_snapshot.resolve_cold_target(os.environ)
        print(cold_snapshot.target_line(target))
        if target["mode"] != "pinned":
            print(f"REFUSED: --from-archive reads the pinned cold target, but it resolves to "
                  f"mode={target['mode']} ({target.get('reason', '')})", file=sys.stderr)
            return EXIT_ENV
        cold = cold_snapshot.build_cold_backend(target)
        fetch = lambda row: fetch_archived(cold, row)  # noqa: E731
    from _fileops import locked_append_jsonl_many
    from _store_land import land
    wrote = []  # whether it reached the record write: the stop message says (reviewer C F8f)

    def append_rows(rows):
        wrote.append(len(rows))
        locked_append_jsonl_many(world_root / RECORD, rows)

    try:
        return restore(rel, store=store, world_root=world_root, append_rows=append_rows,
                       stamp=datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ"),
                       reason=args.reason, goal=args.goal,
                       by=f"{os.environ.get('MIND_AGENT', '?')}@{socket.gethostname()}",
                       sid=os.environ.get("MIND_SID"), fetch=fetch, land=land, apply=args.apply)
    except ArchiveError as e:
        print(f"ARCHIVE FAILED, nothing written: {e}", file=sys.stderr)
        return EXIT_ARCHIVE
    except RecordError as e:
        print(f"RECORD FAILED, no bytes written: {e}", file=sys.stderr)
        return EXIT_RECORD
    except Exception as e:  # noqa: BLE001 -- maybe after its row: say so, never a bare traceback
        said = (f"world/{RECORD} holds every row it wrote; run the same command again to finish."
                if wrote else "It wrote nothing; run the same command again.")
        print(f"RESTORE STOPPED: {type(e).__name__}: {e}. {said}", file=sys.stderr)
        return EXIT_DELETE


def _agents_root(be) -> Path:
    """The backend's agents root, or None when it declares none (: same
    lookup _deletion_record._agents_root uses, so a backend the pull reads has one
    here too)."""
    for root, prefix in getattr(be, "_roots", ()):
        if prefix == "agents":
            return Path(root)
    return None


def run_restore_agents(args) -> int:
    """--restore --agents against the live store and, with --from-archive, the cold
    target (g-399-12: the agents-root record the scheduled pull reads)."""
    from storage_backend import _bootstrap_env_defaults, get_backend
    _bootstrap_env_defaults()
    be = get_backend()
    if not hasattr(be, "s3"):
        print("REFUSED: no own-cloud store backend, so no agent delete was recorded here "
              "to lift", file=sys.stderr)
        return EXIT_ENV
    agents_root = _agents_root(be)
    if agents_root is None:
        print("REFUSED: the backend declares no agents root, so there is no agent record "
              "to lift a delete from", file=sys.stderr)
        return EXIT_ENV
    try:
        rel = normalize_agent(args.restore, agents_root)
    except ValueError as e:
        print(f"REFUSED: {e}", file=sys.stderr)
        return EXIT_REFUSED
    store = LiveStore(be, agents_root)
    print(store.describe())
    fetch = None
    if args.from_archive:
        import cold_snapshot
        target = cold_snapshot.resolve_cold_target(os.environ)
        print(cold_snapshot.target_line(target))
        if target["mode"] != "pinned":
            print(f"REFUSED: --from-archive reads the pinned cold target, but it resolves to "
                  f"mode={target['mode']} ({target.get('reason', '')})", file=sys.stderr)
            return EXIT_ENV
        cold = cold_snapshot.build_cold_backend(target)
        fetch = lambda row: fetch_archived(cold, row)  # noqa: E731
    from _fileops import locked_append_jsonl_many
    from _store_land import land
    wrote = []  # whether it reached the record write: the stop message says (reviewer C F8f)

    def append_rows(rows):
        wrote.append(len(rows))
        locked_append_jsonl_many(agents_root / RECORD, rows)

    try:
        return restore(rel, store=store, world_root=agents_root, append_rows=append_rows,
                       stamp=datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ"),
                       reason=args.reason, goal=args.goal,
                       by=f"{os.environ.get('MIND_AGENT', '?')}@{socket.gethostname()}",
                       sid=os.environ.get("MIND_SID"), fetch=fetch, land=land, apply=args.apply)
    except ArchiveError as e:
        print(f"ARCHIVE FAILED, nothing written: {e}", file=sys.stderr)
        return EXIT_ARCHIVE
    except RecordError as e:
        print(f"RECORD FAILED, no bytes written: {e}", file=sys.stderr)
        return EXIT_RECORD
    except Exception as e:  # noqa: BLE001 -- maybe after its row: say so, never a bare traceback
        said = (f"the agents record holds every row it wrote; run the same command again "
                f"to finish." if wrote else "It wrote nothing; run the same command again.")
        print(f"RESTORE STOPPED: {type(e).__name__}: {e}. {said}", file=sys.stderr)
        return EXIT_DELETE


def run_agents(args) -> int:
    """--agents: the delete command on agent files (). Paths are
    agents-root-relative; the record is the agents root's deletions.jsonl, the
    file the scheduled agent-file pull reads; the archive lands under
    graveyard/agent-deletions. Same order as the world's: archive+read back,
    record+read back, delete, read back. Dry run without --apply."""
    from storage_backend import _bootstrap_env_defaults, get_backend
    _bootstrap_env_defaults()
    be = get_backend()
    if not hasattr(be, "s3"):
        print("REFUSED: no own-cloud store backend, so there is no shared copy to record "
              "a deletion against", file=sys.stderr)
        return EXIT_ENV
    agents_root = _agents_root(be)
    if agents_root is None:
        print("REFUSED: the backend declares no agents root, so there is no agents-root "
              "record the scheduled pull could read", file=sys.stderr)
        return EXIT_ENV
    try:
        batch = [(normalize_agent(p, agents_root), s, why) for p, s, why in _read_batch(args)]
    except (ValueError, OSError) as e:  # OSError: a --from-file that cannot be read
        print(f"REFUSED: {e}", file=sys.stderr)
        return EXIT_REFUSED
    unreasoned = [rel for rel, _, why in batch if why is not None and not (isinstance(why, str)
                                                                           and why.strip())]
    if unreasoned:
        print(f"REFUSED: allow_uncontained must be a reason, not a flag: {', '.join(unreasoned[:5])}",
              file=sys.stderr)
        return EXIT_REFUSED
    try:  # the pull-side predicates: refusing what the pull never lists
        import owncloud_sync as _sync
        pull_lists = lambda seg: _sync._is_excluded_dir(seg)  # noqa: E731
        machine_local = lambda name: _sync._is_machine_local(name, "agents")  # noqa: E731
    except Exception:  # noqa: BLE001 -- a box without the sync module still deletes
        pull_lists = machine_local = None
    import cold_snapshot
    target = cold_snapshot.resolve_cold_target(os.environ)
    print(cold_snapshot.target_line(target))
    if target["mode"] != "pinned":
        print(f"REFUSED: the archive must sit outside the live store's blast radius, but the cold "
              f"target resolves to mode={target['mode']} ({target.get('reason', '')})", file=sys.stderr)
        return EXIT_ENV
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    archive = ColdArchive(cold_snapshot.build_cold_backend(target), stamp, ARCHIVE_ROOT_AGENTS)
    print(archive.describe())
    store = LiveStore(be, agents_root)
    print(store.describe())
    if args.apply:
        import owncloud_sync
        if not getattr(owncloud_sync, "HONORS_DELETION_RECORD", False):
            print("REFUSED --apply: this box's sync does not honor deletions.jsonl yet "
                  "(owncloud_sync.HONORS_DELETION_RECORD), so a peer's copy would push each file "
                  "back. Land the record seam fleet-wide first.", file=sys.stderr)
            return EXIT_ENV
        safe, why = fleet_verdict()
        if not safe:
            print(f"REFUSED --apply: not every live box's sync is known to honor "
                  f"deletions.jsonl ({why}); a peer still on older code would push each file "
                  f"back. Per-box detail: bash core/scripts/store-cutover-check.sh "
                  f"--store deletion_record", file=sys.stderr)
            return EXIT_ENV
    rels = list(dict.fromkeys(rel for rel, _, _ in batch))
    successors = {rel: s for rel, s, _ in batch if s}
    overrides = {rel: why for rel, _, why in batch if why}
    # No citation walk on the agents side: the world's walk scans the world root for
    # tree refs and live links; agent files carry no tree, and the scheduled pull's
    # contract is the deletion record, not citations. --allow-cited stays accepted so
    # the two command shapes share their flags, and records nothing.
    items = []
    for rel in rels:
        it = {"path": rel}
        why = refusal_agents(rel, pull_lists=pull_lists, machine_local=machine_local)
        succ = successors.get(rel)
        if why is None and succ is not None:
            if succ in rels:
                why = f"its successor {succ} is in this same batch"
            elif store.head(succ) is None:
                why = f"its successor {succ} is not in the store"
        if why:
            it.update(action="refuse", why=why)
            items.append(it)
            continue
        got = store.read(rel)
        local = long_path(agents_root / rel)
        mine = local.read_bytes() if local.is_file() else None
        if got is None:
            if mine is None:
                it.update(action="skip", why="absent from the store and from this box")
            else:
                it.update(action="refuse", why="the store has no copy but this box does: deleted "
                          "elsewhere or never pushed -- resolve it before deleting")
        elif mine is not None and _md5(mine) != _md5(got[0]):
            it.update(action="refuse", why="this box's copy differs from the store copy: sync first")
        else:
            data, version = got
            it.update(action="delete", md5=_md5(data), bytes=len(data), store_version=version,
                      local_copy=mine is not None, data=data)
        items.append(it)
    counts = {a: sum(1 for it in items if it["action"] == a) for a in ("delete", "refuse", "skip")}
    for it in items:
        tail = f"md5={it['md5']} bytes={it['bytes']}" if it["action"] == "delete" else it["why"]
        print(f"{it['action'].upper():7} {it['path']}  {tail}")
    print(f"PLAN delete={counts['delete']} refuse={counts['refuse']} skip={counts['skip']}"
          f"{'' if args.apply else '  (dry run: nothing written)'}")
    public = [{k: v for k, v in it.items() if k != "data"} for it in items]
    if counts["refuse"] and not args.skip_refused:
        if args.json:
            print(json.dumps({"plan": public}, indent=1))
        return EXIT_REFUSED
    if not args.apply:
        if args.json:
            print(json.dumps({"plan": public}, indent=1))
        return EXIT_OK
    from _fileops import locked_append_jsonl_many
    by = f"{os.environ.get('MIND_AGENT', '?')}@{socket.gethostname()}"
    try:
        receipt = apply_plan(items, store=store, archive=archive, stamp=stamp, reason=args.reason,
                             goal=args.goal, successors=successors, by=by,
                             sid=os.environ.get("MIND_SID"), allow_cited=args.allow_cited,
                             agents=True,
                             append_rows=lambda rows: locked_append_jsonl_many(agents_root / RECORD,
                                                                               rows))
    except ArchiveError as e:
        print(f"ARCHIVE FAILED, nothing recorded or deleted: {e}", file=sys.stderr)
        return EXIT_ARCHIVE
    except RecordError as e:
        print(f"RECORD FAILED, nothing deleted: {e}", file=sys.stderr)
        return EXIT_RECORD
    if args.json:
        print(json.dumps(receipt, indent=1, ensure_ascii=False))
    return EXIT_DELETE if receipt["failures"] else EXIT_OK


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("paths", nargs="*", help="world-relative paths (or world/..., or absolute)")
    ap.add_argument("--from-file", help='JSONL, one {"path": ..., "successor": ..., '
                                        '"allow_uncontained": "<why>" (optional)} per line')
    ap.add_argument("--reason", default=None, help="why these files go (lands in every row)")
    ap.add_argument("--goal", default=None, help="the goal this deletion serves")
    ap.add_argument("--successor", default=None, help="where the content lives now (single-path use)")
    ap.add_argument("--allow-cited", default=None, metavar="JUSTIFICATION",
                    help="delete even when live text cites a path; the citers land in its row")
    ap.add_argument("--allow-uncontained", default=None, metavar="JUSTIFICATION",
                    help="delete the positional tree node(s) even when the successor lacks some "
                         "of its blocks; the count and this reason land in the row (a --from-file "
                         "row carries its own)")
    ap.add_argument("--skip-refused", action="store_true",
                    help="delete the rest of the batch when some paths are refused")
    ap.add_argument("--apply", action="store_true", help="act; without it this is a dry run")
    ap.add_argument("--json", action="store_true", help="emit the plan or receipt as JSON")
    ap.add_argument("--check", action="store_true",
                    help="read-only: list files the record says were deleted that the store "
                         "holds again (exit 1 if any, 6 if blind)")
    ap.add_argument("--grace-minutes", type=int, default=CHECK_GRACE_MINUTES,
                    help="with --check: skip rows younger than this (a batch in flight)")
    ap.add_argument("--restore", metavar="PATH", default=None,
                    help="lift the record's newest delete for PATH (a dry run unless --apply)")
    ap.add_argument("--from-archive", action="store_true",
                    help="with --restore: also bring back the archived bytes, md5-checked")
    ap.add_argument("--agents", action="store_true",
                    help="agent files: each path is agents-root-relative (<agent>/<path>), "
                         "the record is the agents root's deletions.jsonl the scheduled agent-file "
                         "pull reads, and the archive lands under graveyard/agent-deletions "
                         "(g-399-12)")
    args = ap.parse_args(argv)
    if args.check:
        if args.paths or args.from_file or args.apply or args.restore or args.agents:
            ap.error("--check takes no paths, never deletes and never restores")
        return run_check(args)
    if args.restore:
        if (args.paths or args.from_file or args.successor or args.allow_cited
                or args.allow_uncontained or args.skip_refused):
            ap.error("--restore takes one path and none of the delete options")
        if not args.reason:
            ap.error("the following arguments are required: --reason")
        return run_restore_agents(args) if args.agents else run_restore(args)
    if args.from_archive:
        ap.error("--from-archive goes with --restore")
    if not args.reason:
        ap.error("the following arguments are required: --reason")
    if args.successor and len(args.paths) != 1:
        ap.error("--successor names one path's successor; use --from-file for a batch")
    if args.allow_uncontained and args.from_file:
        ap.error('--allow-uncontained is for positional paths; give each --from-file row its own '
                 '"allow_uncontained" reason')
    if args.agents:
        return run_agents(args)

    from storage_backend import _bootstrap_env_defaults, get_backend
    _bootstrap_env_defaults()
    from _paths import PROJECT_ROOT, WORLD_DIR
    import cold_snapshot
    import tree as _tree

    world_root = Path(WORLD_DIR)
    try:  # the input first: the fleet check below can take 900 s (reviewer C F8e)
        batch = [(normalize(p, world_root), normalize(s, world_root) if s else None, why)
                 for p, s, why in _read_batch(args)]
    except (ValueError, OSError) as e:  # OSError: a --from-file that cannot be read
        print(f"REFUSED: {e}", file=sys.stderr)
        return EXIT_REFUSED
    unreasoned = [rel for rel, _, why in batch if why is not None and not (isinstance(why, str)
                                                                           and why.strip())]
    if unreasoned:
        print(f"REFUSED: allow_uncontained must be a reason, not a flag: {', '.join(unreasoned[:5])}",
              file=sys.stderr)
        return EXIT_REFUSED
    target = cold_snapshot.resolve_cold_target(os.environ)
    print(cold_snapshot.target_line(target))
    be = get_backend()
    if not hasattr(be, "s3"):
        print("REFUSED: no own-cloud store backend, so there is no shared copy to record a "
              "deletion against", file=sys.stderr)
        return EXIT_ENV
    store = LiveStore(be, world_root)
    print(store.describe())
    if target["mode"] != "pinned":
        print(f"REFUSED: the archive must sit outside the live store's blast radius, but the cold "
              f"target resolves to mode={target['mode']} ({target.get('reason', '')})", file=sys.stderr)
        return EXIT_ENV
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    archive = ColdArchive(cold_snapshot.build_cold_backend(target), stamp)
    print(archive.describe())
    if args.apply:
        import owncloud_sync
        if not getattr(owncloud_sync, "HONORS_DELETION_RECORD", False):
            print("REFUSED --apply: this box's sync does not honor world/deletions.jsonl yet "
                  "(owncloud_sync.HONORS_DELETION_RECORD), so a peer's copy would push each file "
                  "back. Land tree-conservation item 3 fleet-wide first.", file=sys.stderr)
            return EXIT_ENV
        safe, why = fleet_verdict()
        if not safe:
            print(f"REFUSED --apply: not every live box's sync is known to honor "
                  f"world/deletions.jsonl ({why}); a peer still on older code would push each "
                  f"file back. Per-box detail: bash core/scripts/store-cutover-check.sh "
                  f"--store deletion_record", file=sys.stderr)
            return EXIT_ENV

    rels = list(dict.fromkeys(rel for rel, _, _ in batch))
    successors = {rel: s for rel, s, _ in batch if s}
    overrides = {rel: why for rel, _, why in batch if why}
    nodes = _tree.read_tree().get("nodes", {})
    indexed = {n.get("file") for n in nodes.values() if isinstance(n, dict) and n.get("file")}
    cited = find_citations(rels, tree_refs=_tree._iter_body_md_refs(nodes), nodes=nodes,
                           files=citing_files(world_root, Path(PROJECT_ROOT), set(rels)))
    items = plan(rels, store=store, world_root=world_root, indexed=indexed, cited=cited,
                 allow_cited=args.allow_cited, successors=successors, allow_uncontained=overrides)
    counts = {a: sum(1 for it in items if it["action"] == a) for a in ("delete", "refuse", "skip")}
    for it in items:
        tail = f"md5={it['md5']} bytes={it['bytes']}" if it["action"] == "delete" else it["why"]
        if it.get("mentioned_by"):
            tail += f"  (mentioned by {len(it['mentioned_by'])} event record(s))"
        print(f"{it['action'].upper():7} {it['path']}  {tail}")
    print(f"PLAN delete={counts['delete']} refuse={counts['refuse']} skip={counts['skip']}"
          f"{'' if args.apply else '  (dry run: nothing written)'}")
    public = [{k: v for k, v in it.items() if k != "data"} for it in items]
    if counts["refuse"] and not args.skip_refused:
        if args.json:
            print(json.dumps({"plan": public}, indent=1))
        return EXIT_REFUSED
    if not args.apply:
        if args.json:
            print(json.dumps({"plan": public}, indent=1))
        return EXIT_OK

    from _fileops import locked_append_jsonl_many
    by = f"{os.environ.get('MIND_AGENT', '?')}@{socket.gethostname()}"
    try:
        receipt = apply_plan(items, store=store, archive=archive, stamp=stamp, reason=args.reason,
                             goal=args.goal, successors=successors, by=by,
                             sid=os.environ.get("MIND_SID"), allow_cited=args.allow_cited,
                             append_rows=lambda rows: locked_append_jsonl_many(world_root / RECORD, rows))
    except ArchiveError as e:
        print(f"ARCHIVE FAILED, nothing recorded or deleted: {e}", file=sys.stderr)
        return EXIT_ARCHIVE
    except RecordError as e:
        print(f"RECORD FAILED, nothing deleted: {e}", file=sys.stderr)
        return EXIT_RECORD
    if args.json:
        print(json.dumps(receipt, indent=1, ensure_ascii=False))
    return EXIT_DELETE if receipt["failures"] else EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
