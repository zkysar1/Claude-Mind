"""Tests for session-scope-probe.py (encode-session Phase 1). Injected runner, no live repo or store."""
import importlib.util
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("ssp", HERE.parent / "session-scope-probe.py")
ssp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ssp)


class Runner:
    def __init__(self, mirror_rc=0, mirror_out="mirror-integrity: OK", git_fail=(), status=" M a.py\n",
                 stash="stash@{0}: WIP on main\n", asp_rc=0):
        self.mirror_rc, self.mirror_out, self.git_fail = mirror_rc, mirror_out, set(git_fail)
        self.status, self.stash, self.asp_rc, self.calls = status, stash, asp_rc, []

    def __call__(self, argv, script=False):
        self.calls.append((tuple(argv), script))
        if argv[0] == "git":
            if argv[1] in self.git_fail:
                return 128, "", "fatal: not a git repository"
            return 0, {"status": self.status, "log": "abc fix\n", "diff": " a.py | 2 +-\n",
                       "stash": self.stash}[argv[1]], ""
        if argv[0] == "mirror-integrity-check.sh":
            return self.mirror_rc, self.mirror_out + "\n", ""
        return self.asp_rc, "asp-001 Self-maintenance (3/10)\n", "down"


def test_all_probes_in_one_call():
    r = Runner()
    res = ssp.probe(run=r, exists=lambda n: True)
    assert res["git"]["status"] == {"lines": [" M a.py"]}
    assert res["git"]["stash"] == {"lines": ["stash@{0}: WIP on main"]}
    assert res["mirror"]["verdict"] == "ok" and ssp.exit_code(res) == 0
    assert res["aspirations_summary"] == ["asp-001 Self-maintenance (3/10)"]
    assert res["blind"][0].startswith("world/ and meta/ are external")
    scripts = [c for c in r.calls if c[1]]
    assert [c[0] for c in scripts] == [("mirror-integrity-check.sh", "--no-drift"), ("aspirations-read.sh", "--summary")]
    assert ("git", "log", "--oneline", "-10") in [c[0] for c in r.calls]


def test_mirror_rc_is_the_exit_code():
    for rc, verdict in ((1, "WEDGED"), (2, "INDETERMINATE"), (3, "PULL-FAILING")):
        res = ssp.probe(run=Runner(mirror_rc=rc), exists=lambda n: True)
        assert res["mirror"]["verdict"] == verdict and ssp.exit_code(res) == rc
    na = ssp.probe(run=Runner(mirror_out="mirror-integrity: n/a (backend local)"), exists=lambda n: True)
    assert na["mirror"]["verdict"] == "n/a" and ssp.exit_code(na) == 0
    assert ssp.exit_code(ssp.probe(run=Runner(), mirror=False)) == 0


def test_unreadable_is_never_empty():
    res = ssp.probe(run=Runner(git_fail={"stash", "status"}, asp_rc=1), exists=lambda n: True)
    assert "unreadable" in res["git"]["stash"] and "unreadable" in res["git"]["status"]
    assert "unreadable" in res["aspirations_summary"]
    assert "UNREADABLE" in ssp.text(res)


def test_untracked_test_without_implementation_is_flagged():
    status = "?? core/scripts/tests/test_new_gate.py\n?? core/scripts/tests/test_old_gate.py\n?? notes.md\n M x.py\n"
    res = ssp.probe(run=Runner(status=status), exists=lambda n: n == "old_gate")
    assert res["untracked_without_impl"] == ["core/scripts/tests/test_new_gate.py"]
    assert "stashed work?" in ssp.text(res)


def test_has_implementation_accepts_hyphen_or_underscore(tmp_path):
    (tmp_path / "core" / "scripts").mkdir(parents=True)
    (tmp_path / "core" / "scripts" / "new-gate.sh").write_text("")
    assert ssp.has_implementation("new_gate", root=tmp_path)
    assert not ssp.has_implementation("other_gate", root=tmp_path)


def test_text_block_names_the_mirror_action():
    out = ssp.text(ssp.probe(run=Runner(mirror_rc=1), exists=lambda n: True))
    assert "mirror-integrity: rc=1 WEDGED" in out and "reconcile-owncloud-conflicts" in out
