"""P7 review (2026-12-01): the files an owner-ask cite reads have one writer each, never a
tool, and path-resolution-hook refuses a Write, Edit or MultiEdit to any of them
(_owner_proof_paths.write_refusal). bash-store-write-guard's half is pinned in
test_bash_store_write_guard.py.

BOTH DIRECTIONS ARE PINNED (rb-8987): what the gate refuses, and what it must still admit.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

CORE_SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(CORE_SCRIPTS))
import _owner_prompt  # noqa: E402
import _owner_proof_paths as opp  # noqa: E402
import booked_run  # noqa: E402
import inbound_drain  # noqa: E402

HOOK_PY = CORE_SCRIPTS / "path-resolution-hook.py"
# A root with no tmp, temp or scratch segment: a goal store's or prompt log's name under one
# of those is a scratch copy, and pytest's tmp_path sits under one on every platform.
PLAIN = "C:/p7-proof/repo" if os.name == "nt" else "/srv/p7-proof/repo"


def test_the_names_are_their_writers_own():
    assert opp.BOOKING_RELPATH == booked_run.BOOKING_RELPATH.as_posix()
    assert opp.BOOKING_ENV == booked_run.BOOKING_ENV
    assert opp.SPOOL_ROOT_ENV == inbound_drain.SPOOL_ROOT_ENV
    assert set(opp.SPOOL_LANES) == {
        inbound_drain.INBOUND, inbound_drain.PROCESSING, inbound_drain.PROCESSED,
        inbound_drain.REJECTED, inbound_drain.FAILED, inbound_drain.QUARANTINE}
    assert opp.PROMPT_LOG == _owner_prompt.LOG_NAME


@pytest.mark.parametrize("rel", ["agents/alpha/aspirations.jsonl", "world/aspirations-archive.jsonl",
                                 "agents/alpha/sessions/s1/owner-prompts.jsonl"])
def test_a_goal_store_or_prompt_log_is_refused_by_name_outside_scratch(rel):
    assert opp.write_refusal(f"{PLAIN}/{rel}", project_root=PLAIN, env={})
    scratch = f"{PLAIN}/agents/alpha/temp/scratch/s1/{Path(rel).name}"
    assert opp.write_refusal(scratch, project_root=PLAIN, env={}) is None


def test_the_booking_file_is_refused_where_the_tick_reads_it(tmp_path):
    root = tmp_path / "repo"
    assert opp.write_refusal(root / "booking" / "booking.json", project_root=root, env={})
    elsewhere = tmp_path / "elsewhere" / "b.json"
    assert opp.write_refusal(elsewhere, project_root=root, env={}) is None
    assert opp.write_refusal(elsewhere, project_root=root, env={opp.BOOKING_ENV: str(elsewhere)})
    assert opp.write_refusal(root / "x" / "booking.json", project_root=root, env={}) is None


def test_everything_under_the_spool_root_is_refused_and_nothing_beside_it(tmp_path):
    root = tmp_path / "repo"
    spool = tmp_path / "spool root"
    env = {opp.SPOOL_ROOT_ENV: str(spool)}
    for lane in opp.SPOOL_LANES:
        assert opp.write_refusal(spool / "env-1" / lane / "2026-r.json", project_root=root, env=env), lane
    assert opp.write_refusal(spool / "env-1" / "inbound" / ".tmp-1.json", project_root=root, env=env)
    beside = tmp_path / "spool root2" / "env-1" / "inbound" / "r.json"
    assert opp.write_refusal(beside, project_root=root, env=env) is None
    assert opp.write_refusal(spool / "env-1" / "inbound" / "r.json", project_root=root, env={}) is None


def test_a_spool_root_that_holds_the_project_is_a_misconfiguration_and_stands_aside(tmp_path):
    root = tmp_path / "repo"
    env = {opp.SPOOL_ROOT_ENV: str(tmp_path)}
    assert opp.write_refusal(root / "core" / "x.py", project_root=root, env=env) is None


def test_the_spool_root_is_read_from_env_local_when_the_environment_has_none(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    (root / ".env.local").write_text('OTHER=1\nexport INBOUND_SPOOL_ROOT="/srv/spool"\n',
                                     encoding="utf-8")
    assert opp.spool_root(root, env={}) == Path("/srv/spool")
    assert opp.spool_root(root, env={opp.SPOOL_ROOT_ENV: "/elsewhere"}) == Path("/elsewhere")
    assert opp.spool_root(tmp_path / "none", env={}) is None


def invoke_hook(file_path, env_extra, tool_name="Write"):
    env = {k: v for k, v in os.environ.items()
           if k not in ("MIND_AGENT", opp.SPOOL_ROOT_ENV, opp.BOOKING_ENV)}
    env.update(env_extra)
    payload = json.dumps({"tool_name": tool_name, "session_id": "p7-proof-test",
                          "tool_input": {"file_path": str(file_path), "content": "{}"}})
    r = subprocess.run([sys.executable, str(HOOK_PY)], input=payload, capture_output=True,
                       text=True, env=env, timeout=60)
    if not r.stdout.strip():
        return "approve", ""
    hs = json.loads(r.stdout).get("hookSpecificOutput", {})
    return hs.get("permissionDecision", "approve"), hs.get("permissionDecisionReason", "")


def test_the_write_hook_refuses_each_proof_file_and_admits_its_neighbours(tmp_path):
    root = tmp_path / "repo"
    (root / "core").mkdir(parents=True)
    spool = tmp_path / "spool"
    env = {"PROJECT_ROOT": str(root), opp.SPOOL_ROOT_ENV: str(spool)}
    for target in (root / "booking" / "booking.json", spool / "env-1" / "processed" / "r.json",
                   f"{PLAIN}/agents/alpha/aspirations.jsonl",
                   f"{PLAIN}/agents/alpha/sessions/s1/owner-prompts.jsonl"):
        for tool in ("Write", "Edit", "MultiEdit"):
            decision, reason = invoke_hook(target, env, tool)
            assert decision == "deny" and "(P7)" in reason, (target, tool, reason)
    for neighbour in (root / "core" / "notes.md", tmp_path / "spool-beside" / "r.json",
                      root / "x" / "booking.json"):
        assert invoke_hook(neighbour, env)[0] == "approve", neighbour
