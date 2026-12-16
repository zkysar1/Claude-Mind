""": three defects in the worker code-landing gate wiring.

1. iteration-close passed no --test-cmd, so the gate landed commits untested and said nothing:
   the gate now reports tests_skipped and the close prints a WARN.
2. The refusal reason was appended with no marker (goal-field-append exits 2 on that shape)
   and its failure was swallowed: the call now carries a marker.
3. The goal id matched by substring: g-306-705 selected a commit naming g-306-7050.
"""
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_worker_code_landing_g306_705 as base  # noqa: E402
import test_worker_code_landing_selection_g353_02 as sel  # noqa: E402

GATE = sel.gate


def test_substring_goal_id_is_not_selected(tmp_path):
    r = tmp_path / "repo"
    r.mkdir()
    sel.git(r, "init", "-q", ".")
    sel.git(r, "symbolic-ref", "HEAD", "refs/heads/main")
    sel.commit_file(r, "core/base.py", "base\n", "base")
    sel.git(r, "branch", "target")
    sel.git(r, "checkout", "-q", "-b", "work")
    longer = sel.commit_file(r, "core/a.py", "a\n", "fix thing for g-306-7050")
    exact = sel.commit_file(r, "core/b.py", "b\n", "fix thing for g-306-705")
    shas, why = GATE._select_unit_commits(str(r), "target", "g-306-705", [], sel._CLAIM)
    assert exact in shas, why
    assert longer not in shas, why


def test_gate_reports_tests_skipped_when_no_test_cmd(tmp_path):
    src = (SCRIPTS / "worker-code-landing-gate.py").read_text(encoding="utf-8")
    assert 'result["tests_skipped"] = not (args.test_cmd or args.discriminating_test)' in src


def test_close_warns_when_gate_landed_with_tests_skipped(tmp_path):
    p = base._run_gate_harness(tmp_path, gate_rc=0,
                               gate_output=json.dumps({"verdict": "LANDED", "tests_skipped": True}))
    assert "HARNESS_RC=0" in p.stdout, p.stdout + p.stderr
    assert "NO test re-run" in p.stderr, p.stderr


def test_close_is_quiet_when_tests_ran(tmp_path):
    p = base._run_gate_harness(tmp_path, gate_rc=0,
                               gate_output=json.dumps({"verdict": "LANDED", "tests_skipped": False}))
    assert "NO test re-run" not in p.stderr, p.stderr


def test_refusal_append_carries_a_marker(tmp_path):
    p = base._run_gate_harness(tmp_path, gate_rc=1,
                               gate_output='{"verdict": "CONFLICT", "reason": "cherry-pick conflict"}')
    assert "HARNESS_RC=1" in p.stdout, p.stdout + p.stderr
    line = next(ln for ln in (tmp_path / "gate-calls-append.log").read_text().splitlines()
                if ln.startswith("GOAL_FIELD_APPEND: "))
    argv = line[len("GOAL_FIELD_APPEND: "):].split()
    i = argv.index("outcome_note")
    assert argv[i + 1].startswith("wclg-refused-"), argv
    assert argv[i + 2] == "--value-stdin", argv
