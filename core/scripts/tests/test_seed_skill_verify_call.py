"""/seed verify and /seed diff call their scripts instead of re-running the checks by hand."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SKILL = (ROOT / ".claude" / "skills" / "seed" / "SKILL.md").read_text(encoding="utf-8")
VERIFY_SH = (ROOT / "core" / "scripts" / "seed-verify.sh").read_text(encoding="utf-8")


def _section(start, end):
    return SKILL[SKILL.index(start):SKILL.index(end)]


VERIFY = _section("### `/seed verify <destination>`", "### `/seed diff <destination>`")
DIFF = _section("### `/seed diff <destination>`", "## Constraints")


def test_verify_is_one_script_call():
    assert "Bash: bash core/scripts/seed-verify.sh <dest>" in VERIFY
    # The hand steps it replaces: an ls of the domain dirs and a direct engine call.
    assert "ls <dest>/agents" not in VERIFY
    assert "_seed_engine.py verify-completeness" not in VERIFY


def test_verify_lists_every_check_the_script_runs():
    checks = [(int(n), name) for n, name in re.findall(r"# --- Check (\d+): (.+?) ---", VERIFY_SH)
              if not name.startswith("Summary")]
    assert [n for n, _ in checks] == list(range(1, len(checks) + 1))
    listed = re.findall(r"^  (\d+)\. ", VERIFY, re.M)
    assert [int(n) for n in listed] == [n for n, _ in checks]
    assert "Executable bits" in VERIFY and "verify-exec-bits" in VERIFY_SH


def test_verify_keeps_the_two_dirty_tree_modes():
    assert "--expect-commit" in VERIFY and "g-115-3481" in VERIFY
    assert "--expect-commit" in VERIFY_SH


def test_verify_does_not_call_destination_domain_dirs_leaks():
    # seed-verify.sh reports agents/ world/ meta/ at the destination as INFO; the old hand
    # step told the model to confirm they did not exist.
    assert "do NOT exist" not in VERIFY
    assert "INFO" in VERIFY


def test_diff_calls_its_wrapper():
    assert "Bash: bash core/scripts/seed-diff.sh <dest>" in DIFF
    assert (ROOT / "core" / "scripts" / "seed-diff.sh").exists()
