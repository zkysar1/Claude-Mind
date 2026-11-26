"""experience-update-fields.sh against the in-process daemon ( outcome 2).

test_runtime_experience_write.py pins the endpoint through HTTP and
test_experience_update_fields_argv.py the wrapper's argv contract. This drives
the real wrapper end to end, the one hop neither covers: the JSON object travels
through argv and URL encoding, so braces, quotes, a colon, an ampersand, a
percent sign and non-ASCII text must reach the daemon intact, and the ONE call
must repair a record that the single-field wrapper refuses for the field still
missing (guard-2400).

Mirrors test_wrapper_designated_minter.py: the wrapper runs via subprocess with
env pointed at the fixture daemon (isolated tmp dirs, never the live world's
stores).
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SUMMARY = 'caf\u00e9 "quoted" {braces}: a & b, 100% done'


def _run_wrapper(project_root: Path, script_name: str, args: list):
    from mind_api.src import lifecycle

    script = REPO_ROOT / "core" / "scripts" / script_name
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


def _stored(agent_dir: Path, rec_id: str) -> dict:
    lines = (agent_dir / "experience.jsonl").read_text(encoding="utf-8").splitlines()
    return next(r for r in (json.loads(ln) for ln in lines if ln.strip())
                if r["id"] == rec_id)


def test_one_wrapper_call_repairs_a_record_the_single_field_wrapper_refuses(running_daemon):
    project_root, _ = running_daemon
    agent_dir = project_root / "agents" / "alpha"
    agent_dir.mkdir(parents=True, exist_ok=True)
    # A chat_session record as the pre-fix session-end hook wrote it.
    legacy = {"id": "exp-wrap-fields", "type": "chat_session",
              "summary": "legacy hook record", "created_at": "2026-06-24T10:00:00"}
    with (agent_dir / "experience.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(legacy) + "\n")
    trace = project_root / "agents" / "alpha" / "experience" / "wrap-fields.md"
    trace.parent.mkdir(parents=True, exist_ok=True)
    trace.write_text("trace body content that is reasonably long\n", encoding="utf-8")
    cp = "agents/alpha/experience/wrap-fields.md"

    # Control: the single-field wrapper is refused for the field still missing.
    refused = _run_wrapper(project_root, "experience-update-field.sh",
                           ["exp-wrap-fields", "category", "chat-session"])
    assert refused.returncode == 1, (refused.stdout, refused.stderr)
    assert "validation_failed" in refused.stdout + refused.stderr
    assert "category" not in _stored(agent_dir, "exp-wrap-fields")

    fields = json.dumps({"category": "chat-session", "content_path": cp,
                         "summary": SUMMARY})
    cp1 = _run_wrapper(project_root, "experience-update-fields.sh",
                       ["exp-wrap-fields", fields])
    assert cp1.returncode == 0, (cp1.stdout, cp1.stderr)
    printed = json.loads(cp1.stdout)
    assert printed["category"] == "chat-session" and printed["content_path"] == cp

    stored = _stored(agent_dir, "exp-wrap-fields")
    assert stored["category"] == "chat-session" and stored["content_path"] == cp
    assert stored["summary"] == SUMMARY
    assert stored["created_at"] == "2026-06-24T10:00:00"
