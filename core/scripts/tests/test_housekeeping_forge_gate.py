#!/usr/bin/env python3
"""The consolidation-housekeeping digest's Step 7 takes forge readiness from
forge-gate-check.sh, the gate /forge-skill enforces, instead of having the model
read skill-gaps.yaml and judge "forge-ready" against the threshold alone."""

import re
import shlex
import subprocess
from pathlib import Path

from _bash_helpers import BASH

REPO = Path(__file__).resolve().parents[3]
DIGEST = REPO / "core" / "config" / "consolidation-housekeeping.md"
GATE = REPO / "core" / "scripts" / "forge-gate-check.sh"


def _step_7():
    text = DIGEST.read_text(encoding="utf-8")
    m = re.search(r"^## Steps 7-8:.*?(?=^\s*7\.5\.)", text, re.S | re.M)
    assert m, "Step 7 not found in %s; update this test if it moved" % DIGEST
    return m.group(0)


def test_step_7_calls_the_forge_gate():
    step = _step_7()
    calls = [ln for ln in step.splitlines() if "forge-gate-check.sh" in ln]
    assert len(calls) == 1 and "Bash:" in calls[0]
    assert "Read meta/skill-gaps.yaml" not in step


def test_step_7_flags_are_ones_the_gate_accepts():
    call = [ln for ln in _step_7().splitlines() if "forge-gate-check.sh" in ln][0]
    toks = shlex.split(call.split("Bash:", 1)[1].split("#")[0])
    flags = [t for t in toks[1:] if t.startswith("-")]
    usage = subprocess.run([BASH, GATE.as_posix(), "--help"], capture_output=True,
                           text=True, timeout=60).stdout
    assert flags and all(f in usage for f in flags), (flags, usage[:300])
