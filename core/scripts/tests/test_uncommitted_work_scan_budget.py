"""The uncommitted-work gate's cross-repo scan is BOUNDED below the client
ceiling, and a capped scan says so (g-115-14780).

THE DEFECT: the scan visited every delivery checkout serially with no bound,
inside the one HTTP request that carries a status write. Measured 2026-11-14 on
a loaded 20-cpu box: 20.6 s over 78 checkouts (650 git calls). On the box of the
2026-11-10 incident it took 97.8 s and 110.5 s, past the client's 90 s ceiling
(RT_CURL_TIMEOUT in core/scripts/_runtime.sh). The client had gone when the
daemon wrote its 400 (BrokenPipe), the caller read "WRITE OUTCOME UNKNOWN", and
the refusal reason was lost.

THE CONTRACT PINNED HERE:
  1. The scan returns AT its budget, whatever a probe is doing, and names the
     checkouts it did not probe (`scan_incomplete`); a complete scan reports None.
  2. A blocker found before the budget still refuses, and the refusal's verdict
     says the census was cut short, so it never reads as the whole census.
  3. A budget of 0 is the unbounded census the CLI offers; a bug in a probe still
     propagates, bounded or not; a git failure in one checkout stays fail-open.
  4. The default budget plus the lock wait and the write fits under the client
     ceiling, read from the two files that own those numbers.

Hermetic: the per-checkout probe is stubbed with a sleep, so the timings are the
test's own and no repository is read.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(SCRIPTS / "gates"))

import gates.uncommitted_work as uw  # noqa: E402
from gates.uncommitted_work import evaluate, get_stranded_repos, refusal_body  # noqa: E402

REPO_ROOT = SCRIPTS.parent.parent


def _finding(repo, **fields):
    f = {"repo": str(repo), "default_ref": "refs/remotes/origin/main",
         "dirty_tracked": [], "stale_dirty_tracked": [], "stranded_commits": [],
         "stale_stranded_commits": [],
         "unattributed_unmerged": [], "content_free_stranded_commits": [],
         "landed_stranded_commits": [], "landed_via": {}, "refspec_complete": True}
    f.update(fields)
    return f


def _roots(tmp_path: Path, n: int) -> list:
    out = []
    for i in range(n):
        d = tmp_path / f"product-{i:02d}"
        (d / ".git").mkdir(parents=True)
        out.append(d)
    return out


def _slow_probe(delay: float, blockers=()):
    """A stand-in for _check_one_repo that takes `delay` seconds per checkout.
    Every checkout has a non-blocking finding; those named in `blockers` have a
    dirty tracked file, which blocks."""
    def _probe(repo, fresh_hours, goal_id="", world_dir=None, *a, **kw):
        time.sleep(delay)
        if Path(repo).name in blockers:
            return _finding(repo, dirty_tracked=["app.py"])
        return _finding(repo, stale_stranded_commits=["a" * 40])
    return _probe


@pytest.fixture
def framework_repo(tmp_path):
    """A clean repo standing in for the framework repo, so the framework half of
    evaluate() stays silent and the cross-repo scan is the only variable."""
    repo = tmp_path / "framework"
    subprocess.run(["git", "init", "-q", "-b", "master", str(repo)], check=True)
    for k, v in (("user.email", "t@t"), ("user.name", "t")):
        subprocess.run(["git", "-C", str(repo), "config", k, v], check=True)
    (repo / "README.md").write_text("x\n")
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "seed"], check=True)
    return repo


def _world_listing(tmp_path: Path) -> Path:
    world = tmp_path / "world"
    world.mkdir()
    (world / "delivery-repos.yaml").write_text(
        f'roots:\n  - "{tmp_path}/product-*"\n')
    return world


def test_the_scan_returns_at_its_budget_and_names_what_it_did_not_probe(
        tmp_path, monkeypatch, capsys):
    roots = _roots(tmp_path, 40)
    monkeypatch.setattr(uw, "_check_one_repo", _slow_probe(0.2))
    report: dict = {}
    t0 = time.monotonic()
    findings = get_stranded_repos(roots, budget_s=1.0, report=report)
    elapsed = time.monotonic() - t0
    # Unbounded this takes 40 * 0.2 = 8 s; the budget is 1 s.
    assert elapsed < 4.0, f"the scan ran {elapsed:.1f}s past a 1 s budget"
    assert 1 <= report["probed"] < report["total"] == 40, report
    assert len(findings) == report["probed"]  # every probed checkout had one
    assert report["budget_s"] == 1.0
    assert report["first_unprobed"] == [
        r.name for r in roots[report["probed"]:report["probed"] + 5]]
    err = capsys.readouterr().err
    assert "NOT probed" in err and report["first_unprobed"][0] in err


def test_a_scan_inside_its_budget_reports_nothing_cut_and_finds_everything(
        tmp_path, monkeypatch, framework_repo):
    """The positive control: the same wiring, a budget it meets."""
    _roots(tmp_path, 6)
    world = _world_listing(tmp_path)
    monkeypatch.setattr(uw, "_check_one_repo", _slow_probe(0.0))
    res = evaluate(goal_id="g-t-0", override=None, repo_path=framework_repo,
                   world_dir=world, scan_budget_s=30.0)
    assert res["scan_incomplete"] is None
    assert len(res["stranded_repos"]) == 6
    json.dumps(res)  # the daemon serializes this payload into its responses


def test_a_blocker_found_before_the_budget_still_refuses_and_the_refusal_says_the_census_was_cut(
        tmp_path, monkeypatch, framework_repo):
    _roots(tmp_path, 40)
    world = _world_listing(tmp_path)
    monkeypatch.setattr(uw, "_check_one_repo",
                        _slow_probe(0.2, blockers={"product-00"}))
    res = evaluate(goal_id="g-t-1", override=None, repo_path=framework_repo,
                   world_dir=world, scan_budget_s=1.0)
    assert res["would_block"] is True and res["stranded_would_block"] is True
    scan = res["scan_incomplete"]
    assert scan and scan["probed"] < scan["total"] == 40, scan

    body = refusal_body(
        "g-t-1", res, main_checkout=lambda r: r,
        describe=lambda repo, sha: {"subject": "", "remote_branches": [],
                                    "local_branches": []})
    assert body["blocking"]["dirty_tracked"], body
    assert "stopped at its 1.0s budget" in body["verdict"], body["verdict"]
    assert f"after {scan['probed']} of 40 checkouts" in body["verdict"]
    assert body["gate_output"]["scan_incomplete"] == scan


def test_a_complete_census_leaves_the_refusal_verdict_without_the_caveat():
    result = {"would_block": True, "dirty_framework_files": ["core/scripts/foo.py"],
              "repo_path": "/x", "goal_id": "g-t-2", "override_applied": None,
              "scan_incomplete": None}
    assert "budget" not in refusal_body("g-t-2", result)["verdict"]


def test_budget_zero_scans_every_checkout_inline_and_leaves_no_thread(
        tmp_path, monkeypatch):
    roots = _roots(tmp_path, 12)
    monkeypatch.setattr(uw, "_check_one_repo", _slow_probe(0.05))
    report: dict = {}
    findings = get_stranded_repos(roots, budget_s=0, report=report)
    assert report["probed"] == report["total"] == 12 and len(findings) == 12
    assert report["first_unprobed"] == []
    assert not [t for t in threading.enumerate()
                if t.name == "uncommitted-work-scan"]


def test_the_module_default_budget_is_read_at_call_time(tmp_path, monkeypatch):
    """Callers that pass no budget, as the daemon does, get SCAN_BUDGET_S as it
    is NOW, so one setting governs them all (and a test can move it)."""
    roots = _roots(tmp_path, 40)
    monkeypatch.setattr(uw, "_check_one_repo", _slow_probe(0.2))
    monkeypatch.setattr(uw, "SCAN_BUDGET_S", 1.0)
    report: dict = {}
    get_stranded_repos(roots, report=report)
    assert report["budget_s"] == 1.0 and report["probed"] < 40


@pytest.mark.parametrize("budget", [0, 5.0])
def test_an_unexpected_error_in_a_probe_still_propagates(tmp_path, monkeypatch, budget):
    def _boom(*a, **kw):
        raise ValueError("bug in the probe")
    monkeypatch.setattr(uw, "_check_one_repo", _boom)
    with pytest.raises(ValueError, match="bug in the probe"):
        get_stranded_repos(_roots(tmp_path, 3), budget_s=budget)


def test_a_git_failure_in_one_checkout_stays_fail_open_and_counts_as_probed(
        tmp_path, monkeypatch):
    roots = _roots(tmp_path, 3)

    def _probe(repo, fresh_hours, goal_id="", world_dir=None, *a, **kw):
        if Path(repo).name == "product-01":
            raise subprocess.TimeoutExpired("git", 15)
        return _finding(repo, stale_stranded_commits=["b" * 40])
    monkeypatch.setattr(uw, "_check_one_repo", _probe)
    report: dict = {}
    findings = get_stranded_repos(roots, budget_s=5.0, report=report)
    assert [Path(f["repo"]).name for f in findings] == ["product-00", "product-02"]
    assert report["probed"] == report["total"] == 3


def test_the_default_budget_plus_the_lock_wait_and_the_write_fits_under_the_client_ceiling():
    """The ceiling and the lock wait are OWNED by other files; this reads them,
    so a budget raised, a ceiling lowered or a lock wait stretched turns this
    red instead of quietly letting a close outlast its client again."""
    runtime = (REPO_ROOT / "core/scripts/_runtime.sh").read_text(encoding="utf-8")
    ceiling = int(re.search(
        r'^RT_CURL_TIMEOUT="\$\{RT_CURL_TIMEOUT:-(\d+)\}"', runtime, re.M).group(1))
    locks = (REPO_ROOT / "mind_api/src/file_locks.py").read_text(encoding="utf-8")
    lock_wait = int(re.search(r"^LOCK_ACQUIRE_TIMEOUT_S = (\d+)", locks, re.M).group(1))
    write_hold = 10.5  # the longest write hold file_locks.py sizes its wait around
    assert uw.SCAN_BUDGET_S > 0, "a zero budget is the UNBOUNDED scan, not a short one"
    assert uw.SCAN_BUDGET_S + lock_wait + write_hold < ceiling, (
        f"scan {uw.SCAN_BUDGET_S}s + lock wait {lock_wait}s + write {write_hold}s "
        f"must stay under the client ceiling {ceiling}s")


def test_the_cli_accepts_a_zero_budget_and_reports_a_complete_census(framework_repo):
    out = subprocess.run(
        [sys.executable, str(SCRIPTS / "uncommitted-work-gate.py"),
         "--goal-id", "g-t-3", "--repo-path", str(framework_repo),
         "--scan-budget-s", "0", "--output", "json"],
        capture_output=True, text=True, timeout=120,
        env={"PATH": __import__("os").environ["PATH"]})
    assert out.returncode == 0, out.stderr
    payload = json.loads(out.stdout)
    assert payload["would_block"] is False and payload["scan_incomplete"] is None
