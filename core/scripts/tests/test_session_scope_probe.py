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
            sub = argv[3] if argv[1] == "-c" else argv[1]
            if sub in self.git_fail:
                return 128, "", "fatal: not a git repository"
            return 0, {"status": self.status, "log": "abc fix\n", "diff": " a.py | 2 +-\n",
                       "stash": self.stash}[sub], ""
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


def test_a_child_wrapper_does_not_inherit_msys_no_pathconv(tmp_path, monkeypatch):
    """A child that inherits it hands its /c/... script path to Windows python unconverted, and the
    mirror check goes blind (rb-103455). Only a real child shows it: the Runner above is a fake."""
    (tmp_path / "show.sh").write_text('printf "%s" "${MSYS_NO_PATHCONV-unset}"\n')
    monkeypatch.setenv("MSYS_NO_PATHCONV", "1")
    monkeypatch.setattr(ssp, "SCRIPT_DIR", tmp_path)
    assert ssp._run(["show.sh"], script=True)[1] == "unset"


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


def test_root_cruft_lists_top_level_untracked_temp_shapes():
    status = ("?? tmp_x.txt\n?? list_a.json\n?? TEMP-notes.txt\n?? \"scratch 1.py\"\n?? q_ground_truth.csv\n"
              "?? core/x.tmp\n?? core/tmp_y.py\n?? notes.md\n?? scratch/\n M tmp_tracked.txt\nA  temp_added.py\n")
    res = ssp.probe(run=Runner(status=status), exists=lambda n: True)
    assert res["root_cruft"] == ["tmp_x.txt", "list_a.json", "TEMP-notes.txt", "scratch 1.py",
                                 "q_ground_truth.csv", "scratch/"]
    assert ("root cruft (Phase Final Proposals): tmp_x.txt, list_a.json, TEMP-notes.txt, scratch 1.py, "
            "q_ground_truth.csv, scratch/") in ssp.text(res)


def test_root_cruft_lists_no_nested_path_in_a_temp_shape():
    # fnmatch's * crosses /, so only the depth rule keeps a nested path out (alpha, omni on PR 815).
    res = ssp.probe(run=Runner(status="?? core/x_ground_truth.csv\n?? q_ground_truth.csv\n"),
                    exists=lambda n: True)
    assert res["root_cruft"] == ["q_ground_truth.csv"]


def test_root_cruft_none_prints_no_line():
    res = ssp.probe(run=Runner(status="?? notes.md\n M a.py\n"), exists=lambda n: True)
    assert res["root_cruft"] == [] and "root cruft" not in ssp.text(res)


def test_root_cruft_unreadable_status_is_not_checked_never_empty():
    res = ssp.probe(run=Runner(git_fail={"status"}), exists=lambda n: True)
    assert res["root_cruft"] is None
    assert "root cruft: not checked (git status unreadable)" in ssp.text(res)


def test_encode_session_phase_final_reads_the_probe_list():
    skill = (HERE.parents[2] / ".claude" / "skills" / "encode-session" / "SKILL.md").read_text(encoding="utf-8")
    para = skill[skill.index("**Root-cruft check"):skill.index("PROPOSE\nONLY")]
    assert "Phase 1's probe listed under `root cruft`" in para
    assert "on `not checked`, run `git status --short`" in para


def _repo_runner(repo):
    """Real git in a throwaway repo; the two scripts answer as fakes."""
    import subprocess

    def run(argv, script=False):
        if script:
            return 0, "ok\n", ""
        p = subprocess.run(argv, cwd=str(repo), capture_output=True, text=True, encoding="utf-8")
        return p.returncode, p.stdout, p.stderr
    return run


def _git_repo(tmp_path):
    import subprocess
    repo = tmp_path / "r"
    repo.mkdir()
    for args in (["init", "-q"], ["-c", "user.name=t", "-c", "user.email=t@example.invalid",
                                  "commit", "-q", "--allow-empty", "-m", "init"]):
        subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)
    return repo


def test_root_cruft_lists_an_untracked_root_folder(tmp_path):
    # git prints an untracked folder with a trailing slash (`tmp_dir/`); one slash is let through.
    repo = _git_repo(tmp_path)
    for rel in ("tmp_dir/a.txt", "core/tmp_nested/b.txt", "notes_dir/c.txt"):
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text("x")
    res = ssp.probe(run=_repo_runner(repo), mirror=False, exists=lambda n: True)
    assert res["root_cruft"] == ["tmp_dir/"]


def test_root_cruft_names_a_non_ascii_file_by_its_real_spelling(tmp_path):
    # git quotes a non-ASCII name as tmp\303\251.txt unless core.quotePath=false.
    repo = _git_repo(tmp_path)
    (repo / "tmp\u00e9.txt").write_text("x", encoding="utf-8")
    res = ssp.probe(run=_repo_runner(repo), mirror=False, exists=lambda n: True)
    assert res["root_cruft"] == ["tmp\u00e9.txt"]
    assert (repo / res["root_cruft"][0]).exists()



def test_root_cruft_skips_an_untracked_folder_inside_a_tracked_temp_folder(tmp_path):
    # tmp_dir/ is tracked, so git prints its untracked subfolder as `tmp_dir/sub/`, a nested path.
    # An empty folder gets no status line at all.
    import subprocess
    repo = _git_repo(tmp_path)
    (repo / "tmp_dir" / "sub").mkdir(parents=True)
    (repo / "tmp_dir" / "a.txt").write_text("x")
    (repo / "tmp_dir" / "sub" / "b.txt").write_text("x")
    (repo / "tmp_empty").mkdir()
    subprocess.run(["git", "-C", str(repo), "add", "tmp_dir/a.txt"], check=True, capture_output=True)
    res = ssp.probe(run=_repo_runner(repo), mirror=False, exists=lambda n: True)
    assert res["git"]["status"]["lines"] == ["A  tmp_dir/a.txt", "?? tmp_dir/sub/"]
    assert res["root_cruft"] == []
