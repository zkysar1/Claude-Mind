"""The release's git attribute routes reach a clone that keeps its own root .gitattributes ().

A deployment keeps its root .gitattributes whole at install, so a route the release adds later never
reaches it. core/config/git-attributes-release.txt carries the release's routes, and
git_attributes_block.py writes them into a marked block of .git/info/attributes, which git ranks above
.gitattributes. These tests pin the block, the installer call that writes it, and (as REAL merges, never
a lookup alone: rb-5839) that git uses the routing at merge time.
"""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

_SCRIPTS = Path(__file__).resolve().parents[1]
ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(_SCRIPTS))
sys.path.insert(0, str(Path(__file__).parent))

import git_attributes_block as gab  # noqa: E402
from _bash_helpers import BASH  # noqa: E402

pytestmark = pytest.mark.skipif(subprocess.run(["git", "--version"], capture_output=True).returncode != 0,
                                reason="git not available")

# A parent git hook (a suite run from pre-commit, say) exports GIT_DIR and friends, which would point
# every git call below at the wrong repository.
ENV = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}

# What every clone must route whatever its root .gitattributes says (one path per release route).
RELEASE_ROUTES = {
    "agents/a/skill-invocations.jsonl": "union",
    "agents/a/health/2026-01-01.jsonl": "union",
    "agents/a/retrieval-utility-features.jsonl": "union",
    "agents/a/experience.jsonl": "ayoai-ledger",
    "agents/a/experience-archive.jsonl": "ayoai-ledger",
    "agents/a/experience-meta.json": "ayoai-ledger",
    "agents/a/curator-gate-features.jsonl": "union",
    "agents/a/changelog.jsonl": "ayoai-ledger",
    "agents/a/journal.jsonl": "ayoai-ledger",
    "agents/a/aspirations.jsonl": "ayoai-ledger",
    "agents/a/aspirations-meta.json": "ayoai-ledger",
    "agents/a/board-triage-features.jsonl": "union",
    "agents/a/health/.last-check": "ayoai-ledger",
    "agents/a/experiential-index.yaml": "ayoai-ledger",
    "agents/a/weakness-report.yaml": "ayoai-ledger",
    "agents/a/developmental-stage.yaml": "ayoai-ledger",
    "agents/a/journal/2026/12/2026-12-10.md": "ayoai-journal-md",
    "core/config/verify-learning-checks.jsonl": "ayoai-append-ledger",
    "agents/a/program-alignment-features.jsonl": "union",
    "agents/a/decision-rule-features.jsonl": "union",
    "agents/a/fresh-eyes-signal-features.jsonl": "union",
    "agents/a/fresh-eyes-code-features.jsonl": "union",
}
OLD_ROOT_FILE = "# a root file kept whole from an older release: it routes nothing\n"


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], env=ENV, capture_output=True, text=True,
                          timeout=120)


def make_repo(path, gitattributes=OLD_ROOT_FILE):
    path.mkdir(parents=True, exist_ok=True)
    assert git(path, "init", "-q").returncode == 0
    git(path, "config", "user.email", "t@t")
    git(path, "config", "user.name", "t")
    (path / ".gitattributes").write_text(gitattributes, encoding="utf-8", newline="\n")
    return path


def register_ledger_driver(repo):
    # POSIX-form wrapper path: git hands the driver string to a shell, which eats backslashes.
    wrapper = (_SCRIPTS / "git-merge-ayoai-ledger.sh").as_posix()
    git(repo, "config", "merge.ayoai-ledger.driver", f"bash {wrapper} %O %A %B %P")


def info_file(repo):
    return repo / ".git" / "info" / "attributes"


def plant_routes(repo):
    """Give a scratch repo the release's routes file, as an install does."""
    target = repo / gab.ROUTES_FILE
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(ROOT / gab.ROUTES_FILE, target)


def attr(repo, name, *paths):
    r = git(repo, "check-attr", name, "--", *paths)
    assert r.returncode == 0, r.stderr
    got = {}
    for line in r.stdout.strip().splitlines():
        path, _, value = (s.strip() for s in line.split(":", 2))
        got[path] = value
    return got


def diverge_appends(repo, path, base, ours, theirs):
    """base -> two branches that each append -> merge theirs into ours. Returns the merge."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(base)
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "base")
    trunk = git(repo, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
    for branch, content in (("ours", ours), ("theirs", theirs)):
        git(repo, "checkout", "-q", trunk)
        git(repo, "checkout", "-qb", branch)
        path.write_bytes(content)
        git(repo, "commit", "-qam", branch)
    git(repo, "checkout", "-q", "ours")
    return git(repo, "merge", "theirs", "-m", "merge")


def test_a_root_file_that_predates_the_release_gets_every_route_from_the_block(tmp_path):
    repo = make_repo(tmp_path / "repo")
    before = attr(repo, "merge", *RELEASE_ROUTES)
    assert set(before.values()) == {"unspecified"}, before  # control: no routes without the block

    status = gab.install(ROOT, None, info_file(repo))

    assert status.startswith("updated"), status
    assert attr(repo, "merge", *RELEASE_ROUTES) == RELEASE_ROUTES
    # the LF pin is a text/eol pair, not a merge value
    assert attr(repo, "text", "agents/a/aspirations.jsonl") == {"agents/a/aspirations.jsonl": "set"}
    assert attr(repo, "eol", "agents/a/aspirations.jsonl") == {"agents/a/aspirations.jsonl": "lf"}


def test_two_checkouts_that_both_append_a_retrieval_features_row_merge_with_the_root_file(tmp_path):
    """Without a route git takes the two appends for a conflict, and a conflict stops the push lane."""
    repo = make_repo(tmp_path / "repo", (ROOT / ".gitattributes").read_text(encoding="utf-8"))
    got = diverge_appends(repo, repo / "agents" / "a" / "retrieval-utility-features.jsonl",
                          b'{"n":0}\n', b'{"n":0}\n{"n":1}\n', b'{"n":0}\n{"n":2}\n')
    assert got.returncode == 0, got.stdout + got.stderr
    assert (repo / "agents" / "a" / "retrieval-utility-features.jsonl").read_bytes().splitlines() == [
        b'{"n":0}', b'{"n":1}', b'{"n":2}']


def test_the_block_outranks_a_conflicting_route_in_the_root_file(tmp_path):
    repo = make_repo(tmp_path / "repo", "agents/*/aspirations.jsonl merge=union\n")
    assert attr(repo, "merge", "agents/a/aspirations.jsonl") == {"agents/a/aspirations.jsonl": "union"}

    gab.install(ROOT, None, info_file(repo))

    assert attr(repo, "merge", "agents/a/aspirations.jsonl") == {
        "agents/a/aspirations.jsonl": "ayoai-ledger"}


def test_two_checkouts_that_both_append_a_curator_features_row_merge_with_the_root_file(tmp_path):
    """Item 516's log, the same way: two appends at EOF from one base are not a conflict."""
    repo = make_repo(tmp_path / "repo", (ROOT / ".gitattributes").read_text(encoding="utf-8"))
    got = diverge_appends(repo, repo / "agents" / "a" / "curator-gate-features.jsonl",
                          b'{"n":0}\n', b'{"n":0}\n{"n":1}\n', b'{"n":0}\n{"n":2}\n')
    assert got.returncode == 0, got.stdout + got.stderr
    assert (repo / "agents" / "a" / "curator-gate-features.jsonl").read_bytes().splitlines() == [
        b'{"n":0}', b'{"n":1}', b'{"n":2}']


def _fake_root(tmp_path, routes_text):
    fake = tmp_path / "fake"
    routes = fake / gab.ROUTES_FILE
    routes.parent.mkdir(parents=True, exist_ok=True)
    routes.write_text(routes_text, encoding="utf-8")
    return fake, routes


def test_install_replaces_only_its_own_block_and_is_a_no_op_when_current(tmp_path):
    fake, routes = _fake_root(tmp_path, "# one route\nagents/*/a.jsonl merge=ayoai-ledger\n")
    info = tmp_path / "info-attributes"
    info.write_text("# mine\nscratch.bin -diff\n", encoding="utf-8")

    assert gab.install(fake, None, info).startswith("updated")
    first = info.read_text(encoding="utf-8")
    assert first.startswith("# mine\nscratch.bin -diff\n")
    assert first.count(gab.BEGIN) == 1 and "agents/*/a.jsonl merge=ayoai-ledger" in first
    assert gab.install(fake, None, info).startswith("unchanged")
    assert info.read_text(encoding="utf-8") == first

    # a line someone added after the block, then a changed release file
    info.write_text(first + "# after\nlater.bin -diff\n", encoding="utf-8")
    routes.write_text("agents/*/b.jsonl merge=ayoai-ledger\n", encoding="utf-8")
    assert gab.install(fake, None, info).startswith("updated")
    second = info.read_text(encoding="utf-8")
    assert second.startswith("# mine\nscratch.bin -diff\n")
    assert second.endswith("# after\nlater.bin -diff\n")
    assert second.count(gab.BEGIN) == 1 and second.count(gab.END) == 1
    assert "agents/*/b.jsonl" in second and "agents/*/a.jsonl" not in second


def test_a_block_with_no_end_marker_is_left_alone(tmp_path):
    fake, _routes = _fake_root(tmp_path, "agents/*/a.jsonl merge=ayoai-ledger\n")
    info = tmp_path / "info-attributes"
    info.write_text(f"{gab.BEGIN}\nagents/*/a.jsonl merge=union\n", encoding="utf-8")
    before = info.read_bytes()

    assert gab.install(fake, None, info).startswith("skipped")
    assert info.read_bytes() == before


def test_two_checkouts_that_both_append_a_board_features_row_merge_with_the_root_file(tmp_path):
    """Item 515's log, the same way: two appends at EOF from one base are not a conflict."""
    repo = make_repo(tmp_path / "repo", (ROOT / ".gitattributes").read_text(encoding="utf-8"))
    got = diverge_appends(repo, repo / "agents" / "a" / "board-triage-features.jsonl",
                          b'{"n":0}\n', b'{"n":0}\n{"n":1}\n', b'{"n":0}\n{"n":2}\n')
    assert got.returncode == 0, got.stdout + got.stderr
    assert (repo / "agents" / "a" / "board-triage-features.jsonl").read_bytes().splitlines() == [
        b'{"n":0}', b'{"n":1}', b'{"n":2}']


def test_a_world_inside_the_repo_gets_the_readings_route_and_one_outside_does_not(tmp_path):
    repo = tmp_path / "repo"
    assert gab.world_lines(repo, repo / ".mind-data" / "world") == [
        ".mind-data/world/readings/* merge=ayoai-ledger"]
    assert gab.world_lines(repo, tmp_path / "elsewhere" / "world") == []
    assert gab.world_lines(repo, repo) == []  # the repository itself is no world
    assert gab.world_lines(repo, repo / "my world") == []  # a space would split the route line


BURN_BASE = b'{"day":"2026-12-01","n":1}\n'
BURN_OURS = BURN_BASE + b'{"day":"2026-12-02","n":2}\n'
BURN_THEIRS = BURN_BASE + b'{"day":"2026-12-03","n":3}\n'
BURN_DAYS = ["2026-12-01", "2026-12-02", "2026-12-03"]


def test_an_in_repo_world_readings_ledger_merges_with_only_the_block(tmp_path):
    repo = make_repo(tmp_path / "repo")
    register_ledger_driver(repo)
    plant_routes(repo)
    world = repo / ".mind-data" / "world"
    assert gab.install(repo, world, info_file(repo)).startswith("updated")
    assert gab.install(repo, world, info_file(repo)).startswith("unchanged")  # the world route is in the block
    ledger = world / "readings" / "burn-meter.jsonl"

    res = diverge_appends(repo, ledger, BURN_BASE, BURN_OURS, BURN_THEIRS)

    assert res.returncode == 0, res.stdout + res.stderr
    # the driver may re-serialise a row, so read the rows, not their bytes
    rows = [json.loads(line) for line in ledger.read_bytes().splitlines()]
    assert sorted(r["day"] for r in rows) == BURN_DAYS


def test_the_same_merge_conflicts_when_the_world_route_is_absent(tmp_path):
    """Control for the test above: the release routes alone leave a world-side ledger unrouted."""
    repo = make_repo(tmp_path / "repo")
    register_ledger_driver(repo)
    plant_routes(repo)
    assert gab.install(repo, None, info_file(repo)).startswith("updated")
    ledger = repo / ".mind-data" / "world" / "readings" / "burn-meter.jsonl"

    res = diverge_appends(repo, ledger, BURN_BASE, BURN_OURS, BURN_THEIRS)

    assert res.returncode != 0, "the merge was clean with no route: the live test above is vacuous"


def test_the_installer_writes_the_block_and_is_quiet_when_it_is_current(tmp_path):
    repo = make_repo(tmp_path / "repo")
    scripts = repo / "core" / "scripts"
    scripts.mkdir(parents=True)
    (repo / "core" / "githooks").mkdir()
    for name in ("install-git-hooks.sh", "git_attributes_block.py"):
        shutil.copy(_SCRIPTS / name, scripts / name)
    plant_routes(repo)

    def run():
        return subprocess.run([BASH, str(scripts / "install-git-hooks.sh")], cwd=str(repo), env=ENV,
                              capture_output=True, text=True, timeout=120)

    first = run()
    assert first.returncode == 0, first.stderr
    assert "[git-attributes-block] updated" in first.stderr, first.stderr
    assert attr(repo, "merge", *RELEASE_ROUTES) == RELEASE_ROUTES
    written = info_file(repo).read_bytes()

    second = run()
    assert second.returncode == 0, second.stderr
    assert "[git-attributes-block] unchanged" in second.stderr, second.stderr
    assert info_file(repo).read_bytes() == written


def test_a_linked_worktree_shares_the_clones_info_attributes(tmp_path, monkeypatch):
    for key in [k for k in os.environ if k.startswith("GIT_")]:
        monkeypatch.delenv(key)
    repo = make_repo(tmp_path / "repo")
    (repo / "f.txt").write_text("x\n", encoding="utf-8")
    git(repo, "add", "-A")
    assert git(repo, "commit", "-qm", "base").returncode == 0
    wt = tmp_path / "wt"
    assert git(repo, "worktree", "add", "-q", "--detach", str(wt)).returncode == 0

    assert gab.info_attributes_path(repo).resolve() == info_file(repo).resolve()
    assert gab.info_attributes_path(wt).resolve() == info_file(repo).resolve()


def test_two_checkouts_that_both_append_an_alignment_features_row_merge_with_the_root_file(tmp_path):
    """Item 517's log, the same way: two appends at EOF from one base are not a conflict."""
    repo = make_repo(tmp_path / "repo", (ROOT / ".gitattributes").read_text(encoding="utf-8"))
    got = diverge_appends(repo, repo / "agents" / "a" / "program-alignment-features.jsonl",
                          b'{"n":0}\n', b'{"n":0}\n{"n":1}\n', b'{"n":0}\n{"n":2}\n')
    assert got.returncode == 0, got.stdout + got.stderr
    assert (repo / "agents" / "a" / "program-alignment-features.jsonl").read_bytes().splitlines() == [
        b'{"n":0}', b'{"n":1}', b'{"n":2}']


def test_two_checkouts_that_both_append_a_decision_rule_features_row_merge_with_the_root_file(tmp_path):
    """Item 542's log, the same way: two appends at EOF from one base are not a conflict."""
    repo = make_repo(tmp_path / "repo", (ROOT / ".gitattributes").read_text(encoding="utf-8"))
    got = diverge_appends(repo, repo / "agents" / "a" / "decision-rule-features.jsonl",
                          b'{"n":0}\n', b'{"n":0}\n{"n":1}\n', b'{"n":0}\n{"n":2}\n')
    assert got.returncode == 0, got.stdout + got.stderr
    assert (repo / "agents" / "a" / "decision-rule-features.jsonl").read_bytes().splitlines() == [
        b'{"n":0}', b'{"n":1}', b'{"n":2}']


def test_two_checkouts_that_both_append_a_fresh_eyes_signal_features_row_merge_with_the_root_file(tmp_path):
    """Item 556's log, the same way: two appends at EOF from one base are not a conflict."""
    repo = make_repo(tmp_path / "repo", (ROOT / ".gitattributes").read_text(encoding="utf-8"))
    got = diverge_appends(repo, repo / "agents" / "a" / "fresh-eyes-signal-features.jsonl",
                          b'{"n":0}\n', b'{"n":0}\n{"n":1}\n', b'{"n":0}\n{"n":2}\n')
    assert got.returncode == 0, got.stdout + got.stderr
    assert (repo / "agents" / "a" / "fresh-eyes-signal-features.jsonl").read_bytes().splitlines() == [
        b'{"n":0}', b'{"n":1}', b'{"n":2}']


def test_two_checkouts_that_both_append_a_fresh_eyes_code_features_row_merge_with_the_root_file(tmp_path):
    """Item 587's log, the same way: two appends at EOF from one base are not a conflict."""
    repo = make_repo(tmp_path / "repo", (ROOT / ".gitattributes").read_text(encoding="utf-8"))
    got = diverge_appends(repo, repo / "agents" / "a" / "fresh-eyes-code-features.jsonl",
                          b'{"n":0}\n', b'{"n":0}\n{"n":1}\n', b'{"n":0}\n{"n":2}\n')
    assert got.returncode == 0, got.stdout + got.stderr
    assert (repo / "agents" / "a" / "fresh-eyes-code-features.jsonl").read_bytes().splitlines() == [
        b'{"n":0}', b'{"n":1}', b'{"n":2}']
