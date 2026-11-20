"""test_sessionstart_mirror_banner.py -- the SessionStart chain prints a mirror-wedge banner ().

MirrorWedgeProbe ran only from the loop watchdog tick, so an assistant session on an own-cloud box never heard
that its mirror was wedged. Step 2.77 of sessionstart-orchestrator.sh runs mirror-health.sh and prints its verdict
on rc 1 only. These tests run that step's own text against a stub mirror-health.sh, so each exit code is proved.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

from _bash_helpers import BASH

CORE_SCRIPTS = Path(__file__).resolve().parent.parent
ORCH = CORE_SCRIPTS / "sessionstart-orchestrator.sh"


def _step_text() -> str:
    text = ORCH.read_text(encoding="utf-8")
    start = text.index("_mw_rc=0")
    end = text.index("_ss_mark 2.77", start)
    return text[start:end]


def _run(tmp_path: Path, rc: int, line: str):
    stub = tmp_path / "mirror-health.sh"
    stub.write_text(f"#!/usr/bin/env bash\necho '{line}'\nexit {rc}\n", encoding="utf-8")
    driver = tmp_path / "driver.sh"
    driver.write_text(f'SCRIPT_DIR="{tmp_path.as_posix()}"\n{_step_text()}\n', encoding="utf-8")
    return subprocess.run([BASH, driver.as_posix()], capture_output=True, text=True, timeout=60)


def test_wedged_verdict_prints_the_verdict_and_the_repair_pointer(tmp_path):
    r = _run(tmp_path, 1, "mirror-health: wedged - 2 files")
    assert r.returncode == 0
    assert "mirror-health: wedged - 2 files" in r.stdout
    assert "/reconcile-owncloud-conflicts" in r.stdout


def test_healthy_and_unknown_print_nothing(tmp_path):
    for rc in (0, 2):
        r = _run(tmp_path, rc, "mirror-health: healthy")
        assert r.returncode == 0 and r.stdout == "", rc


def test_the_step_sits_in_the_chain_before_the_detached_tail():
    text = ORCH.read_text(encoding="utf-8")
    assert text.index("_ss_mark 2.76") < text.index("_ss_mark 2.77") < text.index("Start the detached tail")
