"""Tests for worker_ref_port.py and `worker-ref-consume.sh --port <ref> --wanted <path>...`
(g-115-13759, the occ294 half of the carrier drain).

The port moves HEAD, so every test that lands something pins the whole result against a real
git fixture: one parent (the ref is NOT merged), each named file at the source's blob, EXACTLY
those files different from the pre-carry HEAD, and the ref's tip still merging into HEAD. The
stranding simulation is pinned in both directions with the same fixture shape: an earlier
commit whose hunk a later commit edits again is refused, and the same ref's untouched file (or
its tip) lands. The positive control is pinned both ways too: a control that conflicts lets
the carry through, one that does not (or that cannot be built) makes the probe blind.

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
import worker_ref_port as wp  # noqa: E402

CONSUME = SCRIPTS / "worker-ref-consume.sh"
PORT_PY = SCRIPTS / "worker_ref_port.py"
F0 = "l1\nl2\nl3\nl4\nl5\n"
G0 = "g1\ng2\ng3\ng4\ng5\n"


class Exec:
    """A chain() value: a file written with the executable bit (git mode 100755)."""
    def __init__(self, data):
        self.data = data


class Link:
    """A chain() value: a symlink to `target` (git mode 120000)."""
    def __init__(self, target):
        self.target = target


def _run(cmd, cwd=None):
    return subprocess.run(cmd, cwd=cwd, env=os.environ.copy(), capture_output=True, text=True, timeout=120)


def _git(repo, *args):
    r = _run(["git", "-C", str(repo), *args])
    assert r.returncode == 0, f"git {args} failed: {r.stderr}"
    return r.stdout.strip()


class Fx:
    def __init__(self, work, base):
        self.work, self.base = work, base

    def write(self, files):
        for rel, data in files.items():
            p = Path(self.work) / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(data if isinstance(data, bytes) else data.encode())

    def commit_main(self, files, msg="main change"):
        self.write(files)
        _git(self.work, "add", "-A")
        _git(self.work, "commit", "-q", "-m", msg)
        return _git(self.work, "rev-parse", "HEAD")

    def chain(self, sid, *steps):
        """One commit per step, forked from the BASE commit and held as refs/workers/alpha/<sid>
        (local and pushed); a None value deletes the file. Returns the commit ids in order."""
        _git(self.work, "checkout", "-q", "-b", "tmp-" + sid, self.base)
        shas = []
        for n, files in enumerate(steps):
            execs, links = [], []
            for rel, data in files.items():
                if data is None:
                    _git(self.work, "rm", "-q", "--", rel)
                elif isinstance(data, Link) and os.name == "nt":
                    links.append((rel, data.target))           # os.symlink needs a privilege on Windows
                elif isinstance(data, Link):
                    os.symlink(data.target, Path(self.work) / rel)
                elif isinstance(data, Exec):
                    self.write({rel: data.data})
                    os.chmod(Path(self.work) / rel, 0o755)
                    execs.append(rel)
                else:
                    self.write({rel: data})
            _git(self.work, "add", "-A")
            for rel in execs:          # the index too, where the filesystem has no mode bits (core.fileMode false)
                _git(self.work, "update-index", "--chmod=+x", rel)
            for rel, target in links:  # the mode-120000 entry straight into the index; with core.symlinks false,
                oid = subprocess.run(  # checkout writes the link text as a plain file and git keeps the type
                    ["git", "-C", str(self.work), "hash-object", "-w", "--stdin"], input=target,
                    capture_output=True, text=True, check=True).stdout.strip()
                _git(self.work, "update-index", "--add", "--cacheinfo", f"120000,{oid},{rel}")
                _git(self.work, "checkout", "--", rel)
            _git(self.work, "commit", "-q", "-m", f"worker {sid} step {n}")
            shas.append(_git(self.work, "rev-parse", "HEAD"))
        _git(self.work, "push", "-q", "origin", f"{shas[-1]}:refs/workers/alpha/{sid}")
        _git(self.work, "update-ref", f"refs/workers/alpha/{sid}", shas[-1])
        _git(self.work, "checkout", "-q", "main")
        _git(self.work, "branch", "-q", "-D", "tmp-" + sid)
        return shas

    def ref(self, sid):
        return f"refs/workers/alpha/{sid}"

    def head(self):
        return _git(self.work, "rev-parse", "HEAD")

    def blob(self, rev, path):
        return _git(self.work, "rev-parse", f"{rev}:{path}")

    def refs(self):
        return _git(self.work, "for-each-ref", "--format=%(refname) %(objectname)")

    def port(self, sid, *extra):
        return _run([sys.executable, str(PORT_PY), "port", "--repo", str(self.work), "--ref", self.ref(sid), *extra])

    def consume(self, *args):
        return _run([BASH, CONSUME.as_posix(), "--repo", str(self.work), "--no-fetch", *args])

    def run(self, sid, paths, **kw):
        return wp.run_port(str(self.work), self.ref(sid), paths, **kw)


@pytest.fixture()
def fx(tmp_path):
    origin, work = tmp_path / "origin.git", tmp_path / "work"
    assert _run(["git", "init", "-q", "--bare", "--initial-branch=main", str(origin)]).returncode == 0
    assert _run(["git", "clone", "-q", str(origin), str(work)]).returncode == 0
    _git(work, "config", "user.email", "t@t")
    _git(work, "config", "user.name", "t")
    _git(work, "checkout", "-q", "-b", "main")
    (work / "f.txt").write_text(F0)
    (work / "g.txt").write_text(G0)
    (work / "other.txt").write_text("o\n")
    _git(work, "add", ".")
    _git(work, "commit", "-q", "-m", "base")
    _git(work, "push", "-q", "origin", "main")
    return Fx(work, _git(work, "rev-parse", "HEAD"))


def _untouched(fx, pre, refs_before):
    assert fx.head() == pre and fx.refs() == refs_before and _git(fx.work, "status", "--porcelain") == ""


# ---------------------------------------------------------------- the carry itself

def test_port_lands_the_named_files_at_the_sources_blobs_and_leaves_the_ref_unmerged(fx):
    (a,) = fx.chain("t1", {"f.txt": F0.replace("l3", "L3"), "g.txt": G0.replace("g3", "G3"), "h.txt": "new\n"})
    pre = fx.head()
    res = fx.run("t1", ["f.txt", "g.txt"])
    assert res["verdict"] == "LANDED" and res["failures"] == []
    for p in ("f.txt", "g.txt"):
        assert fx.blob("HEAD", p) == fx.blob(a, p)
    assert _run(["git", "-C", str(fx.work), "cat-file", "-e", "HEAD:h.txt"]).returncode != 0
    assert _git(fx.work, "rev-parse", "HEAD^1") == pre
    assert _run(["git", "-C", str(fx.work), "rev-parse", "--verify", "-q", "HEAD^2"]).returncode != 0
    assert _run(["git", "-C", str(fx.work), "merge-base", "--is-ancestor", a, "HEAD"]).returncode == 1
    assert _git(fx.work, "diff", "--name-only", pre, "HEAD").splitlines() == ["f.txt", "g.txt"]
    assert _git(fx.work, "status", "--porcelain") == ""
    # the ref still merges into HEAD, and what it still has to bring is h.txt alone
    mt = _run(["git", "-C", str(fx.work), "merge-tree", "--write-tree", "HEAD", fx.ref("t1")])
    assert mt.returncode == 0
    assert _git(fx.work, "diff", "--name-only", "HEAD", mt.stdout.splitlines()[0]).splitlines() == ["h.txt"]
    # the commit says what it is: how many files, from which ref, source and tip, and that the ref is not merged
    msg = _git(fx.work, "log", "-1", "--format=%B")
    assert msg.splitlines()[0] == "Carry 2 file(s) from worker ref %s (source %s, tip %s) into main" % (fx.ref("t1"), a[:12], a[:12])
    assert "Files: f.txt, g.txt" in msg and "The ref is NOT merged" in msg


def test_the_carry_message_names_the_sources_subject_so_a_grep_on_a_goal_id_it_names_finds_the_carry(fx):
    # a stored vcs_commits_since predicate greps the message alone; the ref's name carries no goal id here, so only the
    # Source line can make the grep match ()
    (a,) = fx.chain("t1", {"f.txt": F0.replace("l3", "L3")})
    subject = "feat(g-391-122): a profile key turns the pushed recall off for a run"
    src = _git(fx.work, "commit-tree", _git(fx.work, "rev-parse", a + "^{tree}"), "-p", fx.base, "-m", subject)
    _git(fx.work, "update-ref", fx.ref("t2"), src)
    assert "g-391-122" not in fx.ref("t2")
    res = fx.run("t2", ["f.txt"])
    assert res["verdict"] == "LANDED" and res["failures"] == []
    msg = _git(fx.work, "log", "-1", "--format=%B")
    assert "Source: %s %s" % (src[:12], subject) in msg.splitlines()
    assert _git(fx.work, "log", "--grep", "g-391-122", "--format=%H") == res["commit"]


def test_the_source_line_names_the_commit_the_files_came_from_not_the_refs_tip(fx):
    first, _tip = fx.chain("t1", {"f.txt": F0.replace("l3", "L3")}, {"g.txt": G0.replace("g3", "G3")})
    res = fx.run("t1", ["f.txt"], source=first)
    assert res["verdict"] == "LANDED" and res["failures"] == []
    msg = _git(fx.work, "log", "-1", "--format=%B")
    assert "Source: %s worker t1 step 0" % first[:12] in msg.splitlines() and "step 1" not in msg


def test_the_report_is_handed_out_before_head_moves(fx):
    fx.chain("t1", {"f.txt": F0.replace("l3", "L3")})
    pre, seen = fx.head(), []
    res = fx.run("t1", ["f.txt"], emit=lambda ln: seen.append((ln, fx.head())))
    assert res["verdict"] == "LANDED" and fx.head() != pre and res["emitted"] is True
    lines = [ln for ln, _ in seen]
    assert any("carry f.txt: replaces HEAD's copy" in ln for ln in lines)
    assert any(ln.startswith("  simulation:") for ln in lines)
    assert any(ln.startswith("  control:") and "CONFLICT in f.txt" in ln for ln in lines)
    assert seen and all(h == pre for _, h in seen)
    out = wp.render(res)
    assert len(out) == 1 and out[0].startswith("port: LANDED | carried 1 file(s) from tip ")
    assert out[0].endswith("the ref stays unmerged") and wp.exit_code(res) == 0


def test_render_prints_the_report_lines_only_when_they_were_not_already_handed_out(fx):
    fx.chain("t1", {"f.txt": F0.replace("l3", "L3")})
    res = fx.run("t1", ["f.txt"], dry_run=True)
    out = wp.render(res)
    assert any(ln.startswith("  carry f.txt") for ln in out) and any(ln.startswith("  simulation:") for ln in out)
    assert out[-1].startswith("port: WOULD LAND 1 file(s)") and "HEAD did not move" in out[-1]
    assert wp.render(dict(res, emitted=True)) == [out[-1]]


def test_a_file_head_changed_since_the_fork_is_refused_and_one_it_did_not_change_is_carried(fx):
    fx.commit_main({"f.txt": F0.replace("l1", "HEAD-EDIT")}, "main edits f.txt")
    fx.chain("t1", {"f.txt": F0.replace("l5", "L5"), "g.txt": G0.replace("g3", "G3")})
    pre, refs = fx.head(), fx.refs()
    res = fx.run("t1", ["f.txt", "g.txt"])
    assert res["verdict"] == "REFUSED" and res["code"] == "drift" and "f.txt" in res["text"] and "g.txt" not in res["text"]
    assert "worker-ref-carry-plan.sh" in res["text"]  # : the refusal names the read-only per-file planner
    _untouched(fx, pre, refs)
    ok = fx.run("t1", ["g.txt"])
    assert ok["verdict"] == "LANDED" and fx.blob("HEAD", "g.txt") == fx.blob(fx.ref("t1"), "g.txt")


def test_a_new_file_is_carried_and_its_control_is_an_add_add_conflict(fx):
    fx.chain("t1", {"n.txt": "n1\nn2\n"})
    res = fx.run("t1", ["n.txt"])
    assert res["verdict"] == "LANDED" and (Path(fx.work) / "n.txt").read_text() == "n1\nn2\n"
    assert any("n.txt: new file: HEAD has none" in ln for ln in res["lines"])
    assert res["simulation"]["control"] == {"path": "n.txt", "status": "conflict", "conflicts": ["n.txt"]}


def test_a_file_head_deleted_since_the_fork_is_not_resurrected(fx):
    _git(fx.work, "rm", "-q", "--", "g.txt")
    _git(fx.work, "commit", "-q", "-m", "main deletes g.txt")
    fx.chain("t1", {"g.txt": G0.replace("g3", "G3")})
    pre, refs = fx.head(), fx.refs()
    res = fx.run("t1", ["g.txt"])
    assert res["code"] == "drift" and "g.txt" in res["text"]
    _untouched(fx, pre, refs)


def test_a_binary_file_is_carried_and_controlled_by_appending(fx):
    fx.commit_main({"b.bin": b"\x00BASE\x00\x01"}, "main adds b.bin")
    fx.base = fx.head()
    fx.chain("t1", {"b.bin": b"\x00TIP\x00\x02"})
    res = fx.run("t1", ["b.bin"])
    assert res["verdict"] == "LANDED" and (Path(fx.work) / "b.bin").read_bytes() == b"\x00TIP\x00\x02"
    assert res["simulation"]["control"]["status"] == "conflict"


def test_a_pure_deletion_hunk_gets_its_control_by_inserting_a_line(fx):
    fx.chain("t1", {"f.txt": "l1\nl4\nl5\n"})
    res = fx.run("t1", ["f.txt"])
    assert res["verdict"] == "LANDED" and (Path(fx.work) / "f.txt").read_text() == "l1\nl4\nl5\n"
    assert res["simulation"]["control"] == {"path": "f.txt", "status": "conflict", "conflicts": ["f.txt"]}


def test_an_executable_file_is_carried_with_its_mode(fx):
    fx.chain("t1", {"run.sh": Exec("#!/bin/sh\necho hi\n")})
    res = fx.run("t1", ["run.sh"])
    assert res["verdict"] == "LANDED" and res["failures"] == []
    assert _git(fx.work, "ls-tree", "HEAD", "run.sh").split()[0] == "100755"
    assert os.access(Path(fx.work) / "run.sh", os.X_OK)


def test_a_symlink_is_not_a_regular_file_and_is_refused(fx):
    fx.chain("t1", {"lnk": Link("f.txt")})
    assert _git(fx.work, "ls-tree", fx.ref("t1"), "lnk").split()[0] == "120000"
    pre, refs = fx.head(), fx.refs()
    res = fx.run("t1", ["lnk"])
    assert res["code"] == "not-a-file" and "lnk" in res["text"]
    _untouched(fx, pre, refs)


def test_a_directory_at_head_that_the_source_made_a_file_is_drift_not_a_carry(fx):
    fx.commit_main({"sub/x.txt": "x\n"}, "main adds sub/")
    fx.base = fx.head()
    fx.chain("t1", {"sub/x.txt": None, "sub": "now a file\n"})
    assert _git(fx.work, "ls-tree", fx.ref("t1"), "sub").split()[1] == "blob"
    pre, refs = fx.head(), fx.refs()
    res = fx.run("t1", ["sub"])
    assert res["code"] == "drift" and "sub" in res["text"]
    _untouched(fx, pre, refs)


def _blob(fx, data):
    r = subprocess.run(["git", "-C", str(fx.work), "hash-object", "-w", "--stdin"], input=data, capture_output=True)
    assert r.returncode == 0, r.stderr
    return r.stdout.decode().strip()


def test_the_control_edit_lands_on_the_first_changed_line_of_the_hunk(fx):
    fx.chain("t1", {"f.txt": F0.replace("l3", "L3")})
    repo, base_oid, src_oid = str(fx.work), fx.blob(fx.base, "f.txt"), fx.blob(fx.ref("t1"), "f.txt")
    assert wp.control_bytes(repo, base_oid, src_oid) == b"l1\nl2\nL3 " + wp.MARK + b"\nl4\nl5\n"
    assert wp.control_bytes(repo, None, src_oid) == b"l1\nl2\nL3\nl4\nl5\n" + wp.MARK + b"\n"
    assert wp.control_bytes(repo, base_oid, "0" * 40) is None


def test_the_control_edit_for_a_pure_deletion_inserts_a_line_where_the_lines_were_and_a_binary_is_appended_to(fx):
    repo, base_oid = str(fx.work), fx.blob(fx.base, "f.txt")
    assert wp.control_bytes(repo, base_oid, _blob(fx, b"l1\nl4\nl5\n")) == b"l1\n" + wp.MARK + b"\nl4\nl5\n"
    assert wp.control_bytes(repo, _blob(fx, b"\x00BIN1"), _blob(fx, b"\x00BIN2")) == b"\x00BIN2" + wp.MARK


# ---------------------------------------------------------------- the stranding simulation

def test_carrying_an_earlier_commit_whose_hunk_a_later_commit_edits_again_is_refused_as_stranding(fx):
    a, b = fx.chain("t1", {"f.txt": F0.replace("l3", "v1"), "g.txt": G0.replace("g3", "G3")},
                    {"f.txt": F0.replace("l3", "v2")})
    pre, refs = fx.head(), fx.refs()
    res = fx.run("t1", ["f.txt"], source=a)
    assert res["verdict"] == "REFUSED" and res["code"] == "strands" and "f.txt" in res["text"]
    assert res["simulation"]["verdict"] == "STRANDS" and res["simulation"]["baseline"]["status"] == "clean"
    assert res["simulation"]["carried"]["conflicts"] == ["f.txt"]
    sim_line = next(ln for ln in res["lines"] if ln.startswith("  simulation:"))
    assert "the ref's tip onto HEAD: clean" in sim_line and sim_line.endswith("with the carry applied: CONFLICT in f.txt (rc 1)")
    _untouched(fx, pre, refs)
    # the controls: an earlier commit's file the later commit never touches lands, and so does the tip's own copy
    ok = fx.run("t1", ["g.txt"], source=a)
    assert ok["verdict"] == "LANDED" and fx.blob("HEAD", "g.txt") == fx.blob(a, "g.txt")
    tip_copy = fx.run("t1", ["f.txt"])
    assert tip_copy["verdict"] == "LANDED" and fx.blob("HEAD", "f.txt") == fx.blob(b, "f.txt")


def test_a_baseline_conflict_does_not_block_a_carry_that_adds_none(fx):
    fx.commit_main({"other.txt": "main\n"}, "main edits other.txt")
    fx.chain("t1", {"other.txt": "ref\n", "g.txt": G0.replace("g3", "G3")})
    res = fx.run("t1", ["g.txt"])
    assert res["verdict"] == "LANDED" and res["failures"] == []
    assert res["simulation"]["baseline"]["conflicts"] == ["other.txt"]
    assert res["simulation"]["control"]["path"] == "g.txt"


def test_a_carry_that_adds_a_conflict_to_a_ref_that_already_has_one_is_refused_naming_only_the_new_one(fx):
    a, _ = fx.chain("t1", {"other.txt": "ref\n", "g.txt": G0.replace("g3", "v1")}, {"g.txt": G0.replace("g3", "v2")})
    fx.commit_main({"other.txt": "main\n"}, "main edits other.txt")
    pre, refs = fx.head(), fx.refs()
    res = fx.run("t1", ["g.txt"], source=a)
    assert res["code"] == "strands" and "g.txt" in res["text"] and "other.txt" not in res["text"] and "1 more path" in res["text"]
    _untouched(fx, pre, refs)


def test_a_control_that_does_not_conflict_makes_the_probe_blind(fx, monkeypatch):
    fx.chain("t1", {"f.txt": F0.replace("l3", "L3")})
    pre, refs = fx.head(), fx.refs()
    monkeypatch.setattr(wp, "control_bytes", lambda repo, base_oid, src_oid: wp.git(repo, "cat-file", "blob", src_oid)[1])
    res = fx.run("t1", ["f.txt"])
    assert res["verdict"] == "REFUSED" and res["code"] == "probe-blind"
    assert res["simulation"]["verdict"] == "PROBE BLIND" and res["simulation"]["control"]["status"] == "clean"
    assert any(ln.startswith("  control:") and "clean" in ln for ln in res["lines"])
    _untouched(fx, pre, refs)


def test_a_control_that_cannot_be_built_makes_the_probe_blind(fx, monkeypatch):
    fx.chain("t1", {"f.txt": F0.replace("l3", "L3")})
    pre, refs = fx.head(), fx.refs()
    monkeypatch.setattr(wp, "control_bytes", lambda repo, base_oid, src_oid: None)
    res = fx.run("t1", ["f.txt"])
    assert res["code"] == "probe-blind" and res["simulation"]["control"] is None
    assert "  control: no carried file has a hunk to edit" in res["lines"]
    _untouched(fx, pre, refs)


def test_the_control_goes_to_the_carried_file_when_another_file_conflicts_at_baseline(fx):
    fx.commit_main({"f.txt": F0.replace("l3", "main")}, "main edits f.txt")
    fx.chain("t1", {"f.txt": F0.replace("l3", "ref"), "g.txt": G0.replace("g3", "G3")})
    res = fx.run("t1", ["g.txt"])
    assert res["verdict"] == "LANDED" and res["simulation"]["control"]["path"] == "g.txt"
    assert res["simulation"]["baseline"]["conflicts"] == ["f.txt"]


def _control_inputs(fx, sid, paths):
    """What control_run is handed in a real run: the dry run's rows and tree, the scratch commit on
    top of HEAD, and the merge base of HEAD and the ref's tip."""
    res = fx.run(sid, paths, dry_run=True)
    assert res["verdict"] == "WOULD LAND", res
    repo = str(fx.work)
    c1, why = wp.commit_tree(repo, res["new_tree"], res["pre"], "scratch")
    assert c1, why
    return res, c1, wp.merge_base(repo, res["pre"], res["tip"])


def test_the_control_edits_one_carried_file_on_top_of_the_scratch_commit_and_skips_the_ones_named(fx, monkeypatch):
    fx.chain("t1", {"f.txt": F0.replace("l3", "L3"), "g.txt": G0.replace("g3", "G3")})
    res, c1, mbt = _control_inputs(fx, "t1", ["f.txt", "g.txt"])
    repo, merged = str(fx.work), []
    real = wp.merge_run
    monkeypatch.setattr(wp, "merge_run", lambda r, a, b: (merged.append(a), real(r, a, b))[1])

    def ctl(skip):
        return wp.control_run(repo, mbt, res["tip"], c1, res["new_tree"], res["paths"], skip, lambda line: None)

    assert ctl(set()) == {"path": "f.txt", "status": "conflict", "conflicts": ["f.txt"]}
    c2 = merged[-1]
    assert c2 != c1 and _git(fx.work, "rev-parse", c2 + "^") == c1
    assert _git(fx.work, "diff", "--name-only", c1, c2).splitlines() == ["f.txt"]
    assert ctl({"f.txt"}) == {"path": "g.txt", "status": "conflict", "conflicts": ["g.txt"]}
    assert ctl({"f.txt", "g.txt"}) is None


def test_the_control_passes_over_rows_that_are_not_carried_or_that_the_source_did_not_change(fx):
    fx.chain("t1", {"f.txt": F0.replace("l3", "L3")})
    res, c1, mbt = _control_inputs(fx, "t1", ["f.txt"])
    repo, carried = str(fx.work), res["paths"][0]
    unchanged = {"path": "other.txt", "state": "carry", "head": None, "base": None, "source": ("100644", fx.blob(mbt, "other.txt"))}
    same = dict(carried, state="same")

    def ctl(rows):
        return wp.control_run(repo, mbt, res["tip"], c1, res["new_tree"], rows, set(), lambda line: None)

    assert ctl([unchanged]) is None and ctl([same]) is None
    assert ctl([same, unchanged, carried])["path"] == "f.txt"


def test_a_control_edit_that_cannot_be_built_passes_over_its_row(fx, monkeypatch):
    fx.chain("t1", {"f.txt": F0.replace("l3", "L3"), "g.txt": G0.replace("g3", "G3")})
    res, c1, mbt = _control_inputs(fx, "t1", ["f.txt", "g.txt"])
    real = wp.control_bytes
    monkeypatch.setattr(wp, "control_bytes", lambda repo, base_oid, src_oid: None if base_oid == fx.blob(fx.base, "f.txt") else real(repo, base_oid, src_oid))
    got = wp.control_run(str(fx.work), mbt, res["tip"], c1, res["new_tree"], res["paths"], set(), lambda line: None)
    assert got["path"] == "g.txt"


def test_a_tip_merge_tree_that_differs_with_the_carry_is_refused(fx, monkeypatch):
    fx.chain("t1", {"f.txt": F0.replace("l3", "L3")})
    pre, refs = fx.head(), fx.refs()
    real, calls = wp.merge_run, []

    def fake(repo, a, b):
        run = real(repo, a, b)
        calls.append(a)
        return dict(run, tree="f" * 40) if len(calls) == 2 else run

    monkeypatch.setattr(wp, "merge_run", fake)
    res = fx.run("t1", ["f.txt"])
    assert res["code"] == "tree-differs" and "ffffffffffff" in res["text"]
    _untouched(fx, pre, refs)


@pytest.mark.parametrize("which", [1, 2], ids=["baseline-merge", "carried-merge"])
def test_a_merge_tree_that_gives_no_tree_is_refused_on_either_side(fx, monkeypatch, which):
    fx.chain("t1", {"f.txt": F0.replace("l3", "L3")})
    pre, refs = fx.head(), fx.refs()
    real, calls = wp.merge_run, []

    def fake(repo, a, b):
        calls.append(a)
        return {"status": "error", "tree": None, "conflicts": [], "rc": 128, "err": "boom"} if len(calls) == which else real(repo, a, b)

    monkeypatch.setattr(wp, "merge_run", fake)
    res = fx.run("t1", ["f.txt"])
    assert res["code"] == "simulation-failed" and "boom" in res["text"]
    assert any("no tree (rc 128)" in ln for ln in res["lines"])
    _untouched(fx, pre, refs)


def test_differing_trees_refuse_only_when_both_merges_are_clean(fx, monkeypatch):
    fx.chain("t1", {"f.txt": F0.replace("l3", "L3")})
    real, calls = wp.merge_run, []

    def fake(repo, a, b):
        calls.append(a)
        if len(calls) == 1:
            return {"status": "conflict", "tree": "a" * 40, "conflicts": ["z.txt"], "rc": 1, "err": ""}
        if len(calls) == 2:
            return {"status": "clean", "tree": "b" * 40, "conflicts": [], "rc": 0, "err": ""}
        return real(repo, a, b)

    monkeypatch.setattr(wp, "merge_run", fake)
    res = fx.run("t1", ["f.txt"], dry_run=True)
    assert res["verdict"] == "WOULD LAND" and res["simulation"]["verdict"] == "NO NEW STRANDING"


def test_a_control_that_conflicts_somewhere_else_does_not_prove_the_probe(fx, monkeypatch):
    fx.chain("t1", {"f.txt": F0.replace("l3", "L3")})
    pre, refs = fx.head(), fx.refs()
    monkeypatch.setattr(wp, "control_run", lambda *a, **k: {"path": "f.txt", "status": "conflict", "conflicts": ["other.txt"]})
    res = fx.run("t1", ["f.txt"])
    assert res["code"] == "probe-blind" and res["simulation"]["verdict"] == "PROBE BLIND"
    _untouched(fx, pre, refs)


def test_a_scratch_commit_that_cannot_be_made_is_refused(fx, monkeypatch):
    fx.chain("t1", {"f.txt": F0.replace("l3", "L3")})
    pre, refs = fx.head(), fx.refs()
    monkeypatch.setattr(wp, "commit_tree", lambda repo, tree, parent, msg: (None, "no identity"))
    res = fx.run("t1", ["f.txt"])
    assert res["code"] == "simulation-failed" and "no identity" in res["text"]
    _untouched(fx, pre, refs)


# ---------------------------------------------------------------- refusals change nothing

@pytest.mark.parametrize("paths,code", [([], "paths-required"), (["../x"], "path-invalid"), (["nope.txt"], "absent-at-source"),
                                         (["sub"], "not-a-file")])
def test_a_path_that_cannot_be_carried_is_refused(fx, paths, code):
    fx.chain("t1", {"sub/x.txt": "1\n"})
    pre, refs = fx.head(), fx.refs()
    res = fx.run("t1", paths)
    assert res["verdict"] == "REFUSED" and res["code"] == code
    _untouched(fx, pre, refs)


def test_a_second_carry_is_a_noop_and_a_merged_tip_is_reported_as_merged(fx):
    fx.chain("t1", {"f.txt": F0.replace("l3", "L3")})
    assert fx.run("t1", ["f.txt"])["verdict"] == "LANDED"
    head = fx.head()
    again = fx.run("t1", ["f.txt"])
    assert again["verdict"] == "ALREADY CARRIED" and fx.head() == head and wp.exit_code(again) == 0
    assert again["lines"] == ["  carry f.txt: HEAD already has the source's copy: nothing to carry"]
    assert wp.render(again) == again["lines"] + ["port: ALREADY CARRIED | HEAD already has the source's copy of every named file"]
    _git(fx.work, "merge", "--no-edit", fx.ref("t1"))
    merged = fx.run("t1", ["f.txt"])
    assert merged["verdict"] == "ALREADY MERGED" and wp.exit_code(merged) == 0
    assert wp.render(merged) == ["port: ALREADY MERGED | the tip %s is already an ancestor of HEAD: nothing to carry" % merged["tip"][:12]]


def test_an_audited_tip_that_is_not_the_refs_tip_is_refused_and_a_prefix_is_accepted(fx):
    a, b = fx.chain("t1", {"f.txt": F0.replace("l3", "v1")}, {"g.txt": G0.replace("g3", "G3")})
    pre, refs = fx.head(), fx.refs()
    assert fx.run("t1", ["f.txt"], audited_tip="f" * 12)["code"] == "tip-moved"
    assert fx.run("t1", ["f.txt"], audited_tip=a[:12])["code"] == "tip-moved"
    assert fx.run("t1", ["f.txt"], audited_tip="zz")["code"] == "audited-tip-invalid"
    assert fx.run("t1", ["f.txt"], audited_tip=b[:12], dry_run=True)["verdict"] == "WOULD LAND"
    assert fx.run("t1", ["f.txt"], audited_tip=b[:12].upper(), dry_run=True)["verdict"] == "WOULD LAND"
    _untouched(fx, pre, refs)


def test_an_unresolvable_ref_or_source_is_refused(fx):
    fx.chain("t1", {"f.txt": F0.replace("l3", "L3")})
    elsewhere = fx.commit_main({"other.txt": "o2\n"}, "main moves")
    pre, refs = fx.head(), fx.refs()
    assert wp.run_port(str(fx.work), "refs/workers/alpha/none", ["f.txt"])["code"] == "ref-unresolved"
    assert fx.run("t1", ["f.txt"], source="nonexistent")["code"] == "from-unresolved"
    assert fx.run("t1", ["f.txt"], source=elsewhere)["code"] == "from-not-on-ref"
    _untouched(fx, pre, refs)


def test_a_staged_file_is_refused(fx):
    fx.chain("t1", {"f.txt": F0.replace("l3", "L3")})
    (Path(fx.work) / "other.txt").write_text("staged\n")
    _git(fx.work, "add", "other.txt")
    pre = fx.head()
    res = fx.run("t1", ["f.txt"])
    assert res["code"] == "index-not-empty" and "other.txt" in res["text"] and fx.head() == pre


def test_an_unborn_head_is_refused(tmp_path):
    repo = tmp_path / "fresh"
    assert _run(["git", "init", "-q", "--initial-branch=main", str(repo)]).returncode == 0
    _git(repo, "config", "user.email", "t@t")
    _git(repo, "config", "user.name", "t")
    commit = _git(repo, "commit-tree", _git(repo, "hash-object", "-t", "tree", "/dev/null"), "-m", "x")
    _git(repo, "update-ref", "refs/workers/alpha/x", commit)
    assert _run(["git", "-C", str(repo), "rev-parse", "--verify", "-q", "HEAD"]).returncode != 0
    res = wp.run_port(str(repo), "refs/workers/alpha/x", ["a.txt"])
    assert res["verdict"] == "REFUSED" and res["code"] == "head-unresolved"


def test_an_unreadable_index_is_refused(fx, monkeypatch):
    fx.chain("t1", {"f.txt": F0.replace("l3", "L3")})
    pre, refs = fx.head(), fx.refs()
    real = wp.git
    monkeypatch.setattr(wp, "git", lambda repo, *a, **k: (128, b"", "index boom") if a[:2] == ("diff", "--cached") else real(repo, *a, **k))
    res = fx.run("t1", ["f.txt"])
    assert res["code"] == "index-unreadable" and "index boom" in res["text"]
    _untouched(fx, pre, refs)


def test_an_ancestry_git_cannot_answer_is_refused(fx, monkeypatch):
    fx.chain("t1", {"f.txt": F0.replace("l3", "L3")})
    pre, refs = fx.head(), fx.refs()
    monkeypatch.setattr(wp, "_is_ancestor", lambda repo, a, b: None)
    res = fx.run("t1", ["f.txt"])
    assert res["code"] == "ancestry-unreadable"
    _untouched(fx, pre, refs)


def test_unrelated_history_is_refused(fx):
    _git(fx.work, "checkout", "-q", "--orphan", "island")
    _git(fx.work, "rm", "-rfq", ".")
    (Path(fx.work) / "z.txt").write_text("z\n")
    _git(fx.work, "add", "z.txt")
    _git(fx.work, "commit", "-q", "-m", "island")
    _git(fx.work, "update-ref", "refs/workers/alpha/island", _git(fx.work, "rev-parse", "HEAD"))
    _git(fx.work, "checkout", "-q", "-f", "main")
    pre = fx.head()
    res = wp.run_port(str(fx.work), "refs/workers/alpha/island", ["z.txt"])
    assert res["code"] == "no-merge-base" and fx.head() == pre


def test_a_failing_commit_is_refused_and_nothing_moves(fx, monkeypatch):
    fx.chain("t1", {"f.txt": F0.replace("l3", "L3")})
    pre, refs = fx.head(), fx.refs()
    real = wp.commit_tree
    calls = []

    def fake(repo, tree, parent, msg):
        calls.append(msg)
        return (None, "commit boom") if msg.startswith("Carry ") else real(repo, tree, parent, msg)

    monkeypatch.setattr(wp, "commit_tree", fake)
    res = fx.run("t1", ["f.txt"])
    assert res["code"] == "commit-tree-failed" and "commit boom" in res["text"] and calls
    _untouched(fx, pre, refs)


def test_a_fast_forward_git_refuses_is_refused_with_git_s_own_words(fx):
    fx.chain("t1", {"f.txt": F0.replace("l3", "L3")})
    (Path(fx.work) / "f.txt").write_text("mine\n")
    pre = fx.head()
    res = fx.run("t1", ["f.txt"])
    assert res["code"] == "ff-refused" and "f.txt" in res["text"] and "commit your OWN churn" in res["text"]
    assert fx.head() == pre and (Path(fx.work) / "f.txt").read_text() == "mine\n"


def test_an_unreadable_tree_listing_is_refused(fx, monkeypatch):
    fx.chain("t1", {"f.txt": F0.replace("l3", "L3")})
    pre, refs = fx.head(), fx.refs()
    monkeypatch.setattr(wp, "ls_tree", lambda repo, rev, *specs, recursive=False: (None, "ls boom"))
    res = fx.run("t1", ["f.txt"])
    assert res["code"] == "paths-unreadable" and "ls boom" in res["text"]
    _untouched(fx, pre, refs)


def test_a_carry_tree_that_cannot_be_built_or_differs_from_the_carried_files_is_refused(fx, monkeypatch):
    fx.chain("t1", {"f.txt": F0.replace("l3", "L3")})
    pre, refs = fx.head(), fx.refs()
    monkeypatch.setattr(wp, "build_held_tree", lambda repo, tree, entries: (None, "tree boom"))
    assert fx.run("t1", ["f.txt"])["code"] == "carry-tree-failed"
    wrong = _git(fx.work, "rev-parse", "HEAD^{tree}")
    monkeypatch.setattr(wp, "build_held_tree", lambda repo, tree, entries: (wrong, ""))
    res = fx.run("t1", ["f.txt"])
    assert res["code"] == "delta-wrong" and "no path" in res["text"] and "f.txt" in res["text"]
    _untouched(fx, pre, refs)


# ---------------------------------------------------------------- dry run, json, the landing check

def test_dry_run_builds_the_tree_and_moves_nothing(fx):
    fx.chain("t1", {"f.txt": F0.replace("l3", "L3")})
    pre, refs = fx.head(), fx.refs()
    res = fx.run("t1", ["f.txt"], dry_run=True)
    assert res["verdict"] == "WOULD LAND" and res["simulation"]["verdict"] == "NO NEW STRANDING"
    _untouched(fx, pre, refs)


def test_check_landed_is_empty_after_a_real_carry_and_names_each_broken_claim(fx):
    fx.chain("t1", {"f.txt": F0.replace("l3", "L3"), "g.txt": G0.replace("g3", "G3")})
    res = fx.run("t1", ["f.txt"])
    repo, rows, base_run = str(fx.work), res["paths"], res["simulation"]["baseline"]
    args = (repo, res["pre"], res["tip"], res["commit"], res["new_tree"], rows, base_run)
    assert wp.check_landed(*args) == []
    assert any("HEAD is" in f for f in wp.check_landed(repo, res["pre"], res["tip"], "0" * 40, res["new_tree"], rows, base_run))
    assert any("parent of HEAD" in f for f in wp.check_landed(repo, res["tip"], res["tip"], res["commit"], res["new_tree"], rows, base_run))
    assert any("HEAD's tree" in f for f in wp.check_landed(repo, res["pre"], res["tip"], res["commit"], res["pre"], rows, base_run))
    other = [dict(rows[0], source=("100644", "1" * 40))]
    assert any("f.txt is not the source's copy" in f for f in wp.check_landed(repo, res["pre"], res["tip"], res["commit"], res["new_tree"], other, base_run))
    extra = rows + [dict(rows[0], path="g.txt")]
    assert any("not exactly the carried files" in f for f in wp.check_landed(repo, res["pre"], res["tip"], res["commit"], res["new_tree"], extra, base_run))
    moved_tree = dict(base_run, tree="1" * 40)
    assert any("no longer merges" in f for f in wp.check_landed(repo, res["pre"], res["tip"], res["commit"], res["new_tree"], rows, moved_tree))
    worse = dict(base_run, status="conflict", conflicts=["zzz"])
    assert wp.check_landed(repo, res["pre"], res["tip"], res["commit"], res["new_tree"], rows, worse) == []
    _git(fx.work, "merge", "--no-ff", "--no-edit", "-q", fx.ref("t1"))
    two_parents = wp.check_landed(*args[:3], fx.head(), *args[4:])
    assert any("second parent" in f for f in two_parents)


def test_check_landed_names_a_conflict_the_baseline_did_not_have(fx, monkeypatch):
    fx.chain("t1", {"f.txt": F0.replace("l3", "L3")})
    res = fx.run("t1", ["f.txt"])
    base_run = res["simulation"]["baseline"]
    assert base_run["status"] == "clean" and base_run["conflicts"] == []
    monkeypatch.setattr(wp, "merge_run", lambda repo, a, b: {"status": "conflict", "tree": base_run["tree"], "conflicts": ["new.txt"], "rc": 1, "err": ""})
    got = wp.check_landed(str(fx.work), res["pre"], res["tip"], res["commit"], res["new_tree"], res["paths"], base_run)
    assert len(got) == 1 and "no longer merges" in got[0] and "CONFLICT in new.txt" in got[0]


def test_a_landing_whose_assertions_fail_is_reported_with_head_moved(fx, monkeypatch):
    fx.chain("t1", {"f.txt": F0.replace("l3", "L3")})
    pre = fx.head()
    monkeypatch.setattr(wp, "check_landed", lambda *a, **k: ["a broke"])
    res = fx.run("t1", ["f.txt"])
    assert res["verdict"] == "ASSERT FAILED" and res["failures"] == ["a broke"] and fx.head() != pre
    assert wp.exit_code(res) == 4 and wp.render(res)[-2] == "  ASSERTION FAILED: a broke"


def test_check_landed_names_a_merge_tree_that_cannot_be_re_run(fx, monkeypatch):
    fx.chain("t1", {"f.txt": F0.replace("l3", "L3")})
    res = fx.run("t1", ["f.txt"])
    monkeypatch.setattr(wp, "merge_run", lambda repo, a, b: {"status": "error", "tree": None, "conflicts": [], "rc": 128, "err": ""})
    got = wp.check_landed(str(fx.work), res["pre"], res["tip"], res["commit"], res["new_tree"], res["paths"], res["simulation"]["baseline"])
    assert got == ["could not re-run merge-tree for the ref's tip"]


def test_render_names_each_failed_assertion_and_that_head_moved():
    res = {"verdict": "ASSERT FAILED", "failures": ["a broke", "b broke"], "paths": [{"state": "carry"}], "tip": "a" * 40,
           "pre": "b" * 40, "head": "c" * 40, "lines": []}
    out = wp.render(res)
    assert out[:2] == ["  ASSERTION FAILED: a broke", "  ASSERTION FAILED: b broke"]
    assert "HEAD MOVED but an assertion failed" in out[-1] and wp.exit_code(res) == 4


def test_describe_names_each_merge_outcome():
    assert wp.describe({"status": "error", "rc": 128}) == "no tree (rc 128)"
    assert wp.describe({"status": "clean", "tree": "a" * 40, "rc": 0}) == "clean, tree " + "a" * 12
    two = wp.describe({"status": "conflict", "tree": "t", "conflicts": ["a.txt", "b.txt"], "rc": 1})
    assert two.startswith("CONFLICT in ") and "a.txt" in two and "b.txt" in two and two.endswith("(rc 1)")
    assert wp.describe({"status": "conflict", "tree": "t", "conflicts": [], "rc": 1}) == "CONFLICT in (no path named) (rc 1)"


def test_commit_tree_makes_a_child_of_the_given_parent_and_says_why_it_could_not(fx):
    repo, pre = str(fx.work), fx.head()
    tree = _git(fx.work, "rev-parse", "HEAD^{tree}")
    oid, why = wp.commit_tree(repo, tree, pre, "a message")
    assert why == "" and _git(fx.work, "rev-parse", oid + "^") == pre and _git(fx.work, "log", "-1", "--format=%s", oid) == "a message"
    bad, why = wp.commit_tree(repo, "0" * 40, pre, "a message")
    assert bad is None and why


def test_exit_codes():
    assert wp.exit_code({"verdict": "LANDED"}) == 0 and wp.exit_code({"verdict": "WOULD LAND"}) == 0
    assert wp.exit_code({"verdict": "ALREADY CARRIED"}) == 0 and wp.exit_code({"verdict": "REFUSED"}) == 3


def test_json_output_parses_and_carries_the_simulation(fx):
    fx.chain("t1", {"f.txt": F0.replace("l3", "L3")})
    r = fx.port("t1", "--path", "f.txt", "--json")
    doc = json.loads(r.stdout)
    assert r.returncode == 0 and doc["verdict"] == "LANDED" and doc["simulation"]["verdict"] == "NO NEW STRANDING"
    assert doc["paths"][0]["path"] == "f.txt" and doc["simulation"]["control"]["status"] == "conflict"


def test_the_cli_prints_each_report_line_once_and_a_refusal_exits_3(fx):
    fx.chain("t1", {"f.txt": F0.replace("l3", "L3")})
    r = fx.port("t1", "--path", "f.txt")
    assert r.returncode == 0, r.stdout + r.stderr
    out = r.stdout.splitlines()
    assert sum(1 for ln in out if ln.startswith("  carry f.txt")) == 1 and sum(1 for ln in out if ln.startswith("  simulation:")) == 1
    assert out[-1].startswith("port: LANDED")
    bad = fx.port("t1", "--path", "nope.txt")
    assert bad.returncode == 3 and "REFUSED (absent-at-source)" in bad.stdout and "Nothing was changed" in bad.stdout


def test_the_cli_prints_a_noop_carry_once(fx):
    fx.chain("t1", {"f.txt": F0.replace("l3", "L3")})
    assert fx.port("t1", "--path", "f.txt").returncode == 0
    r = fx.port("t1", "--path", "f.txt")
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.stdout.count("HEAD already has the source's copy: nothing to carry") == 1
    assert r.stdout.splitlines()[-1].startswith("port: ALREADY CARRIED")


def test_main_hands_out_lines_in_text_mode_only_and_passes_its_arguments(monkeypatch, capsys):
    seen = {}

    def fake(repo, ref, paths, **kw):
        seen.update(kw, paths=paths)
        if kw["emit"]:
            kw["emit"]("  carry x: y")
        return {"verdict": "ALREADY MERGED", "text": "t", "lines": [], "emitted": bool(kw["emit"])}

    monkeypatch.setattr(wp, "run_port", fake)
    wp.main(["port", "--repo", "r", "--ref", "x", "--path", "a", "--path", "b", "--from", "c0ffee", "--audited-tip", "abc"])
    assert callable(seen["emit"]) and seen["paths"] == ["a", "b"] and seen["source"] == "c0ffee" and seen["audited_tip"] == "abc"
    assert "  carry x: y" in capsys.readouterr().out
    wp.main(["port", "--repo", "r", "--ref", "x", "--json"])
    assert seen["emit"] is None and seen["paths"] == [] and seen["source"] is None
    capsys.readouterr()


# ---------------------------------------------------------------- the shell wiring

def test_shell_port_lands_the_named_file_and_leaves_the_ref_unmerged(fx):
    (a,) = fx.chain("t1", {"f.txt": F0.replace("l3", "L3"), "g.txt": G0.replace("g3", "G3")})
    pre = fx.head()
    r = fx.consume("--port", fx.ref("t1"), "--wanted", "f.txt")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "port: LANDED" in r.stdout and fx.blob("HEAD", "f.txt") == fx.blob(a, "f.txt")
    assert fx.blob("HEAD", "g.txt") == fx.blob(pre, "g.txt")


def test_shell_port_passes_from_tip_and_dry_run_through(fx):
    a, b = fx.chain("t1", {"f.txt": F0.replace("l3", "v1")}, {"f.txt": F0.replace("l3", "v2")})
    pre = fx.head()
    refused = fx.consume("--port", fx.ref("t1"), "--wanted", "f.txt", "--from", a)
    assert refused.returncode == 1 and "REFUSED (strands)" in refused.stdout and fx.head() == pre
    stale = fx.consume("--port", fx.ref("t1"), "--wanted", "f.txt", "--tip", "f" * 12)
    assert stale.returncode == 1 and "REFUSED (tip-moved)" in stale.stdout and fx.head() == pre
    dry = fx.consume("--port", fx.ref("t1"), "--wanted", "f.txt", "--tip", b[:12], "--dry-run", "--json")
    assert dry.returncode == 0, dry.stdout + dry.stderr
    assert json.loads(dry.stdout)["verdict"] == "WOULD LAND" and fx.head() == pre


def test_shell_a_mistyped_dry_run_carries_nothing(fx):
    fx.chain("t1", {"f.txt": F0.replace("l3", "L3")})
    pre = fx.head()
    r = fx.consume("--port", fx.ref("t1"), "--wanted", "f.txt", "--dryrun")
    assert r.returncode == 1 and "REFUSED: unknown argument: --dryrun" in r.stderr and fx.head() == pre


def test_shell_port_without_a_wanted_file_is_refused_by_the_helper(fx):
    fx.chain("t1", {"f.txt": F0.replace("l3", "L3")})
    pre = fx.head()
    r = fx.consume("--port", fx.ref("t1"))
    assert r.returncode == 1 and "REFUSED (paths-required)" in r.stdout and fx.head() == pre
    last = fx.consume("--port", fx.ref("t1"), "--wanted")
    assert last.returncode == 1 and "REFUSED (path-invalid)" in last.stdout and fx.head() == pre


def test_shell_port_is_its_own_mode(fx):
    fx.chain("t1", {"f.txt": F0.replace("l3", "L3")})
    pre = fx.head()
    for extra in (["--hold"], ["--merge", fx.ref("t1")], ["--hold-path", "f.txt"]):
        r = fx.consume("--port", fx.ref("t1"), "--wanted", "f.txt", *extra)
        out = r.stdout + r.stderr
        assert r.returncode == 1 and "REFUSED" in out and "its own mode" in out and fx.head() == pre


def test_shell_from_needs_port(fx):
    fx.chain("t1", {"f.txt": F0.replace("l3", "L3")})
    pre = fx.head()
    r = fx.consume("--from", "abc1234")
    out = r.stdout + r.stderr
    assert r.returncode == 1 and "REFUSED" in out and "--from" in out and fx.head() == pre


def test_shell_port_of_a_ref_that_is_not_there_is_refused(fx):
    pre = fx.head()
    r = fx.consume("--port", "refs/workers/alpha/none", "--wanted", "f.txt")
    assert r.returncode == 1 and "no such ref locally" in (r.stdout + r.stderr) and fx.head() == pre
