"""Pins for repo-hygiene-sweep.py (, Phase A report-only).

Every behavioural test here corresponds to a defect the FIRST smoke run of the
script actually produced, not to a contract-ideal reading of the spec. Two of
them were caught only because the smoke run was checked against the filing
goal's own named example rather than against a count:

  * `origin/recover/orphan-chain-20260809` was classified a DELETION CANDIDATE.
    It is the exact branch the goal calls out as untouchable (load-bearing for
    open g-115-5637), and it survived the goal-status join because the join ran
    in the wrong direction -- goal-id-in-branch-name, when the branch name
    embeds no goal id at all and the link lives in the GOAL's text.

  * A branch literally named `origin` was a candidate. git abbreviates
    `refs/remotes/origin/HEAD` to the short name `origin`, which matches nothing
    in PROTECTED_BRANCHES.

The structural test at the bottom pins the Phase-A doctrine itself: this script
must contain no mutation path at all. That is deliberately a source-level
assertion rather than a behavioural one -- a behavioural test can only prove the
paths it exercises did not mutate, while the doctrine is that no such path
EXISTS to be reached.
"""
from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

# core/scripts/tests/<this> -> core/scripts. Derived from THIS file rather
# than by counting .parent hops up to a PROJECT_ROOT, which is the 
# bug class CLAUDE.md keeps an audit grep for.
SCRIPTS_DIR = Path(__file__).resolve().parent.parent
MODULE_PATH = SCRIPTS_DIR / "repo-hygiene-sweep.py"


def _load():
    spec = importlib.util.spec_from_file_location("repo_hygiene_sweep", MODULE_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


rhs = _load()
GIT = shutil.which("git") or "git"


# ------------------------------------------------- direction (b): the join ---

def test_branch_named_in_goal_text_catches_a_branch_with_no_goal_id():
    """The canonical incident. Verbatim from the filing goal's own example."""
    goal_text = ("live example: recover/orphan-chain-20260809 looks stale but is "
                 "load-bearing for open g-115-5637")
    assert rhs.branch_goal_refs("recover/orphan-chain-20260809", {"g-115-5637"}) == [], (
        "precondition: the branch name embeds NO goal id, so direction (a) "
        "cannot see it -- that is why direction (b) has to exist")
    assert rhs.branch_named_in_goal_text("recover/orphan-chain-20260809", goal_text)


def test_the_join_strips_the_origin_prefix_before_matching():
    """A goal writes the branch name, never the remote-qualified form.

    Matching only `origin/<name>` finds nothing and silently degrades direction
    (b) back to direction (a) -- which is the defect, wearing a passing test.
    """
    goal_text = "blocked on recover/orphan-chain-20260809 landing"
    assert rhs.branch_named_in_goal_text("origin/recover/orphan-chain-20260809",
                                         goal_text) == "recover/orphan-chain-20260809"


def test_a_short_or_generic_branch_name_does_not_match_prose():
    """Over-keeping is the safe direction, but not past the point of usefulness.

    `dev` appearing in 14MB of goal prose must not keep every branch forever.
    """
    goal_text = "the dev box is behind; see main for the fix"
    assert rhs.branch_named_in_goal_text("dev", goal_text) is None
    assert rhs.branch_named_in_goal_text("main", goal_text) is None


def test_the_join_returns_none_against_an_empty_index():
    assert rhs.branch_named_in_goal_text("recover/orphan-chain-20260809", "") is None


# ------------------------------------------------- direction (a): goal ids ---

def test_direction_a_matches_only_non_terminal_goals():
    """A goal id in the name is not enough -- that goal must still be open."""
    assert rhs.branch_goal_refs("feat/g-115-5637-thing", {"g-115-5637"}) == ["g-115-5637"]
    assert rhs.branch_goal_refs("feat/g-115-5637-thing", set()) == []
    assert rhs.branch_goal_refs("feat/g-115-5637-thing", {"g-115-9999"}) == []


def test_an_unknown_status_reads_as_non_terminal():
    """Fail-safe: a status this sweep has never heard of must NOT be terminal.

    NON_TERMINAL is a membership set rather than the complement of
    {completed, skipped} precisely so a new status defaults to untouchable.
    """
    assert "pending" in rhs.NON_TERMINAL
    assert "completed" not in rhs.NON_TERMINAL
    assert "some-future-status" not in rhs.NON_TERMINAL, (
        "a status not in the set is treated as TERMINAL by the loader's "
        "membership test, so adding a real new non-terminal status means "
        "adding it here -- this pin exists to make that requirement visible")


# ------------------------------------------------- the branch lane on git ----

@pytest.fixture()
def tiny_repo(tmp_path):
    """A real git repo with a real origin, so the lane runs against real refs."""
    origin = tmp_path / "origin.git"
    work = tmp_path / "work"
    subprocess.run([GIT, "init", "--bare", "-b", "main", str(origin)],
                   capture_output=True, check=True)
    subprocess.run([GIT, "init", "-b", "main", str(work)],
                   capture_output=True, check=True)
    for k, v in (("user.email", "t@t.t"), ("user.name", "t")):
        subprocess.run([GIT, "-C", str(work), "config", k, v],
                       capture_output=True, check=True)
    (work / "f.txt").write_text("1\n", encoding="utf-8")
    subprocess.run([GIT, "-C", str(work), "add", "-A"], capture_output=True, check=True)
    subprocess.run([GIT, "-C", str(work), "commit", "-m", "init"],
                   capture_output=True, check=True)
    subprocess.run([GIT, "-C", str(work), "remote", "add", "origin", str(origin)],
                   capture_output=True, check=True)
    subprocess.run([GIT, "-C", str(work), "push", "-u", "origin", "main"],
                   capture_output=True, check=True)
    subprocess.run([GIT, "-C", str(work), "remote", "set-head", "origin", "main"],
                   capture_output=True, check=True)
    return work


def test_origin_head_is_never_a_candidate(tiny_repo):
    """git abbreviates refs/remotes/origin/HEAD to the short name `origin`.

    That short name matches nothing in PROTECTED_BRANCHES, so the first build
    emitted a deletion candidate for a branch that does not exist. The skip test
    reads the FULL refname for this reason.
    """
    res = rhs.lane_branches(tiny_repo, set(), "", False, {})
    names = [c["branch"] for c in res["merged_candidates"]] + \
            [c["branch"] for c in res["unmerged_report"]]
    assert "origin" not in names, res
    assert not any(n.endswith("/HEAD") for n in names), res


def test_a_merged_branch_is_a_candidate_and_carries_its_tip_sha(tiny_repo):
    """The recovery handle is the point -- a candidate without a SHA is unsafe."""
    subprocess.run([GIT, "-C", str(tiny_repo), "branch", "spent"],
                   capture_output=True, check=True)
    res = rhs.lane_branches(tiny_repo, set(), "", False, {})
    hit = [c for c in res["merged_candidates"] if c["branch"] == "spent"]
    assert hit, res
    assert len(hit[0]["sha"]) == 40
    assert hit[0]["classifier"] == "ancestry"


def test_the_goal_join_removes_a_branch_from_the_candidate_list(tiny_repo):
    """Same repo, same branch, only the goal index differs. That is the control."""
    subprocess.run([GIT, "-C", str(tiny_repo), "branch",
                    "recover/orphan-chain-20260809"], capture_output=True, check=True)

    without = rhs.lane_branches(tiny_repo, set(), "", False, {})
    assert any(c["branch"] == "recover/orphan-chain-20260809"
               for c in without["merged_candidates"]), (
        "positive control: with NO goal index this branch IS a candidate -- if "
        "it is not, this test proves nothing about the join")

    with_join = rhs.lane_branches(
        tiny_repo, {"g-115-5637"},
        "load-bearing for open g-115-5637: recover/orphan-chain-20260809",
        True, {})
    assert not any(c["branch"] == "recover/orphan-chain-20260809"
                   for c in with_join["merged_candidates"])
    kept = [k for k in with_join["kept"]
            if k["branch"] == "recover/orphan-chain-20260809"]
    assert kept and kept[0]["join"] == "name-in-goal-text", with_join["kept"]


def test_an_unavailable_goal_index_keeps_goal_named_branches(tiny_repo):
    """Fail-safe: index down must not mean 'nothing is owned'."""
    subprocess.run([GIT, "-C", str(tiny_repo), "branch", "feat/g-115-5637-x"],
                   capture_output=True, check=True)
    res = rhs.lane_branches(tiny_repo, set(), "", False, {})
    assert not any(c["branch"] == "feat/g-115-5637-x"
                   for c in res["merged_candidates"])
    assert any(k["branch"] == "feat/g-115-5637-x" for k in res["kept"])


def test_user_namespace_and_backup_refs_are_never_candidates(tiny_repo):
    for name in ("zakcc/deterministic-driver", "backup/snapshot-20260806"):
        subprocess.run([GIT, "-C", str(tiny_repo), "branch", name],
                       capture_output=True, check=True)
    res = rhs.lane_branches(tiny_repo, set(), "", False, {})
    cands = [c["branch"] for c in res["merged_candidates"]]
    assert "zakcc/deterministic-driver" not in cands, res
    assert "backup/snapshot-20260806" not in cands, res


def test_gh_pr_state_merged_classifies_a_squash_merged_branch(tiny_repo):
    """Ancestry-UNMERGED + PR MERGED must still classify as merged.

    This is the measured squash-merge case (staging promote/v2.3.1 et al). The
    branch below is genuinely NOT an ancestor of main, so ancestry alone says
    unmerged -- exactly the shape that hid the residue.
    """
    subprocess.run([GIT, "-C", str(tiny_repo), "checkout", "-q", "-b", "squashed"],
                   capture_output=True, check=True)
    (tiny_repo / "g.txt").write_text("2\n", encoding="utf-8")
    subprocess.run([GIT, "-C", str(tiny_repo), "add", "-A"], capture_output=True, check=True)
    subprocess.run([GIT, "-C", str(tiny_repo), "commit", "-m", "diverge"],
                   capture_output=True, check=True)
    subprocess.run([GIT, "-C", str(tiny_repo), "checkout", "-q", "main"],
                   capture_output=True, check=True)

    plain = rhs.lane_branches(tiny_repo, set(), "", False, {})
    assert any(c["branch"] == "squashed" for c in plain["unmerged_report"]), (
        "positive control: without PR state this branch reads UNMERGED")

    heads = {"squashed": {"pr": 42, "merge_commit": "deadbeef", "merged_at": "x"}}
    withpr = rhs.lane_branches(tiny_repo, set(), "", False, heads)
    hit = [c for c in withpr["merged_candidates"] if c["branch"] == "squashed"]
    assert hit, withpr
    assert hit[0]["classifier"] == "gh-pr-state"
    assert hit[0]["pr"] == 42


def test_freshness_reports_tree_identity_not_only_counts(tiny_repo):
    """guard-1996: the counts lie on a protected-branch repo; the tree does not."""
    out = rhs.lane_freshness(tiny_repo)
    assert out["tree_identical"] is True, out
    assert out["behind"] == 0 and out["ahead"] == 0, out
    assert out["on_default"] is True and out["tree_compare_meaningful"] is True, out


def test_freshness_names_the_head_branch_and_voids_the_tree_test_off_default(tiny_repo):
    """A checkout parked on a feature branch is not a diverged checkout.

    Measured on the first full run: 20 of 59 repos reported ahead>0 with
    differing trees and were read as "genuinely diverged". AcceptTosLambda's
    `ahead=1 behind=2` was HEAD sitting on fix/g-335-1026-zip-cache-exclusions,
    one commit ahead of origin/master -- correct arithmetic, wrong question.
    Without `head_branch` the pair is uninterpretable and reads as divergence.
    """
    on_default = rhs.lane_freshness(tiny_repo)
    assert on_default["head_branch"] == on_default["base"], on_default

    subprocess.run([GIT, "-C", str(tiny_repo), "checkout", "-q", "-b", "feat/x"],
                   capture_output=True, check=True)
    (tiny_repo / "h.txt").write_text("3\n", encoding="utf-8")
    subprocess.run([GIT, "-C", str(tiny_repo), "add", "-A"], capture_output=True, check=True)
    subprocess.run([GIT, "-C", str(tiny_repo), "commit", "-m", "wip"],
                   capture_output=True, check=True)

    off = rhs.lane_freshness(tiny_repo)
    assert off["head_branch"] == "feat/x", off
    assert off["on_default"] is False, off
    assert off["ahead"] == 1, off
    assert off["tree_identical"] is False, off
    assert off["tree_compare_meaningful"] is False, (
        "the tree test must be VOIDED off the default branch -- reporting it as "
        "meaningful is what manufactured a 20-repo divergence finding")


# ----------------------------------------------- the Phase-A doctrine pin ----

# Each entry is the CODE shape of a mutation, not the English name of one. The
# first build of this pin used the bare token "--apply" and FAILED against the
# module's own docstring, which says "there is deliberately NO `--apply` flag" --
# a test that forbids a word cannot coexist with the documentation explaining
# why the word is forbidden. So these match argv-list fragments and argparse
# registrations, which prose does not contain.
MUTATING = (
    '"worktree", "remove"', '"branch", "-D"', '"branch", "-d"',
    '"push", "--delete"', '"stash", "drop"', '"stash", "clear"',
    '"reset", "--hard"', 'add_argument("--apply"',
)


def test_the_module_contains_no_mutation_path_at_all():
    """Phase A is report-only, and that is a property of the SOURCE.

    A behavioural test can only show the paths it exercised did not mutate. The
    doctrine is stronger: no such path exists to be reached, so there is nothing
    for a future `--apply` to accidentally enable. `worktree prune --dry-run` is
    the one prune verb present and it is explicitly the dry form.
    """
    src = MODULE_PATH.read_text(encoding="utf-8")
    for verb in MUTATING:
        assert verb not in src, (
            "repo-hygiene-sweep.py is Phase-A report-only and must contain no "
            "mutation path; found %r" % verb)
    assert "worktree\", \"prune\", \"--dry-run\"" in src or \
           '"prune", "--dry-run"' in src, (
        "the worktree lane must use the DRY form -- a bare prune here would "
        "delete worktree admin state before daemon-orphan-sweep.sh has run")


# --------------------------------------- lane_stash enrichment () -

def _make_stash(repo, message, file_paths=(), untracked=()):
    """`file_paths`: track, modify, stage, then stash (the tracked half).
    `untracked`: new files left UNSTAGED, stashed via --include-untracked so
    they live ONLY in the ^3 parent — the case `git stash show` cannot see."""
    for p in file_paths:
        (repo / p).write_text("v1\n", encoding="utf-8")
        subprocess.run([GIT, "-C", str(repo), "add", str(p)],
                       capture_output=True, check=True)
        (repo / p).write_text("v2-modified\n", encoding="utf-8")
        subprocess.run([GIT, "-C", str(repo), "add", str(p)],
                       capture_output=True, check=True)
    for p in untracked:
        (repo / p).write_text("untracked-content\n", encoding="utf-8")
    if untracked:
        subprocess.run([GIT, "-C", str(repo), "stash", "push",
                        "--include-untracked", "-m", message],
                       capture_output=True, check=True)
    else:
        subprocess.run([GIT, "-C", str(repo), "stash", "push", "-m", message],
                       capture_output=True, check=True)


def test_lane_stash_flags_live_store_intersection(tiny_repo):
    """The detection field: a stash touching a governed store must be
    flagged, and one touching nothing governed must not be."""
    (tiny_repo / "world").mkdir(exist_ok=True)
    _make_stash(tiny_repo, "partner wip",
                file_paths=("world/aspirations.jsonl",))
    _make_stash(tiny_repo, "notes wip", file_paths=("notes.md",))

    # `git stash list` %s is the FULL commit subject — git prefixes the -m
    # text with "On <branch>: ", so match by substring.
    entries = rhs.lane_stash(tiny_repo)
    assert len(entries) == 2, entries
    by_msg = {e["message"]: e for e in entries}
    partner = [e for m, e in by_msg.items() if "partner wip" in m]
    notes = [e for m, e in by_msg.items() if "notes wip" in m]
    assert len(partner) == 1 and len(notes) == 1, entries
    assert partner[0]["intersects_live_stores"] is True, entries
    assert notes[0]["intersects_live_stores"] is False, entries
    for e in entries:
        assert len(e["sha"]) == 40, "the sha is the recovery handle"
        assert e["age_days"] == 0, "a just-made stash is 0 days old"
        assert e["stale_or_provisioning"] is False, entries


def test_lane_stash_flags_provisioning_label_despite_young_age(tiny_repo):
    """Age OR label: a fresh stash labelled clone-sanitize is already the
    orphan class -- recovery from it would be mis-attribution."""
    (tiny_repo / "world").mkdir(exist_ok=True)
    _make_stash(tiny_repo, "clone-sanitize: donor in-flight state",
                file_paths=("world/changelog.jsonl",))
    entry = rhs.lane_stash(tiny_repo)[0]
    assert entry["age_days"] == 0, entry
    assert entry["stale_or_provisioning"] is True, entry
    assert entry["intersects_live_stores"] is True, entry


def test_lane_stash_untracked_only_overlap_reads_not_intersecting(tiny_repo):
    """`git stash show` is tracked-only. An untracked-only stash on a store
    path reads intersects=False here -- the safe direction for a report
    lane (iteration-commit filters the same tracked-only set)."""
    (tiny_repo / "team-state" / "agents").mkdir(parents=True, exist_ok=True)
    _make_stash(tiny_repo, "untracked residue",
                untracked=("team-state/agents/alpha.yaml",))
    entry = rhs.lane_stash(tiny_repo)[0]
    assert entry["intersects_live_stores"] is False, entry


def test_lane_stash_empty_when_no_stashes(tiny_repo):
    assert rhs.lane_stash(tiny_repo) == []


def test_fetch_uses_prune_because_a_plain_fetch_leaves_ghosts():
    """rb-7719: plain fetch leaves deleted-branch tracking refs behind."""
    src = MODULE_PATH.read_text(encoding="utf-8")
    assert '"fetch", "--prune"' in src, (
        "a plain fetch re-discovers already-deleted branches as work")


def test_cli_refuses_an_apply_flag():
    """Behavioural, not a --help grep.

    Grepping --help for the string fails against the docstring that EXPLAINS the
    absence (RawDescriptionHelpFormatter prints it verbatim). Asserting argparse
    REJECTS the flag is both immune to that and a stronger claim: it proves the
    flag is unroutable, not merely undocumented.
    """
    rc = subprocess.run([sys.executable, str(MODULE_PATH), "--apply"],
                        capture_output=True, text=True, timeout=60)
    assert rc.returncode != 0, (
        "--apply must be REFUSED by argparse, not silently accepted")
    assert "unrecognized arguments" in (rc.stderr or ""), rc.stderr

# ---------------------------- : the owner inversion and the totals ---

def _clone(tmp_path, name, **remotes):
    """A real, empty git repo carrying only remote URLs: nothing is fetched."""
    repo = tmp_path / name
    repo.mkdir()
    subprocess.run([GIT, "init", "-q", str(repo)], check=True)
    for remote, url in remotes.items():
        subprocess.run([GIT, "-C", str(repo), "remote", "add", remote, url],
                       check=True)
    return repo


def test_repo_owner_reads_no_owner_out_of_a_mirror_path(tmp_path):
    """The incident. `mirror:/srv/pool/Mind.git` was read as owner `pool`, so every
    fleet repo (64 of 65) compared unequal and was classed third-party."""
    repo = _clone(tmp_path, "mind", origin="mirror:/srv/pool/Mind.git")
    assert rhs.repo_owner(repo) is None


def test_repo_owner_falls_through_a_mirror_origin_to_the_forge_remote(tmp_path):
    repo = _clone(tmp_path, "mind", origin="mirror:/srv/pool/Mind.git",
                  github="https://forge.example/fleetacct/Mind.git")
    assert rhs.repo_owner(repo) == "fleetacct"


@pytest.mark.parametrize("url", [
    "https://forge.example/fleetacct/Thing.git",
    "https://forge.example/fleetacct/Thing",
    "git@forge.example:fleetacct/Thing.git",
    "ssh://git@forge.example/fleetacct/Thing.git",
])
def test_repo_owner_positive_controls_for_the_forge_forms(tmp_path, url):
    assert rhs.repo_owner(_clone(tmp_path, "thing", origin=url)) == "fleetacct"


@pytest.mark.parametrize("url", [
    "/srv/pool/Mind.git",
    "file:///srv/pool/Mind.git",
    "git@mirror:/srv/pool/Mind.git",
    "git@host:a/b/c.git",
])
def test_repo_owner_refuses_a_path_that_is_not_owner_slash_repo(tmp_path, url):
    assert rhs.repo_owner(_clone(tmp_path, "mind", origin=url)) is None


FLEET = "https://forge.example/fleetacct/%s.git"
PR_NEW = {"number": 1, "title": "new", "updatedAt": "2026-12-13T10:00:00Z",
          "isDraft": False, "headRefName": "a"}
PR_OLD = {"number": 2, "title": "old", "updatedAt": "2026-11-01T10:00:00Z",
          "isDraft": True, "headRefName": "b"}
ESTATE = [("svc", {"origin": FLEET % "Svc"}),
          ("svc-second-checkout", {"origin": FLEET % "Svc"}),
          ("upstream", {"origin": "https://forge.example/otherorg/Up.git"})]
ESTATE_PRS = {"svc": [PR_NEW, PR_OLD], "svc-second-checkout": [PR_NEW, PR_OLD],
              "upstream": [dict(PR_OLD, number=7)]}


def _run_main(monkeypatch, capsys, tmp_path, root_remotes, argv, out=True):
    """main() over real clones; every lane but the owner parse is stubbed."""
    import types
    root = _clone(tmp_path, "root", **root_remotes)
    repos = [_clone(tmp_path, name, **remotes) for name, remotes in ESTATE]
    monkeypatch.setitem(sys.modules, "_paths", types.SimpleNamespace(
        PROJECT_ROOT=str(root), WORLD_DIR=str(tmp_path / "world")))
    monkeypatch.setattr(rhs, "enumerate_repos", lambda root: (list(repos), None))
    monkeypatch.setattr(rhs, "load_open_goal_ids", lambda root: (set(), "", None))
    monkeypatch.setattr(rhs, "_gh_merged_heads", lambda repo: (set(), False, None))
    monkeypatch.setattr(rhs, "lane_worktree", lambda repo: {"prunable": []})
    monkeypatch.setattr(rhs, "lane_branches", lambda *a, **k: {
        "merged_candidates": [], "unmerged_report": [], "kept": []})
    monkeypatch.setattr(rhs, "lane_stash", lambda repo: [])
    monkeypatch.setattr(rhs, "lane_freshness", lambda repo: {})
    monkeypatch.setattr(rhs, "lane_junk", lambda repo: [])
    monkeypatch.setattr(
        rhs, "lane_open_prs",
        lambda repo, stale_days=14: (list(ESTATE_PRS[repo.name]), False, None))
    out_args = ["--out", str(tmp_path / "report.jsonl")] if out else []
    rc = rhs.main(["--no-fetch", *out_args, *argv])
    return rc, capsys.readouterr().out


def test_main_counts_the_fleet_when_the_mind_origin_is_a_mirror(
        monkeypatch, capsys, tmp_path):
    """Known answer: 2 fleet PRs (one remote, two clones), 1 of them stale, one
    upstream clone held out. The unfixed script answered home_owner `pool`, three
    third-party repos and open_prs 0."""
    rc, out = _run_main(
        monkeypatch, capsys, tmp_path,
        {"origin": "mirror:/srv/pool/Mind.git", "github": FLEET % "Mind"},
        ["--json", "--date", "2026-12-14"])
    summary = json.loads(out)
    assert rc == 0
    assert summary["home_owner"] == "fleetacct"
    assert summary["third_party"] == ["upstream"]
    assert summary["totals"]["open_prs"] == 2
    assert summary["totals"]["open_prs_stale"] == 1
    assert summary["warnings"] == []


def test_main_takes_the_plurality_owner_when_the_mind_repo_names_none(
        monkeypatch, capsys, tmp_path):
    rc, out = _run_main(monkeypatch, capsys, tmp_path,
                        {"origin": "mirror:/srv/pool/Mind.git"},
                        ["--json", "--date", "2026-12-14"])
    summary = json.loads(out)
    assert summary["home_owner"] == "fleetacct"
    assert summary["home_owner_source"].startswith("plurality")
    assert summary["third_party"] == ["upstream"]


def test_main_says_so_when_most_of_the_estate_reads_third_party(
        monkeypatch, capsys, tmp_path):
    """An inversion must be loud: the old one printed open_prs 0 for months."""
    rc, out = _run_main(monkeypatch, capsys, tmp_path,
                        {"origin": "https://forge.example/someoneelse/Mind.git"},
                        ["--date", "2026-12-14"])
    assert "WARNING: 3 of 3 repos read third-party" in out


def test_main_reports_no_stale_count_without_a_report_date(
        monkeypatch, capsys, tmp_path):
    rc, out = _run_main(monkeypatch, capsys, tmp_path, {"origin": FLEET % "Mind"},
                        ["--json"])
    assert json.loads(out)["totals"]["open_prs_stale"] is None


def test_the_default_report_file_carries_the_box_name(monkeypatch, capsys, tmp_path):
    """A report holds one box's clones, so two boxes must not share one file name:
    the date-only default made every box write one key of the store they share."""
    import types

    monkeypatch.setitem(sys.modules, "cold_snapshot",
                        types.SimpleNamespace(box_name=lambda: "Rack-Box.07"))
    rc, _ = _run_main(monkeypatch, capsys, tmp_path, {"origin": FLEET % "Mind"},
                      ["--json", "--date", "2026-12-14"], out=False)
    reports = sorted(p.name for p in (tmp_path / "world" / "audit-reports").iterdir())
    assert rc == 0
    assert reports == ["repo-hygiene-2026-12-14-rack-box.07.jsonl"]


# ---------------------------------- : the list cap names truncated repos

def _write_fake_gh(tmp_path, open_rows, merged_rows=None):
    """A fake `gh` whose `pr list` emits exactly the given rows.

    It records every argv it saw and refuses anything that is not a `pr list`
    shape, so a test can prove the cap warning comes from the row count and not
    from some other call.
    """
    if merged_rows is None:
        merged_rows = []
    # The rows live in data FILES, not inline: a 100-row JSON blob exceeds the
    # shell's max single-argument length ("File name too long" on cat '<huge>'),
    # so an inline payload silently returned zero rows and the cap test proved
    # nothing.
    (tmp_path / "fake-gh-open.json").write_text(json.dumps(open_rows),
                                                encoding="utf-8")
    (tmp_path / "fake-gh-merged.json").write_text(json.dumps(merged_rows),
                                                  encoding="utf-8")
    gh = tmp_path / "gh"
    gh.write_text(
        "#!/bin/sh\n"
        "echo \"$@\" >> \"$FAKE_GH_LOG\"\n"
        "if [ \"$1\" = pr ] && [ \"$2\" = list ]; then\n"
        "  if [ \"$3\" = --state ] && [ \"$4\" = open ]; then\n"
        "    cat \"$FAKE_GH_DIR/fake-gh-open.json\"\n"
        "  elif [ \"$3\" = --state ] && [ \"$4\" = merged ]; then\n"
        "    cat \"$FAKE_GH_DIR/fake-gh-merged.json\"\n"
        "  fi\n"
        "  exit 0\n"
        "fi\n"
        "echo 'fake-gh: unexpected call' >&2\n"
        "exit 1\n",
        encoding="utf-8")
    gh.chmod(0o755)
    return gh


def _run_main_with_fake_gh(monkeypatch, capsys, tmp_path, open_rows, merged_rows=None):
    """main() over one fleet clone, with a fake gh at the FRONT of PATH.

    Returns (rc, stdout, fake-gh argv log) so a test can pin both the warning
    and the command shape that produced it.
    """
    import types
    root = _clone(tmp_path, "root", origin=FLEET % "Mind")
    repo = _clone(tmp_path, "svc", origin=FLEET % "Svc")
    monkeypatch.setitem(sys.modules, "_paths", types.SimpleNamespace(
        PROJECT_ROOT=str(root), WORLD_DIR=str(tmp_path / "world")))
    monkeypatch.setattr(rhs, "enumerate_repos", lambda root: (list([repo]), None))
    monkeypatch.setattr(rhs, "load_open_goal_ids", lambda root: (set(), "", None))
    monkeypatch.setattr(rhs, "lane_worktree", lambda repo: {"prunable": []})
    monkeypatch.setattr(rhs, "lane_branches", lambda *a, **k: {
        "merged_candidates": [], "unmerged_report": [], "kept": []})
    monkeypatch.setattr(rhs, "lane_stash", lambda repo: [])
    monkeypatch.setattr(rhs, "lane_freshness", lambda repo: {})
    monkeypatch.setattr(rhs, "lane_junk", lambda repo: [])

    gh = _write_fake_gh(tmp_path, open_rows, merged_rows)
    gh_log = tmp_path / "fake-gh-argv.log"
    gh_log.touch()
    # The lane checks shutil.which("gh") AND runs GH; the module-level GH was
    # computed at import from the real PATH, so point it at the fake AND put the
    # fake's dir at the front of PATH so which() resolves to it too.
    monkeypatch.setattr(rhs, "GH", str(gh))
    monkeypatch.setenv("PATH", "%s:%s" % (tmp_path, os.environ["PATH"]))
    monkeypatch.setenv("FAKE_GH_LOG", str(gh_log))
    monkeypatch.setenv("FAKE_GH_DIR", str(tmp_path))
    rc = rhs.main(["--no-fetch", "--json", "--date", "2026-12-14",
                   "--out", str(tmp_path / "report.jsonl")])
    return rc, capsys.readouterr().out, gh_log.read_text(encoding="utf-8")


def test_a_repo_at_the_list_cap_is_named_in_the_warnings(monkeypatch, capsys, tmp_path):
    """The  defect: a `gh pr list --limit 100` repo returns exactly the
    cap and the rows past it -- the OLDEST open PRs -- are silently dropped. The
    summary must name that repo, not let the under-count pass as complete.
    """
    rows = [{"number": n, "title": "t%d" % n, "updatedAt": "2026-12-13T10:00:00Z",
             "isDraft": False, "headRefName": "b%d" % n}
            for n in range(rhs.PR_LIST_LIMIT)]
    assert len(rows) == rhs.PR_LIST_LIMIT
    rc, out, _ = _run_main_with_fake_gh(monkeypatch, capsys, tmp_path, rows)
    summary = json.loads(out)
    assert rc == 0
    hits = [w for w in summary["warnings"] if "svc" in w]
    assert hits, summary["warnings"]
    assert "open-PR list hit the %d-row cap" % rhs.PR_LIST_LIMIT in hits[0], hits


def test_a_repo_below_the_cap_is_not_warned_about(monkeypatch, capsys, tmp_path):
    """Control: the same path with fewer rows than the cap emits NO cap warning,
    so the test above is proving the threshold, not the mere presence of text.
    """
    rows = [{"number": n, "title": "t%d" % n, "updatedAt": "2026-12-13T10:00:00Z",
             "isDraft": False, "headRefName": "b%d" % n}
            for n in range(rhs.PR_LIST_LIMIT - 1)]
    rc, out, _ = _run_main_with_fake_gh(monkeypatch, capsys, tmp_path, rows)
    summary = json.loads(out)
    assert rc == 0
    assert not [w for w in summary["warnings"] if "cap" in w], summary["warnings"]


def test_a_merged_list_at_the_cap_is_named_too(monkeypatch, capsys, tmp_path):
    """The merged-PR lane carries the same --limit 100 and the same silent-drop
    shape, so it must warn too (g-306-792).
    """
    open_rows = [{"number": 1, "title": "new", "updatedAt": "2026-12-13T10:00:00Z",
                  "isDraft": False, "headRefName": "a"}]
    merged_rows = [{"number": n, "headRefName": "m%d" % n,
                    "mergeCommit": {"oid": "x" * 40}, "mergedAt": "2026-12-01T00:00:00Z"}
                   for n in range(rhs.PR_LIST_LIMIT)]
    rc, out, _ = _run_main_with_fake_gh(monkeypatch, capsys, tmp_path,
                                        open_rows, merged_rows)
    summary = json.loads(out)
    assert rc == 0
    hits = [w for w in summary["warnings"] if "merged-PR list hit the" in w]
    assert hits, summary["warnings"]
    assert "svc" in hits[0], hits


def test_the_cap_warning_names_the_row_count_in_the_command(monkeypatch, capsys, tmp_path):
    """The fake gh's own argv log pins the shape that produced the warning: the
    lanes must ask gh for --limit PR_LIST_LIMIT, so the cap detection and the
    command are one thing, not two.
    """
    rows = [{"number": n, "title": "t%d" % n, "updatedAt": "2026-12-13T10:00:00Z",
             "isDraft": False, "headRefName": "b%d" % n}
            for n in range(rhs.PR_LIST_LIMIT)]
    rc, out, argv_log = _run_main_with_fake_gh(monkeypatch, capsys, tmp_path, rows)
    assert rc == 0
    assert any("--state open --limit %d" % rhs.PR_LIST_LIMIT in line
               for line in argv_log.splitlines()), argv_log
