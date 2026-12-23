""" regression: OwnCloudBackend._put tempdir tripwire.

Unit-tests _assert_not_tempdir_put -- the UNIVERSAL net that refuses an
own-cloud S3 PUT whose path resolves under a tempfile/pytest temp dir. This is
the guard that would have PREVENTED the 2026-07-09 incident (rb-2983/guard-955):
a subprocess seeding a tmp world but inheriting STORAGE_BACKEND=own-cloud
collided on the PRODUCTION S3 key (=_customer_prefix+env_id+_rel(path), which
IGNORES the tmp local path) and truncated world/aspirations.jsonl 22 asp -> 1
fixture record. The conftest STORAGE_BACKEND=local pin only covers pytest-
COLLECTED tests; this backend-level tripwire additionally covers main()-style
files run directly (`python3 test_x.py`) and the bash aggregator that ran the
truncating test.

The guard uses no instance state, so we exercise it on a bare instance
(__new__, bypassing the boto3-constructing __init__) -- a fast, hermetic unit
test with no moto / no boto3 client.

File basename starts with `test_` so domain-leak-check.sh skips the incident
identifiers here (they are test rationale, not a domain leak).
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
pytest.importorskip("boto3")  # optional: only the own-cloud storage backend (STORAGE_BACKEND=own-cloud) uses it
from owncloud_backend import OwnCloudBackend  # noqa: E402


def _guard():
    # _assert_not_tempdir_put reads only its `path` arg + os.environ + tempfile
    # (no self.* attributes), so __new__ (bypassing __init__, which constructs
    #  clients) yields a usable instance for the guard in isolation.
    return OwnCloudBackend.__new__(OwnCloudBackend)


def test_tripwire_fires_on_tmp_path(tmp_path, monkeypatch):
    """A PUT under a pytest tmp dir (the incident path) is REFUSED loud."""
    monkeypatch.delenv("MIND_ALLOW_TMP_OWNCLOUD_PUT", raising=False)
    target = tmp_path / "world" / "aspirations.jsonl"  # under gettempdir()
    with pytest.raises(RuntimeError, match="test-isolation tripwire"):
        _guard()._assert_not_tempdir_put(target)


def test_tripwire_bypassed_by_override(tmp_path, monkeypatch):
    """The one legitimate own-cloud test opts out via the env escape hatch."""
    monkeypatch.setenv("MIND_ALLOW_TMP_OWNCLOUD_PUT", "1")
    _guard()._assert_not_tempdir_put(tmp_path / "world" / "aspirations.jsonl")


def test_tripwire_allows_non_tmp_production_path(monkeypatch):
    """A production-shaped world path (NOT under a temp dir) never trips."""
    monkeypatch.delenv("MIND_ALLOW_TMP_OWNCLOUD_PUT", raising=False)
    _guard()._assert_not_tempdir_put(
        Path("/opt/acme-mind/.mind-data/world/aspirations.jsonl"))


def test_tripwire_fires_on_relocated_pytest_dir(monkeypatch):
    """Backstop: a pytest tmp dir relocated OUTSIDE gettempdir (TMPDIR /
    --basetemp) is still caught via the 'pytest-' path-segment marker."""
    monkeypatch.delenv("MIND_ALLOW_TMP_OWNCLOUD_PUT", raising=False)
    with pytest.raises(RuntimeError, match="test-isolation tripwire"):
        _guard()._assert_not_tempdir_put(
            Path("/data/ci/pytest-of-runner/pytest-3/test_x0/world/aspirations.jsonl"))


def test_backstop_allows_pytest_named_file_under_governed_dir(monkeypatch):
    """: the backstop tests DIRECTORY segments only. A store FILE
    named pytest-* under a non-temp governed path is legitimate evidence and
    must NOT be refused. Pre-fix, seg.startswith('pytest-') over
    resolved.parts matched the final component and refused it (instances
    g-380-23 2026-10-02 and g-363-215 2026-10-14: worker test-run evidence
    named pytest-* stayed local-only while siblings pushed).
    The paths are non-existent and OUTSIDE gettempdir on purpose: resolve()
    is lexical for missing components (same idiom as the relocated-pytest
    test below), and a path under gettempdir would be refused by the FIRST
    branch, never reaching the backstop this test pins."""
    monkeypatch.delenv("MIND_ALLOW_TMP_OWNCLOUD_PUT", raising=False)
    _guard()._assert_not_tempdir_put(
        Path("/opt/acme-mind/.mind-data/world/audit-reports/g-380-23/pytest-final.out"))
    _guard()._assert_not_tempdir_put(
        Path("/opt/acme-mind/.mind-data/world/audit-reports/g-363-215/pytest-runs.txt"))


def test_backstop_allows_governed_dir_named_pytest(monkeypatch):
    """ (2026-10-14 replay): parts[:-1] -- the original proposed
    fix -- would keep refusing every governed DIRECTORY named pytest-*,
    including venv dist-info (site-packages/pytest-9.1.1.dist-info, measured
    in g-115-7371). The pytest-shaped-segment backstop allows both. Same
    non-existent-outside-gettempdir idiom as the file test above."""
    monkeypatch.delenv("MIND_ALLOW_TMP_OWNCLOUD_PUT", raising=False)
    _guard()._assert_not_tempdir_put(
        Path("/home/runner/agent-tree/site-packages/pytest-9.1.1.dist-info/METADATA"))
    _guard()._assert_not_tempdir_put(
        Path("/opt/acme-mind/.mind-data/world/audit-reports/pytest-evidence/run-1.txt"))


def test_backstop_still_refuses_relocated_bare_numbered_pytest_dir(monkeypatch):
    """: the two REAL pytest shapes stay refused. A relocated
    (outside gettempdir) bare pytest-<N> working dir and a
    pytest-of-<user>/pytest-<N> pair are both pytest tmp factories
    (pytest's tmp_path_factory keeps its parent named pytest-of-<user>
    when relocating with --basetemp). These must refuse via the BACKSTOP
    branch, which is why the paths are non-existent absolutes outside
    gettempdir rather than tmp_path children (a tmp_path child would refuse
    via the first branch and prove nothing about the backstop)."""
    monkeypatch.delenv("MIND_ALLOW_TMP_OWNCLOUD_PUT", raising=False)
    with pytest.raises(RuntimeError, match="test-isolation tripwire"):
        _guard()._assert_not_tempdir_put(
            Path("/data/ci/pytest-0/test_y0/world/aspirations.jsonl"))
    with pytest.raises(RuntimeError, match="test-isolation tripwire"):
        _guard()._assert_not_tempdir_put(
            Path("/data/ci/relocated/pytest-of-runner/pytest-3/test_x0/world/aspirations.jsonl"))
