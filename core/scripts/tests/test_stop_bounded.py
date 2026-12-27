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
  5. g-374-18187: the handoff says what is so, read at that moment
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

import pytest
import yaml

TESTS = Path(__file__).resolve().parent
SCRIPTS = TESTS.parent
for p in (SCRIPTS, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import compaction_primer  # noqa: E402
import stop_bounded as sb  # noqa: E402
import stop_handoff_check as shc  # noqa: E402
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


def _compacted(sess: Path, seconds_ago: float = 0.0, body: str = "") -> None:
    """The row the PreCompact hook leaves, by its own writer; `body` names a worker Body's session."""
    compaction_primer.record_compaction(sess, sess.parent / "sessions" / body / "iteration-checkpoint.json"
                                        if body else sess / "iteration-checkpoint.json",
                                        now=datetime.now() - timedelta(seconds=seconds_ago))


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


def test_a_compaction_in_the_stops_own_second_counts(tmp_path):
    began = int(time.time()) - 60 + 0.9  # the row keeps whole seconds, so it reads 0.9 s too early
    (tmp_path / "stop-target-mode").write_text("assistant\n", encoding="utf-8")
    os.utime(tmp_path / "stop-target-mode", (began, began))
    compaction_primer.record_compaction(tmp_path, tmp_path / "iteration-checkpoint.json",
                                        now=datetime.fromtimestamp(began + 0.05))
    assert sb.decide(agent="zz-a", env=_served("zz-a"), session_dir=tmp_path)["verdict"] == sb.BOUNDED


def test_a_worker_bodys_compaction_is_not_this_stops(tmp_path):
    session = tmp_path / "session"
    session.mkdir()
    _stop_began(session, 60)
    _compacted(session, 5, body="sid-body")
    assert sb.decide(agent="zz-a", env=_served("zz-a"), session_dir=session)["verdict"] == sb.FULL


def test_an_unreadable_record_is_full(tmp_path):
    _stop_began(tmp_path, 60)
    (tmp_path / compaction_primer.PLACEMENT_NAME).write_bytes(b"\xff\xfe\n")
    assert sb.decide(agent="zz-a", env=_served("zz-a"), session_dir=tmp_path)["verdict"] == sb.FULL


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


def test_the_minds_words_go_into_the_bounded_handoff(workspace, tmp_path):
    """D4.1 follows a BOUNDED answer too: what this script wrote stays, next_focus becomes the Mind's."""
    agent = "zz-bounded-words"
    sess = _pass_two(workspace, agent, tmp_path)
    assert _d4(workspace, agent, _served(agent)).returncode == 0
    before = yaml.safe_load((sess / "handoff.yaml").read_text(encoding="utf-8"))
    line = shc.next_command("D4.1", agent).replace(shc.NEXT_BLANK, "Next: the well needs a rope.")
    d41 = subprocess.run([BASH, "-c", line], cwd=workspace, env=_vessel_env(agent),
                         capture_output=True, text=True, timeout=180)
    assert d41.returncode == 0 and d41.stdout.startswith("Handoff saved"), d41.stdout + d41.stderr
    after = yaml.safe_load((sess / "handoff.yaml").read_text(encoding="utf-8"))
    assert after.pop("next_focus") == "Next: the well needs a rope."
    assert before.pop("next_focus").startswith("Resume the loop. The host ended this run")
    before.pop("timestamp"), after.pop("timestamp")
    assert after == before and after["session_summary"]["key_outcomes"]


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


# --- the handoff says what is so () ---

def _run_so_far(tmp_path, *, closed: bool, queue=(), debts=(), started=40):
    """A run that began "started" minutes ago, worked two goals and is stopping since 2 minutes.
    The day file also holds an earlier run of the same agent."""
    now = datetime.now()
    session = tmp_path / "agents" / "zz-a" / "session"
    session.mkdir(parents=True)
    _stop_began(session, 120)
    rows = {}

    def row(minutes_ago, text):
        at = now - timedelta(minutes=minutes_ago)
        rows.setdefault(at.date(), []).append(text.format(day=at.strftime("%Y-%m-%d"), clock=at.strftime("%H:%M")))

    row(started + 30, "## {clock} — Goal: An earlier run read the moon (g-9-01)\nOutcome: routine\n")
    row(started + 25, "## Consolidation — {day} {clock}\nTriage: lean\n")
    row(20, "## {clock} — Goal: Found out why bays (and straits) lift the tide (g-1-01)\nOutcome: routine\n")
    row(10, "## {clock} — Goal: Reviewed the predictions (g-1-02)\nOutcome: routine\n")
    if closed:
        row(1, "## Consolidation — {day} {clock}\nTriage: lean — fast path\n\n"
               "## Working Memory Archive — {day} {clock}\n- goals_completed_this_session: 2 items\n")
    for day, texts in rows.items():
        path = session.parent / "journal" / day.strftime("%Y/%m/%Y-%m-%d.md")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(texts), encoding="utf-8")
    wm = {"session_start": (now - timedelta(minutes=started)).strftime("%Y-%m-%dT%H:%M:%S"),
          "encoding_queue": list(queue), "slots": {"knowledge_debt": list(debts)}}
    if not closed:
        wm["slots"]["loop_state"] = {"goals_completed": 2}
    (session / "working-memory.yaml").write_text(yaml.safe_dump(wm), encoding="utf-8")
    return session


def test_a_stop_that_had_closed_says_so_and_names_the_run(tmp_path):
    got = sb.payload(_run_so_far(tmp_path, closed=True))
    text = json.dumps(got)
    assert "deferred" not in text and "Still queued" not in text, text
    first, *rest = got["session_summary"]["key_outcomes"]
    assert "was done before that" in first and "Nothing is queued" in first
    assert [r[6:] for r in rest[:2]] == ["g-1-01: Found out why bays (and straits) lift the tide",
                                         "g-1-02: Reviewed the predictions"]
    assert "g-9-01" not in text, "an earlier run's goal is named as this run's"
    assert got["session_summary"]["goals_completed"] == 2, "the count went with the reset"
    assert got["consolidation_meta"]["triage_tier"] == "skipped"


def test_a_stop_that_had_not_closed_names_what_is_left(tmp_path):
    got = sb.payload(_run_so_far(tmp_path, closed=False, queue=[{"id": "e-1"}], debts=[{"node": "n-1"}, {"node": "n-2"}]))
    assert "was not done. Still queued in working memory: 1 item(s) to encode, 2 knowledge debt(s)." in got["next_focus"]
    assert got["consolidation_meta"]["triage_tier"] == "deferred"
    assert got["session_summary"]["goals_completed"] == 2


def test_nothing_queued_is_not_marked_deferred(tmp_path):
    session = _run_so_far(tmp_path, closed=False)
    got = sb.payload(session)
    assert "was not done. Nothing is queued" in got["next_focus"]
    assert got["consolidation_meta"]["triage_tier"] == "skipped"


def test_an_unreadable_working_memory_is_said_to_be_one(tmp_path):
    session = _run_so_far(tmp_path, closed=False)
    (session / "working-memory.yaml").write_text("{", encoding="utf-8")
    got = sb.payload(session)
    assert "could not be read" in got["next_focus"] and "Nothing is queued" not in got["next_focus"]
    assert "g-1-01" not in json.dumps(got), "without its start, no work may be claimed for this run"


def test_a_claim_given_back_is_the_next_step(tmp_path):
    got = sb.payload(_run_so_far(tmp_path, closed=False), ["g-1-03"])
    assert got["first_action"]["goal_id"] == "g-1-03" and "Go on with g-1-03" in got["next_focus"]


def test_the_findings_of_this_run_are_named(tmp_path, monkeypatch):
    import body_manners
    folder = tmp_path / "findings"
    folder.mkdir()
    for name, minutes in (("old.txt", 90), ("tides.txt", 5), ("README.md", 5)):
        (folder / name).write_text("x", encoding="utf-8")
        os.utime(folder / name, (time.time() - minutes * 60,) * 2)
    monkeypatch.setattr(body_manners, "findings_folder", lambda root: folder)
    got = sb.payload(_run_so_far(tmp_path, closed=True))
    assert "Findings saved in this run: tides.txt." in got["session_summary"]["key_outcomes"]

