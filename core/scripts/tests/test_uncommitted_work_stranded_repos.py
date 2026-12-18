"""Cross-repo stranding half of the uncommitted-work gate (owner directive
2026-08-19, after g-115-6784 / g-115-6785: two goals in one six-hour window
closed 'completed' with product-repo commits stranded on unmerged branches).

BUILT ON THE FAILING SIDE, like test_uncommitted_work_delivery.py: before this
existed the gate scanned ONE repo (the framework repo), so every assertion
about a clean single repo would have passed against the defect. Each blocking
test here constructs the exact stranded state the two incidents occupied — a
delivery repo whose fresh commit is reachable from a side branch and absent
from origin's default — and asserts the close REFUSES.

The stale-origin case is the one that matters most and is easiest to get
wrong in the other direction: a PR merged remotely five minutes ago is not in
the local origin/<default> ref until a fetch, and blocking on that would
punish precisely the merge-then-close flow we want. The gate must fetch ONCE
on the failing path and then pass.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(SCRIPTS / "gates"))

from gates.uncommitted_work import (  # noqa: E402
    _delivery_repo_roots,
    evaluate,
    get_stranded_repos,
)


def _git(repo: Path, *args: str) -> str:
    r = subprocess.run(["git", "-C", str(repo), *args],
                       capture_output=True, text=True)
    assert r.returncode == 0, f"git {' '.join(args)} failed: {r.stderr}"
    return r.stdout.strip()


def _mk_origin_and_clone(tmp_path: Path, name: str) -> Path:
    origin = tmp_path / f"{name}-origin.git"
    subprocess.run(["git", "init", "--bare", "-b", "master", str(origin)],
                   capture_output=True, check=True)
    clone = tmp_path / name
    seed = tmp_path / f"{name}-seed"
    subprocess.run(["git", "init", "-b", "master", str(seed)],
                   capture_output=True, check=True)
    _git(seed, "config", "user.email", "t@t"); _git(seed, "config", "user.name", "t")
    (seed / "app.py").write_text("v1\n")
    _git(seed, "add", "-A"); _git(seed, "commit", "-m", "seed")
    _git(seed, "remote", "add", "origin", str(origin))
    _git(seed, "push", "-q", "origin", "master")
    subprocess.run(["git", "clone", "-q", str(origin), str(clone)],
                   capture_output=True, check=True)
    _git(clone, "config", "user.email", "t@t"); _git(clone, "config", "user.name", "t")
    return clone


def _world_with_manifest(tmp_path: Path, roots: list[str],
                         owners: list[str] | None = None) -> Path:
    world = tmp_path / "world"
    world.mkdir(exist_ok=True)
    lines = "\n".join(f'  - "{r}"' for r in roots)
    text = f"# test manifest\nroots:\n{lines}\n"
    if owners is not None:
        text += "owners:\n" + "".join(f'  - "{o}"\n' for o in owners)
    (world / "delivery-repos.yaml").write_text(text)
    return world


@pytest.fixture
def framework_repo(tmp_path):
    """A trivially clean repo standing in for the framework repo, so the
    framework half of evaluate() stays silent and the cross-repo half is the
    only variable."""
    repo = tmp_path / "framework"
    subprocess.run(["git", "init", "-b", "master", str(repo)],
                   capture_output=True, check=True)
    _git(repo, "config", "user.email", "t@t"); _git(repo, "config", "user.name", "t")
    (repo / "README.md").write_text("x\n")
    _git(repo, "add", "-A"); _git(repo, "commit", "-m", "seed")
    return repo


def test_override_row_records_which_half_it_waived(tmp_path, framework_repo):
    """ / guard-5593: a stranded-commit-only waiver must say so on the
    ledger row (dirty_files alone is [] there), with the blocking commit named."""
    import json
    clone = _mk_origin_and_clone(tmp_path, "product")
    _git(clone, "checkout", "-q", "-b", "feature")
    (clone / "app.py").write_text("v2 stranded\n")
    _git(clone, "add", "-A"); _git(clone, "commit", "-m", "fix(g-test-halves): stranded")
    sha = _git(clone, "rev-parse", "HEAD")
    _git(clone, "push", "-q", "-u", "origin", "feature")
    _git(clone, "checkout", "-q", "master")
    world = _world_with_manifest(tmp_path, [str(clone)])
    res = evaluate(goal_id="g-test-halves", override="never-lands: a test waiver",
                   repo_path=framework_repo, world_dir=world)
    assert res["would_block"] is False
    row = json.loads((world / "uncommitted-work-overrides.jsonl").read_text().splitlines()[-1])
    assert row["would_block_halves"] == {"dirty": False, "delivery": False, "stranded": True}, row
    assert row["dirty_files"] == []
    assert any(b.endswith(sha) for b in row["blocking_commits"]), row


def test_fresh_commit_on_an_unmerged_branch_blocks_the_close(tmp_path, framework_repo):
    """THE INCIDENT SHAPE: committed, pushed to a side branch, PR never merged.
    Reachable from origin/side, absent from origin/master -> the close refuses.

    The commit message names the closing goal because that is the fleet's
    production commit shape (`fix(g-350-194): ...` — all 26 live stranded
    commits measured 2026-08-20 carry it), and since g-115-6851 attribution is
    what separates THIS goal's stranding (blocks, here) from a teammate's open
    PR (reports, next test). The fixture previously wrote an anonymous
    "stranded work" subject, which no production commit resembles."""
    clone = _mk_origin_and_clone(tmp_path, "product")
    _git(clone, "checkout", "-q", "-b", "feature")
    (clone / "app.py").write_text("v2 stranded\n")
    _git(clone, "add", "-A"); _git(clone, "commit", "-m", "fix(g-test-1): stranded work")
    _git(clone, "push", "-q", "-u", "origin", "feature")
    _git(clone, "checkout", "-q", "master")  # tree clean, nothing dirty

    world = _world_with_manifest(tmp_path, [str(clone)])
    res = evaluate(goal_id="g-test-1", override=None,
                   repo_path=framework_repo, world_dir=world)
    assert res["stranded_would_block"] is True
    assert res["would_block"] is True
    assert res["stranded_repos"][0]["stranded_commits"], res["stranded_repos"]


def test_another_goals_open_pr_does_not_block_this_close(tmp_path, framework_repo):
    """: the SAME stranding, attributed to a DIFFERENT goal, must
    report without vetoing.

    Measured 2026-08-20 (alpha worker, cc-08): the un-attributed predicate
    blocked 10 of 10 delivery repos on 26 commits, every one a teammate's open
    PR from 4-34h earlier. A gate that refuses every close fleet-wide has no
    discriminating power left (guard-2273) and trains an override reflex.

    This is the released direction and it is the half a revert would silently
    restore, so it is pinned here rather than left to the live tree."""
    clone = _mk_origin_and_clone(tmp_path, "product")
    _git(clone, "checkout", "-q", "-b", "feature")
    (clone / "app.py").write_text("v2 someone else's work\n")
    _git(clone, "add", "-A"); _git(clone, "commit", "-m", "fix(g-other-42): their work")
    _git(clone, "push", "-q", "-u", "origin", "feature")
    _git(clone, "checkout", "-q", "master")

    world = _world_with_manifest(tmp_path, [str(clone)])
    res = evaluate(goal_id="g-test-1b", override=None,
                   repo_path=framework_repo, world_dir=world)
    assert res["stranded_would_block"] is False, res["stranded_repos"]
    # Released, NOT invisible — a stranding that stops blocking silently is
    # indistinguishable from a deleted gate.
    assert res["stranded_repos"][0]["unattributed_unmerged"], res["stranded_repos"]

    # A PROSE MENTION of the closing goal is not authorship. Attribution reads
    # the conventional-commit SCOPE `(g-...)`, matching the sweep's needle; a
    # bare substring would re-block here on someone else's commit merely
    # referring to this goal.
    _git(clone, "checkout", "-q", "feature")
    (clone / "app.py").write_text("v3 still theirs\n")
    _git(clone, "add", "-A")
    _git(clone, "commit", "-m", "fix(g-other-42): their work, supersedes g-test-1b")
    _git(clone, "push", "-q", "origin", "feature")
    _git(clone, "checkout", "-q", "master")
    res2 = evaluate(goal_id="g-test-1b", override=None,
                    repo_path=framework_repo, world_dir=world)
    assert res2["stranded_would_block"] is False, res2["stranded_repos"]


def test_local_only_commit_blocks_regardless_of_attribution(tmp_path, framework_repo):
    """The attribution carve-out must NOT reach commits no remote ref contains.

    Only this box can deliver those, so they block whoever made them — the
    load-bearing half of g-115-6851's verification ("a fix that merely stops
    blocking is indistinguishable from deleting the gate"). Same commit,
    both sides of the push: blocks before, reports after."""
    clone = _mk_origin_and_clone(tmp_path, "product")
    (clone / "app.py").write_text("v2 local only\n")
    _git(clone, "add", "-A")
    _git(clone, "commit", "-m", "an anonymous subject naming no goal at all")

    world = _world_with_manifest(tmp_path, [str(clone)])
    res = evaluate(goal_id="g-test-1c", override=None,
                   repo_path=framework_repo, world_dir=world)
    assert res["stranded_would_block"] is True, res["stranded_repos"]

    # Push it: now a remote ref carries it, so it becomes another goal's
    # open-PR shape and releases.
    _git(clone, "push", "-q", "-u", "origin", "HEAD:refs/heads/side")
    res2 = evaluate(goal_id="g-test-1c", override=None,
                    repo_path=framework_repo, world_dir=world)
    assert res2["stranded_would_block"] is False, res2["stranded_repos"]


def test_unpushed_local_commit_blocks_the_close(tmp_path, framework_repo):
    """Committed and never pushed anywhere: the  shape, product edition."""
    clone = _mk_origin_and_clone(tmp_path, "product")
    (clone / "app.py").write_text("v2 local only\n")
    _git(clone, "add", "-A"); _git(clone, "commit", "-m", "never pushed")

    world = _world_with_manifest(tmp_path, [str(clone)])
    res = evaluate(goal_id="g-test-2", override=None,
                   repo_path=framework_repo, world_dir=world)
    assert res["stranded_would_block"] is True


def test_dirty_tracked_product_file_blocks_but_untracked_noise_does_not(tmp_path, framework_repo):
    """Product repos carry build junk; only TRACKED modifications block."""
    clone = _mk_origin_and_clone(tmp_path, "product")
    (clone / "build-junk.tmp").write_text("noise\n")          # untracked
    world = _world_with_manifest(tmp_path, [str(clone)])
    res = evaluate(goal_id="g-test-3a", override=None,
                   repo_path=framework_repo, world_dir=world)
    assert res["stranded_would_block"] is False, res["stranded_repos"]

    (clone / "app.py").write_text("uncommitted edit\n")        # tracked, dirty
    res = evaluate(goal_id="g-test-3b", override=None,
                   repo_path=framework_repo, world_dir=world)
    assert res["stranded_would_block"] is True


def test_merged_work_passes_even_when_the_local_default_ref_is_stale(tmp_path, framework_repo):
    """The false-block this design guards against: work merged to origin's
    default REMOTELY (as gh pr merge does), local origin/master not yet
    fetched. The gate must refresh once on the failing path and PASS."""
    clone = _mk_origin_and_clone(tmp_path, "product")
    _git(clone, "checkout", "-q", "-b", "feature")
    (clone / "app.py").write_text("v2 merged remotely\n")
    _git(clone, "add", "-A"); _git(clone, "commit", "-m", "work")
    _git(clone, "push", "-q", "-u", "origin", "feature")
    _git(clone, "checkout", "-q", "master")

    # Merge feature -> master REMOTELY via a second clone (stands in for the
    # GitHub merge button); THIS clone's origin/master ref stays stale.
    other = tmp_path / "merger"
    subprocess.run(["git", "clone", "-q", _git(clone, "remote", "get-url", "origin"),
                    str(other)], capture_output=True, check=True)
    _git(other, "config", "user.email", "t@t"); _git(other, "config", "user.name", "t")
    _git(other, "merge", "--no-edit", "-q", "origin/feature")
    _git(other, "push", "-q", "origin", "master")

    world = _world_with_manifest(tmp_path, [str(clone)])
    res = evaluate(goal_id="g-test-4", override=None,
                   repo_path=framework_repo, world_dir=world)
    assert res["stranded_would_block"] is False, (
        "a remotely-merged PR must not read as stranded after the "
        f"failing-path refresh: {res['stranded_repos']}")


def test_old_stranding_reports_but_does_not_veto(tmp_path, framework_repo):
    """A crusty months-old branch must not block every close forever — it is
    reported (visibility) without a veto (age bound)."""
    clone = _mk_origin_and_clone(tmp_path, "product")
    _git(clone, "checkout", "-q", "-b", "ancient")
    (clone / "app.py").write_text("old stranded\n")
    _git(clone, "add", "-A")
    env_date = "2020-01-01T00:00:00"
    subprocess.run(["git", "-C", str(clone), "-c", f"user.email=t@t",
                    "-c", "user.name=t", "commit", "-m", "ancient",
                    "--date", env_date],
                   capture_output=True, check=True,
                   env={**__import__("os").environ,
                        "GIT_COMMITTER_DATE": env_date})
    _git(clone, "checkout", "-q", "master")

    world = _world_with_manifest(tmp_path, [str(clone)])
    res = evaluate(goal_id="g-test-5", override=None,
                   repo_path=framework_repo, world_dir=world)
    assert res["stranded_would_block"] is False
    assert res["stranded_repos"] and \
        res["stranded_repos"][0]["stale_stranded_commits"]


def test_override_bypasses_and_no_manifest_disables(tmp_path, framework_repo):
    clone = _mk_origin_and_clone(tmp_path, "product")
    (clone / "app.py").write_text("dirty\n")

    # No manifest -> feature off, exactly as portable as before.
    world_empty = tmp_path / "world-empty"; world_empty.mkdir()
    res = evaluate(goal_id="g-test-6a", override=None,
                   repo_path=framework_repo, world_dir=world_empty)
    assert res["stranded_repos"] == [] and res["would_block"] is False

    # Manifest + override -> reported, audited, not blocking.
    world = _world_with_manifest(tmp_path, [str(clone)])
    res = evaluate(goal_id="g-test-6b", override="PR #999 open, close approved",
                   repo_path=framework_repo, world_dir=world)
    assert res["stranded_would_block"] is True   # the STATE is still stranded
    assert res["would_block"] is False           # the OVERRIDE carries the close
    ledger = (world / "uncommitted-work-overrides.jsonl").read_text()
    assert "g-test-6b" in ledger


def test_manifest_glob_expansion_skips_non_repos(tmp_path):
    (tmp_path / "not-a-repo").mkdir()
    repo = _mk_origin_and_clone(tmp_path, "real")
    world = _world_with_manifest(tmp_path, [str(tmp_path / "*")])
    roots = _delivery_repo_roots(world)
    assert repo in roots
    assert (tmp_path / "not-a-repo") not in roots


# ── guard-5538: the local-only test reads a LOCAL cache ──────────────────────
# Added by  after the gate false-blocked EVERY goal close fleet-wide
# for ~3 days (measured 2026-08-29, bravo/cc-05). Vinheim-Web-App was a
# single-branch clone holding 3 remote-tracking refs against 53 real branches
# on origin; a commit that had been on origin the whole time read as local-only.
# No fetch can repair that -- fetch obeys the same restricted refspec -- so the
# gate's existing fetch-retry was structurally powerless. Same mechanism
# guard-1250 measured one namespace over (refs/workers/* outside the default
# refspec); there it renders as a structural ZERO, here as a permanent veto.


def _narrow_refspec_to_default(clone: Path) -> None:
    """Make `clone` a single-branch clone: refs/remotes/* stops covering
    non-default branches, exactly as `git clone --single-branch` leaves it."""
    _git(clone, "config", "--unset-all", "remote.origin.fetch")
    _git(clone, "config", "--add", "remote.origin.fetch",
         "+refs/heads/master:refs/remotes/origin/master")


def test_single_branch_clone_does_not_false_block_delivered_work(tmp_path, framework_repo):
    """A commit that IS on origin must not block just because the local
    refs/remotes/* cache cannot see the branch carrying it."""
    clone = _mk_origin_and_clone(tmp_path, "product")
    _narrow_refspec_to_default(clone)

    (clone / "app.py").write_text("v2 delivered on a side branch\n")
    _git(clone, "add", "-A")
    _git(clone, "commit", "-m", "an anonymous subject naming no goal at all")
    _git(clone, "push", "-q", "origin", "HEAD:refs/heads/side")

    # PRECONDITION, asserted rather than assumed: the commit is genuinely on
    # origin AND genuinely invisible to the local cache. Without this the test
    # could pass for the wrong reason (e.g. push having created the ref anyway),
    # and would then certify nothing.
    sha = _git(clone, "rev-parse", "HEAD")
    assert sha in _git(clone, "ls-remote", "origin", "refs/heads/side"), \
        "setup failed: the commit is not actually on origin"
    _git(clone, "fetch", "-q", "origin")          # cannot help: same refspec
    assert _git(clone, "branch", "-r", "--contains", sha) == "", \
        "setup failed: the local cache CAN see it, so this is not the guard-5538 shape"

    world = _world_with_manifest(tmp_path, [str(clone)])
    res = evaluate(goal_id="g-test-5538", override=None,
                   repo_path=framework_repo, world_dir=world)
    assert res["stranded_would_block"] is False, res["stranded_repos"]
    assert res["stranded_repos"][0]["refspec_complete"] is False


def test_narrow_refspec_still_blocks_dirty_and_attributed_work(tmp_path, framework_repo):
    """THE MUTATION KILL (guard-3126). The fix drops ONE unsound inference; it
    must not become a way to close with real work outstanding. Both surviving
    blocking paths are asserted on the SAME narrow-refspec repo the test above
    proves is released."""
    clone = _mk_origin_and_clone(tmp_path, "product")
    _narrow_refspec_to_default(clone)

    # (a) dirty tracked file — never depended on remote refs, must still block.
    (clone / "app.py").write_text("uncommitted edit\n")
    world = _world_with_manifest(tmp_path, [str(clone)])
    res = evaluate(goal_id="g-test-5538b", override=None,
                   repo_path=framework_repo, world_dir=world)
    assert res["stranded_would_block"] is True, res["stranded_repos"]

    # (b) THIS goal's own commit, stranded off the default branch — the
    # /6785 shape the gate exists for. Attribution does not read
    # refs/remotes/*, so a narrow refspec must not release it.
    _git(clone, "add", "-A")
    _git(clone, "commit", "-m", "fix(g-test-5538c): my own work, not merged")
    res2 = evaluate(goal_id="g-test-5538c", override=None,
                    repo_path=framework_repo, world_dir=world)
    assert res2["stranded_would_block"] is True, res2["stranded_repos"]


def test_complete_refspec_reports_the_flag_and_keeps_blocking(tmp_path, framework_repo):
    """The control for the two above: an ordinary clone is unaffected, and the
    flag says which half ran. A release that cannot be distinguished from a
    deleted gate is not a fix."""
    clone = _mk_origin_and_clone(tmp_path, "product")
    (clone / "app.py").write_text("v2 local only\n")
    _git(clone, "add", "-A"); _git(clone, "commit", "-m", "never pushed anywhere")

    world = _world_with_manifest(tmp_path, [str(clone)])
    res = evaluate(goal_id="g-test-5538d", override=None,
                   repo_path=framework_repo, world_dir=world)
    assert res["stranded_would_block"] is True, res["stranded_repos"]
    assert res["stranded_repos"][0]["refspec_complete"] is True


# ── : content-free history divergence ─────────────────────────────
# The lane reasons over the commit GRAPH and never compared TREES, so a
# divergence carrying no content read as undelivered work and blocked EVERY
# subsequent close on that box. Measured 2026-08-19 closing :
# one delivery repo reported 7 stranded commits, 4 of them merges whose
# tree was byte-identical to origin/main.
#
# WHY THE OBVIOUS FIXTURE IS VACUOUS, and why this one is not. An *empty*
# commit also has a tree identical to upstream, but for it
# merge-base(@{u}, HEAD) == @{u}, so a three-dot diff is already empty and the
# UNFIXED code returns the same answer — the case certifies nothing. The defect
# needs the merge-base to be STRICTLY OLDER than upstream, which is what makes
# the three-dot diff report files that are in fact already delivered. Both
# helpers below assert that precondition rather than assuming it, so the test
# cannot silently decay into the vacuous shape.


def _content_free_divergence(tmp_path: Path, name: str = "product") -> Path:
    """A clone whose local default has diverged from origin's WITHOUT content.

    Shape: local commits A2 (app.py -> v2); a second clone pushes B1 with the
    SAME bytes so origin moves ahead by another route; the first clone merges,
    resolving to a tree byte-identical to origin's. HEAD and origin/master are
    then different commits with the same tree.
    """
    clone = _mk_origin_and_clone(tmp_path, name)
    (clone / "app.py").write_text("v2\n")
    _git(clone, "add", "-A"); _git(clone, "commit", "-m", "A2 local only")

    other = tmp_path / f"{name}-other"
    subprocess.run(["git", "clone", "-q", _git(clone, "remote", "get-url", "origin"),
                    str(other)], capture_output=True, check=True)
    _git(other, "config", "user.email", "t@t"); _git(other, "config", "user.name", "t")
    (other / "app.py").write_text("v2\n")          # identical bytes, other route
    _git(other, "add", "-A"); _git(other, "commit", "-m", "B1 same content")
    _git(other, "push", "-q", "origin", "master")

    _git(clone, "fetch", "-q", "origin")
    _git(clone, "merge", "--no-edit", "-q", "origin/master")

    # PRECONDITIONS, asserted rather than assumed. Three separate ways this
    # fixture could stop modelling the defect while still passing.
    head_tree = _git(clone, "rev-parse", "HEAD^{tree}")
    up_tree = _git(clone, "rev-parse", "origin/master^{tree}")
    assert head_tree == up_tree, "setup failed: trees are not identical"
    assert _git(clone, "rev-parse", "HEAD") != _git(clone, "rev-parse", "origin/master"), \
        "setup failed: no divergence at all, so nothing would be reported"

    # THE ANTI-VACUITY CONDITION FOR *THIS* LANE, and it is not the same as the
    # framework lane's. That lane diffs three-dot `@{u}...HEAD`, so its vacuous
    # case is merge-base == upstream. Here the population comes from
    # `rev-list --branches --remotes=origin --not <default>`, and merging
    # upstream necessarily makes it an ancestor of HEAD — so merge-base ==
    # upstream ALWAYS holds after a merge and asserting otherwise would reject
    # every valid fixture. What makes THIS case non-vacuous is that the
    # divergent commits are reported at all AND are local-only, which is what
    # puts them in the blocking set (`fresh_local_only`) rather than in the
    # reported-only `unattributed_unmerged`.
    off_default = _git(clone, "rev-list", "--branches", "--remotes=origin",
                       "--not", "refs/remotes/origin/master").split()
    assert off_default, (
        "setup failed: nothing is off-default, so there is nothing to release "
        "and the test would pass against the unfixed code")
    contained = _git(clone, "branch", "-r", "--contains", off_default[0])
    assert contained.strip() == "", (
        "setup failed: the divergent commit is on a remote ref, so it would be "
        "reported as another goal's open PR and never blocked — the unfixed "
        f"code would pass too. contained-in: {contained!r}")
    return clone


def test_content_free_divergence_is_released_and_still_reported(tmp_path, framework_repo):
    """Outcomes 2 and 3: the identical-tree case does not block, and it is
    surfaced rather than silently dropped.

    Reported matters as much as released here: a stranding that stops blocking
    invisibly is indistinguishable from a gate someone deleted (guard-1760),
    and equal trees at the TIP do not prove the intervening commits are
    worthless — a revert pair has an identical tree too.
    """
    clone = _content_free_divergence(tmp_path)
    world = _world_with_manifest(tmp_path, [str(clone)])
    res = evaluate(goal_id="g-test-6872", override=None,
                   repo_path=framework_repo, world_dir=world)

    assert res["stranded_would_block"] is False, res["stranded_repos"]
    assert res["would_block"] is False, res

    # Released, NOT invisible — the repo must still reach the payload.
    assert res["stranded_repos"], "the repo vanished from the payload entirely"
    finding = res["stranded_repos"][0]
    assert finding["content_free_stranded_commits"], finding
    assert not finding["stranded_commits"], finding


def test_content_free_release_does_not_reach_real_work_on_a_side_branch(tmp_path, framework_repo):
    """THE MUTATION KILL (guard-3126). Equal trees prove only that HEAD's
    content is already delivered; the off-default population is drawn from ALL
    branches, so a HEAD-only proof must not release a side branch's real work.

    Same repo as the test above — the one proven released — plus one genuinely
    undelivered commit on a feature branch. It must still block.
    """
    clone = _content_free_divergence(tmp_path)
    _git(clone, "checkout", "-q", "-b", "feature")
    (clone / "real.py").write_text("genuinely undelivered\n")
    _git(clone, "add", "-A"); _git(clone, "commit", "-m", "fix(g-test-6872b): real work")
    _git(clone, "checkout", "-q", "master")

    world = _world_with_manifest(tmp_path, [str(clone)])
    res = evaluate(goal_id="g-test-6872b", override=None,
                   repo_path=framework_repo, world_dir=world)

    assert res["stranded_would_block"] is True, (
        "the tree-identity release swallowed real undelivered work on a side "
        f"branch: {res['stranded_repos']}")
    finding = res["stranded_repos"][0]
    # Both categories at once: the split is a partition, not a whole-repo verdict.
    assert finding["stranded_commits"], finding
    assert finding["content_free_stranded_commits"], finding


def test_dirty_tracked_still_blocks_under_an_identical_tree(tmp_path, framework_repo):
    """Second mutation kill. `dirty_tracked` is uncommitted work in the working
    tree; the tree-identity proof is about COMMITTED content at HEAD and says
    nothing about it. A dirty file must keep blocking even when HEAD's tree
    matches upstream exactly."""
    clone = _content_free_divergence(tmp_path)
    (clone / "app.py").write_text("uncommitted edit on top\n")

    world = _world_with_manifest(tmp_path, [str(clone)])
    res = evaluate(goal_id="g-test-6872c", override=None,
                   repo_path=framework_repo, world_dir=world)
    assert res["stranded_would_block"] is True, res["stranded_repos"]
    assert res["stranded_repos"][0]["dirty_tracked"], res["stranded_repos"]


# ── : squash/rebase phantoms are released by CONTENT ──────────────
# A squash or rebase merge lands a feature commit's content under a NEW sha, so
# the original stays unreachable from the delivery ref and read as stranded.
# Each fixture asserts its commit is local-only (so the UNFIXED gate blocks on
# it), and each release test also proves the block with the discriminator
# disabled, so none of them can pass vacuously.


def _land_on_origin(tmp_path: Path, clone: Path, tag: str,
                    files: dict, msg: str) -> None:
    """Commit `files` to origin's master from a second clone, the way a
    squash or rebase merge lands content under a sha the first clone lacks."""
    other = tmp_path / f"lander-{tag}"
    subprocess.run(["git", "clone", "-q", _git(clone, "remote", "get-url", "origin"),
                    str(other)], capture_output=True, check=True)
    _git(other, "config", "user.email", "t@t"); _git(other, "config", "user.name", "t")
    for name, text in files.items():
        if isinstance(text, bytes):
            (other / name).write_bytes(text)
        else:
            (other / name).write_text(text)
    _git(other, "add", "-A"); _git(other, "commit", "-m", msg)
    _git(other, "push", "-q", "origin", "master")


def _assert_local_only(clone: Path, sha: str) -> None:
    assert _git(clone, "branch", "-r", "--contains", sha) == "", (
        f"setup failed: {sha[:8]} is on a remote ref, so it would never block "
        f"and the test would pass against the unfixed gate")


def _blocks_with_discriminator_disabled(monkeypatch, world, framework_repo, goal_id):
    """The same fixture with _landed_by_content disabled must BLOCK. That is
    the proof the release test measures the new discriminator, not a fixture
    that never blocked in the first place."""
    import gates.uncommitted_work as uw
    monkeypatch.setattr(uw, "_landed_by_content", lambda *a, **k: {})
    res = uw.evaluate(goal_id=goal_id, override=None,
                      repo_path=framework_repo, world_dir=world)
    monkeypatch.undo()
    return res["stranded_would_block"]


def test_single_commit_squash_phantom_is_released_as_patch_equivalent(
        tmp_path, framework_repo, monkeypatch, capsys):
    """The zc-02 / da232134 shape. A one-commit branch whose content landed
    under a new sha, AFTER WHICH the ref changed the same file again. Only
    patch-id equivalence can see this: the file on the ref no longer matches
    the branch, so a content comparison alone would keep blocking."""
    clone = _mk_origin_and_clone(tmp_path, "product")
    _git(clone, "checkout", "-q", "-b", "feature")
    (clone / "app.py").write_text("v2\n")
    _git(clone, "add", "-A"); _git(clone, "commit", "-m", "fix(g-test-7029a): work")
    phantom = _git(clone, "rev-parse", "HEAD")
    _git(clone, "checkout", "-q", "master")

    _land_on_origin(tmp_path, clone, "squash", {"app.py": "v2\n"}, "work (#1)")
    _land_on_origin(tmp_path, clone, "later", {"app.py": "v3 later\n"}, "later")
    _git(clone, "fetch", "-q", "origin")
    _assert_local_only(clone, phantom)

    world = _world_with_manifest(tmp_path, [str(clone)])
    assert _blocks_with_discriminator_disabled(
        monkeypatch, world, framework_repo, "g-test-7029a") is True

    capsys.readouterr()  # drop the disabled-discriminator run's output
    res = evaluate(goal_id="g-test-7029a", override=None,
                   repo_path=framework_repo, world_dir=world)
    assert res["stranded_would_block"] is False, res["stranded_repos"]
    finding = res["stranded_repos"][0]
    assert finding["landed_stranded_commits"] == [phantom], finding
    assert finding["landed_via"] == {phantom: "patch-equivalent"}, finding
    # Released, never silent (guard-1760): the operator-facing NOTE must name it.
    err = capsys.readouterr().err
    assert "whose CONTENT is already on it (patch-equivalent)" in err, err


def _multi_commit_squash(tmp_path: Path, later: dict | None = None) -> tuple:
    """A two-commit branch squashed into ONE commit on origin, after which the
    ref moves on with unrelated work (or with `later`, the files to write
    instead), so whole trees differ. The union patch matches neither original's
    patch-id (guard-4009)."""
    clone = _mk_origin_and_clone(tmp_path, "product")
    _git(clone, "checkout", "-q", "-b", "feature")
    (clone / "app.py").write_text("v2\n")
    _git(clone, "add", "-A"); _git(clone, "commit", "-m", "fix(g-test-7029b): part 1")
    (clone / "lib.py").write_text("helper\n")
    _git(clone, "add", "-A"); _git(clone, "commit", "-m", "fix(g-test-7029b): part 2")
    shas = _git(clone, "rev-list", "HEAD", "--not", "master").split()
    _git(clone, "checkout", "-q", "master")

    _land_on_origin(tmp_path, clone, "squash",
                    {"app.py": "v2\n", "lib.py": "helper\n"}, "part 1+2 (#2)")
    _land_on_origin(tmp_path, clone, "unrelated", later or {"other.py": "x\n"},
                    "unrelated")
    _git(clone, "fetch", "-q", "origin")
    for sha in shas:
        _assert_local_only(clone, sha)
    assert _git(clone, "rev-parse", "feature^{tree}") != \
        _git(clone, "rev-parse", "origin/master^{tree}"), \
        "setup failed: whole trees are equal, so this is not the N>1 case"
    return clone, shas


def test_multi_commit_squash_phantom_is_released_by_content_on_ref(
        tmp_path, framework_repo, monkeypatch):
    """The case patch-id cannot see. Both originals are released through the
    branch tip's content comparison, which releases the tip's whole off-ref
    ancestry at once."""
    clone, shas = _multi_commit_squash(tmp_path)
    world = _world_with_manifest(tmp_path, [str(clone)])
    assert _blocks_with_discriminator_disabled(
        monkeypatch, world, framework_repo, "g-test-7029b") is True

    res = evaluate(goal_id="g-test-7029b", override=None,
                   repo_path=framework_repo, world_dir=world)
    assert res["stranded_would_block"] is False, res["stranded_repos"]
    finding = res["stranded_repos"][0]
    assert sorted(finding["landed_stranded_commits"]) == sorted(shas), finding
    assert set(finding["landed_via"].values()) == {"content-on-ref"}, finding
    assert not finding["unattributed_unmerged"], finding


def test_unpushed_commit_on_top_of_a_squashed_branch_still_blocks(
        tmp_path, framework_repo):
    """POSITIVE CONTROL (outcome 2). The squashed branch gains one more commit
    that exists nowhere upstream. That commit must block, while the two
    squashed commits under it are still released: the verdict is per commit,
    never per branch."""
    clone, shas = _multi_commit_squash(tmp_path)
    _git(clone, "checkout", "-q", "feature")
    (clone / "app.py").write_text("v4 genuinely unpushed\n")
    _git(clone, "add", "-A"); _git(clone, "commit", "-m", "fix(g-test-7029b): new work")
    unpushed = _git(clone, "rev-parse", "HEAD")
    _git(clone, "checkout", "-q", "master")
    _assert_local_only(clone, unpushed)

    world = _world_with_manifest(tmp_path, [str(clone)])
    res = evaluate(goal_id="g-test-7029b", override=None,
                   repo_path=framework_repo, world_dir=world)
    assert res["stranded_would_block"] is True, res["stranded_repos"]
    finding = res["stranded_repos"][0]
    assert finding["stranded_commits"] == [unpushed], finding
    assert sorted(finding["landed_stranded_commits"]) == sorted(shas), finding


def test_sibling_branch_that_merged_the_squash_cannot_veto_the_original(tmp_path):
    """The measured false negative (0868ad4). A sibling branch contains the
    original commit AND, after merging the ref, its squash. Its patch walk
    therefore omits the squash from the left side and marks the original `>`.
    That mark is relative to the sibling's walk, not a verdict on the
    original, so the original must still be released by its own walk."""
    from gates.uncommitted_work import _landed_by_content
    clone = _mk_origin_and_clone(tmp_path, "product")
    _git(clone, "checkout", "-q", "-b", "fix")
    (clone / "app.py").write_text("v2\n")
    _git(clone, "add", "-A"); _git(clone, "commit", "-m", "fix(g-test-7029c): a")
    original = _git(clone, "rev-parse", "HEAD")
    _land_on_origin(tmp_path, clone, "squash", {"app.py": "v2\n"}, "a (#3)")
    _git(clone, "fetch", "-q", "origin")

    _git(clone, "checkout", "-q", "-b", "sibling")
    _git(clone, "merge", "--no-edit", "-q", "origin/master")
    (clone / "new.py").write_text("sibling work\n")
    _git(clone, "add", "-A"); _git(clone, "commit", "-m", "fix(g-test-7029c): new")
    tip = _git(clone, "rev-parse", "HEAD")
    _git(clone, "checkout", "-q", "master")

    ref = "refs/remotes/origin/master"
    walk = _git(clone, "log", "--cherry-mark", "--right-only", "--no-merges",
                "--format=%m %H", f"{ref}...{tip}")
    assert f"> {original}" in walk.splitlines(), (
        "setup failed: the sibling walk does not mis-mark the original, so the "
        f"test would pass against the defect. walk: {walk!r}")

    # The sibling's walk must run FIRST, as it did in the incident. Same-second
    # fixture commits leave rev-list's order to ref iteration, so fix it here.
    landed = _landed_by_content(clone, ref, [tip, original])
    assert landed.get(original) == "patch-equivalent", landed
    assert tip not in landed, landed


def test_landed_probe_fails_closed_on_an_unreadable_ref(tmp_path):
    """Tri-state (guard-4009 rule 2): when the comparison cannot run, the
    commit is NOT proven landed, so it stays out of the result and keeps
    blocking."""
    from gates.uncommitted_work import _landed_by_content
    clone = _mk_origin_and_clone(tmp_path, "product")
    sha = _git(clone, "rev-parse", "HEAD")
    assert _landed_by_content(clone, "refs/remotes/origin/no-such-ref", [sha]) == {}


# ── : scope the gate to the repos the fleet delivers ──────────────
# A glob over a checkout directory also matches clones of someone else's repo.
# `owners:` in delivery-repos.yaml drops a root only when its origin NAMES a
# different GitHub account; anything the probe cannot name is KEPT.


def _repo_with_origin(path: Path, url: str | None) -> Path:
    """An empty repo whose `origin` URL reads as `url` (no network involved)."""
    path.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", "-b", "master", str(path)],
                   capture_output=True, check=True)
    if url is not None:
        _git(path, "remote", "add", "origin", url)
    return path


def test_owners_filter_drops_foreign_origins_and_keeps_the_rest(tmp_path, capsys):
    estate = tmp_path / "estate"
    mine = _repo_with_origin(estate / "mine", "https://github.com/acme/mine.git")
    theirs = _repo_with_origin(estate / "theirs", "git@github.com:outsider/theirs.git")
    no_origin = _repo_with_origin(estate / "no-origin", None)
    elsewhere = _repo_with_origin(estate / "elsewhere",
                                  "https://gitlab.com/outsider/elsewhere.git")

    # CONTROL: with no `owners:` every root is scanned, exactly as before.
    world = _world_with_manifest(tmp_path, [str(estate / "*")])
    assert sorted(_delivery_repo_roots(world)) == sorted(
        [mine, theirs, no_origin, elsewhere])

    world = _world_with_manifest(tmp_path, [str(estate / "*")], owners=["acme"])
    capsys.readouterr()
    assert sorted(_delivery_repo_roots(world)) == sorted(
        [mine, no_origin, elsewhere])
    err = capsys.readouterr().err
    # Reported, never silent (guard-1760) -- by name and owner, never by URL.
    assert "skipped 1 delivery repo(s)" in err and "theirs (outsider)" in err, err
    assert "github.com" not in err, err


_URL_SHAPES = [
    pytest.param("https://github.com/acme/r.git", True, id="https-owned"),
    pytest.param("https://GitHub.com/AcMe/r", True, id="mixed-case-owned"),
    pytest.param("git@github.com:acme/r.git", True, id="scp-owned"),
    pytest.param("ssh://git@github.com:22/acme/r.git", True, id="ssh-port-owned"),
    pytest.param("https://x-access-token:notarealtoken@github.com/acme/r.git",
                 True, id="token-owned"),
    pytest.param("https://github.com/outsider/r.git", False, id="https-foreign"),
    pytest.param("git@github.com:outsider/r.git", False, id="scp-foreign"),
    pytest.param("ssh://git@github.com:22/outsider/r.git", False,
                 id="ssh-port-foreign"),
    pytest.param("https://x-access-token:notarealtoken@github.com/outsider/r.git",
                 False, id="token-foreign"),
    pytest.param("HTTPS://GITHUB.COM/OUTSIDER/r", False, id="upper-foreign"),
    # An owner that cannot be NAMED is kept: only a positively identified
    # foreign owner is ever dropped.
    pytest.param("https://gitlab.com/outsider/r.git", True, id="other-host-kept"),
    pytest.param("https://github.com.evil.example/outsider/r", True,
                 id="host-prefix-spoof-kept"),
    pytest.param("https://notgithub.com/outsider/r", True,
                 id="host-suffix-spoof-kept"),
    pytest.param("/srv/mirrors/outsider/r.git", True, id="local-path-kept"),
    pytest.param("https://github.com/outsider", True, id="no-repo-segment-kept"),
]


@pytest.mark.parametrize("url, kept", _URL_SHAPES)
def test_owners_filter_url_shapes(tmp_path, capsys, url, kept):
    repo = _repo_with_origin(tmp_path / "estate" / "r", url)
    world = _world_with_manifest(tmp_path, [str(tmp_path / "estate" / "*")],
                                 owners=["acme"])
    assert (repo in _delivery_repo_roots(world)) is kept
    err = capsys.readouterr().err
    # A remote URL can embed a token: it must never reach the operator's stderr.
    assert url not in err and "notarealtoken" not in err, err


def test_manifest_owners_may_precede_roots_and_unknown_keys_end_a_list(tmp_path):
    estate = tmp_path / "estate"
    mine = _repo_with_origin(estate / "mine", "https://github.com/acme/mine")
    _repo_with_origin(estate / "theirs", "https://github.com/outsider/theirs")
    world = tmp_path / "world"
    world.mkdir()
    (world / "delivery-repos.yaml").write_text(
        "# owners first, an unrelated key between, quoting styles mixed\n"
        "owners:\n  - 'AcMe'\n"
        "note: not a list entry\n"
        f'roots:\n  - "{estate}/*"\n')
    assert _delivery_repo_roots(world) == [mine]


def _stranded_clone_reading_as(tmp_path: Path, name: str, url: str) -> Path:
    """A stranded-state repo (one fresh commit only on a local branch) whose
    `origin` URL READS as `url` while git still reaches the local bare origin
    through url.<path>.insteadOf, so the gate's one fetch works offline."""
    clone = _mk_origin_and_clone(tmp_path, name)
    real = _git(clone, "remote", "get-url", "origin")
    _git(clone, "remote", "set-url", "origin", url)
    _git(clone, "config", f"url.{real}.insteadOf", url)
    _git(clone, "checkout", "-q", "-b", "feature")
    (clone / "app.py").write_text("v2 unmerged\n")
    _git(clone, "add", "-A"); _git(clone, "commit", "-m", f"fix(g-test-6841c): {name}")
    _git(clone, "checkout", "-q", "master")
    return clone


def test_foreign_repo_no_longer_blocks_a_close_but_an_owned_one_still_does(
        tmp_path, framework_repo):
    owned = _stranded_clone_reading_as(tmp_path, "owned",
                                       "https://github.com/acme/owned")
    foreign = _stranded_clone_reading_as(tmp_path, "foreign",
                                         "https://github.com/outsider/foreign")

    # CONTROL: without `owners:` the foreign repo's local-only commit blocks.
    world = _world_with_manifest(tmp_path, [str(foreign)])
    res = evaluate(goal_id="g-test-6841c", override=None,
                   repo_path=framework_repo, world_dir=world)
    assert res["stranded_would_block"] is True, res["stranded_repos"]

    # Scoped to the owned account, the foreign repo is not scanned at all.
    world = _world_with_manifest(tmp_path, [str(foreign)], owners=["acme"])
    res = evaluate(goal_id="g-test-6841c", override=None,
                   repo_path=framework_repo, world_dir=world)
    assert res["stranded_would_block"] is False, res["stranded_repos"]
    assert res["stranded_repos"] == [], res["stranded_repos"]

    # The filter must not blind the gate to a repo the fleet DOES deliver.
    world = _world_with_manifest(tmp_path, [str(owned), str(foreign)],
                                 owners=["acme"])
    res = evaluate(goal_id="g-test-6841c", override=None,
                   repo_path=framework_repo, world_dir=world)
    assert res["stranded_would_block"] is True, res["stranded_repos"]
    assert [f["repo"] for f in res["stranded_repos"]] == [str(owned)], res


# ── : an N>1 squash is released even after the ref moved on ───────
# Test 2 (content-on-ref) cannot see a squash whose paths the ref changed again
# afterwards. Test 3 compares the branch's COMBINED patch-id with a commit on
# the ref. Each release test proves the block with the discriminator disabled.

_REF = "refs/remotes/origin/master"


def test_multi_commit_squash_then_same_path_change_is_released_by_range_patch(
        tmp_path, framework_repo, monkeypatch, capsys):
    """The survivor of  (bravo's measurement): a two-commit branch
    squashed into one, after which a later PR changed one of the squashed files
    again. Whole-file content no longer matches and the union patch matches
    neither original, so only the combined-range patch-id can see it."""
    clone, shas = _multi_commit_squash(tmp_path, later={"app.py": "v3 later\n"})
    world = _world_with_manifest(tmp_path, [str(clone)])
    assert _blocks_with_discriminator_disabled(
        monkeypatch, world, framework_repo, "g-test-6841a") is True

    capsys.readouterr()
    res = evaluate(goal_id="g-test-6841a", override=None,
                   repo_path=framework_repo, world_dir=world)
    assert res["stranded_would_block"] is False, res["stranded_repos"]
    finding = res["stranded_repos"][0]
    assert sorted(finding["landed_stranded_commits"]) == sorted(shas), finding
    assert set(finding["landed_via"].values()) == {"range-patch-equivalent"}, finding
    assert not finding["unattributed_unmerged"], finding
    assert "(range-patch-equivalent)" in capsys.readouterr().err


def test_range_patch_does_not_release_a_commit_the_squash_never_carried(
        tmp_path, framework_repo):
    """POSITIVE CONTROL (outcome 3). Only the first of two commits was squashed
    to the ref, and the ref has since changed that file again; the second
    exists nowhere upstream. The first is released, the second must block: the
    second's combined range is BOTH commits, which no ref commit matches."""
    clone = _mk_origin_and_clone(tmp_path, "product")
    _git(clone, "checkout", "-q", "-b", "feature")
    (clone / "app.py").write_text("v2\n")
    _git(clone, "add", "-A"); _git(clone, "commit", "-m", "fix(g-test-6841b): part 1")
    first = _git(clone, "rev-parse", "HEAD")
    (clone / "lib.py").write_text("helper\n")
    _git(clone, "add", "-A"); _git(clone, "commit", "-m", "fix(g-test-6841b): part 2")
    second = _git(clone, "rev-parse", "HEAD")
    _git(clone, "checkout", "-q", "master")

    _land_on_origin(tmp_path, clone, "squash", {"app.py": "v2\n"}, "part 1 only (#4)")
    _land_on_origin(tmp_path, clone, "later", {"app.py": "v3 later\n"}, "later")
    _git(clone, "fetch", "-q", "origin")
    _assert_local_only(clone, first)
    _assert_local_only(clone, second)

    world = _world_with_manifest(tmp_path, [str(clone)])
    res = evaluate(goal_id="g-test-6841b", override=None,
                   repo_path=framework_repo, world_dir=world)
    assert res["stranded_would_block"] is True, res["stranded_repos"]
    finding = res["stranded_repos"][0]
    assert finding["stranded_commits"] == [second], finding
    assert finding["landed_stranded_commits"] == [first], finding
    assert finding["landed_via"] == {first: "patch-equivalent"}, finding


def test_range_patch_still_blocks_when_the_squash_folded_in_an_extra_edit(
        tmp_path, framework_repo):
    """The squash carries the branch PLUS a review fixup inside one of the
    branch's own files, then the ref changes that file again. It is no longer
    the branch's patch, so releasing the branch would hide content the ref
    lacks. Same fixture as the release test minus the fixup."""
    clone = _mk_origin_and_clone(tmp_path, "product")
    _git(clone, "checkout", "-q", "-b", "feature")
    (clone / "app.py").write_text("v2\n")
    _git(clone, "add", "-A"); _git(clone, "commit", "-m", "fix(g-test-6841e): part 1")
    (clone / "lib.py").write_text("helper\n")
    _git(clone, "add", "-A"); _git(clone, "commit", "-m", "fix(g-test-6841e): part 2")
    shas = _git(clone, "rev-list", "HEAD", "--not", "master").split()
    _git(clone, "checkout", "-q", "master")

    _land_on_origin(tmp_path, clone, "squash",
                    {"app.py": "v2\nreview fixup\n", "lib.py": "helper\n"},
                    "part 1+2 with a fixup (#6)")
    _land_on_origin(tmp_path, clone, "later", {"app.py": "v3 later\n"}, "later")
    _git(clone, "fetch", "-q", "origin")
    for sha in shas:
        _assert_local_only(clone, sha)

    world = _world_with_manifest(tmp_path, [str(clone)])
    res = evaluate(goal_id="g-test-6841e", override=None,
                   repo_path=framework_repo, world_dir=world)
    assert res["stranded_would_block"] is True, res["stranded_repos"]
    finding = res["stranded_repos"][0]
    assert sorted(finding["stranded_commits"]) == sorted(shas), finding
    assert not finding["landed_stranded_commits"], finding


def test_range_patch_declines_a_binary_change(tmp_path):
    """A branch that changes a binary file is declined by the third test. git
    2.43 hashes a binary file's blob ids, so its patch-id is content-sensitive,
    but that is the git version's doing and is not verified on older ones,
    where an id built from the `Binary files ... differ` marker alone would
    equate two different edits of one path. The squash here carries the SAME
    bytes, so an unguarded third test releases it (the ids are shown equal
    below); the guard keeps it blocking, the conservative direction."""
    import gates.uncommitted_work as uw
    clone = _mk_origin_and_clone(tmp_path, "product")
    _git(clone, "checkout", "-q", "-b", "feature")
    (clone / "app.py").write_text("v2\n")
    _git(clone, "add", "-A"); _git(clone, "commit", "-m", "fix(g-test-6841d): part 1")
    (clone / "data.bin").write_bytes(b"\x00\x01branch bytes")
    _git(clone, "add", "-A"); _git(clone, "commit", "-m", "fix(g-test-6841d): part 2")
    shas = _git(clone, "rev-list", "HEAD", "--not", "master").split()
    _git(clone, "checkout", "-q", "master")
    _land_on_origin(tmp_path, clone, "squash",
                    {"app.py": "v2\n", "data.bin": b"\x00\x01branch bytes"},
                    "part 1+2 (#5)")
    _land_on_origin(tmp_path, clone, "later", {"app.py": "v3 later\n"}, "later")
    _git(clone, "fetch", "-q", "origin")
    for sha in shas:
        _assert_local_only(clone, sha)

    # What the third test would compare, computed the same way, unguarded.
    flags = ["-U3", "--no-renames", "--no-ext-diff", "--no-textconv", "--no-color"]

    def raw(*args, feed=None):
        return subprocess.run(["git", "-C", str(clone), *args], input=feed,
                              capture_output=True, check=True).stdout

    base = _git(clone, "merge-base", _REF, shas[0])
    span = raw("diff", *flags, base, shas[0], "--")
    assert b"Binary files" in span, span
    mine = raw("patch-id", "--stable", feed=span).split()[0]
    since = raw("log", "-p", "--pretty=medium", "--no-merges", *flags,
                f"{base}..{_REF}", "--", "app.py", "data.bin")
    theirs = {ln.split()[0] for ln in
              raw("patch-id", "--stable", feed=since).splitlines() if ln.split()}
    assert mine in theirs, (
        "setup failed: an unguarded third test would not release this fixture, "
        "so this test would pass without the guard")

    # The tip touches the binary file and is declined, so it keeps blocking. The
    # first commit is text only and its whole patch is the app.py half of the
    # squash, so it is still released on its own.
    assert uw._landed_by_content(clone, _REF, shas) == {
        shas[1]: "range-patch-equivalent"}


def test_range_patch_fails_closed_when_patch_id_cannot_run(tmp_path, monkeypatch):
    """Tri-state (guard-4009 rule 2): a patch-id that errors or times out is not
    a proof of landing, so the commits stay out of the result and keep blocking."""
    import gates.uncommitted_work as uw
    clone, shas = _multi_commit_squash(tmp_path, later={"app.py": "v3 later\n"})
    # CONTROL: the same call releases both commits while patch-id works.
    assert set(uw._landed_by_content(clone, _REF, shas).values()) == {
        "range-patch-equivalent"}

    real_run = subprocess.run

    def no_patch_id(args, *a, **k):
        if "patch-id" in args:
            raise subprocess.TimeoutExpired(args, 1)
        return real_run(args, *a, **k)

    monkeypatch.setattr(uw.subprocess, "run", no_patch_id)
    assert uw._landed_by_content(clone, _REF, shas) == {}


def test_range_patch_respects_its_commit_and_path_caps(tmp_path, monkeypatch):
    import gates.uncommitted_work as uw
    clone, shas = _multi_commit_squash(tmp_path, later={"app.py": "v3 later\n"})
    _land_on_origin(tmp_path, clone, "later2", {"app.py": "v4 later still\n"},
                    "later still")
    _git(clone, "fetch", "-q", "origin")
    # CONTROL: with the default caps the squash is found two commits back.
    assert set(uw._landed_by_content(clone, _REF, shas).values()) == {
        "range-patch-equivalent"}

    with monkeypatch.context() as m:
        m.setattr(uw, "_RANGE_PATCH_COMMIT_CAP", 1)  # only the newest commit
        assert uw._landed_by_content(clone, _REF, shas) == {}
    first = _git(clone, "rev-parse", "feature~1")
    with monkeypatch.context() as m:
        # The tip touches 2 paths, past the cap, so it is declined. The first
        # commit touches 1, and its whole patch IS the app.py half of the
        # squash, so it is still released on its own.
        m.setattr(uw, "_RANGE_PATCH_PATH_CAP", 1)
        assert uw._landed_by_content(clone, _REF, shas) == {
            first: "range-patch-equivalent"}


def _split_repo_world(tmp_path: Path, roots: list[str], *names: str) -> Path:
    """A world whose delivery manifest lists `roots` and whose Split-Repo
    Registry marks `names` as split."""
    world = _world_with_manifest(tmp_path, roots)
    conv = world / "conventions"
    conv.mkdir(exist_ok=True)
    rows = "".join(f"| `{n}` | YES |\n" for n in names)
    (conv / "sdlc-environments.md").write_text(
        "## Split-Repo Registry\n| Repo | Split? |\n| --- | --- |\n" + rows)
    return world


def test_linked_worktree_of_a_split_repo_is_judged_against_dev_without_the_env_var(
        tmp_path, framework_repo, monkeypatch):
    """ / , through the literal production call:
    evaluate() with the world dir and WORLD_PATH unset, the delivery root a
    LINKED WORKTREE whose directory name is not a registry name. Both halves
    are needed: the identity of the worktree AND the world path reaching the
    registry read through every hop (evaluate -> get_stranded_repos ->
    _check_one_repo -> _repo_landing_ref). A DIRTY checkout blocks, so its
    finding comes from the post-fetch retry; a checkout holding only a STALE
    commit blocks nothing, so its finding comes from the first call and the
    retry never runs. One worktree of each pins both call sites."""
    monkeypatch.delenv("WORLD_PATH", raising=False)
    main = _mk_origin_and_clone(tmp_path, "Alpha-App")
    _git(main, "push", "-q", "origin", "master:dev")
    _git(main, "fetch", "-q", "origin")
    wt = tmp_path / "wt-feature"
    _git(main, "worktree", "add", "-q", str(wt), "-b", "feature")
    assert (wt / ".git").is_file()
    # A dirty TRACKED file in each of these makes it emit a finding, and a
    # finding carries the ref it was judged against.
    (main / "app.py").write_text("v2 uncommitted in main\n")
    (wt / "app.py").write_text("v2 uncommitted in the worktree\n")
    # A months-old local-only commit is reported without a veto (age bound).
    stale = tmp_path / "wt-stale"
    _git(main, "worktree", "add", "-q", str(stale), "-b", "ancient")
    (stale / "app.py").write_text("old stranded\n")
    _git(stale, "add", "-A")
    old = "2020-01-01T00:00:00"
    subprocess.run(["git", "-C", str(stale), "-c", "user.email=t@t",
                    "-c", "user.name=t", "commit", "-m", "ancient",
                    "--date", old], capture_output=True, check=True,
                   env={**os.environ, "GIT_COMMITTER_DATE": old})
    world = _split_repo_world(
        tmp_path, [str(main), str(wt), str(stale)], "Alpha-App")

    out = evaluate(goal_id="g-t", override=None, repo_path=framework_repo,
                   world_dir=world, agent_name="t")

    refs = {f["repo"]: f["default_ref"] for f in out["stranded_repos"]}
    # The main checkout is the positive control: it was always judged right.
    dev = "refs/remotes/origin/dev"
    assert refs == {str(main): dev, str(wt): dev, str(stale): dev}


# ── : a checkout left dirty for weeks is reported, not a veto ─────
# The commit half has been age-bounded since  (fresh_hours); the
# dirty half had no bound, so one checkout left dirty refused every close on
# the box. Measured on one fleet box: routine closes of  (2026-10-18) and
#  refused on two checkouts left dirty 26 and 11 days earlier that the
# closing goals never touched, and bravo's close of  (2026-10-07)
# refused on two files staged 12 days earlier.
# The age is the file's own mtime: a file last written before the window was not
# written by this close's work.

import time  # noqa: E402

from gates.uncommitted_work import _check_one_repo, refusal_body  # noqa: E402


def _last_written(path: Path, hours_ago: float) -> None:
    t = time.time() - hours_ago * 3600
    os.utime(path, (t, t))


@pytest.mark.parametrize("hours_ago,blocks", [(1, True), (47, True), (49, False), (26 * 24, False)])
def test_a_dirty_file_blocks_only_while_it_was_written_inside_the_window(tmp_path, hours_ago, blocks):
    clone = _mk_origin_and_clone(tmp_path, "product")
    (clone / "app.py").write_text("uncommitted edit\n")
    _last_written(clone / "app.py", hours_ago)
    f = _check_one_repo(clone, 48, "g-test-12811")
    assert f["dirty_tracked"] == (["app.py"] if blocks else []), f
    assert f["stale_dirty_tracked"] == ([] if blocks else ["app.py"]), f


def test_an_old_dirty_checkout_no_longer_refuses_the_close_and_is_still_reported(
        tmp_path, framework_repo, capsys):
    clone = _mk_origin_and_clone(tmp_path, "product")
    (clone / "app.py").write_text("left dirty 26 days ago\n")
    _last_written(clone / "app.py", 26 * 24)
    world = _world_with_manifest(tmp_path, [str(clone)])
    res = evaluate(goal_id="g-test-12811a", override=None,
                   repo_path=framework_repo, world_dir=world)
    assert res["stranded_would_block"] is False, res["stranded_repos"]
    (finding,) = res["stranded_repos"]  # released, never dropped
    assert finding["stale_dirty_tracked"] == ["app.py"] and finding["dirty_tracked"] == []
    err = capsys.readouterr().err
    assert "1 modified tracked file(s) last written before the freshness window" in err
    assert "app.py" in err


def test_a_fresh_edit_beside_an_old_one_still_refuses_the_close(tmp_path, framework_repo):
    clone = _mk_origin_and_clone(tmp_path, "product")
    (clone / "new.py").write_text("v1\n")
    _git(clone, "add", "new.py"); _git(clone, "commit", "-m", "add new.py")
    _git(clone, "push", "-q", "origin", "master")  # on the default branch: nothing stranded
    (clone / "app.py").write_text("old edit\n")
    _last_written(clone / "app.py", 26 * 24)
    (clone / "new.py").write_text("this close's edit\n")
    world = _world_with_manifest(tmp_path, [str(clone)])
    res = evaluate(goal_id="g-test-12811b", override=None,
                   repo_path=framework_repo, world_dir=world)
    assert res["stranded_would_block"] is True, res["stranded_repos"]
    (finding,) = res["stranded_repos"]
    assert finding["dirty_tracked"] == ["new.py"], finding
    assert finding["stale_dirty_tracked"] == ["app.py"], finding


def test_a_deleted_tracked_file_has_no_age_so_it_keeps_refusing(tmp_path):
    clone = _mk_origin_and_clone(tmp_path, "product")
    (clone / "app.py").unlink()
    f = _check_one_repo(clone, 48, "g-test-12811c")
    assert f["dirty_tracked"] == ["app.py"] and f["stale_dirty_tracked"] == [], f


def test_the_refusal_counts_old_dirty_files_under_not_blocking():
    finding = {"repo": "/r", "default_ref": "origin/main", "dirty_tracked": ["a.py"],
               "stale_dirty_tracked": ["b.py", "c.py"], "stranded_commits": [],
               "stale_stranded_commits": [], "unattributed_unmerged": [],
               "content_free_stranded_commits": [], "landed_stranded_commits": []}
    body = refusal_body("g-1-1", {"stranded_repos": [finding]},
                        describe=lambda repo, sha: {}, main_checkout=lambda repo: repo)
    assert body["blocking"]["dirty_tracked"] == {"/r": ["a.py"]}
    assert body["not_blocking"]["stale_dirty_tracked"] == 2


# ── : a tip may be released only by its OWN probe ─────────────────
# Tests 2 and 3 of _landed_by_content release the probed tip's whole off-ref
# ancestry. That ancestry can hold the tip of a DIFFERENT live branch whose
# content the delivered branch merged and then undid: the delivered branch's NET
# state is on the ref, the other branch's is not.


def _merge_then_undo(tmp_path: Path, b_lives: str = "local",
                     squash: dict | None = None) -> tuple:
    """Branch b adds F.txt. Branch s adds G.txt, merges b, then deletes F.txt, so
    s's NET change is G.txt alone, and that is what lands on origin as a squash
    (`squash`, G.txt by default). b stays a live branch: local-only, or with
    b_lives="remote" pushed and unmerged. Returns (clone, shas by role)."""
    squash = squash or {"G.txt": "g\n"}
    clone = _mk_origin_and_clone(tmp_path, "product")
    _git(clone, "checkout", "-q", "-b", "b")
    (clone / "F.txt").write_text("f\n")
    _git(clone, "add", "-A"); _git(clone, "commit", "-m", "fix(g-test-10703): F")
    b_tip = _git(clone, "rev-parse", "HEAD")
    _git(clone, "checkout", "-q", "master")
    _git(clone, "checkout", "-q", "-b", "s")
    (clone / "G.txt").write_text("g\n")
    _git(clone, "add", "-A"); _git(clone, "commit", "-m", "fix(g-test-10703): G")
    _git(clone, "merge", "--no-edit", "-q", "b")
    _git(clone, "rm", "-q", "F.txt")
    _git(clone, "commit", "-m", "fix(g-test-10703): undo F")
    roles = {"b_tip": b_tip, "g": _git(clone, "rev-parse", "s~2"),
             "merge": _git(clone, "rev-parse", "s~1"),
             "undo": _git(clone, "rev-parse", "s")}
    _git(clone, "checkout", "-q", "master")
    if b_lives == "remote":
        _git(clone, "push", "-q", "origin", "b")
        _git(clone, "branch", "-q", "-D", "b")

    _land_on_origin(tmp_path, clone, "squash", squash, "s (#4)")
    _git(clone, "fetch", "-q", "origin")
    # Setup must reproduce the incident, or the tests below pass against the defect.
    assert _git(clone, "diff", "--name-only", "master", "s") == "G.txt", (
        "setup failed: s's net change is not G.txt alone")
    if "F.txt" not in squash:
        assert "F.txt" not in _git(clone, "ls-tree", "-r", "--name-only",
                                   "origin/master").split(), (
            "setup failed: origin has F.txt, so b's content is delivered")
    if b_lives == "local":
        for sha in roles.values():
            _assert_local_only(clone, sha)
    else:
        assert _git(clone, "branch", "-r", "--contains", b_tip) == "origin/b"
    return clone, roles


@pytest.mark.parametrize("b_lives", ["local", "remote"])
def test_a_live_branch_a_delivered_branch_merged_then_undid_still_blocks(
        tmp_path, framework_repo, b_lives):
    """The fresh-eyes finding on a34afd29 (). s's net change landed as a
    squash, so s's whole off-ref ancestry used to be released with it, and that
    ancestry holds b's tip: a live branch whose F.txt origin does not have. b's
    tip must keep blocking; only s's own commits are released."""
    clone, roles = _merge_then_undo(tmp_path, b_lives)
    world = _world_with_manifest(tmp_path, [str(clone)])
    res = evaluate(goal_id="g-test-10703", override=None,
                   repo_path=framework_repo, world_dir=world)
    assert res["stranded_would_block"] is True, res["stranded_repos"]
    finding = res["stranded_repos"][0]
    assert finding["stranded_commits"] == [roles["b_tip"]], finding
    # CONTROL: s's own three commits are still released, and b's tip is named
    # nowhere in the release.
    assert finding["landed_via"] == {roles["g"]: "patch-equivalent",
                                     roles["merge"]: "content-on-ref",
                                     roles["undo"]: "content-on-ref"}, finding


@pytest.mark.parametrize("b_first", [True, False])
def test_ancestry_release_leaves_another_refs_tip_to_its_own_probe_in_either_order(
        tmp_path, b_first):
    from gates.uncommitted_work import _landed_by_content
    clone, roles = _merge_then_undo(tmp_path)
    own = [roles["g"], roles["merge"], roles["undo"]]
    candidates = [roles["b_tip"], *own] if b_first else [*own, roles["b_tip"]]
    landed = _landed_by_content(clone, _REF, candidates)
    assert roles["b_tip"] not in landed, landed
    assert sorted(landed) == sorted(own), landed


def test_a_tip_whose_own_net_state_is_on_the_ref_is_still_released(
        tmp_path, framework_repo):
    """POSITIVE CONTROL () for the exclusion above: "only by its own
    probe" is not "never". Here origin ALSO has b's F.txt, so b's tip passes
    its own content probe and is released, and s's commits are released as
    before."""
    clone, roles = _merge_then_undo(tmp_path,
                                    squash={"G.txt": "g\n", "F.txt": "f\n"})
    world = _world_with_manifest(tmp_path, [str(clone)])
    res = evaluate(goal_id="g-test-10703", override=None,
                   repo_path=framework_repo, world_dir=world)
    assert res["stranded_would_block"] is False, res["stranded_repos"]
    finding = res["stranded_repos"][0]
    assert sorted(finding["landed_stranded_commits"]) == sorted(roles.values()), finding
    assert finding["landed_via"][roles["b_tip"]] == "content-on-ref", finding


def test_ancestry_release_fails_closed_when_the_ref_tips_cannot_be_read(
        tmp_path, monkeypatch):
    """Tri-state (guard-4009 rule 2): with the refs unlistable, a commit that
    might be another branch's tip is not provably safe to release through an
    ancestor, so a probed commit releases ITSELF and nothing beneath it."""
    import gates.uncommitted_work as uw
    clone, roles = _merge_then_undo(tmp_path)
    candidates = [roles["undo"], roles["merge"], roles["g"], roles["b_tip"]]
    own = [roles["g"], roles["merge"], roles["undo"]]
    # CONTROL: with the refs readable, s's three commits are released.
    assert sorted(uw._landed_by_content(clone, _REF, candidates)) == sorted(own)

    real_run = subprocess.run

    def no_ref_listing(args, *a, **k):
        if "for-each-ref" in args:
            raise subprocess.TimeoutExpired(args, 1)
        return real_run(args, *a, **k)

    monkeypatch.setattr(uw.subprocess, "run", no_ref_listing)
    # The merge commit carries b's F.txt, so it cannot pass its own probe: only
    # the ancestry release reached it, and that release is what is withheld.
    assert sorted(uw._landed_by_content(clone, _REF, candidates)) == sorted(
        [roles["g"], roles["undo"]])


def test_a_stale_branch_pointer_inside_a_delivered_branch_keeps_blocking(tmp_path):
    """The price of the exclusion, measured (). A pointer left at an
    INTERMEDIATE commit of a delivered branch is the tip of its own live ref, so
    the delivered tip no longer releases it. Its own probe fails once the branch
    changed the same path again, so it blocks until the pointer is deleted: the
    safe direction, and the one a backup branch pays."""
    from gates.uncommitted_work import _landed_by_content
    clone = _mk_origin_and_clone(tmp_path, "product")
    _git(clone, "checkout", "-q", "-b", "s")
    (clone / "A.txt").write_text("v1\n")
    _git(clone, "add", "-A"); _git(clone, "commit", "-m", "fix(g-test-10703): v1")
    mid = _git(clone, "rev-parse", "HEAD")
    _git(clone, "branch", "backup")
    (clone / "A.txt").write_text("v2\n")
    _git(clone, "add", "-A"); _git(clone, "commit", "-m", "fix(g-test-10703): v2")
    tip = _git(clone, "rev-parse", "HEAD")
    _git(clone, "checkout", "-q", "master")
    _land_on_origin(tmp_path, clone, "squash", {"A.txt": "v2\n"}, "s (#5)")
    _git(clone, "fetch", "-q", "origin")

    assert _landed_by_content(clone, _REF, [tip, mid]) == {tip: "content-on-ref"}
    # CONTROL: with the pointer gone, the same call releases the intermediate
    # commit through the tip's ancestry.
    _git(clone, "branch", "-q", "-D", "backup")
    assert _landed_by_content(clone, _REF, [tip, mid]) == {
        tip: "content-on-ref", mid: "content-on-ref"}


def test_dirty_tracked_files_are_attributed_by_writer(tmp_path, framework_repo):
    """: dirty files should only block if written by the closing unit's sessions.

    A delivery repo with two dirty files: one written by the closing session (blocks),
    one written by a peer session (reports, does not block). The split is measured
    from the edit log, not guessed."""
    import json
    import time
    
    clone = _mk_origin_and_clone(tmp_path, "product")
    
    # Two tracked files, committed first so they can go dirty
    (clone / "own_file.py").write_text("own base\n")
    (clone / "peer_file.py").write_text("peer base\n")
    _git(clone, "add", "-A")
    _git(clone, "commit", "-m", "seed files")
    
    # Now make them dirty (modify the tracked files)
    (clone / "own_file.py").write_text("own edit\n")
    (clone / "peer_file.py").write_text("peer edit\n")
    
    # Edit log: own_file written by SID_OWN, peer_file by SID_PEER
    edit_log = tmp_path / "edit-log.jsonl"
    now = time.time()
    with open(edit_log, "w") as f:
        f.write(json.dumps({"file": str(clone / "own_file.py"), "mtime": now, "sid": "sid-own"}) + "\n")
        f.write(json.dumps({"file": str(clone / "peer_file.py"), "mtime": now, "sid": "sid-peer"}) + "\n")
    
    world = _world_with_manifest(tmp_path, [str(clone)])
    
    # Close with sids={"sid-own"}: only own_file should block
    res = evaluate(goal_id="g-test-attribution", override=None,
                   repo_path=framework_repo, world_dir=world,
                   sids={"sid-own"}, edit_log=edit_log, since_ts=now - 3600)
    
    assert res["stranded_would_block"] is True, res["stranded_repos"]
    finding = res["stranded_repos"][0]
    assert "own_file.py" in finding["dirty_tracked"], finding
    assert "peer_file.py" in finding.get("peer_dirty_tracked", []), finding
    
    # Close with sids={"sid-peer"}: only peer_file should block
    res2 = evaluate(goal_id="g-test-attribution-2", override=None,
                    repo_path=framework_repo, world_dir=world,
                    sids={"sid-peer"}, edit_log=edit_log, since_ts=now - 3600)
    
    assert res2["stranded_would_block"] is True, res2["stranded_repos"]
    finding2 = res2["stranded_repos"][0]
    assert "peer_file.py" in finding2["dirty_tracked"], finding2
    assert "own_file.py" in finding2.get("peer_dirty_tracked", []), finding2


@pytest.mark.parametrize("spelling", [
    "C:\\work\\product\\{}", "C:/work/product/{}", "/c/work/product/{}"])
def test_a_windows_edit_row_names_its_writer_in_every_spelling(tmp_path, spelling):
    """One file has three spellings on a Windows host: what Python prints, what an editing tool
    sends, and the Git Bash form uncommitted-edits-record.sh writes. A row in any of them must
    name the writer; compared as text, a peer's file read as the closer's own and blocked the
    close. PureWindowsPath holds the case on every OS."""
    import json
    from pathlib import PureWindowsPath

    from gates.uncommitted_work import _attribute_dirty_files

    edit_log = tmp_path / "edit-log.jsonl"
    edit_log.write_text("".join(
        json.dumps({"file": spelling.format(name), "mtime": 1000.0, "sid": sid}) + "\n"
        for name, sid in (("own.py", "sid-own"), ("peer.py", "sid-peer"))))

    assert _attribute_dirty_files(
        PureWindowsPath("C:/work/product"), ["own.py", "peer.py"],
        {"sid-own"}, edit_log, 1000.0) == (["own.py"], ["peer.py"])


def test_dirty_tracked_blocks_when_no_attribution_data_provided(tmp_path, framework_repo):
    """ fail-open: when no attribution data is provided, all dirty files block.

    This preserves the old behavior when the caller cannot provide session IDs or
    an edit log (e.g., a probe without a goal context)."""
    clone = _mk_origin_and_clone(tmp_path, "product")
    
    # Create tracked files, then modify them
    (clone / "dirty1.py").write_text("base 1\n")
    (clone / "dirty2.py").write_text("base 2\n")
    _git(clone, "add", "-A")
    _git(clone, "commit", "-m", "seed")
    
    # Now modify them (tracked and dirty)
    (clone / "dirty1.py").write_text("edit 1\n")
    (clone / "dirty2.py").write_text("edit 2\n")
    
    world = _world_with_manifest(tmp_path, [str(clone)])
    
    # No sids, no edit_log, no since_ts: all dirty files block
    res = evaluate(goal_id="g-test-fail-open", override=None,
                   repo_path=framework_repo, world_dir=world)
    
    assert res["stranded_would_block"] is True, res["stranded_repos"]
    finding = res["stranded_repos"][0]
    assert len(finding["dirty_tracked"]) == 2, finding
    assert finding.get("peer_dirty_tracked", []) == [], finding


