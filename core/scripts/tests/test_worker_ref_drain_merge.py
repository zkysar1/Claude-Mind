"""Tests for `worker-ref-consume.sh --drain --merge --plan <file>` and worker_ref_drain.merge_rows ().

The merge step replaces the loop a reducer used to copy out of an experience record at every drain. What it
promises is asserted against the COMMITS the merges make and the refs' own positions, never against file content
a copy would have produced anyway (guard-5011): the second parents of the merge commits are the audited tips, in
plan order; a ref that moved after the audit is where the run stops, and nothing from it is merged; a refused
`--merge` leaves the earlier merges in place and says so in the exit code. Every refusal has the same fixture
passing beside it, so a refusal cannot be a fixture that never merged (the positive control).

All fixtures are self-contained tmp repos with a bare origin: no network, no live daemon, no world store.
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
import worker_ref_drain as wrd  # noqa: E402

CONSUME = SCRIPTS / "worker-ref-consume.sh"
DAY1 = "2026-01-01T00:00:00Z"
DAY2 = "2026-01-02T00:00:00Z"
DAY3 = "2026-01-03T00:00:00Z"


def _run(cmd, cwd=None, env=None):
    e = os.environ.copy()
    if env:
        e.update(env)
    return subprocess.run(cmd, cwd=cwd, env=e, capture_output=True, text=True, timeout=120)


def _git(repo, *args, env=None):
    r = _run(["git", "-C", str(repo), *args], env=env)
    assert r.returncode == 0, f"git {args} failed: {r.stderr}"
    return r.stdout.strip()


class Fx:
    def __init__(self, origin, work, tmp):
        self.origin, self.work, self.tmp = origin, work, tmp

    def tip(self, sid, files, when=DAY1):
        """One commit on main carrying `files`, pushed to refs/workers/alpha/<sid> on origin."""
        env = {"GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when}
        _git(self.work, "checkout", "-q", "-b", "tmp-" + sid, "main")
        for rel, text in files.items():
            p = Path(self.work) / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text)
        _git(self.work, "add", "-A")
        _git(self.work, "commit", "-q", "-m", "worker " + sid, env=env)
        sha = _git(self.work, "rev-parse", "HEAD")
        _git(self.work, "push", "-q", "origin", f"{sha}:refs/workers/alpha/{sid}")
        _git(self.work, "checkout", "-q", "main")
        _git(self.work, "branch", "-q", "-D", "tmp-" + sid)
        return sha

    def commit_main(self, files, msg="main change"):
        for rel, text in files.items():
            p = Path(self.work) / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text)
        _git(self.work, "add", "-A")
        _git(self.work, "commit", "-q", "-m", msg)

    def consume(self, *args, env=None):
        return _run([BASH, CONSUME.as_posix(), "--repo", str(self.work), *args], env=env)

    def plan(self, name="plan.json"):
        """The plan through the shell with --save (it fetches the worker refs, so the local refs exist) -> (path, doc)."""
        path = self.tmp / name
        r = self.consume("--drain", "--save", str(path))
        assert r.returncode == 0, r.stderr
        return path, json.loads(path.read_text())

    def merge(self, path, *extra, env=None):
        return self.consume("--drain", "--merge", "--plan", str(path), *extra, env=env)

    def rev(self, rev="HEAD"):
        return _git(self.work, "rev-parse", rev)

    def in_head(self, sha):
        return _run(["git", "-C", str(self.work), "merge-base", "--is-ancestor", sha, "HEAD"]).returncode == 0


@pytest.fixture(autouse=True)
def _hermetic_carrier_read(tmp_path_factory, monkeypatch):
    """A plan asks the retire gate about every ref origin/main holds, and the gate reads the heartbeat carrier from
    the store of record. No test here may read that store: every Body is alive."""
    p = tmp_path_factory.mktemp("carrier") / "carrier.py"
    p.write_text("import json\nprint(json.dumps({'verdict': 'fresh-correct', 'evidence': {'carrier_age_minutes': 400}}))\n")
    monkeypatch.setenv("WORKER_REF_CARRIER_READER", str(p))


@pytest.fixture()
def fx(tmp_path):
    origin, work = tmp_path / "origin.git", tmp_path / "work"
    assert _run(["git", "init", "-q", "--bare", "--initial-branch=main", str(origin)]).returncode == 0
    assert _run(["git", "clone", "-q", str(origin), str(work)]).returncode == 0
    _git(work, "config", "user.email", "t@t")
    _git(work, "config", "user.name", "t")
    _git(work, "checkout", "-q", "-b", "main")
    (work / "f.txt").write_text("a\nb\nc\n")
    _git(work, "add", ".")
    _git(work, "commit", "-q", "-m", "base")
    _git(work, "push", "-q", "origin", "main")
    return Fx(origin, work, tmp_path)


def _two_tips(fx):
    """Two clean tips, then a main commit so each merge is a real merge commit, then the plan.
    The sids sort the other way round to the dates: the plan's order is the DATE order."""
    ta = fx.tip("sid-z-first", {"docs/a.md": "a\n"}, when=DAY1)
    tb = fx.tip("sid-a-second", {"docs/b.md": "b\n"}, when=DAY2)
    fx.commit_main({"other.txt": "o\n"})
    path, saved = fx.plan()
    assert [m["tip"] for m in saved["planned"]["merge"]] == [ta, tb]
    return ta, tb, path, saved


REF_A, REF_B = "refs/workers/alpha/sid-z-first", "refs/workers/alpha/sid-a-second"


# ------------------------------------------------------------------ the merges

def test_merges_the_cleared_tips_in_plan_order_and_lands_as_planned(fx):
    ta = fx.tip("sid-z-first", {"docs/a.md": "a\n"}, when=DAY1)
    tb = fx.tip("sid-a-second", {"docs/b.md": "b\n"}, when=DAY2)
    tc = fx.tip("sid-conf", {"f.txt": "a\nTIP\nc\n"}, when=DAY3)
    fx.commit_main({"f.txt": "a\nMAIN\nc\n"})
    path, saved = fx.plan()
    assert [m["tip"] for m in saved["planned"]["merge"]] == [ta, tb]
    assert [r["verdict"] for r in saved["planned"]["refused"]] == ["STOP"]          # sid-conf: not this mode's
    pre = fx.rev()
    r = fx.merge(path)
    assert r.returncode == 0, r.stdout + r.stderr
    # two merge commits whose second parents are the cleared tips, in plan order; the refused tip is not in HEAD
    assert fx.rev("HEAD^2") == tb and fx.rev("HEAD~1^2") == ta and fx.rev("HEAD~2") == pre
    assert not fx.in_head(tc)
    # the tree the merges made is the tree the plan said they would make (the tested tree)
    assert fx.rev("HEAD^{tree}") == saved["planned"]["tree"]
    assert fx.rev("HEAD~1^{tree}") != saved["planned"]["tree"]                       # control: the chain is pinned
    land = fx.consume("--drain", "--landed", "--plan", str(path), "--json")
    assert land.returncode == 0 and json.loads(land.stdout)["verdict"] == "LANDED AS PLANNED", land.stdout
    # HEAD and its tree are printed before and after each merge
    assert r.stdout.count("  before: HEAD") == 2 and r.stdout.count("  after:  HEAD") == 2
    assert "drain merge: DONE, 2/2 planned tip(s) are in HEAD (2 merged by this call)" in r.stdout
    assert "HEAD %s tree %s" % (fx.rev()[:12], fx.rev("HEAD^{tree}")[:12]) in r.stdout.rstrip("\n").split("\n")[-1]


def test_a_second_run_of_the_same_plan_merges_nothing_more(fx):
    _, _, path, _ = _two_tips(fx)
    assert fx.merge(path).returncode == 0
    head = fx.rev()
    r = fx.merge(path)
    assert r.returncode == 0 and fx.rev() == head, r.stderr
    assert r.stdout.count("already in HEAD") == 2 and "(0 merged by this call)" in r.stdout


def test_a_plan_that_clears_nothing_merges_nothing_and_exits_0(fx):
    fx.tip("sid-conf", {"f.txt": "a\nTIP\nc\n"})
    fx.commit_main({"f.txt": "a\nMAIN\nc\n"})
    path, saved = fx.plan()
    assert saved["planned"]["merge"] == []
    head = fx.rev()
    r = fx.merge(path)
    assert r.returncode == 0 and fx.rev() == head and "DONE, 0/0 planned tip(s)" in r.stdout


def test_the_merge_step_never_fetches_and_the_single_ref_route_does(fx):
    _, _, path, _ = _two_tips(fx)
    # GIT_TRACE goes to a FILE: the script sends a fetch's stderr to /dev/null, so a stderr trace would miss it.
    trace = fx.tmp / "trace.txt"
    r = fx.merge(path, env={"GIT_TRACE": str(trace)})
    assert r.returncode == 0, r.stderr
    text = trace.read_text()
    assert "git ls-remote" in text and "git fetch" not in text
    assert "git push" not in text                         # the header says it never pushes either (--retire's delete is a push)
    # control: the same trace sees a fetch when one runs (the single-ref route fetches before it merges)
    trace.unlink()
    ctl = fx.consume("--merge", REF_A, env={"GIT_TRACE": str(trace)})
    assert ctl.returncode == 0 and "git fetch" in trace.read_text()


# ------------------------------------------------- a ref that moved after the audit

def _move(fx, sid, where):
    """Advance one worker ref after the audit: locally only, on origin only, or delete it on origin."""
    ref = "refs/workers/alpha/" + sid
    old = fx.rev(ref)
    new = _git(fx.work, "commit-tree", old + "^{tree}", "-p", old, "-m", "moved after the audit")
    if where == "local":
        _git(fx.work, "update-ref", ref, new)
    elif where == "origin":
        _git(fx.work, "push", "-q", "origin", f"{new}:{ref}")
    elif where == "origin-deleted":
        _git(fx.work, "push", "-q", "origin", f":{ref}")
    return new


@pytest.mark.parametrize("which", ["sid-a-second", "sid-z-first"])
@pytest.mark.parametrize("where, says", [
    ("local", "the local ref reads"),
    ("origin", "origin's ref reads"),
    ("origin-deleted", "origin's ref reads nothing"),
    (None, None),                                       # the positive control: the same fixture, nothing moved
])
def test_a_ref_that_moved_after_the_audit_stops_before_that_tip_and_merges_nothing_from_it(fx, which, where, says):
    ta, tb, path, _ = _two_tips(fx)
    pre = fx.rev()
    if where:
        _move(fx, which, where)
    r = fx.merge(path)
    out = r.stdout + r.stderr
    if where is None:
        assert r.returncode == 0 and fx.in_head(ta) and fx.in_head(tb), out
        return
    moved_tip, other_tip = (tb, ta) if which == "sid-a-second" else (ta, tb)
    assert r.returncode == 1, out
    assert "STOPPED at refs/workers/alpha/%s" % which in r.stderr and says in r.stderr
    assert not fx.in_head(moved_tip)                      # nothing from the moved ref was merged
    if which == "sid-a-second":                           # the earlier tip landed, then the run stopped
        assert fx.in_head(other_tip) and fx.rev("HEAD^2") == other_tip and fx.rev("HEAD~1") == pre
        assert "1 of 2 planned tip(s) are in HEAD" in r.stderr
    else:                                                 # the first tip moved: nothing was merged at all
        assert fx.rev() == pre and not fx.in_head(other_tip)
        assert "0 of 2 planned tip(s) are in HEAD" in r.stderr
    if where == "origin":                                 # no fetch ran: the local ref is still the audited tip
        assert fx.rev("refs/workers/alpha/" + which) == moved_tip


# ------------------------------------------------------------------ a refused --merge

@pytest.mark.parametrize("obstruction, says", [
    ("conflict", "MERGE CONFLICT on " + REF_B),
    ("untracked file", "MERGE REFUSED on " + REF_B),
    (None, None),                                       # the positive control: the same fixture, nothing in the way
])
def test_a_refused_merge_stops_at_that_tip_keeps_the_earlier_merges_and_says_so_in_the_exit_code(fx, obstruction, says):
    ta, tb, path, _ = _two_tips(fx)
    pre = fx.rev()
    if obstruction == "conflict":
        fx.commit_main({"docs/b.md": "main wrote this file first\n"})
        pre = fx.rev()
    elif obstruction == "untracked file":
        (fx.work / "docs").mkdir(exist_ok=True)
        (fx.work / "docs" / "b.md").write_text("mine, not committed\n")
    r = fx.merge(path)
    out = r.stdout + r.stderr
    if obstruction is None:
        assert r.returncode == 0 and fx.in_head(tb), out
        return
    assert r.returncode == 1, out
    assert says in r.stderr
    assert "STOPPED at %s" % REF_B in r.stderr and "--merge refused it (rc=1" in r.stderr
    assert fx.in_head(ta) and fx.rev("HEAD^2") == ta and fx.rev("HEAD~1") == pre   # the earlier merge stays
    assert not fx.in_head(tb)
    if obstruction == "conflict":
        assert _run(["git", "-C", str(fx.work), "rev-parse", "-q", "--verify", "MERGE_HEAD"]).returncode == 0
    else:                                                 # a refused merge never began: no conflict, file untouched
        assert _run(["git", "-C", str(fx.work), "rev-parse", "-q", "--verify", "MERGE_HEAD"]).returncode != 0
        assert (fx.work / "docs" / "b.md").read_text() == "mine, not committed\n"


def test_the_run_resumes_where_it_stopped_once_the_cause_is_cleared(fx):
    ta, tb, path, _ = _two_tips(fx)
    (fx.work / "docs").mkdir(exist_ok=True)
    (fx.work / "docs" / "b.md").write_text("in the way\n")
    assert fx.merge(path).returncode == 1 and fx.in_head(ta) and not fx.in_head(tb)
    (fx.work / "docs" / "b.md").unlink()
    r = fx.merge(path)
    assert r.returncode == 0, r.stdout + r.stderr
    assert fx.in_head(tb) and r.stdout.count("already in HEAD") == 1 and "(1 merged by this call)" in r.stdout


# --------------------------------------------------- refused before anything is merged

def test_a_call_that_is_not_this_mode_or_names_no_usable_plan_is_refused_with_exit_4_and_merges_nothing(fx):
    _, _, path, saved = _two_tips(fx)
    pre = fx.rev()
    moved = dict(saved, head_moved=True)
    (fx.tmp / "head-moved.json").write_text(json.dumps(moved))
    (fx.tmp / "no-planned.json").write_text(json.dumps({"tips": []}))
    (fx.tmp / "not-json.json").write_text("this is not a plan\n")
    cases = [
        (["--drain", "--merge"], "the drain's merge step"),                              # no --plan
        (["--merge", "--plan", str(path)], "the drain's merge step"),                    # no --drain
        (["--drain", "--merge", "--plan", str(fx.tmp / "missing.json")], "did not parse"),
        (["--drain", "--merge", "--plan", str(fx.tmp / "not-json.json")], "did not parse"),
        (["--drain", "--merge", "--plan", str(fx.tmp / "no-planned.json")], "no usable 'planned' block"),
        (["--drain", "--merge", "--plan", str(fx.tmp / "head-moved.json")], "HEAD moving"),
    ]
    for extra in (["--landed"], ["--post"], ["--verify"], ["--check"], ["--json"], ["--dry-run"], ["--hold"],
                  ["--save", str(fx.tmp / "x.json")], ["--tested-tree", "HEAD"], ["--tip", "abc123abc123"],
                  ["--port", REF_A], ["--retire", REF_A], ["--carry", REF_A], ["--uncarry", REF_A],
                  ["--hold-path", "f.txt"], ["--wanted", "f.txt"], ["--merge", REF_A]):
        cases.append((["--drain", "--merge", "--plan", str(path), *extra], "its own mode"))
    for args, says in cases:
        r = fx.consume(*args)
        assert r.returncode == 4 and says in r.stderr, (args, r.returncode, r.stdout + r.stderr)
        assert fx.rev() == pre, args                                                       # nothing was merged
    # control: the same plan, no extras, merges
    assert fx.consume("--drain", "--merge", "--plan", str(path)).returncode == 0 and fx.rev() != pre


def test_merge_with_a_ref_is_the_single_ref_route_and_an_empty_ref_still_falls_through(fx):
    ta, tb, _, _ = _two_tips(fx)
    r = fx.consume("--merge", REF_A)
    assert r.returncode == 0 and fx.in_head(ta) and not fx.in_head(tb), r.stdout + r.stderr
    assert "drain merge" not in r.stdout                                  # the single-ref route, not the drain's
    head = fx.rev()
    ok = fx.consume("--merge", "")                                        # unchanged: no ref means no merge here
    assert ok.returncode == 0 and fx.rev() == head


def test_help_names_the_mode():
    r = _run([BASH, CONSUME.as_posix(), "--help"])
    assert r.returncode == 0 and "--drain --merge --plan <file>" in r.stdout


def test_the_drain_merge_pins_every_cleared_row_to_its_audited_tip(fx):
    """ slice 2 / outcome 2: --drain --merge --plan passes --tip to the inner --merge for
    every cleared row, so the merge lands exactly the audited tip even if the ref moves between the
    assertion and the merge. The single-ref route logs 'merging <ref> at the audited tip <sha>' only
    when --tip is set (worker-ref-consume.sh merge_label); that line rides the drain's stdout, so its
    presence per cleared row is the pass-through's signature. Mutation control: drop --tip from the
    inner call and the string disappears."""
    ta, tb, path, saved = _two_tips(fx)
    r = fx.merge(path)
    out = r.stdout + r.stderr
    assert r.returncode == 0, out
    # each cleared tip's audited sha is named in its pinned merge line; the label rides the
    # drain's stdout for both the 'merging' and the 'merged' line, so assert the pinned form
    # per row rather than a total count. Mutation control: drop --tip from the inner call and
    # every "at the audited tip" line collapses to the bare ref and these assertions fail.
    assert "merging %s at the audited tip %s" % (REF_A, ta[:12]) in out, out
    assert "merged %s at the audited tip %s" % (REF_A, ta[:12]) in out, out
    assert "merging %s at the audited tip %s" % (REF_B, tb[:12]) in out, out
    assert "merged %s at the audited tip %s" % (REF_B, tb[:12]) in out, out
    assert out.count("at the audited tip") >= 4, out


# ------------------------------------------------------------------ merge_rows

def _doc(merge=(), refused=(), **kw):
    pre = "a" * 40
    doc = {"planned": {"pre": pre, "merge": list(merge), "refused": list(refused), "tree": None, "verify_first": False}}
    doc.update(kw)
    return doc


def _row(sid, tip, verdict="MERGE"):
    return {"ref": "refs/workers/alpha/" + sid, "tip": tip, "verdict": verdict}


def test_merge_rows_returns_the_cleared_tips_in_the_plans_order_both_verdicts():
    rows = [_row("sid-z", "b" * 40), _row("sid-a", "c" * 40, "MERGE-VERIFY-FIRST")]
    doc = _doc(rows)
    got, why = wrd.merge_rows(doc)
    assert why == "" and got == rows and got is not doc["planned"]["merge"]   # a copy, in the plan's order


@pytest.mark.parametrize("doc, says", [
    ({}, "no usable 'planned' block"),
    ([], "no usable 'planned' block"),
    ({"planned": {"pre": "a" * 40, "merge": "x", "refused": []}}, "no usable 'planned' block"),
    (_doc([{"ref": "refs/heads/main", "tip": "b" * 40}]), "no usable 'planned' block"),
    (_doc([{"ref": "refs/workers/alpha/s", "tip": "not-a-sha"}]), "no usable 'planned' block"),
    (_doc([_row("s", "b" * 40)], head_moved=True), "HEAD moving"),
])
def test_merge_rows_refuses_a_plan_it_cannot_read_and_hands_back_no_rows(doc, says):
    rows, why = wrd.merge_rows(doc)
    assert rows == [] and says in why


def test_merge_rows_reads_a_plan_the_landing_check_reads_the_same_way(tmp_path):
    """One predicate for both readers: a plan the landing check calls unusable is unusable here."""
    for bad in ({"planned": {"pre": "zz", "merge": [], "refused": []}}, {"planned": {}}, {}):
        assert wrd.merge_rows(bad)[1] and wrd.landed(str(tmp_path), bad)["reasons"][0]["code"] == "plan-unusable"


def test_merge_rows_cli_prints_one_tab_separated_line_per_cleared_tip(tmp_path, capsys):
    plan = tmp_path / "plan.json"
    plan.write_text(json.dumps(_doc([_row("sid-z", "b" * 40), _row("sid-a", "c" * 40, "MERGE-VERIFY-FIRST")])))
    assert wrd.main(["merge-rows", "--plan", str(plan)]) == 0
    assert capsys.readouterr().out.split("\n") == [
        "refs/workers/alpha/sid-z\t%s\tMERGE" % ("b" * 40), "refs/workers/alpha/sid-a\t%s\tMERGE-VERIFY-FIRST" % ("c" * 40), ""]
    plan.write_text(json.dumps(_doc()))
    assert wrd.main(["merge-rows", "--plan", str(plan)]) == 0 and capsys.readouterr().out == ""


def test_merge_rows_cli_exits_2_on_a_plan_it_refuses_and_4_on_a_usage_error(tmp_path, capsys):
    assert wrd.main(["merge-rows", "--plan", str(tmp_path / "missing.json")]) == 2
    assert "did not parse" in capsys.readouterr().err
    plan = tmp_path / "plan.json"
    plan.write_text(json.dumps({"planned": {}}))
    assert wrd.main(["merge-rows", "--plan", str(plan)]) == 2
    assert "nothing was merged" in capsys.readouterr().err
    with pytest.raises(SystemExit) as ei:                                # a usage error is a fault, never a verdict
        wrd.main(["merge-rows"])
    assert ei.value.code == wrd.FAULT_RC == 4 and "drain FAULT: UsageError" in capsys.readouterr().err
