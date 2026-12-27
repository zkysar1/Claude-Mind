"""check-prerequisites.sh names a framework that was only partly copied.

Until 2026-12-23 SETUP.md told a new customer that `core/` and `.claude/` were all that had to be there. Such a copy
passes every other prerequisite and starts, and then each read and write of a store fails: the store service is mind_api/.
"""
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


def test_the_setup_guide_asks_for_every_file_the_check_needs():
    step3 = (ROOT / "SETUP.md").read_text(encoding="utf-8").split("\n## 3. ")[1].split("\n## 4. ")[0]
    for rel in NEEDED:
        assert "`%s`" % (rel.split("/")[0] + ("/" if "/" in rel else "")) in step3, rel
