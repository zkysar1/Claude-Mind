"""The shared goal list stays readable whatever store code one box has loaded ().

The three cases of 2026-12-25, played with real processes and an in-memory object store: a WRITER process runs a
checkout whose _owncloud_composite.py was edited, and a READER process runs the committed code of the same checkout.
  1. the service runs an uncommitted edit (loaded while it runs, or at its restart: both are "a process that imported
     the edited file"), whose head only the writing process can join
  2. the same edit, with its new part switched on in the shared config: the proof in a separate process still refuses it
  3. the edit is committed and pushed, so main carries it too: a second process with that very code cannot join it
Plus: the reader names an unknown part and the writing box; the service start and a release warn; the gates offer the
parking way; what a write costs; and the control, an unedited checkout still writes the composite layout.
"""
from __future__ import annotations

import http.client
import json
import os
import pickle
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path, PurePosixPath
from types import SimpleNamespace

import pytest
pytest.importorskip("botocore.exceptions")  # optional: only the own-cloud storage backend uses it

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import _composite_layout_guard as guard  # noqa: E402
import _owncloud_composite as comp  # noqa: E402
import _rt  # noqa: E402

COMPOSITE = "core/scripts/_owncloud_composite.py"
# The shape of the edit of that night: a value leaves the head for a segment of its own, and a marker made at process
# start stands in its place. Its own round trip passes, because it runs in the process that made the marker.
CENSUS_EDIT = '''
import uuid
_MARK = "census-" + uuid.uuid4().hex
_GOAL_RANGE = re.compile(r"(?:[0-9]+|x|census)\\Z")
_split_v1, _join_v1 = split, join
def split(raw, span=SEGMENT_SPAN):
    cut = _split_v1(raw, span)
    doc, segments = json.loads(cut.head), dict(cut.segments)
    for shell in doc["aspirations"]:
        body = (dumps(shell["census"]) + "\\n").encode("ascii")
        shell["census"] = _MARK
        segments[shell["id"] + "/census"] = body
        doc["segments"][shell["id"] + "/census"] = {"md5": _md5(body), "bytes": len(body), "goals": 0}
    head = (dumps(doc) + "\\n").encode("ascii")
    if join(head, segments) != raw:
        raise NotSplittable("round trip differs from the input")
    return Split(head, segments, doc["segments"])
def join(head, segments):
    doc = json.loads(head)
    for shell in doc["aspirations"]:
        if shell["census"] == _MARK:
            shell["census"] = json.loads(segments[shell["id"] + "/census"])
            del doc["segments"][shell["id"] + "/census"]
    return _join_v1((dumps(doc) + "\\n").encode("ascii"), segments)
'''
# The same fault with no new part at all: only a process that made the marker can take it off again.
MARKER_EDIT = '''
import uuid
_MARK = uuid.uuid4().hex
_split_v1, _join_v1 = split, join
def split(raw, span=SEGMENT_SPAN):
    cut = _split_v1(raw, span)
    return Split(cut.head.replace(b'"title": "', b'"title": "' + _MARK.encode()), cut.segments, cut.manifest)
def join(head, segments):
    return _join_v1(head.replace(_MARK.encode(), b""), segments)
'''
DRIVER = '''
import os, pickle, sys
from pathlib import Path
root, tmp, act = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]
sys.path[:0] = [str(root / "core" / "scripts" / "tests"), str(root / "core" / "scripts")]
if os.environ.get("FLEET_CHECKOUT"):  # a copy in a temp folder sends no board line, so a board test calls this one real
    import _composite_layout_guard
    _composite_layout_guard._fleet_checkout = lambda: True
import test_owncloud_composite_read_g358202 as doubles
import _owncloud_composite as comp
assert Path(comp.__file__).is_relative_to(root)
comp.MIN_RAW_BYTES = 1
store = doubles._MemS3()
if (tmp / "store").exists():
    store.objects = pickle.loads((tmp / "store").read_bytes())
be, path, key = doubles._setup(tmp / act, store)
if act == "read":
    sys.stdout.buffer.write(be.read_bytes(path, force_fresh=True))
else:
    for name in ("old", "new"):
        be.read_bytes(path, force_fresh=True) if key in store.objects else None
        be.write_bytes(path, (tmp / name).read_bytes())
    (tmp / "store").write_bytes(pickle.dumps(store.objects))
    print("composite" if comp.is_head(store.objects[key]["Body"]) else "whole")
'''


def _git(root, *args):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    return subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t", *args], check=True,
                          capture_output=True, text=True, env=env).stdout.strip()


@pytest.fixture(scope="module")
def committed(tmp_path_factory):
    """A checkout of the store code whose HEAD and origin/main are the same commit."""
    root = tmp_path_factory.mktemp("box") / "repo"
    (root / "core" / "scripts" / "tests").mkdir(parents=True)
    for src in SCRIPTS.glob("*.py"):
        shutil.copy(src, root / "core" / "scripts")
    shutil.copy(Path(__file__).parent / "test_owncloud_composite_read_g358202.py", root / "core" / "scripts" / "tests")
    _git(root, "init", "-q")
    _git(root, "add", "core/scripts/*.py")
    _git(root, "commit", "-qm", "store code")
    _git(root, "update-ref", "refs/remotes/origin/main", "HEAD")
    return root


@pytest.fixture
def box(committed, tmp_path):
    root = tmp_path / "repo"
    shutil.copytree(committed, root)
    return root


def _legacy(done=0):
    return "".join(json.dumps({"id": "asp-%d" % a, "title": "t%d" % a, "census": {"done": done}, "goals": [
        {"id": "g-%d-%d" % (a, n), "title": "goal"} for n in range(1, 4)]}) + "\n" for a in range(3)).encode("ascii")


def _run(root, tmp, act, **env):
    base = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "OWNCLOUD_", "PYTHONPATH"))}
    base.update({"RUNTIME_DIR": str(tmp / "rt"), "MACHINE_ID": "box-a", "OWNCLOUD_COMPOSITE_STORES": "test-env", **env})
    return subprocess.run([sys.executable, "-c", DRIVER, str(root), str(tmp), act], capture_output=True, env=base, timeout=120)


def _write(root, tmp, **env):
    (tmp / "old").write_bytes(_legacy())
    (tmp / "new").write_bytes(_legacy(done=1))
    done = _run(root, tmp, "write", **env)
    assert done.returncode == 0, done.stderr.decode()
    return done.stdout.decode().strip(), done.stderr.decode()


def _edit(root, text):
    with open(root / COMPOSITE, "a", encoding="utf-8") as fh:
        fh.write(text)


def _assert_whole_and_readable(tmp, reader, wrote, said):
    assert wrote == "whole"
    read = _run(reader, tmp, "read")
    assert read.returncode == 0, read.stderr.decode()
    assert read.stdout == _legacy(done=1)
    assert said.count("STORE CODE ALARM") == 1, said  # two refused writes, one alarm
    assert "written as one whole file" in (tmp / "rt" / "store-code-alarm.txt").read_text()


def test_control_an_unedited_checkout_writes_the_composite_layout(committed, tmp_path):
    wrote, said = _write(committed, tmp_path)
    assert wrote == "composite" and "ALARM" not in said
    read = _run(committed, tmp_path, "read")
    assert read.stdout == _legacy(done=1), read.stderr.decode()


@pytest.mark.parametrize("edit", [CENSUS_EDIT, MARKER_EDIT], ids=["census", "marker"])
def test_1_an_uncommitted_edit_writes_only_what_the_committed_reader_can_read(committed, box, tmp_path, edit):
    _edit(box, edit)
    wrote, said = _write(box, tmp_path)
    _assert_whole_and_readable(tmp_path, committed, wrote, said)


def test_2_the_switch_alone_does_not_let_an_unreadable_layout_out(committed, box, tmp_path):
    _edit(box, CENSUS_EDIT)
    wrote, said = _write(box, tmp_path, OWNCLOUD_COMPOSITE_LAYOUTS="segment:census")
    _assert_whole_and_readable(tmp_path, committed, wrote, said)
    assert "a separate process with the code of origin/main cannot read" in said


@pytest.mark.parametrize("edit", [CENSUS_EDIT, MARKER_EDIT], ids=["census", "marker"])
def test_3_the_same_code_pushed_to_main_is_refused_too(committed, box, tmp_path, edit):
    _edit(box, edit)
    _git(box, "commit", "-qam", "wip")
    _git(box, "update-ref", "refs/remotes/origin/main", "HEAD")
    wrote, said = _write(box, tmp_path, OWNCLOUD_COMPOSITE_LAYOUTS="segment:census")
    _assert_whole_and_readable(tmp_path, committed, wrote, said)
    assert _run(box, tmp_path, "read").stdout == _legacy(done=1)


def test_a_new_part_that_every_process_can_join_waits_for_the_switch(box, tmp_path):
    _edit(box, CENSUS_EDIT.replace('uuid.uuid4().hex', '"fixed"'))
    _git(box, "commit", "-qam", "readers first")
    _git(box, "update-ref", "refs/remotes/origin/main", "HEAD")
    wrote, said = _write(box, tmp_path)
    assert wrote == "whole" and "segment:census" in said and guard.PARTS_ENV in said
    (tmp_path / "store").unlink()
    wrote, said = _write(box, tmp_path, OWNCLOUD_COMPOSITE_LAYOUTS="segment:census")
    assert wrote == "composite", said


def test_a_checkout_without_git_goes_whole(box, tmp_path):
    (box / ".git").rename(box / "no-longer-git")  # not rmtree: git's files are read-only on Windows
    wrote, said = _write(box, tmp_path)
    assert wrote == "whole" and "the check could not run" in said


def test_a_reader_names_the_unknown_part_and_the_writing_box(committed, box, tmp_path):
    """The store as that night left it: written by the edited code with no guard in the way."""
    _edit(box, CENSUS_EDIT)
    path = box / "core" / "scripts" / "_composite_layout_guard.py"
    path.write_text(path.read_text(encoding="utf-8").replace("def refusal(", "refusal = lambda *a: None\ndef _off("), encoding="utf-8")
    assert _write(box, tmp_path)[0] == "composite"
    read = _run(committed, tmp_path, "read")
    said = read.stderr.decode()
    assert read.returncode != 0 and read.stdout == b""
    last = said.strip().splitlines()[-1]
    assert "IntegrityError" in last and "asp-0/census" in last and "head written by m1" in last


# --- the proof is kept, and what a write pays -------------------------------------------------------
@pytest.fixture
def fresh(monkeypatch, tmp_path):
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path / "rt"))
    monkeypatch.delenv(guard.PARTS_ENV, raising=False)
    calls = []
    real = guard._join_elsewhere
    monkeypatch.setattr(guard, "_join_elsewhere", lambda *a: calls.append(1) or real(*a))

    def forget():
        monkeypatch.setattr(guard, "_ref", None)
        monkeypatch.setattr(guard, "_proven", {})
        monkeypatch.setattr(guard, "_failed", {})
    forget()
    monkeypatch.setattr(guard, "_committed", lambda now=False: ("HEAD", ("a" * 40, "b" * 40)))
    monkeypatch.setattr(guard, "_git", lambda *a: (SCRIPTS / guard.CODE["ab".index(a[2][0])]).read_bytes())
    return calls, forget


def _ask(raw):
    cut = comp.split(raw)
    return guard.refusal(comp.pad_head(cut.head), lambda: cut.segments, raw)


def test_a_passed_proof_is_kept_for_the_next_process_and_a_new_shape_is_proven_again(fresh):
    calls, forget = fresh
    assert _ask(_legacy()) is None and _ask(_legacy(done=2)) is None and len(calls) == 1
    forget()  # a new process on this box
    assert _ask(_legacy()) is None and len(calls) == 1
    assert _ask(_legacy().replace(b'{"done": 0}', b'"gone"')) is None and len(calls) == 2


def test_a_failed_proof_is_kept_for_a_while_and_then_tried_again(fresh, monkeypatch):
    calls, forget = fresh
    real = guard._join_elsewhere
    monkeypatch.setattr(guard, "_join_elsewhere", lambda *a: real(*a) and "0" * 32)
    assert "joins other bytes" in _ask(_legacy()) and len(calls) == 1
    forget()
    assert "joins other bytes" in _ask(_legacy()) and len(calls) == 1
    monkeypatch.setattr(guard, "RETRY_S", 0)
    monkeypatch.setattr(guard, "_join_elsewhere", real)
    assert _ask(_legacy()) is None and len(calls) == 2


class _Git:
    """What git answers for the committed code: `code` per ref, or a failure for as long as `down`."""

    def __init__(self, monkeypatch, main):
        self.main, self.head, self.down, self.asked = main, "h", False, 0
        monkeypatch.setattr(guard, "_git", self)
        for name, value in (("_ref", None), ("_proven", {}), ("_failed", {}), ("REF_TTL_S", -1)):
            monkeypatch.setattr(guard, name, value)

    def __call__(self, *args):
        self.asked += 1
        if self.down:
            raise OSError("git: Resource temporarily unavailable")
        if args[0] == "for-each-ref":
            return b"refs/remotes/origin/main\n" if self.main else b""
        mark = self.main if args[1].startswith("origin/main") else self.head
        return ("\n".join(mark * 40 for _ in guard.CODE) + "\n").encode()


@pytest.fixture
def answers(monkeypatch, tmp_path):
    """The proof itself is a stub that says yes: these cases ask which code it was asked about, and when."""
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path / "rt"))
    monkeypatch.delenv(guard.PARTS_ENV, raising=False)
    against = []
    monkeypatch.setattr(guard, "_join_elsewhere", lambda blobs, head, segments: against.append(blobs[0][0]) or comp.joined_md5(head))
    return _Git(monkeypatch, "a"), against


def test_a_git_that_fails_for_a_moment_leaves_a_proven_layout_standing(answers, monkeypatch):
    git, against = answers
    assert _ask(_legacy()) is None and against == ["a"]
    git.down = True
    assert _ask(_legacy(done=3)) is None and against == ["a"]
    monkeypatch.setattr(guard, "ASK_AGAIN_S", -1)
    monkeypatch.setattr(guard, "OLD_ANSWER_S", -1)  # but not for ever
    assert "the check could not run" in _ask(_legacy(done=3))


def test_an_old_answer_of_git_never_lets_a_new_layout_out(answers, monkeypatch):
    git, against = answers
    assert _ask(_legacy()) is None
    new = _legacy().replace(b'{"done": 0}', b'"gone"')
    git.down = True
    assert "the check could not run" in _ask(new) and against == ["a"]
    git.down = False
    assert _ask(_legacy()) is None  # it was a doubt, not a verdict: nothing is held against this code
    monkeypatch.setattr(guard, "REF_TTL_S", 300)  # an answer young enough for a proven head
    git.main = "c"  # main has moved, a new head is judged against what it is now
    assert _ask(new) is None and against == ["a", "c"]


def test_a_failing_main_is_not_replaced_by_this_checkouts_own_commit(answers):
    git, against = answers
    real = git.__call__
    guard._git = lambda *a: real(*a) if a[0] == "for-each-ref" or not a[1].startswith("origin/main") else git_down()
    assert "the check could not run" in _ask(_legacy()) and against == []
    guard._git, git.main = git, ""  # no such ref at all: a checkout without that remote
    assert _ask(_legacy()) is None and against == ["h"]


def git_down():
    raise OSError("git: Resource temporarily unavailable")


def test_an_alarm_ends_with_its_cause_and_leaves_the_others(monkeypatch, tmp_path):
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path / "rt"))
    monkeypatch.setattr(guard, "_standing", {})
    guard.alarm("start", "started from changed code")
    guard.alarm("list", "goes out whole")
    assert guard.marker_path().read_text().count("STORE CODE ALARM") == 2
    guard.lift("list")
    assert "changed code" in guard.marker_path().read_text() and "whole" not in guard.marker_path().read_text()
    guard.lift("start")
    guard.lift("start")
    assert not guard.marker_path().exists()


def test_a_write_that_goes_out_right_again_ends_the_alarm_of_the_one_before(monkeypatch, tmp_path):
    import test_owncloud_composite_read_g358202 as doubles
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path / "rt"))
    monkeypatch.setenv("MACHINE_ID", "box-a")
    monkeypatch.setenv("OWNCLOUD_COMPOSITE_STORES", doubles.ENV_ID)
    monkeypatch.setattr(comp, "MIN_RAW_BYTES", 1)
    monkeypatch.setattr(guard, "_standing", {})
    be, path, key = doubles._setup(tmp_path, doubles._MemS3())
    seen = []
    for n, why in enumerate(("a doubt", None, "a doubt")):
        monkeypatch.setattr(guard, "refusal", lambda *a, _why=why: _why)
        be.write_bytes(path, _legacy(done=n))
        seen.append((comp.is_head(be.s3.objects[key]["Body"]), guard.marker_path().exists()))
    assert seen == [(False, True), (True, False), (False, True)]


def test_a_write_pays_less_than_50_ms_once_its_shapes_are_proven(fresh):
    """A head more than twice the live one (665,247 bytes on 2026-12-25, where the median was 4 ms)."""
    raw = "".join(json.dumps({"id": "asp-%d" % a, "title": "t" * 200, "census": {str(n): "x" * 40 for n in range(150)},
                              "goals": [{"id": "g-%d-1" % a}]}) + "\n" for a in range(210)).encode("ascii")
    cut = comp.split(raw)
    head = comp.pad_head(cut.head)
    assert len(head) > 1_600_000
    assert guard.refusal(head, lambda: cut.segments, raw) is None
    times = []
    for _ in range(9):
        began = time.perf_counter()
        assert guard.refusal(head, lambda: pytest.fail("no proof is due"), raw) is None
        times.append(time.perf_counter() - began)
    assert sorted(times)[4] < 0.050, times


# --- the warnings and the parking way ---------------------------------------------------------------
def _tool(root, tmp, *args, cwd=None, **more):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update({"RUNTIME_DIR": str(tmp / "rt"), "STORAGE_BACKEND": "local", "MIND_WORLD": str(tmp / "world"),
                "MIND_AGENT": "alpha", **more})
    return subprocess.run([sys.executable, *args], capture_output=True, text=True, env=env, cwd=cwd or root, timeout=60)


def test_a_release_warns_only_when_store_code_is_changed(box, tmp_path):
    tool, shared = "core/scripts/_composite_layout_guard.py", {"STORAGE_BACKEND": "own-cloud"}
    clean = _tool(box, tmp_path, tool, "release", "g-1-1", **shared)
    assert (clean.returncode, clean.stdout, clean.stderr) == (0, "", "")
    _edit(box, "# half done\n")
    alone = _tool(box, tmp_path, tool, "release", "g-1-1")
    assert (alone.returncode, alone.stdout, alone.stderr) == (0, "", "")  # a local store: no fleet loads this code
    said = _tool(box, tmp_path, tool, "release", "g-1-1", **shared)
    assert said.returncode == 0 and said.stdout == ""
    assert "bash core/scripts/park-change.sh g-1-1 " + COMPOSITE in said.stderr
    wrapper = (SCRIPTS / "aspirations-release.sh").read_text(encoding="utf-8")
    assert wrapper.count("_release_kept_claim || _wip park >/dev/null\n") == 2
    assert wrapper.count("_store_code_warn\n") == 2


def test_a_service_start_from_a_changed_checkout_raises_the_alarm_and_a_clean_one_clears_it(box, tmp_path):
    start = ("-c", "import sys; sys.path.insert(0, 'core/scripts'); import _composite_layout_guard as g; g.check_start()")
    marker = tmp_path / "rt" / "store-code-alarm.txt"
    _edit(box, "# half done\n")
    said = _tool(box, tmp_path, *start).stderr
    assert "STORE CODE ALARM" in said and COMPOSITE in said and marker.exists()
    _git(box, "checkout", "--", COMPOSITE)
    assert _tool(box, tmp_path, *start).stderr == "" and not marker.exists()
    daemon = (SCRIPTS.parents[1] / "mind_api" / "src" / "__main__.py").read_text(encoding="utf-8")
    assert "_composite_layout_guard.check_start()" in daemon


def test_a_claim_shows_the_standing_alarm_on_stderr_only(tmp_path, monkeypatch):
    from test_claim_start_flag import GOAL, _run as claim
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path / "rt"))
    reply = {"goal": {"id": GOAL, "status": "pending"}}
    (tmp_path / "quiet").mkdir()
    assert "ALARM" not in claim(tmp_path / "quiet", [GOAL], reply)[0].stderr
    monkeypatch.setattr(guard, "_standing", {})
    guard.alarm("start", "changed here")
    done = claim(tmp_path, [GOAL], reply)[0]
    assert done.returncode == 0 and "STORE CODE ALARM" in done.stderr and "ALARM" not in done.stdout


def test_parking_saves_the_change_and_puts_the_file_back(box, tmp_path):
    (tmp_path / "world").mkdir()
    before = (box / COMPOSITE).read_bytes()
    _edit(box, "# half done\n")
    edited = (box / COMPOSITE).read_bytes()
    done = _tool(box, tmp_path, "core/scripts/park_change.py", "g-1-1", COMPOSITE)
    assert done.returncode == 0, done.stderr
    assert (box / COMPOSITE).read_bytes() == before and "mind-api-start.sh --restart" in done.stdout
    patch, = (tmp_path / "world" / "audit-reports" / "g-1-1").glob("parked-*.patch")
    _git(box, "apply", str(patch))
    assert (box / COMPOSITE).read_bytes() == edited
    assert _tool(box, tmp_path, "core/scripts/park_change.py", "g-1-1", "core/scripts/_paths.py").returncode == 1


def _parked(tmp):
    return sorted((tmp / "world" / "audit-reports" / "g-1-1").glob("parked-*.patch"))


def _park(box, tmp, *names):
    (tmp / "world").mkdir(exist_ok=True)
    return _tool(box, tmp, "core/scripts/park_change.py", "g-1-1", *names)


def test_two_parkings_in_one_second_keep_both_changes(box, tmp_path):
    files = [COMPOSITE] + ["core/scripts/" + n for n in ("_owncloud_codec.py", "coordination_merge.py", "goal-selector.py")]
    for name in files:
        with open(box / name, "a", encoding="utf-8") as fh:
            fh.write("# half done in %s\n" % name)
    clock = tmp_path / "clock"  # one second for all four calls, so the case does not depend on this box's speed
    clock.mkdir()
    (clock / "sitecustomize.py").write_text("import time\ntime.gmtime = lambda *a, _r=time.gmtime: _r(0)\n")
    (tmp_path / "world").mkdir()
    for name in files:
        done = _tool(box, tmp_path, "core/scripts/park_change.py", "g-1-1", name, PYTHONPATH=str(clock))
        assert done.returncode == 0, done.stderr
    kept = "".join(p.read_text(encoding="utf-8") for p in _parked(tmp_path))
    assert "19700101T000000Z" in _parked(tmp_path)[0].name
    assert [name for name in files if "# half done in %s\n" % name not in kept] == []


@pytest.mark.parametrize("name", ["_owncloud_composite.py", "storage_backend.py", "_composite_layout_guard.py", "_paths.py"])
def test_an_edit_that_does_not_load_can_be_parked(box, tmp_path, name):
    before = (box / "core" / "scripts" / name).read_bytes()
    with open(box / "core" / "scripts" / name, "a", encoding="utf-8") as fh:
        fh.write("\ndef half_done(:\n")
    done = _park(box, tmp_path, "core/scripts/" + name)
    assert done.returncode == 0, done.stderr
    assert (box / "core" / "scripts" / name).read_bytes() == before
    assert "def half_done(:" in _parked(tmp_path)[0].read_text(encoding="utf-8")
    assert not list((box / ".git").glob("parked-*"))


def test_a_deleted_file_comes_back_and_a_new_staged_one_is_left_alone(box, tmp_path):
    codec, new = box / "core" / "scripts" / "_owncloud_codec.py", box / "core" / "scripts" / "_new_layout.py"
    codec.unlink()
    new.write_text("x = 1\n", encoding="utf-8")
    _git(box, "add", str(new))
    done = _park(box, tmp_path, "core/scripts/_owncloud_codec.py", "core/scripts/_new_layout.py")
    assert done.returncode == 0, done.stderr
    assert codec.exists() and new.exists()
    assert "_new_layout" not in _parked(tmp_path)[0].read_text(encoding="utf-8")
    alone = _park(box, tmp_path, "core/scripts/_new_layout.py")
    assert alone.returncode == 1 and new.exists() and len(_parked(tmp_path)) == 1


@pytest.mark.parametrize("mark, what", [("MERGE_HEAD", "merge"), ("CHERRY_PICK_HEAD", "cherry-pick"), ("REVERT_HEAD", "revert"),
                                        ("rebase-merge", "rebase"), ("rebase-apply", "rebase")])
def test_nothing_is_put_back_while_a_merge_is_not_finished(box, tmp_path, mark, what):
    """HEAD has nothing of what the merge brings: put back, the file would leave the merge, and its push would undo it on main."""
    _edit(box, "# brought by the merge\n")
    brought = (box / COMPOSITE).read_bytes()
    (box / ".git" / mark).mkdir() if what == "rebase" else _git(box, "update-ref", mark, "HEAD")
    done = _park(box, tmp_path, COMPOSITE)
    assert done.returncode == 1 and "a " + what + " is not finished" in done.stderr, done.stderr
    assert (box / COMPOSITE).read_bytes() == brought and not _parked(tmp_path)
    (box / ".git" / mark).rmdir() if what == "rebase" else _git(box, "update-ref", "-d", mark)
    assert _park(box, tmp_path, COMPOSITE).returncode == 0 and len(_parked(tmp_path)) == 1


@pytest.mark.parametrize("setting", [("diff.noprefix", "true"), ("color.ui", "always"), ("diff.external", "true"),
                                     ("diff.context", "0"), ("diff.relative", "true"), ("apply.whitespace", "error")],
                         ids=lambda s: s[0])
def test_the_machines_own_git_settings_do_not_spoil_the_patch(box, tmp_path, setting):
    _git(box, "config", *setting)
    _edit(box, "# half done \n")
    edited = (box / COMPOSITE).read_bytes()
    done = _park(box, tmp_path, COMPOSITE)
    assert done.returncode == 0, done.stderr
    _git(box, "config", "--unset", setting[0])
    _git(box, "apply", str(_parked(tmp_path)[0]))
    assert (box / COMPOSITE).read_bytes() == edited


def test_a_store_that_takes_no_patch_leaves_it_on_the_box_and_says_where(box, tmp_path):
    (tmp_path / "world").write_text("a file where the world should be", encoding="utf-8")
    before = (box / COMPOSITE).read_bytes()
    _edit(box, "# half done\n")
    done = _tool(box, tmp_path, "core/scripts/park_change.py", "g-1-1", COMPOSITE)
    kept, = (box / ".git").glob("parked-*.patch")
    assert done.returncode == 1 and kept.name in done.stderr, done.stderr
    assert (box / COMPOSITE).read_bytes() == before and "+# half done" in kept.read_text(encoding="utf-8")


def test_the_parking_command_itself_works_while_the_path_code_does_not_load(box, tmp_path):
    from _bash_helpers import BASH
    for name in ("park-change.sh", "_paths.sh"):
        shutil.copy(SCRIPTS / name, box / "core" / "scripts" / name)
    with open(box / "core" / "scripts" / "_paths.py", "a", encoding="utf-8") as fh:
        fh.write("\ndef half_done(:\n")
    (tmp_path / "world").mkdir()
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update({"STORAGE_BACKEND": "local", "MIND_WORLD": str(tmp_path / "world"), "WORLD_PATH": str(tmp_path / "world")})
    done = subprocess.run([BASH, str(box / "core" / "scripts" / "park-change.sh"), "g-1-1", "core/scripts/_paths.py"],
                          capture_output=True, text=True, env=env, cwd=box, timeout=60)
    assert done.returncode == 0, done.stderr
    assert "def half_done(:" in _parked(tmp_path)[0].read_text(encoding="utf-8")


def test_the_gates_offer_the_parking_way_and_warn_off_a_wip_commit():
    from gates.uncommitted_work import refusal_body
    body = json.dumps(refusal_body("g-1-1", {"would_block": True, "dirty_framework_files": [COMPOSITE], "repo_path": "/r",
                                    "goal_id": "g-1-1", "override_applied": None}))
    for text in (body, (SCRIPTS / "uncommitted-work-gate.py").read_text(encoding="utf-8")):
        assert "park-change.sh" in text and "wip" in text and "If nobody works on it here" in text


def test_a_proof_counts_only_for_the_code_it_was_made_with(fresh, monkeypatch):
    calls, _ = fresh
    assert _ask(_legacy()) is None and len(calls) == 1
    monkeypatch.setattr(guard, "LOADED", "other code in this process")
    assert _ask(_legacy()) is None and len(calls) == 2
    monkeypatch.setattr(guard, "_committed", lambda now=False: ("HEAD", ("a1" * 20, "b" * 40)))  # another commit
    assert _ask(_legacy()) is None and len(calls) == 3


def test_one_process_does_not_repeat_a_failed_proof(fresh, monkeypatch):
    calls, _ = fresh
    real = guard._join_elsewhere
    monkeypatch.setattr(guard, "_join_elsewhere", lambda *a: real(*a) and "0" * 32)
    assert _ask(_legacy()) == _ask(_legacy()) != None and len(calls) == 1  # noqa: E711


def test_an_answer_that_takes_too_long_is_given_up_while_others_still_wait_for_the_lock(fresh, monkeypatch):
    calls, _ = fresh
    monkeypatch.setattr(guard, "BUDGET_S", 1)
    monkeypatch.setattr(guard, "_JOIN", "import time; time.sleep(30)")
    began = time.monotonic()
    assert "did not answer in 1 s" in _ask(_legacy()) and time.monotonic() - began < 5
    assert "did not answer" in _ask(_legacy()) and len(calls) == 1  # and the next write does not wait again
    assert guard._deadline is None and guard._left(20) == 20


def test_git_and_the_proof_share_one_budget(monkeypatch, tmp_path):
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path / "rt"))
    for name, value in (("_ref", None), ("_proven", {}), ("_failed", {})):
        monkeypatch.setattr(guard, name, value)
    given, real = [], subprocess.run

    def run(cmd, **more):
        given.append((cmd[0], more["timeout"]))
        time.sleep(0.05)
        if "for-each-ref" in cmd:
            return subprocess.CompletedProcess(cmd, 0, b"refs/remotes/origin/main\n", b"")
        if "rev-parse" in cmd:
            return subprocess.CompletedProcess(cmd, 0, b"a\nb\n", b"")
        if "cat-file" in cmd:
            return subprocess.CompletedProcess(cmd, 0, (SCRIPTS / guard.CODE["ab".index(cmd[-1])]).read_bytes(), b"")
        return real(cmd, **more)
    monkeypatch.setattr(guard.subprocess, "run", run)
    assert _ask(_legacy()) is None
    limits = [limit for _, limit in given]
    assert len(given) == 7 and given[-1][0] == sys.executable
    assert limits[0] <= guard.BUDGET_S < 10 and all(b <= a - 0.05 for a, b in zip(limits, limits[1:])), limits


def test_a_file_that_changes_while_it_is_saved_is_left_as_it_is(box, monkeypatch):
    import park_change
    real = park_change.git
    _edit(box, "# one\n")

    def git(*args, **more):
        said = real(*args, **more)
        if args[0] == "apply":  # the last step before the second look
            _edit(box, "# two\n")
        return said
    monkeypatch.setattr(park_change, "ROOT", box)
    monkeypatch.setattr(park_change, "git", git)
    with pytest.raises(SystemExit, match="changed while they were being saved"):
        park_change.main(["g-1-1", COMPOSITE])
    assert (box / COMPOSITE).read_text(encoding="utf-8").endswith("# one\n# two\n")


def test_the_staged_version_gets_a_patch_of_its_own_when_the_file_went_on(box, tmp_path):
    before = (box / COMPOSITE).read_bytes()
    _edit(box, "# staged words\n")
    staged = (box / COMPOSITE).read_bytes()
    _git(box, "add", COMPOSITE)
    (box / COMPOSITE).write_bytes(before + b"# later words\n")
    done = _park(box, tmp_path, COMPOSITE)
    assert done.returncode == 0, done.stderr
    assert (box / COMPOSITE).read_bytes() == before and not _git(box, "status", "--porcelain", "-uno")
    kept = {p.name.endswith("-staged.patch"): p for p in _parked(tmp_path)}
    assert set(kept) == {True, False} and kept[True].name in done.stdout
    assert "# later words" in kept[False].read_text(encoding="utf-8")
    _git(box, "apply", str(kept[True]))
    assert (box / COMPOSITE).read_bytes() == staged


def test_a_staged_version_that_is_the_file_itself_needs_no_second_patch(box, tmp_path):
    _edit(box, "# half done\n")
    _git(box, "add", COMPOSITE)
    assert _park(box, tmp_path, COMPOSITE).returncode == 0 and len(_parked(tmp_path)) == 1


def test_a_name_counts_from_the_callers_folder_when_it_is_there(box, tmp_path, monkeypatch):
    import park_change
    monkeypatch.setattr(park_change, "ROOT", box)
    monkeypatch.chdir(box / "core" / "scripts")
    assert park_change._named("_owncloud_composite.py") == str(box / COMPOSITE)
    assert park_change._named(COMPOSITE) == COMPOSITE
    monkeypatch.chdir(tmp_path)
    assert park_change._named(COMPOSITE) == COMPOSITE
    _edit(box, "# half done\n")
    (tmp_path / "world").mkdir()
    done = _tool(box, tmp_path, str(box / "core/scripts/park_change.py"), "g-1-1", "_owncloud_composite.py", cwd=box / "core" / "scripts")
    assert done.returncode == 0 and len(_parked(tmp_path)) == 1, done.stderr


def test_a_staged_version_that_changes_while_it_is_saved_is_left_as_it_is(box, monkeypatch):
    import park_change
    real = park_change.git
    _edit(box, "# one\n")
    _git(box, "add", COMPOSITE)
    _edit(box, "# two\n")

    def git(*args, **more):
        said = real(*args, **more)
        if args[0] == "apply" and "--cached" in args:
            _git(box, "add", COMPOSITE)
        return said
    monkeypatch.setattr(park_change, "ROOT", box)
    monkeypatch.setattr(park_change, "git", git)
    with pytest.raises(SystemExit, match="changed while they were being saved"):
        park_change.main(["g-1-1", COMPOSITE])
    assert (box / COMPOSITE).read_text(encoding="utf-8").endswith("# one\n# two\n")


# : an alarm also goes on the coordination board, one line for each cause.
@pytest.fixture
def board(tmp_path):
    """A stand-in for the store service's board endpoints. A POST is kept, and put on its board while `writes`; a GET
    reads the board back, `hide` seconds late for each line. It answers a POST when it may."""
    got, agents, lines, free = [], [], [], threading.Event()
    answer = {"status": 200, "writes": True, "hide": 0}
    free.set()

    class Endpoint(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"])).decode("utf-8")
            url = urllib.parse.urlsplit(self.path)
            query = dict(urllib.parse.parse_qsl(url.query))
            status = answer["status"]
            if answer["writes"]:
                lines.append({"channel": query["channel"], "text": body, "tags": query["tags"].split(","),
                              "seen": time.monotonic() + answer["hide"]})
            agents.append(self.headers.get("X-Mind-Agent"))
            got.append((url.path, query, body))
            free.wait(90)
            self._answer(status, b'{"ok": true, "id": "msg-1"}')

        def do_GET(self):
            ask = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(self.path).query))
            found = [m for m in lines if m["channel"] == ask.get("channel") and ask.get("tag") in m["tags"]
                     and m["seen"] <= time.monotonic()]
            if ask.get("json"):
                reply = "".join(json.dumps(m) + "\n" for m in found)
            else:  # the service's readable reply repeats the filters it was asked with
                reply = "-- %d messages matched; filters: tag=%s" % (len(found), ask.get("tag"))
            self._answer(200, reply.encode("utf-8"))

        def _answer(self, status, body):
            self.send_response(status)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Endpoint)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = tmp_path / "rt" / "daemon.port"  # where the service of this runtime folder writes it
    port.parent.mkdir()
    port.write_text(str(server.server_address[1]), encoding="utf-8")
    env = {"RT_PORT_FILE": "", "RT_DIR": "", "RT_CURL_TIMEOUT": "100", "FLEET_CHECKOUT": "1", "MIND_API_TOKEN": "",
           "MIND_AGENT": "", "OWNCLOUD_CACHE_TTL": "1"}
    try:
        yield SimpleNamespace(got=got, agents=agents, lines=lines, free=free, answer=answer, env=env)
    finally:
        free.set()
        server.shutdown()
        server.server_close()


def _wait(ready, seconds=40):
    end = time.monotonic() + seconds
    while not ready() and time.monotonic() < end:
        time.sleep(0.1)
    return ready()


def _post_log(tmp):
    path = tmp / "rt" / "store-code-alarm-post.log"
    return path.read_text(encoding="utf-8") if path.exists() else "no post log"


def _sent(tmp):
    claims = tmp / "rt" / "store-code-alarm-posted"
    return claims.is_dir() and any(p.stat().st_size for p in claims.iterdir())


def test_an_alarm_is_one_board_line_and_the_same_cause_gives_no_second(box, tmp_path, board):
    for name, conf in (("agent-a", ""), ("agent-b", "WORLD_PATH=/nowhere\n")):  # an empty conf sorts first
        (box / "agents" / name).mkdir(parents=True)
        (box / "agents" / name / "local-paths.conf").write_text(conf, encoding="utf-8")
    _edit(box, MARKER_EDIT)
    _write(box, tmp_path, **board.env)
    assert _wait(lambda: _sent(tmp_path)), _post_log(tmp_path)
    path, query, line = board.got[0]
    assert (path, query["channel"], query["author"]) == ("/v1/board/post", "coordination", "owncloud-sync")
    assert "box-a" in line and "park-change.sh <goal-id> " + COMPOSITE in line and "\n" not in line
    assert re.search(r"raised \d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ:", line), line
    assert board.agents == ["agent-b"]  # the service reads that agent's folders for the call
    _write(box, tmp_path, **board.env)  # a second process on this box raises the same alarm
    assert _wait(lambda: "already on the board" in _post_log(tmp_path)), _post_log(tmp_path)
    shutil.rmtree(tmp_path / "rt" / "store-code-alarm-posted")  # the box forgets what it sent; the board does not
    _write(box, tmp_path, **board.env)
    assert _wait(lambda: _sent(tmp_path)), _post_log(tmp_path)
    assert len(board.got) == 1
    shutil.rmtree(tmp_path / "rt" / "store-code-alarm-posted")
    _write(box, tmp_path, **dict(board.env, MACHINE_ID="box-b"))  # another box with that cause says so too
    assert _wait(lambda: len(board.got) == 2), _post_log(tmp_path)
    assert "box-b" in board.got[1][2]
    _edit(box, "# a different edit is a different cause\n")
    _write(box, tmp_path, **board.env)
    assert _wait(lambda: len(board.got) == 3), _post_log(tmp_path)


def test_a_board_that_does_not_take_the_line_changes_nothing_about_the_write(committed, box, tmp_path, board):
    board.free.clear()  # the board takes the call and then says nothing for a long time
    board.answer.update(status=500, writes=False)  # and then fails without writing
    _edit(box, MARKER_EDIT)
    began = time.monotonic()
    wrote, said = _write(box, tmp_path, **board.env)
    assert time.monotonic() - began < 45  # the write did not wait for the board
    _assert_whole_and_readable(tmp_path, committed, wrote, said)
    assert _wait(lambda: board.got), _post_log(tmp_path)  # and the line was sent all the same
    board.answer.update(status=200, writes=True)  # the board is well again
    board.free.set()
    assert _wait(lambda: _sent(tmp_path)), _post_log(tmp_path)  # the same sender got it there
    assert len(board.lines) == 1


def test_a_sender_that_cannot_reach_the_board_gives_its_claim_back(tmp_path, monkeypatch):
    calls, others = [], []

    def down(method, path, **more):
        calls.append(method)
        claim = next((tmp_path / "rt" / "store-code-alarm-posted").iterdir())
        others.append(guard._claim(claim.name))  # another alarm of this cause, while this one is being sent
        old = time.time() - guard.CLAIM_S - 5
        os.utime(claim, (old, old))  # a try that took long
        raise [_rt.RtError("down"), http.client.IncompleteRead(b"{")][len(calls) - 1]  # a reply that was cut

    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path / "rt"))
    monkeypatch.setenv("RT_CURL_TIMEOUT", "1")
    monkeypatch.setattr(guard, "changed_store_code", lambda: [])
    monkeypatch.setattr(guard, "POST_WAITS_S", (0, 0))
    monkeypatch.setattr(_rt, "rt_call", down)
    assert guard.post_alarm("a.jsonl", "a.jsonl: it joins other bytes") is False
    assert calls == ["GET", "GET"]  # nothing is sent while the board cannot be read
    assert others == [None, None]  # the claim stays with the sender that is still trying
    assert not list((tmp_path / "rt" / "store-code-alarm-posted").iterdir())  # so the next alarm tries again


def test_a_line_sent_late_says_when_the_alarm_was_raised(tmp_path, monkeypatch):
    sent = []

    def board_call(method, path, **more):
        if method == "POST":
            sent.append(more["body"])
        return ""

    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path / "rt"))
    monkeypatch.setattr(guard, "changed_store_code", lambda: [])
    monkeypatch.setattr(guard, "POST_WAITS_S", (2,))  # the board is reached only later
    monkeypatch.setattr(_rt, "rt_call", board_call)
    began = time.time()
    assert guard.post_alarm("a.jsonl", "a.jsonl: it joins other bytes") is True
    raised = re.search(r"raised (\S+Z):", sent[0]).group(1)
    assert raised <= time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(began + 1)), sent[0]


def test_the_sender_outlasts_an_outage_and_keeps_its_claim():
    assert sum(guard.POST_WAITS_S) >= 45 * 60
    assert max(guard.POST_WAITS_S) + 2 * 120 < guard.CLAIM_S  # one wait and two calls that take their whole time


def test_only_a_checkout_that_stays_sends_a_board_line(tmp_path, monkeypatch):
    sent, where = [], []
    monkeypatch.setattr(guard.subprocess, "Popen", lambda cmd, **more: sent.append((cmd, more)))
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path / "rt"))
    monkeypatch.setattr(guard, "_standing", {})
    monkeypatch.setattr(guard, "_throwaway", lambda root, temp: where.append((root, temp)) or False)  # tmp is throwaway
    stays, linked = tmp_path / "mind", tmp_path / "linked"
    (stays / ".git").mkdir(parents=True)
    linked.mkdir()
    (linked / ".git").write_text("gitdir: elsewhere\n", encoding="utf-8")
    monkeypatch.setattr(guard, "ROOT", stays)
    guard.alarm("x", "text")  # under pytest: nothing, even from a checkout that stays
    assert not sent
    monkeypatch.delenv("PYTEST_CURRENT_TEST")
    guard.alarm("x", "text")
    assert [cmd[2:] for cmd, _ in sent] == [["post", "x", "text"]]
    assert sent[0][1]["env"]["RT_PORT_FILE"] == str(tmp_path / "rt" / "daemon.port")  # this service's, not the shared one
    assert where[-1] == (stays.resolve(), Path(tempfile.gettempdir()).resolve())
    monkeypatch.setattr(guard, "ROOT", linked)  # a linked worktree
    assert not guard._fleet_checkout()
    monkeypatch.setattr(guard, "ROOT", stays)
    monkeypatch.setattr(guard, "_throwaway", lambda root, temp: True)  # a copy that will not stay
    assert not guard._fleet_checkout()
    monkeypatch.setattr(guard, "_throwaway", lambda root, temp: False)

    def no_process(*args, **more):
        raise OSError("no more processes")

    monkeypatch.setattr(guard.subprocess, "Popen", no_process)
    guard.alarm("y", "kept")  # the alarm stands, and the write it is raised from goes on
    assert "kept" in (tmp_path / "rt" / "store-code-alarm.txt").read_text(encoding="utf-8")


@pytest.mark.parametrize("root, throwaway", [
    ("/opt/mind", False),
    ("/home/u/GitHub/Mind", False),
    ("/scratch/mind", True),  # under the temp folder
    ("/opt/mind/agents/a/temp/wt", True),  # an agent's temp folder
    ("/var/tmp/mind", True),
    ("/home/u/Tmp/mind", True),
])
def test_a_copy_that_will_not_stay_is_told_by_its_folder(root, throwaway):
    assert guard._throwaway(PurePosixPath(root), PurePosixPath("/scratch")) is throwaway


@pytest.mark.parametrize("answer", ["none", 500, 429])
def test_a_line_that_may_have_arrived_is_not_sent_again(box, tmp_path, board, answer):
    env = dict(board.env)
    if answer == "none":
        board.free.clear()  # it takes the line and does not answer in time
        env["RT_CURL_TIMEOUT"] = "1"
    else:
        board.answer["status"] = answer  # an error that follows the write
    _edit(box, MARKER_EDIT)
    _write(box, tmp_path, **env)
    assert _wait(lambda: _sent(tmp_path)), _post_log(tmp_path)  # the next try finds the line on the board
    assert len(board.got) == 1


def test_a_line_the_service_does_not_show_yet_is_not_sent_again(box, tmp_path, board):
    board.answer.update(status=500, hide=7)  # the write landed, and the service reads a copy that is older
    _edit(box, MARKER_EDIT)
    _write(box, tmp_path, **dict(board.env, OWNCLOUD_CACHE_TTL="8"))
    assert _wait(lambda: _sent(tmp_path)), _post_log(tmp_path)
    assert len(board.got) == 1


@pytest.mark.parametrize("port_file", ["gone", "stale"])
def test_a_service_that_does_not_listen_yet_gets_the_line_when_it_does(box, tmp_path, board, port_file):
    port = tmp_path / "rt" / "daemon.port"
    number = port.read_text(encoding="utf-8")
    if port_file == "gone":
        port.unlink()  # a service that is being started again
    else:  # or the port file of the service that ran before
        with socket.socket() as free:
            free.bind(("127.0.0.1", 0))
            port.write_text(str(free.getsockname()[1]), encoding="utf-8")
    _edit(box, MARKER_EDIT)
    _write(box, tmp_path, **board.env)
    assert _wait(lambda: "not known to be on the board" in _post_log(tmp_path)), _post_log(tmp_path)
    port.write_text(number, encoding="utf-8")
    assert _wait(lambda: board.got), _post_log(tmp_path)
    assert board.got[0][0] == "/v1/board/post"


def test_without_a_changed_file_the_sentence_is_the_cause_whatever_its_numbers(monkeypatch):
    monkeypatch.setattr(guard, "changed_store_code", lambda: [])
    said = "%s is written as one whole file, which every reader takes: timed out after %s seconds in /tmp/layout-proof-%s/c"
    one, changed = guard._cause("a.jsonl", said % ("a.jsonl", "3.91", "ab12"))
    assert changed == [] and guard._cause("b.jsonl", said % ("b.jsonl", "0.5", "zz9"))[0] == one  # one line, not one a write
    assert guard._cause("a.jsonl", "a.jsonl is written as one whole file, which every reader takes: it joins other bytes")[0] != one
    line = guard._board_line("a.jsonl: it joins other bytes", [], "2026-01-01T00:00:00Z")
    assert "git log" in line and "park-change.sh" not in line and line.startswith("STORE CODE ALARM on ")


@pytest.mark.parametrize("name", [COMPOSITE, "core/scripts/coordination_merge.py"])
def test_one_changed_store_file_is_one_cause_for_a_start_and_for_a_write(tmp_path, monkeypatch, name):
    changed = tmp_path / name
    changed.parent.mkdir(parents=True)
    changed.write_text("one\n", encoding="utf-8")
    monkeypatch.setattr(guard, "ROOT", tmp_path)
    monkeypatch.setattr(guard, "changed_store_code", lambda: [name])
    start = guard._cause("start", "this store service started with uncommitted changes")[0]
    assert guard._cause("world/a.jsonl", "world/a.jsonl is written as one whole file")[0] == start
    assert "park-change.sh <goal-id> " + name in guard._board_line("world/a.jsonl is written whole", [name],
                                                                   "2026-01-01T00:00:00Z")
    changed.write_text("two\n", encoding="utf-8")
    assert guard._cause("start", "this store service started with uncommitted changes")[0] != start


def test_a_claim_nobody_finished_is_tried_again_and_a_sent_line_never(tmp_path, monkeypatch):
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path / "rt"))
    claim = guard._claim("k")
    assert claim and guard._claim("k") is None  # being sent
    old = time.time() - guard.CLAIM_S - 5
    os.utime(claim, (old, old))
    assert guard._claim("k") == claim  # its sender ended without a word
    claim.write_text("2026-01-01T00:00:00Z", encoding="utf-8")
    os.utime(claim, (old, old))
    assert guard._claim("k") is None
