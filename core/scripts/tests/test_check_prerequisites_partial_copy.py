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
    else:
        assert rc == 0 and "missing" not in said, said


BARE = re.sub(r'\\"(\$CLAUDE_PROJECT_DIR)\\"', r"\1", (ROOT / ".claude/settings.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("has_an_agent", [False, True])
@pytest.mark.parametrize("folder, bare", [("My Projects", False), ("My Projects", True), ("MyProjects", True)])
def test_a_folder_with_a_space_is_named_only_where_hooks_lack_their_quotes(tmp_path_factory, folder, bare, has_an_agent):
    """Until 2026-12-26 every hook line lacked them, and any path with a space was refused. A line without them still doesn't
    run there: a first start is stopped, and who has got along there until now is told, but an update may not stop them."""
    home = tmp_path_factory.mktemp("home") / folder / "mind"
    for rel in NEEDED + (["agents/alpha/local-paths.conf"] if has_an_agent else []):
        (home / rel).parent.mkdir(parents=True, exist_ok=True)
        (home / rel).write_text('WORLD_PATH="/a/b c"\n', encoding="utf-8")
    (home / ".claude").mkdir()
    (home / ".claude/settings.json").write_text(BARE if bare else (ROOT / ".claude/settings.json").read_text(encoding="utf-8"), encoding="utf-8")
    assert "bash $CLAUDE_PROJECT_DIR/" in BARE
    rc, said = check(home)
    named = bare and " " in str(home)  # the folder for temporary files can have a space in its path, too
    assert rc == (2 if named and not has_an_agent else 0), said
    assert ("deployment-migrate.sh --apply" in said) == named, said


def test_the_setup_guide_asks_for_every_file_the_check_needs():
    step3 = (ROOT / "SETUP.md").read_text(encoding="utf-8").split("\n## 3. ")[1].split("\n## 4. ")[0]
    for rel in NEEDED:
        assert "`%s`" % (rel.split("/")[0] + ("/" if "/" in rel else "")) in step3, rel
