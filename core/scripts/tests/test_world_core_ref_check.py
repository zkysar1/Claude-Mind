"""Controls for core/scripts/world-core-ref-check.py (, rb-13311).

Fixture: a throwaway git repo whose HEAD stands in for origin/main. The working tree gains a
function the ref lacks, which is exactly the carrier-ref shape: present locally, absent on main.
"""
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
import importlib.util  # noqa: E402
from _bash_helpers import BASH  # noqa: E402

_spec = importlib.util.spec_from_file_location("wcrc", SCRIPTS / "world-core-ref-check.py")
wcrc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(wcrc)


def _git(root, *a):
    subprocess.run(["git", "-C", str(root), *a], check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path):
    (tmp_path / "core" / "scripts").mkdir(parents=True)
    (tmp_path / "core" / "scripts" / "lane_trace.py").write_text(
        "def parse_trace(x):\n    return x\nCONST = 1\n")
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "-c", "user.email=a@b", "-c", "user.name=t", "add", "-A")
    _git(tmp_path, "-c", "user.email=a@b", "-c", "user.name=t", "commit", "-qm", "base")
    _git(tmp_path, "tag", "base")
    # carrier-ref shape: the working tree gains a name HEAD does not hold
    (tmp_path / "core" / "scripts" / "lane_trace.py").write_text(
        "def parse_trace(x):\n    return x\nCONST = 1\ndef decline_of(x):\n    return x\n")
    return tmp_path


def _script(repo, body):
    p = repo / "caller.py"
    p.write_text(body)
    return p


def test_missing_attribute_is_named(repo):
    p = _script(repo, "import lane_trace\nlane_trace.decline_of(1)\n")
    r = wcrc.check_file(p, repo, "HEAD")
    assert [(f["module"], f["name"], f["line"], f["kind"]) for f in r] == [
        ("lane_trace", "decline_of", 2, "name-missing-from-ref")]


def test_present_attribute_reads_clean(repo):
    p = _script(repo, "import lane_trace as lt\nlt.parse_trace(1)\nlt.CONST\n")
    assert wcrc.check_file(p, repo, "HEAD") == []


def test_from_import_missing_name(repo):
    p = _script(repo, "from lane_trace import parse_trace, decline_of\n")
    r = wcrc.check_file(p, repo, "HEAD")
    assert [f["name"] for f in r] == ["decline_of"]


def test_module_absent_from_ref(repo):
    (repo / "core" / "scripts" / "newmod.py").write_text("def f():\n    pass\n")
    p = _script(repo, "import newmod\nnewmod.f()\n")
    r = wcrc.check_file(p, repo, "HEAD")
    assert [f["kind"] for f in r] == ["module-missing-from-ref"]


def test_non_core_import_ignored(repo):
    p = _script(repo, "import os\nos.nothing_here\n")
    assert wcrc.check_file(p, repo, "HEAD") == []


def test_star_import_or_getattr_module_is_not_reported(repo):
    (repo / "core" / "scripts" / "dyn.py").write_text("def __getattr__(n):\n    return 1\n")
    _git(repo, "-c", "user.email=a@b", "-c", "user.name=t", "add", "-A")
    _git(repo, "-c", "user.email=a@b", "-c", "user.name=t", "commit", "-qm", "dyn")
    p = _script(repo, "import dyn\ndyn.anything\n")
    assert wcrc.check_file(p, repo, "HEAD") == []


def test_main_is_advisory_unless_strict(repo, capsys):
    p = _script(repo, "import lane_trace\nlane_trace.decline_of(1)\n")
    assert wcrc.main([str(p), "--ref", "HEAD", "--root", str(repo)]) == 0
    out = capsys.readouterr().out
    assert "decline_of" in out and "rb-13311" in out and "findings=1" in out
    assert wcrc.main([str(p), "--ref", "HEAD", "--root", str(repo), "--strict"]) == 1


def test_dunder_module_attributes_are_not_findings(repo):
    p = _script(repo, "import lane_trace\nlane_trace.__file__\nlane_trace.__name__\n")
    assert wcrc.check_file(p, repo, "HEAD") == []


def test_unresolvable_ref_exits_2_and_checks_nothing(repo, capsys):
    p = _script(repo, "import lane_trace\nlane_trace.parse_trace(1)\n")
    assert wcrc.main([str(p), "--ref", "no-such-ref", "--root", str(repo)]) == 2
    cap = capsys.readouterr()
    assert "does not resolve" in cap.err and "findings=" not in cap.out


def test_wrapper_treats_ref_and_root_values_as_option_values_not_files(repo):
    p = _script(repo, "import lane_trace\nlane_trace.decline_of(1)\n")
    r = subprocess.run([BASH, (SCRIPTS / "world-core-ref-check.sh").as_posix(), "--ref", "HEAD",
                        "--root", repo.as_posix(), p.as_posix()], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert "decline_of" in r.stdout and "files=1 findings=1" in r.stdout and "unparsed" not in r.stdout


def test_ref_argument_is_honoured(repo):
    # the name lands in HEAD, so HEAD stands in for a main that carries it; the base tag does not
    _git(repo, "-c", "user.email=a@b", "-c", "user.name=t", "add", "-A")
    _git(repo, "-c", "user.email=a@b", "-c", "user.name=t", "commit", "-qm", "carrier lands")
    p = _script(repo, "import lane_trace\nlane_trace.decline_of(1)\n")
    assert wcrc.check_file(p, repo, "HEAD") == []
    assert [f["name"] for f in wcrc.check_file(p, repo, "base")] == ["decline_of"]


def test_non_python_files_are_skipped_not_reported(repo):
    # : the gate hands over every changed code file, shell and config included. None of
    # them is python, so none may read as an `unparsed` finding.
    text = "#!/usr/bin/env bash\nset -euo pipefail\nrun_it --now\n"
    for name in ("tool.sh", "tool.bash", "conf.yaml", "conf.yml", "conf.toml", "conf.cfg", "conf.ini"):
        p = repo / name
        p.write_text(text)
        assert wcrc.check_file(p, repo, "HEAD") == [], name


def test_suffix_decides_not_content(repo):
    # the same text is skipped as a .sh and reported as unparsed as a .py: the suffix is the whole
    # switch, so a python file with a syntax error still surfaces
    text = "set -euo pipefail\n"
    sh, py = repo / "same.sh", repo / "same.py"
    sh.write_text(text)
    py.write_text(text)
    assert wcrc.check_file(sh, repo, "HEAD") == []
    assert [f["kind"] for f in wcrc.check_file(py, repo, "HEAD")] == ["unparsed"]


def test_main_counts_only_python_findings_in_a_mixed_list(repo, capsys):
    # the gate's call shape: every changed code file in one invocation
    sh = repo / "tool.sh"
    sh.write_text("set -euo pipefail\n")
    py = _script(repo, "import lane_trace\nlane_trace.decline_of(1)\n")
    assert wcrc.main([str(sh), str(py), "--ref", "HEAD", "--root", str(repo)]) == 0
    out = capsys.readouterr().out
    assert "unparsed" not in out and "decline_of" in out and "files=2 findings=1" in out
    assert wcrc.main([str(sh), "--ref", "HEAD", "--root", str(repo), "--strict"]) == 0
    assert "files=1 findings=0" in capsys.readouterr().out
