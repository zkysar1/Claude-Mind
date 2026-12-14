"""History-aware value redaction (): _history_redact + history.py redact.

A FAKE value is planted in a fixture .history store in every shape that defeats a
literal scan or an in-place edit, and the redaction must leave a store in which:
  * no restore yields the value, and no file under .history holds it;
  * every rewritten blob's name is the sha256 of its content;
  * every manifest that named an old hash names a new one;
  * every snapshot restores to the redacted bytes where it held the value and to
    exactly the bytes it held where it did not.
The fake is never a real credential; nothing here reads one.
"""

import gzip
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))

import _history_redact as hr  # noqa: E402
import _history_store as hs  # noqa: E402

FAKE = b"fake-secret-8f3a91c27d4e5b60a1c2d3e4f5061728"
MARK = hr.marker_for(FAKE)
OLD_NS = 1_700_000_000_000_000_000  # a distinctive mtime: rewritten manifests must keep it


@pytest.fixture(autouse=True)
def _empty_cache(monkeypatch):
    monkeypatch.setattr(hs, "_LAST_SAVED", {})


def _line(i, tag=b"base"):
    # high-entropy lines, so a one-line edit is a small delta against an incompressible file
    return b'{"id": "rec-%04d", "h": "%s", "tag": "%s"}\n' % (
        i, hashlib.sha256(b"%d%s" % (i, tag)).hexdigest().encode(), tag)


def _records(n=300, tag=b"base"):
    return b"".join(_line(i, tag) for i in range(n))


class Store:
    """A fixture store written through the real save(); remembers what each
    manifest was saved with, so a restore can be compared to the original bytes."""

    def __init__(self, base):
        self.base = base
        self.saved = {}  # (rel file, manifest name) -> content bytes
        self.tick = 0
        self.dropped = None

    def save(self, rel, content, *, summary="", anchor_interval=100):
        self.tick += 1
        ts = "2026-12-01T10-00-%02d.%06d" % (self.tick // 1000000 % 60, self.tick)
        path = hs.save(self.base / rel, content, self.base, agent="t", summary=summary,
                       anchor_interval=anchor_interval, timestamp=ts)
        self.saved[(rel, path.name)] = content
        return path

    def manifests(self):
        return hr._load_manifests(self.base / ".history")


def build(base):
    """The planted shapes, in one tracked file (data.jsonl) plus companions."""
    s = Store(base)
    secret_line = b'{"id": "x1", "note": "key=' + FAKE + b'"}\n'
    v0 = _records()
    s.save("data.jsonl", v0)                                      # full blob, clean
    v1 = v0 + secret_line
    s.save("data.jsonl", v1)                                      # delta that INSERTS the value
    v2 = v1 + b'{"id": "x2"}\n'
    s.save("data.jsonl", v2)                                      # delta chained on a tainted base
    v3 = v2 + b'{"id": "x3"}\n'
    s.save("data.jsonl", v3, anchor_interval=1)                   # FULL blob holding the value
    v4 = v3.replace(_line(10), _line(10, b"edited"))
    s.save("data.jsonl", v4)                                      # delta (edit) inheriting the value
    v5 = v4.replace(FAKE, MARK)
    s.save("data.jsonl", v5)                                      # clean, delta on a tainted base; equals redact(v4)
    v6 = v5 + b'{"id": "x6"}\n'
    s.save("data.jsonl", v6)                                      # clean, chain passes through tainted blob
    v7a = v6 + b"tail=" + FAKE[:20]
    s.save("data.jsonl", v7a)                                     # clean: only a PREFIX of the value
    v7 = v7a + FAKE[20:] + b"\n"
    s.save("data.jsonl", v7)                                      # value assembled across the delta boundary
    s.save("data.jsonl", v7, summary="added " + FAKE.decode())    # same bytes; the SUMMARY holds the value
    v8 = v7 + b'{"id": "x8"}\n'
    s.save("data.jsonl", v8)                                      # delta inheriting the assembled value
    s.save("shared.jsonl", v3)                                    # same content, another file: one shared blob
    clean = _records(120, b"clean")
    for k in range(4):
        s.save("clean.jsonl", clean + b'{"id": "c%d"}\n' % k)
    # a version a metadata-only vacuum already dropped: listed, no storage behind it
    gone = s.save("dropped.jsonl", b"dropped " + FAKE + b"\n")
    m = hs._read_manifest(gone)
    m["encoding"], m["base"] = "dropped", None
    hs._write_manifest(gone, m)
    hs._blob_path(base, m["hash"]).unlink()
    del s.saved[("dropped.jsonl", gone.name)]
    s.dropped = gone
    return s


def _orphans(s):
    """A value-holding blob and a clean blob that no manifest names."""
    for rel, content in (("gone.jsonl", b"gone " + FAKE + b"\n"), ("kept.jsonl", _records(40, b"orphan"))):
        path = s.save(rel, content)
        path.unlink()
        del s.saved[(rel, path.name)]


def _walk_values(history_dir, needle):
    """Independent of the tool: every file under .history, decompressed, holding needle."""
    hits = []
    for root, _d, files in os.walk(history_dir):
        for name in files:
            data = (Path(root) / name).read_bytes()
            if name.endswith(".gz"):
                data = gzip.decompress(data)
            if needle in data:
                hits.append(Path(root) / name)
    return hits


def _expected(content):
    return content.replace(FAKE, MARK)


def _assert_store_consistent(base):
    """What vacuum's reachability and every later save rely on: each manifest names
    a version with exactly ONE unit, the one it records, never itself, and a chain
    length that is never below the real depth."""
    blobs, patches = hr._scan_units(base)

    def depth(h):
        return 0 if h in blobs else depth(patches[h][0]) + 1

    for _p, m in hr._load_manifests(base / ".history"):
        if m["encoding"] == "dropped":
            continue
        h = m["hash"]
        if m["encoding"] == "full":
            assert h in blobs and h not in patches and m["base"] is None, h
        else:
            assert h not in blobs and patches.get(h) == [m["base"]], (h, m["base"], patches.get(h))
            assert m["base"] != h
        assert m["chain_length"] >= depth(h), (h, m["chain_length"], depth(h))


@pytest.fixture(params=["lines", "splice"])
def store(request, tmp_path, monkeypatch):
    """The same store, once with line-diff deltas and once with splice deltas."""
    if request.param == "splice":
        monkeypatch.setattr(hs, "DEFAULT_FULL_BLOB_MAX_SIZE", 4096)
    s = build(tmp_path)
    _orphans(s)
    return s


def test_fixture_holds_the_shapes_the_redaction_must_handle(store):
    """The planted store really has a value-holding full blob, a delta whose
    patch writes the value, a delta that only inherits it, and one that
    assembles it across the boundary: more snapshots restore the value than
    any file holds it."""
    history = store.base / ".history"
    encodings = [m["encoding"] for p, m in store.manifests() if p.parent.name == "data.jsonl"]
    assert encodings.count("full") >= 2 and encodings.count("delta") >= 6, encodings
    assert _walk_values(history / "blobs", FAKE), "no full blob holds the value"
    assert _walk_values(history / "patches", FAKE), "no patch writes the value"
    holding = sum(1 for c in store.saved.values() if FAKE in c)
    assert holding > len(_walk_values(history, FAKE)), (
        "the planted chain must hold more snapshots than a literal scan can see")
    seen = 0
    for p, m in store.manifests():
        content = store.saved.get((p.parent.relative_to(history / "snapshots").as_posix(), p.name))
        if content is None or FAKE not in content or m["encoding"] != "delta":
            continue
        patch = gzip.decompress(hs._patch_path(store.base, m["hash"], m["base"]).read_bytes())
        if FAKE not in patch and FAKE not in hs._resolve_chain(m["base"], store.base):
            seen += 1  # holds the value; neither its patch nor its base does
    assert seen >= 1, "no snapshot assembles the value across its patch boundary"


def test_dry_run_counts_and_changes_nothing(store):
    before = _tree_digest(store.base / ".history")
    report = hr.redact_store(store.base, FAKE, list_names=True)
    assert report["mode"] == "dry-run" and report["ok"] is True
    b = report["before"]
    assert b["snapshots_with_value"] == sum(1 for c in store.saved.values() if FAKE in c)
    assert b["versions_with_value_full"] >= 1 and b["versions_with_value_delta"] >= 4
    assert b["versions_to_rebase"] >= 1
    assert b["files_with_value"] >= 1
    assert _tree_digest(store.base / ".history") == before, "a dry run wrote something"
    assert len(report["snapshot_names"]) == b["snapshots_with_value"]


def _tree_digest(root):
    out = hashlib.sha256()
    for path in sorted(Path(root).rglob("*")):
        if path.is_file():
            out.update(str(path.relative_to(root)).encode())
            out.update(path.read_bytes())
    return out.hexdigest()


def test_apply_removes_every_copy_and_keeps_every_other_snapshot_exact(store):
    for p, m in store.manifests():
        os.utime(p, ns=(OLD_NS, OLD_NS))
    old_hash = {(p.parent.relative_to(store.base / ".history" / "snapshots").as_posix(), p.name): m["hash"]
                for p, m in store.manifests() if m["encoding"] != "dropped"}
    old_blob_names = {p.name for p in (store.base / ".history" / "blobs").rglob("*.gz")}
    report = hr.redact_store(store.base, FAKE, apply=True)
    assert report["ok"] is True, report
    assert report["after"]["snapshots_with_value"] == 0
    assert report["after"]["files_with_value"] == 0
    assert report["after"]["hash_mismatches"] == 0

    # 0 restores yield the value, through the store's own read path
    # every snapshot restores to the redacted bytes where it held the value, else unchanged
    for (rel, name), content in store.saved.items():
        restored = hs.restore(store.base / rel, name, store.base)
        assert FAKE not in restored, (rel, name)
        assert restored == _expected(content), (rel, name)
    # no file under .history holds the value (a decompressing scan, written independently)
    assert _walk_values(store.base / ".history", FAKE) == []
    # each blob's name is the sha256 of its content; each patch rebuilds to its target
    for blob in (store.base / ".history" / "blobs").rglob("*.gz"):
        assert hashlib.sha256(gzip.decompress(blob.read_bytes())).hexdigest() == blob.parent.name + blob.name[:-3]
    for key, m in ((k, m) for k, m in [((p.parent.name, p.name), m) for p, m in store.manifests()]):
        if m["encoding"] in ("full", "delta"):
            assert hashlib.sha256(hs._resolve_chain(m["hash"], store.base)).hexdigest() == m["hash"]
    # every manifest that named an old hash names a new one; a clean one is untouched
    for p, m in store.manifests():
        if m["encoding"] == "dropped":
            continue
        key = (p.parent.relative_to(store.base / ".history" / "snapshots").as_posix(), p.name)
        content = store.saved[key]
        if FAKE in content:
            assert m["hash"] != old_hash[key]
            assert m["hash"] == hashlib.sha256(_expected(content)).hexdigest()
            assert m["size_bytes"] == len(_expected(content))
        else:
            assert m["hash"] == old_hash[key]
        assert p.stat().st_mtime_ns == OLD_NS, "retention reads manifest mtime"
        if "summary" in m and m["summary"]:
            assert FAKE.decode() not in m["summary"]
    # the old value-holding blobs are gone, and the redacted ones are not duplicates
    assert not (old_blob_names & {p.name for p in (store.base / ".history" / "blobs").rglob("*.gz")}
                & {hashlib.sha256(store.saved[("data.jsonl", n)]).hexdigest()[2:] + ".gz"
                   for (r, n) in store.saved if r == "data.jsonl" and FAKE in store.saved[(r, n)]})
    _assert_store_consistent(store.base)


def test_clean_file_is_left_byte_for_byte(store):
    manifests = {p: p.read_bytes() for p, _m in store.manifests() if p.parent.name == "clean.jsonl"}
    units = {p: p.read_bytes() for p in (store.base / ".history").rglob("*.gz")
             if FAKE not in gzip.decompress(p.read_bytes())}
    hr.redact_store(store.base, FAKE, apply=True)
    for p, data in manifests.items():
        assert p.read_bytes() == data
    clean_units_left = [p for p in units if p.exists()]
    assert clean_units_left, "the clean store disappeared"
    for p in clean_units_left:
        assert p.read_bytes() == units[p]


def test_a_second_run_finds_nothing_and_writes_nothing(store):
    hr.redact_store(store.base, FAKE, apply=True)
    after_first = _tree_digest(store.base / ".history")
    again = hr.redact_store(store.base, FAKE, apply=True)
    assert again["ok"] is True
    assert again["before"]["snapshots_with_value"] == 0
    assert again["rewrite"]["manifests_rewritten"] == 0 and again["rewrite"]["files_deleted"] == 0
    assert _tree_digest(store.base / ".history") == after_first


def test_the_unreferenced_value_blob_is_deleted_and_the_clean_orphan_is_not(store):
    assert hr.redact_store(store.base, FAKE, apply=True)["ok"] is True
    swept = hs.vacuum(store.base, dry_run=True)
    assert swept["blobs_deleted"] == 1 and swept["patches_deleted"] == 0, (
        "exactly the clean orphan is left for vacuum; the rewrite left no other loose unit")


def test_a_later_save_builds_on_the_redacted_store(store):
    hr.redact_store(store.base, FAKE, apply=True)
    newest = max(store.manifests(), key=lambda pm: pm[0].name if pm[0].parent.name == "data.jsonl" else "")[0]
    content = _expected(store.saved[("data.jsonl", newest.name)]) + b'{"id": "after"}\n'
    path = hs.save(store.base / "data.jsonl", content, store.base, agent="t",
                   timestamp="2026-12-02T10-00-00.000000")
    assert hs.restore(store.base / "data.jsonl", path.name, store.base) == content
    assert hr.redact_store(store.base, FAKE)["before"]["snapshots_with_value"] == 0
    _assert_store_consistent(store.base)


def test_the_resolver_agrees_with_the_store_on_every_version(store):
    r = hr._Resolver(store.base, FAKE, 1 << 28)
    for _p, m in store.manifests():
        if m["encoding"] in ("full", "delta"):
            assert r.content(m["hash"]) == hs._resolve_chain(m["hash"], store.base)


def test_a_failed_verification_rolls_the_manifests_back_and_deletes_nothing(store, monkeypatch):
    before = _tree_digest(store.base / ".history" / "snapshots")
    real = hr._census
    calls = []

    def lying(resolver, manifests, **kw):
        stats = real(resolver, manifests, **kw)
        calls.append(kw.get("only") is not None)
        if kw.get("only") is not None:
            stats["with_value"] = 1  # the pre-delete verification sees a copy
        return stats

    monkeypatch.setattr(hr, "_census", lying)
    with pytest.raises(hr.RedactionError, match="rolled back"):
        hr.redact_store(store.base, FAKE, apply=True)
    assert _tree_digest(store.base / ".history" / "snapshots") == before
    monkeypatch.undo()
    # the originals are all still there: every snapshot still restores to what was saved
    for (rel, name), content in store.saved.items():
        assert hs.restore(store.base / rel, name, store.base) == content


def test_a_wrong_new_unit_is_refused_before_any_manifest_changes(store, monkeypatch):
    before = _tree_digest(store.base / ".history" / "snapshots")
    monkeypatch.setattr(hr, "_check_unit_on_disk",
                        lambda *a, **k: (_ for _ in ()).throw(hr.RedactionError("forced")))
    with pytest.raises(hr.RedactionError, match="forced"):
        hr.redact_store(store.base, FAKE, apply=True)
    assert _tree_digest(store.base / ".history" / "snapshots") == before


@pytest.mark.parametrize("value, why", [
    (b"short", "shorter"), (b"x" * 5000, "longer"), (b"line\nbreak-value-0123456789", "line break"),
    (b"<redacted:len=17>", "marker"), ("abc".encode() * 3, "shorter"),
])
def test_unsafe_values_are_refused(tmp_path, value, why):
    with pytest.raises(hr.RedactionError):
        hr.redact_store(tmp_path, value)


def test_value_from_stdin_drops_one_line_break_only():
    assert hr.value_from_stdin(FAKE + b"\n") == FAKE
    assert hr.value_from_stdin(FAKE + b"\r\n") == FAKE
    with pytest.raises(hr.RedactionError):
        hr.value_from_stdin(FAKE + b"\n\n")


def test_leak_guard_flags_any_twelve_byte_window():
    assert hr.output_is_safe("nothing here", FAKE)
    assert not hr.output_is_safe("x " + FAKE[7:19].decode() + " y", FAKE)
    assert hr.output_is_safe("x " + FAKE[7:18].decode() + " y", FAKE)


def test_a_missing_store_is_reported_not_an_error(tmp_path):
    assert hr.redact_store(tmp_path, FAKE, apply=True)["store"] == "absent"


def test_a_corrupt_manifest_stops_the_run(store):
    bad = next(p for p, m in store.manifests() if p.parent.name == "clean.jsonl")
    bad.write_text("hash: " + "0" * 64 + "\nencoding: bogus\n", encoding="utf-8")
    with pytest.raises(hr.RedactionError, match="corrupt"):
        hr.redact_store(store.base, FAKE, apply=True)


def test_the_cli_reads_the_value_from_stdin_only_and_never_prints_it(store):
    cli = [sys.executable, "-B", str(SCRIPTS / "history.py"), "redact", "--base-dir", str(store.base)]
    dry = subprocess.run(cli, input=FAKE + b"\n", capture_output=True, timeout=300)
    assert dry.returncode == 0, dry.stderr.decode()
    assert FAKE not in dry.stdout + dry.stderr and FAKE[7:19] not in dry.stdout + dry.stderr
    assert b"snapshots_with_value: " in dry.stdout and b"mode: dry-run" in dry.stdout
    done = subprocess.run(cli + ["--apply"], input=FAKE + b"\n", capture_output=True, timeout=300)
    assert done.returncode == 0, done.stderr.decode()
    assert FAKE not in done.stdout + done.stderr and FAKE[7:19] not in done.stdout + done.stderr
    assert b"ok: True" in done.stdout
    assert _walk_values(store.base / ".history", FAKE) == []


def test_the_cli_refuses_a_terminal_and_a_bad_value(store):
    bad = subprocess.run([sys.executable, "-B", str(SCRIPTS / "history.py"), "redact",
                          "--base-dir", str(store.base)], input=b"short\n", capture_output=True, timeout=120)
    assert bad.returncode == 2 and b"shorter" in bad.stderr


def test_a_dropped_manifest_is_counted_and_left_alone(store):
    before = store.dropped.read_bytes()
    report = hr.redact_store(store.base, FAKE, apply=True)
    assert report["manifests"]["dropped"] == 1 and report["ok"] is True
    assert store.dropped.read_bytes() == before


def _resolver_case(store):
    p, m = [(p, m) for p, m in store.manifests() if p.parent.name == "clean.jsonl"
            and m["encoding"] == "delta"][-1]
    return m["hash"], store.saved[("clean.jsonl", p.name)]


def test_the_resolver_skips_a_bad_candidate_patch_as_the_store_does(store):
    """Two extra patches for one version, both sorting before the real one: a
    base that does not exist, and a base whose patch rebuilds the WRONG bytes.
    Only the sha256 check on a multi-patch target tells them from the real one."""
    target, content = _resolver_case(store)
    missing, odd = "0" * 64, "0" * 63 + "1"
    hs._atomic_write_bytes(hs._blob_path(store.base, odd), hs._gzip_bytes(b"unrelated\n"))
    wrong = hs._encode_suffix(b"unrelated\n", b"unrelated\nmore\n")
    hs._atomic_write_bytes(hs._patch_path(store.base, target, odd), wrong)
    hs._atomic_write_bytes(hs._patch_path(store.base, target, missing), wrong)
    assert hs._resolve_chain(target, store.base) == content
    assert hr._Resolver(store.base, FAKE, 1 << 28).content(target) == content


def test_a_version_that_does_not_rebuild_to_its_hash_is_refused(store):
    """A tainted delta whose patch was swapped for another valid one rebuilds to
    bytes that do not hash to its name: the rewrite refuses rather than store
    redacted copies of the wrong content."""
    victim = next(m for p, m in store.manifests() if p.parent.name == "data.jsonl"
                  and m["encoding"] == "delta" and FAKE in store.saved[("data.jsonl", p.name)]
                  and FAKE in hs._resolve_chain(m["base"], store.base))  # it inherits the value
    base_bytes = hs._resolve_chain(victim["base"], store.base)
    path = hs._patch_path(store.base, victim["hash"], victim["base"])
    path.write_bytes(hs._encode_suffix(base_bytes, base_bytes + b"tampered\n"))
    before = _tree_digest(store.base / ".history" / "snapshots")
    with pytest.raises(hr.RedactionError, match="does not rebuild"):
        hr.redact_store(store.base, FAKE, apply=True)
    assert _tree_digest(store.base / ".history" / "snapshots") == before


def test_an_unrestorable_snapshot_is_counted_not_hidden(store):
    p, m = [(p, m) for p, m in store.manifests() if p.parent.name == "clean.jsonl"
            and m["encoding"] == "delta"][-1]
    hs._patch_path(store.base, m["hash"], m["base"]).unlink()
    dry = hr.redact_store(store.base, FAKE)
    assert dry["before"]["snapshots_unrestorable"] == 1
    done = hr.redact_store(store.base, FAKE, apply=True)
    assert done["ok"] is True and done["after"]["snapshots_unrestorable"] == 1
    assert done["after"]["snapshots_with_value"] == 0


def test_a_failing_manifest_write_restores_the_manifests_already_swapped(store, monkeypatch):
    before = _tree_digest(store.base / ".history" / "snapshots")
    real, calls = hs._write_manifest, {"n": 0}

    def flaky(path, data):
        calls["n"] += 1
        if calls["n"] == 3:
            raise OSError("disk full")
        return real(path, data)

    monkeypatch.setattr(hs, "_write_manifest", flaky)
    with pytest.raises(OSError, match="disk full"):
        hr.redact_store(store.base, FAKE, apply=True)
    assert calls["n"] == 3
    assert _tree_digest(store.base / ".history" / "snapshots") == before


def test_a_save_racing_the_swap_keeps_the_old_files_and_reports_it(store, monkeypatch):
    """A writer that read the newest manifest before the swap lands a manifest on an
    OLD version afterwards: nothing may be deleted, and the run is not ok."""
    victim, = [p for p, m in store.manifests() if p.parent.name == "data.jsonl"
               and m["encoding"] == "delta" and FAKE in store.saved[("data.jsonl", p.name)]][:1]
    text = victim.read_bytes()
    real = hr._swap_manifests

    def racing(changes):
        journal = real(changes)
        (victim.parent / "2026-12-01T10-59-59.000000_late.yaml").write_bytes(text)
        return journal

    monkeypatch.setattr(hr, "_swap_manifests", racing)
    report = hr.redact_store(store.base, FAKE, apply=True)
    assert report["ok"] is False
    assert report["rewrite"]["manifests_still_naming_old_versions"] >= 1
    assert report["rewrite"]["files_deleted"] == 0
    assert report["after"]["snapshots_with_value"] >= 1


def test_a_value_in_a_file_the_store_does_not_manage_is_reported_never_ignored(store):
    legacy = store.base / ".history" / "aspirations.jsonl" / "2026-01-01T00-00-00_t.jsonl.gz"
    legacy.parent.mkdir(parents=True)
    legacy.write_bytes(gzip.compress(b"legacy " + FAKE + b"\n"))
    dry = hr.redact_store(store.base, FAKE)
    done = hr.redact_store(store.base, FAKE, apply=True)
    assert done["ok"] is False and done["after"]["files_with_value"] == 1
    assert dry["before"]["files_with_value"] == done["before"]["files_with_value"]
    assert legacy.exists(), "a file the store does not own is reported, not rewritten"


def test_a_manifest_naming_a_tainted_base_is_rebased_to_the_unit_in_use():
    a, b, c = "a" * 64, "b" * 64, "c" * 64
    m = {"hash": a, "encoding": "delta", "base": b, "size_bytes": 5, "agent": "t",
         "summary": "", "timestamp": "x", "chain_length": 2}
    (path, nm), = hr._manifest_changes([(Path("p.yaml"), m)], {b}, set(), {},
                                       {a: {"kind": "delta", "base": c, "depth": 1}}, {}, FAKE)
    assert nm["base"] == c and nm["chain_length"] == 1 and nm["hash"] == a


# --- round 3: mutation-proof survivors and the CLI's own exit paths -------------

def test_leak_guard_covers_the_first_and_the_last_window():
    assert not hr.output_is_safe("x " + FAKE[:12].decode() + " y", FAKE)
    assert not hr.output_is_safe("x " + FAKE[-12:].decode() + " y", FAKE)


def test_a_value_with_a_quote_and_a_backslash_is_found_in_patch_text(tmp_path):
    """A patch is JSON text, so a value holding a quote or a backslash sits in it
    escaped: the scan must look for that spelling too."""
    odd = b'fake"secret\\8f3a91c27d4e5b60a1c2'
    escaped = json.dumps(odd.decode())[1:-1].encode()
    assert escaped != odd
    s = Store(tmp_path)
    v0 = _records()
    s.save("odd.jsonl", v0)
    s.save("odd.jsonl", v0 + b"note=" + odd + b"\n")              # a delta whose patch writes it
    history = tmp_path / ".history"
    assert not _walk_values(history / "patches", odd)             # a literal scan reads 0 ...
    assert _walk_values(history / "patches", escaped)             # ... the patch holds the escaped spelling
    dry = hr.redact_store(tmp_path, odd)
    assert dry["before"]["snapshots_with_value"] == 1
    assert dry["before"]["files_with_value"] == 1
    done = hr.redact_store(tmp_path, odd, apply=True)
    assert done["ok"] and done["after"]["files_with_value"] == 0
    assert not _walk_values(history, odd) and not _walk_values(history, escaped)


def test_a_replacement_that_joins_into_a_new_copy_is_replaced_again():
    """A value that begins with its own marker: replacing it can leave a new copy."""
    probe = b"<redacted:len=23>abcdef"
    marker = hr.marker_for(probe)
    assert len(probe) == 23 and marker == b"<redacted:len=23>"
    assert hr.check_value(probe) == probe                          # a legal value
    assert hr._redact_bytes(probe + b"abcdef", probe, marker) == marker
    with pytest.raises(hr.RedactionError, match="survives"):
        hr._redact_bytes(probe + b"abcdef" * 10, probe, marker)


def _cli_in_process(monkeypatch, capsys, base, *, stdin=FAKE + b"\n", apply=False, tty=False):
    """history.py's cmd_redact run in this process, so a stage it calls can be swapped."""
    import argparse
    import io

    import history as hcli

    class _Stdin:
        buffer = io.BytesIO(stdin)

        def isatty(self):
            return tty

    monkeypatch.setattr(sys, "stdin", _Stdin())
    ns = argparse.Namespace(base_dir=[str(base)], apply=apply, list=False, cache_mb=64)
    with pytest.raises(SystemExit) as ex:
        hcli.cmd_redact(ns)
    seen = capsys.readouterr()
    return ex.value.code, seen.out, seen.err


def test_the_cli_withholds_output_that_would_carry_the_value(store, monkeypatch, capsys):
    monkeypatch.setattr(hr, "format_report", lambda report: "leaked " + FAKE.decode())
    code, out, err = _cli_in_process(monkeypatch, capsys, store.base)
    assert code == 9 and "LEAK GUARD TRIPPED" in err
    assert FAKE.decode() not in out + err


def test_the_cli_exit_code_says_when_a_copy_remains_or_the_store_is_unsafe(store, monkeypatch, capsys):
    real = hr.redact_store
    monkeypatch.setattr(hr, "redact_store", lambda *a, **k: dict(real(*a, **k), ok=False))
    code, out, err = _cli_in_process(monkeypatch, capsys, store.base, apply=True)
    assert code == 3 and "ok: False" in out

    def refuse(*a, **k):
        raise hr.RedactionError("refused for the test")

    monkeypatch.setattr(hr, "redact_store", refuse)
    code, out, err = _cli_in_process(monkeypatch, capsys, store.base)
    assert code == 4 and "refused for the test" in out


def test_the_cli_refuses_a_terminal_for_the_value(store, monkeypatch, capsys):
    code, out, err = _cli_in_process(monkeypatch, capsys, store.base, tty=True)
    assert code == 2 and "stdin only" in err and not out


def test_a_dry_run_through_the_cli_writes_nothing(store, monkeypatch, capsys):
    before = _tree_digest(store.base / ".history")
    code, out, err = _cli_in_process(monkeypatch, capsys, store.base)
    assert code == 0 and "mode: dry-run" in out and FAKE.decode() not in out
    assert _tree_digest(store.base / ".history") == before
