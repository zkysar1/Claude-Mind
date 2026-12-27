"""test_stop_bounded.py -- a served ending that compacted mid-stop completes ().

MEASURED (a DEV vessel, 2026-12-08): a budget ending ran the full graceful stop, three
automatic compactions fell inside it, each re-invocation restarted at its first phase, and
the run was cut at its window after 134 model calls. The fix: once a compaction falls
inside a host-served stop, D4 writes the handoff by script and loads no further skill.

Lanes:
  1. the verdict needs BOTH facts: a host address naming this agent, and a compaction
     newer than the start of this stop
  2. the ending itself, in the vessel's call shape: D4 as the skill writes it, then the
     REAL D7 lifted from the skill, leaves the sidecar's completion predicate TRUE, lets
     the turn end (stop-in-progress reads finished), with a handoff written and the
     queued working memory untouched
  3. a FULL verdict writes nothing, and a handoff this stop already wrote is kept
  4. static: the skill asks before GS-1 invokes any skill and before D4 consolidates
"""
from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
import yaml

TESTS = Path(__file__).resolve().parent
SCRIPTS = TESTS.parent
for p in (SCRIPTS, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import stop_bounded as sb  # noqa: E402
import stop_in_progress as sip  # noqa: E402
from _bash_helpers import BASH  # noqa: E402
from test_graceful_stop_d7_signoff import (  # noqa: E402
    SKILL, _run_d7, _signed_off, _stopping_agent, _vessel_env, workspace,
)

__all__ = ["workspace"]  # the shared copied-core sandbox fixture

QUEUED = {"slots": {"knowledge_debt": [{"node": "n-1"}]}, "encoding_queue": [{"id": "e-1"}]}


def _served(agent: str, form: str = "message") -> dict:
    if form == "message":
        return {sb.MESSAGE_ENV: f'"/stop {agent} --save"'}
    return {sb.AGENT_ENV: agent}


def _compacted(sess: Path, seconds_ago: float = 0.0) -> None:
    path = sess / sb.COMPACT_NAME
    path.write_text("compact_count: 2\n", encoding="utf-8")
    stamp = time.time() - seconds_ago
    os.utime(path, (stamp, stamp))


def _stop_began(sess: Path, seconds_ago: float) -> None:
    stamp = time.time() - seconds_ago
    (sess / "stop-target-mode").write_text("assistant\n", encoding="utf-8")
    os.utime(sess / "stop-target-mode", (stamp, stamp))


@pytest.mark.parametrize("form", ["message", "agent"])
def test_served_and_compacted_is_bounded(tmp_path, form):
    _stop_began(tmp_path, 60)
    _compacted(tmp_path, 5)
    got = sb.decide(agent="zz-a", env=_served("zz-a", form), session_dir=tmp_path)
    assert got["verdict"] == sb.BOUNDED, got


@pytest.mark.parametrize("env, compaction, why", [
    ({}, 5, "not served"),
    ({sb.MESSAGE_ENV: "/stop zz-other --save"}, 5, "served for another agent"),
    (_served("zz-a"), 600, "the compaction predates this stop"),
    (_served("zz-a"), None, "no compaction at all"),
])
def test_either_fact_missing_is_full(tmp_path, env, compaction, why):
    _stop_began(tmp_path, 60)
    if compaction is not None:
        _compacted(tmp_path, compaction)
    got = sb.decide(agent="zz-a", env=env, session_dir=tmp_path)
    assert got["verdict"] == sb.FULL, (why, got)


def test_no_stop_marker_is_full(tmp_path):
    _compacted(tmp_path)
    assert sb.decide(agent="zz-a", env=_served("zz-a"), session_dir=tmp_path)["verdict"] == sb.FULL


def _d4(root: Path, agent: str, extra: dict, command: str = "handoff") -> subprocess.CompletedProcess:
    env = {k: v for k, v in _vessel_env(agent).items() if k not in (sb.MESSAGE_ENV, sb.AGENT_ENV)}
    env.update(extra)
    line = f"MIND_AGENT={agent} bash core/scripts/stop-bounded.sh {command}"
    return subprocess.run([BASH, "-c", line], cwd=root, env=env,
                          capture_output=True, text=True, timeout=180)


def _pass_two(root: Path, agent: str, tmp: Path) -> Path:
    """The state D4 meets on the second pass of a served budget ending."""
    sess = _stopping_agent(root, agent, tmp, handoff=False)
    _stop_began(sess, 60)
    _compacted(sess, 5)
    (sess / "running-session-id").write_text("sid-zz\n", encoding="utf-8")
    (sess / "working-memory.yaml").write_text(yaml.safe_dump(QUEUED), encoding="utf-8")
    return sess


def test_a_compacted_budget_ending_completes(workspace, tmp_path):
    agent = "zz-bounded-end"
    sess = _pass_two(workspace, agent, tmp_path)
    queued = (sess / "working-memory.yaml").read_bytes()
    d4 = _d4(workspace, agent, _served(agent))
    assert d4.returncode == 0, d4.stdout + d4.stderr
    assert d4.stdout.startswith(sb.BOUNDED), d4.stdout
    handoff = yaml.safe_load((sess / "handoff.yaml").read_text(encoding="utf-8"))
    assert handoff["consolidation_meta"]["triage_tier"] == "deferred"
    assert handoff["first_action"]["goal_id"] is None
    assert sip.classify(sip.read_evidence(sess), "sid-zz")[0], "the turn is held mid-stop"
    d7 = _run_d7(workspace, agent, "assistant")
    assert d7.returncode == 0, d7.stdout + d7.stderr
    assert _signed_off(sess), d7.stdout
    assert not sip.classify(sip.read_evidence(sess), "sid-zz")[0], "the turn may now end"
    assert (sess / "handoff.yaml").is_file()
    assert (sess / "working-memory.yaml").read_bytes() == queued  # nothing consumed or reset


def test_full_verdict_writes_nothing(workspace, tmp_path):
    agent = "zz-bounded-full"
    sess = _pass_two(workspace, agent, tmp_path)
    got = _d4(workspace, agent, {})  # the same state in a session nobody serves
    assert got.returncode == 0, got.stdout + got.stderr
    assert got.stdout.startswith(sb.FULL), got.stdout
    assert not (sess / "handoff.yaml").exists()


def test_check_writes_nothing_and_a_written_handoff_is_kept(workspace, tmp_path):
    agent = "zz-bounded-kept"
    sess = _pass_two(workspace, agent, tmp_path)
    assert _d4(workspace, agent, _served(agent), "check").stdout.startswith(sb.BOUNDED)
    assert not (sess / "handoff.yaml").exists()
    (sess / "handoff.yaml").write_text("next_focus: the consolidation's own\n", encoding="utf-8")
    again = _d4(workspace, agent, _served(agent))
    assert again.returncode == 0, again.stdout + again.stderr
    assert (sess / "handoff.yaml").read_text(encoding="utf-8") == "next_focus: the consolidation's own\n"


def test_the_skill_asks_before_it_loads_anything():
    text = SKILL.read_text(encoding="utf-8")
    gs1 = text[text.index("## Phase GS-1"):text.index("## Phase GS-2")]
    assert gs1.index("stop-bounded.sh check") < gs1.index("Skill(aspirations-verify)")
    d4 = text[text.index("# D4: Consolidation"):text.index("# D4.1")]
    assert d4.index("stop-bounded.sh handoff") < d4.index("consolidation-precheck.sh")
