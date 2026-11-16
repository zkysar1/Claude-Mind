""": a relaunch does not resume the stop of a session the self-fence stood down.

reducer-self-fence.sh stops a box running the reducer path while another machine
holds the live claim. That stop is a REDUCER stop, and on a worker box (2026-10-29) the
next relaunch resumed it (resume_count 2) instead of starting as a worker, until the
checkpoint was cleared by hand.

The marker the fence writes names the fenced session (sid=); the checkpoint names
the session that BEGAN the stop (stopping_sid, kept across resumes). Only a match
skips the resume. The marker is never cleared, so matching on its mere presence
would also skip every later ordinary stop on that box; the tests below pin both
directions, and that a marker or checkpoint without a session id keeps the old
behaviour.
"""
import json
import subprocess
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))

import stop_checkpoint as sc  # noqa: E402

FENCED = "904bb8ab-0000-4000-8000-000000000001"
LATER = "2c495c33-0000-4000-8000-000000000002"


def _fence(session: Path, sid=FENCED):
    session.mkdir(parents=True, exist_ok=True)
    body = "fenced_at=2026-10-29T16:34:50\ntrigger=different-holder\nreason=box-b holds it\n"
    if sid is not None:
        body += f"sid={sid}\n"
    (session / "reducer-self-fenced").write_text(body, encoding="utf-8")


def test_the_fenced_sessions_own_stop_is_not_resumed(tmp_path):
    _fence(tmp_path)
    sc.write_checkpoint(tmp_path, "assistant", sid=FENCED)
    info = sc.resume_info(tmp_path)
    assert (info["resume_needed"], info["reason"]) == (False, "self_fenced")
    assert info["fenced_at"] == "2026-10-29T16:34:50"


def test_a_later_ordinary_stop_on_the_same_box_still_resumes(tmp_path):
    _fence(tmp_path)  # the marker outlives the fenced session
    sc.write_checkpoint(tmp_path, "assistant", sid=LATER)
    info = sc.resume_info(tmp_path)
    assert (info["resume_needed"], info["reason"]) == (True, "checkpoint_present")


def test_a_marker_or_a_checkpoint_without_a_session_id_keeps_the_old_behaviour(tmp_path):
    old_marker, old_checkpoint = tmp_path / "a", tmp_path / "b"
    _fence(old_marker, sid=None)
    sc.write_checkpoint(old_marker, "assistant", sid=FENCED)
    _fence(old_checkpoint)
    sc.write_checkpoint(old_checkpoint, "assistant", sid=None)
    for d in (old_marker, old_checkpoint):
        assert sc.resume_info(d)["resume_needed"] is True, d


def test_a_resume_by_another_session_keeps_the_session_that_began_the_stop(tmp_path):
    sc.write_checkpoint(tmp_path, "assistant", sid=FENCED)
    rec = sc.write_checkpoint(tmp_path, "assistant", sid=LATER)  # the re-entry
    assert rec["stopping_sid"] == FENCED and rec["resume_count"] == 1
    _fence(tmp_path)
    assert sc.resume_info(tmp_path)["reason"] == "self_fenced"


def _cli(tmp_path, *args, sid=LATER):
    """Run stop_checkpoint.py with its agent dir redirected into tmp_path."""
    driver = (
        "import sys, runpy, pathlib\n"
        f"sys.path.insert(0, {str(SCRIPTS)!r})\n"
        "import _paths\n"
        f"_paths.agent_state_dir = lambda name: pathlib.Path({str(tmp_path)!r})\n"
        f"sys.argv = ['stop_checkpoint.py', *{list(args)!r}]\n"
        f"runpy.run_path({str(SCRIPTS / 'stop_checkpoint.py')!r}, run_name='__main__')\n")
    env = {"MIND_AGENT": "alpha", "MIND_SID": sid, "STORAGE_BACKEND": "local",
           "PATH": "/usr/bin:/bin"}
    return subprocess.run([sys.executable, "-c", driver], capture_output=True, text=True,
                          env=env)


def test_cli_write_records_the_stopping_session(tmp_path):
    p = _cli(tmp_path, "write", "--target-mode", "assistant", sid=FENCED)
    assert p.returncode == 0, p.stderr
    assert json.loads(p.stdout)["stopping_sid"] == FENCED


def test_cli_resume_needed_skips_and_clears_the_fenced_stop(tmp_path):
    _fence(tmp_path)
    sc.write_checkpoint(tmp_path, "assistant", sid=FENCED)
    p = _cli(tmp_path, "resume-needed")
    doc = json.loads(p.stdout)
    assert p.returncode == 1 and doc["reason"] == "self_fenced" and doc["cleared"] is True
    assert "904bb8ab" in p.stderr and "not resumed" in p.stderr
    assert sc.read_checkpoint(tmp_path) is None
    # the next stop on this box starts fresh instead of inheriting the dead one
    rec = sc.write_checkpoint(tmp_path, "assistant", sid=LATER)
    assert (rec["resume_count"], rec["stopping_sid"]) == (0, LATER)


def test_cli_resume_needed_leaves_an_ordinary_checkpoint_in_place(tmp_path):
    _fence(tmp_path)
    sc.write_checkpoint(tmp_path, "assistant", sid=LATER)
    p = _cli(tmp_path, "resume-needed")
    assert p.returncode == 0 and "cleared" not in json.loads(p.stdout)
    assert sc.read_checkpoint(tmp_path) is not None
