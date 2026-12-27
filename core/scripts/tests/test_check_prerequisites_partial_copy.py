"""check-prerequisites.sh names a framework that was only partly copied.

Until 2026-12-23 SETUP.md told a new customer that `core/` and `.claude/` were all that had to be there. Such a copy
passes every other prerequisite and starts, and then each read and write of a store fails: the store service is mind_api/.
"""
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
from _bash_helpers import BASH  # noqa: E402

ROOT = TESTS.parents[2]
NEEDED = ["mind_api/src/__init__.py", "CLAUDE.md"]


def check(home):
    script = home / "core/scripts/check-prerequisites.sh"
    script.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(ROOT / "core/scripts/check-prerequisites.sh", script)
    # from another folder: it must judge the copy it sits in, not the one it was called from
    r = subprocess.run([BASH, str(script)], cwd=str(ROOT), capture_output=True, text=True, timeout=60)
    return r.returncode, r.stdout + r.stderr


@pytest.mark.parametrize("lacking", [[], NEEDED[:1], NEEDED[1:], NEEDED], ids=lambda l: "+".join(l) or "whole")
def test_a_partial_copy_is_named_and_a_whole_one_passes(tmp_path, lacking):
    for rel in NEEDED:
        if rel not in lacking:
            (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
            (tmp_path / rel).write_text("x\n", encoding="utf-8")
    rc, said = check(tmp_path)
    if lacking:
        assert rc == 2 and "Framework files are missing: %s\n" % " ".join(lacking) in said, said
        assert "SETUP.md, step 3" in said
    elif " " in str(tmp_path):  # the folder for temporary files can have a space in its path, and that is said too
        assert rc == 2 and "Framework files are missing" not in said, said
    else:
        assert rc == 0 and "missing" not in said, said


@pytest.mark.parametrize("has_an_agent", [False, True])
def test_a_project_folder_with_a_space_in_its_path_is_named(tmp_path, has_an_agent):
    """No hook runs from there. A first start couldn't bind its session and made no stores, and neither said why. Who has
    got along there until now is told too, but an update may not stop them."""
    home = tmp_path / "My Projects" / "mind"
    for rel in NEEDED + (["agents/alpha/local-paths.conf"] if has_an_agent else []):
        (home / rel).parent.mkdir(parents=True, exist_ok=True)
        (home / rel).write_text('WORLD_PATH="/a/b c"\n', encoding="utf-8")
    rc, said = check(home)
    if has_an_agent:
        assert rc == 0 and "WARN: this project folder's path has a space in it" in said, said
        assert "**You renamed this folder" in (ROOT / "SETUP.md").read_text(encoding="utf-8"), "the warning sends there"
    else:
        # Only the end of the path: Git Bash writes /c/ for what Python calls C:\\.
        assert rc == 2 and re.search(r"no space in it \(found: .*/My Projects/mind\)", said) and "Move the project folder" in said, said
    commands = re.findall(r'"command": "(bash .*?)"[,}\n]', (ROOT / ".claude/settings.json").read_text(encoding="utf-8"))
    assert [c for c in commands if c.startswith("bash $CLAUDE_PROJECT_DIR/")], "the hooks have quotes now: try them there, then this check can go"


def test_the_setup_guide_asks_for_every_file_the_check_needs():
    step3 = (ROOT / "SETUP.md").read_text(encoding="utf-8").split("\n## 3. ")[1].split("\n## 4. ")[0]
    for rel in NEEDED:
        assert "`%s`" % (rel.split("/")[0] + ("/" if "/" in rel else "")) in step3, rel
