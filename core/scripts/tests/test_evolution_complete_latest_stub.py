"""evolution-complete --latest-stub — the script, not the model, finds the stub.

After a self.md or program.md edit the PostToolUse hook writes an
awaiting_completion row and prints nothing, so the finalize call needed its
revision_id copied by hand out of a shared, multi-agent stream. --latest-stub
picks this agent's one pending row in the window, and refuses (exit 4, listing
the rows) when there is none or more than one.

Run: python3 -m pytest core/scripts/tests/test_evolution_complete_latest_stub.py
"""
import importlib.util
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))

AGENT = "evo-latest-test"
PARTNER = "evo-latest-partner"
NOW = datetime(2026, 12, 20, 12, 0, 0)


def _mod():
    spec = importlib.util.spec_from_file_location(
        "evo_complete_latest", SCRIPTS / "evolution-complete.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def _row(rid, agent=AGENT, minutes_ago=5, status="awaiting_completion",
         file_kind="agent_self", ts=None):
    return {"revision_id": rid, "agent": agent, "status": status,
            "file_kind": file_kind, "file_path": "agents/x/self.md",
            "change_class": "cosmetic", "section_changed": "Purpose",
            "ts": ts if ts is not None else
            (NOW - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%dT%H:%M:%S")}


def _write(path, rows):
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")


def _rows(path):
    return [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]


def _ids(rows):
    return [r["revision_id"] for r in rows]


# ── pending_stubs: the selection rule ────────────────────────────────────────

def test_one_pending_stub_of_this_agent_is_the_pick(tmp_path):
    _write(tmp_path / "self-evolution.jsonl",
           [_row("old-final", status="final"), _row("mine")])
    fresh, older = _mod().pending_stubs(tmp_path, "agent_self", AGENT, 120, now=NOW)
    assert _ids(fresh) == ["mine"] and older == []


def test_a_partners_newer_stub_is_ignored(tmp_path):
    _write(tmp_path / "self-evolution.jsonl",
           [_row("mine", minutes_ago=30), _row("theirs", agent=PARTNER, minutes_ago=1)])
    fresh, older = _mod().pending_stubs(tmp_path, "agent_self", AGENT, 120, now=NOW)
    assert _ids(fresh) == ["mine"] and older == []


def test_two_pending_stubs_are_both_returned_newest_first(tmp_path):
    _write(tmp_path / "self-evolution.jsonl",
           [_row("first", minutes_ago=40), _row("second", minutes_ago=10)])
    fresh, _ = _mod().pending_stubs(tmp_path, "agent_self", AGENT, 120, now=NOW)
    assert _ids(fresh) == ["second", "first"]


def test_a_stub_outside_the_window_or_without_a_readable_ts_is_older(tmp_path):
    _write(tmp_path / "self-evolution.jsonl",
           [_row("stale", minutes_ago=121), _row("no-ts", ts="garbage")])
    fresh, older = _mod().pending_stubs(tmp_path, "agent_self", AGENT, 120, now=NOW)
    assert fresh == [] and _ids(older) == ["stale", "no-ts"]


def test_program_reads_only_the_program_stream(tmp_path):
    _write(tmp_path / "self-evolution.jsonl", [_row("self-one")])
    _write(tmp_path / "program-evolution.jsonl", [_row("prog-one", file_kind="program")])
    fresh, _ = _mod().pending_stubs(tmp_path, "program", AGENT, 120, now=NOW)
    assert _ids(fresh) == ["prog-one"]


def test_a_missing_stream_or_a_bad_line_returns_nothing_and_does_not_raise(tmp_path):
    m = _mod()
    assert m.pending_stubs(tmp_path, "agent_self", AGENT, 120, now=NOW) == ([], [])
    (tmp_path / "self-evolution.jsonl").write_text("not json\n[1]\n", encoding="utf-8")
    assert m.pending_stubs(tmp_path, "agent_self", AGENT, 120, now=NOW) == ([], [])


# ── main(): end to end through the CLI ──────────────────────────────────────

def _stage(tmp_path, rows):
    root, world, meta = tmp_path / "root", tmp_path / "world", tmp_path / "meta"
    adir = root / "agents" / AGENT
    (adir / "session").mkdir(parents=True)
    (adir / "local-paths.conf").write_text(f"WORLD_PATH={world.as_posix()}\n", encoding="utf-8")
    world.mkdir()
    meta.mkdir()
    stream = world / "self-evolution.jsonl"
    _write(stream, rows)
    env = {k: v for k, v in os.environ.items() if not k.startswith("MIND_")}
    env.update(PROJECT_ROOT=str(root), STORAGE_BACKEND="local", PYTHONIOENCODING="utf-8",
               MIND_WORLD=str(world), MIND_META=str(meta), MIND_AGENT=AGENT)
    return stream, env


def _run(env, *args):
    return subprocess.run([sys.executable, str(SCRIPTS / "evolution-complete.py"), *args],
                          env=env, capture_output=True, text=True, timeout=60)


def _now_row(rid, **kw):
    """A row aged against the real clock, since main() uses datetime.now()."""
    minutes_ago = kw.pop("minutes_ago", 2)
    ts = (datetime.now() - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%dT%H:%M:%S")
    return _row(rid, ts=ts, **kw)


def test_cli_finalizes_the_one_stub_it_found(tmp_path):
    stream, env = _stage(tmp_path, [_now_row("theirs", agent=PARTNER, minutes_ago=1),
                                    _now_row("mine")])
    proc = _run(env, "--latest-stub", "agent_self", "--reasoning", "typo")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "FINALIZED mine" in proc.stdout
    assert [(r["revision_id"], r["status"]) for r in _rows(stream)] == [
        ("theirs", "awaiting_completion"), ("mine", "final")]


def test_cli_two_stubs_exit_4_listing_both_and_write_nothing(tmp_path):
    stream, env = _stage(tmp_path, [_now_row("first", minutes_ago=9), _now_row("second")])
    before = stream.read_text(encoding="utf-8")
    proc = _run(env, "--latest-stub", "agent_self", "--reasoning", "typo")
    assert proc.returncode == 4, proc.stdout + proc.stderr
    assert "first" in proc.stderr and "second" in proc.stderr
    assert stream.read_text(encoding="utf-8") == before


def test_cli_only_a_stale_stub_exits_4_and_names_it(tmp_path):
    stream, env = _stage(tmp_path, [_now_row("stale", minutes_ago=200)])
    before = stream.read_text(encoding="utf-8")
    proc = _run(env, "--latest-stub", "agent_self", "--reasoning", "typo")
    assert proc.returncode == 4, proc.stdout + proc.stderr
    assert "stale" in proc.stderr and "0 awaiting_completion" in proc.stderr
    assert stream.read_text(encoding="utf-8") == before
    # A wider window takes it.
    proc = _run(env, "--latest-stub", "agent_self", "--max-age-min", "300",
                "--reasoning", "typo")
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_cli_latest_stub_with_revision_id_is_a_usage_error(tmp_path):
    stream, env = _stage(tmp_path, [_now_row("mine")])
    proc = _run(env, "--latest-stub", "agent_self", "--revision-id", "mine")
    assert proc.returncode == 2 and "not allowed with" in proc.stderr, proc.stderr
    proc = _run(env, "--reasoning", "typo")
    assert proc.returncode == 2 and "required" in proc.stderr, proc.stderr
    assert _rows(stream)[0]["status"] == "awaiting_completion"


def test_cli_revision_id_path_is_unchanged(tmp_path):
    stream, env = _stage(tmp_path, [_now_row("a", minutes_ago=9), _now_row("b")])
    proc = _run(env, "--revision-id", "a", "--reasoning", "typo")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert [r["status"] for r in _rows(stream)] == ["final", "awaiting_completion"]
