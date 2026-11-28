"""world-move (tree-conservation plan, Phase 3 item 5): a move that leaves no old path
in the store. Copy, land, repoint, then retire through world-delete, in that order, so a
failure at any step leaves every byte at the old path or at both. The store, the land
route, the repoint and world-delete are stand-ins; world-delete's own behaviour is
pinned in test_world_delete.py.
"""
import json
import os
import subprocess
import sys
import types
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import world_move as wm  # noqa: E402
from _bash_helpers import BASH  # noqa: E402  (bare "bash" can hit the WSL launcher outside pytest)

WRAPPER = SCRIPTS / "world-move.sh"

OLD, NEW = "knowledge/tree/a/node.md", "knowledge/tree/b/node.md"
KID_OLD, KID_NEW = "knowledge/tree/a/node/kid.md", "knowledge/tree/b/node/kid.md"
BODY = b"# node\nreal content\n"


class Store:
    def __init__(self, files=None):
        self.files = dict(files or {})

    def read(self, rel):
        b = self.files.get(rel)
        return None if b is None else (b, "v1")


class Steps:
    """Records every step in the order it ran; each stand-in can be told to fail."""

    def __init__(self, store, land_ok=True, retire_rc=0, repoint_rc=0):
        self.log, self.store, self.land_ok = [], store, land_ok
        self.retire_rc, self.repoint_rc = retire_rc, repoint_rc
        self.retired, self.landed = None, []

    def land(self, path, data):
        self.log.append(("land", Path(path).name))
        self.landed.append(path)
        if not self.land_ok:
            return "NOT in the store yet (differs after the push)"
        return "in the store (read back, md5 match)"

    def repoint(self, pairs):
        self.log.append(("repoint", len(pairs)))
        return self.repoint_rc, "REPOINTED"

    def retire(self, rows):
        self.log.append(("retire", len(rows)))
        self.retired = rows
        return self.retire_rc

    def restore(self, it, *, apply, log):
        self.log.append(("restore", it["new"], apply))
        return 0


@pytest.fixture()
def world(tmp_path):
    w = tmp_path / "world"
    (w / "knowledge" / "tree" / "a").mkdir(parents=True)
    (w / "knowledge" / "tree" / "b").mkdir(parents=True)
    return w


def _names(store):
    return lambda d: sorted(r[len(d) + 1:] for r in store.files if r.startswith(d + "/"))


def _go(world, store, steps, pairs=((OLD, NEW),), local_store=False):
    moves = wm.expand(list(pairs), world_root=world, store_names=_names(store))
    items = wm.plan(moves, store=store, world_root=world)
    assert not [it for it in items if it["action"] == "refuse"], items
    return items, wm.run(items, store=store, world_root=world, land=steps.land,
                         repoint=steps.repoint, retire=steps.retire, restore=steps.restore,
                         local_store=local_store, log=lambda *_: None)


def test_copy_land_repoint_then_retire_in_that_order(world):
    (world / OLD).write_bytes(BODY)
    store = Store({OLD: BODY})
    steps = Steps(store)
    _items, rc = _go(world, store, steps)
    assert rc == wm.EXIT_OK
    assert (world / NEW).read_bytes() == BODY
    assert [s[0] for s in steps.log] == ["land", "repoint", "retire"]
    assert steps.retired == [{"path": OLD, "successor": NEW}]
    assert (world / OLD).exists()          # world-delete removes it, not this command


def test_an_interior_node_moves_its_whole_directory(world):
    (world / OLD).write_bytes(BODY)
    child_dir = world / "knowledge/tree/a/node"
    child_dir.mkdir()
    (child_dir / "kid.md").write_bytes(b"kid\n")                  # local and in the store
    (child_dir / "half.md.move.tmp").write_bytes(b"stray\n")      # a temp: never moved
    store = Store({OLD: BODY, KID_OLD: b"kid\n",
                   "knowledge/tree/a/node/.archive/kid-old.md": b"old kid\n"})  # store only
    steps = Steps(store)
    _items, rc = _go(world, store, steps)
    assert rc == wm.EXIT_OK
    assert (world / KID_NEW).read_bytes() == b"kid\n"
    assert (world / "knowledge/tree/b/node/.archive/kid-old.md").read_bytes() == b"old kid\n"
    assert not (world / "knowledge/tree/b/node/half.md.move.tmp").exists()
    assert {r["path"] for r in steps.retired} == {
        OLD, KID_OLD, "knowledge/tree/a/node/.archive/kid-old.md"}


def test_a_nodes_archives_beside_it_move_with_it(world):
    # decision-rule-retire keeps a node's retired rules at <dir>/.archive/<stem>.retired-rules.md
    new = "knowledge/tree/b/renamed.md"
    arch = world / "knowledge/tree/a/.archive"
    arch.mkdir()
    (world / OLD).write_bytes(BODY)
    (arch / "node.retired-rules.md").write_bytes(b"- IF x THEN y\n")   # local and in the store
    (arch / "other.full.md").write_bytes(b"another node's\n")          # not this node's
    (arch / "node.v2.full.md").write_bytes(b"node.v2's\n")             # node.v2.md's own
    (world / "knowledge/tree/a/node.v2.md").write_bytes(b"# v2\n")
    store = Store({OLD: BODY, "knowledge/tree/a/.archive/node.retired-rules.md": b"- IF x THEN y\n",
                   "knowledge/tree/a/.archive/node.twin-2026-07-16-ab12.md": b"twin\n"})  # store only
    assert wm.expand([(OLD, new)], world_root=world, store_names=_names(store)) == {
        OLD: new,
        "knowledge/tree/a/.archive/node.retired-rules.md": "knowledge/tree/b/.archive/renamed.retired-rules.md",
        "knowledge/tree/a/.archive/node.twin-2026-07-16-ab12.md":
            "knowledge/tree/b/.archive/renamed.twin-2026-07-16-ab12.md"}


def test_nothing_is_retired_when_a_new_file_does_not_land(world):
    (world / OLD).write_bytes(BODY)
    store = Store({OLD: BODY})
    steps = Steps(store, land_ok=False)
    _items, rc = _go(world, store, steps)
    assert rc == wm.EXIT_LAND
    assert "retire" not in [s[0] for s in steps.log]
    assert "repoint" not in [s[0] for s in steps.log]
    assert (world / OLD).read_bytes() == BODY


def test_land_gets_the_plain_path_a_store_key_derives_from(world):
    # long_path prefixes a path this long on Windows, and no store key derives from that
    new = "knowledge/tree/b/" + "x" * 200 + ".md"
    (world / OLD).write_bytes(BODY)
    store = Store({OLD: BODY})
    steps = Steps(store)
    _items, rc = _go(world, store, steps, pairs=((OLD, new),))
    assert rc == wm.EXIT_OK and steps.landed == [world / new]


def test_world_delete_refusing_keeps_the_old_paths_and_says_rerun(world):
    (world / OLD).write_bytes(BODY)
    store = Store({OLD: BODY})
    steps = Steps(store, retire_rc=6)
    _items, rc = _go(world, store, steps)
    assert rc == wm.EXIT_OLD_KEPT
    assert (world / OLD).read_bytes() == BODY and (world / NEW).read_bytes() == BODY


def test_a_failed_repoint_keeps_the_old_paths(world):
    (world / OLD).write_bytes(BODY)
    store = Store({OLD: BODY})
    steps = Steps(store, repoint_rc=1)
    _items, rc = _go(world, store, steps)
    assert rc == wm.EXIT_OLD_KEPT and "retire" not in [s[0] for s in steps.log]
    assert (world / OLD).read_bytes() == BODY and (world / NEW).read_bytes() == BODY


def test_every_pair_goes_to_world_delete_so_each_moved_ref_compares(world):
    # its containment check reads a ref as moved only for a pair it was given
    (world / OLD).write_bytes(BODY)
    (world / "knowledge/tree/a/node").mkdir()
    (world / KID_OLD).write_bytes(b"kid\n")  # never reached the store
    store = Store({OLD: BODY})
    steps = Steps(store)
    _items, rc = _go(world, store, steps)
    assert rc == wm.EXIT_OK and world / KID_OLD in steps.landed   # landed, then retired (F8c)
    assert steps.retired == [{"path": OLD, "successor": NEW}, {"path": KID_OLD, "successor": KID_NEW}]


def test_a_rerun_resumes(world):
    (world / OLD).write_bytes(BODY)
    (world / NEW).write_bytes(BODY)
    store = Store({OLD: BODY, NEW: BODY})
    steps = Steps(store)
    items, rc = _go(world, store, steps)
    assert [it["action"] for it in items] == ["done"] and rc == wm.EXIT_OK
    assert steps.retired == [{"path": OLD, "successor": NEW}]


def test_a_rerun_after_the_repoint_counts_the_repointed_copy_as_done(world):
    # the fixer rewrote the ref inside the new copy, so its bytes differ from the old node's
    body = b"# node\n\nSee `a/node/kid.md` for the details.\n"
    repointed = body.replace(b"`a/node/kid.md`", b"`b/node/kid.md`")
    for rel, data in ((OLD, body), (KID_OLD, b"kid\n"), (NEW, repointed), (KID_NEW, b"kid\n")):
        (world / rel).parent.mkdir(parents=True, exist_ok=True)
        (world / rel).write_bytes(data)
    store = Store({OLD: body, KID_OLD: b"kid\n", NEW: repointed, KID_NEW: b"kid\n"})
    steps = Steps(store)
    items, rc = _go(world, store, steps)
    node = {it["old"]: it for it in items}[OLD]
    assert node["action"] == "done" and node["data"] == repointed  # never the old bytes again
    assert rc == wm.EXIT_OK and (world / NEW).read_bytes() == repointed
    [it] = wm.plan({OLD: NEW}, store=store, world_root=world)       # control: the kid not moved
    assert it["action"] == "refuse" and "different file" in it["why"]


def test_a_rerun_after_a_partial_retire_counts_the_retired_paths_as_moved(world):
    (world / NEW).write_bytes(BODY)
    store = Store({NEW: BODY})
    row = {"id": "del-1", "op": "delete", "path": OLD, "successor": NEW}
    [it] = wm.plan({OLD: NEW}, store=store, world_root=world, retired={OLD: row})
    assert it["action"] == "moved"
    steps = Steps(store)
    assert wm.run([it], store=store, world_root=world, land=steps.land, repoint=steps.repoint,
                  retire=steps.retire, restore=steps.restore, local_store=False,
                  log=lambda *_: None) == wm.EXIT_OK
    assert [s[0] for s in steps.log] == ["repoint"]  # nothing copied, landed or retired again
    # controls: a row naming another successor, and a successor the store no longer holds
    [it] = wm.plan({OLD: NEW}, store=store, world_root=world,
                   retired={OLD: dict(row, successor="knowledge/tree/c/node.md")})
    assert it["action"] == "refuse" and "neither" in it["why"]
    [it] = wm.plan({OLD: NEW}, store=Store(), world_root=world, retired={OLD: row})
    assert it["action"] == "refuse" and "no longer holds" in it["why"]


@pytest.mark.parametrize("new", ["knowledge/tree/a/.archive/node.md",
                                 "knowledge/tree/a/.archive/node.v1.md"])
def test_a_same_directory_archive_move_resumes_after_exit_7(world, new):
    # : the copy run 1 landed under <dir>/.archive/ has a name that starts "node.",
    # so the re-run read it as one of the node's own archives, queued it to .archive/.archive/
    # and refused the batch ("both moved and a move's target"). It is the move's own new path.
    (world / OLD).write_bytes(BODY)
    store = Store({OLD: BODY})
    first = Steps(store, retire_rc=6)
    _items, rc = _go(world, store, first, pairs=((OLD, new),))
    assert rc == wm.EXIT_OLD_KEPT and first.landed == [world / new]      # stopped after the landing
    store.files[new] = BODY                  # the land stand-in writes no store; the real route does
    second = Steps(store)
    items, rc = _go(world, store, second, pairs=((OLD, new),))
    assert [it["action"] for it in items] == ["done"] and rc == wm.EXIT_OK
    assert second.retired == [{"path": OLD, "successor": new}]             # resumed at step 4
    assert (world / new).read_bytes() == BODY
    assert not (world / "knowledge/tree/a/.archive/.archive").exists()


def test_a_same_directory_move_still_takes_a_genuine_archive_of_the_node(world):
    # control for the test above (): only a move's own new path is spared, so the
    # node's real archive moves with it, beside the copy run 1 landed
    new = "knowledge/tree/a/.archive/node.md"
    arch = world / "knowledge/tree/a/.archive"
    arch.mkdir()
    (world / OLD).write_bytes(BODY)
    (arch / "node.md").write_bytes(BODY)                    # landed by run 1: the pair's new path
    (arch / "node.v1.md").write_bytes(b"retired once\n")    # the node's own archive: no pair's path
    store = Store({OLD: BODY, new: BODY, "knowledge/tree/a/.archive/node.v1.md": b"retired once\n"})
    assert wm.expand([(OLD, new)], world_root=world, store_names=_names(store)) == {
        OLD: new,
        "knowledge/tree/a/.archive/node.v1.md": "knowledge/tree/a/.archive/.archive/node.v1.md"}


def test_a_resumed_same_directory_batch_spares_every_moves_new_path(world):
    # : node.md and node.v2.md both move into their directory's .archive, and the
    # batch is resumed after world-delete retired node.v2.md alone. node.md's archive pass
    # meets node.v2.md's landed copy: its name starts "node." and no longer has a longer
    # sibling beside it, yet it is the new path of another move in the batch
    a, b = OLD, "knowledge/tree/a/node.v2.md"
    na, nb = "knowledge/tree/a/.archive/node.md", "knowledge/tree/a/.archive/node.v2.md"
    (world / a).write_bytes(BODY)                  # node.v2.md is retired: on neither disk nor store
    for rel in (na, nb):
        (world / rel).parent.mkdir(parents=True, exist_ok=True)
        (world / rel).write_bytes(BODY)            # both landed by run 1
    store = Store({a: BODY, na: BODY, nb: BODY})
    got = wm.expand([(a, na), (b, nb)], world_root=world, store_names=_names(store))
    assert got == {a: na, b: nb}


@pytest.mark.parametrize("local_old, store_old, local_new, store_new, why", [
    (BODY, b"other\n", None, None, "sync first"),
    (None, None, None, None, "neither the store nor this box holds it"),
    (BODY, BODY, b"other\n", None, "a different file already sits at the new path"),
    (BODY, BODY, None, b"other\n", "the store already holds different bytes at the new path"),
])
def test_refusals(world, local_old, store_old, local_new, store_new, why):
    if local_old is not None:
        (world / OLD).write_bytes(local_old)
    if local_new is not None:
        (world / NEW).write_bytes(local_new)
    store = Store({k: v for k, v in ((OLD, store_old), (NEW, store_new)) if v is not None})
    items = wm.plan(wm.expand([(OLD, NEW)], world_root=world, store_names=lambda d: []),
                    store=store, world_root=world)
    assert items[0]["action"] == "refuse" and why in items[0]["why"]


def test_a_file_whose_own_links_would_not_reach_their_files_refuses_and_names_the_form(world, tmp_path):
    # reviewer C F2: the copy keeps its bytes, so each link re-resolves from the new directory
    # (arc-agi-3's child kept "../arc-agi-3.md" one level deeper, and it dangled)
    deep, sib = "knowledge/tree/b/deeper/node.md", "knowledge/tree/a/sib.md"
    body = (b"# node\nsee [sib](sib.md), [kid](node/kid.md), [gone](nowhere.md) and "
            b"[out](../../../../outside.md)\n")
    (tmp_path / "outside.md").write_bytes(b"not the world's\n")
    (world / OLD).write_bytes(body)
    store = Store({OLD: body, sib: b"# sib\n", KID_OLD: b"kid\n"})

    def node_item(pairs):
        moves = wm.expand(pairs, world_root=world, store_names=_names(store))
        return [it for it in wm.plan(moves, store=store, world_root=world) if it["old"] == OLD][0]

    it = node_item([(OLD, deep)])                 # node/kid.md moves along; nowhere.md and the
    assert it["action"] == "refuse"               # link out of the world are not the move's doing
    assert it["why"].endswith("batch: sib.md -> ../../a/sib.md")
    assert node_item([(OLD, deep), (sib, "knowledge/tree/b/deeper/sib.md")])["action"] == "copy"
    body = body.replace(b"(sib.md)", b"(../../a/sib.md)")       # take the step the refusal names
    (world / OLD).write_bytes(body)
    store.files[OLD] = body
    assert node_item([(OLD, deep)])["action"] == "copy"


@pytest.mark.parametrize("helper", ["_script", "_repoint"])
@pytest.mark.parametrize("raised, said", [
    (subprocess.TimeoutExpired(["child"], 5, output=b"ARCHIVED knowledge/tree/a/node.md\n"),
     "gave no exit status"),
    (OSError("no such file"), "did not start: OSError"),
    (ValueError("an argument Windows would corrupt"), "did not start: ValueError"),
])
def test_a_child_that_does_not_finish_is_a_failure_that_says_why(monkeypatch, tmp_path, helper,
                                                                 raised, said):
    # reviewer C F8a: a traceback (exit 1) after the new files landed, where exit 7 is documented
    monkeypatch.setitem(sys.modules, "_runtime_bash",   # never launched: run() is replaced below
                        types.SimpleNamespace(bash_cmd=lambda *a: ["<bash>", *a]))
    monkeypatch.setitem(sys.modules, "_paths", types.SimpleNamespace(PROJECT_ROOT=str(tmp_path)))

    def run(*a, **k):
        raise raised

    monkeypatch.setattr(wm.subprocess, "run", run)
    rc, out = wm._script("world-delete.sh", "--apply") if helper == "_script" else wm._repoint([])
    assert rc != 0 and said in out
    if isinstance(raised, subprocess.TimeoutExpired):     # what it said before its time ran out
        assert out.startswith("ARCHIVED knowledge/tree/a/node.md\n")


@pytest.mark.parametrize("rc, report, ok, said", [
    (0, {"moves": 1, "inbound_refs_found": 1, "applied": True, "refs": [], "fixed": 1,
         "fix_errors": []}, True, '"fixed": 1'),
    (0, {"moves": 1, "inbound_refs_found": 0, "applied": False, "refs": []}, True, '"applied": false'),
    (0, {"moves": 1, "inbound_refs_found": 2, "applied": True, "refs": [], "fixed": 1,
         "fix_errors": [{"node": "n", "error": "write failed: denied"}]}, False, "write failed: denied"),
    (0, "Traceback (most recent call last):", False, "without its JSON report"),
    (1, {"error": "invalid JSON: x"}, False, "invalid JSON: x"),
])
def test_the_repoint_fails_on_a_ref_the_fixer_could_not_rewrite(monkeypatch, rc, report, ok, said):
    # reviewer C F8b: the fixer exits 0 and lists a ref it could not rewrite in fix_errors
    # (guard-775); an exit 0 with no report proves nothing (guard-1091)
    out = report if isinstance(report, str) else json.dumps(report, indent=2)
    monkeypatch.setattr(wm.subprocess, "run",
                        lambda *a, **k: subprocess.CompletedProcess(a, rc, out, ""))
    got, shown = wm._repoint([{"old": "world/" + OLD, "new": "world/" + NEW}])
    assert (got == 0) is ok and said in shown


def test_a_stale_copy_of_a_path_the_record_deleted_is_not_moved(world):
    # the record deleted it (on another box) and this box's sync has not removed its copy
    # yet: a move would land the deleted bytes again under the new path, with no row
    (world / OLD).write_bytes(BODY)
    row = {"id": "del-1", "op": "delete", "path": OLD, "successor": "knowledge/tree/c/node.md"}
    [it] = wm.plan({OLD: NEW}, store=Store(), world_root=world, retired={OLD: row})
    assert it["action"] == "refuse" and "del-1" in it["why"] and "stale" in it["why"]
    [it] = wm.plan({OLD: NEW}, store=Store({NEW: BODY}), world_root=world,
                   retired={OLD: dict(row, successor=NEW)})
    assert it["action"] == "moved"      # retired to this very path: the copy is the sync's
    [it] = wm.plan({OLD: NEW}, store=Store(), world_root=world,
                   retired={OLD: dict(row, op="restore")})
    assert it["action"] == "copy"       # a restore lifted the delete: a file only this box holds


def test_a_new_path_the_record_deleted_is_lifted_before_any_byte_is_written(world):
    # a stub retired before content moves onto its path: with no newer row the sync withholds
    # bytes equal to the deleted ones, and the Read redirect and the census call the file deleted
    (world / OLD).write_bytes(BODY)
    store = Store({OLD: BODY})
    row = {"id": "del-9", "op": "delete", "path": NEW}
    for retired in ({NEW: dict(row, op="restore")}, {OLD: dict(row, op="restore", path=OLD)}):
        [it] = wm.plan({OLD: NEW}, store=store, world_root=world, retired=retired)
        assert it["action"] == "copy" and "lifts" not in it    # controls: nothing to lift
    [it] = wm.plan({OLD: NEW}, store=store, world_root=world, retired={NEW: row})
    assert it["action"] == "copy" and it["lifts"] == "del-9"
    steps, seen = Steps(store), []

    def restore(item, *, apply, log):
        seen.append((item["new"], apply, (world / NEW).exists()))
        return steps.restore(item, apply=apply, log=log)

    assert wm.run([it], store=store, world_root=world, land=steps.land, repoint=steps.repoint,
                  retire=steps.retire, restore=restore, local_store=False,
                  log=lambda *_: None) == wm.EXIT_OK
    assert seen == [(NEW, False, False), (NEW, True, False)]   # checked, written, then the copy
    assert [s[0] for s in steps.log] == ["restore", "restore", "land", "repoint", "retire"]
    store.files[NEW] = BODY                     # re-created with no row: lifted all the same
    [it] = wm.plan({OLD: NEW}, store=store, world_root=world, retired={NEW: row})
    assert it["action"] == "done" and it["lifts"] == "del-9"


@pytest.mark.parametrize("fails_at, outcome, rc, said", [
    (False, 2, wm.EXIT_REFUSED, "nothing was written"),            # e.g. the clock is not after it
    (False, OSError("store unreachable"), wm.EXIT_REFUSED, "nothing was written"),
    (True, 4, wm.EXIT_LAND, "nothing was copied or deleted"),       # the row did not read back
    (True, OSError("store unreachable"), wm.EXIT_LAND, "nothing was copied or deleted"),
])
def test_a_lift_that_fails_stops_the_move_before_any_byte_is_copied(world, fails_at, outcome, rc,
                                                                    said):
    old2, new2 = "knowledge/tree/a/two.md", "knowledge/tree/b/two.md"
    for rel in (OLD, old2):
        (world / rel).write_bytes(BODY)
    store = Store({OLD: BODY, old2: BODY})
    retired = {NEW: {"id": "del-1", "op": "delete", "path": NEW},
               new2: {"id": "del-2", "op": "delete", "path": new2}}
    items = wm.plan({OLD: NEW, old2: new2}, store=store, world_root=world, retired=retired)
    calls, shown = [], []

    def restore(item, *, apply, log):
        calls.append((item["new"], apply))
        if item["new"] == new2 and apply == fails_at:
            if isinstance(outcome, Exception):
                raise outcome
            log("REFUSED: the reason world_delete.restore gives")
            return outcome
        return 0

    steps = Steps(store)
    assert wm.run(items, store=store, world_root=world, land=steps.land, repoint=steps.repoint,
                  retire=steps.retire, restore=restore, local_store=False, log=shown.append) == rc
    assert calls == [(NEW, False), (new2, False)] + ([(NEW, True), (new2, True)] if fails_at else [])
    assert steps.log == [] and not (world / NEW).exists() and not (world / new2).exists()
    assert said in shown[-1] and new2 in shown[-1]
    assert any("the reason world_delete.restore gives" in s or "OSError: store unreachable" in s
               for s in shown)


def test_after_a_move_onto_a_deleted_path_the_record_no_longer_calls_it_deleted(world, tmp_path):
    # the probe that found the defect: a live file whose newest row is a delete is told
    # DELETED ON PURPOSE on every Read. world_delete.restore and the redirect are the real ones;
    # the row goes to the store copy and to this box's copy, as an own-cloud write does
    import _deletion_record
    import world_delete
    record = world / world_delete.RECORD
    assert tmp_path.resolve() in record.resolve().parents        # guard-7706
    row = {"id": "del-9", "ts": "2026-01-01T00:00:00", "op": "delete", "path": NEW, "md5": "0" * 32,
           "reason": "a stub", "by": "t@box", "archive": {"locator": "s3://b/k", "md5": "0" * 32}}

    class RecordStore(Store):
        def read_record(self):
            return world_delete._rows_of(self.files[world_delete.RECORD])

    def move(lifted):
        (world / OLD).write_bytes(BODY)
        (world / NEW).unlink(missing_ok=True)
        store = RecordStore({OLD: BODY, world_delete.RECORD: (json.dumps(row) + "\n").encode()})
        record.write_bytes(store.files[world_delete.RECORD])

        def append_rows(rows):
            store.files[world_delete.RECORD] += "".join(json.dumps(r) + "\n" for r in rows).encode()
            record.write_bytes(store.files[world_delete.RECORD])

        def restore(it, *, apply, log):
            return world_delete.restore(it["new"], store=store, world_root=world, stamp="20260101T000001Z",
                                        append_rows=append_rows, reason="t", goal=None, by="t@box",
                                        sid=None, apply=apply, log=log)

        retired = _deletion_record.newest(store.read_record()) if lifted else {}
        items = wm.plan({OLD: NEW}, store=store, world_root=world, retired=retired)
        steps = Steps(store)
        assert wm.run(items, store=store, world_root=world, land=steps.land, repoint=steps.repoint,
                      retire=steps.retire, restore=restore, local_store=False,
                      log=lambda *_: None) == wm.EXIT_OK
        assert (world / NEW).read_bytes() == BODY
        return store

    move(lifted=False)                    # control: the same move with no lift (the defect)
    assert _deletion_record.redirect_note(world, NEW, "Read").startswith("DELETED ON PURPOSE")
    store = move(lifted=True)
    assert _deletion_record.redirect_note(world, NEW, "Read") is None
    newest = _deletion_record.newest(store.read_record())[NEW]
    assert (newest["op"], newest["restores"], newest["content"]) == ("restore", "del-9", "new")


def test_an_archive_a_store_only_longer_sibling_owns_stays_with_it(world):
    # reviewer C F8d: node.v2.md, which only the store holds yet, still owns node.v2.full.md,
    # and one listing of the parent directory answers for every archive (guard-5557)
    (world / OLD).write_bytes(BODY)
    store = Store({OLD: BODY, "knowledge/tree/a/node.v2.md": b"# v2\n",
                   "knowledge/tree/a/.archive/node.v2.full.md": b"node.v2's\n",
                   "knowledge/tree/a/.archive/node.retired-rules.md": b"- IF x THEN y\n"})
    listed = []

    def names(d):
        listed.append(d)
        return _names(store)(d)

    assert wm.expand([(OLD, NEW)], world_root=world, store_names=names) == {
        OLD: NEW,
        "knowledge/tree/a/.archive/node.retired-rules.md": "knowledge/tree/b/.archive/node.retired-rules.md"}
    assert listed.count("knowledge/tree/a") == 1


def test_a_world_root_node_never_lists_the_whole_world(world):
    # the root's store listing is every object in the world, so a root node's archives are
    # checked against this disk only (no tree node lives at the root)
    (world / "node.md").write_bytes(BODY)
    store = Store({"node.md": BODY, ".archive/node.v2.full.md": b"v2's\n"})

    def names(d):
        assert d, "listed the whole world"
        return _names(store)(d)

    moves = wm.expand([("node.md", "b/node.md")], world_root=world, store_names=names)
    assert moves[".archive/node.v2.full.md"] == "b/.archive/node.v2.full.md"


def test_two_moves_that_disagree_refuse(world):
    with pytest.raises(ValueError, match="moved to both"):
        wm.expand([(OLD, NEW), (OLD, "knowledge/tree/c/node.md")], world_root=world,
                  store_names=lambda d: [])


@pytest.mark.parametrize("pairs, said", [
    ([(OLD, OLD)], "its own path"),                                   # would unlink its only copy
    ([(OLD, OLD.replace("node", "Node"))], "case-only"),             # one file on this disk
    ([(OLD, NEW), ("knowledge/tree/c/node.md", NEW)], "both move to"),
    ([(OLD, NEW), (NEW, "knowledge/tree/c/node.md")], "both moved and a move's target"),
])
def test_moves_the_run_could_not_survive_refuse(world, pairs, said):
    with pytest.raises(ValueError, match=said):
        wm.expand(pairs, world_root=world, store_names=lambda d: [])


def test_a_file_only_this_box_holds_lands_and_is_retired_not_unlinked(world):
    # reviewer C F8c: unlinked, a push of it still in flight (guard-6433; rb-6720: the
    # periodic push lags) put it back in the store with no row, so no census saw the stale
    # twin (guard-7748); landed, world-delete retires it with a row like the rest
    (world / OLD).write_bytes(BODY)
    store = Store()
    steps = Steps(store)
    _items, rc = _go(world, store, steps)
    assert rc == wm.EXIT_OK and steps.landed == [world / NEW, world / OLD]
    assert steps.retired == [{"path": OLD, "successor": NEW}]
    assert (world / OLD).read_bytes() == BODY        # world-delete removes it, with its row


def test_an_old_file_that_does_not_land_stops_the_move_before_any_delete(world):
    (world / OLD).write_bytes(BODY)
    store = Store()
    steps = Steps(store)
    items = wm.plan(wm.expand([(OLD, NEW)], world_root=world, store_names=_names(store)),
                    store=store, world_root=world)

    def land(path, data):
        steps.land(path, data)
        return ("NOT in the store yet (absent after the push)" if path == world / OLD
                else "in the store (read back, md5 match)")

    assert wm.run(items, store=store, world_root=world, land=land, repoint=steps.repoint,
                  retire=steps.retire, restore=steps.restore, local_store=False,
                  log=lambda *_: None) == wm.EXIT_LAND
    assert [s[0] for s in steps.log] == ["land", "land"]       # no repoint, nothing retired
    assert (world / OLD).read_bytes() == BODY and (world / NEW).read_bytes() == BODY


def test_on_a_box_whose_disk_is_the_store_a_move_is_copy_and_unlink(world):
    (world / OLD).write_bytes(BODY)
    store = Store({OLD: BODY})
    steps = Steps(store)
    _items, rc = _go(world, store, steps, local_store=True)
    assert rc == wm.EXIT_OK
    assert not (world / OLD).exists() and (world / NEW).read_bytes() == BODY
    assert [s[0] for s in steps.log] == ["repoint"]


def test_read_pairs_takes_every_input_shape(tmp_path):
    fm = [{"key": "n", "old": "world/" + OLD, "new": "world/" + NEW}]
    assert wm.read_pairs(json.dumps({"file_moves": fm}), None) == [("world/" + OLD, "world/" + NEW)]
    assert wm.read_pairs(json.dumps(fm), None) == [("world/" + OLD, "world/" + NEW)]
    f = tmp_path / "m.jsonl"
    f.write_text(json.dumps({"old": OLD, "new": NEW}) + "\n\n", encoding="utf-8")
    assert wm.read_pairs("", str(f)) == [(OLD, NEW)]


@pytest.mark.parametrize("raw, said", [
    ('{"error": "no node n"}', "an error"),        # a failed reparent's output
    ('{"file_moves": []}', "no moves"),
    ("[]", "no moves"),
    ('[{"old": "a.md"}]', "not a move"),
    ('["a.md"]', "not a move"),
])
def test_read_pairs_refuses_what_is_not_moves(raw, said):
    with pytest.raises(ValueError, match=said):
        wm.read_pairs(raw, None)


def test_a_dry_run_says_world_deletes_checks_wait_for_apply(world, tmp_path, monkeypatch, capsys):
    (world / OLD).write_bytes(BODY)
    rows = tmp_path / "moves.jsonl"
    rows.write_text(json.dumps({"old": OLD, "new": NEW}) + "\n", encoding="utf-8")
    monkeypatch.setitem(sys.modules, "storage_backend", types.SimpleNamespace(
        _bootstrap_env_defaults=lambda: None, get_backend=lambda: types.SimpleNamespace()))
    monkeypatch.setitem(sys.modules, "_paths", types.SimpleNamespace(WORLD_DIR=str(world)))
    assert wm.main(["--from-file", str(rows), "--reason", "t"]) == wm.EXIT_OK
    out = capsys.readouterr().out
    assert f"COPY   {OLD} -> {NEW}" in out and "run only at --apply" in out
    assert not (world / NEW).exists()


def test_apply_lifts_a_deleted_new_path_through_world_deletes_own_restore(world, tmp_path,
                                                                           monkeypatch, capsys):
    # main's wiring: the row is world_delete.restore's own, appended to the record's path; the
    # store, the land, the repoint and world-delete's retire are stand-ins
    import _fileops
    import _store_land
    import world_delete
    (world / OLD).write_bytes(BODY)
    moves = tmp_path / "moves.jsonl"
    moves.write_text(json.dumps({"old": OLD, "new": NEW}) + "\n", encoding="utf-8")
    deleted = {"id": "del-9", "ts": "2026-01-01T00:00:00", "op": "delete", "path": NEW,
               "md5": "0" * 32, "archive": {"locator": "s3://b/k"}}
    files = {OLD: BODY, world_delete.RECORD: (json.dumps(deleted) + "\n").encode()}
    appended = []

    class Live(Store):
        def __init__(self, be, root):
            super().__init__()
            self.files = files

        def describe(self):
            return "[stand-in store]"

        def read_record(self):
            return world_delete._rows_of(self.files[world_delete.RECORD])

    def append_many(path, rows):
        assert Path(path) == world / world_delete.RECORD
        appended.extend(rows)
        files[world_delete.RECORD] += "".join(json.dumps(r) + "\n" for r in rows).encode()

    monkeypatch.setitem(sys.modules, "storage_backend", types.SimpleNamespace(
        _bootstrap_env_defaults=lambda: None,
        get_backend=lambda: types.SimpleNamespace(s3=None, list_objects=lambda d: [])))
    monkeypatch.setitem(sys.modules, "_paths", types.SimpleNamespace(WORLD_DIR=str(world)))
    monkeypatch.setattr(world_delete, "LiveStore", Live)
    monkeypatch.setattr(_fileops, "locked_append_jsonl_many", append_many)
    monkeypatch.setattr(_store_land, "land", lambda path, data: "in the store (read back, md5 match)")
    monkeypatch.setattr(wm, "_repoint", lambda pairs: (0, "REPOINTED"))
    monkeypatch.setattr(wm, "_script", lambda name, *a, **k: (0, "RETIRED"))
    monkeypatch.setenv("MIND_AGENT", "t")
    assert wm.main(["--from-file", str(moves), "--reason", "regroup", "--goal", "g-1",
                    "--apply"]) == wm.EXIT_OK
    [row] = appended
    assert (row["op"], row["path"], row["restores"], row["content"]) == ("restore", NEW, "del-9", "new")
    assert row["reason"] == f"world-move {OLD} -> {NEW}: regroup" and row["goal"] == "g-1"
    assert row["by"].startswith("t@") and row["ts"] > deleted["ts"]
    assert (world / NEW).read_bytes() == BODY
    out = capsys.readouterr().out
    assert "a restore row goes first" in out and f"RECORDED {row['id']}" in out


def test_the_wrapper_reaches_the_module():
    env = dict(os.environ, STORAGE_BACKEND="local")
    r = subprocess.run([BASH, str(WRAPPER), "--help"], capture_output=True, text=True, env=env,
                       timeout=120)
    assert r.returncode == 0, r.stderr
    assert "--apply" in r.stdout and "--from-file" in r.stdout
