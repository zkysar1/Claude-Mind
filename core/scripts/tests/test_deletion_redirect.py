"""The deleted-path redirect (tree-conservation plan, Phase 3 item 4).

A retirement stub used to sit at an old path and point onward. world/deletions.jsonl
replaces the stubs, so its pointer has to reach the model where the stub did: at the
moment a tool touches the old path. _deletion_record.redirect_note builds the advisory;
path-resolution-hook.py carries it for Write/Edit/MultiEdit, and the context-reads engine's
run_gate (context_reads.py, which context-reads.py's gate delegates to) for Read. Every
advisory case has a control showing the same path stays silent when nothing records it,
so a hook that advised on every path could not pass.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import _deletion_record as dr  # noqa: E402
from _context_reads_helper import load_context_reads  # noqa: E402

OLD = "knowledge/tree/a/old.md"
NEW = "knowledge/tree/b/new.md"
HOOK = SCRIPTS / "path-resolution-hook.py"


def _row(path, op="delete", ts="2026-10-23T00:00:00", successor=None, **extra):
    row = {"id": f"{op[:3]}-x-{path[-8:]}", "ts": ts, "op": op, "path": path,
           "md5": "d41d8cd98f00b204e9800998ecf8427e", "reason": "reorg a under b",
           "goal": "g-1-1", "by": "alpha@box", "successor": successor,
           "archive": {"locator": "s3://test-bucket/ayoai-mind/graveyard/world-deletions/x/" + path,
                       "md5": "d41d8cd98f00b204e9800998ecf8427e", "bytes": 0}}
    row.update(extra)
    return row


def _record(world, *rows):
    (world / "deletions.jsonl").write_text(
        "".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")


@pytest.fixture()
def world(tmp_path, monkeypatch):
    monkeypatch.setattr(dr, "_CACHE", {"key": None, "rows": {}})
    w = tmp_path / "world"
    (w / "knowledge" / "tree" / "a").mkdir(parents=True)
    (w / "knowledge" / "tree" / "b").mkdir(parents=True)
    return w


# ------------------------------------------------------------- redirect_note

def test_a_deleted_path_names_its_delete_and_a_successor_that_is_here(world):
    (world / NEW).write_text("live\n", encoding="utf-8")
    _record(world, _row(OLD, successor=NEW))
    note = dr.redirect_note(world, OLD, "Read")
    assert note.startswith(f"DELETED ON PURPOSE: world/{OLD} was deleted as del-x-")
    assert "reorg a under b; goal g-1-1" in note
    assert f"Its content lives on at world/{NEW}: use that path." in note
    assert "s3://test-bucket/ayoai-mind/graveyard/world-deletions/x/" in note
    assert f"--restore {OLD} --from-archive" in note
    assert "is stale: do not cite it" in note
    # control: the same record says nothing about a path it does not name
    assert dr.redirect_note(world, NEW, "Read") is None


def test_a_successor_absent_here_is_never_offered_as_the_place_to_go(world):
    _record(world, _row(OLD, successor="world/" + NEW))   # the world/ form normalizes too
    note = dr.redirect_note(world, OLD, "Read")
    assert f"recorded successor world/{NEW} is not on this box either" in note
    assert "use that path" not in note
    _record(world, _row(OLD))
    assert "No successor was recorded" in dr.redirect_note(world, OLD, "Read")


def test_silent_for_no_record_a_restored_path_and_a_prefix_match(world):
    assert dr.redirect_note(world, OLD, "Read") is None          # no record at all
    _record(world, _row(OLD), _row(OLD, op="restore", ts="2026-10-23T00:00:01"))
    assert dr.redirect_note(world, OLD, "Edit") is None          # a newer restore lifts it
    _record(world, _row(OLD + ".bak"))
    assert dr.redirect_note(world, OLD, "Read") is None          # substring hit, no row


def test_write_and_read_get_different_advice(world):
    _record(world, _row(OLD, successor=NEW))
    write = dr.redirect_note(world, OLD, "Write")
    assert "Writing here re-creates a path the fleet deleted" in write
    assert "DELETED BUT PRESENT" in write
    assert "do not cite it" not in write


def test_never_raises(world):
    (world / "deletions.jsonl").write_text(f"not json {OLD}\n{{\n", encoding="utf-8")
    assert dr.redirect_note(world, OLD, "Read") is None
    (world / "deletions.jsonl").unlink()
    (world / "deletions.jsonl").mkdir()                          # unreadable as a file
    assert dr.redirect_note(world, OLD, "Read") is None
    assert dr.redirect_note(None, OLD, "Read") is None


def test_rows_at_is_what_rows_reads_for_a_backend(world):
    _record(world, _row(OLD), _row(OLD, op="restore", ts="2026-10-23T00:00:01"), _row(NEW))

    class Be:
        _roots = [(world, "world")]

    got, err = dr.rows(Be())
    assert err is None and got == dr.rows_at(world)[0]
    assert got[OLD]["op"] == "restore" and got[NEW]["op"] == "delete"


# ---------------------------------------------------- the Write/Edit lane hook

def _project(tmp_path, world):
    proj = tmp_path / "proj"
    agent = proj / "agents" / "testagent"
    agent.mkdir(parents=True)
    meta = tmp_path / "meta"
    meta.mkdir()
    (agent / "local-paths.conf").write_text(
        f"WORLD_PATH={world.as_posix()}\nMETA_PATH={meta.as_posix()}\n", encoding="utf-8")
    return proj


def _hook(proj, file_path, tool):
    env = os.environ.copy()
    env.update(PROJECT_ROOT=proj.as_posix(), MIND_AGENT="testagent")
    payload = json.dumps({"tool_name": tool, "tool_input": {"file_path": file_path},
                          "session_id": "test-session"})
    r = subprocess.run([sys.executable, str(HOOK)], input=payload, capture_output=True,
                       text=True, env=env, cwd=str(proj))
    return json.loads(r.stdout)["hookSpecificOutput"] if r.stdout.strip() else None


def test_the_edit_hook_advises_a_deleted_world_path_and_never_denies(tmp_path, world):
    proj = _project(tmp_path, world)
    (world / NEW).write_text("live\n", encoding="utf-8")
    _record(world, _row(OLD, successor=NEW))
    out = _hook(proj, (world / OLD).as_posix(), "Edit")
    assert out["permissionDecision"] == "allow"
    assert out["additionalContext"].startswith(f"DELETED ON PURPOSE: world/{OLD}")
    assert "Writing here re-creates" in out["additionalContext"]
    # control: an unrecorded path in the same world is approved in silence
    assert _hook(proj, (world / NEW).as_posix(), "Edit") is None


# ---------------------------------------------------------- the Read lane gate
#
# context-reads.py's gate delegates to the engine: context_reads.run_gate over the CLI's
# module-level _SCOPE (). So these tests hand the CLI a Scope over the fixture
# world and stand in the engine's tracker read. The CLI is still the path under test:
# cmd_gate prints what the engine returns and exits with its code.

def _scope(cr, tmp_path, world):
    return cr._engine.Scope(project_root=tmp_path, world_dir=world)


def _tracked(cr, monkeypatch, paths):
    monkeypatch.setattr(cr._engine, "read_tracker", lambda scope, session_id=None: set(paths))


def test_the_read_gate_advises_a_first_read_and_still_blocks_a_reread(tmp_path, world,
                                                                       monkeypatch, capsys):
    cr = load_context_reads()
    monkeypatch.setattr(cr, "_SCOPE", _scope(cr, tmp_path, world))
    _record(world, _row(OLD, successor=NEW))
    target = cr.normalize_path(world / OLD)
    args = type("A", (), {"file_path": str(world / OLD), "session_id": None})

    _tracked(cr, monkeypatch, ())
    with pytest.raises(SystemExit) as first:
        cr.cmd_gate(args)
    assert first.value.code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["hookSpecificOutput"]["additionalContext"].startswith(
        f"DELETED ON PURPOSE: world/{OLD}")

    _tracked(cr, monkeypatch, {target})
    with pytest.raises(SystemExit) as again:
        cr.cmd_gate(args)
    assert again.value.code == 2                                  # the dedup gate is unchanged
    blocked = capsys.readouterr()
    assert blocked.err.startswith("Already in context")           # the reason is on stderr: the exit-2 contract
    assert blocked.out == ""                                      # and a re-read carries no redirect

    _tracked(cr, monkeypatch, ())
    args.file_path = str(world / NEW)
    with pytest.raises(SystemExit) as control:
        cr.cmd_gate(args)
    assert control.value.code == 0 and capsys.readouterr().out == ""


def test_the_engine_returns_exactly_what_emit_advisory_prints(tmp_path, world, monkeypatch):
    """The engine builds hook_helpers.emit_advisory's payload itself: it may not print, and
    importing hook_helpers reconfigures stdio. A change to the shape that reaches the model
    has to land in both, so compare against a real emit_advisory run, in a subprocess."""
    cr = load_context_reads()
    _record(world, _row(OLD, successor=NEW))
    _tracked(cr, monkeypatch, ())
    got = cr._engine.run_gate(_scope(cr, tmp_path, world), str(world / OLD))
    note = dr.redirect_note(world.as_posix(), OLD, "Read")
    path = os.pathsep.join(p for p in (str(SCRIPTS), os.environ.get("PYTHONPATH")) if p)
    printed = subprocess.run(
        [sys.executable, "-c",
         "import sys; from hook_helpers import emit_advisory; emit_advisory(sys.stdin.read())"],
        input=note, capture_output=True, text=True, encoding="utf-8",
        env=dict(os.environ, PYTHONPATH=path))
    assert note and printed.returncode == 0, printed.stderr
    assert got == (0, printed.stdout, printed.stderr)


def test_the_gate_allows_in_silence_when_the_record_reader_raises(tmp_path, world, monkeypatch):
    cr = load_context_reads()
    _record(world, _row(OLD, successor=NEW))
    _tracked(cr, monkeypatch, ())
    scope = _scope(cr, tmp_path, world)
    assert cr._engine.run_gate(scope, str(world / OLD))[1]        # control: this path advises

    def boom(*_a, **_k):
        raise RuntimeError("deletion record unreadable")

    monkeypatch.setitem(sys.modules, "_deletion_record", dr)      # the module the engine imports from
    monkeypatch.setattr(dr, "redirect_note", boom)
    assert cr._engine.run_gate(scope, str(world / OLD)) == (0, "", "")
