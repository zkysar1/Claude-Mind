"""Tests for the integration-branch half of product-repo-freshness.py ().

On a split repo (listed in the Split-Repo Registry of sdlc-environments.md)
`main` is the PROD branch and work lands on `dev`. A checkout of main is then
current by every upstream count and can still be missing the work: measured on
desktop-host 2026-10-21, ten split repos sat on main and three of them had
files that differed from origin/dev. So:

  * `--pull --switch-integration` moves a CLEAN checkout of a split repo's main
    onto origin/dev; `--pull` alone, which Step 1.5 runs before every goal,
    only reports it (g-115-7020: never move a checkout on the script's own);
  * the per-goal report labels a split repo on main BEHIND-INTEGRATION when its
    files differ from origin/dev. It counts files, not commits: a squash
    promotion leaves dev's commits unreachable from main, so the other seven
    read 2 to 615 commits behind with no file different (guard-5697);
  * `--check-read` treats dev, not main, as the ref a reader needs.

The switch is the only branch move this script makes, so most tests here pin
its refusals: each one is a way the switch could destroy something (an ignored
file, an unpushed commit, an open merge, a partner's feature branch). Every
test asserts the EFFECT on the checkout (branch, sha, file bytes), never only
the banner (sig-227).

Each refusal test was run against a build with its guard removed and seen to
fail; see the g-115-11429 outcome note for the mutation list.
"""

import importlib.util
import json
import os
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

try:                                    # SSOT first, chain only as fallback
    from _paths import PROJECT_ROOT
except Exception:
    PROJECT_ROOT = Path(__file__).resolve().parents[3]

SCRIPT = PROJECT_ROOT / "core" / "scripts" / "product-repo-freshness.py"
COMMIT = ["-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m"]


def _load():
    spec = importlib.util.spec_from_file_location("product_repo_freshness", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


PRF = _load()


def _git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args],
                          capture_output=True, text=True, timeout=60)


def _sha(repo, ref="HEAD"):
    return _git(repo, "rev-parse", ref).stdout.strip()


def _branch(repo):
    return _git(repo, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()


def _commit_file(repo, name, text, msg, force=False):
    (Path(repo) / name).write_text(text, encoding="utf-8")
    _git(repo, "add", *(["-f"] if force else []), name)
    _git(repo, *COMMIT, msg)


def _world(root, *split):
    """A world whose Split-Repo Registry lists `split`, then another heading."""
    world = root / "world"
    (world / "conventions").mkdir(parents=True)
    rows = "".join("| `%s` | **YES** | 2026-10-21 | fixture |\n" % n for n in split)
    (world / "conventions" / "sdlc-environments.md").write_text(
        "# SDLC\n\n## Split-Repo Registry (a repo is split ONLY when listed here)\n\n"
        "| Repo | Split? | Since | Notes |\n|---|---|---|---|\n" + rows +
        "| (remaining tier) | | | |\n\n## After the table\n", encoding="utf-8")
    return world


def _make_split(root, name, dev_commits=2, ignore=None):
    """origin with `main` and `dev` (dev ahead by `dev_commits` file-adding
    commits); the clone sits on main, in sync, with origin/dev fetched and no
    local dev branch. `ignore` is a .gitignore line committed on main."""
    bare, work = root / (name + ".git"), root / name
    subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True, timeout=60)
    subprocess.run(["git", "clone", "-q", str(bare), str(work)],
                   capture_output=True, check=True, timeout=60)
    _commit_file(work, "base.txt", "base\n", "base")
    if ignore:
        _commit_file(work, ".gitignore", ignore + "\n", "ignore")
    _git(work, "branch", "-q", "-M", "main")
    _git(work, "push", "-q", "-u", "origin", "main")
    _git(work, "switch", "-q", "-c", "dev")
    for i in range(dev_commits):
        _commit_file(work, "dev-%d.txt" % i, "d\n", "dev %d" % i)
    _git(work, "push", "-q", "-u", "origin", "dev")
    _git(work, "switch", "-q", "main")
    _git(work, "branch", "-q", "-D", "dev")
    _git(work, "fetch", "-q", "origin")
    return work, bare


def _side_push(root, bare, branch, name, force_add=False):
    """Push one commit adding `name` to `branch` from a throwaway clone."""
    side = root / ("side-" + bare.name)
    if not side.exists():
        subprocess.run(["git", "clone", "-q", str(bare), str(side)],
                       capture_output=True, check=True, timeout=60)
    _git(side, "fetch", "-q", "origin")
    _git(side, "switch", "-q", "-C", branch, "origin/%s" % branch)
    _commit_file(side, name, "theirs\n", "add " + name, force=force_add)
    _git(side, "push", "-q", "origin", branch)


def _run(world, *args):
    env = dict(os.environ, STORAGE_BACKEND="local", WORLD_PATH=str(world))  # guard-955
    p = subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True,
                       text=True, timeout=180, cwd=str(PROJECT_ROOT), env=env)
    return p


def _pull(world, work, switch=True):
    p = _run(world, "--pull", "--no-fetch", "--json", "--repo", str(work),
             *(["--switch-integration"] if switch else []))
    assert p.returncode == 0, "pull must always exit 0 (advisory): %s" % p.stderr
    payload = json.loads(p.stdout[p.stdout.find("{"):])
    return next(r for r in payload["records"] if r["name"] == Path(work).name)


# --------------------------------------------------------------------------
# The effect. Without it every refusal test below could pass against a no-op.
# --------------------------------------------------------------------------

def test_split_repo_on_main_is_moved_to_origin_dev(tmp_path):
    work, _ = _make_split(tmp_path, "SplitRepo", dev_commits=3)
    world = _world(tmp_path, "SplitRepo")
    main_before = _sha(work)

    rec = _pull(world, work)

    assert rec["action"] == "switched-to-integration", rec
    assert _branch(work) == "dev"
    assert _sha(work) == _sha(work, "origin/dev")
    assert _git(work, "rev-parse", "--abbrev-ref", "dev@{u}").stdout.strip() == "origin/dev"
    assert _sha(work, "refs/heads/main") == main_before, "main must survive as a local branch"
    assert rec["behind_integration"] == 3 and rec["integration_files_differ"] == 3
    assert "3 file(s) differed" in rec["detail"]
    assert (work / "dev-2.txt").exists()


def test_plain_pull_reports_a_split_repo_on_main_and_never_switches_it(tmp_path):
    """: `--pull` alone never moves a checkout. It reports a split
    repo on main whose files differ, and still fast-forwards main."""
    work, bare = _make_split(tmp_path, "SplitRepo", dev_commits=2)
    _side_push(tmp_path, bare, "main", "hotfix.txt")
    _git(work, "fetch", "-q", "origin")

    rec = _pull(_world(tmp_path, "SplitRepo"), work, switch=False)

    assert _branch(work) == "main", rec
    assert rec["action"] == "pulled" and _sha(work) == _sha(work, "origin/main")
    assert rec["integration_files_differ"] == 2
    assert "--switch-integration" in rec["integration_hazard"]


def test_stale_local_dev_is_reset_to_origin_dev(tmp_path):
    work, bare = _make_split(tmp_path, "SplitRepo")
    _git(work, "branch", "-q", "--track", "dev", "origin/dev")
    _side_push(tmp_path, bare, "dev", "late.txt")
    _git(work, "fetch", "-q", "origin")
    assert _sha(work, "refs/heads/dev") != _sha(work, "origin/dev")

    rec = _pull(_world(tmp_path, "SplitRepo"), work)

    assert rec["action"] == "switched-to-integration", rec
    assert _branch(work) == "dev" and _sha(work) == _sha(work, "origin/dev")


# --------------------------------------------------------------------------
# Who is switched: only registry-listed repos, and fail closed.
# --------------------------------------------------------------------------

def test_repo_absent_from_the_registry_stays_on_main(tmp_path):
    work, _ = _make_split(tmp_path, "PlainRepo")
    before = _sha(work)

    rec = _pull(_world(tmp_path, "SomeOtherRepo"), work)

    assert rec["action"] == "current", rec
    assert _branch(work) == "main" and _sha(work) == before
    assert rec["integration_branch"] is None


def test_absent_registry_fails_closed(tmp_path):
    """A world with no registry at all (ABSENT: no conventions/ here to open)
    lists no split repo, so the checkout stays on main."""
    work, _ = _make_split(tmp_path, "SplitRepo")
    empty_world = tmp_path / "no-world"
    empty_world.mkdir()

    rec = _pull(empty_world, work)

    assert _branch(work) == "main", rec
    assert rec["integration_branch"] is None


# --------------------------------------------------------------------------
# The refusals. Each is a way a switch could destroy something.
# --------------------------------------------------------------------------

def test_ignored_file_the_switch_would_overwrite_blocks_it(tmp_path):
    """rb-12927: git replaces an IGNORED file on checkout without a word."""
    work, bare = _make_split(tmp_path, "SplitRepo", ignore="local.cfg")
    _side_push(tmp_path, bare, "dev", "local.cfg", force_add=True)
    _git(work, "fetch", "-q", "origin")
    (work / "local.cfg").write_text("mine\n", encoding="utf-8")

    rec = _pull(_world(tmp_path, "SplitRepo"), work)

    assert _branch(work) == "main", rec
    assert (work / "local.cfg").read_text(encoding="utf-8") == "mine\n"
    assert "local.cfg" in rec["integration_hazard"]


def test_local_dev_commit_no_remote_has_blocks_the_reset(tmp_path):
    work, _ = _make_split(tmp_path, "SplitRepo")
    _git(work, "switch", "-q", "--track", "-c", "dev", "origin/dev")
    _commit_file(work, "unpushed.txt", "u\n", "unpushed")
    unpushed = _sha(work)
    _git(work, "switch", "-q", "main")

    rec = _pull(_world(tmp_path, "SplitRepo"), work)

    assert _branch(work) == "main", rec
    assert _sha(work, "refs/heads/dev") == unpushed, "the unpushed commit must survive"
    assert "no remote has" in rec["integration_hazard"]


def test_open_merge_blocks_the_switch(tmp_path):
    """guard-5558: a clean `git status` does not mean no operation is open."""
    work, _ = _make_split(tmp_path, "SplitRepo")
    gitdir = Path(_git(work, "rev-parse", "--absolute-git-dir").stdout.strip())
    (gitdir / "MERGE_HEAD").write_text(_sha(work) + "\n", encoding="utf-8")

    rec = _pull(_world(tmp_path, "SplitRepo"), work)

    assert _branch(work) == "main", rec
    assert "MERGE_HEAD" in rec["integration_hazard"]


def test_dirty_split_repo_is_left_alone(tmp_path):
    work, _ = _make_split(tmp_path, "SplitRepo")
    (work / "base.txt").write_text("edited\n", encoding="utf-8")

    rec = _pull(_world(tmp_path, "SplitRepo"), work)

    assert rec["action"] == "skipped-dirty", rec
    assert _branch(work) == "main"
    assert (work / "base.txt").read_text(encoding="utf-8") == "edited\n"


def test_feature_branch_of_split_repo_is_never_switched_and_is_measured_against_dev(tmp_path):
    work, _ = _make_split(tmp_path, "SplitRepo", dev_commits=2)
    _git(work, "switch", "-q", "-c", "feature")
    _commit_file(work, "f.txt", "f\n", "feature work")
    _git(work, "push", "-q", "-u", "origin", "feature")
    before = _sha(work)

    rec = _pull(_world(tmp_path, "SplitRepo"), work)

    assert rec["action"] == "skipped-off-default", rec
    assert _branch(work) == "feature" and _sha(work) == before
    assert rec["behind_default"] == 2, "measured against origin/dev, not origin/main"
    assert "not dev" in rec["detail"]


# --------------------------------------------------------------------------
# 's own outcomes: the per-goal report and the read check.
# --------------------------------------------------------------------------

def test_report_flags_a_split_repo_on_main_behind_dev(tmp_path):
    """Outcome 2: a repo whose default branch is behind its integration branch
    is flagged, labelled apart from the tracked-upstream count."""
    work, _ = _make_split(tmp_path, "SplitRepo", dev_commits=4)
    world = _world(tmp_path, "SplitRepo")

    p = _run(world, "--repo", str(work), "--no-fetch", "--json")
    rec = json.loads(p.stdout[p.stdout.find("{"):])["records"][0]
    assert rec["verdict"] == "in-sync" and rec["behind"] == 0
    assert rec["integration_branch"] == "dev"
    assert rec["behind_integration"] == 4 and rec["integration_files_differ"] == 4

    text = _run(world, "--repo", str(work), "--no-fetch").stdout
    assert "BEHIND-INTEGRATION SplitRepo" in text and "4 file(s) differ from origin/dev" in text
    assert _branch(work) == "main", "the per-goal report must never move a tree"


def test_squash_promoted_split_repo_with_matching_files_is_quiet_but_still_switched(tmp_path):
    """guard-5697: a squash promotion leaves dev's commits unreachable from main,
    so a commit count never reaches 0 on main while the files can match. The
    report follows the files; `--pull` still moves the tree to dev, where the
    next piece of work lands."""
    work, bare = _make_split(tmp_path, "SplitRepo", dev_commits=3)
    side = tmp_path / "promoter"
    subprocess.run(["git", "clone", "-q", str(bare), str(side)],
                   capture_output=True, check=True, timeout=60)
    _git(side, "switch", "-q", "-C", "main", "origin/main")
    _git(side, "merge", "-q", "--squash", "origin/dev")
    _git(side, *COMMIT, "promote dev to main")
    _git(side, "push", "-q", "origin", "main")
    _git(side, "switch", "-q", "-C", "dev", "origin/dev")
    _git(side, "-c", "user.email=t@t", "-c", "user.name=t", "merge", "-q", "--no-edit", "main")
    _git(side, "push", "-q", "origin", "dev")
    _git(work, "fetch", "-q", "origin")
    _git(work, "merge", "-q", "--ff-only", "origin/main")
    # The fixture has the real shape: the same files, dev's commits unreachable.
    assert _sha(work) == _sha(work, "origin/main")
    assert _sha(work, "HEAD^{tree}") == _sha(work, "origin/dev^{tree}")
    assert _git(work, "rev-list", "--count", "HEAD..origin/dev").stdout.strip() == "4"
    world = _world(tmp_path, "SplitRepo")

    p = _run(world, "--repo", str(work), "--no-fetch", "--json")
    rec = json.loads(p.stdout[p.stdout.find("{"):])["records"][0]
    assert rec["behind_integration"] == 4 and rec["integration_files_differ"] == 0
    assert _run(world, "--repo", str(work), "--no-fetch").stdout.strip() == ""

    rec = _pull(world, work)
    assert rec["action"] == "switched-to-integration", rec
    assert _branch(work) == "dev" and _sha(work) == _sha(work, "origin/dev")
    assert "0 file(s) differed" in rec["detail"]


def test_report_is_silent_for_a_split_repo_on_dev(tmp_path):
    work, _ = _make_split(tmp_path, "SplitRepo")
    _git(work, "switch", "-q", "--track", "-c", "dev", "origin/dev")
    world = _world(tmp_path, "SplitRepo")

    p = _run(world, "--repo", str(work), "--no-fetch", "--json")
    rec = json.loads(p.stdout[p.stdout.find("{"):])["records"][0]
    assert rec["off_default"] is False and rec["behind_integration"] is None
    assert _run(world, "--repo", str(work), "--no-fetch").stdout.strip() == ""


def test_no_upstream_split_repo_reports_behind_integration(tmp_path):
    """: a repo on dev with no upstream and origin/dev two commits
    ahead reads behind_integration 2, not a silent skip."""
    work, bare = _make_split(tmp_path, "NoUpstream", dev_commits=0)
    world = _world(tmp_path, "NoUpstream")
    # Create a local branch from origin/dev with NO upstream tracking
    _git(work, "switch", "-q", "-c", "local-dev", "origin/dev")
    _git(work, "branch", "--unset-upstream", "local-dev")
    # Advance origin/dev by 2 commits from a side clone (work stays behind)
    _side_push(tmp_path, bare, "dev", "ahead-0.txt")
    _side_push(tmp_path, bare, "dev", "ahead-1.txt")
    # Fetch so origin/dev is up to date
    _git(work, "fetch", "-q", "origin")
    # Ensure no upstream: rev-parse @{u} should fail
    assert _git(work, "rev-parse", "--abbrev-ref", "@{u}").returncode != 0
    # Verify the checkout IS behind origin/dev by 2
    assert _git(work, "rev-list", "--count", "HEAD..origin/dev").stdout.strip() == "2"

    rec = _pull(world, work)

    assert rec["action"] == "skipped-no-upstream", rec
    assert rec["behind_integration"] == 2, rec
    assert rec["integration_branch"] == "dev", rec


def test_check_read_wants_dev_on_a_split_repo(tmp_path):
    work, _ = _make_split(tmp_path, "SplitRepo")
    split = frozenset({"SplitRepo"})

    rec = PRF.check_read(work / "base.txt", do_fetch=False, enumerated=[work],
                         split_names=split)
    assert rec["safe"] is False, rec
    assert "show origin/dev:base.txt" in rec["remedy"]
    assert _branch(work) == "main", "--check-read never switches"

    _git(work, "switch", "-q", "--track", "-c", "dev", "origin/dev")
    rec = PRF.check_read(work / "base.txt", do_fetch=False, enumerated=[work],
                         split_names=split)
    assert rec["safe"] is True, rec
    assert "matches origin/dev" in PRF.render_check_read(rec)


def test_no_upstream_lag_says_how_old_its_origin_ref_is(tmp_path):
    """A no-upstream repo returns before any fetch, so behind_integration is counted against
    the clone's last-fetched origin/<integration> ref. The line now says how old that ref is,
    so a never-fetched "behind origin/dev: 0" cannot read as a fresh measurement."""
    work, bare = _make_split(tmp_path, "AgedRef", dev_commits=0)
    world = _world(tmp_path, "AgedRef")
    _git(work, "switch", "-q", "-c", "local-dev", "origin/dev")
    _git(work, "branch", "--unset-upstream", "local-dev")
    _side_push(tmp_path, bare, "dev", "ahead-0.txt")
    _side_push(tmp_path, bare, "dev", "ahead-1.txt")
    (work / ".git" / "FETCH_HEAD").unlink()

    def line():
        p = _run(world, "--pull", "--no-fetch", "--repo", str(work))
        rows = [l for l in p.stdout.splitlines() if "AgedRef" in l and "behind origin/dev" in l]
        assert rows, p.stdout
        return rows[0]

    stale = line()
    assert "behind origin/dev: 0" in stale and "never fetched" in stale, stale
    _git(work, "fetch", "-q", "origin")
    three_h = time.time() - 3 * 3600
    os.utime(work / ".git" / "FETCH_HEAD", (three_h, three_h))
    fresh = line()
    assert "behind origin/dev: 2" in fresh and "fetched 3 h ago" in fresh, fresh


def test_a_failed_fetch_is_not_read_as_a_fresh_one(tmp_path):
    """git empties FETCH_HEAD before it connects, so a fetch that fails leaves the file empty
    with a new mtime, and the line said "fetched 0 min ago" about refs nobody had refreshed."""
    work, _bare = _make_split(tmp_path, "FailedFetch", dev_commits=0)
    _git(work, "fetch", "-q", "origin")
    assert isinstance(PRF._fetch_age_min(work), int)
    _git(work, "remote", "set-url", "origin", str(tmp_path / "gone.git"))
    assert _git(work, "fetch", "-q", "origin").returncode != 0
    assert (work / ".git" / "FETCH_HEAD").stat().st_size == 0   # what a failed fetch leaves
    assert PRF._fetch_age_min(work) is None
