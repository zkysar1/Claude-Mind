"""The waited world write's refresh: three cuts to the CPU it spends inside the store's write lock ().

A goal write that follows a peer's write refreshes the mirror inside the store's lock. On a live-size queue
(a 44 MB file, a 166,155-entry sync manifest, measured against moto) that refresh cost about 1.2 s of the
hold: the mirror was hashed four times, read twice, and the whole manifest was parsed again after every
stamp. Each cut is pinned at its own seam, with a control that can fail (a count taken without the cut, or a
case the cut must refuse), because an absence-shaped assertion is also what a dead component produces.

  A. PEEK MEMO. _manifest_peek keeps the manifest parse, keyed on the identity of the base file and the
     journal. Every stamp appended a journal line, which moved the identity, so the next peek parsed 166,000
     entries again (0.15 to 0.2 s). The next reader now carries the memo forward by the journal's new lines,
     whoever wrote them, and only when nothing else can have changed (g-353-13867; until then the append did it,
     for its own lines alone, and only the peek used the memo). _overwrite_decision reads its baseline through
     the peek.
  B. JOINED MD5. A composite join proves md5(joined bytes) == the head's joined_md5 before it returns, so the
     baseline stamp takes that md5 and does not hash the same bytes again.
  C. ONE READ. _overwrite_decision reads and hashes the mirror; the composite join is handed those bytes and
     that md5 instead of reading and hashing the file a second time. The md5 is only a cache key: every
     segment taken from the cached split is still checked against the head.

Pinned:
  A1  peeks over an unchanged manifest parse it once
  A2  an own append leaves nothing to parse: the next peek applies its lines, and the memo equals a fresh parse
  A3  seeded random appends, removals, folds and another writer's lines: the memo always equals a fresh parse
  A4  a line another writer appended since the memo was built is followed with our own, without a parse
  A5  a fold between the look at the files and the journal read is not followed
  A6  a journal that is not the file the memo was built over is not followed
  A7  a line the strict reader refuses makes every peek raise until it is gone, and never becomes the memo
  A8  the first append over a base with no journal file is followed
  A9  an append that drops a cut-short tail is followed, and reads right
  A10 a fold retires the memo, and the next peek reads the same manifest
  A11 following the journal builds a new dict: the one a concurrent peek holds is not edited
  A12 a walk over many files reads each baseline through one parse; a manifest corrupted after a peek fails
      closed; a second waited refresh in one process parses no manifest
  A13 _load_manifest_strict and the tail pull answer from the same parse, and the dict a caller gets is its own
  A14 a fold rebuilds the base from the files: a wrong memo never reaches the disk
  A15 while other processes append and fold, the memo equals a fresh parse at every look
  A16 a journal line read before its line end was written is applied once the end is there
  A17 threads that meet over a manifest nobody has parsed yet parse it once, not once each
  B1  joined_md5 names the md5 of the file a head joins to, and nothing for anything else
  B2  _baseline_entry takes a 32-character md5 as given and hashes anything else
  B3  a waited composite refresh stamps the md5 of the bytes it installed, also when the head moves during
      the join, and when the re-read finds a whole object
  B4  controls: a plain object, and a head-shaped object off the allowlist, are stamped with their own md5
  C1  plan_refresh with the file's md5 equals plan_refresh without it and hashes nothing
  C2  a hint that is missing or names other bytes never changes the join; a poisoned cached split is checked
  C3  _composite_whole takes the mirror's bytes from local_read and not from the path
  C4  the mirror is read once on a waited composite refresh
  C5  the mirror's bytes are held across the verdict only for a composite download: an identical verdict and a
      plain store's tail pull hold none, and a composite download hands them to the join and lets go after it
  D   the whole file is hashed twice on a waited composite refresh and once on a cold one

File basename starts with test_ so domain-leak-check.sh skips it.
"""
from __future__ import annotations

import hashlib
import json
import os
import random
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[3]
SCRIPT_DIR = PROJECT_ROOT / "core" / "scripts"
sys.path.insert(0, str(SCRIPT_DIR))

import _owncloud_codec as codec  # noqa: E402
import _owncloud_composite as comp  # noqa: E402
import owncloud_sync as ocs  # noqa: E402

ENV_ID = "test-env"
BUCKET = "test-bucket"
REGION = "us-west-2"
REL = "world/aspirations.jsonl"


@pytest.fixture(autouse=True)
def _box(monkeypatch, tmp_path):
    monkeypatch.setenv("MACHINE_ID", "test-machine-ci")
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path / "_owncloud_rt"))
    for name in ("OWNCLOUD_OBJECT_CACHE", "OWNCLOUD_GZIP_STORES", "OWNCLOUD_COMPOSITE_STORES", comp.CACHE_ENV):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(ocs, "_MANIFEST_PEEK", None)
    monkeypatch.setattr(ocs, "_FOLD_FAILED_AT", 0.0)
    comp.clear_caches()
    assert str(ocs._manifest_path()).startswith(str(tmp_path))  # guard-7706
    yield
    comp.clear_caches()


# --- the sync manifest -----------------------------------------------------------------------------
def E(n):
    return {"mtime": n, "md5": f"{n:032x}"}


def _append(changes):
    with ocs._manifest_lock():
        ocs._append_manifest_changes(changes)


def _line(k, v):
    """A journal line over the base as it is now."""
    return json.dumps({"k": k, "v": v, "b": ocs._base_tag(ocs._file_ident(ocs._manifest_path()))})


def _foreign_append(k, v):
    """A line another writer put on the journal: this process's memo was not told."""
    ocs._journal_path().parent.mkdir(parents=True, exist_ok=True)
    with open(ocs._journal_path(), "ab") as f:
        f.write((_line(k, v) + "\n").encode("utf-8"))


def _count_parses(monkeypatch):
    """The whole-manifest reads from here on, one entry each."""
    calls = []
    real = ocs._read_manifest_whole

    def counting(strict):
        calls.append(1)
        return real(strict)

    monkeypatch.setattr(ocs, "_read_manifest_whole", counting)
    return calls


def _count_follows(monkeypatch):
    """The memos carried forward by the journal from here on, one entry each."""
    calls = []
    real = ocs._follow_journal

    def counting(cached, ident):
        got = real(cached, ident)
        if got is not None:
            calls.append(1)
        return got

    monkeypatch.setattr(ocs, "_follow_journal", counting)
    return calls


def _fresh():
    """What a reader that keeps no memo sees: the base, then the journal, strictly."""
    return ocs._read_manifest_files(strict=True)


# --- A. the memo follows the journal -------------------------------------------------------------------
def test_peeks_over_an_unchanged_manifest_parse_it_once(monkeypatch):
    ocs._save_manifest({"world/f%d.md" % i: E(i) for i in range(5)})
    parses = _count_parses(monkeypatch)
    for i in range(5):
        assert ocs._manifest_peek("world/f%d.md" % i) == E(i)
    assert len(parses) == 1


def test_an_own_append_leaves_the_memo_exact_so_the_next_peek_parses_nothing(monkeypatch):
    ocs._save_manifest({"world/a.md": E(1), "world/b.md": E(2)})
    parses = _count_parses(monkeypatch)
    assert ocs._manifest_peek("world/a.md") == E(1)
    assert len(parses) == 1  # the control: a peek with no memo does parse

    _append({"world/a.md": E(3), "world/c.md": E(4), "world/b.md": None})

    assert ocs._manifest_peek("world/a.md") == E(3)
    assert ocs._MANIFEST_PEEK[0] == ocs._peek_ident(), "the peek did not carry the memo to the files' new identity"
    assert ocs._manifest_peek("world/c.md") == E(4)
    assert ocs._manifest_peek("world/b.md") is None  # a removal line is applied too
    assert len(parses) == 1, "the append retired the memo: the next peek parsed the whole manifest again"
    assert ocs._MANIFEST_PEEK[1] == _fresh()


@pytest.mark.parametrize("seed", range(6))
def test_the_memo_equals_a_fresh_parse_through_random_appends_folds_and_other_writers_lines(monkeypatch, seed):
    rng = random.Random(seed)
    follows = _count_follows(monkeypatch)
    monkeypatch.setattr(ocs, "_JOURNAL_FOLD_BYTES", 700)  # the journal folds every few appends
    keys = ["world/f%d.md" % i for i in range(8)]
    ocs._save_manifest({k: E(i) for i, k in enumerate(keys[:4])})
    for step in range(50):
        ocs._manifest_peek(rng.choice(keys))  # a memo for the next append to follow
        if rng.random() < 0.15:
            _foreign_append(rng.choice(keys), E(rng.randrange(1000)))
        else:
            _append({rng.choice(keys): (None if rng.random() < 0.3 else E(rng.randrange(1000)))
                     for _ in range(rng.randint(1, 3))})
        want = _fresh()
        for k in keys:
            assert ocs._manifest_peek(k) == want.get(k), (seed, step, k)
        assert ocs._MANIFEST_PEEK[1] == want, (seed, step)
    assert len(follows) > 20, "the control: the memo was read afresh and not followed"


def test_a_line_another_writer_appended_since_the_memo_was_built_is_followed_with_our_own(monkeypatch):
    ocs._save_manifest({"world/a.md": E(1)})
    assert ocs._manifest_peek("world/a.md") == E(1)  # the memo is over the files as they are now
    parses = _count_parses(monkeypatch)
    _foreign_append("world/x.md", E(7))  # another writer appends; the memo is not told
    _append({"world/a.md": E(3)})  # our append finds the journal already moved

    assert ocs._manifest_peek("world/x.md") == E(7), "following our append lost the other writer's line"
    assert ocs._manifest_peek("world/a.md") == E(3)
    assert parses == [], "another writer's line cost a parse of the whole manifest"
    assert ocs._MANIFEST_PEEK[1] == _fresh()


def test_a_fold_between_the_look_at_the_files_and_the_journal_read_is_not_followed(monkeypatch):
    k = "world/k.md"
    ocs._save_manifest({k: E(1)})
    assert ocs._manifest_peek(k) == E(1)  # built over an empty journal, so any journal begins with its bytes
    _append({k: E(2)})
    real, fired = Path.read_bytes, []

    def fold_then_read(self):
        if self == ocs._journal_path() and not fired:
            fired.append(1)
            with ocs._manifest_lock():  # another writer: the line goes into the base, and the journal is emptied
                ocs._fold_manifest_journal()
        return real(self)

    monkeypatch.setattr(Path, "read_bytes", fold_then_read)
    assert ocs._manifest_peek(k) == E(2), "the emptied journal was read as nothing new"
    assert fired


def test_a_journal_that_is_not_the_file_the_memo_was_built_over_is_not_followed(monkeypatch):
    ocs._save_manifest({"world/a.md": E(1)})
    _append({"world/z.md": E(9)})
    ocs._manifest_peek("world/a.md")
    ours = (_line("world/a.md", E(3)) + "\n").encode("utf-8")
    # the journal was swapped for another file of the same size under us, and our line is on the new one
    replaced = ocs._journal_path().read_bytes().replace(b"world/z.md", b"world/y.md")
    assert len(replaced) == ocs._peek_ident()[2][2]
    tmp = ocs._journal_path().with_name("journal.swap")
    tmp.write_bytes(replaced + ours)
    os.replace(tmp, ocs._journal_path())
    parses = _count_parses(monkeypatch)

    assert ocs._manifest_peek("world/y.md") == E(9)
    assert ocs._manifest_peek("world/z.md") is None, "followed a journal the memo was not built from"
    assert ocs._manifest_peek("world/a.md") == E(3)
    assert len(parses) == 1


def test_a_line_the_strict_reader_refuses_makes_every_peek_raise_until_it_is_gone():
    ocs._save_manifest({"world/a.md": E(1)})
    _append({"world/b.md": E(2)})
    ocs._manifest_peek("world/a.md")
    good = ocs._journal_path().read_bytes()
    with open(ocs._journal_path(), "ab") as f:
        f.write(b"this is not a journal line\n")

    for _ in range(2):  # the memo does not hide the line, and the failed read does not become the memo
        with pytest.raises(ValueError):
            ocs._manifest_peek("world/a.md")

    ocs._journal_path().write_bytes(good)
    assert ocs._manifest_peek("world/b.md") == E(2)


def test_the_first_append_over_a_base_with_no_journal_file_is_followed(monkeypatch):
    ocs._save_manifest({"world/a.md": E(1)})
    ocs._journal_path().unlink(missing_ok=True)
    parses = _count_parses(monkeypatch)
    assert ocs._manifest_peek("world/a.md") == E(1)
    assert ocs._peek_ident()[2] is None  # the control: there is no journal file to follow yet

    _append({"world/b.md": E(2)})

    assert ocs._manifest_peek("world/b.md") == E(2)
    assert ocs._manifest_peek("world/a.md") == E(1)
    assert len(parses) == 1


def test_an_append_that_drops_a_cut_short_tail_is_followed_and_reads_right(monkeypatch):
    ocs._save_manifest({})
    ocs._journal_path().write_text(
        _line("world/a.md", {"md5": "a"}) + "\n" + _line("world/b.md", {"md5": "b"})[:30], encoding="utf-8")
    assert ocs._manifest_peek("world/a.md") == {"md5": "a"}
    parses = _count_parses(monkeypatch)

    _append({"world/c.md": {"md5": "c"}})

    assert ocs._manifest_peek("world/c.md") == {"md5": "c"}
    assert ocs._manifest_peek("world/a.md") == {"md5": "a"}
    assert ocs._manifest_peek("world/b.md") is None  # the cut-short line is gone, as the strict reader says
    assert parses == []  # the dropped line was never in the memo, so the new one still follows it
    assert ocs._MANIFEST_PEEK[1] == _fresh()


def test_a_tail_too_long_to_cut_is_left_to_the_strict_reader_and_the_memo_does_not_hide_it():
    ocs._save_manifest({"world/a.md": E(1)})
    ocs._journal_path().write_text(  # a cut-short line of 70 KB: no line end within the 64 KB the append looks back
        _line("world/a.md", E(2)) + "\n" + '{"k": "world/b.md", "v": ' + "x" * 70000, encoding="utf-8")
    assert ocs._manifest_peek("world/a.md") == E(2)  # the strict reader skips a cut-short last line
    assert ocs._peek_ident()[2][2] > 65536  # the control: the tail is longer than the append's look-back

    _append({"world/c.md": E(3)})  # the tail is kept, and the new line starts on a line of its own

    with pytest.raises(ValueError):  # which completes the 70 KB line, and the strict reader refuses it
        ocs._manifest_peek("world/c.md")


def test_a_fold_retires_the_memo_and_the_next_peek_reads_the_same_manifest(monkeypatch):
    monkeypatch.setattr(ocs, "_JOURNAL_FOLD_BYTES", 300)
    ocs._save_manifest({"world/a.md": E(1)})
    ocs._manifest_peek("world/a.md")
    for i in range(8):
        _append({"world/g%d.md" % i: E(10 + i)})
    folded = json.loads(ocs._manifest_path().read_text(encoding="utf-8"))
    assert any(k.startswith("world/g") for k in folded), "the control: the journal folded into the base"

    want = _fresh()
    assert set(want) == {"world/a.md"} | {"world/g%d.md" % i for i in range(8)}
    for k, v in want.items():
        assert ocs._manifest_peek(k) == v
    assert ocs._MANIFEST_PEEK[1] == want


@pytest.mark.parametrize("memo_before", [True, False], ids=["met-by-following", "met-by-a-whole-read"])
def test_a_line_whose_end_is_still_missing_is_applied_once_the_end_is_there(memo_before):
    ocs._save_manifest({"world/a.md": E(1)})
    if memo_before:
        ocs._manifest_peek("world/a.md")
    with open(ocs._journal_path(), "ab") as f:
        f.write(_line("world/b.md", E(2)).encode("utf-8"))
    assert ocs._manifest_peek("world/b.md") is None  # the control: without its end the strict reader skips it

    with open(ocs._journal_path(), "ab") as f:
        f.write(b"\n")

    assert ocs._manifest_peek("world/b.md") == E(2), "the memo counted a line as applied that it had skipped"
    assert ocs._MANIFEST_PEEK[1] == _fresh()


@pytest.mark.parametrize("reader", ["_read_manifest_whole", "_follow_journal"])
def test_a_line_that_lands_right_after_the_read_is_seen_by_the_next_peek(monkeypatch, reader):
    ocs._save_manifest({"world/a.md": E(1)})
    if reader == "_follow_journal":
        ocs._manifest_peek("world/a.md")  # a memo to follow from
        _append({"world/b.md": E(2)})
    real, read = getattr(ocs, reader), []

    def read_then_append(*args, **kw):
        got = real(*args, **kw)
        if not read:
            read.append(got)
            _foreign_append("world/late.md", E(9))
        return got

    monkeypatch.setattr(ocs, reader, read_then_append)
    assert ocs._manifest_peek("world/late.md") is None  # the control: the line came after this read
    assert read and read[0] is not None

    assert ocs._manifest_peek("world/late.md") == E(9), "the older content was kept under the files' newer identity"


def test_following_the_journal_builds_a_new_dict_and_leaves_the_one_a_concurrent_peek_holds():
    ocs._save_manifest({"world/a.md": E(1)})
    ocs._manifest_peek("world/a.md")
    held = ocs._MANIFEST_PEEK[1]
    snapshot = dict(held)

    _append({"world/a.md": E(3), "world/n.md": E(4)})
    assert ocs._manifest_peek("world/n.md") == E(4)

    assert held == snapshot, "the peek edited the dict a concurrent peek may be reading"
    assert ocs._MANIFEST_PEEK[1] is not held
    assert ocs._MANIFEST_PEEK[1] == _fresh()


def test_every_strict_reader_shares_one_parse_and_gets_a_dict_of_its_own(monkeypatch):
    ocs._save_manifest({"world/a.md": E(1), "world/b.md": E(2)})
    parses = _count_parses(monkeypatch)
    mine = ocs._load_manifest_strict()
    assert mine == {"world/a.md": E(1), "world/b.md": E(2)}
    mine["world/a.md"] = E(9)
    del mine["world/b.md"]
    mine["world/n.md"] = E(3)

    assert ocs._load_manifest_strict() == {"world/a.md": E(1), "world/b.md": E(2)}, "a caller edited the memo"
    assert ocs._manifest_peek("world/a.md") == E(1)
    ocs._commit_manifest(mine, {"world/a.md": E(1), "world/b.md": E(2)})  # what a pass changed since its load
    assert ocs._load_manifest_strict() == {"world/a.md": E(9), "world/n.md": E(3)}
    assert len(parses) == 1


def test_threads_that_meet_over_an_unread_manifest_parse_it_once(monkeypatch):
    """At a daemon's start and after every fold: a parse of 68 MB holds 300 MB while it runs."""
    ocs._save_manifest({"world/a.md": E(1)})
    real, parses = ocs._read_manifest_whole, []

    def slow(strict):
        parses.append(strict)
        time.sleep(0.3)  # long enough for every thread to arrive meanwhile
        return real(strict)

    monkeypatch.setattr(ocs, "_read_manifest_whole", slow)
    start, got = threading.Barrier(6, timeout=20), []

    def peek():
        start.wait()
        got.append(ocs._manifest_peek("world/a.md"))

    threads = [threading.Thread(target=peek) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert got == [E(1)] * 6
    assert parses == [True]


def test_a_fold_rebuilds_the_base_from_the_files_and_never_from_the_memo():
    ocs._save_manifest({"world/a.md": E(1)})
    _append({"world/b.md": E(2)})
    ocs._manifest_peek("world/a.md")
    ident, _m, raw = ocs._MANIFEST_PEEK
    ocs._MANIFEST_PEEK = (ident, {"world/wrong.md": E(9)}, raw)  # a memo gone wrong, as no known path makes it
    assert ocs._manifest_peek("world/wrong.md") == E(9)  # the control: it is what the readers are served

    with ocs._manifest_lock():
        ocs._fold_manifest_journal()

    assert json.loads(ocs._manifest_path().read_text(encoding="utf-8")) == {"world/a.md": E(1), "world/b.md": E(2)}
    assert ocs._load_manifest_strict() == {"world/a.md": E(1), "world/b.md": E(2)}


_WRITER = """
import random, sys, time
sys.path.insert(0, sys.argv[1])
import owncloud_sync as ocs
ocs._JOURNAL_FOLD_BYTES = 1500
rng = random.Random(int(sys.argv[2]))
for n in range(60):
    entry = rng.choice([None, {"mtime": n, "md5": "%032x" % rng.getrandbits(64)}])
    with ocs._manifest_lock():
        ocs._append_manifest_changes({"world/f%d.md" % rng.randrange(12): entry})
    time.sleep(rng.random() / 100)  # or one process takes the lock all its turns in a row
"""


def test_while_other_processes_append_and_fold_the_memo_equals_a_fresh_parse_at_every_look(monkeypatch):
    ocs._save_manifest({"world/f%d.md" % i: E(i) for i in range(6)})
    ocs._manifest_peek("world/f1.md")
    follows, bases = _count_follows(monkeypatch), set()
    writers = [subprocess.Popen([sys.executable, "-c", _WRITER, str(SCRIPT_DIR), str(seed)]) for seed in range(3)]
    looks = 0
    try:
        while any(w.poll() is None for w in writers):
            before = _fresh()
            got = ocs._load_manifest_strict()  # as every reader does it: no lock, a writer may be in the middle
            bases.add(ocs._MANIFEST_PEEK[0][1])
            if _fresh() == before:  # nobody was: what both fresh parses saw is the truth
                assert got == before, looks
                looks += 1
    finally:
        for w in writers:
            w.kill()
            w.wait()
    assert [w.returncode for w in writers] == [0, 0, 0]
    assert looks > 20 and len(follows) > 10 and len(bases) > 3, (looks, len(follows), len(bases))  # the controls


# --- the S3 double and the backend -----------------------------------------------------------------
class _Spy:
    """moto's client, recording every GET; after_first_get[key] runs once, right after that key's first GET."""

    def __init__(self, real):
        self._real = real
        self.log = []
        self.after_first_get = {}

    def __getattr__(self, name):
        return getattr(self._real, name)

    def get_object(self, **kw):
        self.log.append(("get", kw["Key"]))
        out = self._real.get_object(**kw)
        hook = self.after_first_get.pop(kw["Key"], None)
        if hook:
            hook()
        return out

    def gets(self, mark=0):
        return [k for op, k in self.log[mark:] if op == "get"]


@pytest.fixture
def cloud(monkeypatch):
    pytest.importorskip("moto")
    import boto3  # noqa: PLC0415
    from moto import mock_aws  # noqa: PLC0415
    for k in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SECURITY_TOKEN", "AWS_SESSION_TOKEN"):
        monkeypatch.setenv(k, "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", REGION)
    with mock_aws():
        client = boto3.client("s3", region_name=REGION)
        client.create_bucket(Bucket=BUCKET, CreateBucketConfiguration={"LocationConstraint": REGION})
        yield _Spy(client)


def _backend(tmp_path, s3):
    from owncloud_backend import OwnCloudBackend  # noqa: PLC0415
    return OwnCloudBackend(env_id=ENV_ID, bucket=BUCKET, lock_table="test-locks",
                           sessions_table="test-sessions", cache_root=tmp_path, machine_id="m1",
                           region=REGION, s3=s3, ddb=object())


def _setup(tmp_path, s3):
    be = _backend(tmp_path, s3)
    p = tmp_path / "world" / "aspirations.jsonl"
    key = be._s3_key(p)
    assert key == "%s/%s" % (ENV_ID, REL)
    return be, p, key


def _legacy(records):
    return "".join(json.dumps(r, ensure_ascii=True) + "\n" for r in records).encode("ascii")


def _aspiration(asp, count):
    goals = [{"id": "g-%s-%d" % (asp, n), "title": "goal %d of %s" % (n, asp), "status": "pending",
              "priority": "MEDIUM", "description": "x" * 240} for n in range(1, count + 1)]
    goals.sort(key=lambda g: g["id"])  # plain string order, as the live file is
    return {"id": "asp-%s" % asp, "title": "aspiration %s" % asp, "status": "active", "goals": goals}


def _records():
    return [_aspiration(str(a), 240) for a in range(20)]  # 20 aspirations, one segment each


def _mutated():
    recs = _records()
    recs[7]["goals"][100]["status"] = "completed"  # one aspiration's segment moves
    return recs


def _publish(s3, key, raw, old_head=None):
    """What the writer does: the NEW segment objects first, then the head. Returns (head ETag, head bytes)."""
    plan = comp.plan_write(old_head, raw)
    for name, body in plan.segments.items():
        s3.put_object(Bucket=BUCKET, Key=comp.segment_s3_key(key, name), Body=body)
    r = s3.put_object(Bucket=BUCKET, Key=key, Body=plan.head,
                      Metadata={codec.META_PLAIN_MD5: hashlib.md5(raw).hexdigest()})
    return r["ETag"], plan.head


def _manifest():
    return _fresh()


def _md5(data):
    return hashlib.md5(data).hexdigest()


class _Md5Passes:
    """Every hashlib.md5 call from here on, by the size of what it was handed; .whole is the passes over the
    whole file (at least 0.9 of its size), which is what the hold pays for. Segments are far smaller."""

    def __init__(self, monkeypatch, file_size):
        self.floor, self.sizes = int(file_size * 0.9), []
        real = hashlib.md5

        def counting(data=b"", *a, **kw):
            self.sizes.append(len(data))
            return real(data, *a, **kw)

        monkeypatch.setattr(hashlib, "md5", counting)

    @property
    def whole(self):
        return [n for n in self.sizes if n >= self.floor]


# --- A12. the backend reads its baseline through the peek ----------------------------------------------
def test_a_walk_over_many_files_reads_each_baseline_through_one_parse(cloud, tmp_path, monkeypatch):
    be = _backend(tmp_path, cloud)
    paths, manifest = [], {}
    for i in range(6):
        p = tmp_path / "world" / ("n%d.md" % i)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"node %d\n" % i)
        manifest[be._rel(p)] = {"mtime": 1, "md5": _md5(p.read_bytes())}
        paths.append(p)
    ocs._save_manifest(manifest)
    parses = _count_parses(monkeypatch)

    for p in paths:  # local == its baseline and the store moved: every file is pulled
        assert be._overwrite_decision(p, p, '"%s"' % ("e" * 32)) == "download"

    assert len(parses) == 1, "each decision parsed the whole manifest"


def test_a_manifest_corrupted_after_a_peek_is_not_answered_from_the_memo(cloud, tmp_path):
    be = _backend(tmp_path, cloud)
    p = tmp_path / "world" / "n.md"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"node\n")
    ocs._save_manifest({be._rel(p): {"mtime": 1, "md5": _md5(b"node\n")}})
    etag = '"%s"' % ("e" * 32)
    assert be._overwrite_decision(p, p, etag) == "download"  # local == baseline; the memo is built

    ocs._manifest_path().write_text("{ this is not json", encoding="utf-8")

    assert be._overwrite_decision(p, p, etag) == "no_clobber"  # an unreadable baseline fails closed


def test_a_second_waited_refresh_in_one_process_parses_no_manifest(cloud, tmp_path, monkeypatch):
    be, p, key = _setup(tmp_path, cloud)
    _etag, head = _publish(cloud, key, _legacy(_records()))
    be.refresh(p)  # cold: nothing on the mirror yet, the stamp is the first manifest write
    parses = _count_parses(monkeypatch)
    per_refresh = []
    for edit in (7, 8, 9):  # a peer writes, then this process refreshes: three times
        recs = _records()
        recs[edit]["goals"][100]["status"] = "completed"
        _etag, head = _publish(cloud, key, _legacy(recs), head)
        del parses[:]
        be.refresh(p)
        assert p.read_bytes() == _legacy(recs)
        per_refresh.append(len(parses))
    # the first waited refresh may parse once, the memo being cold; each stamp then carries it to the next
    assert per_refresh[0] <= 1 and per_refresh[1:] == [0, 0], per_refresh


# --- B. the stamp takes the md5 the join proved --------------------------------------------------------
def test_joined_md5_names_the_md5_of_the_file_a_head_joins_to_and_nothing_else():
    raw = _legacy(_records())
    head = comp.plan_write(None, raw).head
    assert comp.joined_md5(head) == _md5(raw)
    assert comp.joined_md5(raw) is None  # a whole file names no md5
    assert comp.joined_md5(b"") is None
    assert comp.joined_md5(b"{ not json") is None
    doc = json.loads(head)
    for bad in (None, 7, ["x"]):
        doc["joined_md5"] = bad
        assert comp.joined_md5(json.dumps(doc).encode("ascii")) is None, bad


def test_baseline_entry_takes_a_32_character_md5_as_given_and_hashes_anything_else(cloud, tmp_path):
    be = _backend(tmp_path, cloud)
    p = tmp_path / "world" / "n.md"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"abc")
    assert be._baseline_entry(p, b"abc", '"e1"', True)["md5"] == _md5(b"abc")  # a caller with no md5, as before
    assert be._baseline_entry(p, b"abc", '"e1"', True, "0" * 32)["md5"] == "0" * 32  # a proven md5 is not recomputed
    for bad in (None, "", "abc", "0" * 31, "0" * 33, 5, b"0" * 32):
        assert be._baseline_entry(p, b"abc", None, True, bad)["md5"] == _md5(b"abc"), bad


def test_a_waited_composite_refresh_stamps_the_md5_of_the_bytes_it_installed(cloud, tmp_path):
    be, p, key = _setup(tmp_path, cloud)
    a, b = _legacy(_records()), _legacy(_mutated())
    _etag, head_a = _publish(cloud, key, a)
    be.refresh(p)
    assert _manifest()[REL]["md5"] == _md5(a)  # the control: a cold refresh stamps the joined bytes

    _publish(cloud, key, b, head_a)
    be.refresh(p)

    assert p.read_bytes() == b
    entry = _manifest()[REL]
    assert entry["md5"] == _md5(b) != _md5(a)
    assert entry["mtime"] == p.stat().st_mtime_ns


def test_when_the_head_moves_during_the_join_the_stamp_is_the_newer_files_md5(cloud, tmp_path):
    be, p, key = _setup(tmp_path, cloud)
    a, b = _legacy(_records()), _legacy(_mutated())
    _etag, head_a = _publish(cloud, key, a)
    gone = sorted(set(comp.plan_write(None, a).segments) - set(comp.plan_write(None, b).segments))
    assert len(gone) == 1  # the control: exactly A's asp-7 segment is superseded

    def writer_commits_b_and_collects():
        _publish(cloud, key, b, head_a)
        cloud.delete_object(Bucket=BUCKET, Key=comp.segment_s3_key(key, gone[0]))

    cloud.after_first_get[key] = writer_commits_b_and_collects
    be.refresh(p)

    assert p.read_bytes() == b
    assert _manifest()[REL]["md5"] == _md5(b) != _md5(a), "the stamp is not the md5 of the head the bytes came from"


def test_when_the_reread_finds_a_whole_object_the_stamp_hashes_what_it_installed(cloud, tmp_path):
    be, p, key = _setup(tmp_path, cloud)
    a, whole = _legacy(_records()), _legacy(_mutated())
    _publish(cloud, key, a)
    gone = sorted(comp.plan_write(None, a).segments)[0]

    def writer_reverts_to_a_whole_object_and_collects():
        cloud.put_object(Bucket=BUCKET, Key=key, Body=whole)
        cloud.delete_object(Bucket=BUCKET, Key=comp.segment_s3_key(key, gone))

    cloud.after_first_get[key] = writer_reverts_to_a_whole_object_and_collects
    be.refresh(p)

    assert p.read_bytes() == whole
    assert _manifest()[REL]["md5"] == _md5(whole) != _md5(a)


def test_a_plain_object_and_a_head_shaped_object_off_the_allowlist_are_stamped_with_their_own_md5(cloud, tmp_path):
    be = _backend(tmp_path, cloud)
    notes = tmp_path / "world" / "notes.md"
    nkey = be._s3_key(notes)
    cloud.put_object(Bucket=BUCKET, Key=nkey, Body=b"first\n")
    be.refresh(notes)
    cloud.put_object(Bucket=BUCKET, Key=nkey, Body=b"second, after a peer\n")
    be.refresh(notes)  # the mirror exists and equals its baseline: the pull path
    assert notes.read_bytes() == b"second, after a peer\n"
    assert _manifest()[be._rel(notes)]["md5"] == _md5(b"second, after a peer\n")

    other = tmp_path / "world" / "other-store.jsonl"
    head = comp.plan_write(None, _legacy(_records())).head
    assert comp.is_head(head)
    cloud.put_object(Bucket=BUCKET, Key=be._s3_key(other), Body=head)
    be.refresh(other)  # not on the allowlist: its bytes are the file
    assert other.read_bytes() == head
    assert _manifest()[be._rel(other)]["md5"] == _md5(head)


# --- C. the mirror is read and hashed once -------------------------------------------------------------
def _outcome(r):
    """A Refresh in comparable form: which segments are fetched, and the md5 of each one reused."""
    return sorted(r.fetch.items()), sorted((k, _md5(v)) for k, v in r.reuse.items())


def _two_versions():
    a, b = _legacy(_records()), _legacy(_mutated())
    head_a = comp.plan_write(None, a).head
    return a, b, head_a, comp.plan_write(head_a, b).head


def test_plan_refresh_with_the_files_md5_equals_plan_refresh_without_it_and_hashes_nothing(monkeypatch):
    a, b, head_a, head_b = _two_versions()
    comp.split(a)  # a process that wrote or joined a keeps how it cut it
    want = _outcome(comp.plan_refresh(a, head_b))
    assert len(want[0]) == 1 and len(want[1]) == 19  # the control: one segment moved, nineteen are carried

    a_md5 = _md5(a)  # taken before the count starts: the caller already holds it
    passes = _Md5Passes(monkeypatch, len(a))
    got = comp.plan_refresh(a, head_b, a_md5)
    assert _outcome(got) == want
    assert passes.whole == [], "plan_refresh hashed a file it was handed the md5 of"

    passes.sizes.clear()
    comp.plan_refresh(a, head_b)
    assert len(passes.whole) == 1, "the control: without the hint the file is hashed"


@pytest.mark.parametrize("hint", ["none", "zeros", "text", "number", "md5-of-other-bytes", "md5-of-a-cached-other-file"])
def test_a_hint_that_is_missing_or_names_other_bytes_never_changes_the_join(hint):
    a, b, head_a, head_b = _two_versions()
    other = _legacy([_aspiration("other", 300)] + _records()[:5])
    comp.split(a)
    comp.split(other)  # its cut is cached under its own md5
    hints = {"none": None, "zeros": "0" * 32, "text": "not an md5", "number": 17,
             "md5-of-other-bytes": _md5(b"bytes nobody cut"), "md5-of-a-cached-other-file": _md5(other)}
    store = {**comp.plan_write(None, a).segments, **comp.plan_write(head_a, b).segments}
    fetched = []

    def fetch(name):
        fetched.append(name)
        return store[name]

    got, etag = comp.read_whole(head_b, "E2", fetch, lambda: (head_b, "E2"), local_raw=a, local_md5=hints[hint])

    assert got == b and etag == "E2"
    assert len(fetched) >= 1  # the moved segment is never taken from the mirror


def test_a_poisoned_cached_split_under_the_hinted_md5_is_checked_against_the_head():
    a, b, head_a, head_b = _two_versions()
    comp.split(a)
    key = (_md5(a), comp.SEGMENT_SPAN)
    carried = dict(comp._CARRIED[key])
    victim = sorted(k for k in carried if k.startswith("asp-3/"))[0]
    carried[victim] = carried[victim] + b"tampered\n"  # the right key, the wrong bytes
    comp._CARRIED[key] = carried

    plan = comp.plan_refresh(a, head_b, key[0])

    assert victim in plan.fetch and victim not in plan.reuse, "a segment that does not match the head was reused"
    store = {**comp.plan_write(None, a).segments, **comp.plan_write(head_a, b).segments}
    got, _etag = comp.read_whole(head_b, "E2", lambda name: store[name], lambda: (head_b, "E2"),
                                 local_raw=a, local_md5=key[0])
    assert got == b


def test_composite_whole_takes_the_mirror_from_local_read_and_not_from_the_path(cloud, tmp_path):
    be, p, key = _setup(tmp_path, cloud)
    a, b = _legacy(_records()), _legacy(_mutated())
    _etag, head_a = _publish(cloud, key, a)
    etag_b, head_b = _publish(cloud, key, b, head_a)
    assert not p.exists()  # nothing on the mirror to read: only local_read can supply a

    mark = len(cloud.log)
    raw, _ = be._composite_whole(key, head_b, etag_b, p)
    assert raw == b
    assert len([k for k in cloud.gets(mark) if "/.composite/" in k]) == 20  # the control: no mirror, every segment

    verified = {}
    mark = len(cloud.log)
    raw, _ = be._composite_whole(key, head_b, etag_b, p, None, verified, {"raw": a, "md5": _md5(a)})
    assert raw == b
    assert len([k for k in cloud.gets(mark) if "/.composite/" in k]) == 1, "local_read was not used as the mirror"
    assert verified == {"md5": _md5(b)}

    raw, _ = be._composite_whole(key, head_b, etag_b, p, None, {}, {"raw": a, "md5": "0" * 32})  # a wrong md5
    assert raw == b


def test_the_mirror_is_read_once_on_a_waited_composite_refresh(cloud, tmp_path, monkeypatch):
    be, p, key = _setup(tmp_path, cloud)
    a, b = _legacy(_records()), _legacy(_mutated())
    _etag, head_a = _publish(cloud, key, a)
    be.refresh(p)
    _publish(cloud, key, b, head_a)
    reads = []
    real = Path.read_bytes

    def counting(self):
        if self.as_posix().endswith("world/aspirations.jsonl"):  # str() is backslashed on Windows
            reads.append(1)
        return real(self)

    monkeypatch.setattr(Path, "read_bytes", counting)
    be.refresh(p)
    monkeypatch.setattr(Path, "read_bytes", real)

    assert p.read_bytes() == b
    assert len(reads) == 1, "the mirror was read %d times in one refresh" % len(reads)


class _Held:
    """What `_refresh_pass` still holds of the mirror's bytes, read from the dict it hands `_overwrite_decision`.
    `after_verdict` is that dict right after the verdict (the control: it must hold the bytes there, or an empty
    dict later proves nothing), and `seen[name]` is a copy of it at the moment the seam `name` is entered."""

    def __init__(self, be, monkeypatch):
        self.be, self.monkeypatch = be, monkeypatch
        self.out, self.verdict, self.after_verdict, self.seen = None, None, None, {}
        real = be._overwrite_decision

        def deciding(*args, **kw):
            self.out = kw["read_out"]
            self.verdict = real(*args, **kw)
            self.after_verdict = dict(self.out)
            return self.verdict

        monkeypatch.setattr(be, "_overwrite_decision", deciding)

    def at(self, name):
        real = getattr(self.be, name)

        def seam(*args, **kw):
            self.seen[name] = dict(self.out)
            return real(*args, **kw)

        self.monkeypatch.setattr(self.be, name, seam)


def test_an_identical_verdict_holds_no_copy_of_the_mirror_while_the_file_is_read_again(cloud, tmp_path, monkeypatch):
    be, p, key = _setup(tmp_path, cloud)
    a = _legacy(_records())
    _publish(cloud, key, a)
    be.refresh(p)  # the mirror holds the store's bytes, and the baseline is stamped
    cold, _p, _key = _setup(tmp_path, cloud)  # a new process over the same mirror: no fence, nothing remembered
    held = _Held(cold, monkeypatch)
    held.at("_baseline_current")  # the identical branch calls it right after it reads the file again
    cold.refresh(p)

    assert held.verdict == "identical"
    assert held.after_verdict == {"raw": a, "md5": _md5(a)}, "the verdict did not hold the bytes: nothing to let go of"
    assert held.seen["_baseline_current"] == {}, "a second copy of the mirror was held while the file was read again"
    assert p.read_bytes() == a


def test_a_plain_stores_tail_pull_runs_with_no_copy_of_the_mirror_held(cloud, tmp_path, monkeypatch):
    be = _backend(tmp_path, cloud)
    p = tmp_path / "world" / "board" / "general.jsonl"  # an append-mostly store (_RANGE_TAIL_STORES), and synced
    key = be._s3_key(p)
    first = b"".join(b'{"n": %d, "pad": "%s"}\n' % (n, b"x" * 200) for n in range(400))
    grown = first + b"".join(b'{"n": %d, "pad": "%s"}\n' % (n, b"y" * 200) for n in range(400, 440))
    cloud.put_object(Bucket=BUCKET, Key=key, Body=first)
    be.refresh(p)
    assert p.read_bytes() == first
    cloud.put_object(Bucket=BUCKET, Key=key, Body=grown)
    held = _Held(be, monkeypatch)
    held.at("_range_tail_pull")
    be.refresh(p)

    assert held.verdict == "download"
    assert held.after_verdict == {"raw": first, "md5": _md5(first)}, "the verdict did not hold the bytes: nothing to let go of"
    assert held.seen["_range_tail_pull"] == {}, "the mirror was held a second time while the tail was pulled"
    assert p.read_bytes() == grown


def test_a_tail_pull_takes_its_baseline_from_the_shared_parse(cloud, tmp_path, monkeypatch):
    be = _backend(tmp_path, cloud)
    p = tmp_path / "world" / "board" / "general.jsonl"
    key = be._s3_key(p)
    first = b"".join(b'{"n": %d, "pad": "%s"}\n' % (n, b"x" * 200) for n in range(400))
    grown = first + b"".join(b'{"n": %d, "pad": "%s"}\n' % (n, b"y" * 200) for n in range(400, 440))
    cloud.put_object(Bucket=BUCKET, Key=key, Body=first)
    be.refresh(p)
    ocs._manifest_peek(be._rel(p))
    cloud.put_object(Bucket=BUCKET, Key=key, Body=grown)
    parses, tails, real = _count_parses(monkeypatch), [], be._range_tail_pull

    def tail(*args, **kw):
        tails.append(real(*args, **kw))
        return tails[-1]

    monkeypatch.setattr(be, "_range_tail_pull", tail)
    be.refresh(p)

    assert p.read_bytes() == grown
    assert len(tails) == 1 and tails[0] is not None  # the control: the tail was pulled, not the whole object
    assert parses == [], "the tail pull parsed the whole manifest for one entry"


def test_a_composite_download_hands_the_mirror_bytes_to_the_join_and_lets_go_after_it(cloud, tmp_path, monkeypatch):
    be, p, key = _setup(tmp_path, cloud)
    a, b = _legacy(_records()), _legacy(_mutated())
    _etag, head_a = _publish(cloud, key, a)
    be.refresh(p)
    _publish(cloud, key, b, head_a)
    held = _Held(be, monkeypatch)
    held.at("_composite_whole")
    be.refresh(p)

    assert held.verdict == "download"
    assert held.seen["_composite_whole"] == {"raw": a, "md5": _md5(a)}, "the join was not handed the mirror's bytes"
    assert held.out == {}, "the mirror's old bytes were still held after the join"
    assert p.read_bytes() == b


# --- D. what the refresh costs, in passes over the whole file --------------------------------------------
def test_the_whole_file_is_hashed_twice_on_a_waited_composite_refresh_and_once_on_a_cold_one(cloud, tmp_path,
                                                                                            monkeypatch):
    be, p, key = _setup(tmp_path, cloud)
    a, b = _legacy(_records()), _legacy(_mutated())
    _etag, head_a = _publish(cloud, key, a)
    passes = _Md5Passes(monkeypatch, len(a))

    be.refresh(p)  # cold: no mirror to check, one join to verify, and the stamp takes the join's md5
    assert p.read_bytes() == a
    assert len(passes.whole) == 1, "cold refresh: %s" % passes.sizes

    _publish(cloud, key, b, head_a)
    passes.sizes.clear()
    be.refresh(p)  # waited: the check of the mirror, and the join's own check
    assert p.read_bytes() == b
    assert len(passes.whole) == 2, "waited refresh: %s" % passes.sizes
