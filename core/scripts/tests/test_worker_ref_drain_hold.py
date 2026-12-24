"""Tests for worker_ref_drain_hold.py and `worker-ref-consume.sh --merge <ref> --hold`
(g-306-506, unit (b)).

The hold route moves HEAD, so every test that lands something pins the whole result
against a real git fixture: the two parents, the tip's ancestry, each held path at its
pre-merge blob, and NO other path different from a plain merge. The by-record report is
pinned on pure values, because it is a report and never a decision: it must name an id
reused for a different goal (the g-306-284 occurrence 365 swap) as a reuse, never as a
change, and an unreadable ledger must still be held.

All git fixtures are self-contained tmp repos; no network, no daemon, no world store.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _bash_helpers import BASH  # noqa: E402  (guard-580: never bare "bash" argv)

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
import worker_ref_drain_hold as wh  # noqa: E402

CONSUME = SCRIPTS / "worker-ref-consume.sh"
HOLD_PY = SCRIPTS / "worker_ref_drain_hold.py"
ALPHA = "agents/alpha/aspirations.jsonl"
BRAVO = "agents/bravo/aspirations.jsonl"


def _run(cmd, cwd=None, env=None):
    e = os.environ.copy()
    if env:
        e.update(env)
    return subprocess.run(cmd, cwd=cwd, env=e, capture_output=True, text=True, timeout=120)


def _git(repo, *args):
    r = _run(["git", "-C", str(repo), *args])
    assert r.returncode == 0, f"git {args} failed: {r.stderr}"
    return r.stdout.strip()


def goal(gid, nonce, **extra):
    return dict({"id": gid, "alloc_nonce": nonce, "status": "pending", "title": "goal " + gid}, **extra)


def asp(aid, goals, **extra):
    return dict({"id": aid, "title": "aspiration " + aid, "goals": goals}, **extra)


def ledger(*rows):
    return "".join(json.dumps(r, sort_keys=True) + "\n" for r in rows)


def queue(a1="x", a3="y"):
    """A queue ledger of three aspirations, one line each. Edits to line 1 and line 3 merge
    cleanly in git (line 2 separates them); edits to one line conflict."""
    return ledger(asp("asp-001", [goal("g-001-01", "n01"), goal("g-001-02", "n02", note=a1)]),
                  asp("asp-002", [goal("g-002-01", "n21")]),
                  asp("asp-003", [goal("g-003-01", "n31", note=a3)]))


class Fx:
    def __init__(self, origin, work, base):
        self.origin, self.work, self.base = origin, work, base

    def write(self, files):
        for rel, text in files.items():
            p = Path(self.work) / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text)

    def commit_main(self, files, msg="main change"):
        self.write(files)
        _git(self.work, "add", "-A")
        _git(self.work, "commit", "-q", "-m", msg)
        return _git(self.work, "rev-parse", "HEAD")

    def tip(self, sid, files, delete=(), chmod=()):
        """One commit forked from the BASE commit (so main can move after it), pushed to
        refs/workers/alpha/<sid> and held as a local ref of the same name."""
        _git(self.work, "checkout", "-q", "-b", "tmp-" + sid, self.base)
        self.write(files)
        for c in chmod:
            (Path(self.work) / c).chmod(0o755)
        for d in delete:
            _git(self.work, "rm", "-q", "--", d)
        _git(self.work, "add", "-A")
        for c in chmod:      # the index too, where the filesystem has no mode bits (core.fileMode false)
            _git(self.work, "update-index", "--chmod=+x", c)
        _git(self.work, "commit", "-q", "-m", "worker " + sid)
        sha = _git(self.work, "rev-parse", "HEAD")
        _git(self.work, "push", "-q", "origin", f"{sha}:refs/workers/alpha/{sid}")
        _git(self.work, "update-ref", f"refs/workers/alpha/{sid}", sha)
        _git(self.work, "checkout", "-q", "main")
        _git(self.work, "branch", "-q", "-D", "tmp-" + sid)
        return sha

    def ref(self, sid):
        return f"refs/workers/alpha/{sid}"

    def head(self):
        return _git(self.work, "rev-parse", "HEAD")

    def blob(self, rev, path):
        return _git(self.work, "rev-parse", f"{rev}:{path}")

    def hold(self, sid, *extra):
        return _run([sys.executable, str(HOLD_PY), "hold", "--repo", str(self.work), "--ref", self.ref(sid), *extra])

    def consume(self, *args):
        return _run([BASH, CONSUME.as_posix(), "--repo", str(self.work), "--no-fetch", *args])

    def plain_merge_tree(self, sid):
        r = _run(["git", "-C", str(self.work), "merge-tree", "--write-tree", "HEAD", self.ref(sid)])
        assert r.returncode == 0, r.stdout + r.stderr
        return r.stdout.splitlines()[0]

    def refs(self):
        return _git(self.work, "for-each-ref", "--format=%(refname) %(objectname)")


@pytest.fixture()
def fx(tmp_path):
    origin, work = tmp_path / "origin.git", tmp_path / "work"
    assert _run(["git", "init", "-q", "--bare", "--initial-branch=main", str(origin)]).returncode == 0
    assert _run(["git", "clone", "-q", str(origin), str(work)]).returncode == 0
    _git(work, "config", "user.email", "t@t")
    _git(work, "config", "user.name", "t")
    _git(work, "checkout", "-q", "-b", "main")
    (work / "f.txt").write_text("a\nb\nc\n")
    (work / "other.txt").write_text("o\n")
    for rel in (ALPHA, BRAVO):
        (work / rel).parent.mkdir(parents=True, exist_ok=True)
        (work / rel).write_text(queue())
    _git(work, "add", ".")
    _git(work, "commit", "-q", "-m", "base")
    _git(work, "push", "-q", "origin", "main")
    return Fx(origin, work, _git(work, "rev-parse", "HEAD"))


# ---------------------------------------------------------------- the by-record report

def _cmp(h_rows, m_rows):
    return wh.compare_ledgers(ledger(*h_rows).encode(), ledger(*m_rows).encode())


def test_equal_records_with_other_key_order_and_spacing_are_equal():
    head = b'{"id":"asp-001","goals":[{"id":"g-001-01","alloc_nonce":"n01"}]}\n'
    merged = b'{ "goals": [ {"alloc_nonce": "n01", "id": "g-001-01"} ], "id": "asp-001" }\n'
    res = wh.compare_ledgers(head, merged)
    assert res["status"] == "equal" and res["changed"] == [] and res["keyed"] is True


def test_goal_added_dropped_and_changed_are_counted_by_key():
    h = asp("asp-001", [goal("g-1", "n1"), goal("g-2", "n2"), goal("g-3", "n3")])
    m = asp("asp-001", [goal("g-1", "n1"), goal("g-3", "n3", status="completed"), goal("g-4", "n4")])
    res = _cmp([h], [m])
    g = res["changed"][0]["goals"]
    assert res["status"] == "differs"
    assert (g["added"], g["dropped"], g["reuse"]) == (["g-4"], ["g-2"], [])
    assert g["changed"] == [{"id": "g-3", "fields": ["status"]}]
    assert res["changed"][0]["fields"] == []  # the goals are reported under "goals", not as a field


def test_diff_goals_of_equal_lists_is_not_order_only():
    same = [goal("g-1", "n1"), goal("g-2", "n2")]
    d = wh.diff_goals(same, [dict(g) for g in same])
    assert d == {"added": [], "dropped": [], "reuse": [], "changed": [], "order_only": False}


def test_a_goals_field_on_one_side_only_is_a_changed_field():
    bare, full = {"id": "asp-001", "title": "t"}, asp("asp-001", [goal("g-1", "n1")], title="t")
    for h, m in ((bare, full), (full, bare)):
        d = _cmp([h], [m])["changed"][0]
        assert d["goals"] is None and d["fields"] == ["goals"]


def test_an_id_reused_for_a_different_goal_is_a_reuse_not_a_change():
    # The occurrence 365 swap: HEAD's  moved to  and the tip's own goal took 443.
    h = asp("asp-001", [goal("g-001-443", "aaa")])
    m = asp("asp-001", [goal("g-001-443", "bbb"), goal("g-001-445", "aaa")])
    g = _cmp([h], [m])["changed"][0]["goals"]
    assert g["reuse"] == [{"id": "g-001-443", "head_nonce": "aaa", "merged_nonce": "bbb"}]
    assert g["added"] == ["g-001-445"] and g["changed"] == [] and g["dropped"] == []


def test_goal_order_alone_is_order_only():
    h = asp("asp-001", [goal("g-1", "n1"), goal("g-2", "n2")])
    m = asp("asp-001", [goal("g-2", "n2"), goal("g-1", "n1")])
    res = _cmp([h], [m])
    assert res["status"] == "order-only" and res["changed"][0]["goals"]["order_only"] is True


def test_record_order_alone_is_order_only():
    a, b = asp("asp-001", [goal("g-1", "n1")]), asp("asp-002", [goal("g-2", "n2")])
    res = _cmp([a, b], [b, a])
    assert res["status"] == "order-only" and res["added"] == [] and res["changed"] == []


def test_an_aspiration_field_change_with_equal_goals_is_named():
    h = asp("asp-001", [goal("g-1", "n1")], progress="1/2")
    m = asp("asp-001", [goal("g-1", "n1")], progress="2/3")
    res = _cmp([h], [m])
    assert res["status"] == "differs"
    assert res["changed"][0]["fields"] == ["progress"] and res["changed"][0]["goals"] is None


def test_aspirations_added_and_dropped_are_listed():
    res = _cmp([asp("asp-001", []), asp("asp-002", [])], [asp("asp-002", []), asp("asp-003", [])])
    assert (res["added"], res["dropped"], res["status"]) == (["asp-003"], ["asp-001"], "differs")


def test_an_unparsable_line_is_unreadable_and_names_the_line():
    res = wh.compare_ledgers(b'{"id":"a"}\n', b'{"id":"a"}\nnot json\n')
    assert res["status"] == "unreadable" and "line 2" in res["reason"]


def test_blank_lines_are_ignored():
    res = wh.compare_ledgers(b'{"id":"a"}\n\n   \n{"id":"b"}\n', b'{"id":"a"}\n{"id":"b"}\n')
    assert res["status"] == "equal" and res["head_records"] == 2


def test_rows_with_no_id_fall_back_to_line_counts():
    res = wh.compare_ledgers(b'{"x":1}\n{"x":2}\n', b'{"x":2}\n{"x":3}\n{"x":4}\n')
    assert res["keyed"] is False and res["status"] == "differs"
    assert (res["lines_added"], res["lines_dropped"]) == (2, 1)


def test_unkeyed_rows_in_another_order_are_order_only():
    assert wh.compare_ledgers(b'{"x":1}\n{"x":2}\n', b'{"x":2}\n{"x":1}\n')["status"] == "order-only"


def test_a_repeated_aspiration_id_makes_the_ledger_unkeyed():
    res = wh.compare_ledgers(b'{"id":"a","v":1}\n{"id":"a","v":2}\n', b'{"id":"a","v":1}\n')
    assert res["keyed"] is False and res["lines_dropped"] == 1


def test_goals_that_cannot_be_keyed_are_reported_as_a_changed_field():
    h = asp("asp-001", [{"title": "no id"}])
    m = asp("asp-001", [{"title": "no id either"}])
    d = _cmp([h], [m])["changed"][0]
    assert d["goals"] is None and "goals" in d["fields"]


@pytest.mark.parametrize("res,needle", [
    ({"status": "unreadable", "reason": "line 2 does not parse (x)"}, "UNREADABLE"),
    ({"status": "equal"}, "differ in bytes only"),
    ({"status": "order-only"}, "order only"),
    ({"status": "differs", "keyed": False, "lines_added": 2, "lines_dropped": 1}, "lines +2 -1"),
])
def test_render_report_one_line_per_status(res, needle):
    assert needle in wh.render_report(res)


def test_render_report_names_a_reuse_with_both_nonces():
    h = asp("asp-001", [goal("g-9", "aaa")])
    m = asp("asp-001", [goal("g-9", "bbb")])
    line = wh.render_report(_cmp([h], [m]))
    assert "ID REUSED" in line and "g-9 (nonce aaa -> bbb)" in line and "goals +0 -0 ~0" in line


def test_render_report_caps_a_long_list_but_counts_all():
    h = [asp("asp-%03d" % i, []) for i in range(20)]
    line = wh.render_report(_cmp([], h))
    assert "records +20 -0 ~0" in line and "(+12 more)" in line


def test_render_report_cap_boundary():
    eight = wh.render_report(_cmp([], [asp("asp-%03d" % i, []) for i in range(8)]))
    nine = wh.render_report(_cmp([], [asp("asp-%03d" % i, []) for i in range(9)]))
    assert "more)" not in eight and "(+1 more)" in nine


def test_render_report_names_dropped_records_and_changed_fields():
    line = wh.render_report(_cmp([asp("asp-001", [], progress="1"), asp("asp-002", [])],
                                 [asp("asp-001", [], progress="2")]))
    assert "records dropped asp-002" in line and "record fields asp-001: progress" in line


@pytest.mark.parametrize("raw,want", [
    ("agents/alpha/x.jsonl", "agents/alpha/x.jsonl"), ("./a/../b/c", "b/c"), ("a\\b", "a/b"),
    ("", None), ("/etc/passwd", None), ("../x", None), (".", None), ("a/../../x", None),
])
def test_clean_path(raw, want):
    assert wh.clean_path(raw) == want


def test_queue_pattern_matches_only_an_agents_aspirations_ledger():
    ok = ["agents/alpha/aspirations.jsonl", "agents/x-y/aspirations.jsonl"]
    no = ["aspirations.jsonl", "agents/alpha/sub/aspirations.jsonl", "agents/alpha/aspirations.jsonl.bak",
          "agents/aspirations.jsonl", "world/agents/alpha/aspirations.jsonl"]
    assert all(wh.QUEUE_RE.match(p) for p in ok) and not any(wh.QUEUE_RE.match(p) for p in no)


def test_exit_codes():
    assert wh.exit_code({"verdict": "LANDED"}) == 0 and wh.exit_code({"verdict": "WOULD LAND"}) == 0
    assert wh.exit_code({"verdict": "ALREADY MERGED"}) == 0
    assert wh.exit_code({"verdict": "REFUSED"}) == 3 and wh.exit_code({"verdict": "ASSERT FAILED"}) == 4


# ---------------------------------------------------------------- the route, on real git

def _diverge(fx):
    """HEAD edits queue line 1; the tip (forked at the base) edits queue line 3 and f.txt.
    Git merges the two cleanly, so a plain merge would apply the tip's line."""
    fx.commit_main({ALPHA: queue(a1="live-edit")}, "live queue edit on main")
    return fx.tip("t1", {ALPHA: queue(a3="tip-edit"), "f.txt": "a\nb\nc\nd\n"})


def test_hold_lands_the_tip_and_keeps_the_queue_at_heads_blob(fx):
    tip = _diverge(fx)
    pre = fx.head()
    pre_blob = fx.blob(pre, ALPHA)
    mtree = fx.plain_merge_tree("t1")
    r = fx.hold("t1")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "drain hold: LANDED" in r.stdout
    assert fx.blob("HEAD", ALPHA) == pre_blob
    assert (Path(fx.work) / "f.txt").read_text() == "a\nb\nc\nd\n"
    assert "live-edit" in (Path(fx.work) / ALPHA).read_text() and "tip-edit" not in (Path(fx.work) / ALPHA).read_text()
    assert _git(fx.work, "rev-parse", "HEAD^1") == pre and _git(fx.work, "rev-parse", "HEAD^2") == tip
    assert _run(["git", "-C", str(fx.work), "merge-base", "--is-ancestor", tip, "HEAD"]).returncode == 0
    # The whole claim: against a plain merge ONLY the held path differs.
    assert _git(fx.work, "diff", "--name-only", mtree, "HEAD").splitlines() == [ALPHA]
    assert _git(fx.work, "status", "--porcelain") == ""


def test_the_report_says_what_the_hold_kept_out(fx):
    _diverge(fx)
    r = fx.hold("t1")
    assert f"held {ALPHA}: records +0 -0 ~1" in r.stdout
    assert "goals +0 -0 ~1" in r.stdout


def test_a_tip_that_touches_no_queue_ledger_is_a_plain_merge(fx):
    fx.commit_main({"other.txt": "o2\n"})
    fx.tip("t1", {"f.txt": "a\nb\nc\nd\n"})
    mtree = fx.plain_merge_tree("t1")
    r = fx.hold("t1")
    assert r.returncode == 0, r.stdout + r.stderr
    assert _git(fx.work, "rev-parse", "HEAD^{tree}") == mtree
    assert "nothing held back" in r.stdout and "held 0 of 2" in r.stdout


def test_every_tracked_queue_ledger_is_held(fx):
    fx.commit_main({"other.txt": "o2\n"})
    fx.tip("t1", {ALPHA: queue(a3="tip-a"), BRAVO: queue(a3="tip-b")})
    pre = fx.head()
    r = fx.hold("t1")
    assert r.returncode == 0, r.stdout + r.stderr
    assert fx.blob("HEAD", ALPHA) == fx.blob(pre, ALPHA) and fx.blob("HEAD", BRAVO) == fx.blob(pre, BRAVO)
    assert "held 2 of 2" in r.stdout


def test_a_queue_ledger_new_in_the_tip_lands(fx):
    # Nothing at HEAD to hold it at, and no lineage to go stale: the new file lands.
    fx.tip("t1", {"agents/charlie/aspirations.jsonl": queue(), "f.txt": "a\nb\nc\nd\n"})
    r = fx.hold("t1")
    assert r.returncode == 0, r.stdout + r.stderr
    assert (Path(fx.work) / "agents/charlie/aspirations.jsonl").read_text() == queue()


def test_hold_path_holds_another_tracked_file(fx):
    fx.commit_main({"agents/alpha/changelog.jsonl": ledger({"id": "c1"})})
    fx.base = fx.head()
    fx.commit_main({"agents/alpha/changelog.jsonl": ledger({"id": "c1"}, {"id": "c2"})})
    fx.tip("t1", {"agents/alpha/changelog.jsonl": ledger({"id": "c0"}, {"id": "c1"}), "f.txt": "a\nb\nc\nd\n"})
    pre = fx.head()
    r = fx.hold("t1", "--hold-path", "agents/alpha/changelog.jsonl", "--allow-loses-records")
    assert r.returncode == 0, r.stdout + r.stderr
    assert fx.blob("HEAD", "agents/alpha/changelog.jsonl") == fx.blob(pre, "agents/alpha/changelog.jsonl")
    assert "held agents/alpha/changelog.jsonl: records +1 -0" in r.stdout


@pytest.mark.parametrize("bad", ["no-such-file.jsonl", "agents", "../escape", "/abs/path"])
def test_a_hold_path_that_is_not_a_tracked_file_is_refused(fx, bad):
    fx.tip("t1", {"f.txt": "a\nb\nc\nd\n"})
    pre = fx.head()
    r = fx.hold("t1", "--hold-path", bad)
    assert r.returncode == 3 and "REFUSED (held-set-unreadable)" in r.stdout
    assert fx.head() == pre


def test_a_deletion_by_the_tip_is_held(fx):
    fx.commit_main({"other.txt": "o2\n"})
    fx.tip("t1", {"f.txt": "a\nb\nc\nd\n"}, delete=[BRAVO])
    r = fx.hold("t1")
    assert r.returncode == 0, r.stdout + r.stderr
    assert f"held {BRAVO}: the merge result DELETES this path" in r.stdout
    assert (Path(fx.work) / BRAVO).exists()


def test_an_unreadable_ledger_is_still_held(fx):
    fx.commit_main({"other.txt": "o2\n"})
    fx.tip("t1", {ALPHA: "{not json\n"})
    pre = fx.head()
    r = fx.hold("t1")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "UNREADABLE" in r.stdout and fx.blob("HEAD", ALPHA) == fx.blob(pre, ALPHA)


def test_a_path_with_a_space_can_be_held(fx):
    name = "agents/alpha/my ledger.jsonl"
    fx.commit_main({name: ledger({"id": "a"})})
    fx.base = fx.head()
    fx.commit_main({"other.txt": "o2\n"})
    fx.tip("t1", {name: ledger({"id": "a"}, {"id": "b"}), "f.txt": "a\nb\nc\nd\n"})
    pre = fx.head()
    r = fx.hold("t1", "--hold-path", name, "--allow-loses-records")
    assert r.returncode == 0, r.stdout + r.stderr
    assert fx.blob("HEAD", name) == fx.blob(pre, name)


def test_the_mode_of_a_held_path_is_heads_mode(fx):
    fx.commit_main({"other.txt": "o2\n"})
    (Path(fx.work) / ALPHA).chmod(0o755)
    _git(fx.work, "add", "-A")
    _git(fx.work, "update-index", "--chmod=+x", ALPHA)      # the index too, where the filesystem has no mode bits
    _git(fx.work, "commit", "-q", "-m", "make the queue executable")
    fx.tip("t1", {ALPHA: queue(a3="tip-edit")})
    r = fx.hold("t1")
    assert r.returncode == 0, r.stdout + r.stderr
    assert _git(fx.work, "ls-tree", "HEAD", "--", ALPHA).startswith("100755 ")


def test_a_mode_only_change_to_a_held_path_is_held(fx):
    fx.commit_main({"other.txt": "o2\n"})
    fx.tip("t1", {"f.txt": "a\nb\nc\nd\n"}, chmod=[ALPHA])
    assert _git(fx.work, "ls-tree", fx.ref("t1"), "--", ALPHA).startswith("100755 ")
    r = fx.hold("t1")
    assert r.returncode == 0, r.stdout + r.stderr
    assert f"held {ALPHA}: the merge result changes only the file mode (100644 -> 100755)" in r.stdout
    assert _git(fx.work, "ls-tree", "HEAD", "--", ALPHA).startswith("100644 ")


def test_the_report_reads_head_to_merge_result_not_the_reverse(fx):
    # The tip ADDS a goal HEAD lacks: the merge result has one more, so the report says +1, not -1.
    grown = ledger(asp("asp-001", [goal("g-001-01", "n01"), goal("g-001-02", "n02", note="x")]),
                   asp("asp-002", [goal("g-002-01", "n21")]),
                   asp("asp-003", [goal("g-003-01", "n31", note="y"), goal("g-003-02", "n32")]))
    fx.commit_main({"other.txt": "o2\n"})
    fx.tip("t1", {ALPHA: grown})
    r = fx.hold("t1")
    assert f"held {ALPHA}: records +0 -0 ~1; goals +1 -0 ~0" in r.stdout


def test_an_unreadable_blob_is_held_without_a_report(fx, monkeypatch):
    fx.commit_main({"other.txt": "o2\n"})
    fx.tip("t1", {ALPHA: queue(a3="tip-edit")})
    monkeypatch.setattr(wh, "_blob", lambda repo, oid: None)
    res = wh.run_hold(str(fx.work), fx.ref("t1"))
    row = [x for x in res["held"] if x["path"] == ALPHA][0]
    assert res["verdict"] == "LANDED" and "a blob could not be read" in row["report"]


def test_a_failing_commit_tree_is_refused_and_nothing_moves(fx):
    fx.commit_main({"other.txt": "o2\n"})
    fx.tip("t1", {"f.txt": "a\nb\nc\nd\n"})
    _git(fx.work, "config", "--unset", "user.email")
    _git(fx.work, "config", "--unset", "user.name")
    pre, refs = fx.head(), fx.refs()
    env = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull, "GIT_CONFIG_COUNT": "1",
           "GIT_CONFIG_KEY_0": "user.useConfigOnly", "GIT_CONFIG_VALUE_0": "true"}
    for k in ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL", "EMAIL"):
        env[k] = ""
    r = _run([sys.executable, str(HOLD_PY), "hold", "--repo", str(fx.work), "--ref", fx.ref("t1")], env=env)
    assert r.returncode == 3 and "REFUSED (commit-tree-failed)" in r.stdout, r.stdout + r.stderr
    _untouched(fx, pre, refs)


def test_an_unreadable_ancestry_is_refused(fx, monkeypatch):
    fx.tip("t1", {"f.txt": "a\nb\nc\nd\n"})
    pre, refs = fx.head(), fx.refs()
    monkeypatch.setattr(wh, "_is_ancestor", lambda repo, a, b: None)
    res = wh.run_hold(str(fx.work), fx.ref("t1"))
    assert res["verdict"] == "REFUSED" and res["code"] == "ancestry-unreadable"
    _untouched(fx, pre, refs)


def test_an_unreadable_merge_result_is_refused(fx, monkeypatch):
    fx.tip("t1", {"f.txt": "a\nb\nc\nd\n"})
    pre, refs = fx.head(), fx.refs()
    real, calls = wh.ls_tree, {"n": 0}

    def flaky(repo, commit, *specs, recursive=False):
        calls["n"] += 1
        return (None, "boom") if calls["n"] == 2 else real(repo, commit, *specs, recursive=recursive)

    monkeypatch.setattr(wh, "ls_tree", flaky)
    res = wh.run_hold(str(fx.work), fx.ref("t1"))
    assert res["code"] == "merge-tree-unreadable" and "boom" in res["text"]
    _untouched(fx, pre, refs)


def test_an_unborn_head_is_refused(tmp_path):
    work = tmp_path / "w"
    assert _run(["git", "init", "-q", "--initial-branch=main", str(work)]).returncode == 0
    _git(work, "config", "user.email", "t@t")
    _git(work, "config", "user.name", "t")
    commit = _git(work, "commit-tree", _git(work, "hash-object", "-t", "tree", os.devnull), "-m", "x")
    _git(work, "update-ref", "refs/workers/alpha/x", commit)
    res = wh.run_hold(str(work), "refs/workers/alpha/x")
    assert res["verdict"] == "REFUSED" and res["code"] == "head-unresolved"


def test_an_unreadable_index_is_refused(fx):
    fx.tip("t1", {"f.txt": "a\nb\nc\nd\n"})
    (Path(fx.work) / ".git" / "index").write_bytes(b"not an index")
    pre = _git(fx.work, "rev-parse", "HEAD")
    res = wh.run_hold(str(fx.work), fx.ref("t1"))
    assert res["verdict"] == "REFUSED" and res["code"] == "index-unreadable"
    assert _git(fx.work, "rev-parse", "HEAD") == pre


def test_a_repo_with_no_agents_dir_is_a_plain_merge(tmp_path):
    origin, work = tmp_path / "o.git", tmp_path / "w"
    assert _run(["git", "init", "-q", "--bare", "--initial-branch=main", str(origin)]).returncode == 0
    assert _run(["git", "clone", "-q", str(origin), str(work)]).returncode == 0
    _git(work, "config", "user.email", "t@t")
    _git(work, "config", "user.name", "t")
    _git(work, "checkout", "-q", "-b", "main")
    (work / "f.txt").write_text("a\n")
    _git(work, "add", ".")
    _git(work, "commit", "-q", "-m", "base")
    base = _git(work, "rev-parse", "HEAD")
    f = Fx(origin, work, base)
    f.commit_main({"other.txt": "o\n"})
    f.tip("t1", {"f.txt": "a\nb\n"})
    r = f.hold("t1")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "held 0 of 0" in r.stdout and (work / "f.txt").read_text() == "a\nb\n"


def test_the_merge_commit_message_names_the_tip_and_the_held_paths(fx):
    tip = _diverge(fx)
    fx.hold("t1")
    msg = _git(fx.work, "log", "-1", "--format=%B")
    assert f"(tip {tip[:12]})" in msg and ALPHA in msg and "guard-6539" in msg


# ---------------------------------------------------------------- refusals change nothing

def _untouched(fx, pre, refs_before):
    assert fx.head() == pre and fx.refs() == refs_before


def test_a_conflict_in_an_ordinary_path_is_refused(fx):
    fx.commit_main({"f.txt": "a\nB\nc\n"})
    fx.tip("t1", {"f.txt": "a\nX\nc\n"})
    pre, refs = fx.head(), fx.refs()
    r = fx.hold("t1")
    assert r.returncode == 3 and "REFUSED (merge-conflict)" in r.stdout and "f.txt" in r.stdout
    _untouched(fx, pre, refs)


def test_a_conflict_in_a_held_path_is_refused_too(fx):
    # Holding would resolve it, but the route does not resolve conflicts: a plain --merge does.
    fx.commit_main({ALPHA: queue(a1="live-edit")})
    fx.tip("t1", {ALPHA: queue(a1="tip-edit")})
    pre, refs = fx.head(), fx.refs()
    r = fx.hold("t1")
    assert r.returncode == 3 and "REFUSED (merge-conflict)" in r.stdout and ALPHA in r.stdout
    _untouched(fx, pre, refs)


def test_a_staged_file_is_refused_and_the_message_says_how_to_unstage(fx):
    fx.tip("t1", {"f.txt": "a\nb\nc\nd\n"})
    (Path(fx.work) / "staged.txt").write_text("s\n")
    _git(fx.work, "add", "staged.txt")
    pre, refs = fx.head(), fx.refs()
    r = fx.hold("t1")
    assert r.returncode == 3 and "REFUSED (index-not-empty)" in r.stdout
    assert "git reset --" in r.stdout and "guard-6171" in r.stdout
    _untouched(fx, pre, refs)
    assert _git(fx.work, "diff", "--cached", "--name-only") == "staged.txt"


def test_an_audited_tip_that_is_not_the_refs_tip_is_refused(fx):
    tip = fx.tip("t1", {"f.txt": "a\nb\nc\nd\n"})
    pre, refs = fx.head(), fx.refs()
    r = fx.hold("t1", "--audited-tip", ("0" if tip[0] != "0" else "1") * 12)
    assert r.returncode == 3 and "REFUSED (tip-moved)" in r.stdout and "moved since you audited" in r.stdout
    _untouched(fx, pre, refs)


def test_an_audited_tip_that_is_a_prefix_of_the_tip_is_accepted(fx):
    tip = fx.tip("t1", {"f.txt": "a\nb\nc\nd\n"})
    r = fx.hold("t1", "--audited-tip", tip[:12].upper())
    assert r.returncode == 0, r.stdout + r.stderr


def test_an_audited_tip_that_is_not_twelve_hex_characters_is_refused(fx):
    fx.tip("t1", {"f.txt": "a\nb\nc\nd\n"})
    pre = fx.head()
    for bad in ("abc", "zzzzzzzzzzzz"):
        r = fx.hold("t1", "--audited-tip", bad)
        assert r.returncode == 3 and "REFUSED (audited-tip-invalid)" in r.stdout
    assert fx.head() == pre


def test_an_unresolvable_ref_is_refused(fx):
    pre = fx.head()
    r = _run([sys.executable, str(HOLD_PY), "hold", "--repo", str(fx.work), "--ref", "refs/workers/alpha/nope"])
    assert r.returncode == 3 and "REFUSED (ref-unresolved)" in r.stdout and fx.head() == pre


def test_a_tip_already_in_head_is_a_noop(fx):
    tip = fx.tip("t1", {"f.txt": "a\nb\nc\nd\n"})
    _git(fx.work, "merge", "-q", "--no-edit", tip)
    pre, refs = fx.head(), fx.refs()
    r = fx.hold("t1")
    assert r.returncode == 0 and "ALREADY MERGED" in r.stdout
    _untouched(fx, pre, refs)


def test_unrelated_history_is_refused(fx):
    empty = _git(fx.work, "hash-object", "-t", "tree", "/dev/null")
    orphan = _git(fx.work, "commit-tree", empty, "-m", "orphan")
    _git(fx.work, "update-ref", "refs/workers/alpha/orph", orphan)
    pre, refs = fx.head(), fx.refs()
    r = fx.hold("orph")
    assert r.returncode == 3 and "REFUSED (merge-tree-error)" in r.stdout
    _untouched(fx, pre, refs)


def test_a_hold_path_that_is_a_symlink_is_refused(fx):
    if os.name == "nt":   # os.symlink needs a privilege on Windows: write the mode-120000 entry into the index
        oid = subprocess.run(["git", "-C", str(fx.work), "hash-object", "-w", "--stdin"], input="f.txt",
                             capture_output=True, text=True, check=True).stdout.strip()
        _git(fx.work, "update-index", "--add", "--cacheinfo", f"120000,{oid},link.jsonl")
        _git(fx.work, "checkout", "--", "link.jsonl")    # core.symlinks false: the link text as a plain file
    else:
        os.symlink("f.txt", Path(fx.work) / "link.jsonl")
        _git(fx.work, "add", "link.jsonl")
    _git(fx.work, "commit", "-q", "-m", "a symlink")
    fx.tip("t1", {"f.txt": "a\nb\nc\nd\n"})
    pre = fx.head()
    r = fx.hold("t1", "--hold-path", "link.jsonl")
    assert r.returncode == 3 and "REFUSED (held-set-unreadable)" in r.stdout and "regular file" in r.stdout
    assert fx.head() == pre


def test_a_held_tree_that_differs_outside_the_held_set_is_refused(fx, monkeypatch):
    # The guard behind the build: if the held tree ever differs from the plain merge result at a
    # path that is not held, nothing is committed.
    fx.commit_main({"other.txt": "o2\n"})
    fx.tip("t1", {"f.txt": "a\nb\nc\nd\n"})
    pre, refs = fx.head(), fx.refs()
    wrong = _git(fx.work, "rev-parse", "HEAD^{tree}")
    monkeypatch.setattr(wh, "build_held_tree", lambda repo, merged, entries: (wrong, ""))
    res = wh.run_hold(str(fx.work), fx.ref("t1"))
    assert res["verdict"] == "REFUSED" and res["code"] == "held-tree-wrong" and "f.txt" in res["text"]
    _untouched(fx, pre, refs)


def test_a_held_tree_that_cannot_be_built_is_refused(fx, monkeypatch):
    fx.tip("t1", {"f.txt": "a\nb\nc\nd\n"})
    pre, refs = fx.head(), fx.refs()
    monkeypatch.setattr(wh, "build_held_tree", lambda repo, merged, entries: (None, "read-tree: boom"))
    res = wh.run_hold(str(fx.work), fx.ref("t1"))
    assert res["code"] == "held-tree-failed" and "boom" in res["text"]
    _untouched(fx, pre, refs)


def test_a_refusal_in_json_mode_carries_the_code(fx):
    r = _run([sys.executable, str(HOLD_PY), "hold", "--repo", str(fx.work), "--ref", "refs/workers/alpha/none", "--json"])
    doc = json.loads(r.stdout)
    assert r.returncode == 3 and doc["verdict"] == "REFUSED" and doc["code"] == "ref-unresolved"


def test_an_uncommitted_change_the_merge_would_overwrite_is_refused_and_kept(fx):
    fx.commit_main({"other.txt": "o2\n"})
    fx.tip("t1", {"f.txt": "a\nb\nc\nd\n"})
    (Path(fx.work) / "f.txt").write_text("a\nb\nc\nmine\n")
    pre = fx.head()
    r = fx.hold("t1")
    assert r.returncode == 3 and "REFUSED (ff-refused)" in r.stdout and "commit your OWN churn" in r.stdout
    # git's own last lines ride in the message: the file git names is not in the fixed text
    refusal = [ln for ln in r.stdout.splitlines() if "REFUSED (ff-refused)" in ln]
    assert len(refusal) == 1 and "f.txt" in refusal[0], r.stdout
    assert fx.head() == pre and (Path(fx.work) / "f.txt").read_text() == "a\nb\nc\nmine\n"


def test_a_dirty_queue_ledger_does_not_block_the_hold_and_survives_it(fx):
    # The live queue is rewritten by the running session all day. A plain --merge that changes
    # it refuses; the hold never touches a held path, so the uncommitted edit stays.
    fx.commit_main({"other.txt": "o2\n"})
    fx.tip("t1", {ALPHA: queue(a3="tip-edit"), "f.txt": "a\nb\nc\nd\n"})
    (Path(fx.work) / ALPHA).write_text(queue(a1="uncommitted-live-edit"))
    r = fx.hold("t1")
    assert r.returncode == 0, r.stdout + r.stderr
    assert (Path(fx.work) / ALPHA).read_text() == queue(a1="uncommitted-live-edit")
    assert (Path(fx.work) / "f.txt").read_text() == "a\nb\nc\nd\n"


def test_a_plain_merge_of_the_same_dirty_queue_is_refused(fx):
    # The control for the test above: the same state, the plain route.
    fx.commit_main({"other.txt": "o2\n"})
    fx.tip("t1", {ALPHA: queue(a3="tip-edit")})
    (Path(fx.work) / ALPHA).write_text(queue(a1="uncommitted-live-edit"))
    r = _run(["git", "-C", str(fx.work), "merge", "--no-edit", fx.ref("t1")])
    assert r.returncode != 0 and "would be overwritten" in r.stderr


# ---------------------------------------------------------------- dry run, json, assertions

def test_dry_run_builds_the_tree_and_moves_nothing(fx):
    _diverge(fx)
    pre, refs = fx.head(), fx.refs()
    r = fx.hold("t1", "--dry-run")
    assert r.returncode == 0 and "WOULD LAND" in r.stdout and "HEAD did not move" in r.stdout
    assert f"held {ALPHA}: records +0 -0 ~1" in r.stdout
    _untouched(fx, pre, refs)
    assert _git(fx.work, "status", "--porcelain") == ""


def test_json_output_parses_and_carries_the_report(fx):
    _diverge(fx)
    r = fx.hold("t1", "--json")
    doc = json.loads(r.stdout)
    assert doc["verdict"] == "LANDED" and doc["failures"] == [] and doc["pre"] != doc["head"]
    row = [x for x in doc["held"] if x["path"] == ALPHA][0]
    assert row["differs"] is True and row["compare"]["status"] == "differs"


def test_check_landed_is_empty_after_a_real_hold_and_names_each_broken_claim(fx):
    tip = _diverge(fx)
    pre = fx.head()
    mtree = fx.plain_merge_tree("t1")
    doc = json.loads(fx.hold("t1", "--json").stdout)
    args = dict(repo=str(fx.work), pre=pre, tip=tip, commit=doc["commit"], held_tree=doc["held_tree"],
                merged_tree=mtree, held_paths=[ALPHA])
    assert wh.check_landed(**args) == []
    other = fx.base
    cases = {
        "not the commit this run made": dict(args, commit=other),
        "first parent": dict(args, pre=other),
        "second parent": dict(args, tip=other),
        "held path": dict(args, held_paths=[ALPHA, "f.txt"]),
        "not the held tree": dict(args, held_tree=mtree),
        "outside the held set": dict(args, held_paths=[]),
    }
    for needle, a in cases.items():
        bad = wh.check_landed(**a)
        assert any(needle in b for b in bad), (needle, bad)


def test_check_landed_names_a_tip_that_is_not_an_ancestor_of_head(fx):
    fx.commit_main({"other.txt": "o2\n"})
    fx.tip("t1", {"f.txt": "a\nb\nc\nd\n"})
    unmerged = fx.tip("t2", {"other.txt": "o3\n"})
    pre = fx.head()
    doc = json.loads(fx.hold("t1", "--json").stdout)
    bad = wh.check_landed(str(fx.work), pre, unmerged, doc["commit"], doc["held_tree"], doc["merged_tree"], [])
    assert any("not an ancestor of HEAD" in b for b in bad) and any("second parent" in b for b in bad)


def test_check_landed_names_a_head_with_more_than_two_parents(fx):
    for name in ("o1", "o2"):
        _git(fx.work, "checkout", "-q", "-b", name, "main")
        fx.write({name + ".txt": name + "\n"})
        _git(fx.work, "add", "-A")
        _git(fx.work, "commit", "-q", "-m", name)
        _git(fx.work, "checkout", "-q", "main")
    fx.commit_main({"m.txt": "m\n"})  # main must move, or the octopus fast-forwards its first head
    _git(fx.work, "merge", "-q", "--no-edit", "o1", "o2")
    assert len(_git(fx.work, "rev-list", "--parents", "-n", "1", "HEAD").split()) == 4
    head = fx.head()
    tree = _git(fx.work, "rev-parse", "HEAD^{tree}")
    first, second = _git(fx.work, "rev-parse", "HEAD^1"), _git(fx.work, "rev-parse", "HEAD^2")
    bad = wh.check_landed(str(fx.work), first, second, head, tree, tree, [])
    assert bad == ["HEAD has more than two parents"]


def test_check_landed_says_when_it_cannot_compare_with_the_plain_merge(fx):
    fx.commit_main({"other.txt": "o2\n"})
    tip = fx.tip("t1", {"f.txt": "a\nb\nc\nd\n"})
    pre = fx.head()
    doc = json.loads(fx.hold("t1", "--json").stdout)
    bad = wh.check_landed(str(fx.work), pre, tip, doc["commit"], doc["held_tree"], "0" * 40, [])
    assert any("could not compare HEAD with the plain merge result" in b for b in bad)


def test_render_names_each_failed_assertion_and_that_head_moved():
    res = {"verdict": "ASSERT FAILED", "tip": "a" * 40, "pre": "b" * 40, "head": "c" * 40,
           "held": [{"path": "p", "report": "r", "differs": True}], "failures": ["first parent of HEAD is wrong"]}
    out = "\n".join(wh.render(res))
    assert "ASSERTION FAILED: first parent of HEAD is wrong" in out and "HEAD MOVED but an assertion failed" in out
    clean = "\n".join(wh.render(dict(res, verdict="LANDED", failures=[])))
    assert "HEAD MOVED" not in clean and "drain hold: LANDED" in clean


def test_ls_tree_reports_a_failed_read_and_an_unparsable_record(fx, monkeypatch):
    rows, why = wh.ls_tree(str(fx.work), "0" * 40, "agents")
    assert rows is None and why
    monkeypatch.setattr(wh, "git", lambda repo, *a, env=None: (0, b"garbage\0", ""))
    rows, why = wh.ls_tree(str(fx.work), "HEAD", "agents")
    assert rows is None and "unparsable ls-tree record" in why


def test_build_held_tree_reports_each_failing_step(fx, monkeypatch):
    tree = _git(fx.work, "rev-parse", "HEAD^{tree}")
    got, why = wh.build_held_tree(str(fx.work), "0" * 40, [])
    assert got is None and why.startswith("read-tree:")
    got, why = wh.build_held_tree(str(fx.work), tree, [("f.txt", "not-a-mode", "a" * 40)])
    assert got is None and why.startswith("update-index:")
    real = wh.git
    monkeypatch.setattr(wh, "git", lambda repo, *a, env=None: (1, b"", "boom") if a[0] == "write-tree"
                        else real(repo, *a, env=env))
    got, why = wh.build_held_tree(str(fx.work), tree, [])
    assert got is None and why == "write-tree: boom"


def test_build_held_tree_with_nothing_to_set_is_the_merge_tree(fx):
    tree = _git(fx.work, "rev-parse", "HEAD^{tree}")
    assert wh.build_held_tree(str(fx.work), tree, []) == (tree, "")


def test_main_returns_the_exit_code_of_the_verdict(fx, capsys):
    fx.tip("t1", {"f.txt": "a\nb\nc\nd\n"})
    assert wh.main(["hold", "--repo", str(fx.work), "--ref", fx.ref("t1"), "--dry-run"]) == 0
    assert wh.main(["hold", "--repo", str(fx.work), "--ref", "refs/workers/alpha/none"]) == 3
    capsys.readouterr()


# ---------------------------------------------------------------- the shell wiring

def test_shell_merge_hold_lands_with_the_audited_tip(fx):
    tip = _diverge(fx)
    pre_blob = fx.blob("HEAD", ALPHA)
    r = fx.consume("--merge", fx.ref("t1"), "--hold", "--tip", tip)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "drain hold: LANDED" in r.stdout and fx.blob("HEAD", ALPHA) == pre_blob


def test_shell_a_refusal_exits_1_and_changes_nothing(fx):
    fx.commit_main({"f.txt": "a\nB\nc\n"})
    fx.tip("t1", {"f.txt": "a\nX\nc\n"})
    pre = fx.head()
    r = fx.consume("--merge", fx.ref("t1"), "--hold")
    assert r.returncode == 1 and "REFUSED (merge-conflict)" in r.stdout and fx.head() == pre


def test_shell_a_stale_audited_tip_exits_1(fx):
    fx.tip("t1", {"f.txt": "a\nb\nc\nd\n"})
    pre = fx.head()
    r = fx.consume("--merge", fx.ref("t1"), "--hold", "--tip", "f" * 12)
    assert r.returncode == 1 and "REFUSED (tip-moved)" in r.stdout and fx.head() == pre


def test_shell_dry_run_moves_nothing(fx):
    _diverge(fx)
    pre = fx.head()
    r = fx.consume("--merge", fx.ref("t1"), "--hold", "--dry-run")
    assert r.returncode == 0 and "WOULD LAND" in r.stdout and fx.head() == pre


@pytest.mark.parametrize("mistyped", ["--dryrun", "--dry_run"])
def test_shell_a_mistyped_dry_run_lands_nothing(fx, mistyped):
    """It used to be logged as unknown and dropped, and the merge then landed for real."""
    _diverge(fx)
    pre = fx.head()
    r = fx.consume("--merge", fx.ref("t1"), "--hold", mistyped)
    assert r.returncode == 1 and f"REFUSED: unknown argument: {mistyped}" in r.stderr and fx.head() == pre


@pytest.mark.parametrize("option", ["--plan", "--tested-tree", "--save", "--max-depth", "--max-age-h", "--port",
                                    "--from", "--retire", "--force-retire-live", "--carry", "--uncarry", "--tip",
                                    "--owner-goal", "--reason", "--ttl-h", "--repo"])
def test_shell_an_option_whose_value_was_forgotten_lands_nothing(fx, option):
    """`--hold --reason --dry-run` merged for real, with "--dry-run" for its reason; an empty --tip merged unaudited."""
    _diverge(fx)
    pre = fx.head()
    for forgotten in ([option, "--dry-run"], [option, ""], [option]):
        r = fx.consume("--merge", fx.ref("t1"), "--hold", *forgotten)
        assert r.returncode == 1 and f"REFUSED: no value for: {option};" in r.stderr, (forgotten, r.stdout, r.stderr)
        assert fx.head() == pre, forgotten


@pytest.mark.parametrize("mode", [["--drain"], ["--drain", "--landed", "--plan", "p"],
                                  ["--drain", "--verify", "--plan", "p"], ["--drain", "--post", "--plan", "p"]])
def test_shell_an_unknown_argument_never_reads_as_a_drain_verdict(fx, mode):
    """The drain modes answer with 0, 1 or 2, so their refusals exit 4."""
    r = fx.consume(*mode, "--jsn")
    assert r.returncode == 4 and "REFUSED: unknown argument: --jsn" in r.stderr, r.stdout + r.stderr
    r = fx.consume(*mode, "--save", "--json")
    assert r.returncode == 4 and "REFUSED: no value for: --save" in r.stderr, r.stdout + r.stderr


def test_shell_json_mode_reaches_the_helper(fx):
    _diverge(fx)
    r = fx.consume("--merge", fx.ref("t1"), "--hold", "--dry-run", "--json")
    assert r.returncode == 0, r.stdout + r.stderr
    assert json.loads(r.stdout)["verdict"] == "WOULD LAND"


def test_shell_passes_hold_path_through(fx):
    fx.commit_main({"agents/alpha/changelog.jsonl": ledger({"id": "c1"})})
    fx.base = fx.head()
    fx.commit_main({"agents/alpha/changelog.jsonl": ledger({"id": "c1"}, {"id": "c2"})})
    fx.tip("t1", {"agents/alpha/changelog.jsonl": ledger({"id": "c0"}, {"id": "c1"}), "f.txt": "a\nb\nc\nd\n"})
    pre = fx.head()
    r = fx.consume("--merge", fx.ref("t1"), "--hold", "--hold-path", "agents/alpha/changelog.jsonl", "--allow-loses-records")
    assert r.returncode == 0, r.stdout + r.stderr
    assert fx.blob("HEAD", "agents/alpha/changelog.jsonl") == fx.blob(pre, "agents/alpha/changelog.jsonl")


def test_shell_hold_without_merge_is_refused(fx):
    pre = fx.head()
    r = fx.consume("--hold")
    out = r.stdout + r.stderr
    assert r.returncode == 1 and "REFUSED" in out and "--merge" in out and fx.head() == pre


@pytest.mark.parametrize("flags", [["--dry-run"], ["--hold-path", "f.txt"], ["--wanted", "f.txt"],
                                   ["--allow-loses-records"]])
def test_shell_hold_only_flags_need_hold(fx, flags):
    fx.tip("t1", {"f.txt": "a\nb\nc\nd\n"})
    pre = fx.head()
    r = fx.consume("--merge", fx.ref("t1"), *flags)
    out = r.stdout + r.stderr
    assert r.returncode == 1 and "REFUSED" in out and "--hold" in out and fx.head() == pre


def test_shell_plain_merge_without_hold_still_applies_the_queue_line(fx):
    _diverge(fx)
    r = fx.consume("--merge", fx.ref("t1"))
    assert r.returncode == 0, r.stdout + r.stderr
    assert "tip-edit" in (Path(fx.work) / ALPHA).read_text()


# ---------------------------------------------------------------- --wanted and the report before the commit
# The occ363 shape: main moved the live queue, and the tip (forked at the base) carries framework
# files plus a stale rewrite of that same queue ledger, which git merges cleanly.

PAYLOAD = {"core/a.py": "print('a')\n", "core/b.py": "print('b')\n"}


def _payload_tip(fx):
    fx.commit_main({ALPHA: queue(a1="live-edit")}, "live queue edit on main")
    return fx.tip("t1", dict(PAYLOAD, **{ALPHA: queue(a3="tip-edit")}))


def test_wanted_lands_the_payload_byte_identical_to_the_tip_and_the_ledger_at_heads_blob(fx):
    tip = _payload_tip(fx)
    pre = fx.head()
    r = fx.hold("t1", "--wanted", "core/a.py", "--wanted", "core/b.py")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "drain hold: LANDED" in r.stdout
    for p in PAYLOAD:
        assert fx.blob("HEAD", p) == fx.blob(tip, p)
    assert fx.blob("HEAD", ALPHA) == fx.blob(pre, ALPHA)
    assert _git(fx.work, "diff", "--name-only", pre, "HEAD").splitlines() == sorted(PAYLOAD)
    assert _git(fx.work, "rev-parse", "HEAD^1") == pre and _git(fx.work, "rev-parse", "HEAD^2") == tip
    assert _git(fx.work, "status", "--porcelain") == ""


def test_the_by_record_report_is_handed_out_before_head_moves(fx):
    _payload_tip(fx)
    pre, seen = fx.head(), []
    res = wh.run_hold(str(fx.work), fx.ref("t1"), wanted=list(PAYLOAD), emit=lambda ln: seen.append((ln, fx.head())))
    assert res["verdict"] == "LANDED" and fx.head() != pre and res["emitted"] is True
    lines = [ln for ln, _ in seen]
    assert any(ALPHA in ln and "records +0 -0 ~1" in ln and "goals +0 -0 ~1" in ln for ln in lines)
    assert any("wanted core/a.py" in ln for ln in lines) and any("wanted core/b.py" in ln for ln in lines)
    assert seen and all(h == pre for _, h in seen)


def test_the_cli_prints_each_report_line_once_and_ahead_of_the_verdict(fx):
    _payload_tip(fx)
    r = fx.hold("t1", "--wanted", "core/a.py", "--wanted", "core/b.py")
    assert r.returncode == 0, r.stdout + r.stderr
    out = r.stdout.splitlines()
    held = [i for i, ln in enumerate(out) if ln.startswith("  held " + ALPHA)]
    verdict = [i for i, ln in enumerate(out) if ln.startswith("drain hold: LANDED")]
    assert len(held) == 1 and len(verdict) == 1 and held[0] < verdict[0]
    assert sum(1 for ln in out if ln.startswith("  wanted core/a.py")) == 1


def test_main_hands_out_lines_in_text_mode_only_and_passes_wanted_as_given(monkeypatch, capsys):
    seen = {}

    def fake(repo, ref, **kw):
        seen.update(kw)
        if kw["emit"]:
            kw["emit"]("  held x: y")
        return {"verdict": "ALREADY MERGED", "text": "t", "held": [], "emitted": bool(kw["emit"])}

    monkeypatch.setattr(wh, "run_hold", fake)
    wh.main(["hold", "--repo", "r", "--ref", "x"])
    assert callable(seen["emit"]) and seen["wanted"] is None and "  held x: y" in capsys.readouterr().out
    wh.main(["hold", "--repo", "r", "--ref", "x", "--json", "--wanted", "a", "--wanted", "b"])
    assert seen["emit"] is None and seen["wanted"] == ["a", "b"]
    capsys.readouterr()


def test_json_mode_carries_the_wanted_rows_and_prints_nothing_else(fx):
    _payload_tip(fx)
    r = fx.hold("t1", "--wanted", "core/a.py", "--wanted", "core/b.py", "--json")
    doc = json.loads(r.stdout)
    assert doc["verdict"] == "LANDED" and [w["path"] for w in doc["wanted"]] == sorted(PAYLOAD)
    assert all(w["changed"] and w["matches_tip"] for w in doc["wanted"])


def test_wanted_refuses_and_changes_nothing_when_the_result_differs_outside_it(fx):
    _payload_tip(fx)
    pre, refs = fx.head(), fx.refs()
    res = wh.run_hold(str(fx.work), fx.ref("t1"), wanted=["core/a.py"])
    assert res["verdict"] == "REFUSED" and res["code"] == "outside-wanted"
    assert "core/b.py" in res["text"] and "core/a.py" not in res["text"]
    _untouched(fx, pre, refs)
    assert _git(fx.work, "status", "--porcelain") == "" and not (Path(fx.work) / "core").exists()
    r = fx.hold("t1", "--wanted", "core/a.py")
    assert r.returncode == 3 and "REFUSED (outside-wanted)" in r.stdout and "Nothing was changed" in r.stdout
    _untouched(fx, pre, refs)


def test_without_the_pin_the_same_landing_is_refused_and_names_the_ledger(fx, monkeypatch):
    # The control for the landing test above: take the pin out and the stale ledger rewrite is in
    # the tree to commit, so the allowlist names the ledger. The landing passes only because of the pin.
    _payload_tip(fx)
    pre, refs = fx.head(), fx.refs()
    real = wh.build_held_tree
    monkeypatch.setattr(wh, "build_held_tree", lambda repo, merged, entries: real(repo, merged, []))
    res = wh.run_hold(str(fx.work), fx.ref("t1"), wanted=list(PAYLOAD))
    assert res["verdict"] == "REFUSED" and res["code"] == "outside-wanted" and ALPHA in res["text"]
    _untouched(fx, pre, refs)


def test_a_refusal_outside_wanted_still_hands_out_the_report_first(fx):
    _payload_tip(fx)
    seen = []
    res = wh.run_hold(str(fx.work), fx.ref("t1"), wanted=["core/a.py"], emit=seen.append)
    assert res["code"] == "outside-wanted" and res["emitted"] is True
    assert any(ALPHA in ln and "records +0 -0 ~1" in ln for ln in seen)
    out = wh.render(res)
    assert not any(ln.startswith("  held ") for ln in out) and any("REFUSED (outside-wanted)" in ln for ln in out)


def test_dry_run_applies_the_wanted_check_and_moves_nothing(fx):
    _payload_tip(fx)
    pre, refs = fx.head(), fx.refs()
    bad = wh.run_hold(str(fx.work), fx.ref("t1"), wanted=["core/a.py"], dry_run=True)
    assert bad["verdict"] == "REFUSED" and bad["code"] == "outside-wanted"
    ok = wh.run_hold(str(fx.work), fx.ref("t1"), wanted=list(PAYLOAD), dry_run=True)
    assert ok["verdict"] == "WOULD LAND" and [w["path"] for w in ok["wanted"]] == sorted(PAYLOAD)
    _untouched(fx, pre, refs)


def test_no_wanted_means_no_restriction_and_an_empty_wanted_means_nothing_may_change(fx):
    _payload_tip(fx)
    pre, refs = fx.head(), fx.refs()
    none = wh.run_hold(str(fx.work), fx.ref("t1"), dry_run=True)
    assert none["verdict"] == "WOULD LAND" and none["wanted"] == []
    empty = wh.run_hold(str(fx.work), fx.ref("t1"), wanted=[], dry_run=True)
    assert empty["code"] == "outside-wanted" and "core/a.py" in empty["text"] and "core/b.py" in empty["text"]
    _untouched(fx, pre, refs)


def test_a_path_that_is_both_held_and_wanted_is_refused(fx):
    _payload_tip(fx)
    pre, refs = fx.head(), fx.refs()
    queue_case = wh.run_hold(str(fx.work), fx.ref("t1"), wanted=[ALPHA, "core/a.py", "core/b.py"])
    assert queue_case["code"] == "wanted-is-held" and ALPHA in queue_case["text"]
    named = wh.run_hold(str(fx.work), fx.ref("t1"), extra_paths=["other.txt"], wanted=["./other.txt"])
    assert named["code"] == "wanted-is-held" and "other.txt" in named["text"]
    _untouched(fx, pre, refs)


@pytest.mark.parametrize("bad", ["", "/abs/x", "../x", "."])
def test_a_wanted_path_outside_the_repository_is_refused(fx, bad):
    fx.tip("t1", {"f.txt": "a\nb\nc\nd\n"})
    pre, refs = fx.head(), fx.refs()
    res = wh.run_hold(str(fx.work), fx.ref("t1"), wanted=["f.txt", bad])
    assert res["verdict"] == "REFUSED" and res["code"] == "wanted-invalid"
    _untouched(fx, pre, refs)


def test_a_wanted_path_the_landing_leaves_alone_is_reported_not_refused(fx):
    fx.tip("t1", {"f.txt": "a\nb\nc\nd\n"})
    res = wh.run_hold(str(fx.work), fx.ref("t1"), wanted=["f.txt", "other.txt"])
    assert res["verdict"] == "LANDED"
    rows = {r["path"]: r for r in res["wanted"]}
    assert rows["f.txt"]["changed"] is True and rows["f.txt"]["matches_tip"] is True
    assert rows["other.txt"]["changed"] is False and rows["other.txt"]["matches_tip"] is None
    assert "  wanted other.txt: unchanged: the landing leaves HEAD's copy as it is" in wh.render(res)


def test_a_wanted_path_that_blends_head_and_tip_edits_is_reported_as_a_blend(fx):
    fx.commit_main({"f.txt": "A\nb\nc\n"}, "main edits line 1")
    fx.tip("t1", {"f.txt": "a\nb\nC\n"})
    res = wh.run_hold(str(fx.work), fx.ref("t1"), wanted=["f.txt"])
    assert res["verdict"] == "LANDED" and res["wanted"][0]["matches_tip"] is False
    assert (Path(fx.work) / "f.txt").read_text() == "A\nb\nC\n"
    assert any("wanted f.txt: the result BLENDS" in ln for ln in wh.render(res))


def test_a_deletion_by_the_tip_needs_its_path_to_be_wanted(fx):
    fx.commit_main({"other.txt": "o2\n"})
    fx.tip("t1", {}, delete=["f.txt"])
    pre, refs = fx.head(), fx.refs()
    refused = wh.run_hold(str(fx.work), fx.ref("t1"), wanted=["other.txt"])
    assert refused["code"] == "outside-wanted" and "f.txt" in refused["text"]
    _untouched(fx, pre, refs)
    res = wh.run_hold(str(fx.work), fx.ref("t1"), wanted=["f.txt"])
    assert res["verdict"] == "LANDED" and res["wanted"] == [{"path": "f.txt", "changed": True, "matches_tip": True}]
    assert not (Path(fx.work) / "f.txt").exists()


def test_a_tip_that_changes_nothing_but_held_paths_lands_with_nothing_wanted(fx):
    fx.commit_main({ALPHA: queue(a1="live-edit")}, "live queue edit on main")
    fx.tip("t1", {ALPHA: queue(a3="tip-edit")})
    pre = fx.head()
    res = wh.run_hold(str(fx.work), fx.ref("t1"), wanted=[])
    assert res["verdict"] == "LANDED" and res["wanted"] == []
    assert _git(fx.work, "diff", "--name-only", pre, "HEAD") == ""


def test_render_prints_the_report_lines_only_when_they_were_not_already_handed_out():
    res = {"verdict": "ALREADY MERGED", "text": "t", "held": [{"path": "p", "report": "r", "differs": True}],
           "wanted": [{"path": "w", "changed": True, "matches_tip": True}]}
    out = wh.render(res)
    assert "  held p: r" in out and "  wanted w: the result is the tip's copy, byte for byte" in out
    assert wh.render(dict(res, emitted=True)) == ["drain hold: ALREADY MERGED | t"]


def test_an_uncomparable_tree_is_refused_as_unverifiable(fx, monkeypatch):
    _payload_tip(fx)
    pre, refs = fx.head(), fx.refs()
    real = wh.changed_paths
    monkeypatch.setattr(wh, "changed_paths", lambda repo, a, b: (None, "diff boom") if a == pre else real(repo, a, b))
    res = wh.run_hold(str(fx.work), fx.ref("t1"), wanted=list(PAYLOAD))
    assert res["code"] == "wanted-unverifiable" and "diff boom" in res["text"]
    _untouched(fx, pre, refs)


@pytest.mark.parametrize("nth", [1, 2])
def test_an_unreadable_wanted_row_is_refused_as_unverifiable(fx, monkeypatch, nth):
    _payload_tip(fx)
    pre, refs = fx.head(), fx.refs()
    real, calls = wh.ls_tree, []

    def flaky(repo, commit, *specs, recursive=False):
        if specs == ("core/a.py", "core/b.py"):
            calls.append(commit)
            if len(calls) == nth:
                return None, "ls boom"
        return real(repo, commit, *specs, recursive=recursive)

    monkeypatch.setattr(wh, "ls_tree", flaky)
    res = wh.run_hold(str(fx.work), fx.ref("t1"), wanted=list(PAYLOAD), emit=lambda ln: None)
    assert res["code"] == "wanted-unverifiable" and "ls boom" in res["text"] and len(calls) == nth
    assert res["emitted"] is True
    _untouched(fx, pre, refs)


@pytest.mark.parametrize("how", ["build-fails", "tree-wrong", "uncomparable"])
def test_a_refusal_after_the_report_does_not_print_it_twice(fx, monkeypatch, how):
    _diverge(fx)
    pre, refs = fx.head(), fx.refs()
    real_changed, wrong = wh.changed_paths, _git(fx.work, "rev-parse", "HEAD^{tree}")
    if how == "build-fails":
        monkeypatch.setattr(wh, "build_held_tree", lambda repo, merged, entries: (None, "read-tree: boom"))
    elif how == "tree-wrong":
        monkeypatch.setattr(wh, "build_held_tree", lambda repo, merged, entries: (wrong, ""))
    else:
        monkeypatch.setattr(wh, "changed_paths", lambda repo, a, b: (None, "diff boom") if a == pre else real_changed(repo, a, b))
    seen = []
    res = wh.run_hold(str(fx.work), fx.ref("t1"), wanted=["f.txt"], emit=seen.append)
    assert res["verdict"] == "REFUSED" and res["emitted"] is True
    assert any(ALPHA in ln for ln in seen)
    assert not any(ln.startswith("  held ") for ln in wh.render(res))
    _untouched(fx, pre, refs)


def test_a_wanted_path_whose_mode_differs_from_the_tips_is_not_the_tips_copy(fx):
    # Main made the file executable and the tip edited its text: the result is the tip's blob under HEAD's mode.
    (Path(fx.work) / "f.txt").chmod(0o755)
    _git(fx.work, "add", "f.txt")
    _git(fx.work, "update-index", "--chmod=+x", "f.txt")    # the index too, where the filesystem has no mode bits
    _git(fx.work, "commit", "-q", "-m", "main makes f.txt executable")
    fx.tip("t1", {"f.txt": "a\nb\nc\nd\n"})
    res = wh.run_hold(str(fx.work), fx.ref("t1"), wanted=["f.txt"])
    assert res["verdict"] == "LANDED" and fx.blob("HEAD", "f.txt") == fx.blob(fx.ref("t1"), "f.txt")
    assert res["wanted"] == [{"path": "f.txt", "changed": True, "matches_tip": False}]


def test_shell_passes_wanted_through_and_refuses_outside_it(fx):
    _payload_tip(fx)
    pre, refs = fx.head(), fx.refs()
    r = fx.consume("--merge", fx.ref("t1"), "--hold", "--wanted", "core/a.py")
    assert r.returncode == 1 and "REFUSED (outside-wanted)" in r.stdout and "core/b.py" in r.stdout
    _untouched(fx, pre, refs)
    r = fx.consume("--merge", fx.ref("t1"), "--hold", "--wanted", "core/a.py", "--wanted", "core/b.py")
    assert r.returncode == 0, r.stdout + r.stderr
    assert fx.blob("HEAD", ALPHA) == fx.blob(pre, ALPHA) and fx.blob("HEAD", "core/a.py") == fx.blob(fx.ref("t1"), "core/a.py")


def test_shell_a_wanted_flag_with_no_value_is_refused(fx):
    _payload_tip(fx)
    pre, refs = fx.head(), fx.refs()
    r = fx.consume("--merge", fx.ref("t1"), "--hold", "--wanted")
    assert r.returncode == 1 and "REFUSED (wanted-invalid)" in r.stdout
    _untouched(fx, pre, refs)


# ------------------------------------------------- the hold route counts what it leaves off ( o1)
# The 2026-12-14 incident: the hold route landed a carrier tip and silently excluded the
# carrier's 103 appended ledger rows. A hold that would drop carrier records must now
# REFUSE with the count named, unless the caller says --allow-loses-records.

def test_a_hold_that_would_drop_a_carrier_append_is_refused_with_the_count(fx):
    # The incident shape, on the queue ledger: HEAD edits a field on asp-001; the tip (forked
    # at base) APPENDS asp-200 and f.txt. The merge result holds HEAD's edit plus the carrier's
    # row, so holding ALPHA at HEAD's blob leaves the carrier's row off main.
    fx.commit_main({ALPHA: queue(a1="live-edit")}, "live edit on main")
    fx.tip("t1", {ALPHA: queue() + ledger(asp("asp-200", [goal("g-200-01", "n200")])), "f.txt": "a\nb\nc\nd\n"})
    pre, refs = fx.head(), fx.refs()
    res = wh.run_hold(str(fx.work), fx.ref("t1"))
    assert res["verdict"] == "REFUSED" and res["code"] == "held-path-loses-records"
    assert "1 carrier record(s) off main" in res["text"] and ALPHA in res["text"]
    assert res["lost_records"] == [{"path": ALPHA, "count": 1}]
    _untouched(fx, pre, refs)
    assert _git(fx.work, "status", "--porcelain") == ""


def test_the_refusal_names_every_held_ledger_that_loses_rows(fx):
    # Two carriers appended to two ledgers at once: HEAD edits one field per ledger (lines
    # 1 and 3); each tip, forked at base, APPENDS its own row after the last record and
    # leaves every other line untouched. Every side edits disjoint lines, so the merge is
    # clean and both counts are owed to the refusal. The tip forks from the POST-edit HEAD, so
    # HEAD's field edits and the tip's appended row sit on disjoint lines of the same base.
    fx.commit_main({ALPHA: queue(a1="live-edit"), BRAVO: queue(a3="live-edit")}, "live edits on main")
    fx.base = fx.head()
    fx.tip("t1", {ALPHA: queue() + ledger(asp("asp-400", [goal("g-400-01", "n400")])),
                  BRAVO: queue() + ledger(asp("asp-300", [goal("g-300-01", "n300")]))})
    pre, refs = fx.head(), fx.refs()
    res = wh.run_hold(str(fx.work), fx.ref("t1"))
    assert res["code"] == "held-path-loses-records"
    assert "2 held ledger(s)" in res["text"] and "2 carrier record(s)" in res["text"]
    assert sorted(e["path"] for e in res["lost_records"]) == sorted([ALPHA, BRAVO])
    _untouched(fx, pre, refs)


def test_a_stale_rewrite_with_no_carrier_rows_lands_as_before(fx):
    # The pre-incident shape is still served: a tip that rewrites an existing record (the
    # stale queue edit) adds no record, so nothing is lost and the hold lands.
    _diverge(fx)
    res = wh.run_hold(str(fx.work), fx.ref("t1"))
    assert res["verdict"] == "LANDED" and res["held"][0]["loses_records"] == 0
    assert fx.blob("HEAD", ALPHA) != fx.blob(fx.ref("t1"), ALPHA)


def test_allow_loses_records_holds_a_counted_loss_and_says_so(fx):
    # The documented way through: read the count, pass the flag, land anyway. HEAD edits a
    # field on asp-001 (line 1); the tip (forked at base) APPENDS asp-500 after asp-003.
    # The two edits touch disjoint lines, so the merge is clean and the result holds both.
    fx.commit_main({ALPHA: queue(a1="live-edit")}, "live edit on main")
    fx.tip("t1", {ALPHA: queue() + ledger(asp("asp-500", [goal("g-500-01", "n500")])), "f.txt": "a\nb\nc\nd\n"})
    pre = fx.head()
    res = wh.run_hold(str(fx.work), fx.ref("t1"), allow_loses_records=True)
    assert res["verdict"] == "LANDED"
    assert res["held"][0]["loses_records"] == 1
    assert fx.blob("HEAD", ALPHA) == fx.blob(pre, ALPHA)   # held: the carrier's row is off
    assert (Path(fx.work) / "f.txt").read_text() == "a\nb\nc\nd\n"
    # The count is still measured, not hidden: the report carries it.
    line = [ln for ln in wh.render(res) if ALPHA in ln and ln.startswith("  held ")][0]
    assert "+1 -0" in line


def test_an_unreadable_ledger_is_held_and_reported_not_refused(fx, monkeypatch):
    # Outcome 1 pins REFUSAL on a KNOWN-POSITIVE loss: the merge result added rows that
    # holding would leave off main. An unreadable ledger cannot be COUNTED, so its loss is
    # unknown (None), never a proven positive — and the hold route does not refuse on an
    # unknown count. It holds the path, reports it UNREADABLE (a blob could not be read),
    # and lands. This is the contract the two pre-existing unreadable tests pin
    # (test_an_unreadable_ledger_is_still_held, test_an_unreadable_blob_is_held_without_a_report);
    # this test adds the monkeypatched compare_ledgers path the other two do not cover.
    # The tip forks from the POST-edit HEAD, so HEAD's edit and the tip's append sit on
    # disjoint lines and the merge is clean.
    fx.commit_main({ALPHA: queue(a1="live-edit")}, "live edit on main")
    fx.base = fx.head()
    fx.tip("t1", {ALPHA: queue() + ledger(asp("asp-900", [goal("g-900-01", "n900")]))})
    pre, refs = fx.head(), fx.refs()
    monkeypatch.setattr(wh, "compare_ledgers", lambda h, m: {"status": "unreadable", "reason": "boom"})
    res = wh.run_hold(str(fx.work), fx.ref("t1"))
    assert res["verdict"] == "LANDED"  # unknown count is not a proven loss: held, reported, landed
    row = [x for x in res["held"] if x["path"] == ALPHA][0]
    assert "UNREADABLE" in row["report"]  # the compare could not parse the pair
    assert not res.get("lost_records")  # no counted loss: nothing to refuse on
    # HEAD's blob survives the hold (the path is held at HEAD's mode and blob).
    assert fx.blob("HEAD", ALPHA) == fx.blob(pre, ALPHA)


def test_a_fully_equal_ledger_differs_in_bytes_only_is_not_a_loss(fx):
    # Same records, different bytes (spacing): nothing is lost, so no refusal. HEAD rewrites
    # the ledger with indent=2 (so the merge result differs from the base copy); the tip,
    # forked at base, touches ONLY f.txt. The merge result's records equal HEAD's, so the
    # hold lands and the count is zero.
    rows = [asp("asp-001", [goal("g-001-01", "n01")])]
    fx.commit_main({ALPHA: json.dumps(rows[0], sort_keys=True, indent=2) + "\n"}, "main bytes-only rewrite")
    fx.tip("t1", {"f.txt": "a\nb\nc\nd\n"})
    res = wh.run_hold(str(fx.work), fx.ref("t1"))
    assert res["verdict"] == "LANDED"
    assert res["held"][0]["loses_records"] == 0


def test_shell_refuses_a_counted_loss_and_exit_1_changes_nothing(fx):
    fx.commit_main({ALPHA: queue(a1="live-edit")}, "live edit on main")
    fx.tip("t1", {ALPHA: queue() + ledger(asp("asp-600", [goal("g-600-01", "n600")])), "f.txt": "a\nb\nc\nd\n"})
    pre, refs = fx.head(), fx.refs()
    r = fx.consume("--merge", fx.ref("t1"), "--hold")
    assert r.returncode == 1 and "REFUSED (held-path-loses-records)" in r.stdout
    assert "1 carrier record(s) off main" in r.stdout
    _untouched(fx, pre, refs)


def test_shell_allow_loses_records_lands_the_counted_loss(fx):
    fx.commit_main({ALPHA: queue(a1="live-edit")}, "live edit on main")
    fx.tip("t1", {ALPHA: queue() + ledger(asp("asp-700", [goal("g-700-01", "n700")])), "f.txt": "a\nb\nc\nd\n"})
    pre = fx.head()
    r = fx.consume("--merge", fx.ref("t1"), "--hold", "--allow-loses-records")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "drain hold: LANDED" in r.stdout
    assert fx.blob("HEAD", ALPHA) == fx.blob(pre, ALPHA)
    assert _run(["git", "-C", str(fx.work), "merge-base", "--is-ancestor", fx.ref("t1"), "HEAD"]).returncode == 0
