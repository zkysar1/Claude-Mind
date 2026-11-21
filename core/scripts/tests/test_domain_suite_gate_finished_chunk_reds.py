"""A finished pytest chunk's reds survive a timeout in the partial report ().

The domain runner indents every line of a unit's output behind `      | `, so the FAILED lines of a
chunk that FINISHED matched nothing (failing_ids anchors at column 0), and a timed-out close printed
"None of the N unit(s) that finished failed" over six reds. Pins: an indented chunk FAILED line is a
finished red; a shell unit's inner `FAIL <sentence>` line is not one; an all-green run still prints
the None-failed sentence.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

GATE = Path(__file__).resolve().parents[1] / "domain-suite-gate.py"


def _load():
    spec = importlib.util.spec_from_file_location("domain_suite_gate_chunk_reds_t", GATE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_PLAN = [
    "domain-tests: PLAN 3 unit(s) - shell and pytest",
    "[1/3] PASS test-a.sh",
    "--- [2/3] pytest batch (39 files) ---",
]
_CHUNK_RED = [
    "      | chunk 1/8 (39 files): rc=1  =========== 6 failed, 1156 passed in 895.34s ===========",
    "      | FAILED tests/test_arc_own_card_census.py::test_work_dir_refusals - AssertionError",
    "      | ERROR tests/test_other.py::test_setup",
]
_TRAILER = [
    "domain-tests: INCOMPLETE - ran 2 of 3 unit(s) before exiting.",
]


def test_indented_chunk_failed_line_is_a_finished_red():
    m = _load()
    p, out = m.partial_report(_PLAN + _CHUNK_RED + _TRAILER, {"failing": []})
    assert p is not None
    assert "tests/test_arc_own_card_census.py::test_work_dir_refusals" in p["failing"]
    assert "tests/test_other.py::test_setup" in p["failing"]
    text = "\n".join(out)
    assert "Finished RED before it stopped" in text
    assert "None of the" not in text


def test_all_green_partial_still_prints_none_failed():
    m = _load()
    green = _PLAN + ["      | chunk 1/8 (39 files): rc=0  ===== 1162 passed in 120s ====="] + _TRAILER
    p, out = m.partial_report(green, {"failing": []})
    assert p["failing"] == []
    assert "None of the" in "\n".join(out)


def test_shell_units_inner_fail_sentence_is_not_an_id():
    m = _load()
    inner = _PLAN + [
        "      | FAIL the tag alone decides whether it retries",
        "      | FAILED to connect to the thing",
    ] + _TRAILER
    p, _ = m.partial_report(inner, {"failing": []})
    assert p["failing"] == []
