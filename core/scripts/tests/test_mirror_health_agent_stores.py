"""mirror_health --agent-stores: every agent-dir file the sync ships, against the
store (g-115-16885 step 3).

The untrack that goal prepares is judged by whether every loop-written agent store
agrees with the store, so the instrument has to say what it covered and must not
read "agree" over files it never compared. The CONTROLS carry that: an empty
listing over local files, a listing that raises, and a run with nothing mirrored
all read unknown; per-box staging and machine-local files are not covered; an
encoded object (ETag of compressed bytes) still agrees by its plaintext md5.
"""
from __future__ import annotations

import hashlib
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))

import mirror_health as mh  # noqa: E402
import owncloud_sync as osy  # noqa: E402


def _md5(data: bytes) -> str:
    return hashlib.md5(data).hexdigest()


class Stat:
    def __init__(self, version, plain_md5=None):
        self.version = version
        self.plain_md5 = plain_md5


class Backend:
    """Store objects are {"<agent>/<rel>": (etag, plain_md5)}."""

    name = "own-cloud"

    def __init__(self, root, objects, fail=None):
        self.root, self.objects, self.fail = root, objects, fail or set()
        self.stats = []

    def list_objects(self, path):
        agent = Path(path).relative_to(self.root).as_posix()
        if agent in self.fail:
            raise RuntimeError("listing failed")
        prefix = agent + "/"
        return [(k[len(prefix):], '"%s"' % e, 1)
                for k, (e, _p) in sorted(self.objects.items())
                if k.startswith(prefix)]

    def stat(self, path):
        key = Path(path).relative_to(self.root).as_posix()
        self.stats.append(key)
        if key not in self.objects:
            return None
        etag, plain = self.objects[key]
        return Stat(etag, plain)

    def _rel(self, path):
        return "agents/" + Path(path).relative_to(self.root).as_posix()


@pytest.fixture
def box(tmp_path, monkeypatch):
    """(root, write(rel, bytes), baselines) with a manifest we control."""
    root = tmp_path / "agents"
    root.mkdir()
    baselines = {}

    def write(rel, data):
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        return _md5(data)

    monkeypatch.setattr(osy, "_load_manifest_strict",
                        lambda: {k: {"mtime": 1, "md5": v}
                                 for k, v in baselines.items()})
    monkeypatch.setattr(osy, "_owned_agents", lambda be=None: {"alpha"})
    return root, write, baselines


def run(root, objects, **kw):
    be = Backend(root, objects, fail=kw.pop("fail", None))
    return mh.observe_agent_stores(be, root=root, **kw), be


def test_identical_files_agree_without_a_stat_and_the_line_says_what_it_covered(box, capsys, monkeypatch):
    root, write, _ = box
    a = write("alpha/experience.jsonl", b"one\n")
    b = write("alpha/experience/exp-1.md", b"two\n")
    write("shared/temp/run.log", b"staging only\n")  # a dir with nothing covered
    rec, be = run(root, {"alpha/experience.jsonl": (a, None),
                         "alpha/experience/exp-1.md": (b, None)})
    assert rec["verdict"] == "agree" and rec["mirrored"] == 2
    assert rec["differing"] == {} and be.stats == []
    assert rec["kinds"]["experience/"] == {"mirrored": 1, "differ": 0}
    assert rec["agents"]["alpha"]["owned"] is True
    monkeypatch.setattr(mh, "observe_agent_stores", lambda **kw: rec)
    assert mh.main(["--agent-stores"]) == 0
    out = capsys.readouterr().out
    assert "covered 1 agent dir(s), 2 mirrored file(s): 2 agree" in out
    assert ("not covered: session/, temp/ and machine-local files such as "
            "changelog.jsonl") in out


@pytest.mark.parametrize("baseline, store, expected", [
    ("local", "other", "STORE-AHEAD"),
    ("store", "other", "LOCAL-AHEAD"),
    ("third", "other", "BOTH-DIVERGED"),
    (None, "other", "NO-BASELINE"),
])
def test_a_differing_file_gets_the_three_way_state(box, baseline, store, expected):
    root, write, baselines = box
    local = write("bravo/journal.jsonl", b"local bytes\n")
    remote = _md5(b"store bytes\n")
    if baseline:
        baselines["agents/bravo/journal.jsonl"] = {
            "local": local, "store": remote, "third": _md5(b"older\n")}[baseline]
    rec, _ = run(root, {"bravo/journal.jsonl": (remote, None)})
    assert rec["verdict"] == "differs"
    assert rec["differing"] == {"bravo/journal.jsonl": expected}
    assert rec["agents"]["bravo"] == {"owned": False, "mirrored": 1, "differ": 1, "store_only": 0}


def test_equal_bytes_with_an_older_baseline_still_agree(box):
    root, write, baselines = box
    local = write("alpha/self.md", b"same\n")
    baselines["agents/alpha/self.md"] = _md5(b"before\n")
    rec, _ = run(root, {"alpha/self.md": (local, None)})
    assert rec["verdict"] == "agree" and rec["states"] == {"BASELINE-DIFFERS": 1}


def test_an_encoded_object_agrees_by_its_plaintext_md5_after_one_stat(box):
    root, write, _ = box
    local = write("alpha/health/2026-01-01.jsonl", b"row\n")
    rec, be = run(root, {"alpha/health/2026-01-01.jsonl": (_md5(b"gzip"), local)})
    assert rec["verdict"] == "agree"
    assert be.stats == ["alpha/health/2026-01-01.jsonl"]


def test_staging_and_machine_local_files_are_not_covered(box):
    root, write, _ = box
    kept = write("alpha/aspirations.jsonl", b"q\n")
    for rel in ("alpha/temp/note.md", "alpha/session/agent-state",
                "alpha/sessions/sid/x.yaml", "alpha/changelog.jsonl",
                "alpha/local-paths.conf", "alpha/.history/h.jsonl",
                "alpha/x.lock"):
        write(rel, b"box\n")
    objects = {"alpha/aspirations.jsonl": (kept, None),
               "alpha/temp/note.md": (_md5(b"z"), None),
               "alpha/changelog.jsonl": (_md5(b"z"), None)}
    rec, _ = run(root, objects)
    assert rec["verdict"] == "agree" and rec["mirrored"] == 1
    assert rec["store_only"] == 0


def test_a_local_file_the_store_lacks_differs_and_a_store_only_object_is_counted(box):
    root, write, _ = box
    write("alpha/journal/2026-01-01.md", b"unpushed\n")
    rec, _ = run(root, {"alpha/experience/exp-9.md": (_md5(b"other box"), None)})
    assert rec["differing"] == {"alpha/journal/2026-01-01.md": "NO-STORE"}
    assert rec["store_only"] == 1 and rec["verdict"] == "differs"


def test_an_empty_listing_over_local_files_is_unknown_not_a_pile_of_no_store(box):
    root, write, _ = box
    write("alpha/experience.jsonl", b"one\n")
    rec, _ = run(root, {})
    assert rec["verdict"] == "unknown" and rec["differing"] == {}
    assert "store listing is empty" in rec["unobserved"]["alpha"]


def test_a_listing_that_raises_is_unknown(box):
    root, write, _ = box
    a = write("alpha/experience.jsonl", b"one\n")
    write("bravo/experience.jsonl", b"two\n")
    rec, _ = run(root, {"alpha/experience.jsonl": (a, None)}, fail={"bravo"})
    assert rec["verdict"] == "unknown"
    assert "listing failed" in rec["unobserved"]["bravo"]
    assert rec["mirrored"] == 1


def test_a_file_the_store_read_failed_on_is_unread_not_differing(box, capsys, monkeypatch):
    root, write, _ = box
    a = write("alpha/self.md", b"same\n")
    write("alpha/journal.jsonl", b"local\n")
    be = Backend(root, {"alpha/self.md": (a, None),
                        "alpha/journal.jsonl": (_md5(b"other\n"), None)})
    monkeypatch.setattr(be, "stat", lambda path: (_ for _ in ()).throw(
        RuntimeError("stat failed")))
    rec = mh.observe_agent_stores(be, root=root)
    assert rec["verdict"] == "unknown" and rec["differing"] == {}
    assert "stat failed" in rec["unobserved"]["alpha/journal.jsonl"]
    assert rec["agents"]["alpha"]["differ"] == 0
    monkeypatch.setattr(mh, "observe_agent_stores", lambda **kw: rec)
    assert mh.main(["--agent-stores"]) == 2
    out = capsys.readouterr().out
    assert "2 mirrored file(s): 1 agree with the store, 0 differ" in out
    assert "UNOBSERVED       alpha/journal.jsonl" in out


def test_nothing_mirrored_is_unknown_and_the_agent_filter_narrows_the_run(box):
    root, write, _ = box
    (root / "alpha").mkdir()
    b = write("bravo/experience.jsonl", b"two\n")
    rec, _ = run(root, {"bravo/experience.jsonl": (b, None)}, agents=["alpha"])
    assert rec["verdict"] == "unknown" and list(rec["agents"]) == ["alpha"]


def test_a_local_backend_is_not_observed(box):
    root, _, _ = box
    be = Backend(root, {})
    be.name = "local"
    rec = mh.observe_agent_stores(be, root=root)
    assert rec["observed"] is False and rec["verdict"] == "unknown"
