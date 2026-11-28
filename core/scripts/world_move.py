#!/usr/bin/env python3
"""world-move: move world files on a synced store so the old path stays gone
(tree-conservation plan, Phase 3 item 5).

A local mv does not move a file on an own-cloud world. The new path pushes as new
content, the old object stays in the store, and the next pull brings it back as a stale
twin (guard-4004, guard-7748). Every tree reorg ended that way, and the retirement stubs
were the cleanup. This command is the move, in an order where nothing can be lost:

  1. COPY each file to its new path from the STORE's bytes. A local copy that differs
     from the store refuses (sync first). A new path that already holds the file counts
     as copied: the same bytes, or the same text with the refs step 3 rewrote
     (world_delete.canon_refs). Anything else there refuses. A new path the deletion
     record deleted gets a restore row first (world_delete.restore without the archive:
     the move brings the new bytes), every one checked before any row is written. Left
     deleted in the record, a live file is withheld from the store when its bytes are the
     deleted ones, and the Read redirect and the census call it deleted.
  2. LAND each new file in the store and read it back (the PostToolUse hook route,
     guard-7080), and each old file only this box holds: unlinked, it could come back
     from a push still in flight (guard-6433) with no row to say it moved, so step 4
     retires it like the rest. Nothing is deleted unless every file landed.
  3. REPOINT inbound tree refs old -> new (tree-inbound-ref-fix.py --apply, guard-1247),
     so world-delete's citation check reads the repointed text. The fixer rewrites refs
     inside the new files too. A non-zero exit stops here (exit 7).
  4. RETIRE the old paths through world-delete --apply, each with its new path as the
     successor: offsite archive, the deletion record, delete, read back. Every pair goes
     (an old path already gone is skipped there), so its containment check reads each
     moved ref in one spelling. The record's redirect then answers anyone still holding
     an old path.

An old path X.md moves what belongs to it, as the local mv did: the directory X/ beside
it (every file under it, from the store listing and this box's tree) and its archives
beside it, <dir>/.archive/X.<suffix> (decision-rule-retire's retired rules, restored
twins), to <new dir>/.archive/<new stem>.<suffix>. An archive that a longer sibling
node's name also prefixes (X.v2.full.md beside node X.v2.md, on this disk or in the
store) stays with that node. So does a file that is a move's own new path: resuming a move
of X.md into its own .archive/ meets the copy the first run landed there (g-378-15632).

Refused before anything is written: a move onto its own path, two moves to one new
path, a path that is both moved and a move's target, and a move that changes only the
case of a path (one file on a case-insensitive disk; move through another name first).
Also a file whose own markdown links would no longer reach their files from its new
path: the copy keeps its bytes, so a link re-resolves from the new directory. The
refusal names the form each link needs there; edit them, or move their files in the
same batch (reviewer C F2). And a copy this box still holds of a path the deletion record
deleted: the sync removes it, and a move would bring the deleted bytes back.

Input: a `tree-update.sh --reparent` result on stdin (its file_moves), a bare JSON list
of {"old": ..., "new": ...}, or --from-file JSONL of the same. Paths are world-relative,
world/..., or absolute under the world root. The default is a DRY RUN; --apply acts.
The dry run cannot see step 4's own refusals (a path non-tree text still cites, one
the index still names): world-delete makes them at --apply, after the new files land.
Step 4 also needs the fleet gate world-delete --apply needs. While either refuses,
steps 1-3 stand, the old paths stay (the census lists them), and the same command run
again with --apply resumes: copied files count as done, retired ones as moved. On a
box with no own-cloud store the disk is the store, so a move is a copy and an unlink,
with nothing to record.

Exit codes: 0 moved, 2 refused (nothing written), 5 a file or a restore row did not land
(nothing deleted), 7 copied and landed but the old paths stay (the repoint or world-delete
refused, failed, or gave no exit status in time; the output above says why).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import posixpath
import socket
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))
from _long_path import long_path  # noqa: E402
from world_delete import _MD_LINK, canon_refs  # noqa: E402

EXIT_OK, EXIT_REFUSED, EXIT_LAND, EXIT_OLD_KEPT = 0, 2, 5, 7


def _md5(b: bytes) -> str:
    return hashlib.md5(b).hexdigest()


def _local(world_root: Path, rel: str):
    p = long_path(world_root / rel)
    return p.read_bytes() if p.is_file() else None


def read_pairs(raw: str, from_file: str | None) -> list:
    """[(old, new)] in input order: a reparent result's file_moves, a bare list, or JSONL.
    ValueError for an error document, a row that is not a move, or no moves at all."""
    if from_file:
        rows = [json.loads(line) for line in
                Path(from_file).read_text(encoding="utf-8").splitlines() if line.strip()]
    else:
        doc = json.loads(raw)
        if isinstance(doc, dict) and doc.get("error"):
            raise ValueError(f"the input is an error, not moves: {str(doc['error'])[:200]}")
        rows = doc.get("file_moves", []) if isinstance(doc, dict) else doc
    if not isinstance(rows, list) or not rows:
        raise ValueError("the input holds no moves")
    for r in rows:
        if not (isinstance(r, dict) and r.get("old") and r.get("new")):
            raise ValueError(f"not a move: {json.dumps(r)[:200]}")
    return [(r["old"], r["new"]) for r in rows]


def expand(pairs, *, world_root: Path, store_names) -> dict:
    """{old: new} for every file the moves carry: X.md brings the directory X/ and its
    archives <dir>/.archive/X.* (store_names(dir) union this box's tree), except a file that
    is some move's own new path. ValueError when two moves disagree, or for a move the run
    could not survive (see the module doc)."""
    out = {}

    def put(old, new):
        if out.setdefault(old, new) != new:
            raise ValueError(f"{old} is moved to both {out[old]} and {new}")

    def names(d):
        found = set(store_names(d))
        local_dir = long_path(world_root / d)
        if local_dir.is_dir():
            for dirpath, _dirs, files in os.walk(local_dir):
                for f in files:
                    found.add((Path(dirpath) / f).relative_to(local_dir).as_posix())
        return sorted(n for n in found if not n.endswith(".tmp"))

    targets = {new for _, new in pairs}
    tops = {}  # the store's file names directly in a directory, listed once
    for old, new in pairs:
        put(old, new)
        if not (old.endswith(".md") and new.endswith(".md")):
            continue
        od, nd = old[:-3], new[:-3]
        for rel in names(od):
            put(f"{od}/{rel}", f"{nd}/{rel}")
        (op, ostem), (np_, nstem) = od.rpartition("/")[::2], nd.rpartition("/")[::2]
        oarch, narch = (op + "/" if op else "") + ".archive", (np_ + "/" if np_ else "") + ".archive"
        for rel in names(oarch):
            if not rel.startswith(ostem + "."):
                continue
            if f"{oarch}/{rel}" in targets:
                continue  # a move's own new path: the copy a first run landed ()
            sib = f"{ostem}.{rel[len(ostem) + 1:].split('.')[0]}.md"
            longer = (op + "/" if op else "") + sib
            if long_path(world_root / longer).is_file():
                continue  # X.v2.full.md is node X.v2's: a prefix is not ownership (rb-9939)
            if op not in tops:  # or a node only the store holds yet (guard-5557). Never the
                # world root's listing, which is every object: a root node reads this disk
                tops[op] = {n for n in store_names(op) if "/" not in n} if op else set()
            if sib in tops[op]:
                continue
            put(f"{oarch}/{rel}", f"{narch}/{nstem}{rel[len(ostem):]}")
    news = {}
    for old, new in out.items():
        if old.casefold() == new.casefold():
            why = ("a move onto its own path would delete its only copy" if old == new else
                   "a case-only rename is one file on a case-insensitive disk; move it through "
                   "another name first")
            raise ValueError(f"{old} -> {new}: {why}")
        if new.casefold() in news:
            raise ValueError(f"{news[new.casefold()]} and {old} both move to {new}")
        news[new.casefold()] = old
    both = sorted(old for old in out if old.casefold() in news)
    if both:
        raise ValueError(f"{both[0]} is both moved and a move's target; move it in a second run")
    return out


def _same_file(a: bytes, b: bytes, moves: dict) -> bool:
    """`a` and `b` are one file: equal bytes, or equal text once every ref to a moved path
    reads in one spelling (the repoint rewrites refs inside the new files)."""
    if a == b:
        return True
    try:
        return canon_refs(a.decode("utf-8"), moves) == canon_refs(b.decode("utf-8"), moves)
    except UnicodeDecodeError:
        return False


def _links_the_move_breaks(data: bytes, old: str, new: str, moves: dict, exists) -> list:
    """The file's own markdown links that reach a file from `old`'s directory but would not
    reach it, or where this batch moves it, from `new`'s: [(target as written, the target it
    needs there)]. A link that reaches nothing now, or leaves the world, is not the move's
    doing. arc-agi-3's children lost "../arc-agi-3.md" this way, one level deeper."""
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return []
    old_dir, new_dir = posixpath.dirname(old), posixpath.dirname(new)
    out = []
    for target in sorted(set(_MD_LINK.findall(text))):
        was = posixpath.normpath(posixpath.join(old_dir, target))
        if was == ".." or was.startswith(("/", "../")) or not exists(was):
            continue
        goal = moves.get(was, was)
        if posixpath.normpath(posixpath.join(new_dir, target)) != goal:
            out.append((target, posixpath.relpath(goal, new_dir or ".")))
    return out


def plan(moves: dict, *, store, world_root: Path, retired=None) -> list:
    """One item per file: action copy | done | moved | refuse, with the bytes to land
    (the new path's own when it already holds the file). `retired` is the record's newest
    row per path: an old path the store no longer holds, whose newest row is a delete
    naming this new path as the successor, was moved by an earlier run (moved), and a copy
    of it this box still holds is the sync's to remove. Under any other delete row that
    copy is stale, and moving it would bring the deleted bytes back (refuse). A copy or
    done item whose NEW path's newest row is a delete carries that row's id as `lifts`."""
    retired = retired or {}
    items = []

    def exists(rel):
        return store.read(rel) is not None or _local(world_root, rel) is not None

    for old, new in moves.items():
        it = {"old": old, "new": new}
        got = store.read(old)
        mine = _local(world_root, old)
        row = retired.get(old) or {}
        if got is None and (mine is None or row.get("op") == "delete"):
            if row.get("op") == "delete" and row.get("successor") == new:
                if store.read(new) is not None:
                    it.update(action="moved", why=f"an earlier run retired it to this path "
                                                  f"(row {row.get('id')})")
                else:
                    it.update(action="refuse", why="an earlier run retired it to this path, which "
                                                   "the store no longer holds")
            elif mine is not None:  # the record deleted it; this box's sync has not caught up
                it.update(action="refuse", why=f"the deletion record deleted it (row {row.get('id')}), "
                                               f"so this box's copy is stale: the sync removes it, "
                                               f"and a move would bring the deleted bytes back")
            else:
                it.update(action="refuse", why="neither the store nor this box holds it")
        elif got is not None and mine is not None and _md5(mine) != _md5(got[0]):
            it.update(action="refuse", why="this box's copy differs from the store copy: sync first")
        else:
            data = got[0] if got is not None else mine
            there, there_store = _local(world_root, new), store.read(new)
            there_store = there_store[0] if there_store is not None else None
            broken = _links_the_move_breaks(data, old, new, moves, exists)
            if there is not None and not _same_file(there, data, moves):
                it.update(action="refuse", why="a different file already sits at the new path")
            elif there_store is not None and not _same_file(there_store, data, moves):
                it.update(action="refuse", why="the store already holds different bytes at the new path")
            elif broken:
                it.update(action="refuse", why="its own links would not reach their files from the new "
                          "path; edit each to the form it needs there, or move its file in this batch: "
                          + "; ".join(f"{t} -> {fix}" for t, fix in broken[:5])
                          + (f"; and {len(broken) - 5} more" if len(broken) > 5 else ""))
            else:
                now = there if there is not None else there_store if there_store is not None else data
                it.update(action="done" if there is not None and there_store is not None else "copy",
                          data=now, md5=_md5(now), bytes=len(now), old_in_store=got is not None)
                gone = retired.get(new) or {}
                if gone.get("op") == "delete":
                    it["lifts"] = gone.get("id")
        items.append(it)
    return items


def write_new(world_root: Path, rel: str, data: bytes) -> None:
    """Atomic write. The temp name ends in .tmp, which the sync never pushes."""
    dest = long_path(world_root / rel)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".move.tmp")
    tmp.write_bytes(data)
    os.replace(tmp, dest)
    if dest.read_bytes() != data:
        raise OSError(f"{rel}: read back different bytes after the write")


def run(items, *, store, world_root: Path, land, repoint, retire, restore, local_store: bool,
        log=print) -> int:
    """Steps 1-4 for a plan with no refusals. `restore(item, apply=, log=)` lifts the record's
    delete of the item's new path and returns world_delete.restore's exit code."""
    live = [it for it in items if it["action"] != "moved"]
    lifts = [it for it in live if it.get("lifts")]
    for apply in (False, True):  # every lift checked before any row is written
        for it in lifts:
            said = []
            try:
                rc = restore(it, apply=apply, log=log if apply else said.append)
            except Exception as e:  # noqa: BLE001 -- a store read, or the row's read-back
                rc = None
                said.append(f"{type(e).__name__}: {e}")
            if rc == 0:
                continue
            for line in said:
                log(line)
            if not apply:
                log(f"REFUSED: the record's delete of {it['new']} cannot be lifted (above); "
                    f"nothing was written.")
                return EXIT_REFUSED
            log(f"STOPPED: the restore row for {it['new']} did not land (above); nothing was "
                f"copied or deleted. Re-run once the store answers: a row already written lifts "
                f"its delete, so it is not written twice.")
            return EXIT_LAND
    for it in live:
        if it["action"] == "copy":
            write_new(world_root, it["new"], it["data"])
            log(f"COPIED {it['old']} -> {it['new']}")
    if not local_store:
        lands = [(it["new"], it["data"]) for it in live]
        for it in live:  # an old file only this box holds lands too, so step 4 retires it
            mine = None if it["old_in_store"] else _local(world_root, it["old"])
            if mine is not None:
                lands.append((it["old"], mine))
        bad = []
        for rel, data in lands:
            # the plain path: the store key derives from it, and a long-path prefix breaks that
            verdict = land(world_root / rel, data)
            ok = verdict.startswith(("in the store", "local backend"))
            log(f"{'LANDED' if ok else 'NOT LANDED'} {rel}: {verdict}")
            if not ok:
                bad.append(rel)
        if bad:
            log(f"STOPPED: {len(bad)} file(s) did not land; nothing was deleted, and the "
                f"old paths still hold every byte. Re-run once the store answers.")
            return EXIT_LAND
    rc, out = repoint([{"old": "world/" + it["old"], "new": "world/" + it["new"]} for it in items])
    log(f"REPOINTED inbound refs (tree-inbound-ref-fix rc={rc}): {out}")
    if rc != 0:
        log("OLD PATHS KEPT: the repoint failed, so live refs may still name the old paths. The "
            "new files are in place; run this same command again with --apply to finish.")
        return EXIT_OLD_KEPT
    if local_store:
        for it in live:
            long_path(world_root / it["old"]).unlink(missing_ok=True)
        log(f"MOVED {len(live)} file(s) on a box whose disk is the store (nothing to record)")
        return EXIT_OK
    if not live:
        return EXIT_OK
    rc = retire([{"path": it["old"], "successor": it["new"]} for it in items])
    if rc != 0:
        log(f"OLD PATHS KEPT: world-delete exited {rc} (its output above says why). The new "
            f"files are in place and in the store; run this same command again with --apply "
            f"once that is resolved, and it resumes at this step.")
        return EXIT_OLD_KEPT
    return EXIT_OK


def _timed_out(name, timeout, e) -> str:
    """What a child said before its time ran out, then why its outcome is unknown: killed at
    the timeout it may have done part of its work, and on Windows a bash child's py.exe
    grandchild keeps the pipe open, so the call returns only once that one ends
    (guard-4375). TimeoutExpired carries bytes even under text=True."""
    said = "".join(b.decode("utf-8", "replace") if isinstance(b, bytes) else b
                   for b in (e.stdout, e.stderr) if b).strip()
    return (said + "\n" if said else "") + (
        f"{name} gave no exit status in {timeout} s, so what it did is unknown: it may still "
        f"be running, or have done some or all of its work. Let it end, then run this command "
        f"again.")


def _script(name, *args, stdin=None, timeout=1800):
    from _runtime_bash import bash_cmd
    from _paths import PROJECT_ROOT
    try:
        r = subprocess.run(bash_cmd("core/scripts/" + name, *args), input=stdin, text=True,
                           encoding="utf-8", errors="replace", capture_output=True,
                           timeout=timeout, cwd=str(PROJECT_ROOT))
    except subprocess.TimeoutExpired as e:
        return -1, _timed_out(name, timeout, e)
    except (ValueError, OSError) as e:  # bash_cmd refuses an argument Windows would corrupt
        return -1, f"{name} did not start: {type(e).__name__}: {e}"
    return r.returncode, (r.stdout + r.stderr).strip()


def _repoint(pairs, timeout=600):
    """(rc, what to show). The fixer also exits 0 when it could not rewrite a ref, and lists
    it in its JSON report's fix_errors (guard-775), so an exit 0 is read through that
    report; an exit 0 without one is not a clean repoint (guard-1091)."""
    try:
        r = subprocess.run([sys.executable, str(SCRIPTS / "tree-inbound-ref-fix.py"), "--apply"],
                           input=json.dumps(pairs), text=True, encoding="utf-8", errors="replace",
                           capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired as e:
        return -1, _timed_out("tree-inbound-ref-fix.py", timeout, e)
    except (ValueError, OSError) as e:
        return -1, f"tree-inbound-ref-fix.py did not start: {type(e).__name__}: {e}"
    out = (r.stdout + r.stderr).strip()[-600:]
    if r.returncode == 0:
        try:
            errors = json.loads(r.stdout[r.stdout.find("{"):]).get("fix_errors") or []
        except (ValueError, AttributeError):
            return 1, "the fixer exited 0 without its JSON report: " + out
        if errors:
            return 1, f"{len(errors)} ref(s) the fixer could not rewrite: " + json.dumps(errors)[:500]
    return r.returncode, out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--from-file", help='JSONL, one {"old": ..., "new": ...} per line (else stdin JSON)')
    ap.add_argument("--reason", required=True, help="why these files move (lands in every record row)")
    ap.add_argument("--goal", default=None, help="the goal this move serves")
    ap.add_argument("--allow-cited", default=None, metavar="JUSTIFICATION",
                    help="passed to world-delete: retire an old path that non-tree text still cites")
    ap.add_argument("--apply", action="store_true", help="act; without it this is a dry run")
    args = ap.parse_args(argv)

    from storage_backend import _bootstrap_env_defaults, get_backend
    _bootstrap_env_defaults()
    from _paths import WORLD_DIR
    from world_delete import LiveStore, normalize
    import _deletion_record

    world_root = Path(WORLD_DIR)
    try:
        pairs = [(normalize(o, world_root), normalize(n, world_root))
                 for o, n in read_pairs("" if args.from_file else sys.stdin.read(), args.from_file)]
    except ValueError as e:
        print(f"REFUSED: {e}", file=sys.stderr)
        return EXIT_REFUSED
    be = get_backend()
    local_store = not hasattr(be, "s3")
    if local_store:
        class _Disk:
            def read(self, rel):
                b = _local(world_root, rel)
                return None if b is None else (b, None)
        store, names, retired = _Disk(), (lambda d: []), {}
    else:
        store = LiveStore(be, world_root)
        print(store.describe())
        names = (lambda d: [rel for rel, _etag, _size in be.list_objects(world_root / d)])
        retired = _deletion_record.newest(store.read_record())
    try:
        moves = expand(pairs, world_root=world_root, store_names=names)
    except ValueError as e:
        print(f"REFUSED: {e}", file=sys.stderr)
        return EXIT_REFUSED
    items = plan(moves, store=store, world_root=world_root, retired=retired)
    for it in items:
        tail = f"md5={it['md5']} bytes={it['bytes']}" if "md5" in it else it["why"]
        if it.get("lifts"):
            tail += f"  (the record deleted the new path as {it['lifts']}: a restore row goes first)"
        print(f"{it['action'].upper():6} {it['old']} -> {it['new']}  {tail}")
    refused = [it for it in items if it["action"] == "refuse"]
    print(f"PLAN files={len(items)} copy={sum(it['action'] == 'copy' for it in items)} "
          f"refuse={len(refused)}{'' if args.apply else '  (dry run: nothing written)'}")
    if refused:
        return EXIT_REFUSED
    if not args.apply:
        print("(world-delete's own checks -- citations, the index, the fleet gate -- run only at "
              "--apply, after the new files land; a refusal there keeps the old paths, exit 7)")
        return EXIT_OK

    def retire(rows):
        fd, path = tempfile.mkstemp(prefix="world-move-", suffix=".jsonl")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.writelines(json.dumps(r) + "\n" for r in rows)
            extra = ["--goal", args.goal] if args.goal else []
            extra += ["--allow-cited", args.allow_cited] if args.allow_cited else []
            rc, out = _script("world-delete.sh", "--from-file", path, "--reason", args.reason,
                              *extra, "--apply")
            print(out)
            return rc
        finally:
            os.unlink(path)

    from _fileops import locked_append_jsonl_many
    from world_delete import RECORD, restore as lift
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    by = f"{os.environ.get('MIND_AGENT', '?')}@{socket.gethostname()}"

    def restore(it, *, apply, log):  # the wiring world-delete --restore uses (run_restore)
        return lift(it["new"], store=store, world_root=world_root, stamp=stamp,
                    append_rows=lambda rows: locked_append_jsonl_many(world_root / RECORD, rows),
                    reason=f"world-move {it['old']} -> {it['new']}: {args.reason}", goal=args.goal,
                    by=by, sid=os.environ.get("MIND_SID"), apply=apply, log=log)

    from _store_land import land
    return run(items, store=store, world_root=world_root, land=land, repoint=_repoint,
               retire=retire, restore=restore, local_store=local_store)


if __name__ == "__main__":
    sys.exit(main())
