"""world_delete.py -- the deletion command's refusals, ordering and failure stops
(tree-conservation plan, Phase 3).

The command's promise is an ORDER: nothing is deleted that is not archived (and read
back), and nothing is deleted that is not recorded (and read back from the store
copy). These tests drive plan() and apply_plan() with in-memory fakes, and main()
with stub modules, so no test reaches a real store (rb-12743: a box that exports the
store endpoint sends a mocked client to the real one).
"""
import gzip
import hashlib
import json
import os
import subprocess
import sys
import time
import types
from datetime import datetime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import world_delete as wd  # noqa: E402
from _bash_helpers import BASH  # noqa: E402  (bare "bash" can hit the WSL launcher outside pytest)

WRAPPER = Path(__file__).resolve().parents[1] / "world-delete.sh"

A = "knowledge/tree/a.md"
B = "knowledge/tree/b.md"


class Store:
    """The live store (objs) plus this box's copies (files under root)."""

    def __init__(self, root, events):
        self.root, self.events, self.objs = root, events, {}
        self.fail_delete, self.fail_head = set(), set()

    def head(self, rel):
        self.events.append(f"head:{rel}")
        if rel in self.fail_head:
            raise TimeoutError(f"no answer: {rel}")
        if rel not in self.objs:
            return None
        # as the live store answers a single-part object (measured 2026-10-23): ETag = md5
        return {"LastModified": "2026-10-22 00:00:00+00:00",
                "ETag": f'"{hashlib.md5(self.objs[rel]).hexdigest()}"'}

    def describe(self):
        return "[live] fake"

    def put(self, rel, data, local=True):
        self.objs[rel] = data
        if local:
            p = self.root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(data)

    def read(self, rel):
        return (self.objs[rel], "v1") if rel in self.objs else None

    def delete(self, rel):
        self.events.append(f"delete:{rel}")
        if rel in self.fail_delete:
            raise PermissionError(f"denied: {rel}")
        self.objs.pop(rel, None)
        (self.root / rel).unlink(missing_ok=True)

    def gone(self, rel):
        return rel not in self.objs and not (self.root / rel).exists()

    def read_record(self):
        raw = self.objs.get(wd.RECORD, b"")
        return [json.loads(line) for line in raw.decode().splitlines() if line.strip()]

    def append_rows(self, rows):
        # what locked_append_jsonl_many does on own-cloud: the rows reach the store copy
        self.events.append("record")
        add = b"".join(json.dumps(r).encode() + b"\n" for r in rows)
        self.objs[wd.RECORD] = self.objs.get(wd.RECORD, b"") + add


class Archive:
    def __init__(self, events):
        self.events, self.objs, self.corrupt, self.receipts = events, {}, None, []

    def put_verified(self, rel, data):
        self.events.append(f"archive:{rel}")
        if rel == self.corrupt:
            raise wd.ArchiveError(f"{rel}: the archived copy does not match")
        self.objs[rel] = data
        return {"locator": f"mem://{rel}", "md5": hashlib.md5(data).hexdigest(), "bytes": len(data)}

    def put_receipt(self, receipt):
        self.events.append("receipt")
        self.receipts.append(receipt)
        return "mem://RECEIPT.json"


@pytest.fixture()
def env(tmp_path):
    events = []
    world = tmp_path / "world"
    world.mkdir()
    return world, Store(world, events), Archive(events), events


def _plan(store, world, rels, indexed=(), cited=None, allow=None):
    return wd.plan(rels, store=store, world_root=world, indexed=set(indexed),
                   cited=cited or {}, allow_cited=allow)


def _apply(items, store, archive, append_rows=None, successors=None, allow=None):
    return wd.apply_plan(items, store=store, archive=archive,
                         append_rows=append_rows or store.append_rows, stamp="20261022T000000Z",
                         reason="test", goal="g-x", successors=successors or {}, by="t@box",
                         sid="s", allow_cited=allow, log=lambda m: None)


def test_normalize_accepts_the_world_forms_and_refuses_escapes(tmp_path):
    world = tmp_path / "world"
    world.mkdir()
    assert wd.normalize("world/" + A, world) == A
    assert wd.normalize(A, world) == A
    assert wd.normalize(str(world / "knowledge" / "tree" / "a.md"), world) == A
    for bad in ("", "../x.md", "knowledge/../x.md", "knowledge//x.md", str(tmp_path / "other.md")):
        with pytest.raises(ValueError):
            wd.normalize(bad, world)


def test_refusal_names_every_file_never_deleted_as_a_file():
    assert "record" in wd.refusal("deletions.jsonl", set())
    assert "index" in wd.refusal("knowledge/tree/_tree.yaml", set())
    assert "JSONL" in wd.refusal("reasoning-bank.jsonl", set())
    assert "history" in wd.refusal("knowledge/tree/.history/a.md", set())
    assert "indexes" in wd.refusal(A, {"world/" + A})
    assert wd.refusal(A, {"world/" + B}) is None


def test_planning_writes_nothing(env):
    world, store, archive, events = env
    store.put(A, b"A")
    items = _plan(store, world, [A])
    assert [it["action"] for it in items] == ["delete"]
    assert events == [] and archive.objs == {} and wd.RECORD not in store.objs
    assert (world / A).read_bytes() == b"A"


def test_apply_archives_all_then_records_then_deletes(env):
    world, store, archive, events = env
    store.put(A, b"A")
    store.put(B, b"B", local=False)  # this box never pulled B: archive and delete from the store
    receipt = _apply(_plan(store, world, [A, B]), store, archive, successors={A: "knowledge/tree/live.md"})
    assert events == [f"archive:{A}", f"archive:{B}", "record", f"head:{A}", f"delete:{A}",
                      f"head:{B}", f"delete:{B}", "receipt"]
    assert receipt["failures"] == [] and store.gone(A) and store.gone(B)
    rows = {r["path"]: r for r in store.read_record()}
    assert rows[A]["md5"] == hashlib.md5(b"A").hexdigest() and rows[A]["op"] == "delete"
    assert rows[A]["archive"]["locator"] == f"mem://{A}" and rows[A]["successor"] == "knowledge/tree/live.md"
    assert rows[B]["successor"] is None and rows[A]["id"] != rows[B]["id"]
    assert archive.objs == {A: b"A", B: b"B"}


def test_an_archive_failure_records_and_deletes_nothing(env):
    world, store, archive, events = env
    store.put(A, b"A")
    store.put(B, b"B")
    archive.corrupt = B
    with pytest.raises(wd.ArchiveError):
        _apply(_plan(store, world, [A, B]), store, archive)
    assert "record" not in events and not [e for e in events if e.startswith("delete:")]
    assert store.read(A) and store.read(B) and (world / A).exists() and (world / B).exists()


def test_a_row_missing_from_the_store_copy_stops_before_any_delete(env):
    world, store, archive, events = env
    store.put(A, b"A")
    with pytest.raises(wd.RecordError):
        _apply(_plan(store, world, [A]), store, archive, append_rows=lambda rows: None)
    assert not [e for e in events if e.startswith("delete:")]
    assert store.read(A) and (world / A).exists()


def test_this_boxs_copy_must_match_the_store_copy(env):
    world, store, archive, _ = env
    store.put(A, b"store bytes")
    (world / A).write_bytes(b"unpushed local edit")
    [it] = _plan(store, world, [A])
    assert it["action"] == "refuse" and "differs" in it["why"]


def test_local_only_is_refused_and_absent_everywhere_is_skipped(env):
    world, store, archive, _ = env
    (world / "knowledge" / "tree").mkdir(parents=True)
    (world / A).write_bytes(b"only here")
    local_only, nowhere = _plan(store, world, [A, B])
    assert local_only["action"] == "refuse" and "no copy" in local_only["why"]
    assert nowhere["action"] == "skip"


def test_live_citers_block_and_batch_citers_do_not(tmp_path):
    nodes = {"live": {"file": "world/knowledge/tree/live.md"},
             "doomed": {"file": "world/" + B}}
    tree_refs = [("live", "`a.md`", "a.md", None), ("doomed", "`a.md`", "a.md", None)]
    conv = tmp_path / "c.md"
    conv.write_text(f"see world/{A} for the old design\n", encoding="utf-8")
    cited = wd.find_citations([A, B], tree_refs=tree_refs, nodes=nodes,
                              files=[(conv, "world/conventions/c.md")])
    assert cited == {A: ["tree:live", "world/conventions/c.md"]}


def test_a_world_file_s_markdown_link_cites_the_path_it_resolves_to_from_its_own_directory(tmp_path):
    # reviewer C F2: a parent's "[child](execution/child.md)" named neither the world-relative
    # path nor the backtick shape, so a moved or deleted child left the row dangling
    child, deep = "knowledge/tree/execution/child.md", "knowledge/tree/x/y/deep.md"
    files = []
    for rel, text in (("knowledge/tree/execution.md", '| [child](execution/child.md "the child") |'),
                      ("knowledge/tree/x/y/z.md", "see [d](<./deep.md#rules>) and [c](../../execution/child.md)"),
                      ("knowledge/tree/x/other.md", "[the same name, elsewhere](y/child.md)"),
                      ("knowledge/tree/execution/RECEIPT.md", "[c](child.md)")):
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        files.append((p, ("history:" if "RECEIPT" in rel else "") + "world/" + rel))
    cited = wd.find_citations([child, deep], tree_refs=[], nodes={}, files=files)
    assert cited == {child: ["history:world/knowledge/tree/execution/RECEIPT.md",
                             "world/knowledge/tree/execution.md", "world/knowledge/tree/x/y/z.md"],
                     deep: ["world/knowledge/tree/x/y/z.md"]}


def test_citing_files_skips_stores_snapshots_and_the_batch_and_marks_event_records(tmp_path):
    world = tmp_path / "world"
    for rel in (A, B, "conventions/c.md", "reasoning-bank.jsonl", "knowledge/tree/.history/a.md",
                "audit-reports/g-1-receipts.md", "knowledge/tree/old/RECEIPT.md"):
        p = world / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("x", encoding="utf-8")
    labels = {label for _, label in wd.citing_files(world, None, {A})}
    assert labels == {"world/" + B, "world/conventions/c.md",
                      "history:world/audit-reports/g-1-receipts.md",
                      "history:world/knowledge/tree/old/RECEIPT.md"}


def test_frozen_archives_are_event_records(tmp_path):
    # Phase 4 (2026-10-24): a dated snapshot under knowledge/archive/ and a node's .archive/ twin are
    # records, like a RECEIPT. The near-miss names prove the rule is a prefix and a COMPONENT match.
    world = tmp_path / "world"
    for rel in ("knowledge/archive/x-2026-07-13.md", "knowledge/tree/n/.archive/n.twin-2026-07-16-1a2b3c4d.md",
                "knowledge/tree/n.md", "knowledge/archived-notes.md", "knowledge/tree/n/x.archive.md"):
        p = world / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("x", encoding="utf-8")
    labels = {label for _, label in wd.citing_files(world, None, set())}
    assert labels == {"history:world/knowledge/archive/x-2026-07-13.md",
                      "history:world/knowledge/tree/n/.archive/n.twin-2026-07-16-1a2b3c4d.md",
                      "world/knowledge/tree/n.md", "world/knowledge/archived-notes.md",
                      "world/knowledge/tree/n/x.archive.md"}


def test_tracked_framework_jsonl_is_read_for_citations(tmp_path):
    # blind spot 1 (Phase 4): TEXT_SUFFIXES has no .jsonl, so a tracked registry row naming a node path
    # (verify-learning-checks.jsonl held 5) never blocked that node's delete
    repo = tmp_path / "repo"
    (repo / "core" / "config").mkdir(parents=True)
    (repo / "core" / "config" / "checks.jsonl").write_text(
        json.dumps({"raw": f"Check: `world/{A}` exists"}) + "\n", encoding="utf-8")
    (repo / "core" / "blob.bin").write_bytes(b"world/" + A.encode())
    git_env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    subprocess.run(["git", "init", "-q", str(repo)], check=True, env=git_env)
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True, env=git_env)
    world = tmp_path / "world"
    world.mkdir()
    files = list(wd.citing_files(world, repo, set()))
    assert {label for _, label in files} == {"core/config/checks.jsonl"}
    assert wd.find_citations([A], tree_refs=[], nodes={}, files=files) == {A: ["core/config/checks.jsonl"]}


def test_the_short_l1_first_form_cites_from_any_file(tmp_path):
    # blind spot 2 (Phase 4): only tree bodies resolved `system/x/y.md`, so a script or a convention
    # citing a node that way never blocked its delete. The token must BE the form: a longer path that
    # ends with it, a relative path and a bare basename are other tokens.
    stub = "knowledge/tree/system/x/y.md"
    cites = tmp_path / "c.py"
    cites.write_text("# the catalogue: `system/x/y.md`\n", encoding="utf-8")
    other = tmp_path / "d.md"
    other.write_text("meta/system/x/y.md, ../system/x/y.md and y.md are other files\n", encoding="utf-8")
    cited = wd.find_citations([stub], tree_refs=[], nodes={},
                              files=[(cites, "core/c.py"), (other, "world/conventions/d.md")])
    assert cited == {stub: ["core/c.py"]}


def test_the_short_form_scan_reads_only_runs_that_can_hold_a_token(tmp_path):
    # Over a whole text, _MD_PATH backtracks across every path-like run (~3 Mchar/s), and
    # world-delete reads every world text file (2.29 G chars on 2026-10-25): ~760 s a call.
    # Only a run holding ".md" can hold a token. The full-text scan took 11.9 s on this
    # 30,000-char run without one; a token closing a sentence must still cite.
    stub = "knowledge/tree/system/x/y.md"
    page = tmp_path / "c.md"
    page.write_text("a/" * 15000 + " see system/x/y.md.\n", encoding="utf-8")
    started = time.monotonic()
    cited = wd.find_citations([stub], tree_refs=[], nodes={}, files=[(page, "world/conventions/c.md")])
    assert cited == {stub: ["world/conventions/c.md"]}
    assert time.monotonic() - started < 3.0, "the short-form scan read a run that holds no .md"


def test_an_event_record_mention_does_not_block_and_lands_in_the_row(env):
    world, store, archive, _ = env
    store.put(A, b"A")
    receipt_mention = "history:world/audit-reports/g-1-receipts.md"
    items = _plan(store, world, [A], cited={A: [receipt_mention]})
    assert items[0]["action"] == "delete"
    _apply(items, store, archive)
    [row] = store.read_record()
    assert row["mentioned_by"] == ["world/audit-reports/g-1-receipts.md"] and "cited_by" not in row


def test_a_cited_path_needs_the_override_and_the_override_lands_in_the_row(env):
    world, store, archive, _ = env
    store.put(A, b"A")
    cited = {A: ["tree:live"]}
    [refused] = _plan(store, world, [A], cited=cited)
    assert refused["action"] == "refuse" and "tree:live" in refused["why"]
    items = _plan(store, world, [A], cited=cited, allow="a fixture mention, not a link")
    _apply(items, store, archive, allow="a fixture mention, not a link")
    [row] = store.read_record()
    assert row["cited_by"] == ["tree:live"] and row["cited_override"] == "a fixture mention, not a link"


def test_a_failed_delete_is_reported_and_the_rest_still_go(env):
    world, store, archive, _ = env
    store.put(A, b"A")
    store.put(B, b"B")
    store.fail_delete.add(A)
    receipt = _apply(_plan(store, world, [A, B]), store, archive)
    assert receipt["failures"] == [A] and store.gone(B) and store.read(A)
    files = {f["path"]: f for f in receipt["files"]}
    assert files[A]["gone"] is False and files[A]["delete_error"].startswith("PermissionError")
    assert files[B]["gone"] is True and "delete_error" not in files[B]


def test_the_wrapper_reaches_the_module():
    env = dict(os.environ, STORAGE_BACKEND="local")
    r = subprocess.run([BASH, str(WRAPPER), "--help"], capture_output=True, text=True, env=env,
                       timeout=120)
    assert r.returncode == 0, r.stderr
    assert "--apply" in r.stdout and "--from-file" in r.stdout


def test_apply_refuses_until_the_sync_honors_the_record(tmp_path, monkeypatch, capsys):
    world = tmp_path / "world"
    world.mkdir()
    be = types.SimpleNamespace(s3=object(), bucket="b", s3_endpoint_url="http://store",
                               _customer_prefix=lambda: "c/", env_id="e")
    stubs = {
        "storage_backend": types.SimpleNamespace(_bootstrap_env_defaults=lambda: None,
                                                 get_backend=lambda: be),
        "_paths": types.SimpleNamespace(PROJECT_ROOT=str(tmp_path), WORLD_DIR=str(world)),
        "cold_snapshot": types.SimpleNamespace(
            resolve_cold_target=lambda env: {"mode": "pinned"},
            target_line=lambda t: "[target] mode=pinned", build_cold_backend=lambda t: be),
        "tree": types.SimpleNamespace(),
        "owncloud_sync": types.SimpleNamespace(),  # no HONORS_DELETION_RECORD yet
    }
    for name, mod in stubs.items():
        monkeypatch.setitem(sys.modules, name, mod)
    assert wd.main([A, "--reason", "t", "--apply"]) == wd.EXIT_ENV
    out = capsys.readouterr()
    assert out.out.startswith("[target] mode=pinned")  # resolved targets print first (guard-5551)
    assert "HONORS_DELETION_RECORD" in out.err

    # This box honoring the record is not enough: every live box must (a peer on older
    # code pushes each file back), so --apply also waits for the fleet check.
    monkeypatch.setitem(sys.modules, "owncloud_sync",
                        types.SimpleNamespace(HONORS_DELETION_RECORD=True))
    monkeypatch.setattr(wd, "fleet_verdict", lambda: (False, "UNSAFE: alpha unattested"))
    assert wd.main([A, "--reason", "t", "--apply"]) == wd.EXIT_ENV
    err = capsys.readouterr().err
    assert "UNSAFE: alpha unattested" in err and "store-cutover-check" in err


def test_the_fleet_check_reads_only_SAFE_as_yes(monkeypatch):
    def fake(rc, out="", err=""):
        return lambda *a, **k: subprocess.CompletedProcess(a, rc, out, err)

    monkeypatch.setattr(wd.subprocess, "run", fake(0, json.dumps({"verdict": "SAFE"})))
    assert wd.fleet_verdict() == (True, "SAFE")
    monkeypatch.setattr(wd.subprocess, "run",
                        fake(2, json.dumps({"verdict": "UNSAFE", "reason": "per_body_reader_unproven"})))
    assert wd.fleet_verdict() == (False, "UNSAFE: per_body_reader_unproven")
    # before the seam is registered the check does not know the store at all
    monkeypatch.setattr(wd.subprocess, "run",
                        fake(2, "", "error: argument --store: invalid choice: 'deletion_record'"))
    safe, why = wd.fleet_verdict()
    assert safe is False and "invalid choice" in why
    monkeypatch.setattr(wd.subprocess, "run", fake(0, "not json"))
    assert wd.fleet_verdict()[0] is False


# --- --check: files the record says were deleted that the store holds again ----------
OLD = "2026-01-01T00:00:00"
NOW = datetime(2026, 10, 23, 12, 0, 0)


def _row(path, op="delete", ts=OLD, md5=None):
    return {"id": f"del-{op}-{path}", "ts": ts, "op": op, "path": path, "by": "t@box", "md5": md5}


def test_check_names_a_recorded_delete_the_store_holds_again(env):
    world, store, _, _ = env
    store.put(A, b"came back\n", local=False)
    r = wd.check_present(store, [_row(A), _row(B)], now=NOW)
    assert (r["verdict"], r["checked"]) == ("present", 2)
    assert [p["path"] for p in r["present"]] == [A] and r["present"][0]["id"] == f"del-delete-{A}"
    # the store's ETag equal to the row's md5 proves the archived bytes came back
    archived = hashlib.md5(b"came back\n").hexdigest()
    store.put(B, b"new content\n", local=False)
    r = wd.check_present(store, [_row(A, md5=archived), _row(B, md5=archived)], now=NOW)
    assert [(p["path"], p["archived_bytes"]) for p in r["present"]] == [(A, True), (B, False)]
    # control: with the objects gone the same rows read clean
    store.objs.pop(A)
    store.objs.pop(B)
    assert wd.check_present(store, [_row(A), _row(B)], now=NOW)["verdict"] == "clean"


def test_check_skips_restored_paths_and_rows_inside_the_grace(env):
    world, store, _, events = env
    store.put(A, b"x", local=False)
    store.put(B, b"y", local=False)
    rows = [_row(A), _row(A, op="restore", ts="2026-02-01T00:00:00"),   # restored on purpose
            _row(B, ts="2026-10-23T11:30:00")]                          # a batch in flight
    r = wd.check_present(store, rows, now=NOW)
    assert (r["verdict"], r["checked"], r["in_grace"]) == ("clean", 0, 1)
    assert not [e for e in events if e.startswith("head:")]
    # a ts that does not parse is checked, never skipped
    r = wd.check_present(store, [_row(B, ts="yesterday")], now=NOW)
    assert (r["verdict"], r["checked"]) == ("present", 1)


def test_an_unanswered_head_is_blind_not_absent(env):
    world, store, _, _ = env
    store.fail_head.add(A)
    r = wd.check_present(store, [_row(A), _row(B)], now=NOW)
    assert r["verdict"] == "blind" and r["errors"][0]["path"] == A
    assert "no answer" in r["errors"][0]["error"]
    # an object that is back still wins: the danger is reported even from a partial read
    store.put(B, b"back\n", local=False)
    r = wd.check_present(store, [_row(A), _row(B)], now=NOW)
    assert r["verdict"] == "present" and len(r["errors"]) == 1


def _check_main(monkeypatch, tmp_path, store, *argv):
    world = tmp_path / "world"
    world.mkdir(exist_ok=True)
    be = types.SimpleNamespace(s3=object())
    monkeypatch.setitem(sys.modules, "storage_backend", types.SimpleNamespace(
        _bootstrap_env_defaults=lambda: None, get_backend=lambda: be))
    monkeypatch.setitem(sys.modules, "_paths", types.SimpleNamespace(
        PROJECT_ROOT=str(tmp_path), WORLD_DIR=str(world)))
    monkeypatch.setattr(wd, "LiveStore", lambda be, root: store)
    return wd.main(["--check", *argv])


def test_check_reads_the_store_copy_and_proves_its_keys_on_the_tree_index(env, tmp_path,
                                                                          monkeypatch, capsys):
    world, store, _, _ = env
    # no tree index under this prefix: an absent object proves nothing, so blind
    assert _check_main(monkeypatch, tmp_path, store, "--json") == wd.EXIT_ENV
    assert wd.TREE_INDEX in json.loads(capsys.readouterr().out)["why"]
    # the index answers and nothing was ever recorded: clean, nothing to check
    store.put(wd.TREE_INDEX, b"nodes: {}\n", local=False)
    assert _check_main(monkeypatch, tmp_path, store, "--json") == wd.EXIT_OK
    out = json.loads(capsys.readouterr().out)
    assert (out["verdict"], out["checked"], out["record_in_store"]) == ("clean", 0, False)
    # a recorded delete whose object is back
    store.put(wd.RECORD, json.dumps(_row(A)).encode() + b"\n", local=False)
    store.put(A, b"came back\n", local=False)
    assert _check_main(monkeypatch, tmp_path, store) == wd.EXIT_PRESENT
    text = capsys.readouterr().out
    assert f"PRESENT {A}" in text and "VERDICT present" in text
    assert "not provably the archived bytes" in text     # this row carries no md5


def test_check_on_a_box_with_no_store_is_not_applicable(monkeypatch, capsys):
    """--apply refuses without an own-cloud store, so such a box records no delete and
    syncs none back: n/a and exit 0, not a blind alarm every day (guard-6508)."""
    monkeypatch.setitem(sys.modules, "storage_backend", types.SimpleNamespace(
        _bootstrap_env_defaults=lambda: None, get_backend=lambda: types.SimpleNamespace()))
    monkeypatch.setitem(sys.modules, "_paths", types.SimpleNamespace(WORLD_DIR="unused"))
    assert wd.main(["--check", "--json"]) == wd.EXIT_OK
    out = json.loads(capsys.readouterr().out)
    assert out["verdict"] == "n/a" and "no own-cloud store" in out["why"]


def test_check_takes_no_paths_and_a_delete_still_needs_a_reason():
    with pytest.raises(SystemExit):
        wd.main(["--check", A])
    with pytest.raises(SystemExit):
        wd.main([A])


# --- --restore: lift a recorded delete, then optionally bring back the archived bytes ---
def _md5(data):
    return hashlib.md5(data).hexdigest()


def _deleted(store, rel=A, data=b"A\n", ts=OLD, rid=None):
    """A delete of `rel`, archived as `data`, recorded the way --apply leaves it."""
    row = dict(_row(rel, ts=ts, md5=_md5(data)), archive={
        "locator": f"s3://test-bucket/{rel}", "endpoint": "aws-regional", "version": "v9",
        "md5": _md5(data), "bytes": len(data)})
    if rid:
        row["id"] = rid
    store.append_rows([row])
    return row


def _restore(store, world, events, *, fetch=None, land_ok=True, apply=True, append_rows=None):
    def land(path, data):
        events.append(f"land:{Path(path).name}")
        if not land_ok:
            return "NOT in the store yet (differs after the push)"
        store.objs[A] = data
        return "in the store (read back, md5 match)"
    out = []
    rc = wd.restore(A, store=store, append_rows=append_rows or store.append_rows, world_root=world,
                    stamp="20261023T000000Z", reason="test", goal="g-x", by="t@box", sid="s",
                    fetch=fetch, land=land, apply=apply, log=out.append)
    return rc, out


def test_restore_records_the_row_before_it_writes_and_lands_the_bytes(env):
    world, store, _, events = env
    (world / "knowledge" / "tree").mkdir(parents=True)
    delete = _deleted(store)
    events.clear()

    def append(rows):  # the sync withholds bytes equal to a delete row's: the row must lead
        assert not (world / A).exists()
        store.append_rows(rows)

    rc, out = _restore(store, world, events, fetch=lambda row: b"A\n", append_rows=append)
    assert rc == wd.EXIT_OK and events == ["record", "land:a.md"]
    assert (world / A).read_bytes() == b"A\n" and store.objs[A] == b"A\n"
    newest = wd._deletion_record.newest(store.read_record())[A]
    assert (newest["op"], newest["restores"], newest["content"]) == ("restore", delete["id"], "archived")
    assert newest["ts"] > delete["ts"]
    assert wd.check_present(store, store.read_record(), now=NOW)["checked"] == 0


def test_restore_without_the_archive_only_lifts_the_delete(env):
    world, store, _, events = env
    _deleted(store)
    events.clear()
    rc, out = _restore(store, world, events)
    assert rc == wd.EXIT_OK and events == ["record"] and not (world / A).exists()
    assert wd._deletion_record.newest(store.read_record())[A]["content"] == "new"


def test_restore_lifts_the_newest_delete(env):
    world, store, _, events = env
    _deleted(store, rid="d1")
    store.append_rows([dict(_row(A, op="restore", ts="2026-02-01T00:00:00"), id="r1")])
    _deleted(store, ts="2026-03-01T00:00:00", rid="d2")
    rc, _ = _restore(store, world, events)
    assert rc == wd.EXIT_OK
    assert wd._deletion_record.newest(store.read_record())[A]["restores"] == "d2"


def test_restore_refuses_a_path_the_record_never_deleted(env):
    world, store, _, events = env
    _deleted(store, rel=B)
    events.clear()
    rc, out = _restore(store, world, events, fetch=lambda row: b"A\n")
    assert rc == wd.EXIT_REFUSED and events == [] and "nothing to restore" in out[0]


@pytest.mark.parametrize("where", ["local", "store"])
def test_restore_never_overwrites_different_bytes_and_then_writes_nothing(env, where):
    world, store, _, events = env
    (world / "knowledge" / "tree").mkdir(parents=True)
    _deleted(store)
    if where == "local":
        (world / A).write_bytes(b"someone's new file\n")
    else:
        store.objs[A] = b"someone's new file\n"
    events.clear()
    rc, out = _restore(store, world, events, fetch=lambda row: b"A\n")
    assert rc == wd.EXIT_REFUSED and events == [] and "different" in out[-1]
    assert [r["op"] for r in store.read_record()] == ["delete"]


def test_a_restore_that_did_not_land_finishes_when_run_again(env):
    world, store, _, events = env
    (world / "knowledge" / "tree").mkdir(parents=True)
    _deleted(store)
    rc, _ = _restore(store, world, events, fetch=lambda row: b"A\n", land_ok=False)
    assert rc == wd.EXIT_DELETE and (world / A).read_bytes() == b"A\n"
    rc, out = _restore(store, world, events, fetch=lambda row: b"A\n")
    assert rc == wd.EXIT_OK and any("no row written" in line for line in out)
    assert [r["op"] for r in store.read_record()] == ["delete", "restore"]


def test_a_restore_row_missing_from_the_store_copy_stops_before_any_write(env):
    world, store, _, events = env
    (world / "knowledge" / "tree").mkdir(parents=True)
    _deleted(store)
    events.clear()
    with pytest.raises(wd.RecordError):
        _restore(store, world, events, fetch=lambda row: b"A\n", append_rows=lambda rows: None)
    assert events == [] and not (world / A).exists()


def test_a_dry_run_reads_the_archive_and_writes_nothing(env):
    world, store, _, events = env
    _deleted(store)
    events.clear()
    fetched = []
    rc, out = _restore(store, world, events, fetch=lambda row: fetched.append(row["id"]) or b"A\n",
                       apply=False)
    assert rc == wd.EXIT_OK and len(fetched) == 1 and events == [] and not (world / A).exists()
    assert out[-1] == "(dry run: nothing written)"


def test_a_restore_row_must_be_newer_than_the_delete_it_lifts(env):
    world, store, _, events = env
    _deleted(store, ts="2999-01-01T00:00:00")
    events.clear()
    rc, out = _restore(store, world, events)
    assert rc == wd.EXIT_REFUSED and events == [] and "clock" in out[-1]


def test_fetch_archived_reads_the_pinned_version_and_checks_it():
    pytest.importorskip("boto3")  # optional: only the own-cloud storage backend (STORAGE_BACKEND=own-cloud) uses it
    data, calls = b"A\n", []

    class S3:
        def get_object(self, **kw):
            calls.append(kw)
            return {"Body": types.SimpleNamespace(read=lambda: data)}

    cold = types.SimpleNamespace(s3=S3(), bucket="test-bucket", s3_endpoint_url=None)
    arch = {"locator": "s3://test-bucket/k/a.md", "endpoint": "aws-regional", "version": "v9", "md5": _md5(data)}
    row = {"id": "d", "md5": _md5(data), "archive": arch}
    assert wd.fetch_archived(cold, row) == data
    assert calls == [{"Bucket": "test-bucket", "Key": "k/a.md", "VersionId": "v9"}]
    for bad in ({"locator": "s3://sample-bucket/k/a.md"}, {"endpoint": "http://minio"}, {"md5": "0" * 32},
                {"locator": "mem://k"}):
        with pytest.raises(wd.ArchiveError):
            wd.fetch_archived(cold, dict(row, archive=dict(arch, **bad)))


def test_the_archive_reads_back_the_very_bytes_it_wrote():
    """ColdArchive writes raw, so it reads raw: a file whose own bytes begin with the gzip
    magic is archived, verified and fetched unchanged (a decode would gunzip it)."""
    pytest.importorskip("boto3")  # optional: only the own-cloud storage backend (STORAGE_BACKEND=own-cloud) uses it
    data, objs = gzip.compress(b"A\n", mtime=0), {}

    class S3:
        def put_object(self, Bucket, Key, Body, ContentMD5):
            objs[Key] = Body
            return {"VersionId": "v1"}

        def get_object(self, Bucket, Key, **kw):
            return {"Body": types.SimpleNamespace(read=lambda: objs[Key])}

    cold = types.SimpleNamespace(s3=S3(), bucket="cold", s3_endpoint_url=None, env_id="env",
                                 _customer_prefix=lambda: "c/")
    arch = wd.ColdArchive(cold, "20261023").put_verified(A, data)
    assert (arch["md5"], arch["bytes"]) == (_md5(data), len(data))
    assert wd.fetch_archived(cold, {"id": "d", "md5": _md5(data), "archive": arch}) == data


def test_the_archive_verifies_and_fetches_when_the_target_denies_version_reads():
    """The pinned read is tried first; a target that denies it (guard-2464: PUT and a plain GET
    work, a read naming a VersionId is AccessDenied) is read at the key's current version, and
    the md5 check still decides."""
    pytest.importorskip("botocore")  # optional: only the own-cloud storage backend (STORAGE_BACKEND=own-cloud) uses it
    from botocore.exceptions import ClientError
    data, objs, calls = b"A\n", {}, []

    class S3:
        def put_object(self, Bucket, Key, Body, ContentMD5):
            objs[Key] = Body
            return {"VersionId": "v1"}

        def get_object(self, Bucket, Key, **kw):
            calls.append(kw)
            if "VersionId" in kw:
                raise ClientError({"Error": {"Code": "AccessDenied", "Message": "GetObjectVersion"}},
                                  "GetObject")
            return {"Body": types.SimpleNamespace(read=lambda: objs[Key])}

    cold = types.SimpleNamespace(s3=S3(), bucket="cold", s3_endpoint_url=None, env_id="env",
                                 _customer_prefix=lambda: "c/")
    arch = wd.ColdArchive(cold, "20261023").put_verified(A, data)
    assert (arch["md5"], arch["bytes"]) == (_md5(data), len(data))
    assert calls == [{"VersionId": "v1"}, {}]  # control: the pin was tried and denied, then the plain read ran
    assert wd.fetch_archived(cold, {"id": "d", "md5": _md5(data), "archive": arch}) == data
    objs[next(iter(objs))] = b"other\n"  # a different object at the key: the fallback must not accept it
    with pytest.raises(wd.ArchiveError):
        wd.fetch_archived(cold, {"id": "d", "md5": _md5(data), "archive": arch})


def test_a_read_error_other_than_a_denied_version_is_not_retried_unpinned():
    pytest.importorskip("boto3")  # optional: only the own-cloud storage backend (STORAGE_BACKEND=own-cloud) uses it
    from botocore.exceptions import ClientError
    calls = []

    class S3:
        def get_object(self, **kw):
            calls.append(kw)
            raise ClientError({"Error": {"Code": "NoSuchKey", "Message": "gone"}}, "GetObject")

    with pytest.raises(ClientError):
        wd.read_archived(S3(), "b", "k", "v1")
    assert calls == [{"Bucket": "b", "Key": "k", "VersionId": "v1"}]


@pytest.mark.parametrize("encoded", [False, True], ids=["plain", "encoded"])
def test_the_live_store_reads_the_plaintext_the_backend_reads(encoded):
    """An object the codec wrote () is gzip in the store. LiveStore hands back its
    plaintext, as the backend does, or containment and the md5 re-check read gzip."""
    pytest.importorskip("boto3")  # optional: only the own-cloud storage backend (STORAGE_BACKEND=own-cloud) uses it
    import _owncloud_codec as codec
    plain, calls = b"---\ntitle: a\n---\n# A\n", []
    resp = dict(codec.put_kwargs(plain)) if encoded else {"Body": plain}
    body = resp.pop("Body")

    class S3:
        def head_object(self, **kw):
            calls.append(kw)
            return {"VersionId": "v2", **resp}

        def get_object(self, **kw):
            calls.append(kw)
            return {"Body": types.SimpleNamespace(read=lambda: body), **resp}

    be = types.SimpleNamespace(s3=S3(), bucket="live", _s3_key=lambda p: "k/" + Path(p).name)
    assert wd.LiveStore(be, Path("w")).read(A) == (plain, "v2")
    assert calls == [{"Bucket": "live", "Key": "k/a.md"},
                     {"Bucket": "live", "Key": "k/a.md", "VersionId": "v2"}]
    assert (body != plain) is encoded  # control: only the encoded object holds other bytes


def test_check_reads_the_plaintext_md5_an_encoded_object_records():
    """An object the codec wrote has the md5 of its gzip bytes as its ETag, so only the
    plaintext md5 it records can show the archived bytes came back."""
    import _owncloud_codec as codec
    put = {A: codec.put_kwargs(b"came back\n"), B: codec.put_kwargs(b"new content\n")}
    store = types.SimpleNamespace(head=lambda rel: {"ETag": f'"{_md5(put[rel]["Body"])}"',
                                                    "Metadata": put[rel]["Metadata"]})
    archived = _md5(b"came back\n")
    r = wd.check_present(store, [_row(A, md5=archived), _row(B, md5=archived)], now=NOW)
    assert [(p["path"], p["archived_bytes"]) for p in r["present"]] == [(A, True), (B, False)]
    assert _md5(put[A]["Body"]) != archived  # control: the ETag alone cannot show it


def test_the_receipt_names_the_restore_command(env):
    world, store, archive, _ = env
    store.put(A, b"A")
    receipt = _apply(_plan(store, world, [A]), store, archive)
    assert "--restore" in receipt["restore"] and "--from-archive" in receipt["restore"]


def test_a_named_successor_must_be_in_the_store(env):
    world, store, _, events = env
    store.put(A, b"A")
    [it] = wd.plan([A], store=store, world_root=world, indexed=set(), cited={}, allow_cited=None,
                   successors={A: B})
    assert it["action"] == "refuse" and f"world/{B} is not in the store" in it["why"]
    store.put(B, b"A\n\nB", local=False)
    [it] = wd.plan([A], store=store, world_root=world, indexed=set(), cited={}, allow_cited=None,
                   successors={A: B})
    assert it["action"] == "delete"
    # a successor going in the same batch is no successor at all
    a, b = wd.plan([A, B], store=store, world_root=world, indexed=set(), cited={}, allow_cited=None,
                   successors={A: B})
    assert a["action"] == "refuse" and "same batch" in a["why"] and b["action"] == "delete"


def test_main_checks_the_successor_it_was_given(env, tmp_path, monkeypatch, capsys):
    world, store, _, _ = env
    store.put(A, b"A")
    be = types.SimpleNamespace(s3=object(), bucket="b", s3_endpoint_url="http://store",
                               _customer_prefix=lambda: "c/", env_id="e")
    for name, mod in {
        "storage_backend": types.SimpleNamespace(_bootstrap_env_defaults=lambda: None,
                                                 get_backend=lambda: be),
        "_paths": types.SimpleNamespace(PROJECT_ROOT=str(tmp_path), WORLD_DIR=str(world)),
        "cold_snapshot": types.SimpleNamespace(
            resolve_cold_target=lambda env: {"mode": "pinned"},
            target_line=lambda t: "[target] mode=pinned", build_cold_backend=lambda t: be),
        "tree": types.SimpleNamespace(read_tree=lambda: {"nodes": {}},
                                      _iter_body_md_refs=lambda nodes: []),
    }.items():
        monkeypatch.setitem(sys.modules, name, mod)
    monkeypatch.setattr(wd, "LiveStore", lambda be, root: store)
    monkeypatch.setattr(wd, "citing_files", lambda *a, **k: [])
    assert wd.main([A, "--successor", "world/" + B, "--reason", "t"]) == wd.EXIT_REFUSED
    assert f"world/{B} is not in the store" in capsys.readouterr().out
    store.put(B, b"A\n\nB", local=False)
    assert wd.main([A, "--successor", "world/" + B, "--reason", "t"]) == wd.EXIT_OK
    # a successor that lacks a block of the node: refused, unless the call says why
    c = "knowledge/tree/c.md"
    store.put(c, b"# C\nsomething else\n", local=False)
    assert wd.main([A, "--successor", "world/" + c, "--reason", "t"]) == wd.EXIT_REFUSED
    assert f"1 block(s) of it are not in its successor world/{c}" in capsys.readouterr().out
    assert wd.main([A, "--successor", "world/" + c, "--reason", "t",
                    "--allow-uncontained", "folded by hand into c's table"]) == wd.EXIT_OK


def test_restore_takes_one_path_and_none_of_the_delete_options():
    for argv in ([A, "--restore", B, "--reason", "t"], ["--restore", A, "--successor", B, "--reason", "t"],
                 ["--restore", A, "--allow-uncontained", "x", "--reason", "t"],
                 ["--restore", A], [A, "--from-archive", "--reason", "t"], ["--check", "--restore", A]):
        with pytest.raises(SystemExit):
            wd.main(argv)


def test_a_successor_outside_the_world_is_refused_like_a_path(tmp_path, monkeypatch, capsys):
    world = tmp_path / "world"
    world.mkdir()
    be = types.SimpleNamespace(s3=object(), bucket="b", s3_endpoint_url="http://store",
                               _customer_prefix=lambda: "c/", env_id="e")
    for name, mod in {
        "storage_backend": types.SimpleNamespace(_bootstrap_env_defaults=lambda: None,
                                                 get_backend=lambda: be),
        "_paths": types.SimpleNamespace(PROJECT_ROOT=str(tmp_path), WORLD_DIR=str(world)),
        "cold_snapshot": types.SimpleNamespace(
            resolve_cold_target=lambda env: {"mode": "pinned"},
            target_line=lambda t: "[target] mode=pinned", build_cold_backend=lambda t: be),
        "tree": types.SimpleNamespace(),
    }.items():
        monkeypatch.setitem(sys.modules, name, mod)
    assert wd.main([A, "--successor", "../outside.md", "--reason", "t"]) == wd.EXIT_REFUSED
    assert "not a clean world-relative path" in capsys.readouterr().err


# --- a tree node deleted with a successor: the successor must hold every line of it ---
NODE = b"---\ntopic: a\nlast_updated: '2026-01-01'\n---\n# A\n\n- IF x THEN y\n| r1 | 5 |\nprose line\n"


def _succ_plan(store, world, rels, successors, allow_uncontained=None):
    return wd.plan(rels, store=store, world_root=world, indexed=set(), cited={}, allow_cited=None,
                   successors=successors, allow_uncontained=allow_uncontained)


def test_a_tree_node_whose_successor_lacks_a_block_is_refused_and_the_block_is_named(env):
    world, store, _, _ = env
    store.put(A, NODE)
    store.put(B, b"---\ntopic: b\n---\n# B\n\n- IF x THEN y\n\nprose line\n", local=False)
    [it] = _succ_plan(store, world, [A], {A: B})
    assert it["action"] == "refuse" and it["uncontained"] == ["| r1 | 5 |"]
    assert it["why"].startswith(f"1 block(s) of it are not in its successor world/{B}")
    assert it["why"].endswith("\n    | | r1 | 5 |")


def test_front_matter_headings_blank_lines_order_and_indent_do_not_count(env):
    world, store, _, _ = env
    store.put(A, NODE)
    store.put(B, b"---\ntopic: b\nsession: s\n---\n# B\n## From a\n  prose line\n| r1 | 5 |\n"
                 b"- IF x THEN y\n", local=False)
    [it] = _succ_plan(store, world, [A], {A: B})
    assert it["action"] == "delete" and "uncontained" not in it


def test_a_crlf_node_is_compared_line_by_line(env):
    world, store, _, _ = env
    store.put(A, NODE.replace(b"\n", b"\r\n"))
    store.put(B, NODE.replace(b"topic: a", b"topic: b"), local=False)
    [it] = _succ_plan(store, world, [A], {A: B})
    assert it["action"] == "delete"


def test_a_successor_holding_the_same_words_rewrapped_holds_every_line(env):
    # a re-wrap reads as a large symmetric line diff; the words are all there (guard-3513)
    world, store, _, _ = env
    store.put(A, b"# A\nalpha beta gamma delta\nepsilon\tzeta  eta\n")
    store.put(B, b"# B\nalpha beta\n  gamma delta epsilon\nzeta eta. And more.\n", local=False)
    [it] = _succ_plan(store, world, [A], {A: B})
    assert it["action"] == "delete" and "uncontained" not in it


def test_a_block_is_held_only_as_whole_words_in_order(env):
    world, store, _, _ = env
    store.put(A, b"# A\nrun it for 20 min\n\nrun it for 2 min\n\nor 20 min\n\nmin 20 for\n")
    store.put(B, b"# B\nrun it for 20 min\n", local=False)
    [it] = _succ_plan(store, world, [A], {A: B})
    assert it["action"] == "refuse"
    assert it["uncontained"] == ["run it for 2 min", "or 20 min", "min 20 for"]


@pytest.mark.parametrize("marker", [b"status: retired-tombstone", b"tombstone: true"])
def test_a_tombstone_is_checked_like_any_node(env, marker):
    # 2026-10-23: a tombstone held a decision rule written after it was retired, in no live node
    world, store, _, _ = env
    store.put(A, b'---\ntopic: "RETIRED legacy path"\n' + marker + b"\n---\n\n"
                 b"# MOVED - do NOT edit this file\n\nCanonical node: `world/knowledge/tree/b.md`\n\n"
                 b"## Decision Rules\n\n- IF x THEN run it for 20 min\n")
    store.put(B, b"# B\nall of the knowledge\n", local=False)
    [it] = _succ_plan(store, world, [A], {A: B})
    assert it["action"] == "refuse"
    assert it["uncontained"] == ["# MOVED - do NOT edit this file",
                                 "Canonical node: `world/knowledge/tree/b.md`",
                                 "- IF x THEN run it for 20 min"]


def test_allow_uncontained_deletes_and_the_row_keeps_the_count_and_the_reason(env):
    world, store, archive, _ = env
    store.put(A, NODE)
    store.put(B, b"# B\n- IF x THEN y\n", local=False)
    items = _succ_plan(store, world, [A], {A: B},
                       allow_uncontained={A: "superseded by g-1's measurement"})
    assert items[0]["action"] == "delete"
    _apply(items, store, archive, successors={A: B})
    [row] = store.read_record()
    assert (row["uncontained"], row["uncontained_override"]) == (2, "superseded by g-1's measurement")


def test_a_contained_node_leaves_no_override_in_its_row(env):
    world, store, archive, _ = env
    store.put(A, NODE)
    store.put(B, NODE, local=False)
    _apply(_succ_plan(store, world, [A], {A: B}, allow_uncontained={A: "unused"}), store, archive,
           successors={A: B})
    [row] = store.read_record()
    assert "uncontained" not in row and "uncontained_override" not in row


def test_a_file_outside_the_tree_is_not_checked(env):
    world, store, _, _ = env
    rel = "conventions/x.md"
    store.put(rel, b"# X\na line found nowhere else\n")
    store.put(B, b"# B\n", local=False)
    [it] = _succ_plan(store, world, [rel], {rel: B})
    assert it["action"] == "delete"


def test_each_successor_is_read_once_per_batch(env):
    world, store, _, _ = env
    c = "knowledge/tree/c.md"
    store.put(A, b"# A\nshared\n")
    store.put(c, b"# C\nshared\n")
    store.put(B, b"# B\nshared\n", local=False)
    reads, real = [], store.read
    store.read = lambda rel: reads.append(rel) or real(rel)
    items = _succ_plan(store, world, [A, c], {A: B, c: B})
    assert [it["action"] for it in items] == ["delete", "delete"] and reads.count(B) == 1


def test_a_hash_line_is_checked_unless_it_is_a_heading_outside_a_fence(env):
    # every "#" line was dropped as a heading: 119 heading-shaped lines sit inside fences
    # in 43 tree files, and 50 lines open with "#<digit>" (2026-10-23 census)
    world, store, _, _ = env
    store.put(A, b"# A\n\n```bash\n# keep the lock across the read\nflock x\n```\n\n"
                 b"#1234 was the incident\n")
    store.put(B, b"# B\n\n```bash\nflock x\n```\n", local=False)
    [it] = _succ_plan(store, world, [A], {A: B})
    assert it["uncontained"] == ["# keep the lock across the read", "#1234 was the incident"]
    # "#1234" opens no heading (1-6 marks, then a space), so its needle keeps the mark and a
    # successor holding only the bare words does not hold it
    store.put(A, b"# A\n\n#1234 was the incident\n")
    store.put(B, b"# B\n\n1234 was the incident\n", local=False)
    [it] = _succ_plan(store, world, [A], {A: B})
    assert it["uncontained"] == ["#1234 was the incident"]
    # each line inside a fence is a block of its own, so two code lines are held by two
    # blocks of the successor; read as prose they would join into one block nothing holds
    store.put(A, b"# A\n\n```\nflock the dir first\nrun the backup next\n```\n")
    store.put(B, b"# B\n\nflock the dir first\n\nrun the backup next\n", local=False)
    [it] = _succ_plan(store, world, [A], {A: B})
    assert it["action"] == "delete" and "uncontained" not in it


def test_a_front_matter_closer_that_is_not_exactly_three_dashes_hides_nothing(env):
    # the old cut ran from a "----" closer to the next "---" and dropped the body between
    world, store, _, _ = env
    store.put(A, b"---\ntopic: a\n----\n\nA rule a reader recalls.\n\n---\n\ntail line\n")
    store.put(B, b"# B\n\ntail line\n", local=False)
    [it] = _succ_plan(store, world, [A], {A: B})
    assert it["uncontained"] == ["topic: a", "A rule a reader recalls."]
    # the scan stops there even when a later "---" would close a mapping: "----: x" is a YAML
    # key, so reading past it would take both lines as front matter and check neither
    store.put(A, b"---\ntopic: a\n----: x\n---\n\nA rule a reader recalls.\n")
    store.put(B, b"# B\n\nA rule a reader recalls.\n", local=False)
    [it] = _succ_plan(store, world, [A], {A: B})
    assert it["uncontained"] == ["topic: a ----: x"]


def test_a_break_that_opens_a_node_with_no_front_matter_hides_nothing(env):
    # reviewer C F8g: the tree reads front matter only as a YAML mapping
    # (tree_match.parse_front_matter); the gate read any "---"-closed block as front matter,
    # so a node opening with a "---" break hid every line up to the next one
    world, store, _, _ = env
    store.put(B, b"# B\n\ntail line\n", local=False)
    for head, lost in ((b"- never run the migration on the primary\n",
                        "- never run the migration on the primary"),   # a list, not a mapping
                       (b"Rule: back up first\nthen migrate\n",
                        "Rule: back up first then migrate")):          # not YAML at all
        store.put(A, b"---\n" + head + b"---\n\ntail line\n")
        [it] = _succ_plan(store, world, [A], {A: B})
        assert it["uncontained"] == [lost]


def test_a_short_block_is_held_only_by_an_equal_block(env):
    # as a substring, one word is held by any mention; and a one-word sentence ("Never.",
    # "No.") recurs by chance, so even standing whole in a longer block it is not held
    world, store, _, _ = env
    store.put(A, b"# A\n\nNever.\n\n- 30 s\n")
    store.put(B, b"# B\n\nWe measured. Never. Retry. 30 s\n", local=False)
    [it] = _succ_plan(store, world, [A], {A: B})
    assert it["uncontained"] == ["Never.", "- 30 s"]
    store.put(B, b"# B\n\nNever.\n\n* 30 s\n", local=False)  # equal blocks, another list marker
    [it] = _succ_plan(store, world, [A], {A: B})
    assert it["action"] == "delete"


def test_a_block_is_held_only_inside_one_block_of_the_successor(env):
    world, store, _, _ = env
    store.put(A, b"# A\n\nalpha beta gamma delta\n")
    store.put(B, b"# B\n\nBefore. alpha beta\n\ngamma delta\n", local=False)
    [it] = _succ_plan(store, world, [A], {A: B})
    assert it["uncontained"] == ["alpha beta gamma delta"]


@pytest.mark.parametrize("successor, held", [
    (b"- use the cache for reads", True),
    (b"Measured. use the cache for reads", True),         # after a closed sentence, to the end
    (b"use the cache for reads. It halves p50.", True),  # the successor closes it with a stop
    (b"Do not use the cache for reads.", False),
    (b"You must never, ever use the cache for reads when warm.", False),
    (b"Don\xe2\x80\x99t use the cache for reads when warm.", False),
    (b"It no longer pays to use the cache for reads when warm.", False),
    (b"Rule one: use the cache for reads when warm.", False),
    (b"Do not.\nThen use the cache for reads when warm.", False),
    (b"use the cache for reads only when warm.", False),  # a qualifier after it (reviewer C)
    (b"Asked twice. use the cache for reads?", False),    # a question does not close it
])
def test_a_block_inside_a_longer_sentence_of_the_successor_is_not_held(env, successor, held):
    world, store, _, _ = env
    store.put(A, b"# A\n\n- use the cache for reads\n")
    store.put(B, b"# B\n\n" + successor + b"\n", local=False)
    [it] = _succ_plan(store, world, [A], {A: B})
    assert (it["action"] == "delete") is held


@pytest.mark.parametrize("block, successor, held", [
    (b"Use the cache for reads.", b"Measured twice. Use the cache for reads. It halves p50.", True),
    # a sentence beside it is the successor's own: the block's sentence is still carried
    (b"Use the cache for reads.", b"Use the cache for reads. That was wrong.", True),
    (b"Use the cache for reads.", b"Old note: Use the cache for reads. Re-measured: true. "
                                  b"Use the cache for reads.", True),
    (b"Use the cache for reads.", b"He said \xe2\x80\x9cno.\xe2\x80\x9d Use the cache for reads.", True),
    (b"Use the cache for reads (see g-1.)", b"Use the cache for reads (see g-1.) It halves p50.", True),
    # reviewer C's retractions, and the cost: a label before it
    (b"Use the cache for reads.", b"Avoid this: Use the cache for reads.", False),
    (b"Use the cache for reads.", b"Deprecated guidance: Use the cache for reads.", False),
    (b"Use the cache for reads.", b"WRONG, removed Use the cache for reads.", False),
    (b"Use the cache for reads.", b"This is NOT valid; Use the cache for reads.", False),
    (b"Use the cache for reads.", b"Stop and Use the cache for reads.", False),
    (b"Use the cache for reads.", b"Rule: Use the cache for reads.", False),
    # measured 2026-10-23 on the restored twins: a correction appended in the same sentence
    (b"- zero rivals ship it (as of April) - source: g-1",
     b"- zero rivals ship it (as of April) - source: g-1 [CORRECTED: one shipped it in Sept]", False),
])
def test_a_sentence_is_held_where_it_stands_whole_in_a_successor_block(env, block, successor, held):
    world, store, _, _ = env
    store.put(A, b"# A\n\n" + block + b"\n")
    store.put(B, b"# B\n\n" + successor + b"\n", local=False)
    [it] = _succ_plan(store, world, [A], {A: B})
    assert (it["action"] == "delete") is held


def test_a_heading_of_three_or_more_words_is_a_block_of_its_own(env):
    # a heading can carry a rule; a two-word one is a section label (reviewer C)
    world, store, _, _ = env
    store.put(A, b"# A\n\n## Never run the migration on the primary host\n\nbody text here\n\n"
                 b"## Two words\n")
    store.put(B, b"# B\n\nbody text here\n", local=False)
    [it] = _succ_plan(store, world, [A], {A: B})
    assert it["uncontained"] == ["## Never run the migration on the primary host"]
    store.put(B, b"# B\n\n### Never run the migration on the primary host ###\n\nbody text here\n",
              local=False)
    [it] = _succ_plan(store, world, [A], {A: B})
    assert it["action"] == "delete"


def test_canon_refs_reads_every_spelling_the_fixer_writes():
    moves = {"knowledge/tree/a/n.md": "knowledge/tree/b/n.md",
             "knowledge/tree/x.md": "knowledge/archive/x.md"}
    text = ("`a/n.md` `world/knowledge/tree/a/n.md` `b/n.md` `world/knowledge/tree/b/n.md` "
            "`x.md` `world/knowledge/archive/x.md` `a/n.md.bak` `other.md` a/n.md")
    assert wd.canon_refs(text, moves) == ("`world/knowledge/tree/b/n.md` " * 4
                                          + "`world/knowledge/archive/x.md` " * 2
                                          + "`a/n.md.bak` `other.md` a/n.md")
    assert wd.canon_refs(text, {}) == text


def test_a_moved_copy_whose_refs_were_repointed_still_holds_the_old_node(env):
    # tree-inbound-ref-fix rewrites refs inside the moved copy too, so the store copy the
    # check reads may differ from the old node in exactly those refs
    world, store, _, _ = env
    kid, new_kid = "knowledge/tree/a/kid.md", "knowledge/tree/b/kid.md"
    old = (b"# A\n\nSee `a/kid.md` for the details.\n\nAnd `world/knowledge/tree/a/kid.md` too.\n\n"
           b"Not `c.md`, though.\n")
    store.put(A, old)
    store.put(B, old.replace(b"`a/kid.md`", b"`b/kid.md`").replace(b"tree/a/kid", b"tree/b/kid"),
              local=False)
    [it] = _succ_plan(store, world, [A], {A: B, kid: new_kid})
    assert it["action"] == "delete"
    [it] = _succ_plan(store, world, [A], {A: B})    # control: without the kid's move
    assert it["uncontained"] == ["See `a/kid.md` for the details.",
                                 "And `world/knowledge/tree/a/kid.md` too."]


# --- the bytes are read again just before each delete ------------------------------
def test_a_file_whose_store_bytes_changed_after_the_plan_is_kept_and_its_row_lifted(env):
    world, store, archive, events = env
    store.put(A, b"A")
    store.put(B, b"B")
    items = _plan(store, world, [A, B])
    store.put(A, b"a newer push", local=False)  # a peer pushed after the plan read A
    receipt = _apply(items, store, archive)
    assert receipt["failures"] == [A] and store.read(A)[0] == b"a newer push" and store.gone(B)
    assert f"delete:{A}" not in events and f"delete:{B}" in events
    rows = store.read_record()
    newest = wd._deletion_record.newest(rows)
    [deleted] = [r for r in rows if r["path"] == A and r["op"] == "delete"]
    lift = newest[A]
    assert (lift["op"], lift["content"], lift["restores"]) == ("restore", "new", deleted["id"])
    assert lift["ts"] > deleted["ts"] and newest[B]["op"] == "delete"
    files = {f["path"]: f for f in receipt["files"]}
    assert files[A]["kept"] == lift["id"] and files[A]["gone"] is False and "kept" not in files[B]


def test_a_local_copy_edited_after_the_plan_is_kept(env):
    world, store, archive, events = env
    store.put(A, b"A")
    items = _plan(store, world, [A])
    (world / A).write_bytes(b"an unpushed edit")
    receipt = _apply(items, store, archive)
    assert receipt["failures"] == [A] and (world / A).read_bytes() == b"an unpushed edit"
    assert f"delete:{A}" not in events and store.read(A)


def test_the_planned_version_skips_the_read_and_a_same_bytes_push_still_deletes(env):
    world, store, archive, _ = env
    store.put(A, b"A")
    store.put(B, b"B")
    items = _plan(store, world, [A, B])  # the fake reads every object at version v1
    versions = {A: "v1", B: "v2"}       # B was pushed again since: the same bytes, a new version
    reads, real_head, real_read = [], store.head, store.read
    store.head = lambda rel: dict(real_head(rel), VersionId=versions[rel])
    store.read = lambda rel: reads.append(rel) or real_read(rel)
    receipt = _apply(items, store, archive)
    assert receipt["failures"] == [] and store.gone(A) and store.gone(B) and reads == [B]


def test_a_lift_that_does_not_record_is_said_and_the_file_still_stays(env):
    world, store, archive, _ = env
    store.put(A, b"A")
    items = _plan(store, world, [A])
    store.put(A, b"newer", local=False)
    calls, out = [], []

    def append(rows):
        calls.append(rows)
        if len(calls) > 1:
            raise OSError("store unreachable")  # the delete rows land, the lift does not
        store.append_rows(rows)

    receipt = wd.apply_plan(items, store=store, archive=archive, append_rows=append,
                            stamp="20261022T000000Z", reason="t", goal="g-x", successors={},
                            by="t@box", sid="s", allow_cited=None, log=out.append)
    assert receipt["failures"] == [A] and store.read(A)[0] == b"newer"
    assert any(m.startswith("LIFT FAILED: OSError") for m in out)
    assert any(m.startswith(f"NOT LIFTED {A}") and "--restore" in m for m in out)


# --- a reason per path, and a restore that stops says so ----------------------------
def _stub_delete_main(monkeypatch, tmp_path, world, store):
    be = types.SimpleNamespace(s3=object(), bucket="b", s3_endpoint_url="http://store",
                               _customer_prefix=lambda: "c/", env_id="e")
    for name, mod in {
        "storage_backend": types.SimpleNamespace(_bootstrap_env_defaults=lambda: None,
                                                 get_backend=lambda: be),
        "_paths": types.SimpleNamespace(PROJECT_ROOT=str(tmp_path), WORLD_DIR=str(world)),
        "cold_snapshot": types.SimpleNamespace(
            resolve_cold_target=lambda env: {"mode": "pinned"},
            target_line=lambda t: "[target] mode=pinned", build_cold_backend=lambda t: be),
        "tree": types.SimpleNamespace(read_tree=lambda: {"nodes": {}},
                                      _iter_body_md_refs=lambda nodes: []),
    }.items():
        monkeypatch.setitem(sys.modules, name, mod)
    monkeypatch.setattr(wd, "LiveStore", lambda be, root: store)
    monkeypatch.setattr(wd, "citing_files", lambda *a, **k: [])


def test_a_from_file_row_carries_its_own_reason_and_the_flag_covers_only_positionals(
        env, tmp_path, monkeypatch, capsys):
    world, store, _, _ = env
    _stub_delete_main(monkeypatch, tmp_path, world, store)
    c = "knowledge/tree/c.md"
    store.put(A, b"A")
    store.put(B, b"B")
    store.put(c, b"# C\nsomething else\n", local=False)
    rows = tmp_path / "rows.jsonl"
    rows.write_text(json.dumps({"path": A, "successor": c, "allow_uncontained": "a template tombstone"})
                    + "\n" + json.dumps({"path": B, "successor": c}) + "\n", encoding="utf-8")
    assert wd.main(["--from-file", str(rows), "--reason", "t"]) == wd.EXIT_REFUSED
    out = capsys.readouterr().out
    assert f"DELETE  {A}" in out and f"REFUSE  {B}" in out   # A's reason does not cover B
    with pytest.raises(SystemExit):
        wd.main(["--from-file", str(rows), "--reason", "t", "--allow-uncontained", "all of them"])
    for row, said in (({"path": A, "successor": c, "allow_uncontained": True}, "must be a reason"),
                      ({"successor": c}, "names no path")):
        rows.write_text(json.dumps(row) + "\n", encoding="utf-8")
        assert wd.main(["--from-file", str(rows), "--reason", "t"]) == wd.EXIT_REFUSED
        assert said in capsys.readouterr().err


def test_a_bad_from_file_row_is_refused_before_the_fleet_check(env, tmp_path, monkeypatch, capsys):
    # reviewer C F8e: the fleet check can take 900 s, and a bad row is known at once; each
    # refusal names its row, and checks each field's shape, not only the row's (guard-4813)
    world, store, _, _ = env
    _stub_delete_main(monkeypatch, tmp_path, world, store)
    monkeypatch.setitem(sys.modules, "owncloud_sync",
                        types.SimpleNamespace(HONORS_DELETION_RECORD=True))
    asked = []
    monkeypatch.setattr(wd, "fleet_verdict", lambda: asked.append(1) or (False, "UNSAFE: test"))
    rows = tmp_path / "rows.jsonl"
    for line, said in (('{"path": "' + A + '", ', "is not JSON"),
                       ('{"path": 5}', "must be strings"),
                       ('{"path": "' + A + '", "successor": ["' + B + '"]}', "must be strings"),
                       (None, "No such file")):
        if line is None:
            rows.unlink()
        else:
            rows.write_text(line + "\n", encoding="utf-8")
        assert wd.main(["--from-file", str(rows), "--reason", "t", "--apply"]) == wd.EXIT_REFUSED
        err = capsys.readouterr().err
        assert said in err and (line is None or line in err) and asked == []
    rows.write_text(json.dumps({"path": A}) + "\n", encoding="utf-8")   # control: a good batch
    assert wd.main(["--from-file", str(rows), "--reason", "t", "--apply"]) == wd.EXIT_ENV
    assert asked == [1] and "UNSAFE: test" in capsys.readouterr().err


@pytest.mark.parametrize("wrote", [False, True])
def test_a_restore_that_stops_says_whether_it_wrote_its_row_and_exits_5(env, tmp_path, monkeypatch,
                                                                        capsys, wrote):
    # reviewer C F8f: "holds every row it wrote" was printed when it stopped before any write
    world, store, _, _ = env
    _stub_delete_main(monkeypatch, tmp_path, world, store)
    appended = []

    def stops(rel, *, append_rows, **k):
        if wrote:
            append_rows([{"id": "res-1"}])
        raise OSError("disk full")

    monkeypatch.setitem(sys.modules, "_fileops", types.SimpleNamespace(
        locked_append_jsonl_many=lambda path, rows: appended.append(rows)))
    monkeypatch.setitem(sys.modules, "_store_land", types.SimpleNamespace(land=None))
    monkeypatch.setattr(wd, "restore", stops)
    assert wd.main(["--restore", A, "--reason", "t", "--apply"]) == wd.EXIT_DELETE
    err = capsys.readouterr().err
    assert "RESTORE STOPPED: OSError: disk full" in err and "run the same command again" in err
    assert ("holds every row it wrote" in err) is wrote and ("It wrote nothing" in err) is not wrote
    assert appended == ([[{"id": "res-1"}]] if wrote else [])
