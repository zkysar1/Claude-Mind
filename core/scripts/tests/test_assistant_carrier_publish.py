""" -- a box where no loop and no worker Body runs publishes an assistant seat's commits.

Every publishing path needed a loop or a worker Body, so a box used only through assistant sessions
kept its commits to itself. `iteration-push.sh --publish-assistant`, run by the Stop hook
assistant-carrier-hook.sh, pushes HEAD to the session's carrier ref when the probe reads the box as
`noloop`. It never fetches, merges, moves HEAD or pushes the shared branch.

Every "published nothing" assertion carries a positive control on the same fixture with the refusing
condition removed (guard-4166), so none can pass on a fixture that could never publish. The hook
tests run the real hook, push script and probe from a copy inside a hermetic box, so the probe's
`noloop` verdict they rest on is computed, not stubbed.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
REPO_ROOT = CORE_SCRIPTS.parents[1]
for _p in (str(CORE_SCRIPTS), str(SCRIPT_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import hook_registry  # noqa: E402
from _bash_helpers import BASH  # noqa: E402
from test_iteration_push_tick_age_floor import (  # noqa: E402
    PUSH_SH, _commit_file, _env, _git, _merges, _must, _origin_main, _out, _pair, _probe, _tip,
)

AGENT = "alpha"
SID = "0a1b2c3d-1111-4222-8333-444455556666"
UNBOUND_SID = "99999999-9999-4999-8999-999999999999"  # a session the box holds no binding for
REF = f"refs/workers/{AGENT}/{SID}"
NOLOOP = "noloop - no loop runs here: 1 agent(s) configured, none RUNNING"
MARKER = "iteration-push-assistant-published"


def _carrier(origin):
    r = _git(origin, "rev-parse", "--verify", "-q", REF)
    return r.stdout.strip() if r.returncode == 0 else ""


def _publish(repo, probe_env, *extra, env_extra=None):
    return subprocess.run(
        [BASH, str(PUSH_SH), "--repo", str(repo), "--publish-assistant", "--strict",
         "--worker-ref-agent", AGENT, "--worker-ref-sid", SID, *extra],
        capture_output=True, text=True, timeout=120,
        env=_env({**probe_env, **(env_extra or {})}))


def _fx(tmp_path):
    """origin, the assistant box (a), a peer (b), and a probe that answers noloop."""
    origin, a, b = _pair(tmp_path)
    probe_env, calls = _probe(tmp_path, NOLOOP)
    return origin, a, b, probe_env, calls


def _assert_publishes(origin, a, probe_env, env_extra=None):
    """The positive control: the same fixture, without the refusing condition, does publish."""
    r = _publish(a, probe_env, env_extra=env_extra)
    assert r.returncode == 0, _out(r)
    assert _carrier(origin) == _tip(a), _out(r)


# --------------------------------------------------------------------------------------------------
# the push mode
# --------------------------------------------------------------------------------------------------


def test_noloop_box_publishes_new_commits_without_moving_anything(tmp_path):
    origin, a, _b, probe_env, calls = _fx(tmp_path)
    main_before = _origin_main(origin)
    _commit_file(a, "work.txt", "w\n", "fix: an assistant-seat commit")
    head = _tip(a)

    r = _publish(a, probe_env)

    assert r.returncode == 0, _out(r)
    assert _carrier(origin) == head, _out(r)
    assert _origin_main(origin) == main_before, "the shared branch was pushed"
    assert _tip(a) == head
    assert _must(a, "status", "--porcelain", "--untracked-files=no") == ""
    assert (a / ".git" / MARKER).read_text(encoding="utf-8").strip() == head
    assert r.stdout == "", "a normal publish surfaces nothing"
    assert "--pusher" in calls.read_text(encoding="utf-8")


def test_publishes_while_behind_and_never_merges(tmp_path):
    origin, a, b, probe_env, _calls = _fx(tmp_path)
    _commit_file(b, "peer.txt", "p\n", "peer commit")
    _must(b, "push", "-q", "origin", "main")
    _must(a, "fetch", "-q", "origin")
    _commit_file(a, "mine.txt", "m\n", "mine")
    head = _tip(a)

    _assert_publishes(origin, a, probe_env)

    assert _tip(a) == head, "HEAD moved"
    assert _merges(a) == "0"


def test_the_same_head_is_published_once_and_a_new_commit_again(tmp_path):
    origin, a, _b, probe_env, calls = _fx(tmp_path)
    _commit_file(a, "one.txt", "1\n", "one")
    _assert_publishes(origin, a, probe_env)
    _must(origin, "update-ref", "-d", REF)  # as if the reducer had consumed and retired it

    r = _publish(a, probe_env)

    assert r.returncode == 0, _out(r)
    assert _carrier(origin) == "", "an already published HEAD was pushed again"
    assert len(calls.read_text(encoding="utf-8").splitlines()) == 1, "an unchanged HEAD asked the probe again"
    _commit_file(a, "two.txt", "2\n", "two")
    _assert_publishes(origin, a, probe_env)


def test_the_bulk_limit_counts_only_what_was_not_published(tmp_path):
    origin, a, _b, probe_env, _calls = _fx(tmp_path)
    limit = {"ITERATION_PUSH_BULK_ALARM": "3"}
    for n in (1, 2):
        _commit_file(a, f"f{n}.txt", "x\n", f"c{n}")
    _assert_publishes(origin, a, probe_env, env_extra=limit)
    for n in (3, 4):
        _commit_file(a, f"f{n}.txt", "x\n", f"c{n}")
    _assert_publishes(origin, a, probe_env, env_extra=limit)  # 2 new, not 4
    published = _carrier(origin)
    for n in (5, 6, 7):
        _commit_file(a, f"f{n}.txt", "x\n", f"c{n}")

    first = _publish(a, probe_env, env_extra=limit)
    again = _publish(a, probe_env, env_extra=limit)

    assert first.stdout == "ASSISTANT-PUBLISH-HELD n=3 limit=3\n", _out(first)
    assert again.stdout == "", "the same HEAD was surfaced twice"
    assert _carrier(origin) == published, "a bulk batch was published"
    _commit_file(a, "f8.txt", "x\n", "c8")
    assert _publish(a, probe_env, env_extra=limit).stdout == "ASSISTANT-PUBLISH-HELD n=4 limit=3\n"


def test_commits_already_on_another_seats_carrier_are_not_counted(tmp_path):
    """Commits a worker Body already published on its own carrier ref are on origin: a box whose
    main holds them must not count them as unpublished and hold (guard-3423's false count)."""
    origin, a, _b, probe_env, _calls = _fx(tmp_path)
    limit = {"ITERATION_PUSH_BULK_ALARM": "3"}
    for n in range(1, 5):
        _commit_file(a, f"w{n}.txt", "x\n", f"worker commit {n}")
    _must(a, "push", "-q", "origin", "HEAD:refs/workers/zeta/0f0e0d0c-2222-4333-8444-555566667777")

    r = _publish(a, probe_env, env_extra=limit)

    assert r.returncode == 0 and r.stdout == "", _out(r)
    assert _carrier(origin) == "", "commits already on origin were published again"
    _commit_file(a, "mine.txt", "m\n", "mine")
    _assert_publishes(origin, a, probe_env, env_extra=limit)  # the one new commit is under the limit


@pytest.mark.parametrize("answer", [
    "pusher - alpha is RUNNING here and no worker Body is, so its own close pushes the shared branch",
    "worker - a worker Body runs here (ab12cd34): its loop publishes a worker ref, never the shared branch",
    "unknown - session ab12cd34 has a body-manifest.yaml that cannot be read",
    "",
], ids=["pusher", "worker", "unknown", "no-answer"])
def test_only_a_noloop_box_publishes(tmp_path, answer):
    origin, a, _b, noloop_env, _calls = _fx(tmp_path)
    refusing, _ = _probe(tmp_path, answer, name="refusing")
    _commit_file(a, "work.txt", "w\n", "work")
    head = _tip(a)

    r = _publish(a, refusing)

    assert r.returncode == 0, _out(r)
    assert _carrier(origin) == "", _out(r)
    assert _tip(a) == head and r.stdout == ""
    _assert_publishes(origin, a, noloop_env)


def test_a_feature_branch_is_never_published(tmp_path):
    origin, a, _b, probe_env, _calls = _fx(tmp_path)
    _must(a, "switch", "-q", "-c", "feature/x")
    _commit_file(a, "wip.txt", "w\n", "wip")

    r = _publish(a, probe_env)

    assert r.returncode == 0 and _carrier(origin) == "", _out(r)
    _must(a, "switch", "-q", "main")
    _commit_file(a, "done.txt", "d\n", "done")
    _assert_publishes(origin, a, probe_env)


def test_an_operation_in_progress_publishes_nothing(tmp_path):
    origin, a, _b, probe_env, _calls = _fx(tmp_path)
    _commit_file(a, "work.txt", "w\n", "work")
    merge_head = a / ".git" / "MERGE_HEAD"
    merge_head.write_text(_tip(a) + "\n", encoding="utf-8")

    r = _publish(a, probe_env)

    assert r.returncode == 0 and _carrier(origin) == "", _out(r)
    merge_head.unlink()
    _assert_publishes(origin, a, probe_env)


def test_merges_of_origin_history_alone_are_not_published(tmp_path):
    origin, a, b, probe_env, _calls = _fx(tmp_path)
    _commit_file(b, "peer.txt", "p\n", "peer commit")
    _must(b, "push", "-q", "origin", "main")
    _must(a, "fetch", "-q", "origin")
    _must(a, "merge", "-q", "--no-ff", "-m", "merge origin", "origin/main")

    r = _publish(a, probe_env)

    assert r.returncode == 0 and _carrier(origin) == "", _out(r)
    _commit_file(a, "mine.txt", "m\n", "mine")
    _assert_publishes(origin, a, probe_env)


def test_a_failed_push_is_surfaced_once_and_leaves_no_marker(tmp_path):
    origin, a, _b, probe_env, _calls = _fx(tmp_path)
    reject = origin / "hooks" / "pre-receive"
    reject.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8", newline="\n")
    reject.chmod(0o755)
    _commit_file(a, "work.txt", "w\n", "work")

    first = _publish(a, probe_env)
    again = _publish(a, probe_env)

    assert first.returncode == 1 and first.stdout == "ASSISTANT-PUBLISH-FAILED n=1\n", _out(first)
    assert again.returncode == 1 and again.stdout == "", _out(again)
    assert not (a / ".git" / MARKER).exists()
    reject.unlink()
    _assert_publishes(origin, a, probe_env)


def test_dry_run_pushes_nothing_and_writes_no_marker(tmp_path):
    origin, a, _b, probe_env, _calls = _fx(tmp_path)
    _commit_file(a, "work.txt", "w\n", "work")

    r = _publish(a, probe_env, "--dry-run")

    assert r.returncode == 0 and _carrier(origin) == "", _out(r)
    assert "would push" in r.stderr
    assert not (a / ".git" / MARKER).exists()
    _assert_publishes(origin, a, probe_env)


def test_a_publish_with_no_agent_says_unbound_once_and_pushes_nothing(tmp_path):
    """: a session whose binding is gone has no agent to name the carrier ref. The publish reports
    that state, once per HEAD, and pushes nothing; with the agent named, the same box publishes."""
    origin, a, _b, probe_env, calls = _fx(tmp_path)
    _commit_file(a, "work.txt", "w\n", "work")

    first = _publish(a, probe_env, "--worker-ref-agent", "")
    again = _publish(a, probe_env, "--worker-ref-agent", "")

    assert first.returncode == 1 and first.stdout == "ASSISTANT-PUBLISH-UNBOUND n=1\n", _out(first)
    assert again.returncode == 1 and again.stdout == "", _out(again)
    assert _carrier(origin) == "" and not (a / ".git" / MARKER).exists(), _out(first)
    assert "--pusher" in calls.read_text(encoding="utf-8"), "the box was not asked whether a loop runs"
    assert "no agent to name the carrier ref" in (a / ".git" / "iteration-push.log").read_text(encoding="utf-8")
    _commit_file(a, "more.txt", "m\n", "more")
    assert _publish(a, probe_env, "--worker-ref-agent", "").stdout == "ASSISTANT-PUBLISH-UNBOUND n=2\n"
    _assert_publishes(origin, a, probe_env)


def test_a_bulk_batch_with_no_agent_reads_unbound_not_held(tmp_path):
    """The bulk hold tells a person to review a batch and then push it; with no agent there is no push to hold."""
    origin, a, _b, probe_env, _calls = _fx(tmp_path)
    limit = {"ITERATION_PUSH_BULK_ALARM": "1"}
    _commit_file(a, "work.txt", "w\n", "work")

    unbound = _publish(a, probe_env, "--worker-ref-agent", "", env_extra=limit)
    held = _publish(a, probe_env, env_extra=limit)  # control: with the agent named, the same batch is held

    assert unbound.stdout == "ASSISTANT-PUBLISH-UNBOUND n=1\n", _out(unbound)
    assert held.stdout == "ASSISTANT-PUBLISH-HELD n=1 limit=1\n", _out(held)
    assert _carrier(origin) == ""


def test_a_publish_with_no_agent_stays_silent_where_a_loop_runs(tmp_path):
    origin, a, _b, noloop_env, _calls = _fx(tmp_path)
    refusing, _ = _probe(
        tmp_path,
        "pusher - alpha is RUNNING here and no worker Body is, so its own close pushes the shared branch",
        name="refusing",
    )
    _commit_file(a, "work.txt", "w\n", "work")

    r = _publish(a, refusing, "--worker-ref-agent", "")

    assert r.returncode == 0 and r.stdout == "", _out(r)
    control = _publish(a, noloop_env, "--worker-ref-agent", "")
    assert control.stdout == "ASSISTANT-PUBLISH-UNBOUND n=1\n", _out(control)
    assert _carrier(origin) == ""


# --------------------------------------------------------------------------------------------------
# the hook, end to end, with the real probe
# --------------------------------------------------------------------------------------------------


def _box(tmp_path, *, mode="assistant", state="IDLE"):
    """A hermetic assistant box: the pair's clone with its own copy of core/scripts and one agent
    bound to SID. pull-signal-set.sh is left out: it writes to a world store."""
    origin, a, _b = _pair(tmp_path, "box")
    scripts = a / "core" / "scripts"
    scripts.mkdir(parents=True)
    for p in CORE_SCRIPTS.iterdir():
        if p.is_file() and p.suffix in (".sh", ".py") and p.name != "pull-signal-set.sh":
            shutil.copy2(p, scripts / p.name)
    world, meta = tmp_path / "world", tmp_path / "meta"
    world.mkdir()
    meta.mkdir()
    agent = a / "agents" / AGENT
    (agent / "session").mkdir(parents=True)
    (agent / "sessions" / SID).mkdir(parents=True)
    (agent / "local-paths.conf").write_text(
        f"WORLD_PATH={world.as_posix()}\nMETA_PATH={meta.as_posix()}\n", encoding="utf-8", newline="\n")
    (agent / "session" / "agent-state").write_text(state + "\n", encoding="utf-8")
    (agent / "session" / "agent-mode").write_text(mode + "\n", encoding="utf-8")
    (agent / "sessions" / SID / "binding.yaml").write_text(
        f"session_id: {SID}\nagent: {AGENT}\nmode: {mode}\nstarted_at: '2026-01-01T00:00:00'\n"
        "started_by: claude-code\n", encoding="utf-8", newline="\n")
    return origin, a


def _hook_env(extra=None):
    env = {k: v for k, v in _env().items()
           if not k.startswith(("MIND_", "WORLD_", "META_")) and k not in ("PROJECT_ROOT", "HOOK_STDIN_TIMEOUT_S")}
    env["STORAGE_BACKEND"] = "local"
    env.update(extra or {})
    return env


def _hook(box, payload, env_extra=None):
    return subprocess.run([BASH, str(box / "core" / "scripts" / "assistant-carrier-hook.sh")],
                          input=payload, capture_output=True, text=True, timeout=90,
                          cwd=str(box), env=_hook_env(env_extra))


def _stop_payload(sid=SID):
    # A message that quotes the key comes first: only the event's own session_id may be read.
    return json.dumps({"last_assistant_message": 'I saw "session_id": "ffffffff-0000-4000-8000-000000000000"',
                       "session_id": sid, "hook_event_name": "Stop", "stop_hook_active": False})


def _real_pusher_verdict(box):
    r = subprocess.run([sys.executable, str(box / "core" / "scripts" / "tick_claim_probe.py"),
                        "--repo", str(box), "--pusher"], capture_output=True, text=True, timeout=60,
                       env=_hook_env())
    return r.stdout.split(" ", 1)[0]


def test_the_hook_publishes_from_a_box_whose_pusher_verdict_is_noloop(tmp_path):
    origin, box = _box(tmp_path)
    assert _real_pusher_verdict(box) == "noloop"
    main_before = _origin_main(origin)
    _commit_file(box, "work.txt", "w\n", "fix: an assistant-seat commit")
    head = _tip(box)

    r = _hook(box, _stop_payload())

    assert r.returncode == 0 and r.stdout == "", _out(r)
    log = (box / ".git" / "iteration-push.log").read_text(encoding="utf-8")
    assert _carrier(origin) == head, log + r.stderr
    assert _origin_main(origin) == main_before and _tip(box) == head
    assert "assistant-publish: 1 unpublished commit(s)" in log


@pytest.mark.parametrize("mode,state,verdict", [
    ("assistant", "RUNNING", "pusher"),   # an observer seat beside a running loop
    ("reader", "IDLE", "noloop"),
    ("autonomous", "IDLE", "noloop"),
], ids=["loop-runs-here", "reader-mode", "autonomous-mode"])
def test_the_hook_publishes_nothing_outside_an_assistant_noloop_box(tmp_path, mode, state, verdict):
    origin, box = _box(tmp_path, mode=mode, state=state)
    assert _real_pusher_verdict(box) == verdict
    _commit_file(box, "work.txt", "w\n", "work")

    r = _hook(box, _stop_payload())

    assert r.returncode == 0 and r.stdout == "", _out(r)
    assert _carrier(origin) == "", _out(r)
    (box / "agents" / AGENT / "session" / "agent-mode").write_text("assistant\n", encoding="utf-8")
    (box / "agents" / AGENT / "session" / "agent-state").write_text("IDLE\n", encoding="utf-8")
    control = _hook(box, _stop_payload())
    assert _carrier(origin) == _tip(box), _out(control)


def _land(box, mode):
    """Make SID a session its worker /stop landed in `mode`: a forked working memory beside a binding of that mode
    (the rule is _session_binding.landed_mode_in). A mode outside reader and assistant is a Body that has not stopped."""
    sdir = box / "agents" / AGENT / "sessions" / SID
    (sdir / "working-memory.yaml").write_text("slots: {}\n", encoding="utf-8", newline="\n")
    (sdir / "binding.yaml").write_text(
        f"session_id: {SID}\nagent: {AGENT}\nmode: {mode}\nstarted_at: '2026-01-01T00:00:00'\n"
        "started_by: worker-stop\n", encoding="utf-8", newline="\n")


@pytest.mark.parametrize("agent_wide,own,publishes", [
    ("autonomous", "assistant", True),    # the box's file still names the mode the worker ran in
    ("assistant", "reader", False),       # landed by /stop --reader: a reader writes nothing
    ("autonomous", "autonomous", False),  # a worker Body that has not stopped: its close publishes for it
], ids=["landed-assistant", "landed-reader", "worker-not-landed"])
def test_a_session_its_worker_stop_landed_is_judged_by_its_own_mode(tmp_path, agent_wide, own, publishes):
    """A worker /stop lands its session by writing that session's binding and never the agent-wide agent-mode file,
    which belongs to the box (g-378-18674). Read from that file alone, a landed assistant session on a box where it
    still said autonomous published nothing at any turn end: no loop runs there and its worker Body is closed
    (measured 2026-12-14: one unpublished commit, the hook pushed nothing, the same publish run directly pushed it)."""
    origin, box = _box(tmp_path, mode=agent_wide)
    _land(box, own)
    assert _real_pusher_verdict(box) == "noloop"
    _commit_file(box, "work.txt", "w\n", "work")

    r = _hook(box, _stop_payload())

    assert r.returncode == 0 and r.stdout == "", _out(r)
    if publishes:
        assert _carrier(origin) == _tip(box), _out(r)
        return
    assert _carrier(origin) == "", _out(r)
    _land(box, "assistant")
    control = _hook(box, _stop_payload())
    assert _carrier(origin) == _tip(box), _out(control)


@pytest.mark.parametrize("payload", [
    "not json",
    "",
    json.dumps({"hook_event_name": "Stop"}),
], ids=["garbage", "empty", "no-session-id"])
def test_the_hook_fails_open_and_silent_without_a_session_id(tmp_path, payload):
    origin, box = _box(tmp_path)
    _commit_file(box, "work.txt", "w\n", "work")

    r = _hook(box, payload)

    assert r.returncode == 0 and r.stdout == "", _out(r)
    assert _carrier(origin) == "", _out(r)
    control = _hook(box, _stop_payload())
    assert _carrier(origin) == _tip(box), _out(control)


def _unbound(box, **env):
    r = _hook(box, _stop_payload(UNBOUND_SID), env_extra=env or None)
    assert r.returncode == 0, _out(r)
    return r


def _told(r):
    """The text of the one systemMessage an unbound session's hook printed."""
    assert r.stdout.count("\n") == 1, _out(r)
    message = json.loads(r.stdout)
    assert list(message) == ["systemMessage"], "a Stop hook must not decide whether the turn ends"
    return message["systemMessage"]


def test_a_session_with_no_binding_is_told_once_per_head_what_to_publish_by_hand(tmp_path):
    """: a resumed idle session swept its own binding and ended every turn in silence, because the
    hook's first exit is the binding check, while its commits stayed on the box. It now says so, once per HEAD,
    and names the push to run by hand. The box has no loop, as the incident's box had none."""
    origin, box = _box(tmp_path)
    assert _real_pusher_verdict(box) == "noloop"
    _commit_file(box, "work.txt", "w\n", "work")

    first = _unbound(box)
    again = _unbound(box)
    _commit_file(box, "more.txt", "m\n", "more")
    later = _unbound(box)

    text = _told(first)
    assert f"git push origin HEAD:refs/workers/AGENT_NAME/{UNBOUND_SID}" in text, text
    assert text.startswith("[assistant-carrier] ") and "1 unpushed commit(s)" in text, text
    assert again.stdout == "", "the same HEAD was surfaced twice"
    assert "2 unpushed commit(s)" in _told(later)
    assert _carrier(origin) == "", "an unbound session published"
    control = _hook(box, _stop_payload())  # the bound session on the same box still publishes
    assert _carrier(origin) == _tip(box), _out(control)


def test_a_session_with_no_binding_stays_silent_when_nothing_is_unpushed(tmp_path):
    origin, box = _box(tmp_path)

    r = _unbound(box)

    assert r.stdout == "" and _carrier(origin) == "", _out(r)
    _commit_file(box, "work.txt", "w\n", "work")
    # control: a commit at stake is reported
    assert "git push origin HEAD:refs/workers/AGENT_NAME/" in _told(_unbound(box))


def test_a_session_with_no_binding_stays_silent_where_a_loop_runs(tmp_path):
    origin, box = _box(tmp_path, state="RUNNING")
    assert _real_pusher_verdict(box) == "pusher"
    _commit_file(box, "work.txt", "w\n", "work")

    r = _unbound(box)

    assert r.stdout == "" and _carrier(origin) == "", _out(r)
    (box / "agents" / AGENT / "session" / "agent-state").write_text("IDLE\n", encoding="utf-8")
    assert "git push origin HEAD:refs/workers/AGENT_NAME/" in _told(_unbound(box))  # control: the same box with no loop


def test_the_hooks_pull_flag_write_is_marked_as_the_session_and_passes_the_write_guard(tmp_path):
    """A Stop hook carries CLAUDECODE and no MIND_SID (guard-7726), so subagent-write-guard refused the
    pull-flag write the carrier push makes as a researcher subagent, on every publish (one fleet
    box, 2026-11-30). The writer is a stub here that records the session id it received and the real
    guard's verdict for its environment."""
    origin, box = _box(tmp_path)
    seen = box / "pull-env.txt"
    stub = box / "core" / "scripts" / "pull-signal-set.sh"
    stub.write_text(
        "#!/usr/bin/env bash\n"
        f'printf "sid=%s\\n" "${{MIND_SID:-}}" > "{seen.as_posix()}"\n'
        'env -u PYTEST_CURRENT_TEST "$STUB_PY" "$(dirname "$0")/subagent-write-guard.py" '
        '"$(dirname "$0")/aspirations-update-goal.sh" 2>/dev/null\n'
        f'printf "guard_rc=%s\\n" "$?" >> "{seen.as_posix()}"\n'
        "echo 'SET (stub)'\n", encoding="utf-8", newline="\n")
    stub.chmod(0o755)
    _commit_file(box, "work.txt", "w\n", "fix: an assistant-seat commit")

    r = _hook(box, _stop_payload(), env_extra={"CLAUDECODE": "1", "STUB_PY": sys.executable})

    assert r.returncode == 0 and r.stdout == "", _out(r)
    log = (box / ".git" / "iteration-push.log").read_text(encoding="utf-8")
    assert _carrier(origin) == _tip(box), log
    assert "pull: SET (stub)" in log, log
    assert seen.read_text(encoding="utf-8").splitlines() == [f"sid={SID}", "guard_rc=0"], log


def test_a_held_batch_reaches_the_person_as_one_system_message(tmp_path):
    origin, box = _box(tmp_path)
    _commit_file(box, "work.txt", "w\n", "work")

    r = _hook(box, _stop_payload(), env_extra={"ITERATION_PUSH_BULK_ALARM": "1"})

    assert r.returncode == 0, _out(r)
    message = json.loads(r.stdout)
    assert list(message) == ["systemMessage"], "a Stop hook must not decide whether the turn ends"
    assert f"git push origin HEAD:{REF}" in message["systemMessage"]
    assert _carrier(origin) == ""


def test_a_failed_push_reaches_the_person_as_one_system_message(tmp_path):
    origin, box = _box(tmp_path)
    reject = origin / "hooks" / "pre-receive"
    reject.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8", newline="\n")
    reject.chmod(0o755)
    _commit_file(box, "work.txt", "w\n", "work")

    r = _hook(box, _stop_payload())

    assert r.returncode == 0, _out(r)
    message = json.loads(r.stdout)
    assert list(message) == ["systemMessage"]
    assert "could not be published" in message["systemMessage"]


# --------------------------------------------------------------------------------------------------
# wiring
# --------------------------------------------------------------------------------------------------


def test_the_stop_event_runs_the_hook_beside_the_loop_gate():
    settings = hook_registry.effective_settings(
        json.loads((REPO_ROOT / ".claude" / "settings.json").read_text(encoding="utf-8")))
    stop = [h for group in settings["hooks"]["Stop"] for h in group["hooks"]]
    mine = [h for h in stop if h["command"].endswith("assistant-carrier-hook.sh")]
    assert len(mine) == 1 and mine[0]["timeout"] >= 30, stop
    # The loop gate's own timeout test selects entries by this substring; this hook must not match it.
    assert "stop-hook.sh" not in mine[0]["command"]
    assert any(h["command"].endswith("/stop-hook.sh") for h in stop), "the loop gate must stay wired"
