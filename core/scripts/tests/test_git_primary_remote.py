"""Tests for git_primary_remote.py and its two callers (owner-approved 2026-12-13).

A carrier push to a store the reducer does not read succeeds and reads back
fine from the pushing box; measured 2026-12-12, 26 goals closed completed that
way. These pin: one spelling per store, the shared registry as the expectation,
"cannot check" never reading as a pass or a refusal, and both callers (the
carrier push in iteration-push.sh and worker_execute.git_ref_delivery) turning
a non-primary origin into a loud not-delivered result.

Every URL here is made up; the real primary never appears in a shipped file
(the confidentiality scan protects registry values).
"""
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO_ROOT / "core" / "scripts"))

import git_primary_remote as gpr  # noqa: E402
import worker_execute as we  # noqa: E402
from _bash_helpers import BASH  # noqa: E402

SCRIPT = REPO_ROOT / "core" / "scripts" / "iteration-push.sh"
AGENT, SID = "testagent", "testsid-gpr"
WREF = f"refs/workers/{AGENT}/{SID}"
PRIMARY = "acme-store:/srv/bulk/mind.git"


def _git(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd), *args],
                          capture_output=True, text=True, check=True)


def _registry(tmp_path, urls):
    d = tmp_path / "registry"
    d.mkdir(exist_ok=True)
    body = "environment_id: test-env\nbackend: local\n"
    if urls is not None:
        body += "git_primary_remote:\n" + "".join(f"  - \"{u}\"\n" for u in urls)
    (d / "test-env.yaml").write_text(body, encoding="utf-8")
    return d


def _repo_with_origin(tmp_path, url, name="r"):
    r = tmp_path / name
    subprocess.run(["git", "init", "-q", str(r)], check=True)
    if url is not None:
        _git(r, "remote", "add", "origin", url)
    return r


# --- one spelling per store ---------------------------------------------------

def test_spellings_of_one_store_agree():
    same = [PRIMARY, "ssh://acme-store/srv/bulk/mind", "ssh://u@acme-store:22/srv/bulk/mind.git/",
            "u@ACME-STORE:/srv/bulk/mind/"]
    assert {gpr.normalize(u) for u in same} == {gpr.normalize(PRIMARY)}


def test_different_stores_stay_different():
    n = gpr.normalize(PRIMARY)
    for other in ["acme-store:/srv/bulk/other.git", "mirror:/srv/bulk/mind.git",
                  "https://code.example.com/acme/mind.git", "git@code.example.com:acme/mind.git"]:
        assert gpr.normalize(other) != n, other


# --- the shared registry is the expectation ------------------------------------

def test_declared_primary_passes(tmp_path):
    reg = _registry(tmp_path, [PRIMARY])
    repo = _repo_with_origin(tmp_path, "ssh://acme-store/srv/bulk/mind.git")
    rc, msg = gpr.check(repo, "test-env", reg)
    assert rc == 0, msg


def test_undeclared_origin_is_refused_and_the_url_is_never_printed(tmp_path):
    reg = _registry(tmp_path, [PRIMARY])
    repo = _repo_with_origin(tmp_path, "git@code.example.com:acme/mind.git")
    rc, msg = gpr.check(repo, "test-env", reg)
    assert rc == 1, msg
    assert "not a primary" in msg
    assert "example.com" not in msg and "acme/mind" not in msg



# --- git pushes to the push URL, so the push URL is what is checked -------------
# A remote with remote.origin.pushurl set fetches from one store and pushes to
# another. Reproduced 2026-12-13 (RSI research desk): reading the fetch URL passed a
# box that pushes to a mirror, and refused one that pushes to the primary.

def _split_origin(tmp_path, fetch, pushes):
    repo = _repo_with_origin(tmp_path, fetch)
    for url in pushes:
        _git(repo, "config", "--add", "remote.origin.pushurl", url)
    return repo


def test_push_to_a_mirror_is_refused_even_when_fetch_reads_the_primary(tmp_path):
    reg = _registry(tmp_path, [PRIMARY])
    repo = _split_origin(tmp_path, PRIMARY, ["mirror:/srv/bulk/mind.git"])
    rc, msg = gpr.check(repo, "test-env", reg)
    assert rc == 1, msg


def test_push_to_the_primary_passes_even_when_fetch_reads_a_mirror(tmp_path):
    reg = _registry(tmp_path, [PRIMARY])
    repo = _split_origin(tmp_path, "mirror:/srv/bulk/mind.git", [PRIMARY])
    rc, msg = gpr.check(repo, "test-env", reg)
    assert rc == 0, msg


def test_one_push_url_reaching_the_primary_is_enough(tmp_path):
    """git pushes to every pushurl in turn, so the primary gets the ref when any one is it."""
    reg = _registry(tmp_path, [PRIMARY])
    repo = _split_origin(tmp_path, "mirror:/srv/bulk/mind.git",
                         ["mirror:/srv/bulk/mind.git", "ssh://acme-store/srv/bulk/mind"])
    rc, msg = gpr.check(repo, "test-env", reg)
    assert rc == 0, msg


def test_several_push_urls_none_a_primary_is_refused(tmp_path):
    """Every pushurl is a mirror: no push reaches the primary, however many there are."""
    reg = _registry(tmp_path, [PRIMARY])
    repo = _split_origin(tmp_path, PRIMARY,
                         ["mirror:/srv/bulk/mind.git", "backup:/srv/bulk/mind.git"])
    rc, msg = gpr.check(repo, "test-env", reg)
    assert rc == 1, msg
    assert msg.count(",") >= 1, msg  # both push URLs are named by digest


@pytest.mark.parametrize("env_id, urls, origin", [
    ("", [PRIMARY], PRIMARY),          # no ENVIRONMENT_ID on the box
    ("other-env", [PRIMARY], PRIMARY),  # no registry entry for it
    ("test-env", None, PRIMARY),        # the entry declares nothing
    ("test-env", [PRIMARY], None),      # the repo has no origin
])
def test_cannot_check_is_rc3_never_a_pass_or_a_refusal(tmp_path, env_id, urls, origin):
    reg = _registry(tmp_path, urls)
    repo = _repo_with_origin(tmp_path, origin)
    rc, msg = gpr.check(repo, env_id, reg)
    assert rc == 3, (rc, msg)


def test_an_origin_url_that_is_not_utf8_is_rc3_not_a_crash(tmp_path):
    # A URL in another code page (Windows) cannot be decoded as UTF-8. That is an
    # origin the check cannot read (rc 3), never a crash that exits 1, which
    # iteration-push.sh reads as NOT DELIVERED with a traceback as its reason.
    reg = _registry(tmp_path, [PRIMARY])
    repo = _repo_with_origin(tmp_path, PRIMARY)
    config = repo / ".git" / "config"  # written as bytes: Windows cannot decode this URL into an argument
    config.write_bytes(config.read_bytes().replace(PRIMARY.encode(), b"acme-store:/srv/bulk/mind-\xe9t\xe9.git"))
    rc, msg = gpr.check(repo, "test-env", reg)
    assert rc == 3, (rc, msg)
    assert "origin unreadable" in msg


def test_the_url_is_read_as_bytes_so_windows_text_mode_cannot_drop_it(tmp_path, monkeypatch):
    # On Windows subprocess decodes text-mode output in a reader thread: the decode error is
    # raised there and run() returns with stdout None, so the check crashed on None. This stand-in
    # answers the way run() does there.
    reg = _registry(tmp_path, [PRIMARY])

    def run_like_windows(cmd, **kw):
        as_text = kw.get("text") or kw.get("encoding") or kw.get("universal_newlines")
        return subprocess.CompletedProcess(cmd, 0, None if as_text else b"acme-store:/srv/mind-\xe9.git\n", b"")

    monkeypatch.setattr(gpr.subprocess, "run", run_like_windows)
    rc, msg = gpr.check(tmp_path, "test-env", reg)
    assert rc == 3, (rc, msg)
    assert "origin unreadable" in msg


def test_cli_exit_code_carries_the_verdict(tmp_path):
    reg = _registry(tmp_path, [PRIMARY])
    good = _repo_with_origin(tmp_path, PRIMARY, "good")
    bad = _repo_with_origin(tmp_path, "mirror:/srv/bulk/mind.git", "bad")
    args = ["--environment-id", "test-env", "--registry-dir", str(reg)]
    assert gpr.main(["--repo", str(good), *args]) == 0
    assert gpr.main(["--repo", str(bad), *args]) == 1


# --- caller 1: the carrier push in iteration-push.sh ---------------------------

def _pushed_clone(tmp_path):
    origin, work = tmp_path / "origin.git", tmp_path / "work"
    subprocess.run(["git", "init", "--bare", "-q", "-b", "main", str(origin)], check=True)
    subprocess.run(["git", "clone", "-q", str(origin), str(work)], check=True)
    _git(work, "config", "user.email", "t@example.com")
    _git(work, "config", "user.name", "t")
    (work / "f.txt").write_text("x\n", encoding="utf-8")
    _git(work, "add", "-A")
    _git(work, "commit", "-q", "-m", "base")
    _git(work, "push", "-q", "-u", "origin", "main")
    (work / "core").mkdir()
    (work / "core" / "g.txt").write_text("worker edit\n", encoding="utf-8")
    _git(work, "add", "-A")
    _git(work, "commit", "-q", "-m", "worker commit")
    return origin, work


def _push(work, probe=None):
    env = os.environ.copy()
    env.update(STORAGE_BACKEND="local", MIND_AGENT=AGENT, MIND_SID=SID)
    env.pop("ITERATION_PUSH_PRIMARY_PROBE", None)
    if probe is not None:
        env["ITERATION_PUSH_PRIMARY_PROBE"] = str(probe)
    return subprocess.run(
        [BASH, SCRIPT.as_posix(), "--repo", str(work), "--push-worker-ref",
         "--worker-ref-agent", AGENT, "--worker-ref-sid", SID, "--fetch-interval-min", "0"],
        capture_output=True, text=True, env=env)


def _probe(tmp_path, rc, line):
    p = tmp_path / f"probe{rc}.py"
    p.write_text(f"import sys\nprint({line!r})\nsys.exit({rc})\n", encoding="utf-8")
    return p


def _marker(work):
    return work / ".git" / "iteration-push-worker-published"


def test_push_to_a_non_primary_origin_is_reported_not_delivered(tmp_path):
    origin, work = _pushed_clone(tmp_path)
    head = _git(work, "rev-parse", "HEAD").stdout.strip()
    res = _push(work, _probe(tmp_path, 1, "origin (digest abc) is not a primary"))
    out = res.stdout + res.stderr
    assert "NOT DELIVERED" in out, out
    assert "pushed HEAD" not in out, out
    assert not _marker(work).exists(), "a misrouted push must not be recorded as published"
    # The push itself still happened: origin keeps an off-box copy.
    ref = _git(origin, "for-each-ref", "--format=%(objectname)", WREF).stdout.strip()
    assert ref == head, (ref, head)


def test_push_to_the_primary_is_unchanged(tmp_path):
    _origin, work = _pushed_clone(tmp_path)
    res = _push(work, _probe(tmp_path, 0, "origin (digest abc) is a declared primary"))
    out = res.stdout + res.stderr
    assert "pushed HEAD" in out and "NOT DELIVERED" not in out, out
    assert _marker(work).exists()


def test_an_unchecked_origin_passes_and_says_so(tmp_path):
    _origin, work = _pushed_clone(tmp_path)
    res = _push(work, _probe(tmp_path, 3, "test-env declares no git_primary_remote"))
    out = res.stdout + res.stderr
    assert "origin not checked" in out and "pushed HEAD" in out, out
    assert _marker(work).exists()


def test_a_fixture_clone_is_outside_the_check(tmp_path):
    """No probe: the identity gate keeps a repo that is not this script's own out
    of the check, so a fixture never meets this deployment's declared primary."""
    _origin, work = _pushed_clone(tmp_path)
    res = _push(work)
    out = res.stdout + res.stderr
    assert "pushed HEAD" in out, out
    assert "NOT DELIVERED" not in out and "origin not checked" not in out, out


# --- caller 2: worker_execute.git_ref_delivery ---------------------------------

def _delivered_clone(tmp_path):
    origin, work = _pushed_clone(tmp_path)
    _git(work, "push", "-q", "origin", f"HEAD:{WREF}")
    return work


def test_delivery_check_reports_misrouted(tmp_path, monkeypatch):
    work = _delivered_clone(tmp_path)
    monkeypatch.setattr(we, "PROJECT_ROOT", work)
    monkeypatch.setattr(we, "_origin_primary_check",
                        lambda: (1, "origin (digest abc) is not a primary this deployment declares"))
    verdict, detail = we.git_ref_delivery(["framework-file-edit"], agent=AGENT, sid=SID)
    assert verdict == "misrouted", (verdict, detail)
    assert WREF in detail and "framework-file-edit" in detail


def test_delivery_check_states_an_unchecked_origin(tmp_path, monkeypatch):
    work = _delivered_clone(tmp_path)
    monkeypatch.setattr(we, "PROJECT_ROOT", work)
    verdict, detail = we.git_ref_delivery(["framework-file-edit"], agent=AGENT, sid=SID)
    assert verdict == "verified", (verdict, detail)
    assert "origin not checked against the primary: not this deployment's repo" in detail


def _bare(tmp_path, name):
    b = tmp_path / name
    subprocess.run(["git", "init", "--bare", "-q", "-b", "main", str(b)], check=True)
    return b


def test_delivery_reads_the_ref_back_from_the_push_url(tmp_path, monkeypatch):
    """origin fetches from one store and pushes to another: the ref is read back
    where it was pushed. Reading the fetch URL called a delivered ref "stranded"
    (PR 58 follow-up)."""
    work = _delivered_clone(tmp_path)  # pushes the ref to origin.git
    fetch_only = _bare(tmp_path, "fetch-mirror.git")  # never sees the ref
    _git(work, "remote", "set-url", "origin", str(fetch_only))
    _git(work, "config", "remote.origin.pushurl", str(tmp_path / "origin.git"))
    monkeypatch.setattr(we, "PROJECT_ROOT", work)
    verdict, detail = we.git_ref_delivery(["framework-file-edit"], agent=AGENT, sid=SID)
    assert verdict == "verified", (verdict, detail)


def test_delivery_reads_the_primary_among_several_push_urls(tmp_path, monkeypatch):
    """git pushes to each pushurl in turn; the reducer reads only the primary, so the
    ref is read back from the push URL that is a declared primary, not the first one."""
    work = _delivered_clone(tmp_path)
    primary = tmp_path / "origin.git"  # holds the ref
    mirror = _bare(tmp_path, "mirror.git")  # its push failed, say
    _git(work, "remote", "set-url", "origin", str(mirror))
    _git(work, "config", "--add", "remote.origin.pushurl", str(mirror))
    _git(work, "config", "--add", "remote.origin.pushurl", str(primary))
    monkeypatch.setattr(we, "PROJECT_ROOT", work)
    monkeypatch.setattr(we, "_declared_primaries", lambda: {gpr.normalize(str(primary))})
    verdict, detail = we.git_ref_delivery(["framework-file-edit"], agent=AGENT, sid=SID)
    assert verdict == "verified", (verdict, detail)


def test_check_outputs_exits_1_on_misrouted(monkeypatch, capsys):
    monkeypatch.setattr(we, "git_ref_delivery", lambda classes: ("misrouted", "origin is not a primary"))
    rc = we._main(["check-outputs", "framework-file-edit", "--verify-delivery"])
    assert rc == 1
    assert "MISROUTED" in capsys.readouterr().out
