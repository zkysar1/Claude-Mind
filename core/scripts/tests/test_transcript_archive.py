"""transcript_archive.py — hermetic unit tests (, 2026-09-03).

Nothing here touches S3, the real home directory, or the live harness trees:
`harnesses()` is monkeypatched onto tmp_path fixtures and every destination is
a LocalDestination under tmp_path. The one thing deliberately NOT stubbed is
the archive->index->restore round trip, because byte-identity is the whole
product and a mocked destination would assert nothing about it.

Run: STORAGE_BACKEND=local python -m pytest core/scripts/tests/test_transcript_archive.py -q
"""
import hashlib
import importlib.util
import json
import os
import sys
import types
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPT_DIR))


def load_mod():
    spec = importlib.util.spec_from_file_location(
        "transcript_archive", SCRIPT_DIR / "transcript_archive.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


TA = load_mod()


@pytest.fixture
def dest(tmp_path):
    return TA.LocalDestination(tmp_path / "archive", None)


def _tree(root: Path, files: dict) -> Path:
    for rel, body in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(body if isinstance(body, bytes) else body.encode("utf-8"))
    return root


@pytest.fixture
def live(tmp_path, monkeypatch):
    """Two fake harnesses: nested (claude-code shape) and flat (zak-code shape)."""
    a = _tree(tmp_path / "h_nested", {
        "proj-one/aaa.jsonl": '{"t":1}\n',
        "proj-one/subagents/bbb.jsonl": '{"t":2}\n',
        "proj-two/ccc.jsonl": '{"t":3}\n',
        "proj-two/notes.txt": "ignored, wrong glob",
    })
    b = _tree(tmp_path / "h_flat", {"ddd.jsonl": '{"t":4}\n'})
    monkeypatch.setattr(TA, "harnesses", lambda: [
        TA.Harness("nested", [tmp_path / "missing-root", a], "*.jsonl"),
        TA.Harness("flat", [b], "*.jsonl"),
    ])
    return a, b


# ── the safety invariant: transcripts must never reach git ──────────────────

def test_local_destination_refuses_root_inside_project_root(tmp_path):
    proj = tmp_path / "repo"
    (proj / "sub").mkdir(parents=True)
    with pytest.raises(SystemExit) as e:
        TA.LocalDestination(proj / "sub" / "archive", proj)
    assert "INSIDE the repo working tree" in str(e.value)


def test_local_destination_allows_root_outside_project_root(tmp_path):
    proj = tmp_path / "repo"
    proj.mkdir()
    d = TA.LocalDestination(tmp_path / "outside", proj)
    assert d.name == "local"


# ── harness discovery ───────────────────────────────────────────────────────

def test_discover_first_existing_root_wins_and_glob_filters(live):
    a, _ = live
    hs = {h.name: h for h in TA.harnesses()}
    assert hs["nested"].root() == a, "a missing first root must fall through"
    rels = sorted(rel for _, rel in hs["nested"].discover())
    assert rels == ["proj-one/aaa.jsonl", "proj-one/subagents/bbb.jsonl",
                    "proj-two/ccc.jsonl"], "notes.txt must not match *.jsonl"


def test_discover_yields_nothing_when_no_root_exists(tmp_path):
    h = TA.Harness("gone", [tmp_path / "nope"], "*.jsonl")
    assert h.root() is None and list(h.discover()) == []


def test_home_prefers_userprofile_over_msys_home(monkeypatch, tmp_path):
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "win"))
    monkeypatch.setenv("HOME", str(tmp_path / "msys"))
    assert TA._home() == tmp_path / "win"


# ── index integrity ─────────────────────────────────────────────────────────

def test_missing_index_is_empty_not_an_error(dest):
    idx = TA.load_index(dest, "BOX")
    assert idx["entries"] == {} and idx["machine"] == "BOX"


class _StoreError(Exception):
    """What the object store's client raises: the reason stands in ``response``."""

    def __init__(self, code):
        super().__init__(code)
        self.response = {"Error": {"Code": code}}


@pytest.mark.parametrize("code", ["NoSuchKey", "404"])
def test_an_index_the_store_does_not_have_is_empty(dest, monkeypatch, code):
    monkeypatch.setattr(dest, "get_bytes", lambda key: (_ for _ in ()).throw(_StoreError(code)))
    assert TA.load_index(dest, "BOX")["entries"] == {}


@pytest.mark.parametrize("err", [_StoreError("SlowDown"), _StoreError("AccessDenied"), ConnectionError("reset"),
                                 PermissionError("closed")], ids=["slow", "denied", "reset", "closed"])
def test_an_index_that_cannot_be_read_ends_the_run_and_stays_as_it_was(dest, live, tmp_path, capsys, monkeypatch, err):
    """: taken for empty, the save in the middle of the run would write over it."""
    monkeypatch.setattr(TA, "SAVE_INDEX_EVERY_S", 0)
    TA.do_archive(dest, "BOX", tmp_path / "t", None, False, True)
    held = dest.get_bytes(TA.index_key("BOX"))
    with monkeypatch.context() as away:
        away.setattr(dest, "get_bytes", lambda key: (_ for _ in ()).throw(err))
        with pytest.raises(SystemExit, match="could not be read"):
            TA.do_archive(dest, "BOX", tmp_path / "t", None, False, True)
    assert dest.get_bytes(TA.index_key("BOX")) == held


def test_corrupt_index_raises_never_reads_as_empty(dest, tmp_path):
    """An index that reads as empty would re-upload everything and call it success."""
    p = tmp_path / "archive" / TA.index_key("BOX")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("{not json", encoding="utf-8")
    with pytest.raises(SystemExit):
        TA.load_index(dest, "BOX")


def test_index_key_shape():
    assert TA.index_key("BOX") == "transcripts/BOX/_index.json"


def test_unchanged_requires_archived_at_size_and_mtime():
    cur = {"size": 10, "mtime": 100.0}
    assert TA._unchanged({"archived_at": "t", "size": 10, "mtime": 100.0}, cur)
    assert not TA._unchanged({"size": 10, "mtime": 100.0}, cur), "never archived"
    assert not TA._unchanged({"archived_at": "t", "size": 11, "mtime": 100.0}, cur)
    assert not TA._unchanged({"archived_at": "t", "size": 10, "mtime": 101.0}, cur)


# ── the round trip: archive -> index -> restore, byte-identical ─────────────

def test_archive_then_restore_is_byte_identical(dest, live, tmp_path, capsys):
    a, _ = live
    rc = TA.do_archive(dest, "BOX", tmp_path / "stage", None, False, True)
    assert rc == 0
    r = json.loads(capsys.readouterr().out)
    assert r["failed_count"] == 0 and r["archived_count"] == 4
    assert r["by_harness"] == {"nested": 3, "flat": 1}

    src = a / "proj-one" / "subagents" / "bbb.jsonl"
    out = tmp_path / "restored.jsonl"
    assert TA.do_restore(dest, "BOX", "nested/proj-one/subagents/bbb.jsonl", out) == 0
    assert out.read_bytes() == src.read_bytes()
    assert (hashlib.sha256(out.read_bytes()).hexdigest()
            == hashlib.sha256(src.read_bytes()).hexdigest())


def test_restore_of_unknown_key_refuses(dest, live, tmp_path, capsys):
    TA.do_archive(dest, "BOX", tmp_path / "stage", None, False, True)
    capsys.readouterr()
    with pytest.raises(SystemExit):
        TA.do_restore(dest, "BOX", "nested/nope.jsonl", tmp_path / "x")


def test_second_pass_skips_unchanged(dest, live, tmp_path, capsys):
    TA.do_archive(dest, "BOX", tmp_path / "stage", None, False, True)
    capsys.readouterr()
    TA.do_archive(dest, "BOX", tmp_path / "stage", None, False, True)
    r = json.loads(capsys.readouterr().out)
    assert r["archived_count"] == 0 and r["unchanged_skipped"] == 4


def test_appended_file_is_re_archived(dest, live, tmp_path, capsys):
    a, _ = live
    TA.do_archive(dest, "BOX", tmp_path / "stage", None, False, True)
    capsys.readouterr()
    p = a / "proj-two" / "ccc.jsonl"
    p.write_bytes(p.read_bytes() + b'{"t":5}\n')
    TA.do_archive(dest, "BOX", tmp_path / "stage", None, False, True)
    r = json.loads(capsys.readouterr().out)
    assert r["archived_count"] == 1 and r["unchanged_skipped"] == 3
    out = tmp_path / "re.jsonl"
    TA.do_restore(dest, "BOX", "nested/proj-two/ccc.jsonl", out)
    assert out.read_bytes() == p.read_bytes()


def test_dry_run_writes_no_objects(tmp_path, live, capsys):
    d = TA.LocalDestination(tmp_path / "arch-dry", None)
    TA.do_archive(d, "BOX", tmp_path / "stage", None, True, True)
    r = json.loads(capsys.readouterr().out)
    assert r["dry_run"] is True
    assert not (tmp_path / "arch-dry" / "transcripts").exists(), \
        "a dry run must not create the index, the blobs or the receipt"


# ── deletion detection: the archive is a RECORD OF WHAT EXISTED ─────────────

def test_deletion_is_detected_and_the_bytes_survive(dest, live, tmp_path, capsys):
    a, _ = live
    TA.do_archive(dest, "BOX", tmp_path / "stage", None, False, True)
    capsys.readouterr()
    victim = a / "proj-one" / "aaa.jsonl"
    body = victim.read_bytes()
    victim.unlink()

    TA.do_archive(dest, "BOX", tmp_path / "stage", None, False, True)
    r = json.loads(capsys.readouterr().out)
    assert r["newly_deleted_detected"] == 1
    assert "nested/proj-one/aaa.jsonl" in r["newly_deleted_sample"]
    assert r["index_total_entries"] == 4, "a deleted entry is retained, not dropped"

    out = tmp_path / "recovered.jsonl"
    assert TA.do_restore(dest, "BOX", "nested/proj-one/aaa.jsonl", out) == 0
    assert out.read_bytes() == body, "the whole point: deleted, still recoverable"


def test_deletion_is_reported_once_not_every_run(dest, live, tmp_path, capsys):
    a, _ = live
    TA.do_archive(dest, "BOX", tmp_path / "stage", None, False, True)
    (a / "proj-one" / "aaa.jsonl").unlink()
    TA.do_archive(dest, "BOX", tmp_path / "stage", None, False, True)
    capsys.readouterr()
    TA.do_archive(dest, "BOX", tmp_path / "stage", None, False, True)
    r = json.loads(capsys.readouterr().out)
    assert r["newly_deleted_detected"] == 0, "NEWLY deleted, not still-absent"


def test_a_file_that_is_back_is_no_longer_marked_deleted(dest, live, tmp_path, capsys):
    """A run by an older checkout of the same machine does not see a second settings folder and marks
    its records deleted; claude-space-reclaim.py takes no marked entry as archived."""
    a, _ = live
    TA.do_archive(dest, "BOX", tmp_path / "t", None, False, True)
    victim = a / "proj-two" / "ccc.jsonl"
    victim.rename(tmp_path / "away")
    TA.do_archive(dest, "BOX", tmp_path / "t", None, False, True)
    assert TA.load_index(dest, "BOX")["entries"]["nested/proj-two/ccc.jsonl"]["deleted_at"]
    (tmp_path / "away").rename(victim)
    capsys.readouterr()
    TA.do_archive(dest, "BOX", tmp_path / "t", None, False, True)
    assert json.loads(capsys.readouterr().out)["archived_count"] == 0  # unchanged: nothing is sent again
    assert TA.load_index(dest, "BOX")["entries"]["nested/proj-two/ccc.jsonl"]["deleted_at"] is None


# ── a run that is cut off keeps what it has sent () ──────────────

class _Cut(BaseException):
    """What the caller's time limit is to the run: nothing after it is executed."""


def _cut_after(monkeypatch, dest, files):
    real, sent = dest.put_stream, []

    def put_stream(fh, length, key, hashers=()):
        if len(sent) == files:
            raise _Cut()
        sent.append(key)
        return real(fh, length, key, hashers)

    monkeypatch.setattr(dest, "put_stream", put_stream)
    return sent


def test_a_run_that_is_cut_off_goes_on_where_it_stopped(dest, live, tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(TA, "SAVE_INDEX_EVERY_S", 0)
    with monkeypatch.context() as cut:
        first = _cut_after(cut, dest, 3)
        with pytest.raises(_Cut):
            TA.do_archive(dest, "BOX", tmp_path / "t", None, False, True)
    held = TA.load_index(dest, "BOX")["entries"]
    assert len(first) == len(held) == 3
    capsys.readouterr()
    TA.do_archive(dest, "BOX", tmp_path / "t", None, False, True)
    receipt = json.loads(capsys.readouterr().out)
    assert (receipt["archived_count"], receipt["unchanged_skipped"]) == (1, 3)
    assert receipt["index_total_entries"] == 4


def test_a_save_that_fails_in_the_middle_is_tried_again_after_the_next_file(dest, live, tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(TA, "SAVE_INDEX_EVERY_S", 0)
    tries, real = [], TA.save_index

    def save_index(*a):
        tries.append(len(a[2]["entries"]))
        if len(tries) == 1:
            raise ConnectionError("reset")
        return real(*a)

    monkeypatch.setattr(TA, "save_index", save_index)
    assert TA.do_archive(dest, "BOX", tmp_path / "t", None, False, True) == 0
    assert tries == [1, 2, 3, 4, 4]
    out = capsys.readouterr()
    assert json.loads(out.out)["archived_count"] == 4 and out.err.count("not saved yet") == 1


def test_a_short_run_saves_its_index_once(dest, live, tmp_path, capsys, monkeypatch):
    saves, real = [], TA.save_index
    monkeypatch.setattr(TA, "save_index", lambda *a: saves.append(1) or real(*a))
    TA.do_archive(dest, "BOX", tmp_path / "t", None, False, True)
    assert len(saves) == 1
    assert TA.SAVE_INDEX_EVERY_S * 3 <= 1800  # well inside housekeeping lane D's limit


# ── verify + the index listing's truncation tell ────────────────────────────

def test_verify_passes_on_a_healthy_archive(dest, live, tmp_path, capsys):
    TA.do_archive(dest, "BOX", tmp_path / "stage", None, False, True)
    capsys.readouterr()
    assert TA.do_verify(dest, "BOX", 0, True) == 0
    v = json.loads(capsys.readouterr().out)
    assert v["checked"] == 4 and v["ok"] == 4 and v["mismatched"] == 0


def test_verify_catches_a_corrupted_blob(dest, live, tmp_path, capsys):
    TA.do_archive(dest, "BOX", tmp_path / "stage", None, False, True)
    capsys.readouterr()
    blob = tmp_path / "archive" / "transcripts" / "BOX" / "flat" / "ddd.jsonl"
    blob.write_bytes(b"tampered")
    assert TA.do_verify(dest, "BOX", 0, True) != 0
    v = json.loads(capsys.readouterr().out)
    assert v["mismatched"] == 1


def test_index_listing_declares_when_it_truncates(dest, tmp_path, monkeypatch, capsys):
    """A grep over a silently-capped listing returns a clean, wrong absence."""
    idx = {"version": TA.INDEX_VERSION, "machine": "BOX", "updated_at": None,
           "entries": {"a/%04d.jsonl" % i: {"size": 1} for i in range(250)}}
    TA.save_index(dest, "BOX", idx, tmp_path / "stage")
    TA.do_index(dest, "BOX", None, False)
    out = json.loads(capsys.readouterr().out)
    assert out["count"] == 250
    assert out["keys_listed"] == 200 and out["keys_truncated"] is True
    assert len(out["keys"]) == 200


def test_index_listing_reports_no_truncation_when_complete(dest, live, tmp_path, capsys):
    TA.do_archive(dest, "BOX", tmp_path / "stage", None, False, True)
    capsys.readouterr()
    TA.do_index(dest, "BOX", None, False)
    out = json.loads(capsys.readouterr().out)
    assert out["keys_truncated"] is False and out["count"] == 4


# ── destination selection ───────────────────────────────────────────────────

def test_resolve_uses_local_when_no_backend(tmp_path, monkeypatch):
    monkeypatch.delenv("STORAGE_BACKEND", raising=False)
    monkeypatch.setenv("TRANSCRIPT_ARCHIVE_DIR", str(tmp_path / "elsewhere"))
    monkeypatch.setenv("MACHINE_ID", "PINNED")
    monkeypatch.setitem(sys.modules, "storage_backend", None)   # import raises
    d, machine = TA.resolve(tmp_path / "repo")
    assert d.name == "local" and machine == "PINNED"


def test_resolve_refuses_when_own_cloud_selected_but_unavailable(tmp_path, monkeypatch):
    monkeypatch.setenv("STORAGE_BACKEND", "own-cloud")
    monkeypatch.setitem(sys.modules, "storage_backend", None)
    with pytest.raises(SystemExit):
        TA.resolve(tmp_path / "repo")


# ── a transcript store of its own (TRANSCRIPT_S3_*, ) ──────────

_LIVE = {"STORAGE_S3_ENDPOINT_URL": "http://live:9000", "STORAGE_S3_BUCKET": "live-bucket"}
_TX = {"TRANSCRIPT_S3_ENDPOINT_URL": "http://tx:9100", "TRANSCRIPT_S3_BUCKET": "tx-bucket"}


@pytest.mark.parametrize("extra,mode", [
    ({}, "live"),
    ({"TRANSCRIPT_S3_ENDPOINT_URL": " ", "TRANSCRIPT_S3_BUCKET": ""}, "live"),
    (_TX, "dedicated"),
    # the same bucket NAME on another store is another store
    ({**_TX, "TRANSCRIPT_S3_BUCKET": "live-bucket"}, "dedicated"),
    ({"TRANSCRIPT_S3_ENDPOINT_URL": "http://tx:9100"}, "refused"),
    ({"TRANSCRIPT_S3_BUCKET": "tx-bucket"}, "refused"),
    ({"TRANSCRIPT_S3_ENDPOINT_URL": "http://live:9000/",
      "TRANSCRIPT_S3_BUCKET": "live-bucket"}, "refused"),
])
def test_transcript_store_is_all_or_nothing_and_never_the_live_store(extra, mode):
    store = TA.resolve_transcript_store({**_LIVE, **extra})
    assert store["mode"] == mode
    if mode == "refused":
        assert store["reason"]
    if mode == "dedicated":
        assert store["endpoint"] == "http://tx:9100"


def _own_cloud(monkeypatch, tx_env):
    """get_backend() selects own-cloud, and OwnCloudBackend.from_env records each
    env it is handed. The live env is pinned so a box's own values cannot steer it."""
    built = []
    live = types.SimpleNamespace(name="own-cloud", machine_id="BOX", s3="live-client",
                                 bucket="live-bucket", env_id="env")
    monkeypatch.setitem(sys.modules, "storage_backend",
                        types.SimpleNamespace(get_backend=lambda: live))

    def _from_env(env=None):
        built.append(dict(env))
        return types.SimpleNamespace(s3="tx-client", bucket=env["STORAGE_S3_BUCKET"],
                                     env_id="env")
    monkeypatch.setitem(sys.modules, "owncloud_backend", types.SimpleNamespace(
        OwnCloudBackend=types.SimpleNamespace(from_env=_from_env)))
    for k, v in _LIVE.items():
        monkeypatch.setenv(k, v)
    for k in _TX:
        monkeypatch.delenv(k, raising=False)
    for k, v in tx_env.items():
        monkeypatch.setenv(k, v)
    return built


def test_resolve_keeps_the_live_store_when_no_transcript_store_is_set(tmp_path, monkeypatch):
    built = _own_cloud(monkeypatch, {})
    d, machine = TA.resolve(tmp_path / "repo")
    assert (d.name, d.bucket, d.s3, machine) == ("own-cloud", "live-bucket", "live-client", "BOX")
    assert built == []


def test_resolve_writes_to_the_transcript_store_when_both_vars_are_set(tmp_path, monkeypatch):
    built = _own_cloud(monkeypatch, _TX)
    d, machine = TA.resolve(tmp_path / "repo")
    assert (d.bucket, d.s3, machine) == ("tx-bucket", "tx-client", "BOX")
    assert d.describe() == f"s3://{d.bucket}/env/transcripts"
    assert (built[0]["STORAGE_S3_ENDPOINT_URL"], built[0]["STORAGE_S3_BUCKET"]) == \
        ("http://tx:9100", "tx-bucket")
    # an overlaid COPY: the process env the live backend was built from is untouched
    assert (os.environ["STORAGE_S3_ENDPOINT_URL"], os.environ["STORAGE_S3_BUCKET"]) == \
        ("http://live:9000", "live-bucket")


@pytest.mark.parametrize("half", [{"TRANSCRIPT_S3_ENDPOINT_URL": "http://tx:9100"},
                                  {"TRANSCRIPT_S3_BUCKET": "tx-bucket"}])
def test_resolve_refuses_half_a_transcript_store(tmp_path, monkeypatch, half):
    built = _own_cloud(monkeypatch, half)
    with pytest.raises(SystemExit, match="set both"):
        TA.resolve(tmp_path / "repo")
    assert built == []


def test_receipt_is_written_beside_the_archive(dest, live, tmp_path, capsys):
    TA.do_archive(dest, "BOX", tmp_path / "stage", None, False, True)
    capsys.readouterr()
    rec = list((tmp_path / "archive" / "transcripts" / "BOX" / "receipts").glob("RECEIPT-*.json"))
    assert len(rec) == 1, "archive-before-delete step 6: RECEIPT.* at the top level"
    assert json.loads(rec[0].read_text(encoding="utf-8"))["archived_count"] == 4


# ── append-only segments () ────────────────────────────────────────

def _run(dest, tmp_path, capsys):
    TA.do_archive(dest, "BOX", tmp_path / "stage", None, False, True)
    return json.loads(capsys.readouterr().out)


def _entry(dest, k):
    return TA.load_index(dest, "BOX")["entries"][k]


def test_a_grown_file_uploads_only_its_growth_and_restores_whole(dest, live, tmp_path, capsys):
    """The goal's outcome: a transcript that grows between two runs restores with a
    sha256 equal to the index's, and the second run PUTs the growth, not the file."""
    a, _ = live
    p = a / "proj-two" / "ccc.jsonl"
    p.write_bytes(b'{"t":3}\n' * 5000)
    _run(dest, tmp_path, capsys)
    tail = b'{"t":6}\n' * 300
    p.write_bytes(p.read_bytes() + tail)
    r = _run(dest, tmp_path, capsys)
    assert r["archived_count"] == 1 and r["by_mode"]["append"] == 1
    assert r["archived_bytes"] == len(tail), "a grown file costs its growth, not its size"
    e = _entry(dest, "nested/proj-two/ccc.jsonl")
    assert [s["offset"] for s in e["segments"]] == [40000] and e["base_size"] == 40000
    out = tmp_path / "grown.jsonl"
    assert TA.do_restore(dest, "BOX", "nested/proj-two/ccc.jsonl", out) == 0
    assert out.read_bytes() == p.read_bytes()
    assert hashlib.sha256(out.read_bytes()).hexdigest() == e["sha256"]


def test_growth_during_the_upload_is_never_stored(dest, live, tmp_path, capsys, monkeypatch):
    """The first layout hashed a file and then uploaded it again by name, so one that
    grew in between was stored LONGER than its entry (+613,494 B on a live key) and
    its restore refused on a sha256 mismatch. Grow the file at the upload itself."""
    _, b = live
    p = b / "ddd.jsonl"
    body = p.read_bytes()
    real_put, real_stream = dest.put, getattr(dest, "put_stream", None)

    def grow(key):
        if key.endswith("/flat/ddd.jsonl"):
            with open(p, "ab") as g:
                g.write(b'{"late":1}\n')

    def put(local, key):
        grow(key)
        return real_put(local, key)

    def put_stream(fh, length, key, hashers=()):
        grow(key)
        return real_stream(fh, length, key, hashers)

    monkeypatch.setattr(dest, "put", put)
    monkeypatch.setattr(dest, "put_stream", put_stream, raising=False)
    _run(dest, tmp_path, capsys)
    out = tmp_path / "late.jsonl"
    assert TA.do_restore(dest, "BOX", "flat/ddd.jsonl", out) == 0
    assert out.read_bytes() == body, "exactly the bytes there at open were stored"
    capsys.readouterr()
    assert TA.do_verify(dest, "BOX", 0, True) == 0


def test_a_rewritten_prefix_is_uploaded_whole_never_spliced(dest, live, tmp_path, capsys):
    """Growth alone does not prove an append (guard-3033): a file whose old bytes
    changed AND that grew must be stored whole, or a restore would splice versions."""
    a, _ = live
    p = a / "proj-two" / "ccc.jsonl"
    _run(dest, tmp_path, capsys)
    p.write_bytes(b'{"t":9}\n{"t":5}\n')
    r = _run(dest, tmp_path, capsys)
    assert r["by_mode"]["rewrite"] == 1 and r["archived_bytes"] == 16
    e = _entry(dest, "nested/proj-two/ccc.jsonl")
    assert e["segments"] == [] and e["base_size"] == e["size"] == 16
    out = tmp_path / "rw.jsonl"
    assert TA.do_restore(dest, "BOX", "nested/proj-two/ccc.jsonl", out) == 0
    assert out.read_bytes() == p.read_bytes()


def test_a_rewrite_keeps_the_superseded_segments_listed(dest, live, tmp_path, capsys):
    a, _ = live
    p = a / "proj-two" / "ccc.jsonl"
    _run(dest, tmp_path, capsys)
    p.write_bytes(p.read_bytes() + b'{"t":5}\n')
    _run(dest, tmp_path, capsys)
    seg = _entry(dest, "nested/proj-two/ccc.jsonl")["segments"][0]["key"]
    p.write_bytes(b'{"t":0}\n')
    _run(dest, tmp_path, capsys)
    e = _entry(dest, "nested/proj-two/ccc.jsonl")
    assert [s["key"] for s in e["superseded_segments"]] == [seg]
    assert (tmp_path / "archive" / seg).is_file(), "superseded, never deleted"


def test_a_touched_file_uploads_nothing(dest, live, tmp_path, capsys):
    a, _ = live
    _run(dest, tmp_path, capsys)
    p = a / "proj-one" / "aaa.jsonl"
    st = p.stat()
    os.utime(p, (st.st_atime, st.st_mtime + 60))
    r = _run(dest, tmp_path, capsys)
    assert r["by_mode"]["touch"] == 1 and r["archived_bytes"] == 0
    assert _run(dest, tmp_path, capsys)["unchanged_skipped"] == 4


def test_verify_reads_every_segment(dest, live, tmp_path, capsys):
    a, _ = live
    p = a / "proj-two" / "ccc.jsonl"
    _run(dest, tmp_path, capsys)
    p.write_bytes(p.read_bytes() + b'{"t":5}\n')
    _run(dest, tmp_path, capsys)
    assert TA.do_verify(dest, "BOX", 0, True) == 0
    v = json.loads(capsys.readouterr().out)
    assert v["ok"] == 4 and v["pieces_verified"] == 5
    seg = _entry(dest, "nested/proj-two/ccc.jsonl")["segments"][0]["key"]
    (tmp_path / "archive" / seg).write_bytes(b'{"t":X}\n')
    assert TA.do_verify(dest, "BOX", 0, True) != 0
    assert json.loads(capsys.readouterr().out)["mismatched"] == 1
    with pytest.raises(SystemExit):
        TA.do_restore(dest, "BOX", "nested/proj-two/ccc.jsonl", tmp_path / "bad.jsonl")
    assert not list(tmp_path.glob("bad.jsonl*")), "a refused restore leaves nothing behind"


def test_a_v1_entry_stored_longer_than_indexed_becomes_the_base(dest, live, tmp_path, capsys):
    """A v1 entry indexed the bytes it HASHED while its object held the bytes it
    UPLOADED a moment later, which can be more. The first append must read only the
    certified first `size` bytes of that object."""
    a, _ = live
    p = a / "proj-two" / "ccc.jsonl"
    body, late = p.read_bytes(), b'{"t":7}\n'
    k = "nested/proj-two/ccc.jsonl"
    key = "transcripts/BOX/" + k
    blob = tmp_path / "archive" / key
    blob.parent.mkdir(parents=True, exist_ok=True)
    blob.write_bytes(body + late)
    TA.save_index(dest, "BOX", {"entries": {k: {
        "size": len(body), "mtime": p.stat().st_mtime,
        "sha256": hashlib.sha256(body).hexdigest(), "archive_key": key,
        "archived_at": "2026-11-01T00:00:00", "first_seen": "2026-11-01T00:00:00",
        "last_seen": "2026-11-01T00:00:00", "deleted_at": None, "harness": "nested"}}},
        tmp_path / "stage")
    p.write_bytes(body + late + b'{"t":8}\n')
    r = _run(dest, tmp_path, capsys)
    e = _entry(dest, k)
    assert r["by_mode"]["append"] == 1 and e["base_size"] == len(body)
    out = tmp_path / "v1.jsonl"
    assert TA.do_restore(dest, "BOX", k, out) == 0 and out.read_bytes() == p.read_bytes()


def test_read_tail_returns_the_newest_bytes_across_pieces(dest, live, tmp_path, capsys):
    """goal-cycle-time reads a session's newest model line from the archive: the
    newest bytes are in the last segment, not at the end of the base object."""
    a, _ = live
    p = a / "proj-two" / "ccc.jsonl"
    _run(dest, tmp_path, capsys)
    p.write_bytes(p.read_bytes() + b'{"t":5}\n')
    _run(dest, tmp_path, capsys)
    e = _entry(dest, "nested/proj-two/ccc.jsonl")
    assert TA.read_tail(dest, e, 12) == p.read_bytes()[-12:]
    assert TA.read_tail(dest, e, 1000) == p.read_bytes()


# ── the archive moved to a store of its own: the old store stays readable ───
# (research finding 2026-12-11 early morning #1). Once TRANSCRIPT_S3_* point
# the archive at a dedicated store, that store's index starts empty and nothing
# copies the live store's prefix across, so a transcript archived before the
# move -- and since deleted from disk, which no later run re-uploads -- could
# be neither listed nor restored. `index` and `restore` now fall back to the
# live store's index for a key the dedicated store does not hold.

def _moved_stores(tmp_path, live, capsys):
    """A = the live store the archive used before the move, B = the dedicated
    store after it (the shape resolve() builds). One transcript is archived to
    A and deleted from disk before B's first run."""
    a_root, _ = live
    old = tmp_path / "live-store"
    new = tmp_path / "tx-store"
    A = TA.LocalDestination(old, None)
    B = TA.LocalDestination(new, None)
    B.fallback = A
    TA.do_archive(A, "BOX", tmp_path / "stage", None, False, True)
    gone = a_root / "proj-two" / "ccc.jsonl"
    body = gone.read_bytes()
    gone.unlink()
    TA.do_archive(B, "BOX", tmp_path / "stage", None, False, True)
    capsys.readouterr()
    return A, B, body


def test_index_after_the_move_still_lists_what_the_old_store_holds(tmp_path, live, capsys):
    A, B, _ = _moved_stores(tmp_path, live, capsys)
    assert TA.do_index(B, "BOX", None, False) == 0
    listing = json.loads(capsys.readouterr().out)
    assert "nested/proj-two/ccc.jsonl" in listing["keys"]
    # a file archived to both stores is listed once
    assert listing["count"] == 4 and len(set(listing["keys"])) == 4
    assert TA.do_index(B, "BOX", "nested/proj-two/ccc.jsonl", False) == 0
    entry = json.loads(capsys.readouterr().out)
    assert entry["archive_key"] == "transcripts/BOX/nested/proj-two/ccc.jsonl"


def test_restore_after_the_move_reads_a_transcript_only_the_old_store_holds(
        tmp_path, live, capsys):
    A, B, body = _moved_stores(tmp_path, live, capsys)
    out = tmp_path / "restored.jsonl"
    assert TA.do_restore(B, "BOX", "nested/proj-two/ccc.jsonl", out) == 0
    assert out.read_bytes() == body
    # an unknown key still refuses, after both indexes are read
    with pytest.raises(SystemExit, match="no index entry"):
        TA.do_restore(B, "BOX", "nested/nope.jsonl", tmp_path / "x")


def test_resolve_keeps_the_live_store_readable_behind_the_transcript_store(
        tmp_path, monkeypatch):
    _own_cloud(monkeypatch, _TX)
    d, _ = TA.resolve(tmp_path / "repo")
    fb = getattr(d, "fallback", None)
    assert fb is not None, "the live store's old prefix must stay reachable"
    assert (fb.bucket, fb.s3) == ("live-bucket", "live-client")
    _own_cloud(monkeypatch, {})
    d, _ = TA.resolve(tmp_path / "repo")
    assert getattr(d, "fallback", None) is None
