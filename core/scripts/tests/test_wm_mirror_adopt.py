"""wm-mirror-adopt: CW1a-adopt as one script ().

Every grant-029 worker restart on 2026-10-30 stopped at /start CW1a because the box's
working-memory mirror was THREE-WAY (local != baseline AND store != baseline), and the
model had to carry out the adopt procedure by hand. The script classifies, HALTs unless
the evidence allows, archives first, adopts, and verifies by an independent read-back.

Three layers, all hermetic (no network, no moto, no real agent dir):
  1. decide(): the classification table, one row per shape. The rows that must HALT are
     the ones where adopting would discard unpushed local writes.
  2. run(): the sequence against an in-memory box. The ordering (RECEIPT before the
     copy, the copy before the pull), the read-back that catches a pull that lied, and
     an edit landing between classify and archive.
  3. RealGateway: the WIRING that layer 2 cannot see (g-115-3737): the same decisions
     reached through a fake backend, the manifest, the version listing, and the exact
     owncloud-pull.sh command line.

Layers 1 and 2 import only the module under test; layer 3 needs owncloud_sync.
"""
from __future__ import annotations

import hashlib
import re
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))

import wm_mirror_adopt as w  # noqa: E402
from _runtime_bash import bash_cmd  # noqa: E402
from wm_mirror_adopt import Decision, Reading, decide, run  # noqa: E402


def md5(b: bytes) -> str:
    return hashlib.md5(b).hexdigest()


# --- layer 1: the classification table ------------------------------------

def R(**kw) -> Reading:
    """A THREE-WAY reading by default: local, baseline and store all differ."""
    base = dict(local_md5="L", local_size=10, baseline_md5="B", store_exists=True,
                store_version="S", store_size=20, store_eq_local=False,
                store_eq_baseline=False, retained="none")
    base.update(kw)
    return Reading(**base)


TABLE = [
    ("three-way, no proof",              R(),                                      ("ADOPT", "three-way")),
    ("three-way, retained version",      R(retained="nonlatest"),                  ("ADOPT", "retained-version")),
    ("three-way, listing denied",        R(retained="unavailable"),                ("ADOPT", "three-way")),
    ("store == baseline, retained",      R(store_eq_baseline=True, retained="nonlatest"),
                                                                                   ("ADOPT", "retained-version")),
    ("store == baseline, no proof",      R(store_eq_baseline=True),                ("HALT", "local-ahead")),
    ("store == baseline, listing denied", R(store_eq_baseline=True, retained="unavailable"),
                                                                                   ("HALT", "local-ahead")),
    ("store == baseline, only the stamp differs", R(store_eq_baseline=True, stamp_only=True),
                                                                                   ("ADOPT", "session-start-only")),
    ("store == baseline, more than the stamp", R(store_eq_baseline=True, stamp_only=False),
                                                                                   ("HALT", "local-ahead")),
    ("local == baseline (stale pull)",   R(baseline_md5="L"),                      ("HALT", "stale-pull")),
    ("local == store",                   R(store_eq_local=True),                   ("IN-SYNC", "local-equals-store")),
    ("local == store, baseline stale",   R(store_eq_local=True, baseline_md5=None), ("IN-SYNC", "local-equals-store")),
    ("local == the LATEST version",      R(retained="latest"),                     ("IN-SYNC", "local-equals-latest-version")),
    ("no baseline entry",                R(baseline_md5=None),                     ("HALT", "no-baseline-entry")),
    ("store absent",                     R(store_exists=False),                    ("HALT", "store-absent")),
    ("no local mirror",                  R(local_md5=None),                        ("HALT", "no-local-mirror")),
    ("store vs local not comparable",    R(store_eq_local=None),                   ("HALT", "store-compare-indeterminate")),
    ("store vs baseline not comparable", R(store_eq_baseline=None),                ("HALT", "store-compare-indeterminate")),
    ("a fact was unreadable",            R(error="OSError: manifest"),             ("HALT", "unreadable")),
    ("this box holds a reducer file",    R(reducer_files=("runner-token",)),       ("HALT", "reducer-files-present")),
    ("local backend",                    R(backend="local"),                       ("HALT", "local-backend")),
]


@pytest.mark.parametrize("name,reading,want", TABLE, ids=[t[0] for t in TABLE])
def test_decide_table(name, reading, want):
    assert decide(reading) == Decision(*want)


def test_every_halt_reason_has_a_hint():
    reasons = {want[1] for _, _, want in TABLE if want[0] == "HALT"}
    assert reasons <= set(w.HINTS), reasons - set(w.HINTS)


def test_reducer_files_outrank_a_provable_adopt():
    # The most destructive misfire: the reducer's own WM looks three-way too.
    assert decide(R(reducer_files=("running-session-id",), retained="nonlatest")).reason \
        == "reducer-files-present"


def test_reducer_files_outrank_a_stamp_only_adopt():
    # A reducer's own /start stamps session_start too, so its WM can read stamp-only.
    assert decide(R(reducer_files=("runner-token",), store_eq_baseline=True,
                    stamp_only=True)).reason == "reducer-files-present"


# : the only line allowed to differ is a top-level session_start stamp, on both sides.
WM = (b"encoding_queue: []\n"
      b"session_start: '2026-11-06T05:20:17'\n"
      b"session_start_at: '2026-10-01T00:00:00'\n"
      b"slots:\n"
      b"  note: the session_start of box-1\n"
      b"  inner:\n"
      b"    session_start: '2026-11-01T00:00:00'\n")


def edit(data: bytes, old: bytes, new: bytes) -> bytes:
    assert data.count(old) == 1, old
    return data.replace(old, new)


STAMP = b"'2026-11-06T05:20:17'"
STAMP_CASES = [
    ("only the top-level stamp differs",   edit(WM, STAMP, b"null"),                                  True),
    ("a plain timestamp stamp",            edit(WM, STAMP, b"2026-11-06 05:20:17"),                   True),
    ("the stamp line's ending differs too", edit(WM, STAMP + b"\n", b"null\r\n"),                     True),
    ("identical bytes",                    WM,                                                         False),
    ("the store lacks the stamp line",     edit(WM, b"session_start: " + STAMP + b"\n", b""),          False),
    ("another top-level key differs",      edit(WM, b"[]", b"[x]"),                                    False),
    ("a nested session_start differs",     edit(WM, b"'2026-11-01T00:00:00'", b"null"),                False),
    ("a longer key differs",               edit(WM, b"'2026-10-01T00:00:00'", b"null"),                False),
    ("a line that mentions it differs",    edit(WM, b"box-1", b"box-2"),                               False),
    ("the stamp and another line differ",  edit(edit(WM, STAMP, b"null"), b"[]", b"[x]"),              False),
    ("a stamp that opens a quote",         edit(WM, STAMP, b"'2026-11-06"),                            False),
    ("a stamp that opens a block",         edit(WM, STAMP, b"|"),                                      False),
    ("an empty stamp value",               edit(WM, b" " + STAMP, b""),                                False),
]


@pytest.mark.parametrize("name,store,want", STAMP_CASES, ids=[c[0] for c in STAMP_CASES])
def test_only_a_top_level_stamp_line_may_differ(name, store, want):
    assert w.differs_only_in_stamp(WM, store) is want


MUTANTS = {    # each one widens the real pattern a little
    "nested keys too":  rb"[ \t]*" + w.STAMP_LINE.pattern,
    "a longer key too": w.STAMP_LINE.pattern.replace(b"session_start:", rb"session_start\w*:", 1),
    "any mention":      rb".*session_start.*\r?\n?",
    "any value":        rb"session_start:.*\r?\n?",
}


@pytest.mark.parametrize("mutant", sorted(MUTANTS))
def test_a_stamp_line_wider_than_the_top_level_scalar_is_killed(monkeypatch, mutant):
    # The mutation control: each mutant must pass at least one case above that has to fail.
    assert MUTANTS[mutant] != w.STAMP_LINE.pattern
    monkeypatch.setattr(w, "STAMP_LINE", re.compile(MUTANTS[mutant]))
    wrong = [n for n, store, want in STAMP_CASES if w.differs_only_in_stamp(WM, store) is not want]
    assert wrong, f"mutant '{mutant}' survives every case"


# --- layer 2: the sequence against an in-memory box ------------------------

class FakeGW:
    """A real local file under tmp_path; the store, the baseline and the version
    listing are held in memory. adopt() plays the daemon's lane."""
    agent = "alpha"

    def __init__(self, tmp_path, *, local=b"local-wm\n", store=b"store-wm\n",
                 baseline=b"base-wm\n", retained=("none", ""), reducer=(),
                 backend="own-cloud", compare=True, pull_rc=0, pull_adopts=True,
                 restamp=True, store_exists=True, edit_after_read=None, stamp=(None, "")):
        self.state_dir = tmp_path / "agents" / "alpha" / "session"
        self.temp_dir = tmp_path / "agents" / "alpha" / "temp"
        self.state_dir.mkdir(parents=True)
        self.local_path = self.state_dir / "working-memory.yaml"
        self.local_path.write_bytes(local)
        self.store, self.baseline, self.retained = store, baseline, retained
        self.reducer, self.backend, self.compare = tuple(reducer), backend, compare
        self.pull_rc, self.pull_adopts, self.restamp = pull_rc, pull_adopts, restamp
        self.store_exists, self.edit_after_read, self.stamp = store_exists, edit_after_read, stamp
        self.calls, self.reads, self.at_pull = [], 0, None

    def now(self):
        return "2026-11-02T22:00:00"

    def host(self):
        return "box-1"

    def read(self) -> Reading:
        self.reads += 1
        lm = md5(self.local_path.read_bytes())
        r = Reading(backend=self.backend, reducer_files=self.reducer, local_md5=lm,
                    local_size=self.local_path.stat().st_size,
                    baseline_md5=md5(self.baseline) if self.baseline is not None else None,
                    store_exists=self.store_exists, retained=self.retained[0],
                    retained_note=self.retained[1], stamp_only=self.stamp[0],
                    stamp_note=self.stamp[1])
        if self.store_exists and self.compare:
            r.store_version, r.store_size = md5(self.store), len(self.store)
            r.store_eq_local = md5(self.store) == lm
            r.store_eq_baseline = None if r.baseline_md5 is None else md5(self.store) == r.baseline_md5
        elif self.store_exists:
            r.store_version, r.store_size = "multipart-2", len(self.store)
        if self.edit_after_read is not None and self.reads == 1:
            self.local_path.write_bytes(self.edit_after_read)     # lands after the classify
        return r

    def adopt(self):
        self.calls.append("adopt")
        self.at_pull = sorted(p.name for d in self.temp_dir.glob("wm-pre-adopt-*") for p in d.iterdir())
        if self.pull_rc:
            return self.pull_rc, "daemon error"
        if self.pull_adopts:
            self.local_path.write_bytes(self.store)
            if self.restamp:
                self.baseline = self.store
        return 0, "pulled=1 in_sync=0 scanned=1 s3_absent=0 local_ahead=0 errors=0"


def go(gw, **kw):
    lines: list = []
    rc = run(gw, out=lines.append, **kw)
    return rc, "\n".join(lines)


def archives(gw):
    return sorted(gw.temp_dir.glob("wm-pre-adopt-*")) if gw.temp_dir.exists() else []


def test_three_way_is_archived_then_adopted_then_verified(tmp_path):
    gw = FakeGW(tmp_path)
    rc, out = go(gw)
    assert rc == 0, out
    assert "RESULT=ADOPTED reason=three-way baseline=AGREE" in out
    assert gw.local_path.read_bytes() == b"store-wm\n"
    assert gw.baseline == b"store-wm\n"
    (arch,) = archives(gw)
    assert arch.name == "wm-pre-adopt-2026-11-02-box-1"
    assert (arch / "working-memory.yaml").read_bytes() == b"local-wm\n"        # the bytes that were replaced
    receipt = (arch / "RECEIPT.md").read_text(encoding="utf-8")
    assert md5(b"local-wm\n") in receipt and md5(b"base-wm\n") in receipt     # local md5, baseline md5
    assert "ADOPTED 2026-11-02T22:00:00Z" in receipt                          # the outcome was appended
    assert "Never restore it into agents/alpha/session/" in receipt


def test_archive_and_receipt_exist_before_the_pull_runs(tmp_path):
    gw = FakeGW(tmp_path)
    go(gw)
    assert gw.at_pull == ["RECEIPT.md", "working-memory.yaml"]


def test_receipt_is_written_before_the_copy(tmp_path, monkeypatch):
    # The RECEIPT is the sentinel temp-drain-purge honours; a copy landing first
    # would sit unprotected until the receipt arrived.
    seen = []
    real = w.shutil.copy2

    def spy(src, dst, *a, **k):
        seen.append((Path(dst).parent / "RECEIPT.md").exists())
        return real(src, dst, *a, **k)

    monkeypatch.setattr(w.shutil, "copy2", spy)
    go(FakeGW(tmp_path))
    assert seen == [True]


def test_a_retained_version_proof_is_named_in_the_receipt(tmp_path):
    gw = FakeGW(tmp_path, retained=("nonlatest", "matches version v1 of 2026-10-19T22:30:03Z"))
    rc, out = go(gw)
    assert rc == 0 and "reason=retained-version" in out
    (arch,) = archives(gw)
    assert "retained-version (matches version v1 of 2026-10-19T22:30:03Z)" in \
        (arch / "RECEIPT.md").read_text(encoding="utf-8")


def test_a_stamp_only_mirror_is_archived_then_adopted(tmp_path):
    gw = FakeGW(tmp_path, store=b"base-wm\n", stamp=(True, "only the stamp"))  # store holds the baseline
    rc, out = go(gw)
    assert rc == 0, out
    assert "stamp_only=True (only the stamp)" in out
    assert "RESULT=ADOPTED reason=session-start-only baseline=AGREE" in out
    assert gw.at_pull == ["RECEIPT.md", "working-memory.yaml"]                  # archived before the pull
    (arch,) = archives(gw)
    assert "classification: session-start-only" in (arch / "RECEIPT.md").read_text(encoding="utf-8")
    assert (arch / "working-memory.yaml").read_bytes() == b"local-wm\n"


def test_a_mirror_ahead_by_more_than_the_stamp_still_halts(tmp_path):
    gw = FakeGW(tmp_path, store=b"base-wm\n", stamp=(False, "more than the stamp"))
    rc, out = go(gw)
    assert rc == w.RC_HALT and "RESULT=HALT reason=local-ahead" in out
    assert gw.calls == [] and archives(gw) == []


HALT_BOXES = {
    "stale-pull":            dict(local=b"same\n", baseline=b"same\n"),
    "local-ahead":           dict(store=b"base-wm\n"),                  # store still holds the baseline
    "reducer-files-present": dict(reducer=("running-session-id",)),
    "store-absent":          dict(store_exists=False),
    "no-baseline-entry":     dict(baseline=None),
    "store-compare-indeterminate": dict(compare=False),
    "local-backend":         dict(backend="local"),
}


@pytest.mark.parametrize("reason", sorted(HALT_BOXES))
def test_halt_changes_nothing(tmp_path, reason):
    gw = FakeGW(tmp_path, **HALT_BOXES[reason])
    before = gw.local_path.read_bytes()
    rc, out = go(gw)
    assert rc == w.RC_HALT, out
    assert f"RESULT=HALT reason={reason}" in out
    assert "next:" in out
    assert gw.calls == [] and archives(gw) == []                    # no pull, no archive
    assert gw.local_path.read_bytes() == before


def test_check_classifies_and_writes_nothing(tmp_path):
    gw = FakeGW(tmp_path)
    rc, out = go(gw, check_only=True)
    assert rc == 0 and "RESULT=WOULD-ADOPT reason=three-way" in out
    assert gw.calls == [] and archives(gw) == []
    assert gw.local_path.read_bytes() == b"local-wm\n"


def test_in_sync_is_a_noop_that_continues(tmp_path):
    gw = FakeGW(tmp_path, local=b"s\n", store=b"s\n")
    rc, out = go(gw)
    assert rc == 0 and "RESULT=IN-SYNC" in out
    assert gw.calls == [] and archives(gw) == []


def test_a_pull_that_exits_nonzero_is_reported_with_its_archive(tmp_path):
    gw = FakeGW(tmp_path, pull_rc=1)
    rc, out = go(gw)
    assert rc == w.RC_ERROR
    assert "RESULT=FAILED step=pull rc=1" in out
    (arch,) = archives(gw)
    assert "FAILED: step=pull rc=1" in (arch / "RECEIPT.md").read_text(encoding="utf-8")


def test_a_pull_that_exits_zero_but_did_not_adopt_fails_the_read_back(tmp_path):
    # guard-6884: a refresh can be a silent no-op (no_clobber keeps the stale copy).
    # The pull's own summary says pulled=1; only the independent read-back knows.
    gw = FakeGW(tmp_path, pull_adopts=False)
    rc, out = go(gw)
    assert rc == w.RC_ERROR
    assert "RESULT=FAILED step=verify local still differs from the store" in out
    assert "RESULT=ADOPTED" not in out


def test_an_adopt_that_leaves_the_baseline_stale_fails_the_read_back(tmp_path):
    gw = FakeGW(tmp_path, restamp=False)
    rc, out = go(gw)
    assert rc == w.RC_ERROR
    assert "step=verify the baseline does not equal local" in out


def test_an_edit_landing_between_classify_and_archive_aborts_before_the_pull(tmp_path):
    gw = FakeGW(tmp_path, edit_after_read=b"a newer local write\n")
    rc, out = go(gw)
    assert rc == w.RC_ERROR
    assert "RESULT=FAILED step=archive nothing adopted" in out
    assert gw.calls == []                                           # the pull never ran
    assert gw.local_path.read_bytes() == b"a newer local write\n"   # the newer write is intact


def test_a_second_adopt_the_same_day_never_clobbers_the_first_archive(tmp_path):
    gw = FakeGW(tmp_path)
    go(gw)
    gw.local_path.write_bytes(b"drifted again\n")                   # the mirror wedges a second time
    gw.baseline = b"older\n"
    go(gw)
    names = [a.name for a in archives(gw)]
    assert names == ["wm-pre-adopt-2026-11-02-box-1", "wm-pre-adopt-2026-11-02-box-1-2"]
    first, second = archives(gw)
    assert (first / "working-memory.yaml").read_bytes() == b"local-wm\n"
    assert (second / "working-memory.yaml").read_bytes() == b"drifted again\n"


def test_main_requires_an_agent(monkeypatch, capsys):
    monkeypatch.delenv("MIND_AGENT", raising=False)
    assert w.main([]) == w.RC_USAGE
    assert "--agent <name> is required" in capsys.readouterr().err


def test_main_takes_the_agent_from_the_environment_and_passes_check(tmp_path, monkeypatch):
    monkeypatch.setenv("MIND_AGENT", "alpha")
    gw = FakeGW(tmp_path)
    assert w.main(["--check"], gw=gw) == 0
    assert gw.calls == [] and archives(gw) == []


# --- layer 3: the real gateway's wiring ------------------------------------

REL = "agents/alpha/session/working-memory.yaml"
LOCAL, BASE, STORE = b"local\n", b"base\n", b"store\n"


class FakeBackend:
    name = "own-cloud"
    env_id = "ayoai-mind"

    def __init__(self, store=STORE, *, version=None, plain_md5=None, chain="denied", raw=None):
        self._st = SimpleNamespace(version=f'"{version or md5(store)}"', size=len(store),
                                   plain_md5=plain_md5)
        self._chain = chain
        self._raw = (store, self._st.version) if raw is None else raw

    def _get_remote_raw(self, key):
        if isinstance(self._raw, Exception):
            raise self._raw
        return self._raw

    def _rel(self, path):
        return REL

    def _s3_key(self, path):
        return "customer/ayoai-mind/" + REL

    def stat(self, path):
        return self._st

    def _composite_object_versions(self, key):
        if self._chain == "denied":
            raise PermissionError("ListBucketVersions denied")
        return self._chain


def entry(data: bytes, *, latest=False, vid="v1", at=1_760_000_000.0, marker=False):
    return {"version_id": vid, "is_latest": latest, "marker": marker,
            "etag": None if marker else f'"{md5(data)}"', "size": len(data), "last_modified": at}


@pytest.fixture
def real(tmp_path, monkeypatch):
    ocs = pytest.importorskip("owncloud_sync")
    monkeypatch.setattr(ocs, "_load_manifest_strict", lambda: {REL: {"mtime": 1, "md5": md5(BASE)}})

    def make(be=None, local=LOCAL):
        gw = w.RealGateway("alpha", be=be or FakeBackend())
        gw.state_dir = tmp_path / "session"
        gw.state_dir.mkdir(exist_ok=True)
        gw.local_path = gw.state_dir / "working-memory.yaml"
        gw.temp_dir = tmp_path / "temp"
        if local is not None:
            gw.local_path.write_bytes(local)
        return gw
    return make


def test_real_three_way_with_a_denied_listing_is_still_adoptable(real):
    r = real().read()
    assert (r.store_eq_local, r.store_eq_baseline, r.retained) == (False, False, "unavailable")
    assert decide(r) == Decision("ADOPT", "three-way")


def test_real_local_equal_to_a_retained_older_version_is_proven(real):
    chain = [entry(STORE, latest=True, vid="v3", at=3.0), entry(LOCAL, vid="v2", at=2.0),
             entry(BASE, vid="v1", at=1.0)]
    r = real(FakeBackend(chain=chain)).read()
    assert r.retained == "nonlatest" and "matches version v2" in r.retained_note
    assert decide(r) == Decision("ADOPT", "retained-version")


def test_real_a_listing_that_matches_nothing_is_three_way_only(real):
    r = real(FakeBackend(chain=[entry(STORE, latest=True), entry(BASE, vid="v0")])).read()
    assert r.retained == "none"
    assert decide(r).reason == "three-way"


def test_real_a_listing_ending_in_a_delete_marker_proves_nothing(real):
    chain = [entry(b"", latest=True, marker=True), entry(LOCAL, vid="v2")]
    assert real(FakeBackend(chain=chain)).read().retained == "unavailable"


def test_real_local_equal_to_the_latest_version_reads_in_sync(real):
    r = real(FakeBackend(chain=[entry(LOCAL, latest=True)])).read()
    assert r.retained == "latest" and decide(r).action == "IN-SYNC"


def test_real_a_multipart_etag_is_indeterminate_not_a_difference(real):
    r = real(FakeBackend(version="0123456789abcdef0123456789abcdef-3")).read()
    assert r.store_eq_local is None
    assert decide(r).reason == "store-compare-indeterminate"


def test_real_an_encoded_object_is_compared_by_plaintext_md5_or_not_at_all(real, monkeypatch):
    # A gzip-at-rest object's ETag digests the compressed bytes (). With the
    # plaintext md5 recorded it is compared; without one there is nothing to compare,
    # which reads as indeterminate and never as a difference.
    monkeypatch.setattr(pytest.importorskip("_owncloud_codec"), "should_encode",
                        lambda *a, **k: True)
    etag = "c0ffee" * 5 + "aa"
    assert real(FakeBackend(version=etag, plain_md5=md5(LOCAL))).read().store_eq_local is True
    assert real(FakeBackend(version=etag, plain_md5=md5(b"other\n"))).read().store_eq_local is False
    assert real(FakeBackend(version=etag)).read().store_eq_local is None


def test_real_the_mirror_equal_to_the_baseline_is_a_stale_pull(real, monkeypatch):
    ocs = pytest.importorskip("owncloud_sync")
    monkeypatch.setattr(ocs, "_load_manifest_strict", lambda: {REL: {"mtime": 1, "md5": md5(LOCAL)}})
    assert decide(real().read()).reason == "stale-pull"


def test_real_an_unreadable_manifest_halts_instead_of_guessing(real, monkeypatch):
    ocs = pytest.importorskip("owncloud_sync")

    def boom():
        raise ValueError("manifest is not valid JSON")
    monkeypatch.setattr(ocs, "_load_manifest_strict", boom)
    r = real().read()
    assert "ValueError" in r.error and decide(r).reason == "unreadable"


def test_real_reducer_shaped_files_are_found(real):
    gw = real()
    (gw.state_dir / "runner-token").write_text("t")
    assert gw.read().reducer_files == ("runner-token",)


def test_real_a_missing_local_mirror_halts(real):
    assert decide(real(local=None).read()).reason == "no-local-mirror"


# : a worker's /start stamped session_start into the agent-wide mirror before its
# join, while the store still holds the baseline: the local-ahead shape.
WM_BASE = b"session_id: null\nsession_start: null\nslots:\n  note: a session_start example\n"
WM_STAMPED = WM_BASE.replace(b"session_start: null", b"session_start: '2026-11-06T05:20:17'")
UNLANDED = b"  added: a write that has not landed\n"


@pytest.fixture
def stamped(real, monkeypatch):
    ocs = pytest.importorskip("owncloud_sync")
    monkeypatch.setattr(ocs, "_load_manifest_strict", lambda: {REL: {"mtime": 1, "md5": md5(WM_BASE)}})

    def make(local=WM_STAMPED, **kw):
        return real(FakeBackend(WM_BASE, **kw), local=local)
    return make


def test_real_a_mirror_ahead_only_by_its_stamp_is_adoptable(stamped):
    r = stamped().read()
    assert (r.store_eq_local, r.store_eq_baseline, r.retained) == (False, True, "unavailable")
    assert r.stamp_only is True
    assert decide(r) == Decision("ADOPT", "session-start-only")


def test_real_a_mirror_ahead_by_more_than_its_stamp_halts(stamped):
    r = stamped(local=WM_STAMPED + UNLANDED).read()
    assert r.stamp_only is False
    assert decide(r) == Decision("HALT", "local-ahead")


def test_real_bytes_that_are_not_the_classified_object_prove_nothing(stamped):
    # A raw read that served a cache or a fallback instead of the object: one stamp away
    # from local, so trusting it would adopt the baseline over a real local write.
    local, impostor = WM_STAMPED + UNLANDED, WM_BASE + UNLANDED
    assert w.differs_only_in_stamp(local, impostor)               # only the md5 check stops it
    r = stamped(local=local, raw=(impostor, '"etag"')).read()
    assert r.stamp_only is None and "not the classified store object" in r.stamp_note
    assert decide(r).reason == "local-ahead"


@pytest.mark.parametrize("raw,note", [(PermissionError("read denied"), "PermissionError"),
                                      ((b"", None), "found no store object")],
                         ids=["read-denied", "object-absent"])
def test_real_an_unread_store_copy_proves_nothing(stamped, raw, note):
    r = stamped(raw=raw).read()
    assert r.stamp_only is None and note in r.stamp_note
    assert decide(r).reason == "local-ahead"


def test_real_a_backend_without_a_raw_read_proves_nothing(stamped):
    gw = stamped()
    gw.be._get_remote_raw = None
    r = gw.read()
    assert r.stamp_only is None and r.stamp_note == "backend has no raw read"
    assert decide(r).reason == "local-ahead"


def test_real_the_pull_is_scoped_to_the_one_file(real, monkeypatch):
    seen = {}

    def fake_run(cmd, **kw):
        seen["cmd"] = cmd
        return subprocess.CompletedProcess(cmd, 0, "pulled=1\n", "")
    monkeypatch.setattr(w.subprocess, "run", fake_run)
    assert real().adopt() == (0, "pulled=1")
    assert seen["cmd"] == bash_cmd(SCRIPTS / "owncloud-pull.sh", "--agent", "alpha",
                                   "--only", "working-memory.yaml",
                                   "--adopt-store", "working-memory.yaml")


def test_the_wrapper_reaches_the_module():
    p = subprocess.run(bash_cmd(SCRIPTS / "wm-mirror-adopt.sh", "--help"),
                       capture_output=True, text=True, timeout=60)
    assert p.returncode == 0 and "--check" in p.stdout
