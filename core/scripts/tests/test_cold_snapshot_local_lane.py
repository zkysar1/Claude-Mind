"""Pins for the per-box machine-local lane of cold_snapshot.py ( F1).

Some agent files exist only on the box that writes them. The sync's exclusion policy
(`owncloud_sync._is_machine_local`) never pushes them, so under own-cloud no store holds a
copy: measured on one worker box on 2026-12-03, 61 files and 38.5 MB, 35.6 MB of it the
per-agent changelog. While git tracked the agent dirs, git was the second copy. Once the
owner takes the loop-written stores out of git (step 4) nothing is, and the one daily
snapshot -- taken by the reducer from its own disk -- holds the reducer's copies plus a
frozen, hours-old copy of every other box's. The snapshot of a machine-local file is
therefore per BOX. What each test pins, so a green suite cannot hide the property:

  1. an agent "runs here" when a session dir under agents/<name>/sessions/ was written here
     inside the window, and never because git delivered the agent dir: the newest of the
     sessions dir and its direct children decides, the window is an env knob with a safe
     default, and a bad knob falls back instead of widening or emptying the set;
  2. the box is named by MACHINE_ID, else the hostname, in a key-safe bounded form;
  3. the lane rule is a truth table over (root kind, classifier, runs here, lane): the
     fleet lane leaves out ONLY a machine-local file of an agent this box does not run and
     names it, the local lane keeps ONLY a machine-local file of an agent this box runs;
  4. the local lane reads the local disk and never asks the store: no listing, no fetch,
     no `source` key; and a stale store object for a machine-local name changes neither
     lane's decision (the class is the backend's classifier, not "the store lists no object");
  5. a backend with no classifier leaves the fleet lane exactly as before and gives the
     local lane nothing to archive;
  6. manifest and tarball describe the same bytes in both lanes;
  7. main(): the local lane lands under a key that names the box, its receipt names the box
     and the agents, a box that runs nothing records `nothing-to-archive` and uploads
     nothing, a dry run builds no backend, and the fleet lane's key and receipt keep their
     shape and now name the box and the frozen copies they left out.
"""

import hashlib
import io
import json
import os
import re
import shutil
import sys
import tarfile
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import cold_snapshot as cs  # noqa: E402
import storage_backend  # noqa: E402


_ML_NAMES = {"changelog.jsonl", "local-paths.conf"}


def _classify(path):
    """The machine-local classes the fixtures use: two basenames and one dot-dir. The
    real policy is pinned against this in test_the_fixture_classifier_agrees_with_the_real_policy."""
    p = Path(path)
    return p.name in _ML_NAMES or ".experience-stats" in p.parts[:-1]


class _Backend:
    """A fake live backend. `objects` ({abs path: bytes}) is the store's listing, None for a
    backend with no listing; `classify` is its machine-local predicate, None for a backend
    that has none. Every listing and every authoritative read is recorded, and like the
    real reader it serves no copy of a machine-local path (it reads the LOCAL file there)."""

    bucket = "live-bkt"

    def __init__(self, objects=None, classify=_classify):
        self.listed, self.fetched = [], []
        self.objects = {str(k): v for k, v in (objects or {}).items()}
        self._classify = classify
        if objects is not None:
            self.list_objects = self._list_objects
        if classify is not None:
            self._machine_local = classify

    def _list_objects(self, path):
        self.listed.append(str(path))
        # POSIX forms, as the real list_objects returns them: str(path) holds backslashes on Windows.
        base = Path(path).as_posix().rstrip("/") + "/"
        return [(Path(k).as_posix()[len(base):], '"%s"' % hashlib.md5(v).hexdigest(), len(v))
                for k, v in sorted(self.objects.items()) if Path(k).as_posix().startswith(base)]

    def read_authoritative_bytes(self, path):
        self.fetched.append(str(path))
        machine_local = self._classify is not None and self._classify(path)
        if machine_local or str(path) not in self.objects:
            raise FileNotFoundError(str(path))
        return self.objects[str(path)]


def _serve(monkeypatch, backend):
    monkeypatch.setattr(storage_backend, "get_backend", lambda: backend)
    return backend


class _Cold:
    """The cold-target backend main() uploads through: records the archive and the receipt."""

    bucket = "cold-bkt"
    env_id = "env"

    def __init__(self):
        self.uploads, self.puts = {}, {}
        self.s3 = self

    def _customer_prefix(self):
        return "cust/"

    def upload_fileobj(self, body, bucket, key):
        self.uploads[key] = body.read()

    def put_object(self, Bucket, Key, Body):
        self.puts[Key] = Body

    def head_object(self, Bucket, Key):
        return {"ContentLength": len(self.uploads[Key])}


def _age(path, days):
    t = time.time() - days * 86400
    os.utime(path, (t, t))


def _members(blob):
    with tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz") as tar:
        return {m.name: tar.extractfile(m).read() for m in tar.getmembers()}


def _sha(data):
    return hashlib.sha256(data).hexdigest()


ML_ALPHA = {"agents/alpha/changelog.jsonl", "agents/alpha/local-paths.conf"}
ML_BRAVO = {"agents/bravo/changelog.jsonl", "agents/bravo/local-paths.conf"}
SHARED = {"agents/alpha/self.md", "agents/alpha/aspirations.jsonl",
          "agents/bravo/self.md", "agents/bravo/aspirations.jsonl",
          "world/aspirations.jsonl"}


@pytest.fixture
def box(tmp_path, monkeypatch):
    """A box that RUNS alpha (a fresh session dir) and merely HOLDS bravo (git delivered the
    dir, nothing ran it here). Each agent carries two shared files and two machine-local ones;
    the default backend has the classifier and no listing."""
    agents, world = tmp_path / "agents", tmp_path / "world"
    for name in ("alpha", "bravo"):
        d = agents / name
        d.mkdir(parents=True)
        (d / "self.md").write_text(f"{name} identity", encoding="utf-8")
        (d / "aspirations.jsonl").write_text(f'{{"who": "{name}"}}\n', encoding="utf-8")
        (d / "changelog.jsonl").write_text(f"{name} changelog line\n" * 3, encoding="utf-8")
        (d / "local-paths.conf").write_text(f"WORLD_PATH=/{name}\n", encoding="utf-8")
    sess = agents / "alpha" / cs.SESSIONS_DIRNAME / "sid-1"
    sess.mkdir(parents=True)
    (sess / "binding.yaml").write_text("agent: alpha\n", encoding="utf-8")
    world.mkdir()
    (world / "aspirations.jsonl").write_text("{}\n", encoding="utf-8")
    monkeypatch.setattr(cs, "WORLD_DIR", world)
    monkeypatch.setattr(cs, "META_DIR", tmp_path / "nonexistent-meta")
    monkeypatch.setattr(cs, "AGENTS_DIR", agents)
    monkeypatch.delenv(cs.RUN_HERE_DAYS_ENV, raising=False)
    monkeypatch.setenv("MACHINE_ID", "box-a")
    _serve(monkeypatch, _Backend())
    return agents, world


def _paths(entries):
    return {e["path"] for e in entries}


# --- 1. which agents this box runs -------------------------------------------

def test_an_agent_with_a_fresh_session_dir_runs_here_and_one_without_does_not(box):
    notes = {}
    assert cs._agents_run_here(notes) == {"alpha"}
    assert notes["agents_run_here"] == ["alpha"], "the receipt names the agents, sorted"


@pytest.mark.parametrize("dir_age,child_age,runs_here", [
    (0, 30, True),    # the sessions dir itself moved (a session dir was created or removed)
    (30, 0, True),    # a session dir's own mtime moved (a file inside it was replaced)
    (30, 30, False),  # nothing written here inside the window
])
def test_the_newest_of_the_sessions_dir_and_its_children_decides(box, dir_age, child_age, runs_here):
    agents, _ = box
    sdir = agents / "carol" / cs.SESSIONS_DIRNAME
    child = sdir / "sid-old"
    child.mkdir(parents=True)
    (child / "binding.yaml").write_text("x", encoding="utf-8")
    _age(child, child_age)
    _age(sdir, dir_age)
    assert ("carol" in cs._agents_run_here()) is runs_here


def test_git_delivering_an_agent_dir_does_not_make_it_run_here(box):
    agents, _ = box
    assert (agents / "bravo" / "self.md").is_file()
    assert not (agents / "bravo" / cs.SESSIONS_DIRNAME).exists()
    assert "bravo" not in cs._agents_run_here()


def test_the_window_decides_against_the_clock_passed_in(box, monkeypatch):
    agents, _ = box
    _age(agents / "alpha" / cs.SESSIONS_DIRNAME / "sid-1", 0)
    _age(agents / "alpha" / cs.SESSIONS_DIRNAME, 0)
    later = time.time() + 20 * 86400
    assert cs._agents_run_here(now=later) == set(), "20 days on, the default 14-day window has closed"
    monkeypatch.setenv(cs.RUN_HERE_DAYS_ENV, "30")
    assert cs._agents_run_here(now=later) == {"alpha"}


@pytest.mark.parametrize("value,days", [
    ("7", 7.0), ("0.5", 0.5),
    ("abc", cs.DEFAULT_RUN_HERE_DAYS), ("0", cs.DEFAULT_RUN_HERE_DAYS),
    ("-3", cs.DEFAULT_RUN_HERE_DAYS), ("", cs.DEFAULT_RUN_HERE_DAYS),
])
def test_the_run_here_window_is_an_env_knob_and_a_bad_value_falls_back(monkeypatch, value, days):
    monkeypatch.setenv(cs.RUN_HERE_DAYS_ENV, value)
    assert cs._run_here_days() == days
    monkeypatch.delenv(cs.RUN_HERE_DAYS_ENV)
    assert cs._run_here_days() == cs.DEFAULT_RUN_HERE_DAYS == 14.0


# --- 2. which box -------------------------------------------------------------

def test_box_name_is_the_machine_id(monkeypatch):
    monkeypatch.setenv("MACHINE_ID", "box-a")
    assert cs.box_name() == "box-a"


@pytest.mark.parametrize("machine_id", [None, "", "   ", "unknown", "UNKNOWN"])
def test_box_name_falls_back_to_the_hostname(monkeypatch, machine_id):
    if machine_id is None:
        monkeypatch.delenv("MACHINE_ID", raising=False)
    else:
        monkeypatch.setenv("MACHINE_ID", machine_id)
    monkeypatch.setattr(cs.socket, "gethostname", lambda: "host.example")
    assert cs.box_name() == "host.example"


def test_box_name_is_key_safe_and_bounded(monkeypatch):
    monkeypatch.setenv("MACHINE_ID", "a b/c\\d:e" + "x" * 100)
    name = cs.box_name()
    assert len(name) == 64
    assert re.fullmatch(r"[A-Za-z0-9._-]+", name), name
    monkeypatch.setenv("MACHINE_ID", "///")
    assert cs.box_name() == "---", "a name that sanitises to dashes is still a name"
    monkeypatch.delenv("MACHINE_ID")
    monkeypatch.setattr(cs.socket, "gethostname", lambda: "")
    assert cs.box_name() == "unknown-box"


# --- 3. the lane rule as a truth table -----------------------------------------

@pytest.mark.parametrize("prefix,classified,mine,machine_local,fleet_skips,local_skips,frozen", [
    # world/ and meta/ have no machine-local split: the fleet lane keeps them, the local lane never reads them
    ("world",        True,  True,  True,  False, True,  False),
    ("meta",         True,  False, False, False, True,  False),
    # a backend with no classifier: nothing is machine-local, so the local lane has nothing
    ("agents/alpha", False, True,  True,  False, True,  False),
    # an agent this box runs
    ("agents/alpha", True,  True,  True,  False, False, False),   # machine-local: both lanes take it
    ("agents/alpha", True,  True,  False, False, True,  False),   # shared: the fleet lane only
    # an agent this box merely holds
    ("agents/bravo", True,  False, True,  True,  True,  True),    # a frozen copy: neither lane, and the fleet lane names it
    ("agents/bravo", True,  False, False, False, True,  False),   # shared: the fleet lane only
])
def test_lane_truth_table(tmp_path, prefix, classified, mine, machine_local, fleet_skips, local_skips, frozen):
    root = tmp_path / prefix.split("/")[-1]
    path = root / "changelog.jsonl"
    ml = (lambda p: machine_local) if classified else None
    run_here = {root.name} if mine else set()
    arc = f"{prefix}/changelog.jsonl"
    notes = {}
    assert cs._skip_for_lane(root, prefix, arc, path, ml, run_here, False, notes) is fleet_skips
    assert notes.get("local_only_not_run_here", []) == ([arc] if frozen else [])
    notes = {}
    assert cs._skip_for_lane(root, prefix, arc, path, ml, run_here, True, notes) is local_skips
    assert notes == {}, "the local lane names nothing: a file it leaves out is the fleet lane's to name"


# --- 4/6. the lanes over a real tree -------------------------------------------

def test_the_fleet_lane_archives_everything_but_names_the_frozen_machine_local_copies(box):
    notes = {}
    entries, total = cs.build_manifest(notes=notes)
    assert _paths(entries) == SHARED | ML_ALPHA, "alpha's machine-local files stay: this box writes them"
    assert notes["local_only_not_run_here"] == sorted(ML_BRAVO), "bravo's are frozen copies, named"
    assert total == sum(e["bytes"] for e in entries)


def test_the_local_lane_archives_only_the_machine_local_files_of_agents_run_here(box):
    agents, _ = box
    notes = {}
    entries, total, blob = cs.build_snapshot(notes=notes, local_only=True)
    assert _paths(entries) == ML_ALPHA
    members = _members(blob)
    assert set(members) == ML_ALPHA
    assert members["agents/alpha/changelog.jsonl"] == (agents / "alpha" / "changelog.jsonl").read_bytes()
    assert all("source" not in e for e in entries), "read from the local disk: no store provenance"
    assert notes["agents_run_here"] == ["alpha"]
    assert "local_only_not_run_here" not in notes


def test_the_local_lane_reads_nothing_from_the_store(box, monkeypatch):
    agents, _ = box
    store = _serve(monkeypatch, _Backend(objects={
        agents / "alpha" / "aspirations.jsonl": b"the store's copy\n",
        agents / "alpha" / "changelog.jsonl": b"a stale relic\n"}))
    cs.build_manifest(local_only=True)
    cs.build_snapshot(local_only=True)
    assert store.listed == [] and store.fetched == [], "no listing and no fetch on the local lane"
    cs.build_manifest()
    assert store.listed, "the fleet lane does list the store (control: the fake records)"


def test_a_stale_store_object_does_not_change_which_lane_takes_a_machine_local_file(box, monkeypatch):
    agents, _ = box
    store = _serve(monkeypatch, _Backend(objects={
        agents / "alpha" / "changelog.jsonl": b"a stale relic\n",
        agents / "bravo" / "changelog.jsonl": b"a stale relic\n",
        agents / "bravo" / "local-paths.conf": b"a stale relic\n"}))
    # the local lane: alpha's ledger is its LOCAL bytes, whatever the store holds
    entries, _, blob = cs.build_snapshot(local_only=True)
    assert _members(blob)["agents/alpha/changelog.jsonl"] == (agents / "alpha" / "changelog.jsonl").read_bytes()
    assert store.fetched == []
    # the fleet lane: bravo's stale store objects do not make its ledgers syncable
    notes = {}
    entries, _ = cs.build_manifest(notes=notes)
    assert not (_paths(entries) & ML_BRAVO)
    assert notes["local_only_not_run_here"] == sorted(ML_BRAVO)
    # and a ledger the store lists but the disk lacks is a frozen copy too, not a store-only archive
    (agents / "bravo" / "changelog.jsonl").unlink()
    notes = {}
    entries, _ = cs.build_manifest(notes=notes)
    assert "agents/bravo/changelog.jsonl" in notes["local_only_not_run_here"]
    assert "agents/bravo/changelog.jsonl" not in _paths(entries)


def test_a_store_only_machine_local_file_of_an_agent_run_here_is_named_not_archived(box, monkeypatch):
    agents, _ = box
    _serve(monkeypatch, _Backend(objects={agents / "alpha" / "changelog.jsonl": b"a stale relic\n"}))
    (agents / "alpha" / "changelog.jsonl").unlink()
    notes = {}
    entries, _ = cs.build_manifest(notes=notes)
    assert "agents/alpha/changelog.jsonl" not in _paths(entries)
    assert notes["store_skipped"] == [{"path": "agents/alpha/changelog.jsonl", "why": "store-unserved"}]


def test_a_dot_dir_machine_local_file_is_taken_by_the_local_lane(box):
    agents, _ = box
    stats = agents / "alpha" / ".experience-stats"
    stats.mkdir()
    (stats / "spool.json").write_text("{}", encoding="utf-8")
    entries, _, blob = cs.build_snapshot(local_only=True)
    assert "agents/alpha/.experience-stats/spool.json" in _members(blob)
    fleet, _ = cs.build_manifest()
    assert "agents/alpha/.experience-stats/spool.json" in _paths(fleet)


def test_the_local_lane_walks_only_the_agents_this_box_runs(box, monkeypatch):
    walked = []
    real = cs._iter_precious

    def _spy(root, *a, **k):
        walked.append(root.name)
        return real(root, *a, **k)
    monkeypatch.setattr(cs, "_iter_precious", _spy)
    cs.build_manifest(local_only=True)
    cs.build_snapshot(local_only=True)
    assert walked == ["alpha", "alpha"], "the lane costs the run-here agents' dirs, never the 6000-file world tree"
    walked.clear()
    cs.build_manifest()
    assert {"alpha", "bravo", "world"} <= set(walked), "control: the fleet lane walks them all"


def test_the_local_lane_never_pulls_a_store_copy_over_a_machine_local_file(box, monkeypatch):
    """An archive-named file takes the manifest's refresh branch, which pulls the store copy
    over the mirror. On the local lane the file is machine-local, so the local bytes are the
    only copy there is and the pull would overwrite them."""
    agents, _ = box
    (agents / "alpha" / "ledger-archive.jsonl").write_text("only copy\n", encoding="utf-8")
    _serve(monkeypatch, _Backend(classify=lambda p: Path(p).name in _ML_NAMES | {"ledger-archive.jsonl"}))
    import _fresh_read
    refreshed = []
    monkeypatch.setattr(_fresh_read, "refresh_for_read",
                        lambda path, label: refreshed.append(Path(path).name))
    entries, _ = cs.build_manifest(local_only=True)
    assert "agents/alpha/ledger-archive.jsonl" in _paths(entries)
    assert refreshed == []
    cs.build_manifest()
    assert refreshed == ["ledger-archive.jsonl"], "control: the fleet lane takes the refresh branch"


def test_without_a_classifier_the_fleet_lane_is_unchanged_and_the_local_lane_is_empty(box, monkeypatch):
    _serve(monkeypatch, _Backend(classify=None))
    notes = {}
    entries, _ = cs.build_manifest(notes=notes)
    assert _paths(entries) == SHARED | ML_ALPHA | ML_BRAVO, "nothing is machine-local, so nothing is frozen"
    assert "local_only_not_run_here" not in notes
    local, total, blob = cs.build_snapshot(local_only=True)
    assert local == [] and total == 0
    assert _members(blob) == {}


def test_a_backend_that_raises_on_construction_is_no_classifier(box, monkeypatch):
    def _boom():
        raise RuntimeError("no backend")
    monkeypatch.setattr(storage_backend, "get_backend", _boom)
    assert cs._machine_local_fn() is None
    assert _paths(cs.build_manifest()[0]) == SHARED | ML_ALPHA | ML_BRAVO


@pytest.mark.parametrize("local_only", [False, True])
def test_manifest_and_tarball_agree_in_both_lanes(box, local_only):
    m_entries, m_total = cs.build_manifest(local_only=local_only)
    s_entries, s_total, blob = cs.build_snapshot(local_only=local_only)
    assert m_entries == s_entries and m_total == s_total
    members = _members(blob)
    assert set(members) == _paths(s_entries)
    for e in s_entries:
        assert e["bytes"] == len(members[e["path"]]) and e["sha256"] == _sha(members[e["path"]])


def test_agent_members_come_before_world_members(box):
    names = list(_members(cs.build_snapshot()[2]))
    assert names[-1] == "world/aspirations.jsonl" and len(names) == len(SHARED | ML_ALPHA)
    assert all(n.startswith("agents/") for n in names[:-1]), "a restore that stops early streams agents/ only"


def test_the_fixture_classifier_agrees_with_the_real_policy(tmp_path):
    """The fixtures' two basenames and one dot-dir stand in for the sync's policy; this keeps
    them from drifting from it, and is the positive control that the real classifier says
    machine-local for the ledger and shared for an identity file."""
    ob = pytest.importorskip("owncloud_backend")
    agents = tmp_path / "agents"
    (agents / "alpha" / ".experience-stats").mkdir(parents=True)

    class _Real:
        _roots = [(agents, "agents")]
        _machine_local = ob.OwnCloudBackend._machine_local

    real = _Real()
    for rel, expected in (("changelog.jsonl", True), ("local-paths.conf", True),
                          (".experience-stats/spool.json", True),
                          ("self.md", False), ("aspirations.jsonl", False)):
        path = agents / "alpha" / rel
        assert real._machine_local(path) is expected, rel
        assert _classify(path) is expected, rel


# --- 7. main() ------------------------------------------------------------------

_TARGET = {"mode": "pinned", "endpoint": cs.AWS_REGIONAL, "bucket": "cold-bkt",
           "live_bucket": "live-bkt", "live_endpoint": "", "backend": "own-cloud",
           "reason": "test"}


def _run_main(monkeypatch, capsys, *argv, cold="forbid"):
    """Drive main() as the tick does (--output json). `cold` is the backend build_cold_backend
    hands back; the default refuses to build one, so a dry run that builds a backend fails."""
    monkeypatch.setattr(cs, "resolve_cold_target", lambda env: dict(_TARGET))

    def _build(target):
        if cold == "forbid":
            raise AssertionError("this path must never build a cold backend")
        return cold
    monkeypatch.setattr(cs, "build_cold_backend", _build)
    monkeypatch.setattr(sys, "argv", ["cold_snapshot.py", "--output", "json", *argv])
    rc = cs.main()
    out, err = capsys.readouterr()
    return rc, (json.loads(out) if out.strip() else None), err


def test_main_local_lane_dry_run_enumerates_this_boxs_ledgers_and_builds_no_backend(box, monkeypatch, capsys):
    rc, result, err = _run_main(monkeypatch, capsys, "--local-only", "--dry-run")
    assert rc == 0
    assert result["verdict"] == "dry-run" and result["lane"] == "machine-local"
    assert result["box"] == "box-a" and result["agents_run_here"] == ["alpha"]
    assert result["files"] == len(ML_ALPHA)
    assert "local_only_not_run_here" not in result


def test_main_local_lane_lands_under_a_key_that_names_the_box(box, monkeypatch, capsys):
    cold = _Cold()
    rc, result, err = _run_main(monkeypatch, capsys, "--local-only", cold=cold)
    assert rc == 0 and result["verdict"] == "ok" and result["verified"] is True
    assert result["lane"] == "machine-local" and result["box"] == "box-a"
    (archive_key,) = cold.uploads
    assert re.fullmatch(r"cust/env/cold-snapshots/local/box-a/\d{4}-\d\d-\d\dT\d\d-\d\d-\d\d/machine-local\.tar\.gz",
                        archive_key), archive_key
    stamp_dir = archive_key.rsplit("/", 1)[0]
    assert set(cold.puts) == {stamp_dir + "/" + n for n in ("started.json", "receipt.json", "verified.json")}
    receipt_key = stamp_dir + "/receipt.json"
    assert result["archive_key"] == archive_key and result["receipt_key"] == receipt_key
    members = _members(cold.uploads[archive_key])
    assert set(members) == ML_ALPHA
    receipt = json.loads(cold.puts[receipt_key])
    assert receipt["lane"] == "machine-local" and receipt["box"] == "box-a"
    assert receipt["agents_run_here"] == ["alpha"]
    assert receipt["archive_key"] == archive_key and receipt["file_count"] == len(ML_ALPHA)
    assert {e["path"] for e in receipt["manifest"]} == ML_ALPHA
    assert receipt["archive_sha256"] == _sha(cold.uploads[archive_key])
    named = [step for step in receipt["restore"] if ".tar.gz" in step]
    assert len(named) == 2 and all("machine-local.tar.gz" in step for step in named), (
        "the copy step and the inspect step name the same file")
    assert any("box" in step and "agents_run_here" in step for step in receipt["restore"]), (
        "the restore note says the file belongs to the named box and the named agents")
    assert "world-meta" not in json.dumps(receipt["restore"])
    assert "machine-local" in receipt["why"]


def test_a_run_whose_archive_does_not_verify_leaves_no_verified_marker(box, monkeypatch, capsys):
    """Research desk, 2026-12-12: the prune kept failed snapshots and deleted good ones,
    because nothing in the listing told them apart. A run that does not verify must
    leave started.json and no verified.json."""
    class _Short(_Cold):
        def head_object(self, Bucket, Key):
            return {"ContentLength": len(self.uploads[Key]) - 1}
    cold = _Short()
    rc, result, err = _run_main(monkeypatch, capsys, "--local-only", cold=cold)
    assert rc == 1 and result["verdict"] == "size-mismatch"
    names = {k.rsplit("/", 1)[-1] for k in cold.puts}
    assert names == {"started.json", "receipt.json"}


def test_main_local_lane_on_a_box_that_runs_nothing_uploads_nothing(box, monkeypatch, capsys):
    agents, _ = box
    shutil.rmtree(agents / "alpha" / cs.SESSIONS_DIRNAME)
    cold = _Cold()
    rc, result, err = _run_main(monkeypatch, capsys, "--local-only", cold=cold)
    assert rc == 0 and result["verdict"] == "nothing-to-archive"
    assert result["agents_run_here"] == [] and result["files"] == 0
    assert "archive_bytes" not in result and "archive_sha256" not in result
    assert cold.uploads == {} and cold.puts == {}


def test_main_local_lane_for_an_agent_with_no_machine_local_file_uploads_nothing(box, monkeypatch, capsys):
    agents, _ = box
    (agents / "alpha" / "changelog.jsonl").unlink()
    (agents / "alpha" / "local-paths.conf").unlink()
    cold = _Cold()
    rc, result, err = _run_main(monkeypatch, capsys, "--local-only", cold=cold)
    assert rc == 0 and result["verdict"] == "nothing-to-archive"
    assert result["agents_run_here"] == ["alpha"] and result["files"] == 0
    assert cold.uploads == {} and cold.puts == {}


def test_main_local_lane_on_a_local_backend_says_so(box, monkeypatch, capsys):
    rc, result, err = _run_main(monkeypatch, capsys, "--local-only", cold=None)
    assert rc == 0 and result["verdict"] == "skipped-local-backend"
    assert result["lane"] == "machine-local"


def test_main_fleet_lane_keeps_its_key_and_names_the_box_and_the_frozen_copies(box, monkeypatch, capsys):
    cold = _Cold()
    rc, result, err = _run_main(monkeypatch, capsys, cold=cold)
    assert rc == 0 and result["verdict"] == "ok"
    assert result["lane"] == "fleet" and result["box"] == "box-a"
    assert result["agents_run_here"] == ["alpha"]
    assert result["local_only_not_run_here"] == len(ML_BRAVO)
    (archive_key,) = cold.uploads
    assert re.fullmatch(r"cust/env/cold-snapshots/\d{4}-\d\d-\d\dT\d\d-\d\d-\d\d/world-meta\.tar\.gz",
                        archive_key), archive_key
    assert "/local/" not in archive_key
    members = _members(cold.uploads[archive_key])
    assert set(members) == SHARED | ML_ALPHA
    receipt = json.loads(cold.puts[archive_key.rsplit("/", 1)[0] + "/receipt.json"])
    assert receipt["lane"] == "fleet" and receipt["box"] == "box-a"
    assert receipt["local_only_not_run_here"] == sorted(ML_BRAVO)
    assert any("world-meta.tar.gz" in step for step in receipt["restore"])


def test_main_text_output_names_the_lane_and_the_frozen_copies(box, monkeypatch, capsys):
    monkeypatch.setattr(cs, "resolve_cold_target", lambda env: dict(_TARGET))
    monkeypatch.setattr(sys, "argv", ["cold_snapshot.py", "--dry-run"])
    assert cs.main() == 0
    out, _ = capsys.readouterr()
    assert "frozen copies" in out and "2 machine-local agent file(s)" in out
    monkeypatch.setattr(sys, "argv", ["cold_snapshot.py", "--dry-run", "--local-only"])
    assert cs.main() == 0
    out, _ = capsys.readouterr()
    assert "machine-local lane, box box-a, agents run here: alpha" in out
