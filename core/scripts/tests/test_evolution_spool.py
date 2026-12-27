"""Script evolution rows are spooled, not written inside the hook ().

The PostToolUse recorder used to append each row straight to the shared stream; a
backend append that could not finish within the 15 s hook budget lost the row for
good. These pins cover the contract in _evolution_spool.py: the recorder returns
under budget with the backend blocked, a later drain lands each row exactly once,
the readers that care (chain lookup, completer, git backfill) see rows that are
still spooled, and a skill edit is still written directly.

Run: STORAGE_BACKEND=local py -3 -m pytest core/scripts/tests/test_evolution_spool.py -q
"""
import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))

import _evolution_spool as spool  # noqa: E402
import _fileops  # noqa: E402

HOOK_BUDGET_SECONDS = 15  # .claude/settings.json timeout for evolution-record.sh
SID = "11111111-2222-3333-4444-555555555555"
AGENT = "evo-spool-test"

# Runs the real recorder with a backend whose JSONL appends never return. mode
# "direct" switches spooling off, which is the pre-fix write path.
HUNG_DRIVER = r"""
import runpy, sys, time
scripts, mode = sys.argv[1], sys.argv[2]
sys.path.insert(0, scripts)
import _fileops
real = _fileops.get_backend()
class Hung:
    def __getattr__(self, name):
        if name.startswith("append_jsonl"):
            return lambda *a, **k: time.sleep(600)
        return getattr(real, name)
_fileops.get_backend = lambda: Hung()
if mode == "direct":
    import _evolution_spool
    _evolution_spool.SPOOLED_KINDS = ()
runpy.run_path(scripts + "/evolution-record.py", run_name="__main__")
"""


def _stage(tmp_path):
    """A project root with one bound agent and a world; returns (root, world, env)."""
    root = tmp_path / "root"
    world = tmp_path / "world"
    meta = tmp_path / "meta"
    adir = root / "agents" / AGENT
    (adir / "session").mkdir(parents=True)
    (adir / "sessions" / SID).mkdir(parents=True)
    (adir / "sessions" / SID / "binding.yaml").write_text(f"agent: {AGENT}\n", encoding="utf-8")
    (adir / "local-paths.conf").write_text(f"WORLD_PATH={world.as_posix()}\n", encoding="utf-8")
    world.mkdir()
    meta.mkdir()
    env = {k: v for k, v in os.environ.items() if not k.startswith("MIND_")}
    env.pop("EVOLUTION_SPOOL_DIR", None)
    env.update(PROJECT_ROOT=str(root), STORAGE_BACKEND="local", PYTHONIOENCODING="utf-8",
               MIND_WORLD=str(world), MIND_META=str(meta))
    return root, world, env


def _plant_edit(root, target, body, kind="script_edit"):
    """What evolution-prepare.py leaves behind for an edit, then the edit."""
    target.write_text(body, encoding="utf-8")
    key = hashlib.sha256(str(target.resolve()).encode("utf-8")).hexdigest()[:6]
    sidecar = root / "agents" / AGENT / "session" / f"pending-evolution-{key}.json"
    sidecar.write_text(json.dumps({
        "file_kind": kind, "file_path_rel": "core/scripts/x.py",
        "before_hash": "sha256:000000000000", "history_snapshot": None,
        "previous_revision_id": None, "script_path": "core/scripts/x.py"}), encoding="utf-8")
    payload = {"tool_name": "Edit", "session_id": SID,
               "tool_input": {"file_path": str(target.resolve())}}
    return sidecar, json.dumps(payload).encode("utf-8")


def _record_with_hung_backend(env, payload, mode):
    return subprocess.run([sys.executable, "-c", HUNG_DRIVER, str(SCRIPTS), mode], input=payload,
                          env=env, capture_output=True, timeout=HOOK_BUDGET_SECONDS)


def _flush_cli(env, world):
    return subprocess.run([sys.executable, str(SCRIPTS / "_evolution_spool.py"), "flush", str(world)],
                          env=env, capture_output=True, timeout=60)


def _rows(path):
    if not path.exists():
        return []
    return [json.loads(ln) for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]


def _spooled(root):
    return [row for f in (root / "mind_api" / "state" / "evolution-spool").rglob("*.spool.jsonl")
            for row in _rows(f)]


def _row(rid, ts="2026-01-01T00:00:00", **extra):
    row = {"revision_id": rid, "ts": ts, "file_path": "core/scripts/x.py",
           "file_kind": "script_edit", "status": "awaiting_completion"}
    row.update(extra)
    return row


@pytest.fixture
def box(tmp_path, monkeypatch):
    """In-process spool and world under tmp_path; returns the script stream path."""
    monkeypatch.setenv("EVOLUTION_SPOOL_DIR", str(tmp_path / "spool"))
    world = tmp_path / "world"
    world.mkdir()
    return world / "script-evolution.jsonl"


# --------------------------------------------------------------- the outcome

def test_a_blocked_backend_cannot_cost_the_row_and_one_drain_lands_it_once(tmp_path):
    root, world, env = _stage(tmp_path)
    sidecar, payload = _plant_edit(root, tmp_path / "x.py", "print(1)\n")

    proc = _record_with_hung_backend(env, payload, "spool")  # raises on a budget miss

    assert proc.returncode == 0, proc.stderr
    assert not sidecar.exists()
    stream = world / "script-evolution.jsonl"
    assert not stream.exists(), "nothing may be written to the stream inside the hook"
    (row,) = _spooled(root)

    first = _flush_cli(env, world)
    second = _flush_cli(env, world)

    assert (first.returncode, second.returncode) == (0, 0), first.stderr + second.stderr
    assert [r["revision_id"] for r in _rows(stream)] == [row["revision_id"]]
    assert _spooled(root) == []


def test_control_the_direct_write_path_misses_the_hook_budget(tmp_path):
    """The same hung backend with spooling off, so the pin above can go red."""
    root, world, env = _stage(tmp_path)
    sidecar, payload = _plant_edit(root, tmp_path / "x.py", "print(1)\n")

    with pytest.raises(subprocess.TimeoutExpired):
        _record_with_hung_backend(env, payload, "direct")

    assert not (world / "script-evolution.jsonl").exists()
    assert _spooled(root) == []


def test_a_second_edit_chains_to_a_row_that_is_still_spooled(tmp_path):
    root, world, env = _stage(tmp_path)
    target = tmp_path / "x.py"
    for body in ("print(1)\n", "print(2)\n"):
        _, payload = _plant_edit(root, target, body)
        proc = subprocess.run([sys.executable, str(SCRIPTS / "evolution-record.py")], input=payload,
                              env=env, capture_output=True, timeout=60)
        assert proc.returncode == 0, proc.stderr
    first, second = _spooled(root)
    assert second["previous_revision_id"] == first["revision_id"]
    assert not (world / "script-evolution.jsonl").exists()


def test_a_skill_edit_is_written_directly_where_the_completion_flow_looks(tmp_path):
    root, world, env = _stage(tmp_path)
    _, payload = _plant_edit(root, tmp_path / "SKILL.md", "# skill\n", kind="skill_edit")

    proc = subprocess.run([sys.executable, str(SCRIPTS / "evolution-record.py")], input=payload,
                          env=env, capture_output=True, timeout=60)

    assert proc.returncode == 0, proc.stderr
    (row,) = _rows(world / "skill-evolution.jsonl")  # the line guard-544 takes
    assert (row["file_kind"], row["status"]) == ("skill_edit", "awaiting_completion")
    assert _spooled(root) == []


def test_an_edit_to_the_daemons_source_is_recorded_like_one_to_a_script(tmp_path):
    """Both real hooks around each edit. mind_api/src was core/runtime until May 2026."""
    root, _world, env = _stage(tmp_path)
    tracked = ["core/scripts/x.py", "core/config/x.yaml", "mind_api/src/endpoints/x.py"]
    for rel in tracked + ["mind_api/state/x.py", "mind_api/src/README.md", "core/logs/x.json",
                          "core/scripts/.python-shim/x.py"]:
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("a = 1\n", encoding="utf-8")
        payload = json.dumps({"tool_name": "Edit", "session_id": SID,
                              "tool_input": {"file_path": str(target)}}).encode("utf-8")
        for hook in ("evolution-prepare.py", "evolution-record.py"):
            proc = subprocess.run([sys.executable, str(SCRIPTS / hook)], input=payload,
                                  env=env, capture_output=True, timeout=60)
            assert proc.returncode == 0, proc.stderr
            target.write_text("a = 2\n", encoding="utf-8")
    rows = _spooled(root)
    assert sorted(r["script_path"] for r in rows) == sorted(tracked)
    assert all(r["before_hash"] and r["before_hash"] != r["after_hash"] for r in rows)


# --------------------------------------------------------------- drain rules

def test_n_rows_cost_one_backend_write(box, monkeypatch):
    calls = []
    real = _fileops.locked_append_jsonl_many
    monkeypatch.setattr(_fileops, "locked_append_jsonl_many",
                        lambda p, items: (calls.append(len(items)), real(p, items)))
    for rid in ("a", "b", "c"):
        spool.append(box, _row(rid))

    assert spool.flush(box) == 3
    assert calls == [3]
    assert [r["revision_id"] for r in _rows(box)] == ["a", "b", "c"]


def test_a_failed_flush_keeps_the_rows_for_the_next_one(box, monkeypatch):
    def down(path, items):
        raise TimeoutError("backend down")

    real = _fileops.locked_append_jsonl_many
    spool.append(box, _row("a"))
    monkeypatch.setattr(_fileops, "locked_append_jsonl_many", down)
    with pytest.raises(TimeoutError):
        spool.flush(box)
    spool.append(box, _row("b"))  # arrives while "a" is still set aside
    assert [r["revision_id"] for r in spool.pending(box)] == ["a", "b"]

    monkeypatch.setattr(_fileops, "locked_append_jsonl_many", real)
    assert spool.flush(box) == 2
    assert [r["revision_id"] for r in _rows(box)] == ["a", "b"]
    assert spool.pending(box) == []


def test_a_flush_that_died_after_landing_does_not_append_twice(box, monkeypatch):
    real = _fileops.locked_append_jsonl_many

    def lands_then_dies(path, items):
        real(path, items)
        raise KeyboardInterrupt

    spool.append(box, _row("a"))
    monkeypatch.setattr(_fileops, "locked_append_jsonl_many", lands_then_dies)
    with pytest.raises(KeyboardInterrupt):
        spool.flush(box)

    monkeypatch.setattr(_fileops, "locked_append_jsonl_many", real)
    assert spool.flush(box) == 0
    assert [r["revision_id"] for r in _rows(box)] == ["a"]
    assert spool.pending(box) == []


def test_a_row_written_into_the_rotated_file_mid_flush_is_not_lost(box, monkeypatch):
    real = _fileops.locked_append_jsonl_many
    rotated = spool._flushing_path(spool.spool_path(box))

    def late_hook(path, items):
        real(path, items)
        if [r["revision_id"] for r in items] == ["a"]:
            spool._append_line(rotated, _row("late"))  # opened before the rename

    spool.append(box, _row("a"))
    monkeypatch.setattr(_fileops, "locked_append_jsonl_many", late_hook)

    assert spool.flush(box) == 2
    assert [r["revision_id"] for r in _rows(box)] == ["a", "late"]
    assert spool.pending(box) == []


def test_a_torn_line_costs_only_its_own_row(box):
    path = spool.spool_path(box)
    path.parent.mkdir(parents=True)
    path.write_bytes(b'\n{"revision_id": "torn", "ts"')  # the writer died here
    spool.append(box, _row("healthy"))

    assert spool.flush(box) == 1
    assert [r["revision_id"] for r in _rows(box)] == ["healthy"]


def test_one_stream_failing_does_not_hold_back_the_other(box, monkeypatch):
    real = _fileops.locked_append_jsonl_many
    skill = box.parent / "skill-evolution.jsonl"

    def skill_down(path, items):
        if Path(path).name == skill.name:
            raise TimeoutError("lock")
        real(path, items)

    spool.append(box, _row("s"))
    spool.append(skill, _row("k", file_kind="skill_edit"))
    monkeypatch.setattr(_fileops, "locked_append_jsonl_many", skill_down)

    result = spool.flush_world(box.parent)

    assert result["script-evolution.jsonl"] == 1
    assert str(result["skill-evolution.jsonl"]).startswith("error: TimeoutError")
    assert [r["revision_id"] for r in spool.pending(skill)] == ["k"]


def test_a_refused_row_is_refused_at_spool_time_and_never_wedges_a_batch(box):
    bad = _row("bad", diff_excerpt="\udc80")
    with pytest.raises(ValueError):
        spool.append(box, bad)  # the hook then keeps its sidecar, as before
    assert spool.pending(box) == []

    spool._append_line(spool.spool_path(box), bad)  # one that got in anyway
    spool.append(box, _row("good"))

    assert spool.flush(box) == 1
    assert [r["revision_id"] for r in _rows(box)] == ["good"]
    rejected = list(spool.spool_path(box).parent.glob("*.rejected"))
    assert [r["revision_id"] for f in rejected for r in _rows(f)] == ["bad"]


def test_the_hook_starts_one_background_flush_only_for_rows_that_waited(box, monkeypatch):
    started = []
    monkeypatch.setattr(spool.subprocess, "Popen", lambda args, **kw: started.append(args))
    spool.append(box, _row("fresh", ts="2999-01-01T00:00:00"))
    assert spool.maybe_flush_in_background(box.parent, box) is False

    spool.spool_path(box).unlink()
    spool.append(box, _row("old"))
    assert spool.maybe_flush_in_background(box.parent, box) is True
    assert started[0][-2:] == ["flush", str(box.parent)]

    held = spool._os_lock(spool._lock_path(spool.spool_path(box)), wait=False)  # a flush is running
    try:
        assert spool.maybe_flush_in_background(box.parent, box) is False
        assert spool.flush(box) == 0
    finally:
        spool._os_unlock(held)
    assert len(started) == 1


def test_a_torn_first_line_does_not_stop_the_hook_starting_a_flush(box, monkeypatch):
    started = []
    monkeypatch.setattr(spool.subprocess, "Popen", lambda args, **kw: started.append(args))
    path = spool.spool_path(box)
    path.parent.mkdir(parents=True)
    path.write_bytes(b'\n{"revision_id": "torn", "ts"')
    spool.append(box, _row("old"))

    assert spool.maybe_flush_in_background(box.parent, box) is True


def test_a_held_flush_lock_is_never_taken_over_however_old(box):
    spool.append(box, _row("a"))
    lock = spool._lock_path(spool.spool_path(box))
    held = spool._os_lock(lock, wait=False)
    try:
        os.utime(lock, (0, 0))  # a flush that has run for hours
        assert spool.flush(box) == 0
        assert [r["revision_id"] for r in spool.pending(box)] == ["a"]
    finally:
        spool._os_unlock(held)
    assert spool.flush(box) == 1


# Takes the flush lock and holds it until killed.
HOLDER = r"""
import sys, time
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import _evolution_spool
fd = _evolution_spool._os_lock(Path(sys.argv[2]), wait=False)
print("held" if fd is not None else "refused", flush=True)
time.sleep(600)
"""


def test_a_killed_flushers_lock_blocks_nobody(box):
    spool.append(box, _row("a"))
    lock = spool._lock_path(spool.spool_path(box))
    holder = subprocess.Popen([sys.executable, "-c", HOLDER, str(SCRIPTS), str(lock)],
                              stdout=subprocess.PIPE)
    try:
        assert holder.stdout.readline().strip() == b"held"
        assert spool.flush(box) == 0
    finally:
        holder.kill()
        holder.wait(timeout=30)

    assert spool.flush(box) == 1


def test_a_short_write_raises_so_the_hook_keeps_its_sidecar(box, monkeypatch):
    real = os.write
    monkeypatch.setattr(spool.os, "write", lambda fd, data: real(fd, data[: len(data) // 2]))
    with pytest.raises(OSError, match="short write"):
        spool.append(box, _row("a"))


# --------------------------------------------------------------- readers

def _load(script):
    spec = importlib.util.spec_from_file_location(script.replace("-", "_")[:-3] + "_spool",
                                                  SCRIPTS / script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_pending_never_misses_a_row_a_flush_is_rotating(box, monkeypatch):
    spool.append(box, _row("a"))
    path = spool.spool_path(box)
    real = spool._read_rows

    def rotate_after_a_read(target):
        rows = real(target)
        if path.exists():
            os.replace(path, spool._flushing_path(path))  # a flush lands between the reads
        return rows

    monkeypatch.setattr(spool, "_read_rows", rotate_after_a_read)
    assert "a" in [r["revision_id"] for r in spool.pending(box)]


def test_the_git_backfill_reads_the_spool_before_the_stream(box, monkeypatch):
    sweep = _load("evolution-git-sweep.py")
    skill = box.parent / "skill-evolution.jsonl"
    spool.append(skill, _row("k", file_kind="skill_edit", file_path=".claude/skills/a/SKILL.md",
                             after_hash="sha256:abc"))
    real = sweep._stream_rows

    def read_then_flush(world_dir, fname):
        rows = list(real(world_dir, fname))
        spool.flush(Path(world_dir) / fname)  # a flush lands between the two reads
        return rows

    monkeypatch.setattr(sweep, "_stream_rows", read_then_flush)
    seen = sweep.load_existing_after_hashes(box.parent)

    assert seen["skill_edit"][(".claude/skills/a/SKILL.md", "sha256:abc")] == "k"


def test_the_completer_rewrites_under_the_appenders_lock(box, monkeypatch):
    complete = _load("evolution-complete.py")
    taken = []
    real = _fileops.acquire_lock

    def recording(path, *args, **kwargs):
        taken.append(Path(path))
        return real(path, *args, **kwargs)

    monkeypatch.setattr(_fileops, "acquire_lock", recording)
    _fileops.locked_append_jsonl_many(box, [_row("a")])
    complete.rewrite_stream(box, "a", _row("a", status="final"))

    assert len(taken) == 2 and taken[0] == taken[1]
    assert _rows(box)[0]["status"] == "final"


def test_the_completer_waits_out_a_flush_another_process_is_running(tmp_path, monkeypatch):
    root, world, env = _stage(tmp_path)
    env["EVOLUTION_SPOOL_DIR"] = str(tmp_path / "spool")
    monkeypatch.setenv("EVOLUTION_SPOOL_DIR", env["EVOLUTION_SPOOL_DIR"])
    stream = world / "script-evolution.jsonl"
    spool.append(stream, _row("r1", change_class="cosmetic"))
    held = spool._os_lock(spool._lock_path(spool.spool_path(stream)), wait=False)
    try:
        proc = subprocess.Popen([sys.executable, str(SCRIPTS / "evolution-complete.py"),
                                 "--revision-id", "r1", "--reasoning", "typo"],
                                env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        time.sleep(3)
        waiting = proc.poll() is None
    finally:
        spool._os_unlock(held)
    out, err = proc.communicate(timeout=60)

    assert waiting, out + err
    assert proc.returncode == 0, out + err
    assert [(r["revision_id"], r["status"]) for r in _rows(stream)] == [("r1", "final")]


def test_the_completer_lands_a_spooled_row_before_calling_it_missing(tmp_path):
    root, world, env = _stage(tmp_path)
    env["EVOLUTION_SPOOL_DIR"] = str(tmp_path / "spool")
    stream = world / "skill-evolution.jsonl"
    saved = os.environ.get("EVOLUTION_SPOOL_DIR")
    os.environ["EVOLUTION_SPOOL_DIR"] = env["EVOLUTION_SPOOL_DIR"]
    try:
        spool.append(stream, _row("skill-r1", file_kind="skill_edit", change_class="cosmetic"))
    finally:
        if saved is None:
            os.environ.pop("EVOLUTION_SPOOL_DIR")
        else:
            os.environ["EVOLUTION_SPOOL_DIR"] = saved

    proc = subprocess.run([sys.executable, str(SCRIPTS / "evolution-complete.py"),
                           "--revision-id", "skill-r1", "--reasoning", "typo"],
                          env=env, capture_output=True, timeout=60)

    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert [(r["revision_id"], r["status"]) for r in _rows(stream)] == [("skill-r1", "final")]


def test_the_git_backfill_counts_a_spooled_skill_row_as_captured(box):
    sweep = _load("evolution-git-sweep.py")
    skill = box.parent / "skill-evolution.jsonl"
    spool.append(skill, _row("k", file_kind="skill_edit", file_path=".claude/skills/a/SKILL.md",
                             after_hash="sha256:abc"))

    seen = sweep.load_existing_after_hashes(box.parent)

    assert seen["skill_edit"][(".claude/skills/a/SKILL.md", "sha256:abc")] == "k"
