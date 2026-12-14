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
    assert r["containing_refs"] == {
        "worker": [], "remote_branches": [], "local_branches": []
    }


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
