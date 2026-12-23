#!/usr/bin/env python3
"""Dogfood fixtures for core/scripts/commit-reachability.py (gap-128 forge, Step 3.6).

FIXTURE SEAM — WHAT THESE COVER AND WHAT THEY EXCLUDE (guard-1462).
The fixtures build REAL throwaway git repos with a REAL `origin` remote and
drive the script's PUBLIC entry point (`triage`). Nothing is injected below
the API, so ref enumeration, the mirror-prefix subtraction, the ancestry
call and the classification are ALL exercised — not just the interpreter.

EXCLUDED, and named rather than implied:
  * network transport — `origin` is a local bare repo, so a fetch that fails
    for auth/DNS reasons is not reachable here. Covered instead by the LIVE
    run recorded in the SKILL.md verification section.
  * the `--no-fetch` CLI plumbing and argparse layer (the tests call `triage`
    directly). `test_cli_smoke` covers the argv path shallowly.

ANTI-VACUITY: every verdict below is asserted per-fixture, and
`test_verdicts_are_distinct` proves the probe DISCRIMINATES rather than
returning one constant. Per guard-1793 the aggregate is a supplement to the
per-fixture assertions, never a substitute — mutate against the per-fixture
assertions, not against the summary line.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPT_DIR))

_mod = __import__("importlib").import_module("importlib.util")
_spec = _mod.spec_from_file_location(
    "commit_reachability", SCRIPT_DIR / "commit-reachability.py"
)
cr = _mod.module_from_spec(_spec)
_spec.loader.exec_module(cr)


def _run(cwd, *args):
    p = subprocess.run(["git", "-C", str(cwd), *args],
                       capture_output=True, text=True, timeout=60)
    assert p.returncode == 0, f"git {' '.join(args)} failed: {p.stderr}"
    return p.stdout.strip()


def _commit(repo, name):
    (Path(repo) / name).write_text(name)
    _run(repo, "add", name)
    _run(repo, "commit", "-q", "-m", name)
    return _run(repo, "rev-parse", "HEAD")


@pytest.fixture(scope="module")
def world():
    """One repo carrying every reachability shape at once.

    Built once because the shapes are independent and the classification is a
    pure read — sharing the repo keeps the suite fast without coupling cases.
    """
    tmp = tempfile.mkdtemp(prefix="reach-fixture-")
    origin = Path(tmp) / "origin.git"
    work = Path(tmp) / "work"

    subprocess.run(["git", "init", "-q", "--bare", str(origin)], check=True)
    subprocess.run(["git", "init", "-q", "-b", "main", str(work)], check=True)
    _run(work, "config", "user.email", "fixture@example.invalid")
    _run(work, "config", "user.name", "fixture")
    _run(work, "remote", "add", "origin", str(origin))

    shas = {}
    shas["landed"] = _commit(work, "base.txt")
    _run(work, "push", "-q", "origin", "main")

    # (a) worker-ref-only commit — pushed ONLY to refs/workers/**
    _run(work, "checkout", "-q", "-b", "wk", shas["landed"])
    shas["worker"] = _commit(work, "worker-only.txt")
    _run(work, "push", "-q", "origin", "wk:refs/workers/fixture/abc123-1")

    # (b) remote-branch-only commit — a normal unmerged feature branch
    _run(work, "checkout", "-q", "-b", "feat", shas["landed"])
    shas["branch"] = _commit(work, "feature-only.txt")
    _run(work, "push", "-q", "origin", "feat")

    # (c) local-only commit — committed, never pushed anywhere
    _run(work, "checkout", "-q", "-b", "localonly", shas["landed"])
    shas["local"] = _commit(work, "local-only.txt")

    # (d) dangling commit — reachable from no ref at all
    _run(work, "checkout", "-q", "-b", "doomed", shas["landed"])
    shas["dangling"] = _commit(work, "doomed.txt")
    _run(work, "checkout", "-q", "main")
    _run(work, "branch", "-q", "-D", "doomed")

    # (e) tag-only landing — feature commit tagged, tag pushed, branch deleted,
    # then squashed onto main so the tag sha is NOT an ancestor of origin/main.
    _run(work, "checkout", "-q", "-b", "tagfeat", shas["landed"])
    shas["tag_only"] = _commit(work, "tag-only.txt")
    _run(work, "tag", "-a", "v1.0.2", "-m", "tag-only landing")
    _run(work, "push", "-q", "origin", "v1.0.2")
    _run(work, "checkout", "-q", "main")
    _run(work, "merge", "-q", "--squash", "tagfeat")
    _run(work, "commit", "-qm", "squash of tag-only feature")
    _run(work, "push", "-q", "origin", "main")
    _run(work, "branch", "-q", "-D", "tagfeat")

    # Drop the local branches that would otherwise ALSO contain (a) and (b),
    # so each fixture isolates the namespace it is testing.
    _run(work, "branch", "-q", "-D", "wk")
    _run(work, "branch", "-q", "-D", "feat")
    _run(work, "fetch", "-q", "origin")

    return {"work": str(work), "shas": shas}


def _triage(world, key, **kw):
    return cr.triage(repo=world["work"], sha=world["shas"][key],
                     target_ref="origin/main", worker_namespace="workers", **kw)


def test_landed(world):
    r = _triage(world, "landed")
    assert r["verdict"] == cr.LANDED
    assert r["landed"] is True


def test_worker_ref_stranded(world):
    """The branch every neighbouring tool is blind to — the reason this exists."""
    r = _triage(world, "worker")
    assert r["verdict"] == cr.STRANDED_WORKER_REF
    assert r["landed"] is False
    assert r["containing_refs"]["worker"], "worker refs must be reported"


def test_worker_ref_is_not_miscounted_as_a_remote_branch(world):
    """Discriminating pair: the mirror lives UNDER refs/remotes/.

    Without the mirror-prefix subtraction, a worker-only commit also matches
    `refs/remotes/` and would classify as STRANDED_REMOTE_BRANCH — the wrong
    landing path (merge a PR that does not exist). Deleting the subtraction
    line kills this test.
    """
    r = _triage(world, "worker")
    assert r["containing_refs"]["remote_branches"] == []
    assert r["verdict"] != cr.STRANDED_REMOTE_BRANCH


def test_remote_branch_stranded(world):
    r = _triage(world, "branch")
    assert r["verdict"] == cr.STRANDED_REMOTE_BRANCH
    assert r["containing_refs"]["worker"] == []
    assert any("feat" in x for x in r["containing_refs"]["remote_branches"])


def test_local_only_stranded(world):
    r = _triage(world, "local")
    assert r["verdict"] == cr.STRANDED_LOCAL_ONLY
    assert r["containing_refs"]["remote_branches"] == []


def test_dangling_is_absent(world):
    r = _triage(world, "dangling")
    assert r["verdict"] == cr.ABSENT
    assert r["containing_refs"]["worker"] == []
    assert r["containing_refs"]["remote_branches"] == []
    assert r["containing_refs"]["local_branches"] == []


def test_tag_only_landing_is_published(world):
    """A tag-only landing: branch deleted, tag pushed, work squashed on main.

    The tag is the durable record; do NOT re-apply or cherry-pick. This test
    proves red-by-mutation: removing the refs/tags/ enumeration from triage()
    makes it read ABSENT instead of TAG_PUBLISHED.
    """
    r = _triage(world, "tag_only")
    assert r["verdict"] == cr.TAG_PUBLISHED
    assert r["landed"] is True
    assert r["containing_refs"]["worker"] == []
    assert r["containing_refs"]["remote_branches"] == []
    assert r["containing_refs"]["local_branches"] == []
    assert r["containing_refs"]["tags"], "tag refs must be reported"
    assert any("v1.0.2" in t for t in r["containing_refs"]["tags"])


def test_unknown_sha_is_inconclusive_not_absent(world):
    """rc=128 is NOT an answer.

    An unfetched sha and a nonexistent one are indistinguishable from here.
    Collapsing them into ABSENT is the defect /is-change-live's Restricted
    Operations #2 documents; this asserts we do not.
    """
    r = cr.triage(repo=world["work"], sha="0" * 40, target_ref="origin/main",
                  do_fetch=False)
    assert r["verdict"] == cr.INCONCLUSIVE
    assert r["landed"] is None
    assert "retry" in r["reason"]


def test_missing_target_ref_is_inconclusive_never_landed(world):
    """The fail-safe direction, asserted directly.

    An unreadable ancestry test must never produce LANDED — that is the
    verdict that ends an investigation (guard-3398).
    """
    r = cr.triage(repo=world["work"], sha=world["shas"]["landed"],
                  target_ref="origin/no-such-ref", do_fetch=False)
    assert r["verdict"] == cr.INCONCLUSIVE
    assert r["landed"] is not True


def test_not_a_git_repo_is_inconclusive():
    with tempfile.TemporaryDirectory() as d:
        r = cr.triage(repo=d, sha="0" * 40, do_fetch=False)
        assert r["verdict"] == cr.INCONCLUSIVE
        assert "not a git repository" in r["reason"]


def test_every_verdict_carries_a_landing_path():
    """A verdict with no route is a verdict the caller cannot act on."""
    for v in (cr.LANDED, cr.STRANDED_WORKER_REF, cr.STRANDED_REMOTE_BRANCH,
              cr.STRANDED_LOCAL_ONLY, cr.STRANDED_PEER_BOX, cr.ABSENT,
              cr.INCONCLUSIVE):
        assert cr.LANDING_PATH[v].strip()


def test_verdicts_are_distinct(world):
    """Anti-vacuity SUPPLEMENT — not the guard. See the module docstring."""
    got = {
        _triage(world, "landed")["verdict"],
        _triage(world, "worker")["verdict"],
        _triage(world, "branch")["verdict"],
        _triage(world, "local")["verdict"],
        _triage(world, "dangling")["verdict"],
    }
    assert len(got) == 5, f"probe lacks discriminating power: {got}"


def test_cli_smoke(world):
    """Shallow argv-layer cover — the fixtures above call triage() directly."""
    p = subprocess.run(
        [sys.executable, str(SCRIPT_DIR / "commit-reachability.py"),
         "--sha", world["shas"]["landed"], "--repo", world["work"],
         "--target-ref", "origin/main", "--no-fetch"],
        capture_output=True, text=True, timeout=120,
    )
    assert p.returncode == 0, p.stderr
    assert json.loads(p.stdout)["verdict"] == cr.LANDED


# ---------------------------------------------------------------------------
# The peer-box leg (): a sha that lives only in a clone on ANOTHER box.
#
# FIXTURE SEAM - WHAT THESE COVER AND WHAT THEY EXCLUDE (guard-1462).
# The peer is a REAL git clone whose REAL reflog and refs the stub serves, so the row
# parser reads exactly what git writes. Only the TRANSPORT is stubbed: boxlocal-read.sh is
# replaced by a script that keeps the reader's documented contract (rc 0 read, 3 UNREACHABLE,
# 4 reached and absent, 2 usage) and the exact output shape of its grep and file modes.
# EXCLUDED, named rather than implied: the real reader's route selection and ssh, covered by
# the live run recorded in the SKILL.md verification section.
# ---------------------------------------------------------------------------

_PEER_STUB = r'''#!/usr/bin/env bash
# Stub of boxlocal-read.sh: same argv, same exit codes, same grep and file output shapes.
# A box named in PEER_STUB_UP is reachable; every other box exits 3. Paths are served straight
# from this machine disk, so a REAL clone REAL reflog is what gets read.
box=""; mode=""; path=""; pattern=""; lines=200
while [ $# -gt 0 ]; do
  case "$1" in
    --box) box="$2"; shift 2;;
    --mode) mode="$2"; shift 2;;
    --path) path="$2"; shift 2;;
    --pattern) pattern="$2"; shift 2;;
    --lines) lines="$2"; shift 2;;
    *) shift;;
  esac
done
echo "$box $mode $path" >> "$PEER_STUB_LOG"
case " $PEER_STUB_UP " in *" $box "*) ;; *) echo "UNREACHABLE" >&2; exit 3;; esac
case "$path" in /*) ;; *) echo "relative path refused" >&2; exit 2;; esac
[ -e "$path" ] || { echo "absent" >&2; exit 4; }
case "$mode" in
  file) cat -- "$path";;
  grep) echo "count=$(grep -cF -- "$pattern" "$path")"; grep -F -m "$lines" -- "$pattern" "$path" | cut -c1-400; true;;
  *) echo "mode not served by this stub" >&2; exit 2;;
esac
'''


@pytest.fixture(scope="module")
def peer(tmp_path_factory):
    """A peer box: a REAL clone holding a commit this clone never saw, plus the shapes the
    peer reads must tell apart. Every path is absolute, as the reader requires."""
    if shutil.which("bash") is None:
        pytest.skip("the peer stub is a bash script")
    root = tmp_path_factory.mktemp("peer-box")
    clone = root / "clone"
    subprocess.run(["git", "init", "-q", "-b", "main", str(clone)], check=True)
    _run(clone, "config", "user.email", "peer-author@example.invalid")
    _run(clone, "config", "user.name", "peer-author")
    sha = _commit(clone, "peer-only.txt")

    # a reflog whose ONLY mention of the sha sits inside a row's subject text
    mention = root / "mention-clone"
    (mention / ".git" / "logs").mkdir(parents=True)
    (mention / ".git" / "logs" / "HEAD").write_text(
        f"{'1' * 40} {'2' * 40} peer-author <peer-author@example.invalid> 1765000000 +0000\t"
        f"revert: undo {sha}\n")

    # a clone whose loose branch ref IS the sha, with no reflog at all
    branch_only = root / "branch-only-clone"
    (branch_only / ".git" / "refs" / "heads").mkdir(parents=True)
    (branch_only / ".git" / "refs" / "heads" / "feat").write_text(sha + "\n")

    # a clone whose branch moved on and whose reflog is readable but empty
    moved = root / "moved-clone"
    (moved / ".git" / "refs" / "heads").mkdir(parents=True)
    (moved / ".git" / "logs").mkdir(parents=True)
    (moved / ".git" / "refs" / "heads" / "feat").write_text("3" * 40 + "\n")
    (moved / ".git" / "logs" / "HEAD").write_text("")

    # a reflog where the sha is only the OLD position of a row (HEAD moved off it)
    old_side = root / "old-side-clone"
    (old_side / ".git" / "logs").mkdir(parents=True)
    (old_side / ".git" / "logs" / "HEAD").write_text(
        f"{sha} {'4' * 40} peer-author <peer-author@example.invalid> 1765000100 +0000\t"
        "checkout: moving from main to other\n")

    stub = root / "boxlocal-read.sh"
    stub.write_text(_PEER_STUB)
    return {"sha": sha, "clone": str(clone), "mention": str(mention),
            "branch_only": str(branch_only), "moved": str(moved), "old_side": str(old_side),
            "stub": str(stub)}


@pytest.fixture
def stubenv(monkeypatch, tmp_path):
    """Point the stub at a call log and make two boxes reachable. Returns the log path."""
    log = tmp_path / "peer-stub-calls.log"
    monkeypatch.setenv("PEER_STUB_LOG", str(log))
    monkeypatch.setenv("PEER_STUB_UP", "peer-a peer-b")
    return log


def _stub_calls(log):
    return log.read_text().splitlines() if log.exists() else []


def _peer_triage(world, peer, sha, peers, branches=None, **kw):
    return cr.triage(repo=world["work"], sha=sha, target_ref="origin/main", do_fetch=False,
                     peers=peers, peer_branches=branches or [],
                     boxlocal_read=peer["stub"], **kw)


def test_peer_seen_names_box_clone_and_reflog_row(world, peer, stubenv):
    """Behaviour (a): a sha that exists only in another box clone returns a verdict that
    names the box, the clone path and the reflog row."""
    assert not cr.object_exists(world["work"], peer["sha"]), "precondition: never seen here"
    r = _peer_triage(world, peer, peer["sha"], [("peer-a", peer["clone"])])
    assert r["verdict"] == cr.STRANDED_PEER_BOX
    assert r["landed"] is False
    assert r["landing_path"] == cr.LANDING_PATH[cr.STRANDED_PEER_BOX]
    rl = r["peer_box"]["asked"][0]["reflog"]
    assert rl["status"] == cr.PEER_SEEN and rl["rc"] == 0
    row = rl["row"]
    assert row["new"] == peer["sha"] and row["matched"] == "new"
    assert "peer-a" in r["reason"] and peer["clone"] in r["reason"]
    assert f"{row['old'][:8]}..{row['new'][:8]}" in r["reason"]
    assert row["subject"][:80] in r["reason"]


def test_the_committer_identity_never_reaches_the_verdict(world, peer, stubenv):
    r = _peer_triage(world, peer, peer["sha"], [("peer-a", peer["clone"])])
    blob = json.dumps(r)
    assert "peer-author" not in blob and "example.invalid" not in blob


def test_unreachable_peer_is_never_reported_as_absent(world, peer, stubenv):
    """Reader rc 3 says NOTHING about the artifact: never ABSENT, never a stranded verdict."""
    r = _peer_triage(world, peer, peer["sha"], [("down-box", peer["clone"])])
    assert r["verdict"] == cr.INCONCLUSIVE
    assert r["landed"] is None
    a = r["peer_box"]["asked"][0]
    assert a["reflog"]["status"] == cr.PEER_UNREACHABLE and a["reflog"]["rc"] == 3
    assert a["seen"] is False and "NOTHING" in a["reflog"]["detail"]


def test_reached_peer_without_the_file_licenses_only_that_file_absent(world, peer, stubenv):
    """Reader rc 4 is the only absence verdict, and it is about the file."""
    r = _peer_triage(world, peer, peer["sha"], [("peer-a", "/no/such/clone")])
    assert r["verdict"] == cr.INCONCLUSIVE
    rl = r["peer_box"]["asked"][0]["reflog"]
    assert rl["status"] == cr.PEER_FILE_ABSENT and rl["rc"] == 4
    assert "not about the commit" in rl["detail"]


def test_reflog_without_the_sha_stays_inconclusive_never_absent(world, peer, stubenv):
    r = _peer_triage(world, peer, "ab" * 20, [("peer-a", peer["clone"])])
    assert r["verdict"] == cr.INCONCLUSIVE and r["verdict"] != cr.ABSENT
    rl = r["peer_box"]["asked"][0]["reflog"]
    assert rl["status"] == cr.PEER_NOT_IN_REFLOG and rl["lines_mentioning"] == 0


def test_a_mention_in_a_reflog_subject_is_not_a_head_position(world, peer, stubenv):
    r = _peer_triage(world, peer, peer["sha"], [("peer-a", peer["mention"])])
    rl = r["peer_box"]["asked"][0]["reflog"]
    assert rl["status"] == cr.PEER_NOT_IN_REFLOG and rl["lines_mentioning"] == 1
    assert r["verdict"] == cr.INCONCLUSIVE


def test_a_sha_that_is_only_an_old_position_still_counts(world, peer, stubenv):
    r = _peer_triage(world, peer, peer["sha"], [("peer-a", peer["old_side"])])
    rl = r["peer_box"]["asked"][0]["reflog"]
    assert rl["status"] == cr.PEER_SEEN and rl["row"]["matched"] == "old"
    assert r["verdict"] == cr.STRANDED_PEER_BOX


def test_a_seen_peer_wins_over_an_unreachable_one(world, peer, stubenv):
    r = _peer_triage(world, peer, peer["sha"],
                     [("down-box", peer["clone"]), ("peer-a", peer["clone"])])
    assert r["verdict"] == cr.STRANDED_PEER_BOX
    assert "peer-a" in r["reason"] and "down-box" not in r["reason"]
    got = [a["reflog"]["status"] for a in r["peer_box"]["asked"]]
    assert got == [cr.PEER_UNREACHABLE, cr.PEER_SEEN]


def test_a_branch_tip_alone_is_enough_and_names_the_branch(world, peer, stubenv):
    r = _peer_triage(world, peer, peer["sha"], [("peer-a", peer["branch_only"])], ["feat"])
    a = r["peer_box"]["asked"][0]
    assert a["reflog"]["status"] == cr.PEER_FILE_ABSENT          # this clone has no reflog
    assert a["branches"][0]["status"] == cr.PEER_TIP_EQUALS and a["seen"] is True
    assert r["verdict"] == cr.STRANDED_PEER_BOX
    assert "feat" in r["reason"] and peer["branch_only"] in r["reason"]


def test_a_branch_that_moved_on_proves_nothing(world, peer, stubenv):
    r = _peer_triage(world, peer, peer["sha"], [("peer-a", peer["moved"])], ["feat"])
    a = r["peer_box"]["asked"][0]
    assert a["branches"][0]["status"] == cr.PEER_TIP_DIFFERS
    assert a["reflog"]["status"] == cr.PEER_NOT_IN_REFLOG
    assert r["verdict"] == cr.INCONCLUSIVE


def test_controls_keep_their_verdicts_and_no_peer_is_asked(world, peer, stubenv):
    """Behaviour (b): the controls read as they did, and a sha this clone holds never
    reaches a peer."""
    peers = [("peer-a", peer["clone"])]
    head = _run(world["work"], "rev-parse", "HEAD")
    r = cr.triage(repo=world["work"], sha=head, target_ref="HEAD", do_fetch=False,
                  peers=peers, boxlocal_read=peer["stub"])
    assert r["verdict"] == cr.LANDED and "peer_box" not in r
    r = cr.triage(repo=world["work"], sha=world["shas"]["local"], target_ref="origin/main",
                  do_fetch=False, peers=peers, boxlocal_read=peer["stub"])
    assert r["verdict"] == cr.STRANDED_LOCAL_ONLY and "peer_box" not in r
    assert _stub_calls(stubenv) == []
    # a sha present in no clone, with no peer to ask, stays INCONCLUSIVE
    r = cr.triage(repo=world["work"], sha="0" * 40, target_ref="origin/main", do_fetch=False)
    assert r["verdict"] == cr.INCONCLUSIVE and "peer_box" not in r


def test_without_peers_the_output_shape_is_unchanged(world):
    landed = _triage(world, "landed", do_fetch=False)
    assert set(landed) == {"sha", "repo", "target_ref", "verdict", "landed", "reason",
                           "containing_refs", "fetch", "landing_path"}
    unknown = cr.triage(repo=world["work"], sha="0" * 40, do_fetch=False)
    assert set(unknown) == {"sha", "repo", "target_ref", "verdict", "landed", "reason",
                            "containing_refs", "fetch"}


def test_a_non_hex_citation_is_not_sent_to_a_peer(world, peer, stubenv):
    for cite in ("HEAD~9", "abc12", "not a sha"):
        r = _peer_triage(world, peer, cite, [("peer-a", peer["clone"])])
        assert r["verdict"] == cr.INCONCLUSIVE
        assert r["peer_box"]["asked"] == [] and "skipped" in r["peer_box"]
    assert _stub_calls(stubenv) == []


def test_a_short_prefix_finds_the_row(world, peer, stubenv):
    r = _peer_triage(world, peer, peer["sha"][:7], [("peer-a", peer["clone"])])
    assert r["verdict"] == cr.STRANDED_PEER_BOX


def test_a_missing_reader_script_is_loud_not_silent(world, peer, stubenv, monkeypatch):
    monkeypatch.delenv("WORLD_PATH", raising=False)
    r = cr.triage(repo=world["work"], sha=peer["sha"], target_ref="origin/main", do_fetch=False,
                  peers=[("peer-a", peer["clone"])], boxlocal_read=None)
    assert r["verdict"] == cr.INCONCLUSIVE
    assert "boxlocal-read" in r["peer_box"]["skipped"]
    assert "could not be asked" in r["reason"]
    assert _stub_calls(stubenv) == []


def test_the_leg_asks_for_read_modes_only(world, peer, stubenv):
    r = _peer_triage(world, peer, peer["sha"], [("peer-a", peer["clone"])], ["main"])
    calls = [ln.split(" ", 2) for ln in _stub_calls(stubenv)]
    assert {c[1] for c in calls} == {"grep", "file"}
    assert all(c[2].startswith("/") for c in calls)
    a = r["peer_box"]["asked"][0]
    assert a["reflog"]["status"] == cr.PEER_SEEN
    assert a["branches"][0]["status"] == cr.PEER_TIP_EQUALS


def test_parse_peer():
    assert cr.parse_peer("peer-a=/opt/x/") == ("peer-a", "/opt/x")
    assert cr.parse_peer("edge-9=/") == ("edge-9", "/")
    for bad in ("peer-a", "peer-a=relative/path", "=/abs", "bad box=/abs", "a;b=/x", ""):
        with pytest.raises(ValueError):
            cr.parse_peer(bad)


def test_cli_peer_smoke(world, peer, stubenv):
    p = subprocess.run(
        [sys.executable, str(SCRIPT_DIR / "commit-reachability.py"),
         "--sha", peer["sha"], "--repo", world["work"], "--target-ref", "origin/main",
         "--no-fetch", "--peer", f"peer-a={peer['clone']}", "--boxlocal-read", peer["stub"]],
        capture_output=True, text=True, timeout=120)
    assert p.returncode == 0, p.stderr
    out = json.loads(p.stdout)
    assert out["verdict"] == cr.STRANDED_PEER_BOX
    assert out["peer_box"]["asked"][0]["seen"] is True


def test_cli_rejects_a_relative_peer_clone(world, peer, stubenv):
    p = subprocess.run(
        [sys.executable, str(SCRIPT_DIR / "commit-reachability.py"),
         "--sha", peer["sha"], "--repo", world["work"], "--no-fetch",
         "--peer", "peer-a=relative/clone", "--boxlocal-read", peer["stub"]],
        capture_output=True, text=True, timeout=120)
    assert p.returncode == 2 and "absolute" in p.stderr
    assert _stub_calls(stubenv) == []


# ---------------------------------------------------------------------------
# The merged-PR leg (): a remote-branch sha whose pull request is
# MERGED under a rewritten sha — the repo squash-merges, so the branch sha can
# never become an ancestor, yet the work shipped.
#
# FIXTURE SEAM — WHAT THESE COVER AND WHAT THEY EXCLUDE (guard-1462).
# The fixture builds a REAL throwaway git repo with a REAL `origin` remote and a
# REAL squash-merge commit on main, so the ancestry test reads exactly what git
# writes. Only the FORGE TRANSPORT is stubbed: `gh` is replaced by a script that
# serves `repos/{owner}/{repo}/commits/<sha>/pulls` from a JSON file the test
# writes, keeping the sweep's documented record shape (state/merged_at/
# merge_commit_sha). EXCLUDED, named rather than implied: the real forge's API
# and gh auth, covered by the live run recorded in the SKILL.md verification
# section.
# ---------------------------------------------------------------------------

_GH_STUB = r'''#!/usr/bin/env bash
# Stub of `gh`: serves `api repos/{owner}/{repo}/commits/<sha>/pulls` from the
# JSON file named in GH_PULLS_JSON. Any other invocation exits non-zero (the
# probe degrades to "could not run"), exactly as a real gh absent from PATH would.
# It answers no `cat-file`: real gh has no such command, so a probe that asks gh
# for one must fail here as it fails in production (the stub once forwarded it to
# git, which hid exactly that bug).
if [ "$1" = "api" ] && [ -n "$GH_PULLS_JSON" ] && [ -f "$GH_PULLS_JSON" ]; then
  cat -- "$GH_PULLS_JSON"
  exit 0
fi
echo "gh stub: unsupported invocation" >&2
exit 1
'''


@pytest.fixture(scope="module")
def squash_repo(tmp_path_factory):
    """A repo whose main carries a squash-merge commit (the PR 1142 shape): a
    feature branch sha that is NOT an ancestor of main, plus the merge commit
    that IS, carrying the same change under a rewritten sha."""
    root = tmp_path_factory.mktemp("squash-repo")
    origin = root / "origin.git"
    work = root / "work"
    subprocess.run(["git", "init", "-q", "--bare", str(origin)], check=True)
    subprocess.run(["git", "init", "-q", "-b", "main", str(work)], check=True)
    _run(work, "config", "user.email", "fixture@example.invalid")
    _run(work, "config", "user.name", "fixture")
    _run(work, "remote", "add", "origin", str(origin))

    # A base commit so `main` exists before we branch off it.
    _commit(work, "base.txt")
    _run(work, "checkout", "-q", "-b", "feat")
    branch_sha = _commit(work, "squashed-feature.txt")
    _run(work, "checkout", "-q", "main")
    # A squash-merge: the change lands on main as a NEW commit with a DIFFERENT
    # content, so its sha is genuinely rewritten (a same-content commit would be
    # empty and git would return the parent sha, collapsing the two). branch_sha
    # is dropped from main's history entirely (the repo never merges the branch).
    (Path(work) / "squashed-feature.txt").write_text("squashed copy of the change")
    _run(work, "add", "squashed-feature.txt")
    _run(work, "commit", "-q", "-m", "squash-merge of feat")
    merge_sha = _run(work, "rev-parse", "HEAD")
    assert merge_sha != branch_sha, "fixture must rewrite the sha, not reuse it"
    _run(work, "push", "-q", "origin", "main")
    _run(work, "push", "-q", "origin", "feat")
    _run(work, "branch", "-q", "-D", "feat")
    _run(work, "fetch", "-q", "origin")
    return {"work": str(work), "branch_sha": branch_sha, "merge_sha": merge_sha}


def _triage_squash(squash_repo, stub_dir, pulls, **kw):
    """Run triage with the gh stub on PATH and the pulls JSON served."""
    pulls_path = Path(stub_dir) / "pulls.json"
    pulls_path.write_text(json.dumps(pulls))
    import os as _os
    old_path = _os.environ.get("PATH", "")
    _os.environ["PATH"] = f"{stub_dir}:{old_path}"
    _os.environ["GH_PULLS_JSON"] = str(pulls_path)
    try:
        return cr.triage(repo=squash_repo["work"], sha=squash_repo["branch_sha"],
                         target_ref="origin/main", do_fetch=False, **kw)
    finally:
        _os.environ["PATH"] = old_path
        _os.environ.pop("GH_PULLS_JSON", None)


@pytest.fixture
def gh_stub(tmp_path):
    """Write the gh stub and make it executable; return the stub dir."""
    stub = tmp_path / "gh"
    stub.write_text(_GH_STUB)
    stub.chmod(0o755)
    return str(tmp_path)


def test_merged_pr_under_a_rewritten_sha_is_landed(squash_repo, gh_stub):
    """The  shape (PR 1142): the branch sha is not an ancestor, but the
    pull request carrying it is MERGED and its merge commit is on main."""
    pulls = [{"state": "closed", "number": 1142, "merged_at": "2026-11-07T19:54:39Z",
              "merge_commit_sha": squash_repo["merge_sha"],
              "html_url": "https://github.com/o/r/pull/1142",
              "head": {"sha": squash_repo["branch_sha"]}}]
    r = _triage_squash(squash_repo, gh_stub, pulls)
    assert r["verdict"] == cr.LANDED_REWRITTEN_SHA
    assert r["landed"] is True
    assert r["merged_pr"]["all_landed"] is True
    assert r["landing_path"] == cr.LANDING_PATH[cr.LANDED_REWRITTEN_SHA]


def test_open_pr_stays_stranded_remote_branch(squash_repo, gh_stub):
    """The verification outcome's other half: a sha on an OPEN pull request is
    NOT landed-under-a-rewritten-sha — it stays STRANDED_REMOTE_BRANCH."""
    pulls = [{"state": "open", "number": 999, "merged_at": None,
              "merge_commit_sha": None,
              "html_url": "https://github.com/o/r/pull/999",
              "head": {"sha": squash_repo["branch_sha"]}}]
    r = _triage_squash(squash_repo, gh_stub, pulls)
    assert r["verdict"] == cr.STRANDED_REMOTE_BRANCH
    assert r["landed"] is False
    assert r["merged_pr"]["all_landed"] is False


def test_closed_unmerged_pr_stays_stranded(squash_repo, gh_stub):
    """A CLOSED-not-merged record declines to bless (the sweep's conservative
    direction): one unexplained PR keeps the commit visibly stranded."""
    pulls = [{"state": "closed", "number": 500, "merged_at": None,
              "merge_commit_sha": None,
              "html_url": "https://github.com/o/r/pull/500",
              "head": {"sha": squash_repo["branch_sha"]}}]
    r = _triage_squash(squash_repo, gh_stub, pulls)
    assert r["verdict"] == cr.STRANDED_REMOTE_BRANCH
    assert r["merged_pr"]["all_landed"] is False


def test_merged_pr_with_off_target_merge_commit_stays_stranded(squash_repo, gh_stub):
    """A MERGED PR whose merge commit is NOT an ancestor of the target does not
    bless: the work did not reach the target ref."""
    pulls = [{"state": "closed", "number": 777, "merged_at": "2026-11-07T19:54:39Z",
              "merge_commit_sha": "0" * 40,
              "html_url": "https://github.com/o/r/pull/777",
              "head": {"sha": squash_repo["branch_sha"]}}]
    r = _triage_squash(squash_repo, gh_stub, pulls)
    assert r["verdict"] == cr.STRANDED_REMOTE_BRANCH
    assert r["merged_pr"]["all_landed"] is False


def test_no_pr_carries_the_sha_stays_stranded(squash_repo, gh_stub):
    """An empty pull-request list is a real answer (no PR carries it), and it
    does not bless: the commit stays STRANDED_REMOTE_BRANCH."""
    r = _triage_squash(squash_repo, gh_stub, [])
    assert r["verdict"] == cr.STRANDED_REMOTE_BRANCH
    assert r["merged_pr"]["all_landed"] is False


def test_unavailable_forge_probe_never_manufactures_a_blessing(squash_repo, gh_stub):
    """A forge that cannot run (no JSON served) must NOT turn a clean stranded
    commit into LANDED_REWRITTEN_SHA — the fail-safe direction."""
    pulls_path = Path(gh_stub) / "pulls.json"
    pulls_path.write_text("not json at all")
    import os as _os
    old_path = _os.environ.get("PATH", "")
    _os.environ["PATH"] = f"{gh_stub}:{old_path}"
    _os.environ["GH_PULLS_JSON"] = str(pulls_path)
    try:
        r = cr.triage(repo=squash_repo["work"], sha=squash_repo["branch_sha"],
                      target_ref="origin/main", do_fetch=False)
    finally:
        _os.environ["PATH"] = old_path
        _os.environ.pop("GH_PULLS_JSON", None)
    assert r["verdict"] == cr.STRANDED_REMOTE_BRANCH
    assert r["merged_pr"]["all_landed"] is False


def test_no_merged_pr_probe_flag_keeps_the_old_verdict(squash_repo, gh_stub):
    """--no-merged-pr-probe (check_merged_pr=False) skips the forge entirely and
    reads the pre-existing STRANDED_REMOTE_BRANCH — the offline shape."""
    pulls = [{"state": "closed", "number": 1142, "merged_at": "2026-11-07T19:54:39Z",
              "merge_commit_sha": squash_repo["merge_sha"],
              "html_url": "https://github.com/o/r/pull/1142",
              "head": {"sha": squash_repo["branch_sha"]}}]
    r = _triage_squash(squash_repo, gh_stub, pulls, check_merged_pr=False)
    assert r["verdict"] == cr.STRANDED_REMOTE_BRANCH
    assert r["merged_pr"]["checked"] is False


def test_merged_pr_verdict_is_distinct_from_landed(squash_repo, gh_stub):
    """Anti-vacuity supplement: the new verdict DISCRIMINATES from LANDED and
    from STRANDED_REMOTE_BRANCH, not one constant."""
    merged = [{"state": "closed", "number": 1142, "merged_at": "2026-11-07T19:54:39Z",
               "merge_commit_sha": squash_repo["merge_sha"],
               "html_url": "https://github.com/o/r/pull/1142",
               "head": {"sha": squash_repo["branch_sha"]}}]
    open_pr = [{"state": "open", "number": 999, "merged_at": None,
                "merge_commit_sha": None,
                "html_url": "https://github.com/o/r/pull/999",
                "head": {"sha": squash_repo["branch_sha"]}}]
    got = {
        _triage_squash(squash_repo, gh_stub, merged)["verdict"],
        _triage_squash(squash_repo, gh_stub, open_pr)["verdict"],
        cr.LANDED,
    }
    assert len(got) == 3, f"probe lacks discriminating power: {got}"


# ---------------------------------------------------------------------------
# The second-remote leg (): a commit held ONLY by a carrier on a second remote.
#
# FIXTURE SEAM - WHAT THESE COVER AND WHAT THEY EXCLUDE (guard-1462).
# Both remotes are REAL bare repositories on the local disk and the clone fetches from them
# for real, so the per-remote mirror prefix, the refspec, the containing-ref enumeration and
# the verdict are all exercised. EXCLUDED, named rather than implied: network transport (a
# fetch that fails for auth or DNS reasons is stood in for by a remote whose path does not
# exist) and the forge probe (check_merged_pr is off, the worker-ref path never reaches it).
# ---------------------------------------------------------------------------


def _two_remote_repo(root):
    """A clone with TWO bare remotes, `origin` (primary) and `codehost` (secondary).

    Commits, each isolated to the one place that holds it: `first_only` on a carrier on
    origin, `second_only` on a carrier on codehost, `same_name_first` and
    `same_name_second` on ONE ref name that exists on both remotes at two different tips,
    and `dangling` on no ref at all. The mirror is deliberately NOT fetched here: the
    triage call under test performs the fetch.
    """
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    origin, codehost, work = root / "origin.git", root / "codehost.git", root / "work"
    for bare in (origin, codehost):
        subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True)
    subprocess.run(["git", "init", "-q", "-b", "main", str(work)], check=True)
    _run(work, "config", "user.email", "fixture")
    _run(work, "config", "user.name", "fixture")
    _run(work, "remote", "add", "origin", str(origin))
    _run(work, "remote", "add", "codehost", str(codehost))

    shas = {"landed": _commit(work, "base.txt")}
    _run(work, "push", "-q", "origin", "main")
    _run(work, "push", "-q", "codehost", "main")

    def carrier(branch, name, remote, ref):
        _run(work, "checkout", "-q", "-b", branch, shas["landed"])
        shas[name] = _commit(work, f"{name}.txt")
        _run(work, "push", "-q", remote, f"{branch}:{ref}")

    carrier("c1", "first_only", "origin", "refs/workers/fixture/first-1")
    carrier("c2", "second_only", "codehost", "refs/workers/fixture/second-1")
    carrier("c3", "same_name_first", "origin", "refs/workers/fixture/same-1")
    carrier("c4", "same_name_second", "codehost", "refs/workers/fixture/same-1")
    _run(work, "checkout", "-q", "-b", "doomed", shas["landed"])
    shas["dangling"] = _commit(work, "dangling.txt")
    _run(work, "checkout", "-q", "main")
    for branch in ("c1", "c2", "c3", "c4", "doomed"):
        _run(work, "branch", "-q", "-D", branch)
    return {"work": str(work), "shas": shas}


@pytest.fixture
def tworem(tmp_path):
    return _two_remote_repo(tmp_path)


@pytest.fixture
def tworem_broken(tmp_path):
    """The same clone with the secondary remote pointed at a path that does not exist."""
    repo = _two_remote_repo(tmp_path)
    _run(repo["work"], "remote", "set-url", "codehost", str(tmp_path / "no-such-remote.git"))
    return repo


def _two(repo, key, **kw):
    kw.setdefault("check_merged_pr", False)
    return cr.triage(repo=repo["work"], sha=repo["shas"][key], target_ref="origin/main", **kw)


def test_a_carrier_on_the_second_remote_is_stranded_not_absent(tworem):
    """The defect: the mirror read ONE remote, so a commit held only by a carrier on the other
    one read ABSENT ("gone"), the answer that licenses abandoning it."""
    r = _two(tworem, "second_only")
    assert r["verdict"] == cr.STRANDED_WORKER_REF, r
    assert r["landed"] is False
    assert any("/codehost/fixture/second-1" in ref for ref in r["containing_refs"]["worker"]), r
    assert r["fetch"]["ok"] is True
    assert set(r["fetch"]["remotes"]) == {"origin", "codehost"}
    assert all(v["ok"] for v in r["fetch"]["remotes"].values())


def test_a_carrier_on_the_first_remote_is_still_found_with_both_mirrored(tworem):
    r = _two(tworem, "first_only")
    assert r["verdict"] == cr.STRANDED_WORKER_REF, r
    assert any("/origin/fixture/first-1" in ref for ref in r["containing_refs"]["worker"]), r
    assert not any("/codehost/" in ref for ref in r["containing_refs"]["worker"]), r


def test_one_ref_name_on_both_remotes_keeps_both_tips(tworem):
    """A ref NAME can sit on two remotes at different tips. A mirror prefix shared by both keeps
    whichever fetch ran last and drops the other tip, so one of these commits would read ABSENT."""
    first = _two(tworem, "same_name_first")
    second = _two(tworem, "same_name_second")
    assert first["verdict"] == cr.STRANDED_WORKER_REF, first
    assert second["verdict"] == cr.STRANDED_WORKER_REF, second
    assert any("/origin/fixture/same-1" in ref for ref in first["containing_refs"]["worker"]), first
    assert any("/codehost/fixture/same-1" in ref for ref in second["containing_refs"]["worker"]), second


def test_naming_one_remote_restricts_the_mirror_to_it(tworem):
    r = _two(tworem, "second_only", remote="origin")
    assert set(r["fetch"]["remotes"]) == {"origin"}, r
    assert r["verdict"] == cr.ABSENT, r
    listed = _run(tworem["work"], "for-each-ref", "--format=%(refname)",
                  "refs/remotes/_reach_workers/codehost/")
    assert listed == "", "a restricted call must not mirror the other remote"


def test_a_list_of_remotes_names_exactly_those(tworem):
    r = _two(tworem, "second_only", remote=["origin", "codehost"])
    assert r["verdict"] == cr.STRANDED_WORKER_REF, r
    assert set(r["fetch"]["remotes"]) == {"origin", "codehost"}


def test_an_unreadable_second_remote_never_reads_absent(tworem_broken):
    """The commit that no readable ref holds, and the one the unreadable remote may hold, are
    both unanswered: ABSENT is only an answer once every remote was read."""
    for key in ("dangling", "second_only"):
        r = _two(tworem_broken, key)
        assert r["verdict"] == cr.INCONCLUSIVE, (key, r)
        assert r["landed"] is None
        assert r["fetch"]["ok"] is False
        assert r["fetch"]["remotes"]["codehost"]["ok"] is False
        assert r["fetch"]["remotes"]["origin"]["ok"] is True
        assert "codehost" in r["reason"] and "ABSENT" in r["reason"], r["reason"]
        assert "landing_path" not in r


def test_an_unreadable_second_remote_does_not_hide_a_location_already_found(tworem_broken):
    r = _two(tworem_broken, "first_only")
    assert r["verdict"] == cr.STRANDED_WORKER_REF, r
    assert r["fetch"]["ok"] is False
    assert r["fetch"]["remotes"]["codehost"]["ok"] is False


def test_no_fetch_leaves_the_absent_verdict_to_the_caller(tworem_broken):
    """--no-fetch says the mirror is already as fresh as the caller wants; nothing was attempted,
    so nothing is unread and the reading is unchanged."""
    r = _two(tworem_broken, "dangling", do_fetch=False)
    assert r["verdict"] == cr.ABSENT, r
    assert r["fetch"] == {"attempted": False, "ok": None, "detail": "", "remotes": {}}


def test_an_unreadable_remote_list_is_not_an_absence(tworem, monkeypatch):
    real = cr._git

    def fake(repo, *args, **kw):
        if args == ("remote",):
            return 1, "", "boom"
        return real(repo, *args, **kw)

    monkeypatch.setattr(cr, "_git", fake)
    r = _two(tworem, "dangling")
    assert r["verdict"] == cr.INCONCLUSIVE, r
    assert r["fetch"]["ok"] is False and r["fetch"]["remotes"] == {}
    assert "list" in r["fetch"]["detail"] and "boom" in r["fetch"]["detail"]


def _lonely_repo(root):
    """A clone with NO remote: a main branch and one commit that no branch holds."""
    work = Path(root) / "work"
    subprocess.run(["git", "init", "-q", "-b", "main", str(work)], check=True)
    _run(work, "config", "user.email", "fixture")
    _run(work, "config", "user.name", "fixture")
    _commit(work, "base.txt")
    _run(work, "checkout", "-q", "-b", "doomed")
    sha = _commit(work, "doomed.txt")
    _run(work, "checkout", "-q", "main")
    _run(work, "branch", "-q", "-D", "doomed")
    return str(work), sha


def test_a_clone_with_no_remote_has_nothing_to_mirror(tmp_path):
    work, sha = _lonely_repo(tmp_path)
    r = cr.triage(repo=work, sha=sha, target_ref="main", check_merged_pr=False)
    assert r["fetch"] == {"attempted": True, "ok": True, "detail": "", "remotes": {}}, r
    assert r["verdict"] == cr.ABSENT, r


def test_a_flat_mirror_from_before_the_per_remote_layout_is_still_read(tmp_path):
    work, sha = _lonely_repo(tmp_path)
    _run(work, "update-ref", "refs/remotes/_reach_workers/fixture/legacy-1", sha)
    r = cr.triage(repo=work, sha=sha, target_ref="main", do_fetch=False, check_merged_pr=False)
    assert r["verdict"] == cr.STRANDED_WORKER_REF, r
    assert r["containing_refs"]["worker"] == ["refs/remotes/_reach_workers/fixture/legacy-1"]
    assert r["containing_refs"]["remote_branches"] == []


def test_cli_reads_every_remote_by_default_and_a_repeated_flag_restricts_it(tmp_path):
    def run(repo, *extra):
        p = subprocess.run(
            [sys.executable, str(SCRIPT_DIR / "commit-reachability.py"),
             "--sha", repo["shas"]["second_only"], "--repo", repo["work"],
             "--target-ref", "origin/main", "--no-merged-pr-probe", *extra],
            capture_output=True, text=True, timeout=120)
        assert p.returncode == 0, p.stderr
        return json.loads(p.stdout)

    default = run(_two_remote_repo(tmp_path / "a"))
    assert default["verdict"] == cr.STRANDED_WORKER_REF, default
    assert set(default["fetch"]["remotes"]) == {"origin", "codehost"}
    only = run(_two_remote_repo(tmp_path / "b"), "--remote", "origin")
    assert only["verdict"] == cr.ABSENT, only
    assert set(only["fetch"]["remotes"]) == {"origin"}
    both = run(_two_remote_repo(tmp_path / "c"), "--remote", "origin", "--remote", "codehost")
    assert both["verdict"] == cr.STRANDED_WORKER_REF, both
    assert set(both["fetch"]["remotes"]) == {"origin", "codehost"}
