""" - a killed working-memory writer leaves its temp; the creator log names the dead
process and the sweep clears the temp.

Why a killed writer is the case that matters: both writers (wm.write_yaml and the daemon's
wm_write._write_wm) unlink their per-writer temp in an except-BaseException block, and a
process ended by SIGTERM or SIGKILL never runs it. So these tests kill a REAL child process
in the middle of its dump instead of simulating the failure in-process, and assert the
three facts that make an orphan diagnosable and removable: the temp is still there, its
create row names the pid that died, and no done row exists for it. A SIGINT control (POSIX)
shows the instrument can see a clean unwind, so a missing temp in the kill case cannot be a
test that watches nothing.

One module covers both writers because they are twins that must change together; it imports
mind_api like the other core/scripts tests that do.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
REPO_ROOT = SCRIPTS.parents[1]
for _p in (str(SCRIPTS), str(REPO_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import wm_temp_hygiene as h  # noqa: E402

WRITERS = {
    "wm.write_yaml": {
        "who": "wm.write_yaml",
        "import": "import wm",
        "call": "wm.write_yaml(target, {'a': 1})",
    },
    "wm_write._write_wm": {
        "who": "wm_write._write_wm",
        "import": "from mind_api.src.endpoints import wm_write",
        "call": "wm_write._write_wm(target, {'a': 1})",
    },
}
WRITER_IDS = list(WRITERS)


def _writer(name):
    """(module holding replace_with_retry, the writer function)."""
    if name == "wm.write_yaml":
        import wm
        return wm, wm.write_yaml
    from mind_api.src.endpoints import wm_write
    return wm_write, wm_write._write_wm


def rows(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(ln) for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]


def temps(directory: Path) -> list[Path]:
    return sorted(p for p in directory.iterdir() if h.TEMP_RE.match(p.name))


@pytest.fixture
def log(tmp_path, monkeypatch):
    path = tmp_path / "logs" / "creators.jsonl"
    monkeypatch.setattr(h, "LOG_PATH", path)
    return path


# -- the log ------------------------------------------------------------------

def test_a_create_row_names_the_writer_its_pid_its_parent_and_the_directory(log, tmp_path):
    tmp = tmp_path / "working-memory.yaml.abcdefgh.tmp"
    h.record_create(tmp, "some.writer")
    (row,) = rows(log)
    assert row["ev"] == "create" and row["tmp"] == tmp.name and row["dir"] == str(tmp_path)
    assert row["pid"] == os.getpid() and row["ppid"] == os.getppid()
    assert row["who"] == "some.writer" and isinstance(row["via"], list) and row["cmd"]
    assert len(row["ts"]) == 19 and row["ts"][10] == "T"


def test_a_done_row_names_the_temp_and_how_it_ended(log, tmp_path):
    h.record_done(tmp_path / "working-memory.yaml.abcdefgh.tmp", "renamed")
    (row,) = rows(log)
    assert (row["ev"], row["tmp"], row["outcome"]) == ("done", "working-memory.yaml.abcdefgh.tmp", "renamed")
    assert row["pid"] == os.getpid()


def test_the_log_calls_never_raise_when_the_log_cannot_be_written(tmp_path, monkeypatch):
    blocker = tmp_path / "blocker"
    blocker.write_text("a file where a directory is needed", encoding="utf-8")
    monkeypatch.setattr(h, "LOG_PATH", blocker / "sub" / "creators.jsonl")
    tmp = tmp_path / "working-memory.yaml.abcdefgh.tmp"
    assert h.record_create(tmp, "t") is None
    assert h.record_done(tmp, "renamed") is None
    assert not (blocker / "sub").exists()


def test_over_the_cap_compaction_keeps_every_orphan_and_drops_the_matched_pairs(log, tmp_path, monkeypatch):
    monkeypatch.setattr(h, "MAX_LOG_BYTES", 6000)
    orphans = []
    for i in range(60):
        tmp = tmp_path / f"working-memory.yaml.{i:08d}.tmp"
        h.record_create(tmp, "t")
        if i % 20 == 5:
            orphans.append(tmp.name)
        else:
            h.record_done(tmp, "renamed")
        assert log.stat().st_size <= 6000, "the cap held after every append"
    got = rows(log)
    assert {r["tmp"] for r in got if r["ev"] == "create"} >= set(orphans), "an orphan's row was lost"
    assert len(got) < 100, "60 matched pairs were not compacted away"


def test_the_orphan_rows_are_themselves_bounded_to_the_newest(log, tmp_path, monkeypatch):
    monkeypatch.setattr(h, "MAX_LOG_BYTES", 3000)
    monkeypatch.setattr(h, "KEEP_ORPHANS", 5)
    names = [f"working-memory.yaml.{i:08d}.tmp" for i in range(100)]
    for name in names:
        h.record_create(tmp_path / name, "t")
        assert log.stat().st_size <= 3000
    kept = [r["tmp"] for r in rows(log)]
    assert kept[-5:] == names[-5:], "the newest rows must survive a compaction"


def test_creator_of_returns_the_newest_create_row_and_none_when_there_is_none(log, tmp_path):
    tmp = tmp_path / "working-memory.yaml.abcdefgh.tmp"
    assert h.creator_of(tmp.name) is None
    h.record_create(tmp, "first")
    h.record_create(tmp, "second")
    assert h.creator_of(tmp.name)["who"] == "second"
    assert h.creator_of("working-memory.yaml.zzzzzzzz.tmp") is None


# -- both writers, in-process -------------------------------------------------

@pytest.mark.parametrize("writer", WRITER_IDS)
def test_a_completed_write_logs_a_create_row_then_a_renamed_row(writer, log, tmp_path):
    _mod, fn = _writer(writer)
    target = tmp_path / "wm" / "working-memory.yaml"
    fn(target, {"a": 1})
    create, done = rows(log)
    assert (create["ev"], done["ev"]) == ("create", "done")
    assert create["tmp"] == done["tmp"] and h.TEMP_RE.match(create["tmp"])
    assert create["who"] == WRITERS[writer]["who"]
    assert (create["pid"], create["ppid"]) == (os.getpid(), os.getppid())
    assert done["outcome"] == "renamed"
    assert temps(target.parent) == [], "the rename consumed the temp"


@pytest.mark.parametrize("writer", WRITER_IDS)
def test_a_publish_that_fails_logs_an_unlinked_row_and_leaves_no_temp(writer, log, tmp_path, monkeypatch):
    from storage_backend import ReplaceOutcome
    mod, fn = _writer(writer)
    monkeypatch.setattr(mod, "replace_with_retry",
                        lambda src, dst, **kw: ReplaceOutcome(False, 10, 0, PermissionError(13, "held")))
    target = tmp_path / "wm" / "working-memory.yaml"
    with pytest.raises(PermissionError):
        fn(target, {"a": 2})
    create, done = rows(log)
    assert (create["ev"], done["ev"], done["outcome"]) == ("create", "done", "unlinked")
    assert create["tmp"] == done["tmp"]
    assert temps(target.parent) == []


# -- both writers, killed in a child process ----------------------------------

CHILD = """
import os, signal, sys, time
from pathlib import Path
sys.path[:0] = [sys.argv[1], sys.argv[2]]
signal.signal(signal.SIGINT, signal.default_int_handler)
signal.signal(signal.SIGTERM, signal.SIG_DFL)
import yaml
import wm_temp_hygiene as h
h.LOG_PATH = Path(sys.argv[3])
ready = Path(sys.argv[4])
target = Path(sys.argv[5])
def hang(data, stream, **kw):
    stream.write("partial: ")
    stream.flush()
    ready.write_text(str(os.getpid()))
    time.sleep(600)
yaml.dump = hang
%s
"""


def _hung_writer(writer, tmp_path):
    """A child that has made its temp, written part of a document and stopped. Returns
    (process, directory of the target, log path)."""
    wm_dir = tmp_path / "wm"
    wm_dir.mkdir(exist_ok=True)
    log_path = tmp_path / "logs" / "creators.jsonl"
    ready = tmp_path / "ready"
    spec = WRITERS[writer]
    code = CHILD % (spec["import"] + "\n" + spec["call"])
    with open(tmp_path / "child.err", "wb") as err:
        proc = subprocess.Popen(
            [sys.executable, "-c", code, str(REPO_ROOT), str(SCRIPTS), str(log_path), str(ready),
             str(wm_dir / "working-memory.yaml")],
            stdout=subprocess.DEVNULL, stderr=err,
            env={**os.environ, "MIND_AGENT": os.environ.get("MIND_AGENT") or "alpha"})
    deadline = time.time() + 90
    while not ready.exists():
        if proc.poll() is not None or time.time() > deadline:
            proc.kill()
            proc.wait()
            pytest.fail("the child never reached its dump: "
                        + (tmp_path / "child.err").read_text(encoding="utf-8", errors="replace")[-800:])
        time.sleep(0.05)
    return proc, wm_dir, log_path


def _stop(proc, how):
    try:
        getattr(proc, how)() if how in ("terminate", "kill") else proc.send_signal(how)
        proc.wait(timeout=30)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()


@pytest.mark.parametrize("how", ["terminate", "kill"])
@pytest.mark.parametrize("writer", WRITER_IDS)
def test_a_killed_writer_leaves_its_temp_and_the_log_names_the_dead_process(writer, how, tmp_path, monkeypatch):
    proc, wm_dir, log_path = _hung_writer(writer, tmp_path)
    _stop(proc, how)  # SIGTERM / SIGKILL on POSIX, TerminateProcess on Windows
    assert proc.returncode != 0
    (orphan,) = temps(wm_dir)
    assert orphan.read_text(encoding="utf-8") == "partial: ", "the half-written dump is what the kill left"
    assert not (wm_dir / "working-memory.yaml").exists(), "a killed write publishes nothing"
    got = rows(log_path)
    (create,) = [r for r in got if r["ev"] == "create" and r["tmp"] == orphan.name]
    assert create["pid"] == proc.pid, "the create row must name the process that died"
    assert create["ppid"] == os.getpid() and create["who"] == WRITERS[writer]["who"]
    assert [r for r in got if r["ev"] == "done"] == [], "a killed writer cannot say it finished"
    monkeypatch.setattr(h, "LOG_PATH", log_path)
    assert h.creator_of(orphan.name)["pid"] == proc.pid


@pytest.mark.skipif(os.name == "nt", reason="a Windows child cannot be sent SIGINT this way")
@pytest.mark.parametrize("writer", WRITER_IDS)
def test_an_interrupted_writer_cleans_up_and_says_so(writer, tmp_path):
    """The control: SIGINT raises in the writer, so the except block runs. If this fails
    the kill tests above could be watching nothing."""
    proc, wm_dir, log_path = _hung_writer(writer, tmp_path)
    _stop(proc, signal.SIGINT)
    assert temps(wm_dir) == []
    create, done = rows(log_path)
    assert (create["ev"], done["ev"], done["outcome"]) == ("create", "done", "unlinked")
    assert create["tmp"] == done["tmp"] and create["pid"] == proc.pid


def test_the_sweep_clears_a_killed_writers_temp_and_the_receipt_names_the_dead_process(tmp_path, monkeypatch):
    proc, wm_dir, log_path = _hung_writer("wm.write_yaml", tmp_path)
    _stop(proc, "kill")
    (orphan,) = temps(wm_dir)
    old = time.time() - 3 * 3600
    os.utime(orphan, (old, old))
    monkeypatch.setattr(h, "LOG_PATH", log_path)
    report = h.sweep([wm_dir], tmp_path / "temp", apply=True, age_minutes=120)
    assert report["status"] == "swept" and not orphan.exists()
    receipt = json.loads(Path(report["receipt"]).read_text(encoding="utf-8"))
    assert receipt["entries"][0]["creator"]["pid"] == proc.pid
    assert [r["outcome"] for r in rows(log_path) if r["ev"] == "done"] == ["swept"]


# -- the sweep ----------------------------------------------------------------

def _orphan(directory: Path, name="working-memory.yaml.a1b2c3d4.tmp", body=b"partial: " * 200, age_min=180):
    directory.mkdir(parents=True, exist_ok=True)
    p = directory / name
    p.write_bytes(body)
    t = time.time() - age_min * 60
    os.utime(p, (t, t))
    return p


def test_a_temp_younger_than_the_age_gate_survives_and_nothing_is_archived(log, tmp_path):
    young = _orphan(tmp_path / "s", age_min=30)
    report = h.sweep([tmp_path / "s"], tmp_path / "temp", apply=True, age_minutes=120)
    assert young.exists()
    assert (report["status"], report["found"], report["eligible"], report["younger_than_gate"]) == \
        ("nothing-to-sweep", 1, 0, 1)
    assert not (tmp_path / "temp").exists(), "no archive directory for a run that archived nothing"


def test_only_the_temps_past_the_gate_are_swept_when_old_and_young_sit_together(log, tmp_path):
    old = _orphan(tmp_path / "s", "working-memory.yaml.oldoldol.tmp", age_min=180)
    young = _orphan(tmp_path / "s", "working-memory.yaml.youngyou.tmp", age_min=30)
    report = h.sweep([tmp_path / "s"], tmp_path / "temp", apply=True, age_minutes=120)
    assert (report["status"], report["removed"], report["younger_than_gate"]) == ("swept", 1, 1)
    assert not old.exists() and young.exists()


def test_an_old_temp_is_archived_verified_removed_and_receipted(log, tmp_path):
    body = bytes(range(256)) * 400
    old = _orphan(tmp_path / "session", body=body)
    report = h.sweep([tmp_path / "session"], tmp_path / "temp", apply=True, age_minutes=120,
                     agent="zed", caller="test")
    assert report["status"] == "swept" and report["removed"] == 1 and not old.exists()
    adir = Path(report["archive"])
    assert adir.parent == tmp_path / "temp" and (adir / ".archive-marker").is_file()
    receipt = json.loads((adir / "RECEIPT.json").read_text(encoding="utf-8"))
    (entry,) = receipt["entries"]
    assert gzip.decompress((adir / entry["archive_file"]).read_bytes()) == body
    assert entry["sha256"] == hashlib.sha256(body).hexdigest()
    assert (entry["bytes"], entry["bytes_read"]) == (len(body), len(body))
    assert (entry["result"], entry["readback"]) == ("removed", "ok")
    assert receipt["by"] == {"caller": "test", "agent": "zed", "pid": os.getpid()}
    assert receipt["status"] == "swept" and "restore" in receipt and "kept_of_each_temp" in receipt


def test_the_archive_marker_exists_before_the_first_archive_file_is_written(log, tmp_path, monkeypatch):
    seen = []
    real = h._archive_one

    def spy(src, gz_path):
        seen.append((gz_path.parent / ".archive-marker").exists())
        return real(src, gz_path)

    monkeypatch.setattr(h, "_archive_one", spy)
    _orphan(tmp_path / "s")
    h.sweep([tmp_path / "s"], tmp_path / "temp", apply=True, age_minutes=120)
    assert seen == [True], "the purge could take the archive directory if the marker came second"


def test_a_dry_run_writes_and_removes_nothing_but_reports_what_it_would_take(log, tmp_path):
    old = _orphan(tmp_path / "s")
    report = h.sweep([tmp_path / "s"], tmp_path / "temp", apply=False, age_minutes=120)
    assert (report["mode"], report["status"], report["eligible"]) == ("dry-run", "dry-run", 1)
    assert report["entries"][0]["name"] == old.name
    assert old.exists() and not (tmp_path / "temp").exists()


def test_the_sweep_set_is_an_inclusion_list_and_never_touches_a_directory_or_a_symlink(log, tmp_path):
    d = tmp_path / "s"
    live = _orphan(d, "working-memory.yaml", body=b"live: document\n")
    keep_names = ["working-memory.yaml.tmp", "working-memory.yaml.bak", "working-memory.yaml.a1b2c3d4.tmp.bak",
                  "working-memory.yaml.A1B2C3D4.tmp", "working-memory.yaml.a1b2c3d.tmp",
                  "working-memory.yaml.a1b2c3d45.tmp", "other.yaml.a1b2c3d4.tmp"]
    target_name = "working-memory.yaml.t4rg_e7x.tmp"
    # NTFS ignores letter case: two of these names that differ only in case would be one file.
    assert len({n.lower() for n in keep_names + [target_name]}) == len(keep_names) + 1
    kept = {n: _orphan(d, n, body=n.encode()) for n in keep_names}
    (d / "working-memory.yaml.dirdirdi.tmp").mkdir()
    link = d / "working-memory.yaml.linklink.tmp"
    try:
        link.symlink_to(live)
    except OSError:
        link = None
    target = _orphan(d, target_name)
    report = h.sweep([d], tmp_path / "temp", apply=True, age_minutes=120)
    assert (report["status"], report["found"], report["removed"]) == ("swept", 1, 1)
    assert not target.exists()
    assert all(p.exists() and p.read_bytes() == n.encode() for n, p in kept.items())
    assert live.read_bytes() == b"live: document\n" and (d / "working-memory.yaml.dirdirdi.tmp").is_dir()
    assert link is None or link.is_symlink()


def test_a_temp_that_changes_after_it_was_archived_is_left_in_place_and_reported(log, tmp_path, monkeypatch):
    real = h._archive_one

    def archive_then_change(src, gz_path):
        out = real(src, gz_path)
        with open(src, "ab") as f:
            f.write(b"a writer was still going")
        return out

    monkeypatch.setattr(h, "_archive_one", archive_then_change)
    p = _orphan(tmp_path / "s")
    report = h.sweep([tmp_path / "s"], tmp_path / "temp", apply=True, age_minutes=120)
    assert p.exists(), "a temp that no longer matches its archive must not be removed"
    assert (report["status"], report["removed"]) == ("partial", 0)
    assert report["left_in_place"] == [{"path": str(p), "result": "changed-since-archive"}]


def test_a_temp_rewritten_to_the_same_size_after_it_was_archived_is_left_in_place(log, tmp_path, monkeypatch):
    """Size alone cannot vouch for a temp: a writer that rewrote it in place keeps its length."""
    real = h._archive_one

    def archive_then_rewrite(src, gz_path):
        out = real(src, gz_path)
        with open(src, "r+b") as f:
            f.write(b"X" * os.path.getsize(src))
        return out

    monkeypatch.setattr(h, "_archive_one", archive_then_rewrite)
    p = _orphan(tmp_path / "s")
    report = h.sweep([tmp_path / "s"], tmp_path / "temp", apply=True, age_minutes=120)
    assert p.exists() and p.read_bytes() == b"X" * report["entries"][0]["bytes"]
    assert report["left_in_place"][0]["result"] == "changed-since-archive"


def test_a_temp_that_changes_while_it_is_being_archived_is_left_in_place(log, tmp_path, monkeypatch):
    real = h._archive_one

    def change_then_archive(src, gz_path):
        with open(src, "ab") as f:
            f.write(b"more bytes than the enumeration saw")
        return real(src, gz_path)

    monkeypatch.setattr(h, "_archive_one", change_then_archive)
    p = _orphan(tmp_path / "s")
    report = h.sweep([tmp_path / "s"], tmp_path / "temp", apply=True, age_minutes=120)
    assert p.exists()
    assert report["left_in_place"][0]["result"] == "changed-during-archive"


def test_a_temp_that_appears_during_the_run_is_reported_and_never_removed(log, tmp_path, monkeypatch):
    real = h._archive_one
    late = {}

    def archive_and_spawn(src, gz_path):
        late["p"] = _orphan(tmp_path / "s", "working-memory.yaml.latelate.tmp")
        return real(src, gz_path)

    monkeypatch.setattr(h, "_archive_one", archive_and_spawn)
    _orphan(tmp_path / "s")
    report = h.sweep([tmp_path / "s"], tmp_path / "temp", apply=True, age_minutes=120)
    assert report["status"] == "swept" and report["removed"] == 1
    assert late["p"].exists() and report["appeared_during_run"] == [str(late["p"])]


def test_an_archive_that_does_not_read_back_removes_nothing(log, tmp_path, monkeypatch):
    monkeypatch.setattr(h, "_read_back", lambda gz_path: None)
    p = _orphan(tmp_path / "s")
    report = h.sweep([tmp_path / "s"], tmp_path / "temp", apply=True, age_minutes=120)
    assert p.exists() and report["status"] == "archive-failed" and report["removed"] == 0
    assert report["entries"][0]["result"] == "archive-unverified"


def test_an_archive_directory_that_cannot_be_made_removes_nothing(log, tmp_path):
    blocker = tmp_path / "temp"
    blocker.write_text("a file where the archive root should be", encoding="utf-8")
    p = _orphan(tmp_path / "s")
    report = h.sweep([tmp_path / "s"], blocker, apply=True, age_minutes=120)
    assert p.exists() and report["status"] == "archive-failed" and "error" in report


def test_the_age_gate_has_a_floor_below_the_longest_measured_write(log, tmp_path):
    with pytest.raises(ValueError):
        h.sweep([tmp_path], tmp_path / "temp", apply=True, age_minutes=h.MIN_AGE_MINUTES - 1)
    assert h.MIN_AGE_MINUTES * 60 > 139.97, "the floor must sit above the longest write POST measured"


def test_the_cli_sweeps_the_agents_state_dir_and_every_session_dir(log, tmp_path, monkeypatch, capsys):
    import _paths
    root = tmp_path / "agents" / "zed"
    monkeypatch.setattr(_paths, "agent_dir", lambda name: root)
    monkeypatch.setattr(_paths, "agent_state_dir", lambda name: root / "session")
    monkeypatch.setattr(_paths, "agent_sessions_root", lambda name: root / "sessions")
    mine = [_orphan(root / "session", "working-memory.yaml.state000.tmp"),
            _orphan(root / "sessions" / "s1", "working-memory.yaml.sess0001.tmp"),
            _orphan(root / "sessions" / "s2", "working-memory.yaml.sess0002.tmp")]
    rc = h.main(["sweep", "--agent", "zed", "--apply", "--caller", "cli-test"])
    out = json.loads(capsys.readouterr().out)
    assert rc == 0 and out["status"] == "swept" and out["removed"] == 3
    assert not any(p.exists() for p in mine)
    assert Path(out["archive"]).parent == root / "temp"


def test_the_cli_refuses_a_gate_under_the_floor_and_a_missing_agent(log, tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("MIND_AGENT", raising=False)
    assert h.main(["sweep", "--apply"]) == 2
    assert h.main(["sweep", "--agent", "zed", "--age-minutes", "5"]) == 2
    err = capsys.readouterr().err
    assert "no agent" in err and "floor" in err
