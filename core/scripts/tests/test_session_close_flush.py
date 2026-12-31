"""Tests for session-close-flush.py and _iteration_commit_result.py: every command is faked."""
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
import _iteration_commit_result as icr  # noqa: E402

spec = importlib.util.spec_from_file_location("session_close_flush", SCRIPTS / "session-close-flush.py")
scf = importlib.util.module_from_spec(spec)
spec.loader.exec_module(scf)

COMMIT = json.dumps({"commit_sha": "abc123def4567890", "files_committed": ["a.md", "b.md"], "repo": "/r"})
LEFT = "[iteration-commit] WARN: ...\n  filtered (not-this-session): core/x.py\n  filtered (also-changed-by-another): y.md\n"


class Runner:
    def __init__(self, remote=0, commit=(0, COMMIT + "\n", LEFT), push=0, readback=0):
        self.remote, self.commit, self.push, self.readback = remote, commit, push, readback
        self.calls = []

    def __call__(self, cmd, timeout=0):
        self.calls.append(cmd)
        if cmd[:4] == ["git", "-C", "/r", "remote"]:
            return subprocess.CompletedProcess(cmd, self.remote, "", "")
        if cmd[0] == "iteration-commit.sh":
            rc, so, se = self.commit
            return subprocess.CompletedProcess(cmd, rc, so, se)
        if cmd[:4] == ["git", "-C", "/r", "status"]:
            return subprocess.CompletedProcess(cmd, 0, " M core/x.py\n", "")
        if cmd[0] == "session-close-push.sh":
            return subprocess.CompletedProcess(cmd, self.push, "pushed\n", "")
        if cmd[0] == "mirror-integrity-check.sh":
            return subprocess.CompletedProcess(cmd, self.readback, "WEDGED: k1\n", "")
        raise AssertionError(cmd)


def test_a_real_commit_ships_its_own_sha_and_lists_what_it_left_out():
    r = Runner()
    out = scf.flush("encode-session", "session-close learning flush", run=r, sid="S1", repo="/r")
    commit = r.calls[0]
    assert commit == ["iteration-commit.sh", "--goal-id", "encode-session", "--title", "session-close learning flush",
                      "--outcome", "deep", "--type", "chore", "--repo", "/r", "--session-sid", "S1"]
    assert ["session-close-push.sh", "--commit", "abc123def4567890"] in r.calls
    assert out["commit"]["files"] == 2 and out["porcelain"] == [" M core/x.py"]
    assert out["commit"]["left_out"] == [{"path": "core/x.py", "why": "not-this-session"},
                                         {"path": "y.md", "why": "also-changed-by-another"}]
    assert [c[0] for c in r.calls][-1] == "mirror-integrity-check.sh" and out["readback"]["rc"] == 0


def test_a_trailer_reaches_the_commit_last():
    # main's iteration-commit.sh took --trailer (); the flush passes it on.
    r = Runner()
    scf.flush("encode-session", "t", run=r, sid="S1", repo="/r", trailer="Co-Authored-By: X <x@example.com>")
    assert r.calls[0][-2:] == ["--trailer", "Co-Authored-By: X <x@example.com>"]
    r = Runner()
    scf.flush("encode-session", "t", run=r, sid="S1", repo="/r")
    assert "--trailer" not in r.calls[0]


def test_no_commit_publishes_without_commit():
    r = Runner(commit=(0, "", "[iteration-commit] iteration commit skipped: clean tree\n"))
    out = scf.flush("encode-session", "t", run=r, sid="S1", repo="/r")
    assert ["session-close-push.sh"] in r.calls and out["commit"]["skipped"] and out["push"]["commit"] is None


def test_at_stop_without_a_remote_skips_commit_and_publish_but_reads_back():
    r = Runner(remote=2)
    out = scf.flush("encode-session", "t", at_stop=True, run=r, sid="S1", repo="/r")
    assert [c[0] for c in r.calls] == ["git", "mirror-integrity-check.sh"]
    assert out["remote"] is False and out["commit"] is None and out["push"] is None


def test_readback_rc_meanings_and_no_readback():
    for rc, word in ((1, "DRIFT or WEDGED"), (2, "blind (not clean)"), (3, "PULL-FAILING")):
        assert scf.flush("g", "t", run=Runner(readback=rc), sid="S", repo="/r")["readback"]["verdict"] == word
    r = Runner()
    assert scf.flush("g", "t", readback=False, run=r, sid="S", repo="/r")["readback"] is None
    assert "mirror-integrity-check.sh" not in [c[0] for c in r.calls]


def test_a_refused_commit_is_reported_not_raised():
    r = Runner(commit=(1, "", "[iteration-commit] ERROR: --session-sid was given an empty session id\n"))
    out = scf.flush("g", "t", run=r, sid="", repo="/r")
    assert out["commit"]["rc"] == 1 and out["commit"]["sha"] is None and "empty session id" in out["commit"]["tail"][0]
    assert ["session-close-push.sh"] in r.calls


def test_the_parse_reads_files_committed_not_just_the_sha():
    empty = json.dumps({"commit_sha": "abc", "files_committed": []})
    assert icr.parse(0, empty + "\n", "")["sha"] is None
    assert icr.parse(0, "noise\n" + COMMIT + "\n", "")["sha"] == "abc123def4567890"


def test_bad_args():
    assert scf.main(["--goal-id", "g"]) == 2


def test_a_child_wrapper_does_not_inherit_msys_no_pathconv(tmp_path, monkeypatch):
    """A child that inherits it hands its /c/... script path to Windows python unconverted, and the
    read-back goes blind (rb-103455). Only a real child shows it: the Runner above is a fake."""
    (tmp_path / "show.sh").write_text('printf "%s" "${MSYS_NO_PATHCONV-unset}"\n')
    monkeypatch.setenv("MSYS_NO_PATHCONV", "1")
    monkeypatch.setattr(scf, "SCRIPTS", tmp_path)
    assert scf._run(["show.sh"]).stdout == "unset"


def test_the_skill_calls_the_flush():
    skill = (SCRIPTS.parents[1] / ".claude/skills/encode-session/SKILL.md").read_text(encoding="utf-8")
    assert "session-close-flush.sh --goal-id encode-session" in skill
