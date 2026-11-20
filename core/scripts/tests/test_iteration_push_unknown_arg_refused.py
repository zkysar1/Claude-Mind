""" — iteration-push.sh REFUSES an unrecognized argument; it never falls through to a push.

The defect: the parser's catch-all arm warned `unknown arg` and shifted, so the script went on to its DEFAULT
action — fetch + merge + PUSH to the shared branch. A worker passes --no-push precisely so it never pushes the
shared tree; one mistyped flag defeated that silently (measured 2026-08-16: 'unknown arg: --check-outputs', then
'pushing main -> origin (8 ahead)').

Hermetic: a bare-repo origin and a clone, so nothing touches the live tree or the real remote.
"""
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "core" / "scripts" / "iteration-push.sh"

# guard-580/581: BASH + .as_posix(), never a bare "bash" or str(Path).
sys.path.insert(0, str(REPO_ROOT / "core" / "scripts"))
from _bash_helpers import BASH  # noqa: E402


def _git(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, check=True)


def _env():
    env = os.environ.copy()
    env["STORAGE_BACKEND"] = "local"        # guard-955: never inherit own-cloud into a test
    env["MIND_AGENT"] = "testagent"
    env["MIND_SID"] = "testsid-0000"
    return env


def _run(work, *args):
    return subprocess.run([BASH, SCRIPT.as_posix(), "--repo", str(work), *args],
                          capture_output=True, text=True, env=_env(), timeout=120)


def _origin_main(origin):
    return _git(origin, "rev-parse", "refs/heads/main").stdout.strip()


@pytest.fixture
def ahead_clone(tmp_path):
    """A clone two commits ahead of origin, so the DEFAULT action would push them."""
    origin, work = tmp_path / "origin.git", tmp_path / "work"
    subprocess.run(["git", "init", "--bare", "-b", "main", str(origin)], capture_output=True, check=True)
    subprocess.run(["git", "clone", str(origin), str(work)], capture_output=True, check=True)
    _git(work, "config", "user.email", "t@example.com")
    _git(work, "config", "user.name", "t")
    (work / "core").mkdir()
    (work / "core" / "a.txt").write_text("base\n", encoding="utf-8")
    _git(work, "add", "-A")
    _git(work, "commit", "-m", "base")
    _git(work, "push", "-u", "origin", "main")
    for n in ("one", "two"):
        (work / "core" / f"{n}.txt").write_text(n + "\n", encoding="utf-8")
        _git(work, "add", "-A")
        _git(work, "commit", "-m", n)
    return {"origin": origin, "work": work}


def test_fixture_default_run_would_push(ahead_clone):
    """Positive control: with only KNOWN flags the same clone DOES push, so the refusal test below can fail."""
    origin, work = ahead_clone["origin"], ahead_clone["work"]
    before = _origin_main(origin)
    res = _run(work, "--min-commits", "1", "--fetch-interval-min", "0")
    after = _origin_main(origin)
    assert after != before and after == _git(work, "rev-parse", "HEAD").stdout.strip(), (
        f"fixture never pushes, so the refusal test would be vacuous.\nstdout:\n{res.stdout}\nstderr:\n{res.stderr}")


def test_unknown_flag_exits_2_and_pushes_nothing(ahead_clone):
    origin, work = ahead_clone["origin"], ahead_clone["work"]
    before = _origin_main(origin)
    res = _run(work, "--min-commits", "1", "--fetch-interval-min", "0", "--check-outputs")
    assert res.returncode == 2, (res.returncode, res.stdout, res.stderr)
    assert _origin_main(origin) == before, "origin moved: the unknown flag fell through to a push"
    assert not (work / ".git" / "FETCH_HEAD").exists(), "a fetch ran before the refusal"


def test_a_typo_beside_no_push_still_refuses_and_names_the_accepted_flags(ahead_clone):
    origin, work = ahead_clone["origin"], ahead_clone["work"]
    before = _origin_main(origin)
    res = _run(work, "--no-pusj")
    assert res.returncode == 2, (res.returncode, res.stdout, res.stderr)
    assert "unknown option '--no-pusj'" in res.stderr and "no fetch, merge or push was run" in res.stderr
    for flag in ("--no-push", "--push-worker-ref", "--ff-only", "--min-commits"):
        assert flag in res.stderr, (flag, res.stderr)
    assert _origin_main(origin) == before


def test_a_stray_positional_argument_is_refused_too(ahead_clone):
    origin, work = ahead_clone["origin"], ahead_clone["work"]
    before = _origin_main(origin)
    res = _run(work, "main")
    assert res.returncode == 2 and "unknown option 'main'" in res.stderr, (res.returncode, res.stderr)
    assert _origin_main(origin) == before


def test_known_flags_and_help_still_work(ahead_clone):
    work = ahead_clone["work"]
    helped = _run(work, "--help")
    assert helped.returncode == 0 and "--no-push" in (helped.stdout + helped.stderr)
    dry = _run(work, "--dry-run", "--no-push", "--no-fetch")
    assert dry.returncode == 0, (dry.stdout, dry.stderr)
