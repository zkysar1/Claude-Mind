"""Tests for worker_ref_drain.py and `worker-ref-consume.sh --drain` (, unit 1).

The plan is READ-ONLY and its verdicts decide what a reducer merges, so every
test here pins a verdict against a real git fixture and, where a verdict is
built from a measurement that can fail quietly, against the failing read too.
The measurement that fails quietly is `git merge-tree`: a bad ref exits 1 with
NOTHING on stdout, exactly like a conflict's rc, so a classifier keyed on rc
alone reads an unreadable tip as a conflicted one (and a different one reads it
as clean). Both directions are pinned.

All git fixtures are self-contained tmp repos; no network, no live daemon, no
world store (--drain never runs --check, whose producer gate writes one).
"""
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _bash_helpers import BASH  # noqa: E402  (guard-580: never bare "bash" argv)

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
import worker_ref_drain as wrd  # noqa: E402

CONSUME = SCRIPTS / "worker-ref-consume.sh"
DRAIN_PY = SCRIPTS / "worker_ref_drain.py"
AUDIT_PY = SCRIPTS / "carrier_merge_audit.py"
OID = "a" * 40
DAY1 = "2026-01-01T00:00:00Z"
DAY2 = "2026-01-02T00:00:00Z"


def _run(cmd, cwd=None, env=None, stdin=None):
    e = os.environ.copy()
    if env:
        e.update(env)
    return subprocess.run(cmd, cwd=cwd, env=e, input=stdin, capture_output=True, text=True, timeout=120)


def _git(repo, *args, env=None):
    r = _run(["git", "-C", str(repo), *args], env=env)
    assert r.returncode == 0, f"git {args} failed: {r.stderr}"
    return r.stdout.strip()


class Fx:
    def __init__(self, origin, work):
        self.origin, self.work = origin, work

    def tip(self, sid, files, when=DAY1, base="main", force_add=False):
        """One commit on `base` carrying `files`, pushed to refs/workers/alpha/<sid>."""
        env = {"GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when}
        _git(self.work, "checkout", "-q", "-b", "tmp-" + sid, base)
        for rel, text in files.items():
            p = Path(self.work) / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text)
        if force_add:
            _git(self.work, "add", "-f", "--", *files)
        else:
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
        return _git(self.work, "rev-parse", "HEAD")

    def fetch_workers(self):
        _git(self.work, "fetch", "-q", "--prune", "origin", "+refs/workers/*:refs/workers/*")

    def consume(self, *args):
        return _run([BASH, CONSUME.as_posix(), "--repo", str(self.work), *args])

    def plan(self, *extra):
        r = self.consume("--drain", "--json", *extra)
        assert r.returncode == 0, r.stderr
        return json.loads(r.stdout)

    def report(self):
        """The existing --json report (fetches the worker refs pushed to origin first)."""
        r = self.consume("--json")
        assert r.returncode == 0, r.stderr
        return json.loads(r.stdout)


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
    _git(work, "add", ".")
    _git(work, "commit", "-q", "-m", "base")
    _git(work, "push", "-q", "origin", "main")
    return Fx(origin, work)


def _by_sid(plan):
    return {t["ref"].rsplit("/", 1)[1]: t for t in plan["tips"]}


def _codes(tip):
    return [r["code"] for r in tip["reasons"]]


def _stub_audit(tmp_path, name, body):
    p = tmp_path / name
    p.write_text(body)
    return str(p)


def _carrier_by_sid(tmp_path, table, default="fresh-correct"):
    """A hermetic stand-in for the heartbeat-carrier read (WORKER_REF_CARRIER_READER, the gate's
    test seam): answers by sid, so one plan can hold a dead, a live and an unknown Body."""
    p = tmp_path / "carrier-by-sid.py"
    p.write_text("import json, sys\nT = %r\nv = T.get(sys.argv[2], %r)\n"
                 "print(json.dumps({'verdict': v, 'evidence': {'carrier_age_minutes': 400}}))\n" % (table, default))
    return str(p)


@pytest.fixture(autouse=True)
def _hermetic_world(tmp_path_factory, monkeypatch):
    """--drain --save keeps a receipt under the world store (): never the live one."""
    monkeypatch.setenv("MIND_WORLD", str(tmp_path_factory.mktemp("hermetic-world")))


@pytest.fixture(autouse=True)
def _hermetic_carrier_read(tmp_path_factory, monkeypatch):
    """Every retire candidate is now asked what the retire gate says, and the gate reads the
    heartbeat carrier from the store of record. No test here may read that store: every Body is
    alive unless a test says otherwise."""
    monkeypatch.setenv("WORKER_REF_CARRIER_READER", _carrier_by_sid(tmp_path_factory.mktemp("carrier"), {}))


# ---------------------------------------------------------------- pure parsers

def test_merge_tree_clean_is_clean():
    assert wrd.parse_merge_tree_z(0, OID.encode() + b"\0") == ("clean", OID, [])


def test_merge_tree_conflict_lists_names_and_ignores_messages():
    out = (OID.encode() + b"\0f.txt\0g.txt\0\0" + b"1\0f.txt\0CONFLICT (contents)\0"
           b"CONFLICT (content): Merge conflict in f.txt\n\0")
    assert wrd.parse_merge_tree_z(1, out) == ("conflict", OID, ["f.txt", "g.txt"])


def test_merge_tree_conflict_with_no_parsed_name_is_still_a_conflict():
    assert wrd.parse_merge_tree_z(1, OID.encode() + b"\0\0")[0] == "conflict"


def test_merge_tree_rc1_with_empty_stdout_is_an_error_not_a_conflict():
    # A bad ref exits 1 with nothing on stdout (measured, git 2.43).
    assert wrd.parse_merge_tree_z(1, b"") == ("error", None, [])


@pytest.mark.parametrize("rc,out", [
    (128, b""),                                  # unrelated histories
    (128, OID.encode() + b"\0"),                 # a tree id does not rescue a fatal rc
    (0, OID.encode() + b"\0f.txt\0"),            # rc 0 naming conflicts is inconsistent
    (0, b""),
    (2, OID.encode() + b"\0f.txt\0\0"),
])
def test_merge_tree_inconsistent_or_failed_runs_are_errors(rc, out):
    assert wrd.parse_merge_tree_z(rc, out)[0] == "error"


def test_numstat_binary_row_is_none_never_zero():
    rows = wrd.parse_numstat_z(b"3\t1\tf.txt\0-\t-\timg.bin\0")
    assert rows == [(3, 1, "f.txt"), (None, None, "img.bin")]


def test_numstat_malformed_record_raises():
    with pytest.raises(ValueError):
        wrd.parse_numstat_z(b"3\tf.txt\0")


# ------------------------------------------------------------------ the ladder

def _m(**kw):
    m = {"status": "clean", "error": "", "tree": OID, "conflicts": [], "paths": ["docs/x.md"],
         "added": 1, "deleted": 0, "binary": 0, "framework": 0, "fw_deleting": 0, "surface": [], "ledger": [],
         "wip": []}
    m.update(kw)
    return m


def test_decide_clean_tip_is_merge():
    assert wrd.decide(_m(), 0, []) == ("MERGE", [])


def test_decide_surface_hit_is_verify_first():
    v, rs = wrd.decide(_m(surface=["mind_api/src/x.py"]), 0, [])
    assert v == "MERGE-VERIFY-FIRST" and [r["code"] for r in rs] == ["surface"]


def test_decide_unclassified_surface_is_verify_first_never_merge():
    v, rs = wrd.decide(_m(surface=None), 0, [], "detector unreadable")
    assert v == "MERGE-VERIFY-FIRST" and rs[0]["code"] == "surface-unmeasured"
    assert "detector unreadable" in rs[0]["text"]


def test_decide_phantom_is_carry():
    v, rs = wrd.decide(_m(paths=[]), 0, [])
    assert v == "CARRY" and [r["code"] for r in rs] == ["phantom"]


def test_decide_retrack_is_carry_and_unmeasured_retrack_is_stop():
    assert wrd.decide(_m(), 2, [])[0] == "CARRY"
    v, rs = wrd.decide(_m(), -1, [])
    assert v == "STOP" and rs[0]["code"] == "retrack-unmeasured"


def test_decide_unmeasured_retrack_does_not_stop_a_tip_that_changes_nothing():
    assert wrd.decide(_m(paths=[]), -1, [])[0] == "CARRY"


def test_decide_dirty_overlap_and_unreadable_status_are_stop():
    v, rs = wrd.decide(_m(), 0, ["f.txt"])
    assert v == "STOP" and rs[0]["code"] == "dirty-overlap" and "f.txt" in rs[0]["text"]
    v, rs = wrd.decide(_m(), 0, None)
    assert v == "STOP" and rs[0]["code"] == "dirty-unmeasured"


@pytest.mark.parametrize("verdict", ["NOT CLEARED", "UNMEASURED"])
def test_decide_ledger_that_is_not_clears_is_stop(verdict):
    led = [{"path": "a.jsonl", "verdict": verdict, "reasons": ["why"]}]
    v, rs = wrd.decide(_m(ledger=led), 0, [])
    assert v == "STOP" and rs[0]["code"] == "ledger" and verdict in rs[0]["text"]


def test_decide_ledger_clears_is_not_a_reason():
    led = [{"path": "a.jsonl", "verdict": "CLEARS", "reasons": []}]
    assert wrd.decide(_m(ledger=led), 0, []) == ("MERGE", [])


def test_decide_unfinished_change_is_stop_and_so_is_one_that_could_not_be_asked_for():
    v, rs = wrd.decide(_m(wip=["0123456789 (core/x.py)"]), 0, [])
    assert v == "STOP" and [r["code"] for r in rs] == ["wip"] and "core/x.py" in rs[0]["text"]
    v, rs = wrd.decide(_m(wip=None), 0, [])
    assert v == "STOP" and [r["code"] for r in rs] == ["wip-unmeasured"]


def test_decide_conflict_and_failed_preview_are_stop():
    v, rs = wrd.decide(_m(status="conflict", conflicts=["f.txt"], paths=[]), 0, [])
    assert v == "STOP" and [r["code"] for r in rs] == ["conflict"] and "f.txt" in rs[0]["text"]
    v, rs = wrd.decide(_m(status="error", error="boom", paths=[]), 0, [])
    assert v == "STOP" and [r["code"] for r in rs] == ["preview-failed"] and "boom" in rs[0]["text"]
    assert "conflict" not in rs[0]["text"].replace("not a conflict", "")


def test_decide_lists_every_reason_and_the_strongest_decides():
    v, rs = wrd.decide(_m(surface=["mind_api/src/x.py"]), 0, ["f.txt"])
    assert v == "STOP" and sorted(r["code"] for r in rs) == ["dirty-overlap", "surface"]


def test_decide_broken_chain_is_stop():
    v, rs = wrd.decide(_m(), 0, [], chain_err="no preview commit")
    assert v == "STOP" and rs[0]["code"] == "chain-broken"


# ------------------------------------------------------- real-repo verdicts

def test_clean_tip_is_merge_and_report_numbers_agree(fx):
    fx.tip("sid-clean", {"docs/x.md": "x\n"})
    plan = fx.plan()
    t = _by_sid(plan)["sid-clean"]
    assert t["verdict"] == "MERGE" and t["reasons"] == []
    m = t["preview"]
    assert (m["status"], m["paths"], m["added"], m["deleted"]) == ("clean", ["docs/x.md"], 1, 0)
    # The independent reading of the existing --json report must agree.
    row = next(r for r in fx.report()["refs"] if r["sid"] == "sid-clean")
    assert (row["merge_paths_real"], row["merge_added_real"], row["merge_deleted_real"]) == (1, 1, 0)
    assert plan["summary"]["MERGE"] == 1 and plan["summary"]["tips"] == 1


def test_conflicting_tip_is_stop_naming_the_path_and_a_clean_tip_beside_it_is_not(fx):
    fx.tip("sid-conf", {"f.txt": "a\nTIP\nc\n"})
    fx.tip("sid-ok", {"docs/ok.md": "ok\n"}, when=DAY2)
    fx.commit_main({"f.txt": "a\nMAIN\nc\n"})
    by = _by_sid(fx.plan())
    assert by["sid-conf"]["verdict"] == "STOP" and _codes(by["sid-conf"]) == ["conflict"]
    assert by["sid-conf"]["preview"]["conflicts"] == ["f.txt"]
    assert by["sid-ok"]["verdict"] == "MERGE"


def test_unresolvable_tip_is_stop_preview_failed_never_a_conflict_or_clean(fx):
    fx.tip("sid-real", {"docs/x.md": "x\n"})
    doc = fx.report()
    doc["refs"].append({"ref": "refs/workers/alpha/sid-ghost", "tip_sha": "0123456789abcdef" * 2 + "01234567",
                        "commits_ahead": 1, "unreadable": 0, "is_self": 0, "superseded_by": "",
                        "carry": "none", "merge_retrack_real": 0})
    plan = wrd.build_plan(str(fx.work), doc, str(AUDIT_PY))
    ghost = _by_sid(plan)["sid-ghost"]
    assert ghost["verdict"] == "STOP" and _codes(ghost) == ["preview-failed"]
    assert ghost["preview"]["status"] == "error" and ghost["preview"]["conflicts"] == []
    assert _by_sid(plan)["sid-real"]["verdict"] == "MERGE"


def test_daemon_surface_tip_is_verify_first_and_a_doc_tip_is_not(fx):
    fx.tip("sid-daemon", {"mind_api/src/new_mod.py": "x = 1\n"})
    fx.tip("sid-doc", {"docs/y.md": "y\n"}, when=DAY2)
    by = _by_sid(fx.plan())
    assert by["sid-daemon"]["verdict"] == "MERGE-VERIFY-FIRST"
    assert by["sid-daemon"]["preview"]["surface"] == ["mind_api/src/new_mod.py"]
    assert by["sid-doc"]["verdict"] == "MERGE" and by["sid-doc"]["preview"]["surface"] == []
    assert by["sid-daemon"]["preview"]["framework"] == 1  # mind_api/src is framework too


def test_record_deleting_ledger_tip_is_stop_not_cleared_and_pure_append_is_not_audited(fx):
    ledger = "".join(json.dumps({"id": "r%d" % i, "v": i}) + "\n" for i in (1, 2, 3))
    fx.commit_main({"agents/alpha/experience.jsonl": ledger}, "ledger base")
    _git(fx.work, "push", "-q", "origin", "main")
    base = _git(fx.work, "rev-parse", "HEAD")
    fx.tip("sid-drop", {"agents/alpha/experience.jsonl": ledger.split("\n", 1)[1]}, base=base)
    fx.commit_main({"agents/alpha/experience.jsonl": ledger + json.dumps({"id": "r4", "v": 4}) + "\n"}, "main appends r4")
    fx.tip("sid-append", {"agents/beta/experience.jsonl": json.dumps({"id": "b1"}) + "\n"}, when=DAY2)
    by = _by_sid(fx.plan())
    drop = by["sid-drop"]
    assert drop["verdict"] == "STOP" and _codes(drop) == ["ledger"]
    assert [(r["path"], r["verdict"]) for r in drop["preview"]["ledger"]] == [("agents/alpha/experience.jsonl", "NOT CLEARED")]
    assert by["sid-append"]["verdict"] == "MERGE" and by["sid-append"]["preview"]["ledger"] == []


def test_ledger_audit_verdicts_through_a_stub_helper(fx, tmp_path):
    ledger = json.dumps({"id": "r1"}) + "\n" + json.dumps({"id": "r2"}) + "\n"
    fx.commit_main({"a.jsonl": ledger}, "ledger")
    fx.tip("sid-l", {"a.jsonl": json.dumps({"id": "r1"}) + "\n"}, base=_git(fx.work, "rev-parse", "HEAD"))
    doc = fx.report()
    cases = {
        "clears": ('import json,sys; print(json.dumps({"verdict":"CLEARS","reasons":[]}))', "MERGE", "CLEARS"),
        "notcleared": ('import json; print(json.dumps({"verdict":"NOT CLEARED","reasons":["died=1"]}))', "STOP", "NOT CLEARED"),
        "garbage": ("print('not json')", "STOP", "UNMEASURED"),
        "crash": ("import sys; sys.exit(7)", "STOP", "UNMEASURED"),
        "alien": ('import json; print(json.dumps({"verdict":"FINE"}))', "STOP", "UNMEASURED"),
    }
    for name, (body, want_verdict, want_audit) in cases.items():
        stub = _stub_audit(tmp_path, name + ".py", body + "\n")
        t = _by_sid(wrd.build_plan(str(fx.work), doc, stub))["sid-l"]
        assert (t["verdict"], t["preview"]["ledger"][0]["verdict"]) == (want_verdict, want_audit), name


def test_ledger_paths_past_the_audit_cap_read_unmeasured(fx, tmp_path):
    names = ["l%d.jsonl" % i for i in range(wrd.AUDIT_CAP + 2)]
    fx.commit_main({n: json.dumps({"id": "r1"}) + "\n" + json.dumps({"id": "r2"}) + "\n" for n in names}, "ledgers")
    fx.tip("sid-many", {n: json.dumps({"id": "r1"}) + "\n" for n in names}, base=_git(fx.work, "rev-parse", "HEAD"))
    stub = _stub_audit(tmp_path, "clears.py", 'import json; print(json.dumps({"verdict":"CLEARS","reasons":[]}))\n')
    t = _by_sid(wrd.build_plan(str(fx.work), fx.report(), stub))["sid-many"]
    led = t["preview"]["ledger"]
    assert len(led) == wrd.AUDIT_CAP + 1 and led[-1]["verdict"] == "UNMEASURED" and "cap" in led[-1]["reasons"][0]
    assert t["verdict"] == "STOP" and _codes(t) == ["ledger"]


def test_chained_preview_finds_a_conflict_that_exists_only_after_the_earlier_tip(fx):
    fx.tip("sid-t1", {"f.txt": "a\nB1\nc\n"}, when=DAY1)
    t2 = fx.tip("sid-t2", {"f.txt": "a\nB2\nc\n"}, when=DAY2)
    # Control: against HEAD alone the second tip is clean, so only the chain can see it.
    specs, _ = wrd.surface_specs()
    alone = wrd.measure_tip(str(fx.work), "HEAD", t2, specs, str(AUDIT_PY))
    assert alone["status"] == "clean"
    plan = fx.plan()
    by = _by_sid(plan)
    assert [t["ref"].rsplit("/", 1)[1] for t in plan["tips"]] == ["sid-t1", "sid-t2"]  # oldest tip first
    assert by["sid-t1"]["verdict"] == "MERGE"
    assert by["sid-t2"]["verdict"] == "STOP" and _codes(by["sid-t2"]) == ["conflict"]
    assert by["sid-t2"]["preview"]["conflicts"] == ["f.txt"]


def test_tips_merge_in_tip_date_order_not_ref_name_order(fx):
    fx.tip("sid-a-newer", {"docs/a.md": "a\n"}, when=DAY2)
    fx.tip("sid-z-older", {"docs/z.md": "z\n"}, when=DAY1)
    assert [t["ref"].rsplit("/", 1)[1] for t in fx.plan()["tips"]] == ["sid-z-older", "sid-a-newer"]


def test_a_stop_tip_is_left_out_of_the_chain(fx):
    fx.tip("sid-conf", {"f.txt": "a\nTIP\nc\n"}, when=DAY1)
    fx.tip("sid-after", {"docs/x.md": "x\n"}, when=DAY2)
    fx.commit_main({"f.txt": "a\nMAIN\nc\n"})
    by = _by_sid(fx.plan())
    assert by["sid-conf"]["verdict"] == "STOP"
    assert by["sid-after"]["verdict"] == "MERGE" and by["sid-after"]["shared"] == []


def test_shared_path_is_reported_for_a_later_tip_that_touches_the_same_file(fx):
    fx.tip("sid-s1", {"f.txt": "A1\nb\nc\n"}, when=DAY1)
    fx.tip("sid-s2", {"f.txt": "a\nb\nC2\n"}, when=DAY2)
    by = _by_sid(fx.plan())
    assert by["sid-s1"]["verdict"] == "MERGE" and by["sid-s2"]["verdict"] == "MERGE"
    assert by["sid-s2"]["shared"] == ["f.txt"] and by["sid-s1"]["shared"] == []


def test_dirty_overlap_is_stop_and_an_unrelated_dirty_file_is_not(fx):
    fx.tip("sid-f", {"f.txt": "a\nB\nc\n"})
    (Path(fx.work) / "other.txt").write_text("dirty but unrelated\n")
    assert _by_sid(fx.plan())["sid-f"]["verdict"] == "MERGE"
    (Path(fx.work) / "f.txt").write_text("dirty and overlapping\n")
    t = _by_sid(fx.plan())["sid-f"]
    assert t["verdict"] == "STOP" and _codes(t) == ["dirty-overlap"] and "f.txt" in t["reasons"][0]["text"]


def test_phantom_tip_whose_content_is_already_at_head_is_carry(fx):
    fx.tip("sid-ph", {"p.txt": "same\n"})
    fx.commit_main({"p.txt": "same\n"}, "landed by another route")
    t = _by_sid(fx.plan())["sid-ph"]
    assert t["verdict"] == "CARRY" and _codes(t) == ["phantom"] and t["preview"]["paths"] == []


def test_retrack_comes_from_the_report_field_and_is_carry(fx):
    fx.commit_main({".gitignore": "spool/\n"}, "ignore spool")
    _git(fx.work, "push", "-q", "origin", "main")
    fx.tip("sid-rt", {"spool/x.txt": "x\n"}, base=_git(fx.work, "rev-parse", "HEAD"), force_add=True)
    fx.tip("sid-ok", {"docs/ok.md": "ok\n"}, when=DAY2)
    rows = {r["sid"]: r for r in fx.report()["refs"]}
    assert rows["sid-rt"]["merge_retrack_real"] == 1 and rows["sid-ok"]["merge_retrack_real"] == 0
    by = _by_sid(fx.plan())
    assert by["sid-rt"]["verdict"] == "CARRY" and _codes(by["sid-rt"]) == ["retrack"]
    assert by["sid-ok"]["verdict"] == "MERGE"


def test_stale_base_is_flagged_and_a_tip_already_on_origin_main_is_marked(fx):
    base = _git(fx.work, "rev-parse", "HEAD")
    tip = fx.tip("sid-up", {"u.txt": "u\n"})
    _git(fx.work, "merge", "-q", "--no-ff", "-m", "land sid-up", tip)
    _git(fx.work, "push", "-q", "origin", "main")
    _git(fx.work, "reset", "-q", "--hard", base)
    plan = fx.plan()
    assert plan["base"]["fresh"] is False and plan["base"]["behind"] == 2
    t = _by_sid(plan)["sid-up"]
    assert t["landed_upstream"] is True
    assert [c["ref"].rsplit("/", 1)[1] for c in plan["retire_candidates"]] == ["sid-up"]
    r = fx.consume("--drain")
    assert "STALE BASE" in r.stdout and "behind=2" in r.stdout and "already on origin/main" in r.stdout


def test_fresh_base_has_no_stale_warning_and_a_pin(fx):
    fx.tip("sid-x", {"docs/x.md": "x\n"})
    plan = fx.plan()
    assert plan["base"]["fresh"] is True and plan["pin"]["refs"] == 1 and len(plan["pin"]["digest"]) == 12
    assert "STALE BASE" not in fx.consume("--drain").stdout


def test_pin_changes_when_a_worker_ref_moves(fx):
    fx.tip("sid-p", {"docs/p.md": "p\n"})
    before = fx.plan()["pin"]["digest"]
    fx.tip("sid-q", {"docs/q.md": "q\n"}, when=DAY2)
    assert fx.plan()["pin"]["digest"] != before


def test_merged_refs_are_retire_candidates_and_the_own_body_never_is(fx):
    old = fx.tip("sid-old", {"docs/o.md": "o\n"})
    _git(fx.work, "merge", "-q", "--ff-only", old)
    _git(fx.work, "push", "-q", "origin", "main")
    own = fx.tip("sid-own", {"docs/w.md": "w\n"}, base="main")
    _git(fx.work, "merge", "-q", "--ff-only", own)
    _git(fx.work, "push", "-q", "origin", "main")
    fx.fetch_workers()
    r = _run([BASH, CONSUME.as_posix(), "--repo", str(fx.work), "--drain", "--json", "--no-fetch"],
             env={"MIND_SID": "sid-own"})
    plan = json.loads(r.stdout)
    assert plan["tips"] == []
    assert [c["ref"].rsplit("/", 1)[1] for c in plan["retire_candidates"]] == ["sid-old"]


def _land(fx, sid, when):
    """A worker tip merged into main and pushed, so it is reachable from origin/main."""
    sha = fx.tip(sid, {"docs/%s.md" % sid: sid + "\n"}, when=when)
    _git(fx.work, "merge", "-q", "--ff-only", sha)
    _git(fx.work, "push", "-q", "origin", "main")


def _gates(plan):
    return {c["ref"].rsplit("/", 1)[1]: c["gate"] for c in plan["retire_candidates"]}


def test_retire_candidates_carry_the_retire_gate_verdict_one_variable_at_a_time(fx, tmp_path, monkeypatch):
    """Measured on the live fleet while this was written: every reachable ref belonged to a Body
    whose heartbeat was fresh. A plan that lists them as candidates without saying so sends the
    reducer to --retire, which then refuses each one."""
    _land(fx, "sid-dead", DAY1)                 # old tip, carrier stale   -> the only RETIRE
    _land(fx, "sid-live", DAY1)                 # old tip, carrier fresh   -> CARRY, differs in ONE variable
    _land(fx, "sid-fresh", time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))   # carrier stale, tip young
    monkeypatch.setenv("WORKER_REF_CARRIER_READER", _carrier_by_sid(
        tmp_path, {"sid-dead": "stale", "sid-live": "fresh-correct", "sid-fresh": "stale"}))
    g = _gates(fx.plan())
    assert (g["sid-dead"]["verdict"], g["sid-dead"]["code"]) == ("RETIRE", "retire"), g
    assert (g["sid-live"]["verdict"], g["sid-live"]["code"]) == ("CARRY", "carrier-alive"), g
    assert (g["sid-fresh"]["verdict"], g["sid-fresh"]["code"]) == ("CARRY", "tip-recent"), g
    assert "origin" not in g["sid-dead"]["line"], "the plan reads the gate WITHOUT the origin reads"


def test_the_rendered_plan_shows_each_gate_line_and_counts_the_ready_ones(fx, tmp_path, monkeypatch):
    # Two dead and ONE live, deliberately unequal: with one of each, a count of RETIRE and a count
    # of CARRY are the same number and an inverted predicate passes (mutation-proof survivor).
    _land(fx, "sid-dead", DAY1)
    _land(fx, "sid-dead2", DAY1)
    _land(fx, "sid-live", DAY1)
    monkeypatch.setenv("WORKER_REF_CARRIER_READER", _carrier_by_sid(
        tmp_path, {"sid-dead": "stale", "sid-dead2": "stale", "sid-live": "fresh-correct"}))
    out = fx.consume("--drain").stdout
    assert re.search(r"refs/workers/alpha/sid-dead tip=\w{12} age=\d+min gate: RETIRE: ", out), out
    assert re.search(r"refs/workers/alpha/sid-live tip=\w{12} age=\d+min gate: CARRY carrier-alive: ", out), out
    assert "retire-candidates=3 (gate RETIRE=2)" in out.splitlines()[-1], out


def test_a_gate_that_cannot_run_reads_carry_in_the_plan_never_retire(fx, monkeypatch):
    import worker_ref_retire_gate as rg

    def boom(*a, **k):
        raise SystemExit(3)

    monkeypatch.setattr(rg, "gate", boom)
    out = wrd._default_retire_gate(str(fx.work), "refs/workers/alpha/sid-x", 0)
    assert out["verdict"] == "CARRY" and out["code"] == "gate-error" and out["line"].startswith("CARRY gate-error")


def test_the_injected_gate_is_what_the_plan_asks(fx):
    _land(fx, "sid-a", DAY1)
    asked = []

    def stub(repo, ref, now):
        asked.append(ref)
        return {"verdict": "RETIRE", "code": "retire", "line": "RETIRE: stub"}

    plan = wrd.build_plan(str(fx.work), fx.report(), str(AUDIT_PY), retire_gate=stub)
    assert asked == ["refs/workers/alpha/sid-a"] and plan["retire_candidates"][0]["gate"]["line"] == "RETIRE: stub"


def test_a_failed_preview_commit_breaks_the_chain_and_stops_the_later_tips(fx, monkeypatch):
    fx.tip("sid-1", {"docs/1.md": "1\n"}, when=DAY1)
    fx.tip("sid-2", {"docs/2.md": "2\n"}, when=DAY2)
    doc = fx.report()
    monkeypatch.setattr(wrd, "preview_commit", lambda repo, tree, base, tip: (None, "boom"))
    by = _by_sid(wrd.build_plan(str(fx.work), doc, str(AUDIT_PY)))
    assert by["sid-1"]["verdict"] == "MERGE"
    assert by["sid-2"]["verdict"] == "STOP" and _codes(by["sid-2"]) == ["chain-broken"]
    assert "boom" in by["sid-2"]["reasons"][0]["text"]


def test_head_moving_while_planning_is_flagged(fx, monkeypatch):
    fx.tip("sid-x", {"docs/x.md": "x\n"})
    doc = fx.report()
    real, seen = wrd.rev_commit, {"HEAD": 0}

    def moving(repo, name):
        if name == "HEAD":
            seen["HEAD"] += 1
            if seen["HEAD"] > 1:
                return "b" * 40
        return real(repo, name)
    monkeypatch.setattr(wrd, "rev_commit", moving)
    plan = wrd.build_plan(str(fx.work), doc, str(AUDIT_PY))
    assert plan["head_moved"] is True and plan["head_end"] == "b" * 40
    assert "WARN HEAD moved from" in "\n".join(wrd.render(plan))


# ------------------------------------------------------- partition and render

def test_partition_separates_tips_held_unreadable_and_others(fx):
    tip = fx.tip("sid-t", {"docs/t.md": "t\n"})
    row = {"commits_ahead": 1, "unreadable": 0, "is_self": 0, "superseded_by": "", "carry": "none"}
    doc = {"refs": [
        dict(row, ref="refs/workers/alpha/sid-t", tip_sha=tip),
        dict(row, ref="refs/workers/alpha/sid-held", tip_sha=OID, carry="held", carry_owner_goal="g-1-1"),
        dict(row, ref="refs/workers/alpha/sid-bad", tip_sha=OID, unreadable=1),
        dict(row, ref="not-a-worker-ref", tip_sha=OID),
        dict(row, ref="refs/workers/alpha/sid-nosha", tip_sha=""),
        dict(row, ref="refs/workers/alpha/sid-self", tip_sha=OID, is_self=1),
        dict(row, ref="refs/workers/alpha/sid-anc", tip_sha=OID, superseded_by="refs/workers/alpha/sid-t"),
        dict(row, ref="refs/workers/alpha/sid-zero", tip_sha=OID, commits_ahead=0),
    ]}
    tips, held, unreadable, others = wrd.partition(str(fx.work), doc)
    assert [t["ref"] for t in tips] == ["refs/workers/alpha/sid-t"]
    assert [(h["ref"], h["owner_goal"]) for h in held] == [("refs/workers/alpha/sid-held", "g-1-1")]
    assert sorted(u["ref"] for u in unreadable) == sorted(
        ["refs/workers/alpha/sid-bad", "not-a-worker-ref", "refs/workers/alpha/sid-nosha"])
    assert sorted(o["ref"] for o in others) == sorted(
        ["refs/workers/alpha/sid-self", "refs/workers/alpha/sid-anc", "refs/workers/alpha/sid-zero"])


def test_held_and_unreadable_rows_are_listed_and_never_previewed(fx):
    doc = {"refs": [
        {"ref": "refs/workers/alpha/sid-held", "tip_sha": OID, "commits_ahead": 2, "carry": "held",
         "carry_owner_goal": "g-9-9", "is_self": 0, "superseded_by": "", "unreadable": 0},
        {"ref": "refs/workers/alpha/sid-bad", "tip_sha": OID, "commits_ahead": 0, "unreadable": 1,
         "is_self": 0, "superseded_by": ""}]}
    plan = wrd.build_plan(str(fx.work), doc, str(AUDIT_PY))
    assert plan["tips"] == [] and len(plan["held"]) == 1 and len(plan["unreadable"]) == 1
    text = "\n".join(wrd.render(plan))
    assert "held on their exact tip" in text and "g-9-9" in text and "UNREADABLE (not planned)" in text
    assert "no outstanding TIP to plan" in text and "held=1 unreadable=1" in text


def test_render_names_the_verdict_the_reason_and_ends_on_the_summary_line(fx):
    fx.tip("sid-conf", {"f.txt": "a\nTIP\nc\n"})
    fx.commit_main({"f.txt": "a\nMAIN\nc\n"})
    r = fx.consume("--drain")
    assert r.returncode == 0, r.stderr
    lines = r.stdout.rstrip("\n").split("\n")
    assert any(l.strip().startswith("1. STOP") for l in lines)
    assert any("conflict: merge conflicts in 1 path(s): f.txt" in l for l in lines)
    assert re.match(r"drain plan: 1 tip\(s\): MERGE=0 MERGE-VERIFY-FIRST=0 CARRY=0 STOP=1 \| held=0 unreadable=0 \|",
                    lines[-1])


# ------------------------------------------------------------- the CLI itself

def test_plan_is_read_only(fx):
    fx.tip("sid-conf", {"f.txt": "a\nTIP\nc\n"}, when=DAY1)
    fx.tip("sid-t2", {"f.txt": "a\nT2\nc\n"}, when=DAY2)
    fx.tip("sid-ok", {"docs/ok.md": "ok\n"}, when="2026-01-03T00:00:00Z")
    fx.commit_main({"f.txt": "a\nMAIN\nc\n"})
    (Path(fx.work) / "other.txt").write_text("dirty\n")
    (Path(fx.work) / "untracked.txt").write_text("u\n")
    fx.fetch_workers()

    def snap():
        return {
            "head": _git(fx.work, "rev-parse", "HEAD"),
            "refs": _git(fx.work, "for-each-ref", "--format=%(refname) %(objectname)"),
            "status": _run(["git", "-C", str(fx.work), "status", "--porcelain=v1", "-z", "-uall"]).stdout,
            "index": _git(fx.work, "ls-files", "-s"),
            "files": {p.name: p.read_text() for p in Path(fx.work).iterdir() if p.is_file()},
            "merge_head": (Path(fx.work) / ".git" / "MERGE_HEAD").exists(),
        }
    before = snap()
    for args in (["--drain", "--no-fetch"], ["--drain", "--json", "--no-fetch"]):
        r = fx.consume(*args)
        assert r.returncode == 0, r.stderr
    assert snap() == before
    assert before["merge_head"] is False


def test_json_plan_parses_and_carries_the_summary_and_pin(fx):
    fx.tip("sid-x", {"docs/x.md": "x\n"})
    plan = fx.plan()
    assert set(plan) >= {"head", "base", "pin", "tips", "held", "unreadable", "retire_candidates", "summary"}
    assert plan["summary"] == {"MERGE": 1, "MERGE-VERIFY-FIRST": 0, "CARRY": 0, "STOP": 0, "tips": 1,
                               "held": 0, "unreadable": 0, "retire_candidates": 0}
    assert plan["head_moved"] is False


def test_empty_fleet_prints_a_plan_that_says_no_tip_not_drained(fx):
    r = fx.consume("--drain")
    assert r.returncode == 0, r.stderr
    assert "no outstanding TIP to plan" in r.stdout and "drain plan: 0 tip(s)" in r.stdout
    assert "drained" not in r.stdout.lower()


def test_helper_refuses_a_report_that_does_not_parse(fx):
    for bad in ("", "not json", "[]", '{"refs": 3}'):
        r = _run([sys.executable, str(DRAIN_PY), "plan", "--repo", str(fx.work), "--refs-json", "-",
                  "--audit-py", str(AUDIT_PY)], stdin=bad)
        assert r.returncode == 2 and "REFUSED" in r.stderr and "nothing was planned" in r.stderr, bad


def test_drain_outside_a_git_repo_is_refused(tmp_path):
    r = _run([BASH, CONSUME.as_posix(), "--repo", str(tmp_path), "--drain"])
    assert r.returncode == 1 and "not a git repo" in r.stdout + r.stderr


def test_help_mentions_the_drain_mode():
    r = _run([BASH, CONSUME.as_posix(), "--help"])
    assert r.returncode == 0 and "--drain" in r.stdout


# ------------------------------------------------- structural pins (no drift)

def test_helper_only_runs_read_only_git_subcommands():
    src = DRAIN_PY.read_text()
    used = set(re.findall(r'git\(\s*repo,\s*"([a-z-]+)"', src))
    allowed = {"rev-parse", "rev-list", "merge-tree", "diff", "status", "for-each-ref", "merge-base", "log",
               "commit-tree"}
    assert used == allowed, used ^ allowed
    # Every git call goes through git(), so the set above is the whole set.
    assert src.count('["git"') == 1 and src.count("subprocess.run(") == 1
    assert "shell=True" not in src and "os.system" not in src


def test_drain_branch_runs_only_the_no_fetch_json_report():
    src = CONSUME.read_text()
    m = re.search(r'^if \[ "\$DO_DRAIN" = 1 \]; then\n(.*?)^fi$', src, re.S | re.M)
    assert m, "drain branch not found"
    body = m.group(1)
    assert "--no-fetch --json" in body and "DRAIN_PY" in body
    for forbidden in ("--check", "--merge", "--retire", "--carry", "git -C", "push"):
        assert forbidden not in body, forbidden


def test_framework_predicate_matches_the_shell_instrument():
    # The shell holds the predicate ONCE, as FW_PATH_RE (); its three readers are
    # grep -E "$FW_PATH_RE" sites, so the definition is the literal to compare.
    shell = set(re.findall(r"^FW_PATH_RE='(\^\(core/[^']+)'", CONSUME.read_text(), re.M))
    assert shell == {wrd.FRAMEWORK_RE.pattern}, (shell, wrd.FRAMEWORK_RE.pattern)


# ======================= the tree to verify and the landing check (, unit g)
#
# The plan names the tree the real merges will produce, so it can be verified before the
# merge commit deploys it; `--drain --landed` is the tail of the hand protocol, run after the
# merges: HEAD holds every tip the plan cleared, no tip it refused, and every path outside
# agents/ equals the tested tree. Each verdict below is asserted against the COMMITS the
# merges made, not against file content a copy would have produced anyway (guard-5011).

def _four_tips(fx):
    """Cleared: sid-a then sid-b (clean). Refused: sid-conf (STOP, conflicts with main) and
    sid-ph (CARRY, its content already reached main by another route)."""
    ta = fx.tip("sid-a", {"docs/a.md": "a\n"}, when=DAY1)
    tb = fx.tip("sid-b", {"docs/b.md": "b\n"}, when=DAY2)
    fx.tip("sid-conf", {"f.txt": "a\nTIP\nc\n"}, when="2026-01-03T00:00:00Z")
    fx.tip("sid-ph", {"p.txt": "same\n"}, when="2026-01-04T00:00:00Z")
    fx.commit_main({"f.txt": "a\nMAIN\nc\n", "p.txt": "same\n"}, "main moves f.txt and lands p.txt")
    return ta, tb


def _save(fx, tmp_path, *extra, name="plan.json"):
    """The plan through the shell with --save -> (path, the saved document)."""
    path = tmp_path / name
    r = fx.consume("--drain", "--save", str(path), *extra)
    assert r.returncode == 0, r.stderr
    return path, json.loads(path.read_text())


def _landing(fx, path, *extra):
    return fx.consume("--drain", "--landed", "--plan", str(path), "--json", *extra)


def _merge(fx, *sids):
    for sid in sids:
        r = fx.consume("--merge", "refs/workers/alpha/" + sid)
        assert r.returncode == 0, r.stderr + r.stdout


def _sid(ref):
    return ref.rsplit("/", 1)[1]


def test_plan_names_the_cleared_and_refused_tips_and_the_tree_to_verify(fx):
    ta, tb = _four_tips(fx)
    plan = fx.plan()
    pl = plan["planned"]
    assert pl["pre"] == _git(fx.work, "rev-parse", "HEAD")
    assert [(_sid(m["ref"]), m["tip"], m["verdict"]) for m in pl["merge"]] == [
        ("sid-a", ta, "MERGE"), ("sid-b", tb, "MERGE")]
    assert sorted((_sid(r["ref"]), r["verdict"]) for r in pl["refused"]) == [("sid-conf", "STOP"), ("sid-ph", "CARRY")]
    by = _by_sid(plan)
    # The tree to verify is the LAST cleared tip's chained preview: sid-b's already contains sid-a.
    assert pl["tree"] == by["sid-b"]["preview"]["tree"] and pl["tree"] != by["sid-a"]["preview"]["tree"]
    assert pl["verify_first"] is False


def test_the_planned_tree_is_the_tree_the_real_merges_produce(fx):
    fx.tip("sid-a", {"docs/a.md": "a\n"}, when=DAY1)
    fx.tip("sid-b", {"docs/b.md": "b\n"}, when=DAY2)
    planned = fx.plan()["planned"]["tree"]
    _merge(fx, "sid-a", "sid-b")
    assert _git(fx.work, "rev-parse", "HEAD^{tree}") == planned
    # control: the first merge alone is NOT the planned tree, so the equality above pins the chain
    assert _git(fx.work, "rev-parse", "HEAD~1^{tree}") != planned


def test_nothing_cleared_means_no_planned_tree_and_no_planned_line(fx):
    fx.tip("sid-conf", {"f.txt": "a\nTIP\nc\n"})
    fx.commit_main({"f.txt": "a\nMAIN\nc\n"})
    pl = fx.plan()["planned"]
    assert pl["merge"] == [] and pl["tree"] is None and pl["verify_first"] is False
    assert [r["verdict"] for r in pl["refused"]] == ["STOP"]
    assert "planned merge:" not in fx.consume("--drain").stdout


def test_a_daemon_surface_tip_marks_the_plan_verify_first_and_the_text_names_the_tree(fx):
    fx.tip("sid-daemon", {"mind_api/src/new_mod.py": "x = 1\n"})
    r = fx.consume("--drain")
    assert r.returncode == 0, r.stderr
    pl = fx.plan()["planned"]
    assert pl["verify_first"] is True
    line = next(l for l in r.stdout.split("\n") if l.startswith("planned merge:"))
    assert pl["tree"] in line and "verify THIS tree" in line
    assert r.stdout.rstrip("\n").split("\n")[-1].startswith("drain plan: 1 tip(s)")  # the summary stays last


# ---- the tested-tree check: does a re-plan after a late arrival ride on the verification?

def test_tested_tree_check_admits_a_late_tip_that_changes_nothing_outside_agents_and_refuses_one_that_does(fx):
    fx.tip("sid-a", {"docs/a.md": "a\n"}, when=DAY1)
    first = fx.plan()
    assert "admission" not in first                      # the flag omitted: the check does not run
    tested = first["planned"]["tree"]
    fx.tip("sid-late", {"agents/alpha/changelog.jsonl": json.dumps({"id": "c1"}) + "\n"}, when=DAY2)
    plan = fx.plan("--tested-tree", tested)
    adm = plan["admission"]
    assert adm["status"] == "equal" and adm["paths"] == [] and adm["tested"] == tested
    assert plan["planned"]["tree"] != tested             # the late tip really changed the planned tree
    assert "SAME content outside agents/" in fx.consume("--drain", "--tested-tree", tested).stdout
    # the other branch, same tested tree: a late tip that changes code must read as differing
    fx.tip("sid-code", {"core/x.py": "x = 1\n"}, when="2026-01-03T00:00:00Z")
    adm2 = fx.plan("--tested-tree", tested)["admission"]
    assert adm2["status"] == "differs" and adm2["paths"] == ["core/x.py"]
    assert "DIFFERS from the tested tree" in fx.consume("--drain", "--tested-tree", tested).stdout


def test_tested_tree_check_unresolvable_is_unmeasured_and_nothing_planned_is_na(fx):
    tree = _git(fx.work, "rev-parse", "HEAD^{tree}")
    adm = fx.plan("--tested-tree", tree)["admission"]
    assert adm["status"] == "n/a" and adm["tested"] == tree
    fx.tip("sid-a", {"docs/a.md": "a\n"})
    adm = fx.plan("--tested-tree", "no-such-tree")["admission"]
    assert adm["status"] == "error" and adm["tested"] is None and "does not resolve" in adm["error"]
    out = fx.consume("--drain", "--tested-tree", "no-such-tree").stdout
    assert "tested-tree check: UNMEASURED" in out and "SAME content" not in out


def test_an_option_shaped_name_is_never_handed_to_rev_parse(fx, monkeypatch):
    calls, real = [], wrd.git
    monkeypatch.setattr(wrd, "git", lambda *a, **k: (calls.append(a), real(*a, **k))[1])
    assert wrd.resolve_tree(str(fx.work), "--output=/tmp/should-not-exist") is None
    assert calls == []                                    # refused before any git call, not merely failed by git
    assert wrd.resolve_tree(str(fx.work), "HEAD") == _git(fx.work, "rev-parse", "HEAD^{tree}")
    assert len(calls) == 1


# ---- the landing check

def test_landed_as_planned_after_the_real_merges(fx, tmp_path):
    ta, tb = _four_tips(fx)
    path, saved = _save(fx, tmp_path)
    _merge(fx, "sid-a", "sid-b")
    r = _landing(fx, path)
    res = json.loads(r.stdout)
    assert r.returncode == 0 and res["verdict"] == "LANDED AS PLANNED" and res["reasons"] == []
    assert (res["merge_landed"], res["merge_total"], res["refused_total"], res["refused_merged"]) == (2, 2, 2, [])
    assert res["code"]["status"] == "equal" and res["code"]["non_agents"] == []
    assert res["tested"] == saved["planned"]["tree"] and res["head"] == _git(fx.work, "rev-parse", "HEAD")
    # the product is a pair of merge commits whose second parents are the cleared tips (guard-5011)
    assert _git(fx.work, "rev-parse", "HEAD^2") == tb and _git(fx.work, "rev-parse", "HEAD~1^2") == ta
    text = fx.consume("--drain", "--landed", "--plan", str(path))
    last = text.stdout.rstrip("\n").split("\n")[-1]
    assert text.returncode == 0 and last.startswith(
        "drain landed: LANDED AS PLANNED | planned tips merged 2/2 | refused tips merged 0/2 | "
        "paths outside agents/ differing from the tested tree: 0 | subtrees core=EQUAL .claude=EQUAL mind_api=EQUAL "
        "CLAUDE.md=EQUAL conftest.py=EQUAL pytest.ini=EQUAL | agents paths differing: 0 | HEAD ")


def test_a_cleared_tip_that_was_not_merged_is_not_as_planned_and_its_path_differs(fx, tmp_path):
    ta, tb = _four_tips(fx)
    path, _ = _save(fx, tmp_path)
    _merge(fx, "sid-a")                                   # sid-b is skipped
    r = _landing(fx, path)
    res = json.loads(r.stdout)
    assert r.returncode == 1 and res["verdict"] == "NOT AS PLANNED"
    assert [x["code"] for x in res["reasons"]] == ["tip-not-landed", "code-differs"]
    assert (res["merge_landed"], res["merge_total"]) == (1, 2)
    assert res["code"]["non_agents"] == ["docs/b.md"]
    assert tb[:12] in res["reasons"][0]["text"]
    # the subtree evidence line shows which subtree differs: docs/ is no code subtree, so none does
    assert "DIFFER" not in fx.consume("--drain", "--landed", "--plan", str(path)).stdout.split("\n")[-2]


def test_a_refused_tip_that_was_merged_is_flagged_but_one_origin_main_holds_is_not(fx, tmp_path):
    _four_tips(fx)
    path, _ = _save(fx, tmp_path)
    _merge(fx, "sid-a", "sid-b", "sid-ph")                # sid-ph is a CARRY phantom: no content changes
    res = json.loads(_landing(fx, path).stdout)
    assert res["verdict"] == "NOT AS PLANNED" and res["refused_merged"] == ["refs/workers/alpha/sid-ph"]
    assert [x["code"] for x in res["reasons"]] == ["refused-tip-merged"]
    assert res["code"]["status"] == "equal"               # the code comparison alone calls this clean
    # control: the same tip once origin/main also holds it (it arrived by a pull) is not the reducer's act
    _git(fx.work, "push", "-q", "origin", "main")
    res2 = json.loads(_landing(fx, path).stdout)
    assert res2["verdict"] == "LANDED AS PLANNED" and res2["refused_merged"] == []


def test_agents_churn_and_a_held_ledger_differ_legitimately_but_a_code_fix_forward_does_not(fx, tmp_path):
    fx.tip("sid-a", {"docs/a.md": "a\n"}, when=DAY1)
    path, _ = _save(fx, tmp_path)
    _merge(fx, "sid-a")
    fx.commit_main({"agents/alpha/changelog.jsonl": json.dumps({"id": "c1"}) + "\n"}, "own churn")
    fx.commit_main({"agents/alpha/aspirations.jsonl": json.dumps({"id": "asp-1"}) + "\n"}, "a ledger held at HEAD")
    res = json.loads(_landing(fx, path).stdout)
    assert res["verdict"] == "LANDED AS PLANNED"
    assert res["code"]["agents"] == ["agents/alpha/aspirations.jsonl", "agents/alpha/changelog.jsonl"]
    assert "agents paths differing: 2" in fx.consume("--drain", "--landed", "--plan", str(path)).stdout
    # the one variable: a fix-forward on a code path after the merge
    fx.commit_main({"core/fix.py": "y = 2\n"}, "fix-forward, never part of the tested tree")
    r = _landing(fx, path)
    res = json.loads(r.stdout)
    assert r.returncode == 1 and [x["code"] for x in res["reasons"]] == ["code-differs"]
    assert res["code"]["non_agents"] == ["core/fix.py"]
    assert "core=DIFFER" in fx.consume("--drain", "--landed", "--plan", str(path)).stdout


def test_a_head_that_left_the_planned_line_is_not_as_planned(fx, tmp_path):
    fx.commit_main({"x.txt": "x\n"}, "a commit the plan's HEAD is")
    fx.tip("sid-a", {"docs/a.md": "a\n"})
    path, _ = _save(fx, tmp_path)
    _git(fx.work, "reset", "-q", "--hard", "HEAD~1")      # HEAD no longer contains the plan's HEAD
    res = json.loads(_landing(fx, path).stdout)
    assert res["verdict"] == "NOT AS PLANNED" and "pre-not-ancestor" in [x["code"] for x in res["reasons"]]


def test_an_unusable_plan_is_unmeasured_never_landed(fx, tmp_path):
    fx.tip("sid-a", {"docs/a.md": "a\n"})
    path, saved = _save(fx, tmp_path)
    _merge(fx, "sid-a")
    assert json.loads(_landing(fx, path).stdout)["verdict"] == "LANDED AS PLANNED"   # the control: the plan itself is fine
    pl = saved["planned"]
    cases = {
        "no-block": {k: v for k, v in saved.items() if k != "planned"},
        "bad-pre": dict(saved, planned=dict(pl, pre="nothex")),
        "bad-row": dict(saved, planned=dict(pl, merge=[{"ref": "refs/heads/main", "tip": "a" * 40}])),
        "not-a-list": dict(saved, planned=dict(pl, refused="none")),
        "no-tree": dict(saved, planned=dict(pl, tree=None)),   # tips cleared, nothing to compare them with
        "head-moved": dict(saved, head_moved=True),
        "an-array": [1, 2],
    }
    for name, doc in cases.items():
        p = tmp_path / ("bad-%s.json" % name)
        p.write_text(json.dumps(doc))
        r = _landing(fx, p)
        assert r.returncode == 2 and json.loads(r.stdout)["verdict"] == "UNMEASURED", name
    garbage = tmp_path / "garbage.json"
    garbage.write_text("not json")
    for p in (garbage, tmp_path / "missing.json"):
        r = _landing(fx, p)
        assert r.returncode == 2 and "REFUSED" in r.stderr and r.stdout.strip() == "", p.name


def test_a_tip_the_repo_cannot_read_is_unmeasured_not_landed_and_not_unlanded(fx, tmp_path):
    fx.tip("sid-a", {"docs/a.md": "a\n"})
    path, saved = _save(fx, tmp_path)
    _merge(fx, "sid-a")
    ghost = dict(ref="refs/workers/alpha/ghost", tip="a" * 40, verdict="MERGE")
    doc = dict(saved, planned=dict(saved["planned"], merge=saved["planned"]["merge"] + [ghost]))
    (tmp_path / "ghost.json").write_text(json.dumps(doc))
    r = _landing(fx, tmp_path / "ghost.json")
    res = json.loads(r.stdout)
    assert r.returncode == 2 and res["verdict"] == "UNMEASURED"
    assert [x["code"] for x in res["reasons"]] == ["tip-unreadable"] and (res["merge_landed"], res["merge_total"]) == (1, 2)


def test_tested_tree_override_beats_the_plans_tree_and_an_unresolvable_one_is_unmeasured(fx, tmp_path):
    fx.tip("sid-a", {"docs/a.md": "a\n"})
    path, saved = _save(fx, tmp_path)
    _merge(fx, "sid-a")
    assert json.loads(_landing(fx, path).stdout)["verdict"] == "LANDED AS PLANNED"
    pre_tree = _git(fx.work, "rev-parse", saved["planned"]["pre"] + "^{tree}")
    r = _landing(fx, path, "--tested-tree", pre_tree)        # an input on which the default and the override MUST disagree
    res = json.loads(r.stdout)
    assert r.returncode == 1 and res["tested"] == pre_tree and res["code"]["non_agents"] == ["docs/a.md"]
    assert _landing(fx, path, "--tested-tree", saved["planned"]["tree"]).returncode == 0
    r = _landing(fx, path, "--tested-tree", "no-such-tree")
    assert r.returncode == 2 and [x["code"] for x in json.loads(r.stdout)["reasons"]] == ["tested-unresolved"]


def test_nothing_cleared_lands_vacuously_and_says_it_compared_nothing(fx, tmp_path):
    fx.tip("sid-conf", {"f.txt": "a\nTIP\nc\n"})
    fx.commit_main({"f.txt": "a\nMAIN\nc\n"})
    path, saved = _save(fx, tmp_path)
    assert saved["planned"]["merge"] == [] and saved["planned"]["tree"] is None
    r = fx.consume("--drain", "--landed", "--plan", str(path))
    last = r.stdout.rstrip("\n").split("\n")[-1]
    assert r.returncode == 0 and "planned tips merged 0/0" in last and "differing from the tested tree: not compared" in last


def test_a_failed_diff_is_an_error_never_equal(fx):
    cc = wrd.code_check(str(fx.work), "0" * 40, "HEAD")
    assert cc["status"] == "error" and cc["error"] and cc["non_agents"] == []
    doc = {"planned": {"pre": _git(fx.work, "rev-parse", "HEAD"), "merge": [], "refused": [], "tree": "0" * 40,
                       "verify_first": False}}
    res = wrd.landed(str(fx.work), doc)
    assert res["verdict"] == "UNMEASURED" and [x["code"] for x in res["reasons"]] == ["tested-unresolved"]


def test_landed_outside_a_repository_is_unmeasured(tmp_path):
    doc = {"planned": {"pre": "a" * 40, "merge": [], "refused": [], "tree": None, "verify_first": False}}
    res = wrd.landed(str(tmp_path), doc)
    assert res["verdict"] == "UNMEASURED" and [x["code"] for x in res["reasons"]] == ["head-unresolved"]


def test_landing_check_is_read_only_and_never_reaches_the_network(fx, tmp_path):
    _four_tips(fx)
    path, _ = _save(fx, tmp_path)
    _merge(fx, "sid-a", "sid-b")

    def snap():
        return {
            "head": _git(fx.work, "rev-parse", "HEAD"),
            "refs": _git(fx.work, "for-each-ref", "--format=%(refname) %(objectname)"),
            "status": _run(["git", "-C", str(fx.work), "status", "--porcelain=v1", "-z", "-uall"]).stdout,
            "index": _git(fx.work, "ls-files", "-s"),
            "merge_head": (Path(fx.work) / ".git" / "MERGE_HEAD").exists(),
        }
    before = snap()
    fx.origin.rename(fx.origin.with_name("origin-moved.git"))   # a fetch or a push would now fail
    for extra in ([], ["--json"]):
        r = fx.consume("--drain", "--landed", "--plan", str(path), *extra)
        assert r.returncode == 0, r.stderr
    assert snap() == before and before["merge_head"] is False


# ---- --save and the shell flags

def test_save_writes_the_plan_that_was_printed_and_the_text_names_the_file(fx, tmp_path):
    fx.tip("sid-a", {"docs/a.md": "a\n"})
    path = tmp_path / "sub" / "plan.json"
    path.parent.mkdir()
    r = fx.consume("--drain", "--json", "--save", str(path))
    assert r.returncode == 0, r.stderr
    printed, saved = json.loads(r.stdout), json.loads(path.read_text())
    assert printed.pop("saved_to") == str(path) and "saved_to" not in saved and printed == saved
    assert [p.name for p in path.parent.iterdir()] == ["plan.json"]               # no temp file left behind
    text = fx.consume("--drain", "--save", str(path))
    lines = text.stdout.rstrip("\n").split("\n")
    assert "plan saved: %s" % path in text.stdout and lines[-1].startswith("drain plan: 1 tip(s)")


def test_a_plan_that_cannot_be_saved_still_prints_and_exits_2(fx, tmp_path):
    fx.tip("sid-a", {"docs/a.md": "a\n"})
    r = fx.consume("--drain", "--save", str(tmp_path / "no-such-dir" / "p.json"))
    assert r.returncode == 2 and "NOT SAVED" in r.stderr
    assert "drain plan: 1 tip(s)" in r.stdout and "plan saved:" not in r.stdout


def test_landed_without_a_plan_file_is_refused(fx):
    r = fx.consume("--landed")
    assert r.returncode == 4 and "needs --plan" in r.stdout + r.stderr   # 1 is NOT AS PLANNED in this mode


def test_help_mentions_the_landing_check_and_the_save_flag():
    r = _run([BASH, CONSUME.as_posix(), "--help"])
    assert r.returncode == 0 and "--landed" in r.stdout and "--save" in r.stdout and "--tested-tree" in r.stdout


def test_landed_branch_reads_only_the_plan_and_the_repository():
    src = CONSUME.read_text()
    m = re.search(r'^if \[ "\$DO_LANDED" = 1 \]; then\n(.*?)^fi$', src, re.S | re.M)
    assert m, "landed branch not found"
    body = m.group(1)
    assert "DRAIN_PY" in body and "landed" in body
    for forbidden in ("fetch", "--check", "--merge", "--retire", "--carry", "git -C", "push", "--no-fetch --json"):
        assert forbidden not in body, forbidden
    # the parser turns the fetch off for it, so the top-of-script fetch cannot run first
    assert re.search(r"--landed\)\s+DO_LANDED=1; DO_FETCH=0;", src)


def test_a_held_tip_is_refused_in_the_plan_and_a_hand_merge_of_it_is_flagged(fx, tmp_path):
    clean = fx.tip("sid-a", {"docs/a.md": "a\n"}, when=DAY1)
    fx.tip("sid-held", {"docs/h.md": "h\n"}, when=DAY2)
    doc = fx.report()
    for row in doc["refs"]:
        if row["sid"] == "sid-held":
            row.update(carry="held", carry_owner_goal="g-9-9")
    plan = wrd.build_plan(str(fx.work), doc, str(AUDIT_PY))
    assert [(_sid(r["ref"]), r["verdict"]) for r in plan["planned"]["refused"]] == [("sid-held", "HELD")]
    assert [m["tip"] for m in plan["planned"]["merge"]] == [clean]
    path = tmp_path / "held-plan.json"
    path.write_text(json.dumps(plan))
    _merge(fx, "sid-a", "sid-held")
    res = json.loads(_landing(fx, path).stdout)
    assert res["verdict"] == "NOT AS PLANNED" and res["refused_merged"] == ["refs/workers/alpha/sid-held"]


def test_a_stronger_finding_outranks_an_unmeasured_one(fx, tmp_path):
    fx.tip("sid-a", {"docs/a.md": "a\n"})
    path, saved = _save(fx, tmp_path)                     # sid-a is never merged
    moved = tmp_path / "moved.json"
    moved.write_text(json.dumps(dict(saved, head_moved=True)))
    res = json.loads(_landing(fx, moved).stdout)
    codes = [x["code"] for x in res["reasons"]]
    assert codes[0] == "plan-head-moved" and "tip-not-landed" in codes   # the unmeasured reason comes FIRST
    assert res["verdict"] == "NOT AS PLANNED"


def test_a_comparison_that_could_not_run_is_unmeasured_and_rendered_as_not_compared(fx, monkeypatch):
    doc = {"planned": {"pre": _git(fx.work, "rev-parse", "HEAD"), "merge": [], "refused": [],
                       "tree": _git(fx.work, "rev-parse", "HEAD^{tree}"), "verify_first": False}}
    monkeypatch.setattr(wrd, "code_check", lambda *a: {"status": "error", "error": "boom", "non_agents": [],
                                                       "agents": [], "subtrees": []})
    res = wrd.landed(str(fx.work), doc)
    assert res["verdict"] == "UNMEASURED" and [x["code"] for x in res["reasons"]] == ["code-unmeasured"]
    assert "differing from the tested tree: not compared" in wrd.render_landed(res)[-1]


# ======================= a fault is never a verdict (, unit f)
#
# `landed` reads exit 1 as NOT AS PLANNED and exit 2 as UNMEASURED, and python itself exits 1 on an
# uncaught exception and 2 on a script it cannot open. A crash that kept either code would read as a
# finding about the landing, so every fault exits FAULT_RC (4): traceback on stderr, nothing on stdout.

def test_a_crash_while_planning_exits_4_not_1(fx, tmp_path):
    def plan_cli(refs_text):
        refs = tmp_path / "refs.json"
        refs.write_text(refs_text)
        return _run([sys.executable, str(DRAIN_PY), "plan", "--repo", str(fx.work), "--refs-json", str(refs),
                     "--audit-py", str(AUDIT_PY)])

    assert plan_cli('{"refs": []}').returncode == 0                 # the control: this invocation shape works
    r = plan_cli('{"refs": [1]}')                                   # a list whose rows are not objects
    assert r.returncode == 4 and r.stdout == ""
    assert "Traceback (most recent call last)" in r.stderr           # the location survives, not only the message
    assert "AttributeError" in r.stderr and "drain FAULT" in r.stderr and "never a verdict" in r.stderr


def test_a_crash_while_checking_the_landing_exits_4_not_1(tmp_path, monkeypatch, capsys):
    # No input was found that crashes `landed` (its reads are wrapped into UNMEASURED), so the fault is injected.
    plan = tmp_path / "plan.json"
    plan.write_text("{}")

    def boom(*args, **kwargs):
        raise RuntimeError("injected")

    monkeypatch.setattr(wrd, "landed", boom)
    rc = wrd.main(["landed", "--repo", str(tmp_path), "--plan", str(plan)])
    out, err = capsys.readouterr()
    assert rc == wrd.FAULT_RC == 4 and rc not in wrd.LAND_RC.values()
    assert out == "" and "RuntimeError" in err and "drain FAULT" in err


# A usage error is a fault too (unit f4): argparse's own exit 2 is UNMEASURED in `landed`, so a mistyped flag
# would read as an answer. --help is not an error and keeps exit 0.

USAGE_ERRORS = (
    [],                                                            # no sub-command (the top-level parser)
    ["frobnicate"],                                                # not a sub-command
    ["landed"],                                                    # required flags missing (a sub-parser)
    ["plan", "--repo", "r"],                                       # some required flags missing
    ["landed", "--repo", "r", "--plan", "p", "--bogus"],           # an unknown flag (the top-level parser reports it)
)


@pytest.mark.parametrize("argv", USAGE_ERRORS, ids=lambda a: " ".join(a) or "(none)")
def test_a_usage_error_exits_4_not_argparses_2(argv, capsys):
    with pytest.raises(SystemExit) as ei:
        wrd.main(argv)
    assert ei.value.code == wrd.FAULT_RC == 4 and isinstance(ei.value.code, int)   # an int: SystemExit("text") exits 1
    out, err = capsys.readouterr()
    assert out == "" and "usage:" in err and "drain FAULT: UsageError" in err and "never a verdict" in err


@pytest.mark.parametrize("argv", (["--help"], ["plan", "--help"], ["landed", "--help"]))
def test_help_is_not_an_error_and_still_exits_0(argv, capsys):
    with pytest.raises(SystemExit) as ei:
        wrd.main(argv)
    assert ei.value.code == 0 and "usage:" in capsys.readouterr().out


def test_a_usage_error_and_an_unmeasured_landing_no_longer_share_an_exit_code(tmp_path):
    # Through the real process, because the exit code is the contract. The control first: a well-formed
    # `landed` over a plan file that does not parse is UNMEASURED, exit 2 with a REFUSED line.
    bad_plan = tmp_path / "plan.json"
    bad_plan.write_text("not json")
    ok = _run([sys.executable, str(DRAIN_PY), "landed", "--repo", str(tmp_path), "--plan", str(bad_plan)])
    assert ok.returncode == wrd.LAND_RC["UNMEASURED"] == 2 and "REFUSED" in ok.stderr
    typo = _run([sys.executable, str(DRAIN_PY), "landed", "--repo", str(tmp_path), "--plan", str(bad_plan), "--pln"])
    assert typo.returncode == 4 and typo.stdout == "" and "drain FAULT: UsageError" in typo.stderr


def test_a_missing_wip_check_is_unmeasured_and_the_plan_goes_on(fx, monkeypatch):
    fx.tip("sid-clean", {"docs/x.md": "x\n"})
    doc = fx.report()
    verdict = lambda: _by_sid(wrd.build_plan(str(fx.work), doc, str(AUDIT_PY)))["sid-clean"]
    assert verdict()["verdict"] == "MERGE"                          # the control
    monkeypatch.setitem(sys.modules, "wip_commit_gate", None)       # None there makes the import fail
    t = verdict()
    assert t["verdict"] == "STOP" and _codes(t) == ["wip-unmeasured"]


def test_a_missing_helper_is_a_fault_in_both_modes_not_pythons_exit_2(fx, tmp_path):
    stage = tmp_path / "stage"
    stage.mkdir()
    for name in ("worker-ref-consume.sh", "_python_launcher.sh"):
        shutil.copy(SCRIPTS / name, stage / name)
    consume = (stage / "worker-ref-consume.sh").as_posix()
    plan = str(tmp_path / "no-such-plan.json")
    # the premise: python reads a script it cannot open as exit 2, the code --landed gives UNMEASURED
    assert _run([sys.executable, str(stage / "worker_ref_drain.py")]).returncode == 2
    for mode in (("--landed", "--plan", plan), ("--drain",)):
        r = _run([BASH, consume, "--repo", str(fx.work), *mode])
        assert r.returncode == 4 and "worker_ref_drain.py is missing" in r.stdout + r.stderr, mode
    shutil.copy(DRAIN_PY, stage / "worker_ref_drain.py")            # the control: with the helper beside it, it is reached
    r = _run([BASH, consume, "--repo", str(fx.work), "--landed", "--plan", plan])
    assert r.returncode == 2 and "REFUSED" in r.stderr


# ---- prefix rows ( slice 1): the clean prefix of a STOP tip ---------------------------------

def _chain(fx, sid, commits, when=DAY1):
    """One ref carrying several commits, oldest first: [(subject, {path: text})] -> [sha]."""
    env = {"GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when}
    _git(fx.work, "checkout", "-q", "-b", "tmp-" + sid, "main")
    shas = []
    for subject, files in commits:
        for rel, text in files.items():
            p = Path(fx.work) / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text)
        _git(fx.work, "add", "-A")
        _git(fx.work, "commit", "-q", "-m", subject, env=env)
        shas.append(_git(fx.work, "rev-parse", "HEAD"))
    _git(fx.work, "push", "-q", "origin", f"{shas[-1]}:refs/workers/alpha/{sid}")
    _git(fx.work, "checkout", "-q", "main")
    _git(fx.work, "branch", "-q", "-D", "tmp-" + sid)
    return shas


def _conflicting_chain(fx):
    shas = _chain(fx, "sid-pre", [("g-1-1 clean work", {"docs/a.md": "a\n"}),
                                  ("chore(alpha): churn", {"docs/churn.md": "c\n"}),
                                  ("g-1-2 conflicting work", {"f.txt": "a\nTIP\nc\n"})])
    fx.commit_main({"f.txt": "a\nMAIN\nc\n"})
    return shas


def test_stop_tip_on_conflict_gets_a_prefix_row_at_the_newest_clean_goal_commit(fx):
    c1, _chore, _c3 = _conflicting_chain(fx)
    plan = fx.plan()
    t = _by_sid(plan)["sid-pre"]
    assert t["verdict"] == "STOP" and _codes(t) == ["conflict"]   # the whole tip keeps its STOP
    (row,) = plan["prefixes"]
    assert row["status"] == "found" and row["prefix"] == c1 and row["goals"] == 1 and row["chores"] == 0
    assert row["ready"].endswith("--merge %s --tip %s" % (t["ref"], c1)) and row["verdict"] == "MERGE"
    assert row["paths_outside_agents"] == ["docs/a.md"] and row["ledger_paths"] == []


def test_a_tip_that_already_merges_clean_has_no_prefix_row(fx):
    fx.tip("sid-ok", {"docs/ok.md": "ok\n"})
    plan = fx.plan()
    assert _by_sid(plan)["sid-ok"]["verdict"] == "MERGE" and plan["prefixes"] == []


def test_prefix_row_counts_the_chores_below_it(fx):
    shas = _chain(fx, "sid-ch", [("chore(alpha): churn", {"docs/churn.md": "c\n"}),
                                 ("g-2-1 clean work", {"docs/b.md": "b\n"}),
                                 ("g-2-2 conflicting", {"f.txt": "a\nTIP\nc\n"})])
    fx.commit_main({"f.txt": "a\nMAIN\nc\n"})
    (row,) = fx.plan()["prefixes"]
    assert row["prefix"] == shas[1] and row["goals"] == 1 and row["chores"] == 1


def test_dirty_ledger_overlap_prefix_names_the_hold_route_and_each_non_queue_ledger(fx):
    (sha,) = _chain(fx, "sid-led", [("g-3-1 ledger work", {"agents/alpha/changelog.jsonl": "{}\n",
                                                           "agents/alpha/aspirations.jsonl": "{}\n",
                                                           "docs/x.md": "x\n"})])
    fx.commit_main({"agents/alpha/changelog.jsonl": "", "agents/alpha/aspirations.jsonl": ""}, "main ledgers")
    _git(fx.work, "push", "-q", "origin", "main")
    sha2 = _chain(fx, "sid-led2", [("g-3-2 ledger work", {"agents/alpha/changelog.jsonl": "{}\n",
                                                          "agents/alpha/aspirations.jsonl": "{}\n",
                                                          "docs/y.md": "y\n"})])[0]
    (Path(fx.work) / "agents/alpha/changelog.jsonl").write_text("dirty\n")
    plan = fx.plan()
    t = _by_sid(plan)["sid-led2"]
    assert t["verdict"] == "STOP" and "dirty-overlap" in _codes(t)
    row = [r for r in plan["prefixes"] if r["ref"] == t["ref"]][0]
    assert row["status"] == "found" and row["prefix"] == sha2
    assert row["ledger_paths"] == ["agents/alpha/aspirations.jsonl", "agents/alpha/changelog.jsonl"]
    assert row["hold_paths"] == ["agents/alpha/changelog.jsonl"]
    assert row["ready"].endswith("--tip %s --hold --hold-path agents/alpha/changelog.jsonl" % sha2)
    assert sha != sha2


def test_prefix_row_turns_off_when_the_probe_is_broken(fx, monkeypatch):
    _conflicting_chain(fx)
    fx.fetch_workers()
    t = {"ref": "refs/workers/alpha/sid-pre", "tip": _git(fx.work, "rev-parse", "refs/workers/alpha/sid-pre"), "retrack": 0}
    ok = wrd.prefix_row(str(fx.work), t, "HEAD", [], "", set(), str(AUDIT_PY))
    assert ok["status"] == "found"
    monkeypatch.setattr(wrd, "parse_merge_tree_z", lambda rc, out: ("conflict", None, ["x"]))
    broken = wrd.prefix_row(str(fx.work), t, "HEAD", [], "", set(), str(AUDIT_PY))
    assert broken["status"] == "none" and broken["prefix"] is None


def test_prefix_walk_past_the_cap_reads_unmeasured_never_skipped(fx):
    _chain(fx, "sid-cap", [("g-4-1 clean", {"docs/a.md": "a\n"}),
                           ("g-4-2 conflict", {"f.txt": "a\nTIP\nc\n"}),
                           ("g-4-3 conflict again", {"f.txt": "a\nTIP2\nc\n"})])
    fx.commit_main({"f.txt": "a\nMAIN\nc\n"})
    fx.fetch_workers()
    sha = _git(fx.work, "rev-parse", "refs/workers/alpha/sid-cap")
    t = {"ref": "refs/workers/alpha/sid-cap", "tip": sha, "retrack": 0}
    row = wrd.prefix_row(str(fx.work), t, "HEAD", [], "", set(), str(AUDIT_PY), cap=1)
    assert row["status"] == "UNMEASURED" and row["walked"] == 1 and row["prefix"] is None


def test_save_keeps_a_receipt_folder_with_the_plan_and_a_summary_naming_verdicts_and_reasons(fx, tmp_path):
    _conflicting_chain(fx)
    saved, world = tmp_path / "plan.json", tmp_path / "world"
    r = _run([BASH, CONSUME.as_posix(), "--repo", str(fx.work), "--drain", "--save", str(saved)],
             env={"MIND_WORLD": str(world)})
    assert r.returncode == 0, r.stderr
    assert "receipt kept:" in r.stderr
    (stamp,) = (world / "audit-reports" / "carrier-drain").iterdir()
    assert re.fullmatch(r"\d{8}T\d{6}Z", stamp.name)
    kept = json.loads((stamp / "plan.json").read_text())
    assert kept["tips"][0]["verdict"] == "STOP" and kept["prefixes"][0]["status"] == "found"
    summary = (stamp / "summary.txt").read_text()
    assert "STOP refs/workers/alpha/sid-pre" in summary and "conflict [STOP]" in summary and "prefix refs/workers/alpha/sid-pre" in summary


def test_no_save_means_no_receipt_and_an_unwritable_root_does_not_fail_the_plan(fx, tmp_path):
    fx.tip("sid-ok", {"docs/ok.md": "ok\n"})
    world = tmp_path / "world"
    r = _run([BASH, CONSUME.as_posix(), "--repo", str(fx.work), "--drain"], env={"MIND_WORLD": str(world)})
    assert r.returncode == 0 and not (world / "audit-reports").exists()
    blocker = tmp_path / "blocked"
    blocker.write_text("a file where a folder must go\n")
    r = _run([BASH, CONSUME.as_posix(), "--repo", str(fx.work), "--drain", "--save", str(tmp_path / "p.json")],
             env={"MIND_WORLD": str(blocker)})
    assert r.returncode == 0 and "receipt NOT KEPT" in r.stderr and (tmp_path / "p.json").exists()
