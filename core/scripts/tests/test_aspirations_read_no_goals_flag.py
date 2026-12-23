"""aspirations-read.sh --no-goals: the query it sends and what it refuses.

`--id <asp> --no-goals` reads one aspiration without its goals (the sq-013
spark handler's step 3 needs the aspiration's scope and motivation, not its
162-373 KB goal list). The wrapper sends the id as `nogoals_id`, never `id`,
so a daemon that predates the key sees no selector and refuses the read
instead of answering with the whole record.

Hermetic: the REAL wrapper text runs from a temp copy of core/scripts with a
stub `_runtime.sh` whose `rt_call` prints its arguments, so no daemon starts
and nothing is written outside tmp_path.
"""
from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _bash_helpers import BASH  # noqa: E402  (guard-580: never a bare "bash" argv[0])

_SCRIPTS = Path(__file__).resolve().parents[1]
_REPO = _SCRIPTS.parents[1]

_STUB_RUNTIME = """\
rt_call() { printf 'RT_CALL %s\\n' "$*"; return 0; }
rt_try_autospawn() { return 1; }
rt_no_daemon_error() { echo "no daemon" >&2; exit 1; }
"""


@pytest.fixture
def wrapper(tmp_path):
    scripts = tmp_path / "core" / "scripts"
    scripts.mkdir(parents=True)
    for name in ("aspirations-read.sh", "_argv_strict.sh"):
        shutil.copy2(_SCRIPTS / name, scripts / name)
    (scripts / "_runtime.sh").write_text(_STUB_RUNTIME, encoding="utf-8")
    return scripts / "aspirations-read.sh"


def _run(wrapper, *args):
    p = subprocess.run([BASH, wrapper.as_posix(), *args],
                       capture_output=True, text=True, timeout=60)
    return p.returncode, p.stdout, p.stderr


def _query(stdout):
    lines = [ln for ln in stdout.splitlines() if ln.startswith("RT_CALL ")]
    assert len(lines) == 1, stdout
    return lines[0].split("--query ", 1)[1]


def test_no_goals_sends_the_id_as_nogoals_id(wrapper):
    rc, out, err = _run(wrapper, "--id", "asp-7", "--no-goals")
    assert rc == 0, err
    assert _query(out) == "source=world&nogoals_id=asp-7"


def test_no_goals_keeps_the_source_and_any_order(wrapper):
    rc, out, err = _run(wrapper, "--no-goals", "--source", "agent", "--id", "asp-7")
    assert rc == 0, err
    assert _query(out) == "source=agent&nogoals_id=asp-7"


def test_plain_id_read_is_unchanged(wrapper):
    rc, out, err = _run(wrapper, "--source", "agent", "--id", "asp-7")
    assert rc == 0, err
    assert _query(out) == "source=agent&id=asp-7"


@pytest.mark.parametrize("args", [
    ("--no-goals",),
    ("--no-goals", "--id"),
    ("--no-goals", "--id", "asp-7", "--active"),
    ("--no-goals", "--id", "asp-7", "--summary"),
    ("--no-goals", "--id", "asp-7", "--limit", "3"),
])
def test_unsupported_combinations_exit_2_before_any_call(wrapper, args):
    rc, out, err = _run(wrapper, *args)
    assert rc == 2, (rc, out, err)
    assert "RT_CALL" not in out
    assert "--no-goals" in err


def test_help_lists_the_flag(wrapper):
    rc, out, _ = _run(wrapper, "--help")
    assert rc == 0
    assert "--no-goals" in out


def test_sq013_step_3_reads_the_target_without_goals():
    text = (_REPO / "core" / "config" / "spark-handlers" / "sq-013.md").read_text(
        encoding="utf-8")
    step3 = next(ln for ln in text.splitlines() if ln.startswith("3. "))
    assert "aspirations-read.sh --source {source} --id <target-asp-id> --no-goals" in step3
