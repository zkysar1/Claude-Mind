""": `aspirations-add-goal.sh --help` must not teach one deployment's aspiration id.

The help text gave one deployment's aspiration as both the `<asp_id>` example and the
command example. Residents copied it, and a world without that aspiration answered
404 aspiration_not_found. The help now tells the reader to use an id THIS world
holds and how to list them.
"""
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _bash_helpers import BASH  # noqa: E402

SCRIPT = Path(__file__).resolve().parent.parent / "aspirations-add-goal.sh"


def _help() -> str:
    r = subprocess.run([BASH, SCRIPT.as_posix(), "--help"], capture_output=True, text=True,
                       timeout=30, stdin=subprocess.DEVNULL)
    assert r.returncode == 0, f"--help exited {r.returncode}: {r.stderr[:300]}"
    out = r.stdout + r.stderr
    # Non-vacuous: the help really printed, so "no literal id" is not an empty-output pass.
    assert "Usage: aspirations-add-goal.sh" in out and "Example:" in out
    return out


def test_help_names_no_literal_aspiration_id():
    out = _help()
    assert not re.search(r"\basp-\d+\b", out), (
        "aspirations-add-goal.sh --help names a literal aspiration id; a world without "
        "it answers 404 aspiration_not_found when the example is copied (g-374-600)")


def test_help_example_uses_the_placeholder_and_points_at_the_listing():
    out = _help()
    assert "aspirations-add-goal.sh <asp_id>" in out
    assert "aspirations-read.sh --source world --summary" in out
