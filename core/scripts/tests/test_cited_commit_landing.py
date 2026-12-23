"""Tests for gates/cited_commit_landing.py: a closure row whose cited product-repo commit is on no remote ref
(g-378-19397).

Every repo here is real: a bare origin and its clone under pytest's tmp_path, so the fetch of the published
namespaces, the object-type read and the ref-containment read all run as they do on a fleet box. The forge is the
one fake: origin is a local path, so the git runner reads origin's URL as a forge remote and a stub answers the
forge's commit and pull-request reads.
"""
from __future__ import annotations

import functools
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

CORE_SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(CORE_SCRIPTS))
from gates import cited_commit_landing as cla  # noqa: E402

FORGE_URL = "https://github.com/acme/widget.git"
GIT_ENV = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}


def run_git(cwd, *args) -> str:
    p = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, env=GIT_ENV)
    assert p.returncode == 0, f"git {' '.join(args)}: {p.stderr}"
    return p.stdout.strip()


def new_repo(path: Path) -> Path:
    path.mkdir(parents=True)
    run_git(path, "init", "-q")
    return path


def commit(repo: Path, name: str) -> str:
    (repo / name).write_text(name + "\n", encoding="utf-8")
    run_git(repo, "add", name)
    run_git(repo, "commit", "-q", "-m", name)
    sha, again = run_git(repo, "rev-parse", "HEAD"), 0
    while not cla.is_sha_token(sha[:12]):  # 1 id in 280 opens with twelve digits: the scanner reads a number there
        again += 1
        run_git(repo, "commit", "-q", "--amend", "-m", f"{name} {again}")
        sha = run_git(repo, "rev-parse", "HEAD")
    return sha


def forge_git(argv):
    """The real git, except that origin's URL reads as a forge remote; the fetch still goes to the bare origin."""
    if argv[-3:] == ["remote", "get-url", "origin"]:
        return 0, FORGE_URL + "\n", ""
    return cla.run_cmd(argv)


def gh_says(known, prs=()):
    """A forge stub. known: False answers 422, None fails the read, True knows the commit and lists prs."""
    calls = []

    def gh(argv):
        calls.append(argv)
        path = argv[2]
        if path.endswith("/pulls"):
            return 0, json.dumps(list(prs)), ""
        if known is False:
            return 1, "", f"gh: No commit found for SHA: {path.rsplit('/', 1)[-1]} (HTTP 422)"
        if known is None:
            return 1, "", "error connecting to the forge"
        return 0, path.rsplit("/", 1)[-1] + "\n", ""

    gh.calls = calls
    return gh


@pytest.fixture
def ws(tmp_path):
    """A bare origin, one clone of it named widget under a workspace root, and a Mind repo, each holding one
    commit; origin's main holds the clone's first commit."""
    probe = subprocess.run(["git", "-C", str(tmp_path), "rev-parse", "--git-dir"], capture_output=True, text=True)
    # guard-1276: a git command in a dir no repo owns walks UP to the enclosing repo and runs there.
    assert probe.returncode != 0, f"tmp_path {tmp_path} sits inside a git repo; run with TMPDIR outside any repo"
    origin = tmp_path / "origin.git"
    run_git(tmp_path, "init", "-q", "--bare", str(origin))
    root = tmp_path / "ws"
    root.mkdir()
    run_git(tmp_path, "clone", "-q", str(origin), str(root / "widget"))
    clone = root / "widget"
    base = commit(clone, "a.txt")
    run_git(clone, "push", "-q", "origin", "HEAD:refs/heads/main")
    mind = new_repo(tmp_path / "mind")
    commit(mind, "m.txt")
    return {"root": root, "clone": clone, "origin": origin, "base": base, "mind": mind, "tmp": tmp_path}


def evaluate(ws, note, gh, git=forge_git):
    return cla.evaluate(note, clones={"widget": str(ws["clone"])}, mind_root=str(ws["mind"]), git=git, gh=gh)


# ─── the two instruments: FLAGGED only when the fetch AND the forge both say no ──────────────────────────────


def test_a_landed_commit_is_on_a_remote_ref(ws):
    sha = commit(ws["clone"], "b.txt")
    run_git(ws["clone"], "push", "-q", "origin", "HEAD:refs/heads/main")
    r = evaluate(ws, f"OUTCOME 1: MET — committed {sha[:12]} in widget.", gh_says(False))
    assert [x["sha"] for x in r["on_ref"]] == [sha[:12]] and r["flagged"] == [] and r["warn"] == []
    assert any(ref.startswith("refs/remotes/") for ref in r["on_ref"][0]["refs"])


def test_a_local_only_commit_the_forge_does_not_know_is_flagged_with_its_landing_path(ws):
    sha = commit(ws["clone"], "c.txt")
    r = evaluate(ws, f"OUTCOME 1: MET — committed {sha[:12]} in widget.", gh_says(False))
    assert len(r["flagged"]) == 1, r
    f = r["flagged"][0]
    assert (f["row"], f["repo"], f["placed_by"]) == (1, "widget", "object on this box")
    assert "no remote-tracking ref contains it" in f["why"] and "422" in f["why"]
    assert f"push the branch that holds {sha[:12]} to widget's origin" in f["landing_path"]
    assert r["read_at"].endswith("Z") and r["on_ref"] == [] and r["warn"] == []


def test_a_commit_on_a_worker_ref_only_is_on_a_remote_ref(ws):
    """The fetch mirrors every published namespace, not just heads: a commit pushed only to refs/workers/ is
    published, and the clone's own remote-tracking refs never see it."""
    sha = commit(ws["clone"], "w.txt")
    run_git(ws["clone"], "push", "-q", "origin", "HEAD:refs/workers/agent-a/s1")
    head = run_git(ws["clone"], "rev-parse", "HEAD")
    r = evaluate(ws, f"OUTCOME 1: MET — pushed {sha[:12]} (widget).", gh_says(False))
    assert [x["refs"] for x in r["on_ref"]] == [[f"{cla.MIRROR}/workers/agent-a/s1"]], r
    assert run_git(ws["clone"], "rev-parse", "HEAD") == head  # the read moved no checkout


def test_a_pull_request_that_holds_the_commit_counts_as_landed(ws):
    """A squash-merged pull request whose branch was deleted leaves its commit on no branch while its content
    shipped (guard-4502): the forge's pull-request read tells that case apart."""
    sha = commit(ws["clone"], "pr.txt")
    gh = gh_says(True, prs=[{"number": 7, "state": "closed", "merged": True}])
    r = evaluate(ws, f"OUTCOME 1: MET — merged {sha[:12]} in widget.", gh)
    assert [x["refs"] for x in r["on_ref"]] == [["pull request #7 (closed, merged)"]] and r["flagged"] == []


def test_the_forge_must_also_say_no(ws):
    """The control is the 422 that flags; a forge that knows the commit on no pull request, or a forge read that
    failed, leaves one signal and never a flag."""
    sha = commit(ws["clone"], "f.txt")
    note = f"OUTCOME 1: MET — committed {sha[:12]} in widget."
    assert len(evaluate(ws, note, gh_says(False))["flagged"]) == 1
    known = evaluate(ws, note, gh_says(True))
    assert known["flagged"] == [] and "guard-4502" in known["warn"][0]["why"]
    unread = evaluate(ws, note, gh_says(None))
    assert unread["flagged"] == [] and "did not settle it" in unread["warn"][0]["why"]


def test_a_failed_fetch_is_a_warning_and_never_a_flag(ws):
    sha = commit(ws["clone"], "g.txt")
    note = f"OUTCOME 1: MET — committed {sha[:12]} in widget."
    assert len(evaluate(ws, note, gh_says(False))["flagged"]) == 1  # the control: the same read, fetch working
    run_git(ws["clone"], "remote", "set-url", "origin", str(ws["tmp"] / "gone.git"))
    r = evaluate(ws, note, gh_says(False))
    assert r["flagged"] == [] and len(r["warn"]) == 1, r
    assert "the fetch of the published namespaces failed" in r["warn"][0]["why"]


# ─── what is read as a commit ──────────────────────────────────────────────────────────────────────────────


def test_a_tree_named_beside_its_repo_is_not_a_commit(ws):
    """Replayed over 641 closes, two false flags were tree objects ("tree <sha> equal to the tested tree"): the
    object's own type says so. The commit beside it in the same row is the control."""
    tree = run_git(ws["clone"], "rev-parse", "HEAD^{tree}")
    sha = commit(ws["clone"], "t.txt")
    r = evaluate(ws, f"OUTCOME 1: MET — committed {sha[:12]} in widget; tree {tree[:12]} in widget is the tested "
                     "tree.", gh_says(False))
    assert [x["sha"] for x in r["not_commit"]] == [tree[:12]] and "names a tree" in r["not_commit"][0]["why"]
    assert [x["sha"] for x in r["flagged"]] == [sha[:12]]


def test_a_token_after_a_word_that_names_something_else_is_not_read():
    note = ("OUTCOME 1: MET — pushed the fix; env prefix c0ffee42, recipe digest fd0011ee2233, driver.py "
            "9a8b7c6d5e4f, the merged dev tree 07a5a5a1a1d7, mergeCommit.oid 9427fcd443de, commit id 1234abcd.")
    assert [c["sha"] for c in cla.cited_shas(note)] == ["07a5a5a1a1d7", "9427fcd443de", "1234abcd"]


def test_only_met_rows_that_name_a_commit_are_read_for_hex_tokens():
    note = ("OUTCOME 1: MET — committed deadbeef, 12345678, https://example.invalid/commit/abcd1234ef and "
            "5555eee1.\nOUTCOME 2: NOT MET — committed 6666fff2, deferred to g-9-9.\n"
            "OUTCOME 3: MET — build 7777aaa3 green.")
    assert [(c["row"], c["sha"]) for c in cla.cited_shas(note)] == [(1, "5555eee1")]


def test_a_repo_name_goes_to_the_sha_it_sits_closest_to():
    """'s 20:42Z row shape: one sha per repo, each repo named after its own sha, and a first sha whose short
    name is no repo's directory name."""
    note = "OUTCOME 1: MET — Source: git commit 1111aaa1 (server), 2222bbb (repo-b), 3333ccc (repo-c)."
    hints = {c["sha"]: c["hints"] for c in cla.cited_shas(note, ["repo-b", "repo-c", "server-x"])}
    assert hints == {"1111aaa1": [], "2222bbb": ["repo-b"], "3333ccc": ["repo-c"]}


# ─── where a sha is read ───────────────────────────────────────────────────────────────────────────────────


def test_a_sha_the_mind_repo_holds_is_left_to_the_mind_checks(ws):
    m = run_git(ws["mind"], "rev-parse", "HEAD")
    gh = gh_says(False)
    r = evaluate(ws, f"OUTCOME 1: MET — committed {m[:12]} in widget.", gh)
    assert (r["mind"], r["flagged"], r["on_ref"], gh.calls) == (1, [], [], [])


def test_a_sha_made_on_another_box_is_read_in_the_repo_the_row_names(ws):
    sha = commit(new_repo(ws["tmp"] / "elsewhere"), "x.txt")
    named = evaluate(ws, f"OUTCOME 1: MET — committed {sha[:12]} (widget).", gh_says(False))
    assert [(x["placed_by"], x["repo"]) for x in named["flagged"]] == [("the repo the row names beside it",
                                                                         "widget")], named
    assert "in no published namespace" in named["flagged"][0]["why"]
    unnamed = evaluate(ws, f"OUTCOME 1: MET — committed {sha[:12]}.", gh_says(False))
    assert unnamed["flagged"] == [] and [u["sha"] for u in unnamed["unplaced"]] == [sha[:12]]


def test_two_checkouts_of_one_repo_are_one_repo_and_two_repos_are_not(ws):
    sha = commit(ws["clone"], "local.txt")
    copy = ws["root"] / "widget-copy"
    run_git(ws["tmp"], "clone", "-q", str(ws["origin"]), str(copy))
    run_git(copy, "fetch", "-q", str(ws["clone"]), "HEAD")
    clones = cla.product_clones([str(ws["root"])])
    assert set(clones) == {"widget", "widget-copy"}
    where = cla.place({"sha": sha, "hints": []}, clones, str(ws["mind"]), cla.run_cmd)
    assert (where["scope"], where["by"]) == ("product", "object on this box"), where
    run_git(new_repo(ws["root"] / "other"), "fetch", "-q", str(ws["clone"]), "HEAD")
    where = cla.place({"sha": sha, "hints": []}, cla.product_clones([str(ws["root"])]), str(ws["mind"]),
                      cla.run_cmd)
    assert where["scope"] == "unplaced" and "clones of 2 repos" in where["why"], where


# ─── through verify-preflight ──────────────────────────────────────────────────────────────────────────────


def _vp():
    spec = importlib.util.spec_from_file_location("verify_preflight_cited", CORE_SCRIPTS / "verify-preflight.py")
    vp = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(vp)
    return vp


def test_the_preflight_fails_a_close_that_cites_an_unpushed_commit_and_passes_it_once_pushed(ws):
    vp = _vp()
    sha = commit(ws["clone"], "e2e.txt")
    note = f"OUTCOME 1: MET — committed {sha[:12]} in widget."

    def record(argv, stdin=None):
        return 0, json.dumps([{"id": "g-1-1", "status": "in-progress", "outcome_note": note}]), ""

    read = functools.partial(cla.evaluate, git=forge_git, gh=gh_says(False))
    r = vp.check_cited_commits("g-1-1", None, record, evaluate=read, roots=[str(ws["root"])])
    assert (r["state"], r["data"]["flagged"]) == ("FAIL", 1), r
    assert r["findings"][0].startswith(f"OUTCOME 1: {sha[:12]} in widget: ") and "as of 20" in r["findings"][0]
    assert r["remedy"].startswith(f"push the branch that holds {sha[:12]} to widget's origin")
    run_git(ws["clone"], "push", "-q", "origin", "HEAD:refs/heads/main")
    r = vp.check_cited_commits("g-1-1", None, record, evaluate=read, roots=[str(ws["root"])])
    assert (r["state"], r["data"]["on_ref"], r["data"]["flagged"]) == ("PASS", 1, 0), r
