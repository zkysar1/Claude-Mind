#!/usr/bin/env python3
"""test_productivity_gate_degraded.py — .

A slow or failing artifact counter must not turn productivity-stop-gate.sh into
a traceback. The gate says DEGRADED, does not stop on the score, writes the
snapshot with a null encoding term and ledgers one fail_open row. Each case runs
the real gate script in a sandbox copy of core/ with a stub counter, tmp world
and meta dirs and the local storage backend, so nothing live is read or written.
"""
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from _bash_helpers import BASH

SCRIPTS = Path(__file__).resolve().parent.parent
CORE = SCRIPTS.parent

SLOW = "import time\ntime.sleep(40)\n"
FAILING = "import sys\nsys.exit(1)\n"
GARBAGE = "print('not json')\n"
ZERO = "import json\nprint(json.dumps({'total': 0}))\n"
WORKING = "import json\nprint(json.dumps({'tree_writes': 5, 'total': 5}))\n"


@pytest.fixture(scope="module")
def repo(tmp_path_factory):
    """A copy of core/'s top-level scripts and config, so a stub counter and an
    edited config never touch the real tree."""
    root = tmp_path_factory.mktemp("gate-repo")
    scripts = root / "core" / "scripts"
    scripts.mkdir(parents=True)
    for f in SCRIPTS.iterdir():
        if f.is_file():
            shutil.copy2(f, scripts / f.name)
    shutil.copytree(CORE / "config", root / "core" / "config")
    return root


def _run_gate(repo, tmp_path, agent, counter, *, timeout_s, productive, routine):
    cfg = (CORE / "config" / "aspirations.yaml").read_text(encoding="utf-8")
    cfg, n = re.subn(r"counter_timeout_seconds: *\d+",
                     f"counter_timeout_seconds: {timeout_s}", cfg, count=1)
    assert n == 1, "aspirations.yaml no longer sets counter_timeout_seconds"
    (repo / "core" / "config" / "aspirations.yaml").write_text(cfg, encoding="utf-8")
    (repo / "core" / "scripts" / "session_artifacts_count.py").write_text(counter, encoding="utf-8")

    session = repo / "agents" / agent / "session"
    session.mkdir(parents=True)
    wm = session / "working-memory.yaml"
    wm.write_text(yaml.safe_dump({"slots": {"loop_state": {
        "goals_completed": 20, "productive_goals": productive,
        "goals_completed_this_session": 20, "routine_streaks": {},
        "signals": {"routine_count_total": routine, "productivity_cooldown_streak": 0},
    }}}), encoding="utf-8")
    before = wm.read_bytes()

    world, meta = tmp_path / "world", tmp_path / "meta"
    world.mkdir()
    meta.mkdir()
    (session.parent / "local-paths.conf").write_text(
        f"WORLD_PATH={world}\nMETA_PATH={meta}\n", encoding="utf-8")
    # BODY_ matters: wm.py writes to $BODY_WM_PATH when it is set, so an inherited
    # one would send the gate's writes into a real working memory.
    drop = ("MIND_", "BODY_", "WORLD_", "META_", "STORAGE_", "ENVIRONMENT_ID")
    env = {k: v for k, v in os.environ.items() if not k.startswith(drop)}
    env.update(MIND_AGENT=agent, MIND_WORLD=str(world), MIND_META=str(meta),
               STORAGE_BACKEND="local", GATE_LOG_ALLOW_PYTEST="1")
    proc = subprocess.run(
        [BASH, str(repo / "core" / "scripts" / "productivity-stop-gate.sh")],
        cwd=str(repo), env=env, capture_output=True, text=True, timeout=300,
    )

    def rows(base, pattern):
        return [json.loads(line) for p in sorted(base.glob(pattern))
                for line in p.read_text(encoding="utf-8").splitlines() if line.strip()]

    return {
        "rc": proc.returncode,
        "out": proc.stdout + proc.stderr,
        "snapshots": rows(world, "productivity-snapshots*.jsonl"),
        "firings": [r for r in rows(meta, "gate-firings*.jsonl")
                    if r.get("gate_id") == "productivity-stop-gate"],
        "wm_changed": wm.read_bytes() != before,
        "stop_files": sorted(p.name for p in session.glob("stop-*")),
    }


def _assert_unknown_term(res, decision, threshold_decided):
    assert res["rc"] == 0, res["out"]
    assert "Traceback" not in res["out"], res["out"]
    assert "ENCODING SIGNAL DEGRADED" in res["out"], res["out"]
    [snap] = res["snapshots"]
    assert snap["decision"] == decision
    assert snap["score"] is None
    assert snap["breakdown"]["encoding_ratio"] is None
    assert snap["breakdown"]["counts"] is None
    assert snap["breakdown"]["deep_ratio"] is not None
    [row] = res["firings"]
    assert row["decision"] == "fail_open"
    assert row["extra"] == {"threshold_decided": threshold_decided}
    assert res["stop_files"] == []
    assert not res["wm_changed"]


def test_slow_counter_still_evaluates_a_score_above_threshold(repo, tmp_path):
    res = _run_gate(repo, tmp_path, "slow-high", SLOW, timeout_s=2, productive=20, routine=0)
    assert "TIMED OUT after 2s" in res["out"], res["out"]
    _assert_unknown_term(res, "above_threshold", True)


def test_slow_counter_never_stops_a_score_below_threshold(repo, tmp_path):
    res = _run_gate(repo, tmp_path, "slow-low", SLOW, timeout_s=2, productive=0, routine=20)
    assert "TIMED OUT after 2s" in res["out"], res["out"]
    assert "STOP SUPPRESSED" in res["out"], res["out"]
    _assert_unknown_term(res, "degraded_no_stop", False)


def test_failing_counter_is_an_unknown_term_not_zero(repo, tmp_path):
    res = _run_gate(repo, tmp_path, "failing", FAILING, timeout_s=120, productive=0, routine=20)
    assert "FAILED (rc=1)" in res["out"], res["out"]
    _assert_unknown_term(res, "degraded_no_stop", False)


def test_uncaught_error_is_one_line_and_one_row(repo, tmp_path):
    res = _run_gate(repo, tmp_path, "garbage", GARBAGE, timeout_s=120, productive=0, routine=20)
    assert res["rc"] == 1, res["out"]
    assert "Traceback" not in res["out"], res["out"]
    assert "productivity evaluation did not finish: JSONDecodeError" in res["out"], res["out"]
    [row] = res["firings"]
    assert row["decision"] == "fail_open"
    assert row["gate_error"].startswith("JSONDecodeError")
    assert res["stop_files"] == []


def test_working_counter_is_the_control(repo, tmp_path):
    res = _run_gate(repo, tmp_path, "working", WORKING, timeout_s=120, productive=20, routine=0)
    assert res["rc"] == 0, res["out"]
    assert "DEGRADED" not in res["out"], res["out"]
    [snap] = res["snapshots"]
    assert snap["decision"] == "above_threshold"
    assert snap["score"] > snap["threshold"]
    assert snap["breakdown"]["counts"]["tree_writes"] == 5
    assert "encoding_degraded" not in snap
    assert res["firings"] == []


def test_working_counter_below_threshold_still_cools_down(repo, tmp_path):
    """The control for the suppression cases: with a working counter the same
    inputs do act (a cool-down write), so their silence is due to degradation."""
    res = _run_gate(repo, tmp_path, "zero", ZERO, timeout_s=120, productive=0, routine=20)
    assert res["rc"] == 0, res["out"]
    assert "COOLDOWN level 1/" in res["out"], res["out"]
    assert res["wm_changed"]
    assert res["firings"] == []
