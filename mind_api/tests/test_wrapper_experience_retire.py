"""experience-retire.sh against the in-process daemon ( outcome 3).

test_runtime_experience_write.py pins the endpoint through HTTP. This drives the
real shell wrapper end to end, because the wrapper owns what an HTTP test cannot
see: the reason travels through argv and URL encoding, so quotes, an ampersand,
a percent sign, a dollar sign, a backslash and non-ASCII text must come out the
other end byte for byte, and --value-file must carry a reason that does not fit
on one line.

Mirrors test_wrapper_designated_minter.py: each test runs the wrapper via
subprocess with env pointed at the fixture daemon (isolated tmp dirs, never the
live world's stores).
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
WRAPPER = "experience-retire.sh"
AWKWARD = 'it said "category=none" & more; 100% done $HOME \\ back \u2014 caf\u00e9'


def _run_wrapper(project_root: Path, args: list):
    from mind_api.src import lifecycle

    script = REPO_ROOT / "core" / "scripts" / WRAPPER
    # Pin the wrapper to the fixture daemon's port file, and fail when it is not
    # there rather than reach this box's live daemon.
    rt_dir = lifecycle.runtime_dir(project_root)
    port_file = rt_dir / "daemon.port"
    assert port_file.is_file(), f"fixture port file missing: {port_file}"
    env = os.environ.copy()
    env["MSYS_NO_PATHCONV"] = "1"
    env["RT_DIR"] = str(rt_dir)
    env["RT_PORT_FILE"] = str(port_file)
    env["MIND_AGENT"] = "alpha"
    env["MIND_RUNTIME_DISABLE_SPAWN"] = "1"
    env["STORAGE_BACKEND"] = "local"
    return subprocess.run(
        [shutil.which("bash") or "bash", script.as_posix()] + args,
        capture_output=True, text=True, timeout=60, input="", env=env,
    )


def _seed(agent_dir: Path, rec_id: str) -> None:
    """A chat_session record as the pre-fix session-end hook wrote it: no
    category, no content_path, created_at in place of created."""
    agent_dir.mkdir(parents=True, exist_ok=True)
    rec = {"id": rec_id, "type": "chat_session", "summary": "legacy hook record",
           "created_at": "2026-06-24T10:00:00"}
    with (agent_dir / "experience.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec) + "\n")


def _stored(agent_dir: Path, rec_id: str) -> dict:
    lines = (agent_dir / "experience.jsonl").read_text(encoding="utf-8").splitlines()
    return next(r for r in (json.loads(ln) for ln in lines if ln.strip())
                if r["id"] == rec_id)


def test_reason_survives_argv_and_url_encoding_byte_for_byte(running_daemon):
    project_root, _ = running_daemon
    agent_dir = project_root / "agents" / "alpha"
    _seed(agent_dir, "exp-wrap-awkward")

    cp = _run_wrapper(project_root, ["exp-wrap-awkward", AWKWARD])
    assert cp.returncode == 0, (cp.stdout, cp.stderr)
    assert json.loads(cp.stdout) == {"ok": True, "retired": True,
                                     "id": "exp-wrap-awkward", "where": "live"}
    stored = _stored(agent_dir, "exp-wrap-awkward")
    assert stored["archived"] is True
    assert stored["retired_reason"] == AWKWARD


def test_value_file_carries_a_multiline_reason(running_daemon, tmp_path):
    project_root, _ = running_daemon
    agent_dir = project_root / "agents" / "alpha"
    _seed(agent_dir, "exp-wrap-file")
    reason_file = tmp_path / "reason.txt"
    reason_file.write_text("first line of the reason\nsecond line of the reason\n",
                           encoding="utf-8")

    cp = _run_wrapper(project_root, ["exp-wrap-file", "--value-file", str(reason_file)])
    assert cp.returncode == 0, (cp.stdout, cp.stderr)
    assert (_stored(agent_dir, "exp-wrap-file")["retired_reason"]
            == "first line of the reason\nsecond line of the reason")


def test_second_call_reports_already_archived_and_exits_0(running_daemon):
    project_root, _ = running_daemon
    agent_dir = project_root / "agents" / "alpha"
    _seed(agent_dir, "exp-wrap-twice")
    assert _run_wrapper(project_root, ["exp-wrap-twice", "first reason"]).returncode == 0

    cp = _run_wrapper(project_root, ["exp-wrap-twice", "second reason"])
    assert cp.returncode == 0, (cp.stdout, cp.stderr)
    assert json.loads(cp.stdout) == {"ok": True, "retired": False,
                                     "already_archived": True,
                                     "id": "exp-wrap-twice", "where": "live"}
    assert _stored(agent_dir, "exp-wrap-twice")["retired_reason"] == "first reason"


def test_unknown_id_exits_1_and_names_the_refusal(running_daemon):
    project_root, _ = running_daemon
    cp = _run_wrapper(project_root, ["exp-wrap-no-such-record", "a typo"])
    assert cp.returncode == 1, (cp.returncode, cp.stdout, cp.stderr)
    assert "not_found" in cp.stdout + cp.stderr
