"""test_goal_duplication_question_skip.py — an owner question is never "already implemented" ().

pending-questions-add.sh files a question as a goal whose description names that script and the
fields it sets (outcome_note, defer_reason, human_blocked). The script contains all of them, so the
duplication gate's target_state check read every question as already implemented and refused it:
measured live on 2026-10-24, a plain question scored 3/3 identifiers (hit_ratio=1.0), and the
migration of 17 existing questions was refused the same way. The sandbox the writer's own tests use
has no such file to find, which is why nothing caught it before. The work a question goal carries is
the owner's answer, which no file can already contain, so target_state skips goals whose
origin_signal is pending_question:<id>.

The body under test is the one the REAL writer composes, not a hand-built twin of it.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
REPO = CORE_SCRIPTS.parent.parent
for _p in (SCRIPT_DIR, CORE_SCRIPTS):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import gates.goal_duplication as gd  # noqa: E402
from test_pending_questions_add import Sandbox  # noqa: E402


@pytest.fixture(autouse=True)
def _no_telemetry(monkeypatch):
    monkeypatch.setattr(gd, "_gate_log", lambda *a, **k: None)


@pytest.fixture
def body(tmp_path):
    root = tmp_path / "sb"
    root.mkdir()
    sb = Sandbox(root)
    r = sb.run("--id", "pq-x", "--question", "Should the nightly sync run at 03:00 or 04:00?",
               "--default-action", "keep 03:00", "--aspiration", "asp-374")
    assert r.returncode == 0, r.stderr
    return sb.body()


def test_a_question_the_real_writer_files_is_not_read_as_already_implemented(body):
    got = gd._check_target_state(body, "echo", REPO)
    assert got["passed"] is True
    assert got["reason"].startswith("skipped (owner question goal")


def test_the_same_text_under_another_origin_is_still_checked(body):
    # Anti-vacuity: without the question origin this body IS refused, so the skip above is
    # what lets the question through and not a fixture that never reached the check.
    got = gd._check_target_state(dict(body, origin_signal="user_directive"), "echo", REPO)
    assert got["passed"] is False and "identifiers" in got["reason"]


def test_the_skip_is_keyed_on_the_question_origin_prefix():
    from _pending_question_goal import ORIGIN_PREFIX

    assert gd._QUESTION_ORIGIN == ORIGIN_PREFIX
