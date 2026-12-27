"""Tests for worker_ref_carry_plan.py and worker-ref-carry-plan.sh (gap-554, ).

FIXTURE SEAM -- WHAT THESE COVER AND WHAT THEY EXCLUDE (guard-1462). Every case builds a REAL throw-away git
repo (a base commit, a worker ref forked from it, HEAD gaining its own changes) and drives the public entry point
run_plan, so classification, git merge-file, the result checks, the carry tree, git merge-tree's stranding
simulation with its positive control and the export are all exercised. Nothing is injected below the API except
the one monkeypatch that PLANTS a wrong merge (test_cross_check_catches_a_wrong_merge).

EXCLUDED, named rather than implied:
  * the landed-tree test and the commit and push the plan prints: the plan only PRINTS them. They are run on a
    real tree in the live run recorded in the skill's verification section, never here
  * a criss-cross merge base, and git attributes (merge drivers) in the fixture repos
  * network: the ref is a local ref, nothing is fetched

READ-ONLY: every plan runs under Fx.plan, which asserts HEAD, every ref, the index and the work tree are what they
were before it ran.

All git fixtures are self-contained tmp repos; no network, no daemon, no world store.
"""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _bash_helpers import BASH  # noqa: E402  (guard-580: never bare "bash" argv)

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
import worker_ref_carry_plan as wcp  # noqa: E402

WRAPPER = SCRIPTS / "worker-ref-carry-plan.sh"
PLAN_PY = SCRIPTS / "worker_ref_carry_plan.py"
GOAL = "g-391-151"
BASE_PY = "def one():\n    return 1\n\n\ndef two():\n    return 2\n\n\ndef three():\n    return 3\n\n\ndef four():\n    return 4\n"
T_BASE = "def test_one():\n    assert True\n"


class Exec:
    """A fork() value: a file written with the executable bit (git mode 100755)."""
    def __init__(self, data):
        self.data = data


def _git(repo, *args):
    r = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, timeout=120)
    assert r.returncode == 0, "git %s failed: %s" % (args, r.stderr.decode("utf-8", "replace"))
    return r.stdout.decode("utf-8", "replace").strip()


class Fx:
    def __init__(self, work):
        self.work, self.repo = Path(work), str(work)
        subprocess.run(["git", "init", "-q", "-b", "main", self.repo], check=True)
        for key, val in (("user.email", "fixture@example.invalid"), ("user.name", "fixture"), ("core.autocrlf", "false")):
            _git(work, "config", key, val)
        self.base = self.commit({"a.py": BASE_PY, "other.txt": "x\n", "test_x.py": T_BASE, "agents/alpha/note.txt": "n\n"})

    def write(self, files):
        for rel, data in files.items():
            p = self.work / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(data if isinstance(data, bytes) else data.encode())

    def stage(self, files):
        for rel, data in files.items():
            if data is None:
                _git(self.work, "rm", "-q", "--", rel)
            elif isinstance(data, Exec):
                self.write({rel: data.data})
                os.chmod(self.work / rel, 0o755)
                _git(self.work, "add", "--", rel)
                _git(self.work, "update-index", "--chmod=+x", rel)
            else:
                self.write({rel: data})
        _git(self.work, "add", "-A")

    def commit(self, files, msg="main change"):
        self.stage(files)
        _git(self.work, "commit", "-q", "-m", msg)
        return _git(self.work, "rev-parse", "HEAD")

    def fork(self, sid, base, *steps):
        """A worker ref forked from commit base, one commit per step (None deletes a file). Returns the shas."""
        _git(self.work, "checkout", "-q", "-b", "tmp-" + sid, base)
        shas = []
        for n, files in enumerate(steps):
            self.stage(files)
            _git(self.work, "commit", "-q", "-m", "worker %s step %d" % (sid, n))
            shas.append(_git(self.work, "rev-parse", "HEAD"))
        _git(self.work, "update-ref", self.ref(sid), shas[-1])
        _git(self.work, "checkout", "-q", "main")
        _git(self.work, "branch", "-q", "-D", "tmp-" + sid)
        return shas

    def ref(self, sid):
        return "refs/workers/alpha/" + sid

    def snapshot(self):
        return (_git(self.work, "rev-parse", "HEAD"), _git(self.work, "for-each-ref", "--format=%(refname) %(objectname)"),
                _git(self.work, "status", "--porcelain"), _git(self.work, "diff", "--cached", "--name-only"))

    def plan(self, sid, paths, **kw):
        before = self.snapshot()
        res = wcp.run_plan(self.repo, self.ref(sid), paths, GOAL, **kw)
        assert self.snapshot() == before, "the plan moved repo state"
        return res

    def tree_text(self, tree, path):
        r = subprocess.run(["git", "-C", self.repo, "show", "%s:%s" % (tree, path)], capture_output=True, timeout=120)
        assert r.returncode == 0, r.stderr
        return r.stdout.decode("utf-8")

    def changed(self, pre, tree):
        return _git(self.work, "diff", "--name-only", pre, tree).split()


@pytest.fixture
def fx(tmp_path):
    return Fx(tmp_path / "work")


def edit(text, old, new):
    assert old in text
    return text.replace(old, new)


# ------------------------------------------------------------------ the three states of a path

def test_carry_when_head_has_not_touched_the_file(fx):
    fx.fork("s1", fx.base, {"a.py": edit(BASE_PY, "return 4", "return 44")})
    pre = fx.commit({"other.txt": "y\n"})  # HEAD moves, but not on a.py
    res = fx.plan("s1", ["a.py"])
    assert res["verdict"] == "READY", res
    row = res["paths"][0]
    assert (row["state"], row["verdict"]) == ("carry", "CARRY")
    assert fx.tree_text(res["tree"], "a.py") == edit(BASE_PY, "return 4", "return 44")
    assert fx.changed(pre, res["tree"]) == ["a.py"]
    assert wcp.exit_code(res) == 0


def test_merge_clean_when_head_gained_changes_the_ref_lacks(fx):
    fx.fork("s1", fx.base, {"a.py": edit(BASE_PY, "return 4", "return 44")})
    pre = fx.commit({"a.py": edit(BASE_PY, "return 1", "return 11")})
    res = fx.plan("s1", ["a.py"])
    assert res["verdict"] == "READY", res
    row = res["paths"][0]
    assert (row["state"], row["verdict"]) == ("drift", "MERGED")
    merged = fx.tree_text(res["tree"], "a.py")
    assert "return 11" in merged and "return 44" in merged
    assert fx.changed(pre, res["tree"]) == ["a.py"]
    sim = res["simulation"]
    assert sim["verdict"] == "NO NEW STRANDING"
    assert sim["baseline"]["tree"] == sim["carried"]["tree"]  # git's own merge of the tip agrees with ours
    assert sim["control"]["status"] == "conflict"  # the positive control said no, on the REF's hunk
    assert res["next"] and res["tree"] in res["next"][2]


def test_conflict_is_refused_and_nothing_is_built(fx):
    fx.fork("s1", fx.base, {"a.py": edit(BASE_PY, "return 1", "return 12")})
    fx.commit({"a.py": edit(BASE_PY, "return 1", "return 11")})
    res = fx.plan("s1", ["a.py"])
    assert res["verdict"] == "REFUSED" and res["code"] == "path-refused"
    assert "conflict" in res["text"] and "a.py" in res["text"]
    assert "tree" not in res and wcp.exit_code(res) == 3


def test_append_keeps_both_appended_tests(fx):
    fx.fork("s1", fx.base, {"test_x.py": T_BASE + "\n\ndef test_ref():\n    assert True\n"})
    fx.commit({"test_x.py": T_BASE + "\n\ndef test_head():\n    assert True\n"})
    refused = fx.plan("s1", ["test_x.py"])
    assert refused["verdict"] == "REFUSED" and "conflict" in refused["text"] and "--append" in refused["text"]
    res = fx.plan("s1", ["test_x.py"], appends=["test_x.py"])
    assert res["verdict"] == "READY", res
    row = res["paths"][0]
    assert row["verdict"] == "APPENDED" and row["checks"]["tests"] == {"head": 2, "base": 1, "source": 2, "result": 3}
    # HEAD's copy, then the source's appended tail, byte for byte: a line-level union would have interleaved the two blocks
    assert fx.tree_text(res["tree"], "test_x.py") == (
        T_BASE + "\n\ndef test_head():\n    assert True\n" + "\n\ndef test_ref():\n    assert True\n")
    # every carried path already conflicts at baseline: no control edit is possible, and the conflict is the control
    assert res["simulation"]["verdict"] == "NO NEW STRANDING" and res["simulation"]["control"] is None


def test_append_that_defines_a_name_twice_is_warned(fx):
    fx.fork("s1", fx.base, {"test_x.py": T_BASE + "\n\ndef test_same():\n    assert 2 == 2\n"})
    fx.commit({"test_x.py": T_BASE + "\n\ndef test_same():\n    assert 1 == 1\n"})
    res = fx.plan("s1", ["test_x.py"], appends=["test_x.py"])
    assert res["verdict"] == "READY WITH WARNINGS" and wcp.exit_code(res) == 4
    assert res["paths"][0]["checks"]["dupes"] == ["test_same"]
    assert any("duplicate-defs" in w and "test_same" in w for w in res["warnings"])


def test_an_append_name_that_is_not_a_path_is_refused(fx):
    fx.fork("s1", fx.base, {"a.py": edit(BASE_PY, "return 4", "return 44")})
    res = fx.plan("s1", ["a.py"], appends=["test_x.py"])
    assert res["verdict"] == "REFUSED" and res["code"] == "append-not-named"


def test_append_refuses_what_is_not_append_only(fx):
    fx.fork("s1", fx.base, {"test_x.py": T_BASE + "\n\ndef test_ref():\n    assert True\n"})
    fx.commit({"test_x.py": T_BASE.replace("assert True", "assert 1 == 1")})  # HEAD changed a line the base already had
    assert "conflict" in fx.plan("s1", ["test_x.py"])["text"]
    res = fx.plan("s1", ["test_x.py"], appends=["test_x.py"])
    assert res["verdict"] == "REFUSED" and "not-append-only" in res["text"]
    fx.fork("s2", fx.base, {"both.txt": "r\n"})
    fx.commit({"both.txt": "h\n"})  # two different new files are not an append to anything
    res = fx.plan("s2", ["both.txt"], appends=["both.txt"])
    assert res["verdict"] == "REFUSED" and "not-append-only" in res["text"]


def test_append_only_edges():
    assert wcp.append_only(b"a\nH\n", b"a\n", b"a\nS\n") == b"a\nH\nS\n"
    assert wcp.append_only(b"a\nH", b"a\n", b"a\nS\n") == b"a\nH\nS\n"  # HEAD's last line is open: the tail starts a fresh line
    assert wcp.append_only(b"a\nH\n", b"a\n", b"a\n") == b"a\nH\n"  # the source appended nothing
    assert wcp.append_only(b"aH", b"a", b"aS") is None  # the base's last line is open: both blocks would continue it
    assert wcp.append_only(b"X\nH\n", b"a\n", b"a\nS\n") is None  # HEAD changed a line the base had
    assert wcp.append_only(b"a\nH\n", b"a\n", b"X\nS\n") is None  # so did the source


def test_a_merge_result_equal_to_heads_copy_is_same(fx):
    fx.fork("s1", fx.base, {"a.py": edit(BASE_PY, "return 4", "return 44")})
    fx.commit({"a.py": edit(edit(BASE_PY, "return 4", "return 44"), "return 1", "return 11")})  # HEAD has the change and more
    res = fx.plan("s1", ["a.py"])
    assert res["verdict"] == "NOTHING TO CARRY"
    assert res["paths"][0]["verdict"] == "SAME" and "already has the ref's changes" in res["paths"][0]["detail"]


def test_an_append_flag_on_a_clean_merge_is_reported_as_not_needed(fx):
    fx.fork("s1", fx.base, {"a.py": edit(BASE_PY, "return 4", "return 44")})
    fx.commit({"a.py": edit(BASE_PY, "return 1", "return 11")})
    res = fx.plan("s1", ["a.py"], appends=["a.py"])
    assert res["paths"][0]["verdict"] == "MERGED" and "--append was not needed" in res["paths"][0]["detail"]


def test_source_unchanged_same_and_nothing_to_carry(fx):
    fx.fork("s1", fx.base, {"other.txt": "z\n"})
    fx.commit({"a.py": edit(BASE_PY, "return 1", "return 11")})  # HEAD edits a.py, the ref never did
    res = fx.plan("s1", ["a.py"])
    assert res["verdict"] == "NOTHING TO CARRY" and res["paths"][0]["verdict"] == "SOURCE-UNCHANGED"
    # HEAD already holds the ref's exact copy of other.txt, and the ref also changes test_x.py
    fx.fork("s2", fx.base, {"other.txt": "q\n", "test_x.py": T_BASE + "\n\ndef test_ref():\n    assert True\n"})
    fx.commit({"other.txt": "q\n"})
    res = fx.plan("s2", ["other.txt", "test_x.py"])
    assert res["verdict"] == "READY"
    assert [r["verdict"] for r in res["paths"]] == ["SAME", "CARRY"]
    assert res["paths"][0]["result"] is None  # a SAME row puts nothing in the tree


def test_new_files(fx):
    fx.fork("s1", fx.base, {"new.txt": "n\n"})
    res = fx.plan("s1", ["new.txt"])
    assert res["verdict"] == "READY" and res["paths"][0]["verdict"] == "CARRY"
    assert fx.tree_text(res["tree"], "new.txt") == "n\n"
    fx.fork("s2", fx.base, {"both.txt": "r\n"})
    fx.commit({"both.txt": "h\n"})  # both sides added the path, with different content
    res = fx.plan("s2", ["both.txt"])
    assert res["verdict"] == "REFUSED" and "conflict" in res["text"]
    fx.fork("s3", fx.base, {"same.txt": "s\n"})
    fx.commit({"same.txt": "s\n"})  # both sides added the same bytes
    assert fx.plan("s3", ["same.txt"])["paths"][0]["verdict"] == "SAME"


def test_mode_follows_the_side_that_changed_it(fx):
    base = fx.commit({"tool.sh": "echo a\n\n\n\necho b\n"})
    fx.fork("s1", base, {"tool.sh": Exec("echo a\n\n\n\necho b2\n")})  # the ref made it executable
    fx.commit({"tool.sh": "echo a2\n\n\n\necho b\n"})  # HEAD edited another line
    res = fx.plan("s1", ["tool.sh"])
    assert res["verdict"] == "READY" and res["paths"][0]["verdict"] == "MERGED"
    assert _git(fx.work, "ls-tree", res["tree"], "tool.sh").startswith("100755")
    base2 = fx.commit({"t2.sh": "echo a\n\n\n\necho b\n"})
    fx.fork("s2", base2, {"t2.sh": "echo a\n\n\n\necho b2\n"})  # the ref changed content only
    fx.commit({"t2.sh": Exec("echo a2\n\n\n\necho b\n")})  # HEAD made it executable
    res = fx.plan("s2", ["t2.sh"])
    assert _git(fx.work, "ls-tree", res["tree"], "t2.sh").startswith("100755")


# ------------------------------------------------------------------ refusals

def test_queue_ledger_is_never_carried(fx):
    base = fx.commit({"agents/alpha/aspirations.jsonl": '{"id": "asp-1"}\n'})
    fx.fork("s1", base, {"agents/alpha/aspirations.jsonl": '{"id": "asp-1", "x": 1}\n'})
    res = fx.plan("s1", ["agents/alpha/aspirations.jsonl"])
    assert res["verdict"] == "REFUSED" and "queue-ledger" in res["text"]


def test_absent_and_not_a_file_are_refused(fx):
    fx.fork("s1", fx.base, {"a.py": edit(BASE_PY, "return 4", "return 44")})
    assert "absent-at-source" in fx.plan("s1", ["nope.py"])["text"]  # a typo reads like a deletion
    assert "not-a-file" in fx.plan("s1", ["agents"])["text"]


def test_a_file_head_deleted_is_refused(fx):
    fx.fork("s1", fx.base, {"a.py": edit(BASE_PY, "return 4", "return 44")})
    fx.commit({"a.py": None})
    res = fx.plan("s1", ["a.py"])
    assert res["verdict"] == "REFUSED" and "deleted-at-head" in res["text"]


def test_a_binary_file_both_sides_changed_is_refused(fx):
    base = fx.commit({"blob.bin": b"\x00\x01\x02"})
    fx.fork("s1", base, {"blob.bin": b"\x00\x01\x04"})
    fx.commit({"blob.bin": b"\x00\x01\x03"})
    res = fx.plan("s1", ["blob.bin"])
    assert res["verdict"] == "REFUSED" and "merge-failed" in res["text"]


@pytest.mark.skipif(os.name == "nt", reason="a symlink needs a privilege on Windows")
def test_a_symlink_at_head_is_refused(fx):
    os.symlink("a.py", fx.work / "ln")
    base = fx.commit({})
    fx.fork("s1", base, {"ln": None}, {"ln": "now a file\n"})  # the ref replaces the link with a regular file
    res = fx.plan("s1", ["ln"])
    assert res["verdict"] == "REFUSED" and "head-not-a-file" in res["text"]


def test_argument_refusals(fx):
    fx.fork("s1", fx.base, {"a.py": edit(BASE_PY, "return 4", "return 44")})
    fx.commit({"other.txt": "y\n"})  # main is now ahead of the ref's fork point, so it is not one of the ref's ancestors
    ref = fx.ref("s1")
    run = lambda *a, **k: wcp.run_plan(fx.repo, *a, **k)  # noqa: E731
    assert run(ref, ["a.py"], "not-a-goal")["code"] == "goal-invalid"
    assert run("refs/workers/alpha/none", ["a.py"], GOAL)["code"] == "ref-unresolved"
    assert run(ref, [], GOAL)["code"] == "paths-required"
    assert run(ref, ["../x"], GOAL)["code"] == "path-invalid"
    assert run(ref, ["a.py"], GOAL, source=fx.base + "0")["code"] == "from-unresolved"
    assert run(ref, ["a.py"], GOAL, source="main")["code"] == "from-not-on-ref"
    assert run(ref, ["a.py"], GOAL, onto="nope")["code"] == "onto-unresolved"


def test_a_tip_already_in_head_is_already_merged(fx):
    fx.fork("s1", fx.base, {"a.py": edit(BASE_PY, "return 4", "return 44")})
    _git(fx.work, "merge", "-q", "--no-edit", fx.ref("s1"))
    assert fx.plan("s1", ["a.py"])["verdict"] == "ALREADY MERGED"


# ------------------------------------------------------------------ the simulation and its cross-check

def test_carrying_from_an_older_commit_is_refused_when_the_tip_edits_the_same_hunk_again(fx):
    c1, _ = fx.fork("s1", fx.base, {"a.py": edit(BASE_PY, "return 4", "return 40")}, {"a.py": edit(BASE_PY, "return 4", "return 400")})
    fx.commit({"a.py": edit(BASE_PY, "return 1", "return 11")})
    res = fx.plan("s1", ["a.py"], source=c1)
    assert res["verdict"] == "REFUSED" and res["code"] == "strands", res
    assert fx.plan("s1", ["a.py"])["verdict"] == "READY"  # the tip itself lands


def test_cross_check_catches_a_wrong_merge(fx, monkeypatch):
    fx.fork("s1", fx.base, {"a.py": edit(BASE_PY, "return 4", "return 44")})
    fx.commit({"a.py": edit(BASE_PY, "return 1", "return 11")})
    real = wcp.merge_three
    monkeypatch.setattr(wcp, "merge_three", lambda repo, head, base, src: (wcp._read(repo, src), 0))  # drops HEAD's change
    res = fx.plan("s1", ["a.py"])
    assert res["verdict"] == "REFUSED" and res["code"] == "tree-differs", res
    monkeypatch.setattr(wcp, "merge_three", real)
    assert fx.plan("s1", ["a.py"])["verdict"] == "READY"


# ------------------------------------------------------------------ the result checks

@pytest.mark.parametrize("name,good,bad,other", [
    ("m.py", "x = 1\n", "x = (\n", "x = 3\n"),
    ("m.json", '{"a": 1}\n', '{"a": 1\n', '{"a": 3}\n'),
    ("m.jsonl", '{"a": 1}\n{"b": 2}\n', '{"a": 1}\n{"b": \n', '{"a": 3}\n{"b": 2}\n'),
    ("m.yaml", "a: 1\nb: [1, 2]\n", "a: [1, 2\nb: 1\n", "a: 3\nb: [1, 2]\n"),
    ("m.sh", "echo ok\n", "if true; then\n", "echo ok2\n"),
])
def test_a_carried_file_that_does_not_parse_is_refused(fx, name, good, bad, other):
    if name.endswith(".sh") and not shutil.which("bash"):
        pytest.skip("no bash")
    base = fx.commit({name: good})
    fx.fork("bad", base, {name: bad})
    fx.fork("ok", base, {name: other})  # a changed but valid file of the same suffix: the check can say yes and no
    res = fx.plan("bad", [name])
    assert res["verdict"] == "REFUSED" and "parse" in res["text"], res
    assert fx.plan("ok", [name])["verdict"] == "READY"


def test_a_suffix_with_no_parser_is_reported_not_passed_silently(fx):
    base = fx.commit({"notes.md": "# t\n"})
    fx.fork("s1", base, {"notes.md": "# t2\n"})
    res = fx.plan("s1", ["notes.md"])
    assert res["verdict"] == "READY" and res["paths"][0]["checks"]["parse"] == "n/a"
    assert "parse n/a" in wcp.row_line(res["paths"][0])


def test_markers_added_by_the_merge_fail_but_marker_shaped_lines_in_the_inputs_do_not():
    clean = b"a\nb\n"
    conflicted = b"a\n<<<<<<< HEAD\nx\n=======\ny\n>>>>>>> source\nb\n"
    res = wcp.check_result("f.txt", conflicted, clean, clean, clean)
    assert res["markers"] == 3 and any(f.startswith("markers") for f in res["fail"])
    # each side added a setext underline of seven '=': the merged file holds two, and neither input did anything wrong
    base = b"t\n"
    head, src = b"t\n=======\n", b"t\n=======\n"
    res = wcp.check_result("f.md", b"t\n=======\n=======\n", head, base, src)
    assert res["markers"] <= 0 and not res["fail"]


def test_parse_failure_refuses_unless_an_old_copy_already_fails():
    ok, broken = b"x = 1\n", b"x = (\n"
    res = wcp.check_result("m.py", broken, ok, ok, broken)
    assert res["parse"].startswith("FAIL") and res["fail"] and not res["warn"]
    res = wcp.check_result("m.py", broken, broken, ok, broken)  # HEAD's own copy is already broken
    assert not res["fail"] and any(w.startswith("parse") for w in res["warn"])


def test_test_function_count_must_add_up():
    base = b"def test_a():\n    pass\n"
    head = base + b"\n\ndef test_h():\n    pass\n"
    src = base + b"\n\ndef test_s():\n    pass\n"
    both = head + b"\n\ndef test_s():\n    pass\n"
    res = wcp.check_result("test_x.py", both, head, base, src)
    assert res["tests"] == {"head": 2, "base": 1, "source": 2, "result": 3} and not res["warn"]
    res = wcp.check_result("test_x.py", head, head, base, src)  # the merge dropped the source's test
    assert any(w.startswith("tests:") for w in res["warn"])


def test_py_shape_counts_what_pytest_collects():
    src = b"def test_a():\n    pass\n\n\nasync def test_b():\n    pass\n\n\ndef helper():\n    def test_nested():\n        pass\n\n\nclass TestK:\n    def test_m(self):\n        pass\n    def test_m(self):\n        pass\n"
    tests, defs = wcp.py_shape(src)
    assert tests == 4 and defs[(".TestK", "test_m")] == 2 and defs[("", "helper")] == 1
    assert wcp.py_shape(b"x = (\n") is None


# ------------------------------------------------------------------ export, CLI, wrapper

def test_export_writes_the_tree_without_agents(fx, tmp_path):
    fx.fork("s1", fx.base, {"a.py": edit(BASE_PY, "return 4", "return 44")})
    dest = tmp_path / "exp"
    res = fx.plan("s1", ["a.py"], export=str(dest))
    assert res["verdict"] == "READY", res
    assert (dest / "a.py").read_text() == edit(BASE_PY, "return 4", "return 44")
    assert (dest / "other.txt").exists() and not (dest / "agents").exists()
    assert res["export"] == {"dir": str(dest), "top_level_entries": 3, "left_out": ["agents"]}
    assert "run-scoped-suite.sh --changed a.py" in res["next"][1]
    again = fx.plan("s1", ["a.py"], export=str(dest))  # a non-empty directory is never written into
    assert again["verdict"] == "REFUSED" and again["code"] == "export-dir-not-empty"


def _cli(*args, runner=None):
    cmd = [sys.executable, str(PLAN_PY)] if runner is None else runner
    return subprocess.run([*cmd, *args], capture_output=True, text=True, timeout=120)


def test_cli_json_and_exit_codes(fx):
    fx.fork("ok", fx.base, {"a.py": edit(BASE_PY, "return 4", "return 44")})
    fx.fork("dup", fx.base, {"test_x.py": T_BASE + "\n\ndef test_same():\n    assert 2 == 2\n"})
    common = ["plan", "--repo", fx.repo, "--goal", GOAL, "--json"]
    r = _cli(*common, "--ref", fx.ref("ok"), "--path", "a.py")
    assert r.returncode == 0 and json.loads(r.stdout)["verdict"] == "READY", r.stderr
    fx.commit({"a.py": edit(BASE_PY, "return 4", "return 45")})  # HEAD now edits the very line the ref edited
    r = _cli(*common, "--ref", fx.ref("ok"), "--path", "a.py")
    assert r.returncode == 3 and json.loads(r.stdout)["verdict"] == "REFUSED"
    fx.commit({"test_x.py": T_BASE + "\n\ndef test_same():\n    assert 1 == 1\n"})
    r = _cli(*common, "--ref", fx.ref("dup"), "--path", "test_x.py", "--append", "test_x.py")
    assert r.returncode == 4 and json.loads(r.stdout)["verdict"] == "READY WITH WARNINGS"
    assert _cli("plan", "--repo", fx.repo, "--ref", fx.ref("ok"), "--path", "a.py").returncode == 2  # --goal is required


def test_wrapper_runs_the_planner_and_a_later_repo_wins(fx):
    fx.fork("ok", fx.base, {"a.py": edit(BASE_PY, "return 4", "return 44")})
    r = _cli("--repo", fx.repo, "--ref", fx.ref("ok"), "--goal", GOAL, "--path", "a.py", "--json",
             runner=[BASH, WRAPPER.as_posix()])
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout)["verdict"] == "READY"
