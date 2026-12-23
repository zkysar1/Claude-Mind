"""world-cat.sh reads a file the mirror does not hold from the store ().

On a fresh own-cloud box the first pull takes many minutes. Until it landed, the bare
`cat` of the mirror answered "No such file" for world files, The Program among them.
"""
import shutil
import subprocess
from pathlib import Path

import pytest

from _bash_helpers import BASH

SCRIPTS = Path(__file__).resolve().parents[1]


@pytest.fixture
def world_cat(tmp_path):
    """The real world-cat.sh beside a stub backend-cat.sh whose store holds program.md."""
    scripts, world = tmp_path / "core" / "scripts", tmp_path / "world"
    scripts.mkdir(parents=True)
    world.mkdir()
    shutil.copy(SCRIPTS / "world-cat.sh", scripts)
    (scripts / "_paths.sh").write_bytes(
        f'CORE_ROOT="{(tmp_path / "core").as_posix()}"\nWORLD_DIR="{world.as_posix()}"\n'.encode())
    (scripts / "backend-cat.sh").write_bytes(
        b'[ "$*" = "cat world/program.md" ] && echo "from the store" && exit 0\n'
        b'echo "not found in the store: $*" >&2; exit 1\n')

    def run(name):
        return subprocess.run([BASH, (scripts / "world-cat.sh").as_posix(), name],
                              capture_output=True, text=True, timeout=30)

    return world, run


def test_a_file_only_the_store_has_is_printed(world_cat):
    _, run = world_cat
    r = run("program.md")
    assert (r.returncode, r.stdout) == (0, "from the store\n"), r.stderr


def test_a_file_on_the_mirror_is_printed_without_asking_the_store(world_cat):
    world, run = world_cat
    (world / "program.md").write_bytes(b"from the mirror\n")
    r = run("program.md")
    assert (r.returncode, r.stdout) == (0, "from the mirror\n"), r.stderr


def test_a_file_neither_holds_still_fails(world_cat):
    _, run = world_cat
    r = run("absent.md")
    assert (r.returncode, r.stdout) == (1, ""), r.stderr
