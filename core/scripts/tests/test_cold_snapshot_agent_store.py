"""Pins for the agent-store half of cold_snapshot.py ( step 2b).

The snapshot used to read every agent file from the LOCAL disk. Under own-cloud
that file is a cache, and for an agent the ticking box does not run it is a cache
nothing refreshes. Measured 2026-12-02 against the real 2026-12-01T21:48Z
snapshot: the agent the ticking box runs held the newest store version of every
file checked; three other agents were 2.3 to 3.3 h behind, one 20.7 h behind, and
one aspirations file matched none of 169 store versions. After the owner takes
the loop-written stores out of git (step 4) that lag stops being hours and
becomes forever, so the snapshot has to copy the STORE.

What each test pins, so a green suite cannot hide the property it exists for:

  1. agents/ is FIRST in the archive (a restore of two agents streamed 98.5
     percent of the 4.8 GB archive when they came last);
  2. agent archive files are archived by default, and world/meta's are not;
  3. a file whose local copy is the store's is not fetched (the listing decides:
     about 2 percent of agent files differ, so the daily cost stays a listing);
  4. a stale, diverged or missing local copy is replaced by the store's bytes, a
     local copy that EXTENDS the store's is kept (unpushed appends), and a file
     the store does not hold is archived from local;
  5. a store failure never drops a file and never passes silently: a failed read
     keeps the local copy and says so, a failed listing degrades to the local
     walk and is named in the notes;
  6. the manifest and the tarball describe the same bytes, and the receipt says
     where each agent file came from;
  7. a key the store lists and yields no bytes for is NAMED in the receipt and left
     out: never an error when its reader serves no copy (84 of 8,740 on the live
     store are machine-local keys it reads the LOCAL file for), and never a quiet
     pass when the read FAILED (that reads degraded);
  8. a .gz file is archived as the file, not as its gunzipped contents (the reader
     gunzips every body that starts with the gzip magic).
"""

import gzip
import hashlib
import io
import json
import sys
import tarfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import cold_snapshot as cs  # noqa: E402
import storage_backend  # noqa: E402


class _NoSuchKey(Exception):
    """What the raw client raises for an absent key."""
    response = {"Error": {"Code": "NoSuchKey"}}


class _StoreBackend:
    """A backend WITH a listing. `objects` maps an absolute path to the bytes the
    store holds; `fetched` records every path read through the authoritative
    reader and `raw_fetched` every key read raw. Like the real reader it gunzips a
    body that starts with the gzip magic and serves no copy of an `unserved` key (a
    machine-local path: the real reader reads the LOCAL file for those)."""

    bucket = "live-bkt"

    def __init__(self, objects=None, listing_error=None, unreadable=(), unserved=()):
        self.objects = {str(k): v for k, v in (objects or {}).items()}
        self.listing_error = listing_error
        self.unreadable = {str(p) for p in unreadable}
        self.unserved = {str(p) for p in unserved}
        self.fetched = []
        self.raw_fetched = []
        self.s3 = self  # the raw client is this object

    def list_objects(self, path):
        if self.listing_error is not None:
            raise self.listing_error
        # POSIX forms, as the real list_objects returns them: str(path) holds backslashes on Windows.
        base = Path(path).as_posix().rstrip("/") + "/"
        return [(Path(k).as_posix()[len(base):], '"%s"' % hashlib.md5(v).hexdigest(), len(v))
                for k, v in sorted(self.objects.items()) if Path(k).as_posix().startswith(base)]

    def read_authoritative_bytes(self, path):
        self.fetched.append(str(path))
        if str(path) in self.unreadable:
            raise RuntimeError("store unreachable")
        if str(path) in self.unserved or str(path) not in self.objects:
            raise FileNotFoundError(str(path))
        body = self.objects[str(path)]
        return gzip.decompress(body) if body[:2] == b"\x1f\x8b" else body

    def _s3_key(self, path):
        return str(path)

    def get_object(self, Bucket, Key):
        self.raw_fetched.append(Key)
        if Key in self.unreadable:
            raise RuntimeError("store unreachable")
        if Key not in self.objects:
            raise _NoSuchKey()
        return {"Body": io.BytesIO(self.objects[Key])}


def _serve(monkeypatch, backend):
    monkeypatch.setattr(storage_backend, "get_backend", lambda: backend)
    return backend


@pytest.fixture
def fleet(tmp_path, monkeypatch):
    """One agent dir and a world dir; the default backend has NO listing."""
    agents, world = tmp_path / "agents", tmp_path / "world"
    (agents / "alpha").mkdir(parents=True)
    world.mkdir()
    monkeypatch.setattr(cs, "WORLD_DIR", world)
    monkeypatch.setattr(cs, "META_DIR", tmp_path / "nonexistent-meta")
    monkeypatch.setattr(cs, "AGENTS_DIR", agents)
    _serve(monkeypatch, object())
    return agents / "alpha", world


def _entry(entries, path):
    return next(e for e in entries if e["path"] == path)


def _tar(blob):
    with tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz") as tar:
        members = tar.getmembers()
        return [m.name for m in members], {m.name: tar.extractfile(m).read() for m in members}


def _sha(data):
    return hashlib.sha256(data).hexdigest()


# --- 1. order is recovery time ---------------------------------------------

def test_agent_dirs_come_first_in_the_archive(fleet):
    alpha, world = fleet
    (alpha / "self.md").write_text("identity", encoding="utf-8")
    (world / "aspirations.jsonl").write_text("{}\n", encoding="utf-8")
    assert [p for _, p in cs._roots()] == ["agents/alpha", "world", "meta"]
    names, _ = _tar(cs.build_snapshot()[2])
    assert names == ["agents/alpha/self.md", "world/aspirations.jsonl"]


# --- 2. agent archives are class (ii) stores --------------------------------

def test_agent_archives_are_archived_by_default_and_world_archives_are_not(fleet):
    alpha, world = fleet
    for name in ("experience-archive.jsonl", "capture-evictions-archive.jsonl",
                 "aspirations.jsonl"):
        (alpha / name).write_text("{}\n", encoding="utf-8")
    (alpha / "experience").mkdir()
    # a NOTE whose name carries an archive marker as a substring: it is an
    # experience record, not a rolled-off tail
    (alpha / "experience" / "note-gate-firings.md").write_text("n", encoding="utf-8")
    (world / "changelog-archive.jsonl").write_text("{}\n", encoding="utf-8")
    (world / "aspirations.jsonl").write_text("{}\n", encoding="utf-8")
    expected = {
        "agents/alpha/experience-archive.jsonl",
        "agents/alpha/capture-evictions-archive.jsonl",
        "agents/alpha/aspirations.jsonl",
        "agents/alpha/experience/note-gate-firings.md",
        "world/aspirations.jsonl",
    }
    assert {e["path"] for e in cs.build_manifest()[0]} == expected
    names, _ = _tar(cs.build_snapshot()[2])
    assert set(names) == expected, "the tarball walk must agree with the manifest walk"
    widened = {e["path"] for e in cs.build_manifest(include_archives=True)[0]}
    assert "world/changelog-archive.jsonl" in widened


# --- 3 and 4. the store decides ---------------------------------------------

def test_a_local_copy_equal_to_the_store_is_not_fetched(fleet, monkeypatch):
    alpha, _ = fleet
    (alpha / "aspirations.jsonl").write_bytes(b"one\n")
    be = _serve(monkeypatch, _StoreBackend({alpha / "aspirations.jsonl": b"one\n"}))
    entries, _ = cs.build_manifest()
    assert be.fetched == []
    assert set(_entry(entries, "agents/alpha/aspirations.jsonl")) == {"path", "bytes", "sha256"}


def test_a_stale_local_copy_is_replaced_by_the_store_bytes(fleet, monkeypatch):
    alpha, _ = fleet
    (alpha / "journal.jsonl").write_bytes(b"1\n")
    newer = b"1\n2\n"
    _serve(monkeypatch, _StoreBackend({alpha / "journal.jsonl": newer}))
    entries, _, blob = cs.build_snapshot()
    e = _entry(entries, "agents/alpha/journal.jsonl")
    assert e["source"] == "store" and e["sha256"] == _sha(newer)
    assert _tar(blob)[1]["agents/alpha/journal.jsonl"] == newer


def test_local_appends_the_store_does_not_have_yet_are_kept(fleet, monkeypatch):
    alpha, _ = fleet
    local = b"1\n2\n"
    (alpha / "journal.jsonl").write_bytes(local)
    _serve(monkeypatch, _StoreBackend({alpha / "journal.jsonl": b"1\n"}))
    e = _entry(cs.build_manifest()[0], "agents/alpha/journal.jsonl")
    assert e["source"] == "local-ahead" and e["sha256"] == _sha(local)


def test_a_diverged_local_copy_loses_to_the_store(fleet, monkeypatch):
    alpha, _ = fleet
    (alpha / "aspirations.jsonl").write_bytes(b"aaa\n")
    _serve(monkeypatch, _StoreBackend({alpha / "aspirations.jsonl": b"bbb\n"}))
    e = _entry(cs.build_manifest()[0], "agents/alpha/aspirations.jsonl")
    assert e["source"] == "store" and e["sha256"] == _sha(b"bbb\n")


def test_a_file_only_the_store_holds_is_archived(fleet, monkeypatch):
    alpha, _ = fleet
    held = b"records\n"
    _serve(monkeypatch, _StoreBackend({alpha / "experience.jsonl": held}))
    entries, _, blob = cs.build_snapshot()
    e = _entry(entries, "agents/alpha/experience.jsonl")
    assert e["source"] == "store"
    assert _tar(blob)[1]["agents/alpha/experience.jsonl"] == held


def test_a_file_the_store_does_not_hold_is_archived_from_local(fleet, monkeypatch):
    alpha, _ = fleet
    (alpha / "self.md").write_bytes(b"s")
    (alpha / "changelog.jsonl").write_bytes(b"c\n")  # machine-local: never in the store
    _serve(monkeypatch, _StoreBackend({alpha / "self.md": b"s"}))
    entries, _ = cs.build_manifest()
    e = _entry(entries, "agents/alpha/changelog.jsonl")
    assert e["source"] == "local-only" and e["sha256"] == _sha(b"c\n")


def test_store_keys_pass_the_same_filter_as_files(fleet, monkeypatch):
    alpha, _ = fleet
    _serve(monkeypatch, _StoreBackend({
        alpha / "temp" / "x.log": b"t",
        alpha / ".history" / "h": b"h",
        alpha / "state.tmp": b"t",
        alpha / "self.md": b"s",
    }))
    assert {e["path"] for e in cs.build_manifest()[0]} == {"agents/alpha/self.md"}


# --- 5. a store failure is never silent and never drops a file ----------------

def test_a_failing_store_read_keeps_the_local_copy_and_says_so(fleet, monkeypatch):
    alpha, _ = fleet
    path = alpha / "journal.jsonl"
    path.write_bytes(b"old\n")
    _serve(monkeypatch, _StoreBackend({path: b"new\n"}, unreadable=[path]))
    entries, _ = cs.build_manifest()
    e = _entry(entries, "agents/alpha/journal.jsonl")
    assert e["source"] == "local-fallback" and e["sha256"] == _sha(b"old\n")
    assert cs._agent_source_counts(entries) == {"local-fallback": 1}


def test_an_object_that_vanishes_after_the_listing_is_archived_from_local(fleet, monkeypatch):
    """A key listed and then gone when fetched (deleted in between) is the store
    saying it holds nothing: the local copy is the only one, and it is kept."""
    alpha, _ = fleet
    path = alpha / "journal.jsonl"
    path.write_bytes(b"local\n")

    class _Vanishing(_StoreBackend):
        def read_authoritative_bytes(self, p):
            raise FileNotFoundError(str(p))

    _serve(monkeypatch, _Vanishing({path: b"gone\n"}))
    e = _entry(cs.build_manifest()[0], "agents/alpha/journal.jsonl")
    assert e["source"] == "local-only" and e["sha256"] == _sha(b"local\n")


def test_a_failing_listing_degrades_to_the_local_walk_and_is_reported(fleet, monkeypatch):
    alpha, _ = fleet
    (alpha / "self.md").write_bytes(b"s\n")
    _serve(monkeypatch, _StoreBackend(listing_error=RuntimeError("denied")))
    notes = {}
    entries, _ = cs.build_manifest(notes=notes)
    assert [e["path"] for e in entries] == ["agents/alpha/self.md"]
    assert "source" not in entries[0]
    assert "RuntimeError: denied" in notes["agent_store_errors"]["agents/alpha"]


def test_a_store_key_its_reader_serves_nothing_for_is_named_and_not_an_error(fleet, monkeypatch):
    """The store lists machine-local session keys that the backend's own reader
    will not serve. They are not store data, so they are named and left out; as
    errors they would make the warning that reports a real gap fire every day."""
    alpha, _ = fleet
    ghost, real = alpha / "session" / "runner-token", alpha / "journal.jsonl"
    _serve(monkeypatch, _StoreBackend({ghost: b"stale\n", real: b"j\n"}, unserved=[ghost]))
    notes = {}
    entries, _ = cs.build_manifest(notes=notes)
    assert [e["path"] for e in entries] == ["agents/alpha/journal.jsonl"]
    assert notes["store_skipped"] == [
        {"path": "agents/alpha/session/runner-token", "why": "store-unserved"}]


def test_a_store_only_file_that_fails_to_read_is_named_failed(fleet, monkeypatch):
    alpha, _ = fleet
    path = alpha / "journal.jsonl"
    _serve(monkeypatch, _StoreBackend({path: b"x"}, unreadable=[path]))
    notes = {}
    entries, _ = cs.build_manifest(notes=notes)
    assert entries == []
    assert notes["store_skipped"] == [
        {"path": "agents/alpha/journal.jsonl", "why": "store-failed"}]


def test_the_tarball_walk_skips_and_names_the_same_keys(fleet, monkeypatch):
    alpha, _ = fleet
    ghost, real = alpha / "session" / "runner-token", alpha / "journal.jsonl"
    _serve(monkeypatch, _StoreBackend({ghost: b"stale\n", real: b"j\n"}, unserved=[ghost]))
    notes = {}
    entries, _, blob = cs.build_snapshot(notes=notes)
    assert _tar(blob)[0] == ["agents/alpha/journal.jsonl"]
    assert [e["path"] for e in entries] == ["agents/alpha/journal.jsonl"]
    assert [s["why"] for s in notes["store_skipped"]] == ["store-unserved"]


def test_a_backend_without_a_listing_changes_nothing(fleet):
    alpha, _ = fleet
    (alpha / "self.md").write_bytes(b"s\n")
    entries, _ = cs.build_manifest()
    assert entries == [{"path": "agents/alpha/self.md", "bytes": 2, "sha256": _sha(b"s\n")}]


# --- 6. one walk, one set of bytes, and a receipt that says where they came from

def test_manifest_and_tarball_hold_the_same_bytes_for_store_sourced_files(fleet, monkeypatch):
    alpha, _ = fleet
    (alpha / "same.jsonl").write_bytes(b"s\n")
    (alpha / "stale.jsonl").write_bytes(b"1\n")
    (alpha / "ahead.jsonl").write_bytes(b"1\n2\n")
    _serve(monkeypatch, _StoreBackend({
        alpha / "same.jsonl": b"s\n",
        alpha / "stale.jsonl": b"1\n2\n3\n",
        alpha / "ahead.jsonl": b"1\n",
        alpha / "only.jsonl": b"o\n",
    }))
    entries, _, blob = cs.build_snapshot()
    _, members = _tar(blob)
    assert {e["path"] for e in entries} == set(members)
    for e in entries:
        assert _sha(members[e["path"]]) == e["sha256"], e["path"]
    assert cs._agent_source_counts(entries) == {
        "same": 1, "store": 2, "local-ahead": 1}


def _run_main(monkeypatch, capsys):
    """Run main() against a fake cold target. Returns (rc, result, stderr, puts)."""
    monkeypatch.setattr(cs, "resolve_cold_target", lambda env: {
        "mode": "pinned", "endpoint": cs.AWS_REGIONAL, "bucket": "cold-bkt",
        "live_bucket": "live-bkt", "live_endpoint": "", "backend": "own-cloud",
        "reason": "test"})
    puts = {}

    class _S3:
        def upload_fileobj(self, body, bucket, key):
            puts["archive_len"] = len(body.read())

        def put_object(self, Bucket, Key, Body):
            puts[Key.rsplit("/", 1)[-1]] = Body

        def head_object(self, Bucket, Key):
            return {"ContentLength": puts["archive_len"]}

    class _Cold:
        s3 = _S3()
        bucket = "cold-bkt"
        env_id = "env"

        def _customer_prefix(self):
            return "cust/"

    monkeypatch.setattr(cs, "build_cold_backend", lambda target: _Cold())
    monkeypatch.setattr(sys, "argv", ["cold_snapshot.py", "--output", "json"])
    rc = cs.main()
    out, err = capsys.readouterr()
    return rc, json.loads(out), err, puts


def test_main_receipt_names_where_each_agent_file_came_from(fleet, monkeypatch, capsys):
    alpha, _ = fleet
    (alpha / "journal.jsonl").write_bytes(b"1\n")
    _serve(monkeypatch, _StoreBackend({alpha / "journal.jsonl": b"1\n2\n"}))
    rc, result, err, puts = _run_main(monkeypatch, capsys)
    assert rc == 0 and result["verdict"] == "ok"
    assert result["agent_sources"] == {"store": 1}
    receipt = json.loads(puts["receipt.json"])
    assert receipt["agent_sources"] == {"store": 1}
    assert receipt["agent_store_errors"] == {}
    assert receipt["manifest"][0]["source"] == "store"
    assert any("agents/, then meta/, then world/" in line for line in receipt["restore"])


def test_a_degraded_snapshot_still_lands_but_does_not_read_ok(fleet, monkeypatch, capsys):
    """A listing that failed means agent files came from a local copy that can be
    hours behind the store. The archive is still uploaded (a stale snapshot beats
    none), but the verdict stops reading ok, so the tick files an Investigate."""
    alpha, _ = fleet
    (alpha / "self.md").write_bytes(b"s\n")
    _serve(monkeypatch, _StoreBackend(listing_error=RuntimeError("denied")))
    rc, result, err, puts = _run_main(monkeypatch, capsys)
    assert rc == 1 and result["verdict"] == "degraded-agent-stores"
    assert result["verified"] is True and "receipt.json" in puts
    # landed whole with a warning: degraded.json, never verified.json, so the prune
    # keeps it only as the copy of a month that has no clean one
    assert "verified.json" not in puts
    assert json.loads(puts["degraded.json"])["verdict"] == "degraded-agent-stores"
    assert result["agent_store_errors"] == {"agents/alpha": "RuntimeError: denied"}
    assert "[cold-snapshot] DEGRADED" in err


def test_a_failed_agent_read_also_reads_degraded(fleet, monkeypatch, capsys):
    alpha, _ = fleet
    path = alpha / "journal.jsonl"
    path.write_bytes(b"old\n")
    _serve(monkeypatch, _StoreBackend({path: b"new\n"}, unreadable=[path]))
    rc, result, err, puts = _run_main(monkeypatch, capsys)
    assert rc == 1 and result["verdict"] == "degraded-agent-stores"
    assert result["agent_sources"] == {"local-fallback": 1}


def test_emit_names_the_sources_and_warns_on_a_fallback(capsys):
    cs._emit({"verdict": "ok", "files": 3, "source_bytes": 10, "unreadable": 0,
              "agent_sources": {"same": 1, "local-fallback": 2},
              "agent_store_errors": {"agents/alpha": "RuntimeError: denied"}},
             "text", [])
    out = capsys.readouterr()[0]
    assert "agent files by source: local-fallback=2, same=1" in out
    assert "WARNING agent store listing failed" in out
    assert "WARNING 2 agent file(s) could not be read from the store" in out


def test_emit_names_skipped_keys_and_warns_only_for_a_failed_read(capsys):
    base = {"verdict": "ok", "files": 3, "source_bytes": 10, "unreadable": 0}
    cs._emit({**base, "store_skipped": {"store-unserved": 3}}, "text", [])
    quiet = capsys.readouterr()[0]
    assert "store-listed agent keys not archived: store-unserved=3" in quiet
    assert "WARNING" not in quiet
    cs._emit({**base, "store_skipped": {"store-unserved": 3, "store-failed": 1}}, "text", [])
    loud = capsys.readouterr()[0]
    assert "not archived: store-failed=1, store-unserved=3" in loud
    assert "WARNING 1 store-only agent file(s) could not be read from the store" in loud


def test_main_names_skipped_keys_and_still_reads_ok_when_the_store_serves_none(
        fleet, monkeypatch, capsys):
    alpha, _ = fleet
    ghost = alpha / "session" / "runner-token"
    (alpha / "self.md").write_bytes(b"s\n")
    _serve(monkeypatch, _StoreBackend({ghost: b"stale"}, unserved=[ghost]))
    rc, result, err, puts = _run_main(monkeypatch, capsys)
    assert rc == 0 and result["verdict"] == "ok" and result["unreadable"] == 0
    assert result["store_skipped"] == {"store-unserved": 1}
    assert json.loads(puts["receipt.json"])["store_skipped"] == [
        {"path": "agents/alpha/session/runner-token", "why": "store-unserved"}]
    assert "DEGRADED" not in err


def test_a_store_only_file_that_could_not_be_read_reads_degraded(fleet, monkeypatch, capsys):
    alpha, _ = fleet
    path = alpha / "journal.jsonl"
    _serve(monkeypatch, _StoreBackend({path: b"x"}, unreadable=[path]))
    rc, result, err, puts = _run_main(monkeypatch, capsys)
    assert rc == 1 and result["verdict"] == "degraded-agent-stores"
    assert result["store_skipped"] == {"store-failed": 1}
    assert "1 store-only file(s) could not be read" in err


# --- 8. a .gz file is stored as its own bytes -------------------------------

@pytest.mark.parametrize("name", ["module-health.yaml.gz", "snapshot.tgz", "UPPER.GZ"])
def test_a_gz_file_only_the_store_holds_is_archived_as_the_file(fleet, monkeypatch, name):
    """The reader gunzips any body with the gzip magic, so the same read returns
    the CONTENTS of a .gz file (measured: 396,346 bytes of text for a 46,101-byte
    archive). The archive has to hold the file."""
    alpha, _ = fleet
    path = alpha / "experience" / "exp-1" / name
    body = gzip.compress(b"module: health\n" * 50)
    backend = _serve(monkeypatch, _StoreBackend({path: body}))
    e = _entry(cs.build_manifest()[0], "agents/alpha/experience/exp-1/" + name)
    assert e["source"] == "store" and e["bytes"] == len(body) and e["sha256"] == _sha(body)
    assert backend.fetched == [] and backend.raw_fetched == [str(path)]


def test_a_stale_gz_file_is_replaced_by_the_stores_bytes_not_their_contents(fleet, monkeypatch):
    alpha, _ = fleet
    path = alpha / "archive.tar.gz"
    path.write_bytes(gzip.compress(b"old"))
    new = gzip.compress(b"new, and longer")
    _serve(monkeypatch, _StoreBackend({path: new}))
    e = _entry(cs.build_manifest()[0], "agents/alpha/archive.tar.gz")
    assert e["source"] == "store" and e["sha256"] == _sha(new)


def test_a_gz_object_deleted_after_the_listing_reads_as_absent(fleet, monkeypatch):
    """A raw get answers a vanished key with a client error, not FileNotFoundError."""
    alpha, _ = fleet
    path = alpha / "a.gz"

    class _Gone(_StoreBackend):
        def get_object(self, Bucket, Key):
            raise _NoSuchKey()

    _serve(monkeypatch, _Gone({path: b"x"}))
    notes = {}
    assert cs.build_manifest(notes=notes)[0] == []
    assert [s["why"] for s in notes["store_skipped"]] == ["store-unserved"]
    path.write_bytes(b"local")
    assert _entry(cs.build_manifest()[0], "agents/alpha/a.gz")["source"] == "local-only"


# --- : the walk never enters skipped dirs and names what it cannot list ---

def _walk_that_cannot_list(monkeypatch, top_name, bad):
    import os
    real = os.walk

    def fake(top, onerror=None, **kw):
        if onerror and Path(top).name == top_name:
            onerror(OSError(36, "File name too long", str(bad)))
        yield from real(top, onerror=onerror, **kw)
    monkeypatch.setattr(cs.os, "walk", fake)


def test_the_walk_never_enters_a_skipped_directory(fleet, monkeypatch):
    import os
    alpha, _ = fleet
    (alpha / "temp" / "deep").mkdir(parents=True)
    (alpha / "temp" / "deep" / "x.md").write_bytes(b"x")
    (alpha / "self.md").write_bytes(b"s\n")
    seen = []
    real = os.walk

    def spy(top, **kw):
        for dirpath, dirnames, files in real(top, **kw):
            seen.append(dirpath)
            yield dirpath, dirnames, files
    monkeypatch.setattr(cs.os, "walk", spy)
    rels = [rel for _, rel in cs._iter_precious(alpha, True)]
    assert rels == ["self.md"] and not any("temp" in d for d in seen)


def test_an_unlistable_directory_is_named_and_without_a_gap_list_it_raises(fleet, monkeypatch):
    alpha, _ = fleet
    (alpha / "self.md").write_bytes(b"s\n")
    _walk_that_cannot_list(monkeypatch, alpha.name, alpha / "zz" / "dd")
    gaps = []
    assert [r for _, r in cs._iter_precious(alpha, True, gaps=gaps)] == ["self.md"]
    assert gaps == [{"path": "zz/dd", "why": "OSError"}]
    with pytest.raises(OSError):
        list(cs._iter_precious(alpha, True))


def test_an_unlistable_directory_lands_the_archive_and_reads_degraded(fleet, monkeypatch, capsys):
    alpha, _ = fleet
    (alpha / "self.md").write_bytes(b"s\n")
    _serve(monkeypatch, _StoreBackend())
    _walk_that_cannot_list(monkeypatch, alpha.name, alpha / "zz" / "dd")
    rc, result, err, puts = _run_main(monkeypatch, capsys)
    assert rc == 1 and result["verdict"] == "degraded-unlisted-dirs"
    assert result["verified"] is True and result["unlisted_dirs"] == ["zz/dd"]
    assert "receipt.json" in puts
    assert "verified.json" not in puts
    assert json.loads(puts["degraded.json"])["verdict"] == "degraded-unlisted-dirs"
