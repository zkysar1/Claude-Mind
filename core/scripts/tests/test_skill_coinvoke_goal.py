"""skill-coinvoke-goal.py and the gate's refusal row: execute Phase 4.28 from the ledgers.

The script half runs in-process with a tmp agent dir and an injected runner, so
no daemon is touched. The gate half fires the REAL hook with real hook-stdin
JSON (guard-802), with a throwaway agent under PROJECT_ROOT/agents/ that is
always torn down, as test_skill_gate_worker_loop_exempt.py does.
"""
from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path

import pytest

CORE_SCRIPTS = Path(__file__).resolve().parent.parent
PROJECT_ROOT = CORE_SCRIPTS.parent.parent
GATE_SH = CORE_SCRIPTS / "context-reads-skill-gate.sh"

sys.path.insert(0, str(CORE_SCRIPTS))
from _runtime_bash import bash_cmd  # noqa: E402  guard-580: never bare "bash"

_spec = importlib.util.spec_from_file_location(
    "skill_coinvoke_goal", CORE_SCRIPTS / "skill-coinvoke-goal.py")
scg = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(scg)

SID = "eeee5555-eeee-4eee-8eee-eeeeeeeeeeee"
OTHER = "ffff6666-ffff-4fff-8fff-ffffffffffff"


def _jsonl(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")


def _agent_dir(tmp_path, diary=(), invocations=(), refusals=()):
    adir = tmp_path / "agent"
    _jsonl(adir / "session" / "execution-diary.jsonl", diary)
    _jsonl(adir / "skill-invocations.jsonl", invocations)
    _jsonl(adir / "sessions" / SID / "skill-refusals.jsonl", refusals)
    return adir


def _start(goal, ts):
    return {"entry_type": "phase_start", "phase": "phase-4-execute", "timestamp": ts,
            "content": "phase_start phase-4-execute", "goal_id": goal}


def _inv(skill, ts, sid=SID):
    return {"ts": ts, "skill": skill, "agent": "alpha", "sid": sid, "invocation_source": "model"}


def _ref(skill, ts, sid=SID):
    return {"ts": ts, "skill": skill, "sid": sid, "refused": True}


def _runner(rc=0, err=""):
    calls = []

    def run(cmd):
        calls.append(cmd)
        return rc, "Logged co-invocation" if rc == 0 else "", err
    run.calls = calls
    return run


def _main(capsys, adir, *argv, run=None):
    run = run or _runner()
    assert scg.main(["--sid", SID, *argv], run=run, agent_dir=adir) == 0
    return json.loads(capsys.readouterr().out), run


def test_window_rows_refusals_and_drops(tmp_path, capsys):
    """Only this session's rows since the goal's phase-4 start count; a refused
    reload counts; loop skills and respond are dropped; the goal's skill is added."""
    adir = _agent_dir(
        tmp_path,
        diary=[_start("g-1-10", "2026-12-20T09:00:00"), _start("g-1-1", "2026-12-20T10:00:00")],
        invocations=[_inv("tree", "2026-12-20T09:59:59"),          # before the window
                     _inv("decompose", "2026-12-20T10:05:00"),
                     _inv("research-topic", "2026-12-20T10:06:00", sid=OTHER),
                     _inv("aspirations-verify", "2026-12-20T10:07:00"),
                     _inv("worker-loop", "2026-12-20T10:07:00"),
                     _inv("v2-run", "2026-12-20T10:07:00"),
                     _inv("respond", "2026-12-20T10:08:00")],
        refusals=[_ref("tree", "2026-12-20T10:09:00")])
    out, run = _main(capsys, adir, "--goal", "g-1-1", "--skill", "/forge-skill --name x")
    assert out["since"] == "2026-12-20T10:00:00"
    assert out["skills"] == ["decompose", "forge-skill", "tree"]
    assert out["logged"] is True and out["co_invoke_rc"] == 0 and out["reason"] == ""
    assert len(run.calls) == 1
    cmd = run.calls[0]
    assert cmd[-5:] == ["co-invoke", "--goal", "g-1-1", "--skills", "decompose,forge-skill,tree"]
    assert any(str(c).endswith("skill-relations.sh") for c in cmd)


def test_one_skill_calls_nothing(tmp_path, capsys):
    """The goal's own skill, also loaded during the window, is one skill: no call."""
    adir = _agent_dir(tmp_path, diary=[_start("g-1-1", "2026-12-20T10:00:00")],
                      invocations=[_inv("decompose", "2026-12-20T10:05:00")])
    out, run = _main(capsys, adir, "--goal", "g-1-1", "--skill", "/decompose")
    assert out["skills"] == ["decompose"] and out["logged"] is False
    assert out["reason"] == "fewer than 2 skills" and run.calls == []


def test_latest_phase_start_wins(tmp_path, capsys):
    """A recurring goal keeps its id: only its latest execution is the window."""
    adir = _agent_dir(
        tmp_path,
        diary=[_start("g-1-1", "2026-12-20T08:00:00"), _start("g-1-1", "2026-12-20T10:00:00")],
        invocations=[_inv("tree", "2026-12-20T09:00:00"), _inv("decompose", "2026-12-20T10:05:00")])
    out, run = _main(capsys, adir, "--goal", "g-1-1", "--skill", "")
    assert out["since"] == "2026-12-20T10:00:00" and out["skills"] == ["decompose"]
    assert run.calls == []


def test_no_phase_start_logs_nothing(tmp_path, capsys):
    adir = _agent_dir(tmp_path, diary=[_start("g-1-2", "2026-12-20T10:00:00")],
                      invocations=[_inv("tree", "2026-12-20T10:05:00"),
                                   _inv("decompose", "2026-12-20T10:06:00")])
    out, run = _main(capsys, adir, "--goal", "g-1-1", "--skill", "/forge-skill")
    assert out["since"] is None and out["skills"] == ["forge-skill"]
    assert "no phase-4-execute start for g-1-1" in out["reason"] and run.calls == []


def test_dry_run_and_missing_sid_call_nothing(tmp_path, capsys):
    adir = _agent_dir(tmp_path, diary=[_start("g-1-1", "2026-12-20T10:00:00")],
                      invocations=[_inv("tree", "2026-12-20T10:05:00")])
    out, run = _main(capsys, adir, "--goal", "g-1-1", "--skill", "decompose", "--dry-run")
    assert out["skills"] == ["decompose", "tree"] and out["reason"] == "dry run"
    assert run.calls == [] and out["logged"] is False
    run = _runner()
    assert scg.main(["--sid", "", "--goal", "g-1-1", "--skill", "decompose"],
                    run=run, agent_dir=adir) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["skills"] == ["decompose"] and "MIND_SID" in out["reason"] and run.calls == []


def test_failed_co_invoke_is_reported_and_exits_zero(tmp_path, capsys):
    adir = _agent_dir(tmp_path, diary=[_start("g-1-1", "2026-12-20T10:00:00")],
                      invocations=[_inv("tree", "2026-12-20T10:05:00")])
    out, _ = _main(capsys, adir, "--goal", "g-1-1", "--skill", "decompose",
                   run=_runner(rc=1, err="Error: daemon down"))
    assert out["logged"] is False and out["co_invoke_rc"] == 1
    assert out["reason"] == "co-invoke failed: Error: daemon down"

    def boom(cmd):
        raise OSError("no bash")
    out, _ = _main(capsys, adir, "--goal", "g-1-1", "--skill", "decompose", run=boom)
    assert out["logged"] is False and out["reason"] == "co-invoke failed: no bash"


def test_bad_lines_and_no_agent_dir(tmp_path, capsys):
    adir = _agent_dir(tmp_path, diary=[_start("g-1-1", "2026-12-20T10:00:00")])
    with open(adir / "skill-invocations.jsonl", "w", encoding="utf-8") as fh:
        fh.write("{not json " + SID + "\n")
        fh.write(json.dumps(_inv("tree", "not a time")) + "\n")
        fh.write(json.dumps(_inv("decompose", "2026-12-20T10:05:00")) + "\n")
    out, _ = _main(capsys, adir, "--goal", "g-1-1", "--skill", "")
    assert out["skills"] == ["decompose"]
    out = scg.build("g-1-1", "/tree", SID, None)
    assert out["skills"] == ["tree"] and "no agent dir" in out["reason"]


def test_wrapper_follows_the_repo_pattern():
    sh = CORE_SCRIPTS / "skill-coinvoke-goal.sh"
    text = sh.read_text(encoding="utf-8")
    assert text.startswith("#!/usr/bin/env bash\n")
    for line in ('set -euo pipefail', 'source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"',
                 'cd "$PROJECT_ROOT"', 'source "$CORE_ROOT/scripts/_platform.sh"',
                 'exec python3 "$CORE_ROOT/scripts/skill-coinvoke-goal.py" "$@"'):
        assert line in text.splitlines(), line
    assert os.access(sh, os.X_OK)


def test_phase_4_28_calls_the_script():
    skill = (PROJECT_ROOT / ".claude/skills/aspirations-execute/SKILL.md").read_text(encoding="utf-8")
    body = skill.split("## Phase 4.28: Skill Co-Invocation Logging", 1)[1].split("## Phase 4.5", 1)[0]
    assert 'skill-coinvoke-goal.sh --goal {goal.id} --skill "{goal.skill}"' in body
    assert "2+" in body and "invoked_skills" not in body


# ── the gate's refusal row ─────────────────────────────────────────────────

THROWAWAY = "_skill_coinvoke_refusal_throwaway_"
MSG = ("Skill /{} instructions already in context — follow them from earlier in this "
       "conversation. Do NOT re-invoke.\n")


@contextmanager
def _gate_agent(session_dir=True):
    adir = PROJECT_ROOT / "agents" / THROWAWAY
    (adir / "session").mkdir(parents=True, exist_ok=True)
    (adir / "local-paths.conf").write_text("WORLD_PATH=\nMETA_PATH=\n", encoding="utf-8", newline="")
    if session_dir:
        sess = adir / "sessions" / SID
        sess.mkdir(parents=True, exist_ok=True)
        (sess / "binding.yaml").write_text(
            f"agent: {THROWAWAY}\nmode: autonomous\nstarted_at: 2026-12-20T00:00:00\n"
            f"started_by: test\n", encoding="utf-8")
    legacy = PROJECT_ROOT / f".active-agent-{SID}"
    legacy.write_text(THROWAWAY, encoding="utf-8")
    try:
        env = dict(os.environ)
        env["MIND_AGENT"] = THROWAWAY
        env["STORAGE_BACKEND"] = "local"   # guard-955
        yield env, adir
    finally:
        shutil.rmtree(adir, ignore_errors=True)
        legacy.unlink(missing_ok=True)


def _fire(env, skill):
    payload = {"tool_name": "Skill", "tool_input": {"skill": skill}, "session_id": SID}
    return subprocess.run(bash_cmd(str(GATE_SH)), input=json.dumps(payload),
                          capture_output=True, text=True, timeout=180,
                          cwd=str(PROJECT_ROOT), env=env)


def _lines(p):
    return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines()] if p.is_file() else []


def _need(skill):
    if not (PROJECT_ROOT / ".claude" / "skills" / skill / "SKILL.md").is_file():
        pytest.skip(f"no {skill} skill to use as a control")


def test_refused_reload_appends_one_refusal_row():
    _need("decompose")
    with _gate_agent() as (env, adir):
        first = _fire(env, "decompose")
        second = _fire(env, "decompose")
        third = _fire(env, "decompose")
        rows = _lines(adir / "sessions" / SID / "skill-refusals.jsonl")
        reloads = _lines(adir / "skill-reloads.jsonl")
    assert first.returncode == 0
    for r in (second, third):
        assert r.returncode == 2 and r.stdout == "" and r.stderr == MSG.format("decompose")
    assert [(x["skill"], x["sid"], x["refused"]) for x in rows] == [("decompose", SID, True)] * 2
    assert scg._ts(rows[0]["ts"]) is not None
    assert reloads == []


def test_respond_and_worker_refusals_write_no_row():
    _need("respond")
    _need("decompose")
    with _gate_agent() as (env, adir):
        _fire(env, "respond")
        blocked = _fire(env, "respond")
        refusals = adir / "sessions" / SID / "skill-refusals.jsonl"
        assert blocked.returncode == 2 and not refusals.exists()
        (adir / "sessions" / SID / "working-memory.yaml").write_text("slots: {}\n", encoding="utf-8")
        _fire(env, "decompose")
        worker = _fire(env, "decompose")
        assert worker.returncode == 2 and worker.stderr == MSG.format("decompose")
        assert not refusals.exists()


def test_no_session_dir_or_failed_write_changes_nothing():
    _need("decompose")
    with _gate_agent(session_dir=False) as (env, adir):
        _fire(env, "decompose")
        r = _fire(env, "decompose")
        assert r.returncode == 2 and r.stderr == MSG.format("decompose")
        assert not (adir / "sessions").exists()
    with _gate_agent() as (env, adir):
        (adir / "sessions" / SID / "skill-refusals.jsonl").mkdir()   # the append must fail
        _fire(env, "decompose")
        r = _fire(env, "decompose")
        assert r.returncode == 2 and r.stdout == "" and r.stderr == MSG.format("decompose")
