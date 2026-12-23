"""Tests for curriculum-cadence.py / .sh (aspirations-precheck Phase 0.5e).

The render covers evaluate's four response shapes (g-115-3607); the wrapper
tests run the real .sh against stub curriculum-evaluate.sh / wm-set.sh in a
temp tree, to pin when the last_curriculum_eval slot is stamped.
"""
import importlib.util
import json
import os
import shutil
import subprocess
from pathlib import Path

from _bash_helpers import BASH  # guard-580: never a bare "bash" argv[0]

SCRIPTS = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "curriculum_cadence", SCRIPTS / "curriculum-cadence.py")
cc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cc)

FULL = {"configured": True, "current_stage": "cur-01", "stage_name": "First",
        "all_passed": False, "gates_total": 3, "gates_passed_count": 2,
        "next_stage": "cur-02",
        "gates": [{"passed": True}, {"passed": True}, {"passed": False}]}
TERMINAL = {"configured": True, "current_stage": "cur-03", "all_passed": True,
            "terminal_stage": True, "gates": []}


def test_full_shape_counts_from_gates():
    line = cc.render(FULL)
    assert line == ("▸ CURRICULUM: re-evaluated First — 2/3 gates pass "
                    "(not yet promotable); snapshot refreshed")


def test_counts_ignore_the_branch_local_scalars():
    d = dict(FULL, gates_total=99, gates_passed_count=98)
    assert "2/3 gates pass" in cc.render(d)


def test_all_pass_with_next_stage_routes():
    d = dict(FULL, all_passed=True, gates=[{"passed": True}])
    line = cc.render(d)
    assert cc.ROUTE in line and "promotion to cur-02" in line


def test_all_pass_without_next_stage_does_not_route():
    d = dict(FULL, all_passed=True, gates=[{"passed": True}], next_stage=None)
    line = cc.render(d)
    assert cc.ROUTE not in line and "no next stage" in line


def test_terminal_shape():
    line = cc.render(TERMINAL)
    assert "cur-03 is the TERMINAL stage" in line
    assert "None" not in line and cc.ROUTE not in line


def test_error_and_unconfigured_shapes():
    assert "NOT refreshed" in cc.render({"error": "Stage 'x' not found"})
    line = cc.render({"configured": False, "all_passed": False, "gates": []})
    assert "no curriculum configured" in line and cc.ROUTE not in line


def test_non_object_input_is_reported_not_raised(capsys):
    assert cc.main("[1, 2]") == 0
    out = capsys.readouterr()
    assert "unreadable" in out.out and "not a JSON object" in out.err
    assert cc.main("not json") == 0


def _tree(tmp_path, evaluate_body, wm_rc=0):
    scripts = tmp_path / "core" / "scripts"
    scripts.mkdir(parents=True)
    for name in ("curriculum-cadence.sh", "curriculum-cadence.py"):
        shutil.copy(SCRIPTS / name, scripts / name)
    (scripts / "_paths.sh").write_text(
        'PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"\n'
        'CORE_ROOT="$PROJECT_ROOT/core"\n')
    (scripts / "_platform.sh").write_text(":\n")
    (scripts / "curriculum-evaluate.sh").write_text(evaluate_body)
    (scripts / "wm-set.sh").write_text(
        f'cat > "$(dirname "$0")/stamp.$1"\nexit {wm_rc}\n')
    return scripts


def _run(scripts):
    env = dict(os.environ, TZ="UTC")
    return subprocess.run([BASH, (scripts / "curriculum-cadence.sh").as_posix()],
                          capture_output=True, text=True, env=env, timeout=30)


def test_wrapper_stamps_and_renders(tmp_path):
    scripts = _tree(tmp_path, f"echo '{json.dumps(TERMINAL)}'\n")
    r = _run(scripts)
    assert r.returncode == 0
    assert "TERMINAL stage" in r.stdout
    stamp = (scripts / "stamp.last_curriculum_eval").read_text()
    assert stamp.startswith('"20') and stamp.endswith('"')


def test_wrapper_does_not_stamp_a_failed_evaluate(tmp_path):
    scripts = _tree(tmp_path, "echo boom >&2\nexit 1\n")
    r = _run(scripts)
    assert r.returncode == 0
    assert "failed (rc=1)" in r.stdout and "NOT stamped" in r.stdout
    assert not (scripts / "stamp.last_curriculum_eval").exists()


def test_wrapper_reports_a_failed_stamp_and_still_renders(tmp_path):
    scripts = _tree(tmp_path, f"echo '{json.dumps(FULL)}'\n", wm_rc=1)
    r = _run(scripts)
    assert r.returncode == 0
    assert "stamping last_curriculum_eval failed" in r.stdout
    assert "2/3 gates pass" in r.stdout
