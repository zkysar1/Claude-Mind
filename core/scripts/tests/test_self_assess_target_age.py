"""self-assess-and-decide.sh --target self|program: the helper reads the target's age itself.

Both fresh-eyes skills used to hand the helper `self_last_updated_days`, a date the
model subtracted by hand, and a missing field read as 0 through the helper's
default: a confident "fresh" that silently turned the stale axis off. With
`--target` the helper reads the file's front-matter `last_updated`. When no age can
be read at all it says so (`target age UNREAD ... stale axis not evaluated`) and
reports `value: null`, never 0.

Every run injects its target through the `_paths` test seams (MIND_AGENT_DIR for
self.md, MIND_WORLD for program.md) and writes only under pytest's tmp_path.
"""
import json
import os
import re
import subprocess
from datetime import date, timedelta
from pathlib import Path

from _bash_helpers import BASH

import pytest

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "core" / "scripts" / "self-assess-and-decide.sh"
QUIET = {"signal_actionable_score": 0.1, "portfolio_drift_score": 0.1, "self_evolution_signals_count": 0}
STRONG = {**QUIET, "signal_actionable_score": 0.8}


def _ago(days: int) -> str:
    return (date.today() - timedelta(days=days)).isoformat()


def _fixture(tmp_path: Path, self_md: str | None = None, program_md: str | None = None) -> tuple[Path, Path]:
    agent, world = tmp_path / "agent", tmp_path / "world"
    agent.mkdir()
    world.mkdir()
    if self_md is not None:
        (agent / "self.md").write_text(self_md, encoding="utf-8")
    if program_md is not None:
        (world / "program.md").write_text(program_md, encoding="utf-8")
    return agent, world


def _run(signals: dict, agent: Path, world: Path, *args: str) -> subprocess.CompletedProcess:
    env = {**os.environ, "STORAGE_BACKEND": "local",
           "MIND_AGENT_DIR": agent.as_posix(), "MIND_WORLD": world.as_posix()}
    return subprocess.run([BASH, SCRIPT.as_posix(), "--review-type", "fresh-eyes-review", *args],
                          input=json.dumps(signals), capture_output=True, text=True, env=env, timeout=120)


def _decide(signals: dict, agent: Path, world: Path, *args: str) -> dict:
    proc = _run(signals, agent, world, *args)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def test_target_self_reads_the_age_from_self_md(tmp_path):
    agent, world = _fixture(tmp_path, self_md=f'---\nname: alpha\nlast_updated: "{_ago(75)}"\n---\nbody\n')
    d = _decide(STRONG, agent, world, "--target", "self")
    age = d["inputs"]["self_last_updated_days"]
    assert age["value"] == 75 and age["source"] == "file" and age["last_updated"] == _ago(75)
    assert d["decision"] == "act_now" and "target stale 75d" in d["rationale"]


@pytest.mark.parametrize("days,decision", [(60, "act_now"), (59, "act_later")])
def test_the_stale_axis_opens_on_day_60_not_before(tmp_path, days, decision):
    agent, world = _fixture(tmp_path, self_md=f"---\nlast_updated: {_ago(days)}\n---\n")
    d = _decide(STRONG, agent, world, "--target", "self")
    assert d["decision"] == decision and d["inputs"]["self_last_updated_days"]["value"] == days


def test_a_target_file_that_is_not_utf8_is_unread_not_a_traceback(tmp_path):
    agent, world = _fixture(tmp_path, self_md=f"---\nlast_updated: {_ago(75)}\n---\nbody\n")
    (agent / "self.md").write_bytes(f"---\nlast_updated: {_ago(75)}\n---\n".encode() + b"caf\xe9\n")
    d = _decide(QUIET, agent, world, "--target", "self")
    age = d["inputs"]["self_last_updated_days"]
    assert age["value"] is None and "UnicodeDecodeError" in age["why"]


def test_target_program_reads_program_md_and_takes_a_datetime(tmp_path):
    agent, world = _fixture(tmp_path, program_md=f"---\nlast_updated: {_ago(10)}T08:00:00\n---\n# Program\n")
    d = _decide(QUIET, agent, world, "--target", "program")
    assert d["inputs"]["self_last_updated_days"]["value"] == 10
    assert d["decision"] == "no_change" and "stale=10d" in d["rationale"]


def test_a_disagreeing_envelope_is_reported_and_the_file_wins(tmp_path):
    agent, world = _fixture(tmp_path, self_md=f"---\nlast_updated: {_ago(75)}\n---\n")
    d = _decide({**STRONG, "self_last_updated_days": 5}, agent, world, "--target", "self")
    age = d["inputs"]["self_last_updated_days"]
    assert age["value"] == 75 and age["envelope_value"] == 5
    assert "envelope said 5d, self file says 75d (file used)" in d["rationale"]
    assert d["decision"] == "act_now"


def test_an_unreadable_target_with_no_envelope_value_is_unread_never_zero(tmp_path):
    """The behaviour fix: before, this read as 0 days and printed `stale=0d`."""
    agent, world = _fixture(tmp_path)
    d = _decide(QUIET, agent, world, "--target", "self")
    age = d["inputs"]["self_last_updated_days"]
    assert age["value"] is None and age["source"] == "unread"
    assert "FileNotFoundError" in age["why"]
    assert "target age UNREAD" in d["rationale"] and "stale axis not evaluated" in d["rationale"]
    assert "stale=UNREAD" in d["rationale"] and "stale=0d" not in d["rationale"]
    assert d["decision"] == "no_change"


def test_unread_is_said_on_every_branch(tmp_path):
    agent, world = _fixture(tmp_path)
    for signals, decision in ((STRONG, "act_later"), ({**STRONG, "explicit_user_directive": True}, "act_now")):
        d = _decide(signals, agent, world, "--target", "program")
        assert d["decision"] == decision
        assert "target age UNREAD" in d["rationale"], d["rationale"]


def test_an_unreadable_target_falls_back_to_the_envelope_and_says_so(tmp_path):
    agent, world = _fixture(tmp_path, self_md="---\nname: alpha\n---\nno date here\n")
    d = _decide({**STRONG, "self_last_updated_days": 70}, agent, world, "--target", "self")
    age = d["inputs"]["self_last_updated_days"]
    assert age["value"] == 70 and age["source"] == "envelope"
    assert "no front-matter last_updated" in age["file_unread"]
    assert d["decision"] == "act_now" and "target age from the envelope" in d["rationale"]


def test_last_update_trigger_is_not_last_updated(tmp_path):
    agent, world = _fixture(tmp_path, self_md="---\nlast_update_trigger: 2026-01-01 edit\n---\n")
    d = _decide(QUIET, agent, world, "--target", "self")
    assert d["inputs"]["self_last_updated_days"]["source"] == "unread"


def test_without_target_a_missing_or_non_number_age_is_unread(tmp_path):
    agent, world = _fixture(tmp_path)
    for signals in (QUIET, {**QUIET, "self_last_updated_days": None}):
        d = _decide(signals, agent, world)
        age = d["inputs"]["self_last_updated_days"]
        assert age["value"] is None and "no --target" in age["why"]
        assert "stale=UNREAD" in d["rationale"]


def test_without_target_the_envelope_value_is_used_as_before(tmp_path):
    agent, world = _fixture(tmp_path, self_md=f"---\nlast_updated: {_ago(90)}\n---\n")
    d = _decide({**QUIET, "self_last_updated_days": 5}, agent, world)
    assert d["inputs"]["self_last_updated_days"] == {"value": 5, "source": "envelope"}
    assert d["rationale"].endswith("stale=5d)")


def test_a_bad_target_value_is_an_input_error(tmp_path):
    agent, world = _fixture(tmp_path)
    for args in (("--target", "world"), ("--target",)):
        proc = _run(QUIET, agent, world, *args)
        assert proc.returncode == 2 and "--target must be self or program" in proc.stderr


def _phase_5_5(skill: str) -> str:
    text = (ROOT / ".claude" / "skills" / skill / "SKILL.md").read_text(encoding="utf-8")
    return re.search(r"SIGNALS_JSON='\{.*?capture decision", text, re.S).group(0)


def test_both_skills_pass_target_and_drop_the_hand_fields():
    for skill, target in (("fresh-eyes-review", "self"), ("fresh-eyes-program", "program")):
        block = _phase_5_5(skill)
        assert f"bash core/scripts/self-assess-and-decide.sh --review-type {skill} --target {target}" in block
        assert '"completion_health"' not in block and '"self_last_updated_days"' not in block
        assert "consolidation-health.sh" not in block
