#!/usr/bin/env python3
"""decision-rule-retire.py -- retire Decision Rules from a tree node without losing them
(tree-conservation plan, Phase 3 item 6).

reflect-maintain Step 2.55 retires rules that were never applied. It used to delete each
line with an Edit, and nothing kept the line. A rule is a "- " line at the margin of a
`## Decision Rules` section (every such section in the node, never one inside a code
fence) plus the lines indented under it (a blank line inside it counts when an indented
line follows); the next line at the margin ends it. This command makes two writes, in an
order where nothing can be lost:
  1. ARCHIVE. Append each rule exactly as it stands, with the date, reason and source, to
     <node dir>/.archive/<key>.retired-rules.md (created on first use). Read it back and
     land it in the store, where it is read back too. The tree accounting census counts
     anything under .archive/ as accounted archive, and the file stays readable by every
     agent. An offsite archive would keep the bytes but not recall (guard-7756).
  2. REMOVE. Read the node again, as it is now: the land above can take minutes, and a
     rule appended meanwhile must stay. Drop one occurrence of each rule, stamp the front
     matter with the same two stampers decision-rules-append.py uses, read the node back
     and land it. If a rule changed or went away meanwhile, nothing is removed.
Each write reads its file inside one lock per tree (_fileops; a lock-table row on
own-cloud), so two retirements take turns; the store lands happen outside it, because a
land can outlast the lock's 30 s stale break. So two retirements of the SAME node at once
can stop the first at its archive read-back (the store then holds the second's entry
after its own): exit 5, nothing lost, and a re-run archives those rules a second time.
decision-rules-append.py takes no lock, so its append can still fall in the milliseconds
between that read and the write, the same window any edit has. Across boxes the store
merges each file by section (merge_tree_node_md): an archive entry is a new section and
merges in, and a node section changed on both sides freezes for a reader instead of
being overwritten, so a stale copy loses nothing (guard-6880).
The whole call refuses, and writes nothing, if any line is not the first line of a rule
in that section. If the archive does not land, nothing is removed. Both writes are binary
and keep the newline convention of the stamper they call (tree-front-matter-sync.py: a
node with any CRLF is written CRLF; guard-7127). The tree-growth bound that script
writers of node bodies owe (guard-7749) is not called: the node write only removes
lines, which the bound never refuses, and the archive is not a node retrieval reads.

Input: each rule's first line on stdin, one per line. To bring a rule back, append it to
the node's `## Decision Rules` section again with decision-rules-append.sh.

Exit codes: 0 retired (or a clean dry run), 1 bad input, 2 refused (nothing written),
5 stopped part way: nothing is lost, the rules are in the node, in the landed archive, or
both, and the message says which. The archive always lands first.
"""
from __future__ import annotations

import argparse
import importlib.util
import os
import re
import socket
import sys
from collections import Counter
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))
from _long_path import long_path  # noqa: E402

SECTION_HEADING = "## Decision Rules"
_FENCE = re.compile(r" {0,3}(`{3,}|~{3,})")  # world_delete.recall_blocks' fence
EXIT_OK, EXIT_INPUT, EXIT_REFUSED, EXIT_LAND = 0, 1, 2, 5


def companion_path(node_path: Path) -> Path:
    return node_path.parent / ".archive" / f"{node_path.stem}.retired-rules.md"


def tree_rel(path: Path) -> str:
    """world/knowledge/tree/... for messages and the archive entry."""
    parts = Path(path).as_posix().split("/knowledge/tree/")
    return "world/knowledge/tree/" + parts[-1] if len(parts) > 1 else Path(path).as_posix()


def lock_path(node_path: Path) -> Path:
    """One lock for every retirement in a tree: each hold lasts milliseconds, and a path
    this short needs no long_path, which would break the store's lock key (its warning)."""
    parts = Path(node_path).as_posix().split("/knowledge/tree/")
    base = parts[0] + "/knowledge/tree" if len(parts) > 1 else Path(node_path).parent.as_posix()
    return Path(base) / ".archive" / "retired-rules.lock"


class NoLock(Exception):
    """The lock was not taken, so nothing was written under it."""


@contextmanager
def file_lock(path: Path):
    """_fileops' lock: a lock file here, a lock-table row on own-cloud."""
    from _fileops import acquire_lock, release_lock
    try:
        acquire_lock(path)
    except Exception as e:  # noqa: BLE001 - a timeout, or _write_queue's backpressure
        raise NoLock(f"could not take the retire lock {path.as_posix()}: {e!r}") from e
    try:
        yield
    finally:
        release_lock(path)


def _same(line: str, target: str) -> bool:
    return line.strip() == target.strip()


def _spans(lines):
    """[(i, j)] for each rule in every `## Decision Rules` section (a node can carry more than
    one): lines[i] is a "- " line at the margin and lines[i + 1:j] the lines indented under
    it. A line inside a code fence is never a heading or a rule. None if there is no section."""
    code, fence = [], None
    for line in lines:
        f = _FENCE.match(line)
        code.append(bool(fence or f))
        if fence:
            if f and f.group(1)[0] == fence[0] and len(f.group(1)) >= len(fence) \
                    and not line.strip()[len(f.group(1)):].strip():
                fence = None
        elif f:
            fence = f.group(1)
    starts = [i for i, l in enumerate(lines) if not code[i] and l.strip() == SECTION_HEADING]
    if not starts:
        return None
    spans = []
    for start in starts:
        end = next((i for i in range(start + 1, len(lines))
                    if not code[i] and lines[i].startswith("## ")), len(lines))
        for i in range(start + 1, end):
            if not code[i] and lines[i].startswith("- "):
                j = k = i + 1
                while k < end and (not lines[k].strip() or lines[k][:1] in (" ", "\t")):
                    k += 1
                    if lines[k - 1].strip():
                        j = k   # a blank line belongs only when an indented line follows it
                spans.append((i, j))
    return spans


def remove_rules(body: str, targets) -> tuple[str, list, list]:
    """(body without one occurrence of each target's rule, targets that are not the first
    line of a rule, the rules taken, each exactly as it stood). A target given twice
    removes two occurrences."""
    lines = body.split("\n")
    spans = _spans(lines)
    if spans is None:
        return body, list(targets), []
    drop, missing, taken = set(), [], []
    for t in targets:
        hit = next(((i, j) for i, j in spans if i not in drop and _same(lines[i], t)), None)
        if hit is None:
            missing.append(t)
        else:
            drop.update(range(*hit))
            taken.append("\n".join(lines[hit[0]:hit[1]]))
    return "\n".join(l for i, l in enumerate(lines) if i not in drop), missing, taken


def _rules_in(text: str) -> Counter:
    lines = text.split("\n")
    return Counter("\n".join(lines[i:j]) for i, j in _spans(lines) or [])


def archive_entry(rules, *, rel, reason, source, by, now) -> str:
    head = f"\n## {now} -- {reason}\n\nFrom `{rel}`" + (f", source {source}" if source else "") \
        + f", by {by}.\n\n"
    return head + "".join(r + "\n" for r in rules)


def archive_header(rel) -> str:
    return (f"# Retired decision rules: {Path(rel).stem}\n\n"
            f"Rules retired from `{rel}` by decision-rule-retire.py, each kept exactly as it "
            f"stood. To bring one back, append it to that node's `{SECTION_HEADING}` section "
            f"again (decision-rules-append.sh).\n")


def write_atomic(path: Path, data: bytes) -> None:
    """The temp name ends in .tmp, which the sync never pushes."""
    dest = long_path(path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".retire.tmp")
    tmp.write_bytes(data)
    os.replace(tmp, dest)


def _read(path: Path) -> tuple[str, bool]:
    """(the text with LF line ends, whether the file had any CRLF)."""
    raw = long_path(path).read_bytes()
    return raw.decode("utf-8").replace("\r\n", "\n"), b"\r\n" in raw


def _landed(verdict: str) -> bool:
    return verdict.startswith(("in the store", "local backend"))


def retire(node_path: Path, targets, *, reason, source, by, now, land, stamp_text, stamp_file,
           lock=None, dry_run=False, log=print) -> int:
    """Archive, then remove. Returns an exit code; every refusal precedes every write.
    `lock()` gives the `with` block each write reads its file in (default: file_lock)."""
    rel = tree_rel(node_path)
    _, missing, taken = remove_rules(_read(node_path)[0], targets)
    for m in missing:
        log(f"REFUSED: not the first line of a rule (a \"- \" line at the margin) in the "
            f"{SECTION_HEADING} section of {rel}: {m.strip()[:160]}")
    if missing:
        log("Nothing was written.")
        return EXIT_REFUSED
    comp = companion_path(node_path)
    comp_rel = tree_rel(comp)
    for t in targets:
        log(f"▸ DECISION RULE: retiring: {t.strip()[:160]}")
    lines = sum(r.count("\n") + 1 for r in taken)
    size = f"{len(taken)} rule(s), {lines} line(s)"
    if dry_run:
        log(f"DRY-RUN: would archive {size} to {comp_rel}, then remove them from {rel}")
        return EXIT_OK
    hold = lock or (lambda: file_lock(lock_path(node_path)))

    # 1. ARCHIVE, read back, land: nothing leaves the node until this holds.
    try:
        with hold():
            old = long_path(comp).read_bytes() if long_path(comp).is_file() else None
            data = ((old.decode("utf-8") if old is not None else archive_header(rel))
                    + archive_entry(taken, rel=rel, reason=reason, source=source, by=by,
                                    now=now)).encode("utf-8")
            write_atomic(comp, data)
            same = long_path(comp).read_bytes() == data
    except NoLock as e:
        log(f"STOPPED: {e}; nothing was removed from {rel}")
        return EXIT_LAND
    if not same:
        log(f"STOPPED: {comp_rel} read back different bytes; nothing was removed from {rel}")
        return EXIT_LAND
    verdict = land(comp, data)
    if not _landed(verdict):
        log(f"STOPPED: {comp_rel} is not in the store ({verdict}); nothing was removed from {rel}")
        return EXIT_LAND
    log(f"ARCHIVED {size} to {comp_rel}: {verdict}")

    # 2. REMOVE from the node as it reads now, stamp, read back, land.
    try:
        with hold():
            body, crlf = _read(node_path)
            new_body, _, now_taken = remove_rules(body, targets)
            if now_taken == taken:   # a rule that changed or went away is shorter or differs
                new_body = stamp_text(new_body)
                write_atomic(node_path, (new_body.replace("\n", "\r\n") if crlf else new_body)
                             .encode("utf-8"))
    except NoLock as e:
        log(f"STOPPED: {e}; nothing was removed from {rel}; the archive holds its rules too: "
            f"{comp_rel}")
        return EXIT_LAND
    if now_taken != taken:
        log(f"STOPPED: {rel} changed while the archive landed, so nothing was removed from it; "
            f"its rules stay there, and the archive holds them too: {comp_rel}")
        return EXIT_LAND
    stamp_file(node_path)
    after = long_path(node_path).read_bytes()
    if _rules_in(body) - _rules_in(after.decode("utf-8").replace("\r\n", "\n")) != Counter(taken):
        log(f"STOPPED: {rel} did not read back with exactly the retired rules removed; the "
            f"archive holds them: {comp_rel}")
        return EXIT_LAND
    verdict = land(node_path, after)
    log(f"{'RETIRED' if _landed(verdict) else 'NOT LANDED'} {len(taken)} rule(s) from {rel}: {verdict}")
    return EXIT_OK if _landed(verdict) else EXIT_LAND


def _stampers():
    """decision-rules-append.py's two front-matter stampers, so the contract lives in one
    place (guard-2676): the session/last_updated text stamp and the canonical stamper."""
    spec = importlib.util.spec_from_file_location("decision_rules_append",
                                                  SCRIPTS / "decision-rules-append.py")
    dra = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(dra)
    sid = os.environ.get("MIND_SID", "").strip()
    return (lambda body: dra.stamp_session(body, sid)), dra._stamp_front_matter


def main(argv=None) -> int:
    from _stdio import reconfigure_stdio
    reconfigure_stdio()   # the rules arrive on stdin: utf-8 whatever the console's code page
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--node-path", required=True,
                    help="the tree node .md (world/knowledge/tree/..., tree-relative, or absolute)")
    ap.add_argument("--reason", required=True, help="why these rules retire (kept in the archive)")
    ap.add_argument("--source", default=None, help="the goal or step retiring them")
    ap.add_argument("--dry-run", action="store_true", help="report, write nothing")
    args = ap.parse_args(argv)
    targets = [line for line in sys.stdin.read().splitlines() if line.strip()]
    if not targets:
        print("REFUSED: no rule lines on stdin", file=sys.stderr)
        return EXIT_INPUT
    from tree import resolve_node_path
    node_path = str(resolve_node_path(args.node_path))
    # A long path comes back in long_path's \\?\ form. Every read and write here wraps its
    # path itself; the store key and the lock key are made from the plain path (as world-move).
    node_path = Path("\\\\" + node_path[8:] if node_path.startswith("\\\\?\\UNC\\")
                     else node_path[4:] if node_path.startswith("\\\\?\\") else node_path)
    if not long_path(node_path).is_file():
        print(f"REFUSED: no node file at {node_path} (from --node-path {args.node_path!r})",
              file=sys.stderr)
        return EXIT_INPUT
    from _store_land import land
    stamp_text, stamp_file = _stampers()
    return retire(node_path, targets, reason=args.reason, source=args.source,
                  by=f"{os.environ.get('MIND_AGENT', '?')}@{socket.gethostname()}",
                  now=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), land=land,
                  stamp_text=stamp_text, stamp_file=stamp_file, dry_run=args.dry_run)


if __name__ == "__main__":
    sys.exit(main())
