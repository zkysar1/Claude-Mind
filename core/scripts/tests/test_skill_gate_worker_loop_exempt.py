"""The skill-dedup gate must not block `worker-loop` re-entry — .

WHAT BROKE: `context-reads-skill-gate.sh` exempts loop-orchestrator skills from
its exit-2 block, but the list was written when `aspirations` was the only loop
(`aspirations|aspirations-*`). The Mind/Body split then added a SECOND loop
orchestrator — `worker-loop`, whose Phase 5 re-enters via `Skill(worker-loop)`
every work unit, exactly as the reducer re-enters via `Skill(aspirations)`. It
was never added to the list, so every worker re-entry was blocked.

WHY IT STAYED INVISIBLE: g-304-20's blocked `Skill(aspirations)` KILLED the
loop, which is loud. A blocked `Skill(worker-loop)` does not — the model keeps
following the copy of the skill already in its context, so the worker iterates
along looking perfectly healthy while the SKILL.md on disk is never re-read
again. Every edit to worker-loop/SKILL.md was therefore unreachable by every
RUNNING worker; only a restart could deliver one.

MEASURED CONSEQUENCE (cc-07, 2026-08-06): a Phase -0.3 `iteration-push --no-push`
step committed at 03:09 had not fired once by 04:14, across four re-entries
visible in the execution diary (03:54, 04:04, 04:10, 04:14). That worker sat 22
commits behind with no path to self-heal.

THE RISK THIS FILE GUARDS: the fix WIDENS an exemption, and a widened exemption
can swallow the gate. `test_non_orchestrator_skill_is_still_blocked` is the
load-bearing negative — dedup must still work for ordinary skills, or the gate
has been deleted rather than corrected. It is a separate test on purpose, so a
future change cannot satisfy the worker case by exempting everything.

Verification shape mandated by guard-802: invoke the REAL hook twice with real
hook-stdin JSON and assert the second call does not return exit 2.

Hook contract: exit 0 = allow, exit 2 = block.

Daemon-safe (no subprocess daemon, no mind_api/state — pure gate decision).

Run:
  STORAGE_BACKEND=local python -m pytest \
    core/scripts/tests/test_skill_gate_worker_loop_exempt.py -q
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path

import pytest

CORE_SCRIPTS = Path(__file__).resolve().parent.parent      # core/scripts/
PROJECT_ROOT = CORE_SCRIPTS.parent.parent                  # repo root
GATE_SH = CORE_SCRIPTS / "context-reads-skill-gate.sh"

sys.path.insert(0, str(CORE_SCRIPTS))
from _runtime_bash import bash_cmd  # noqa: E402  guard-580: never bare "bash"

THROWAWAY = "_skill_gate_worker_exempt_throwaway_"
SID = "cccc3333-cccc-4ccc-8ccc-cccccccccccc"


@contextmanager
def _agent():
    """Throwaway agent under the real PROJECT_ROOT/agents/, always torn down.

    Mirrors test_context_reads_body_routing.py's pattern: the gate sources
    _paths.sh and derives PROJECT_ROOT from its own location, so a relocated
    tree would not exercise the production resolution path.
    """
    adir = PROJECT_ROOT / "agents" / THROWAWAY
    (adir / "session").mkdir(parents=True, exist_ok=True)
    # newline="" disables CRLF translation (guard-1688) — _paths.sh sources this.
    (adir / "local-paths.conf").write_text(
        "WORLD_PATH=\nMETA_PATH=\n", encoding="utf-8", newline=""
    )
    # Phase 2.6 binding so the gate's session-id -> agent resolver finds us
    # whether or not MIND_AGENT is already set in the environment.
    sess = adir / "sessions" / SID
    sess.mkdir(parents=True, exist_ok=True)
    (sess / "binding.yaml").write_text(
        f"agent: {THROWAWAY}\nmode: autonomous\n"
        f"started_at: 2026-08-06T00:00:00\nstarted_by: test\n",
        encoding="utf-8",
    )
    legacy = PROJECT_ROOT / f".active-agent-{SID}"
    legacy.write_text(THROWAWAY, encoding="utf-8")
    try:
        env = dict(os.environ)
        env["MIND_AGENT"] = THROWAWAY
        env["STORAGE_BACKEND"] = "local"   # guard-955
        yield env
    finally:
        shutil.rmtree(adir, ignore_errors=True)
        legacy.unlink(missing_ok=True)


def _invoke(env, skill, args=None):
    """Fire the hook exactly as Claude Code does: JSON on stdin."""
    tool_input = {"skill": skill}
    if args is not None:
        tool_input["args"] = args
    payload = {"tool_name": "Skill",
               "tool_input": tool_input,
               "session_id": SID}
    return subprocess.run(
        bash_cmd(str(GATE_SH)),
        input=json.dumps(payload), capture_output=True, text=True,
        timeout=180, cwd=str(PROJECT_ROOT), env=env,
    )


def _skill_exists(name):
    return (PROJECT_ROOT / ".claude" / "skills" / name / "SKILL.md").is_file()


def test_worker_loop_survives_re_entry():
    """THE DEFECT: `Skill(worker-loop)` is the Body's per-unit loop re-entry."""
    assert _skill_exists("worker-loop"), "worker-loop skill missing from repo"
    with _agent() as env:
        first = _invoke(env, "worker-loop")
        second = _invoke(env, "worker-loop")
    assert first.returncode != 2, f"first invocation blocked: {first.stderr[:300]}"
    assert second.returncode != 2, (
        "the gate BLOCKED a worker-loop re-entry. A worker re-enters via "
        "Skill(worker-loop) every work unit; blocking it means the running "
        "worker never re-reads worker-loop/SKILL.md, so framework edits to the "
        f"worker loop cannot reach it. stderr={second.stderr[:300]}"
    )


def test_non_orchestrator_skill_is_still_blocked():
    """LOAD-BEARING NEGATIVE: widening the exemption must not delete the gate.

    An ordinary skill must still be deduped on re-invocation, or the fix has
    turned a targeted exemption into a blanket allow.
    """
    if not _skill_exists("respond"):
        pytest.skip("no non-orchestrator skill available to use as control")
    with _agent() as env:
        first = _invoke(env, "respond")
        second = _invoke(env, "respond")
    assert first.returncode == 0, f"first invocation not allowed: {first.stderr[:300]}"
    assert second.returncode == 2, (
        "an ordinary skill was NOT deduped on re-invocation — the exemption "
        "has widened into a hole and the gate no longer dedups anything. "
        f"rc={second.returncode} stderr={second.stderr[:300]}"
    )


def test_aspirations_exemption_unregressed():
    """The original  exemption must survive the edit."""
    assert _skill_exists("aspirations"), "aspirations skill missing from repo"
    with _agent() as env:
        first = _invoke(env, "aspirations")
        second = _invoke(env, "aspirations")
    assert first.returncode != 2
    assert second.returncode != 2, (
        "the reducer's own loop re-entry regressed — this is the g-304-20 "
        f"loop-death shape. stderr={second.stderr[:300]}"
    )


def _rows(env, ledger):
    """Rows of a ledger in the throwaway agent's dir ([] if absent)."""
    p = PROJECT_ROOT / "agents" / THROWAWAY / ledger
    if not p.is_file():
        return []
    return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()]


def test_loop_skill_reload_is_counted_in_its_own_ledger():
    """A re-admitted loop skill writes one row to skill-reloads.jsonl.

    The first load still goes to skill-invocations.jsonl only, so that ledger's
    readers (one row = one first load) report exactly what they did before.
    """
    with _agent() as env:
        _invoke(env, "aspirations")
        _invoke(env, "aspirations")
        _invoke(env, "aspirations")
        first = _rows(env, "skill-invocations.jsonl")
        reloads = _rows(env, "skill-reloads.jsonl")
    assert [r["skill"] for r in first] == ["aspirations"], first
    assert [r["skill"] for r in reloads] == ["aspirations", "aspirations"], reloads
    assert all(r["sid"] == SID and r["agent"] == THROWAWAY for r in reloads), reloads
    assert set(reloads[0]) == set(first[0]), "a re-load row must carry the first-load row's fields"


def test_a_blocked_reload_writes_no_row():
    """An ordinary skill's refused re-invocation is not a load: nothing written."""
    if not _skill_exists("respond"):
        pytest.skip("no non-orchestrator skill available to use as control")
    with _agent() as env:
        _invoke(env, "respond")
        _invoke(env, "respond")
        assert _rows(env, "skill-reloads.jsonl") == []
        assert [r["skill"] for r in _rows(env, "skill-invocations.jsonl")] == ["respond"]


def test_a_worker_body_writes_no_reload_row():
    """The worker rail covers the re-load ledger too ().

    A per-session body working memory marks a worker Body, which shares the
    agent dir with a reducer on another machine and must not append to it.
    """
    with _agent() as env:
        wm = PROJECT_ROOT / "agents" / THROWAWAY / "sessions" / SID / "working-memory.yaml"
        wm.write_text("slots: {}\n", encoding="utf-8")
        _invoke(env, "aspirations")
        _invoke(env, "aspirations")
        assert _rows(env, "skill-reloads.jsonl") == []
        assert _rows(env, "skill-invocations.jsonl") == []


def test_the_first_word_of_args_is_logged_as_arg0():
    """A load's mode word goes in the row, so a skill's loads can be split by mode.

    Only the first word: the rest of args can be free text the model wrote.
    """
    with _agent() as env:
        _invoke(env, "aspirations", "loop --from-test some free text")
        _invoke(env, "aspirations", "loop")
        first = _rows(env, "skill-invocations.jsonl")
        reloads = _rows(env, "skill-reloads.jsonl")
    assert [r.get("arg0") for r in first] == ["loop"], first
    assert [r.get("arg0") for r in reloads] == ["loop"], reloads
    assert "free" not in json.dumps(first), first


def test_arg0_is_capped_and_cannot_split_the_hook_fields():
    """A pipe in args must not shift the skill name; a long word is capped."""
    with _agent() as env:
        _invoke(env, "aspirations", "a|b" + "x" * 80 + " rest")
        rows = _rows(env, "skill-invocations.jsonl")
    assert [r["skill"] for r in rows] == ["aspirations"], rows
    assert rows[0]["arg0"] == ("ab" + "x" * 80)[:40], rows


def test_no_args_writes_no_arg0_field():
    """A load with no args keeps the row shape it had before."""
    with _agent() as env:
        _invoke(env, "aspirations")
        _invoke(env, "aspirations", "")
        first = _rows(env, "skill-invocations.jsonl")
        reloads = _rows(env, "skill-reloads.jsonl")
    assert "arg0" not in first[0] and "arg0" not in reloads[0], (first, reloads)
