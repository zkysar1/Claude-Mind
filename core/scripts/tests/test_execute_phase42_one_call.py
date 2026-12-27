"""Execute Phase 4.2's one call (LLM-reduction item 489).

The skill and the execute digest both run one Bash line for the post-execution
convention: test the file, echo "exists", then load-conventions. These tests run
that line, taken from each file, against a stub _paths.sh and a stub
load-conventions.sh in a temp dir, so no live world, tracker or daemon is touched.
"""
import re
import subprocess
from pathlib import Path

import pytest

from _bash_helpers import BASH

REPO = Path(__file__).resolve().parents[3]
SKILL = REPO / ".claude/skills/aspirations-execute/SKILL.md"
DIGEST = REPO / "core/config/execute-protocol-digest.md"


def _phase_42(path):
    text = path.read_text(encoding="utf-8")
    start = text.index("## Phase 4.2")
    return text[start:text.index("## Phase 4.25", start)]


def _bash_lines(section):
    return [ln.split("Bash: ", 1)[1] for ln in section.splitlines() if ln.lstrip().startswith("Bash: ")]


def _fixture(tmp_path, convention, load_out="", load_rc=0):
    scripts = tmp_path / "core" / "scripts"
    scripts.mkdir(parents=True)
    world = tmp_path / "world"
    (world / "conventions").mkdir(parents=True)
    if convention:
        (world / "conventions" / "post-execution.md").write_text("# Post-Execution\n", encoding="utf-8", newline="\n")
    (scripts / "_paths.sh").write_text(f'WORLD_DIR="{world}"\n', encoding="utf-8", newline="\n")
    log = tmp_path / "load.log"
    (scripts / "load-conventions.sh").write_text(
        f'echo "$@" >> "{log}"\nprintf "%s" "{load_out}"\n'
        + (f'echo "load failed" >&2\nexit {load_rc}\n' if load_rc else ""),
        encoding="utf-8", newline="\n")
    return world, log


def _run(cmd, cwd):
    return subprocess.run([BASH, "-c", cmd], cwd=cwd, capture_output=True, text=True, timeout=30)


SOURCES = pytest.mark.parametrize("source", [SKILL, DIGEST], ids=["skill", "digest"])


@SOURCES
def test_phase_42_is_one_bash_call(source):
    lines = _bash_lines(_phase_42(source))
    assert len(lines) == 1
    assert 'test -f "$WORLD_DIR/conventions/post-execution.md"' in lines[0]
    assert lines[0].endswith("bash core/scripts/load-conventions.sh post-execution")
    # "exists" is echoed BEFORE the load, so a failed load cannot hide the gate
    assert re.search(r'echo "?exists"? && bash core/scripts/load-conventions\.sh', lines[0])


def test_skill_and_digest_run_the_same_command():
    norm = [_bash_lines(_phase_42(p))[0].replace('"exists"', "exists") for p in (SKILL, DIGEST)]
    assert norm[0] == norm[1]


def test_skill_gates_on_exists_and_reads_any_path():
    section = _phase_42(SKILL)
    assert "IF exists:\n    Read the path it printed, if any\n    Follow each Step" in section
    assert "2>/dev/null" not in section and "paths=$(" not in section
    assert "ELSE:" in section and "external_changes = null" in section


@SOURCES
def test_no_convention_prints_nothing_and_skips_the_load(tmp_path, source):
    _, log = _fixture(tmp_path, convention=False, load_out="/x/post-execution.md\n")
    r = _run(_bash_lines(_phase_42(source))[0], tmp_path)
    assert r.returncode != 0 and r.stdout == ""
    assert not log.exists()


@SOURCES
def test_convention_not_in_context_prints_exists_then_path(tmp_path, source):
    world, log = _fixture(tmp_path, convention=True)
    path = f"{world}/conventions/post-execution.md"
    (tmp_path / "core/scripts/load-conventions.sh").write_text(
        f'echo "$@" >> "{log}"\necho "{path}"\n', encoding="utf-8")
    r = _run(_bash_lines(_phase_42(source))[0], tmp_path)
    assert r.returncode == 0 and r.stdout == f"exists\n{path}\n"
    assert log.read_text(encoding="utf-8") == "post-execution\n"


@SOURCES
def test_convention_already_in_context_prints_exists_only(tmp_path, source):
    _fixture(tmp_path, convention=True, load_out="")
    r = _run(_bash_lines(_phase_42(source))[0], tmp_path)
    assert r.returncode == 0 and r.stdout == "exists\n"


@SOURCES
def test_failed_load_still_prints_exists_and_shows_its_error(tmp_path, source):
    _fixture(tmp_path, convention=True, load_rc=1)
    r = _run(_bash_lines(_phase_42(source))[0], tmp_path)
    assert r.stdout == "exists\n" and r.returncode == 1
    assert "load failed" in r.stderr
