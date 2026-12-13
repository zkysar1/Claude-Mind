"""The release-owned pytest defaults in core/conftest.py ().

pytest.ini is deployment-local: an install keeps a deployment's own copy whole, so a marker or a
tmp_path retention key the release adds to ITS pytest.ini never reached a deployment that already
had one, and the repo-root conftest.py does not travel with a release. core/conftest.py does, and
supplies both where the active ini is silent. These tests pin four things: its tables equal what
pytest.ini declares (a key added to one cannot miss the other), a deployment ini that lacks the
keys gets them, the instrument can tell the difference (the same run without the file fails), and a
value the deployment's own ini sets still wins.
"""
import configparser
import importlib.util
import os
import shutil
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
CORE_CONFTEST = REPO / "core" / "conftest.py"

_MARKED = '''import pytest


@pytest.mark.frontier_world
def test_marked():
    pass
'''
_PROBE = '''def test_probe(request):
    c = request.config
    print("POLICY=%s COUNT=%s" % (c.getini("tmp_path_retention_policy"), c.getini("tmp_path_retention_count")))
'''


def _core_conftest():
    spec = importlib.util.spec_from_file_location("core_conftest_under_test", CORE_CONFTEST)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _release_ini():
    parser = configparser.ConfigParser(interpolation=None)
    parser.read(REPO / "pytest.ini", encoding="utf-8")
    return parser["pytest"]


def _pytest(tmp_path, ini_text, *args, with_conftest, files=None):
    """One pytest run in a scratch project whose ini is ini_text and whose conftest.py is the release's, or none."""
    (tmp_path / "pytest.ini").write_text(ini_text, encoding="utf-8")
    if with_conftest:
        shutil.copy(CORE_CONFTEST, tmp_path / "conftest.py")
    for name, body in (files or {}).items():
        (tmp_path / name).write_text(body, encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if k not in ("PYTEST_CURRENT_TEST", "PYTEST_ADDOPTS")}
    cmd = [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", *args, *sorted(files or {})]
    proc = subprocess.run(cmd, cwd=tmp_path, env=env, capture_output=True, text=True, timeout=120)
    return proc.returncode, proc.stdout + proc.stderr


def test_the_conftest_tables_equal_what_pytest_ini_declares():
    ini, conftest = _release_ini(), _core_conftest()
    declared = {}
    for line in ini["markers"].splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            name, _, text = line.partition(":")
            declared[name.strip()] = text.strip()
    assert conftest._RELEASE_MARKERS == declared
    assert conftest._RELEASE_INI_DEFAULTS == {key: ini[key] for key in conftest._RELEASE_INI_DEFAULTS}


def test_a_deployment_ini_without_the_keys_gets_the_marker_and_the_retention_cap(tmp_path):
    rc, out = _pytest(tmp_path, "[pytest]\n", "--strict-markers", "-s", with_conftest=True,
                      files={"test_marked.py": _MARKED, "test_probe.py": _PROBE})
    assert rc == 0, out
    assert "POLICY=failed COUNT=1" in out, out


def test_the_same_run_without_the_file_fails_and_keeps_the_pytest_defaults(tmp_path):
    rc, out = _pytest(tmp_path, "[pytest]\n", "--strict-markers", with_conftest=False, files={"test_marked.py": _MARKED})
    assert rc != 0 and "'frontier_world' not found in" in out, out
    rc, out = _pytest(tmp_path, "[pytest]\n", "-s", with_conftest=False, files={"test_probe.py": _PROBE})
    assert rc == 0 and "POLICY=all COUNT=3" in out, out


def test_a_value_the_deployment_ini_sets_still_wins(tmp_path):
    own_ini = ("[pytest]\ntmp_path_retention_policy = all\ntmp_path_retention_count = 3\n"
               "markers =\n    frontier_world: the deployment's own text\n")
    rc, out = _pytest(tmp_path, own_ini, "--strict-markers", "-s", with_conftest=True,
                      files={"test_marked.py": _MARKED, "test_probe.py": _PROBE})
    assert rc == 0, out
    assert "POLICY=all COUNT=3" in out, out
    _, listing = _pytest(tmp_path, own_ini, "--markers", with_conftest=True)
    assert listing.count("@pytest.mark.frontier_world") == 1, listing
    assert "the deployment's own text" in listing, listing
