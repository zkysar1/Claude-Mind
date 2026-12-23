"""mutation-proof-test.sh must carry the sabotage edit text in its verdict JSON.

g-115-15349: before this fix the verdict recorded sabotage_applied, sabotage_red,
sabotage_sites, sabotage_sites_basis and red_tests but no field holding the edit
itself. After an autocompact the g-374-2099 u13 verdicts named red tests and
messages but not the edits, and the PR table had to name each sabotage by effect
reconstructed from memory. This test pins that two DIFFERENT sabotages produce
DIFFERENT verdict JSON in the sabotage_old/new/sed fields.
"""

import json
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from _bash_helpers import BASH  # noqa: E402

SCRIPT = Path(__file__).resolve().parents[1] / "mutation-proof-test.sh"

TARGET_BODY = """\
def greet(name):
    return f"hello {name}"
"""

PREDICATE = """\
grep -q 'hello' target.txt
"""


@pytest.fixture
def workdir(tmp_path):
    (tmp_path / "target.txt").write_text(TARGET_BODY, encoding="utf-8")
    (tmp_path / "pred.sh").write_text(PREDICATE, encoding="utf-8")
    return tmp_path


def run_sabotage_old_new(workdir, old, new):
    """Run the script with --sabotage-old/--sabotage-new and return the verdict dict."""
    proc = subprocess.run(
        [BASH, str(SCRIPT),
         "--target", "target.txt", "--workdir", str(workdir),
         "--test-cmd", "bash pred.sh",
         "--sabotage-old", old, "--sabotage-new", new],
        capture_output=True, text=True, timeout=180,
    )
    line = proc.stdout[proc.stdout.find("{"):].strip()
    assert line, f"no JSON verdict on stdout; stderr={proc.stderr[-400:]}"
    return json.loads(line)


def run_sabotage_sed(workdir, sed_expr):
    """Run the script with --sabotage-sed and return the verdict dict."""
    proc = subprocess.run(
        [BASH, str(SCRIPT),
         "--target", "target.txt", "--workdir", str(workdir),
         "--test-cmd", "bash pred.sh",
         "--sabotage-sed", sed_expr],
        capture_output=True, text=True, timeout=180,
    )
    line = proc.stdout[proc.stdout.find("{"):].strip()
    assert line, f"no JSON verdict on stdout; stderr={proc.stderr[-400:]}"
    return json.loads(line)


class TestSabotageTextInVerdict:
    """The verdict JSON carries the sabotage edit text ()."""

    def test_old_new_mode_reports_sabotage_old_and_new(self, workdir):
        """--sabotage-old/--sabotage-new populate sabotage_old and sabotage_new."""
        v = run_sabotage_old_new(workdir, "hello", "goodbye")
        assert v["sabotage_old"] == "hello"
        assert v["sabotage_new"] == "goodbye"
        assert v["sabotage_sed"] is None

    def test_sed_mode_reports_sabotage_sed(self, workdir):
        """--sabotage-sed populates sabotage_sed."""
        sed = "s/hello/hi/"
        v = run_sabotage_sed(workdir, sed)
        assert v["sabotage_sed"] == sed
        assert v["sabotage_old"] is None
        assert v["sabotage_new"] is None

    def test_two_different_sabotages_give_different_verdicts(self, workdir):
        """THE REGRESSION THIS FILE EXISTS FOR: two different sabotage edits
        produce two verdicts that differ in the sabotage text fields. This is
        what proves the verdict identifies WHICH mutant was caught."""
        v1 = run_sabotage_old_new(workdir, "hello", "goodbye")
        v2 = run_sabotage_old_new(workdir, "hello", "HELLO")
        # The sabotage text fields must differ between the two verdicts
        assert v1["sabotage_new"] != v2["sabotage_new"], (
            "two different sabotages produced the same sabotage_new — "
            "the verdict does not distinguish WHICH mutant was applied"
        )
        assert v1["sabotage_old"] == v2["sabotage_old"]  # same old string
        # And the full verdicts must differ
        assert json.dumps(v1, sort_keys=True) != json.dumps(v2, sort_keys=True)

    def test_sed_mode_distinguishes_from_old_new_mode(self, workdir):
        """A sed verdict has sabotage_sed populated and old/new null, while
        an old/new verdict has old/new populated and sed null. Two verdicts from
        different modes are always distinguishable."""
        v_oldnew = run_sabotage_old_new(workdir, "hello", "goodbye")
        v_sed = run_sabotage_sed(workdir, "s/hello/hi/")
        # Modes are mutually exclusive in the fields
        assert v_oldnew["sabotage_sed"] is None
        assert v_sed["sabotage_old"] is None
        assert v_sed["sabotage_new"] is None

    def test_multiline_sabotage_text_preserved(self, workdir):
        """Multi-line --sabotage-old values are JSON-escaped and preserved."""
        old = "def greet(name):\n    return"
        new = "def greet(n):\n    return"
        v = run_sabotage_old_new(workdir, old, new)
        assert v["sabotage_old"] == old
        assert v["sabotage_new"] == new