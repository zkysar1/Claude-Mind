"""mutation-proof-test.sh must not read a PASS from a result XML this run did not write ().

Three measured false-PASS shapes share one root: the verdict keyed on the process exit
status plus an XML that nothing proved was written by the sabotaged run.

  * a compile or collect break: the sabotaged run exits non-zero BEFORE any test runs
    and the baseline run's report is still on disk (stale XML, tests>0);
  * a killed run, the same shape with a different cause;
  * a red the fresh report cannot name: the run exits non-zero, writes a fresh report,
    and no testcase in it failed.

The fix takes a stamp immediately before the sabotaged run and counts only XML written
at or after it, and refuses to attribute a red the fresh XML does not name. The
sound-proof direction is pinned too: a sabotage that trips a real assertion still PASSes.
"""

import json
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from _bash_helpers import BASH  # noqa: E402

SCRIPT = Path(__file__).resolve().parents[1] / "mutation-proof-test.sh"

TARGET_BODY = "    parsed = date.fromisoformat(raw[:10])\n"
SABOTAGE = ["--sabotage-old", "date.fromisoformat",
            "--sabotage-new", "datetime.fromisoformat"]

GREEN_XML = '<testsuite name="s" tests="1" failures="0"><testcase classname="c" name="the_check"/></testsuite>'
RED_XML = ('<testsuite name="s" tests="1" failures="1"><testcase classname="c" name="the_check">'
           '<failure message="token missing">boom</failure></testcase></testsuite>')

# A real assertion firing: fresh XML naming the failing testcase on the mutant.
SOUND_CHECK = f"""\
if grep -qE '^[[:space:]]+parsed = date\\.fromisoformat\\(' target.txt; then
  printf '%s' '{GREEN_XML}' > results.xml
  exit 0
else
  printf '%s' '{RED_XML}' > results.xml
  exit 1
fi
"""

# The compile-break shape: green on real code (and it writes its report), but on the
# mutant it fails BEFORE the test runs and writes nothing, so the baseline report stays.
COMPILE_BREAK_CHECK = f"""\
if grep -qE '^[[:space:]]+parsed = date\\.fromisoformat\\(' target.txt; then
  printf '%s' '{GREEN_XML}' > results.xml
  exit 0
else
  echo 'compileJava FAILED' >&2
  exit 1
fi
"""

# A fresh report that names no failing testcase while the run exits non-zero.
UNATTRIBUTABLE_CHECK = f"""\
if grep -qE '^[[:space:]]+parsed = date\\.fromisoformat\\(' target.txt; then
  printf '%s' '{GREEN_XML}' > results.xml
  exit 0
else
  printf '%s' '{GREEN_XML}' > results.xml
  exit 1
fi
"""


def run(tmp_path, check_body):
    (tmp_path / "target.txt").write_text(TARGET_BODY, encoding="utf-8")
    (tmp_path / "check.sh").write_text(check_body, encoding="utf-8")
    args = [BASH, str(SCRIPT),
            "--target", "target.txt", "--workdir", str(tmp_path),
            "--test-cmd", "bash check.sh", "--junit-xml", "results.xml", *SABOTAGE]
    proc = subprocess.run(args, capture_output=True, text=True, timeout=180)
    line = proc.stdout[proc.stdout.find("{"):].strip()
    assert line, f"no JSON verdict on stdout; stderr={proc.stderr[-400:]}"
    return json.loads(line)


@pytest.fixture
def work(tmp_path):
    return tmp_path


def test_a_compile_break_that_leaves_the_baseline_xml_is_a_fail_not_a_pass(work):
    v = run(work, COMPILE_BREAK_CHECK)
    assert v["verdict"] == "FAIL"
    assert "guard-1220" in v["reason"]
    # The stale baseline report was seen and refused, not silently absent.
    assert "predated the sabotage run" in v["reason"]


def test_a_sabotage_that_trips_a_real_assertion_still_passes(work):
    """The fix must not turn a true proof into a false alarm."""
    v = run(work, SOUND_CHECK)
    assert v["verdict"] == "PASS"
    assert v["attribution"] == "measured"
    assert v["red_count"] == 1
    assert v["red_tests"][0]["name"] == "c.the_check"


def test_a_red_that_the_fresh_xml_cannot_name_is_not_attributable(work):
    v = run(work, UNATTRIBUTABLE_CHECK)
    assert v["verdict"] == "FAIL"
    assert "not attributable" in v["reason"]


def test_the_two_directions_do_not_collapse(work, tmp_path_factory):
    """ANTI-VACUITY: identical harness and sabotage, only the mutant's behaviour differs.

    If the compile-break shape and the sound shape answered the same, every assertion
    above would pass while the freshness check measured nothing.
    """
    broken = run(work, COMPILE_BREAK_CHECK)
    sound = run(tmp_path_factory.mktemp("sound"), SOUND_CHECK)
    assert broken["verdict"] != sound["verdict"]
