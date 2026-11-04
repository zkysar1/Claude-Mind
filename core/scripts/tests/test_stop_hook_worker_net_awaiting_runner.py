"""A worker Body that yielded behind a registered wait is ALLOWed at turn-end ().

WHAT THIS PINS
--------------
The worker-net branch of stop-hook.sh exits before Gate 2.6 (the reducer's
``has-pending`` valve) is reachable, so a worker mid-unit behind a run longer than
the 600 s Bash cap could answer each turn-end only with another tool call: it
busy-spun. The ``elif`` after the park/closed valves ALLOWs when BOTH hold:

(1) a LIVE ``external-wait-sleep`` job is registered for THIS sid
    (``background-jobs.sh has-pending --body-sid <sid> --types external-wait-sleep``);
(2) this sid holds a non-terminal claim
    (``loop_exhaustion_fence.py --claim-held --sid <sid>``).

Everything else keeps today's BLOCK. Each control varies ONE artifact from the
positive fixture, so a failure localises to the condition it names: no job,
another Body's job, another job type, a dead pid, another Body's claim, a
terminal claim record, and a claim store that cannot answer. The valve prints no
payload: the closed valve's ``wakeup.cancel`` and the park valve's ``wakeup``
would each change the deadman net, and this Body is mid-unit.

HARNESS REUSE from test_stop_hook_in_flight_integration (same tmp PROJECT_ROOT,
daemon fixture and production shape: MIND_SID / MIND_AGENT scrubbed,
guard-1742). ``_drive`` builds its root at ``<tmp>/hookroot`` before calling
``mutate``, so ``mutate`` is where a test registers the job and edits the hook.
"""
from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys

import pytest
import yaml

SCRIPTS = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))

import loop_exhaustion_fence as lef  # noqa: E402
from test_stop_hook_in_flight_integration import (  # noqa: E402
    AGENT,
    BODY_SID,
    GOAL,
    _blocked,
    _drive,
    _hook_log,
)

OTHER_SID = "some-other-body-sid"
VALVE = f"ALLOW gate=worker-net-awaiting-runner sid={BODY_SID} agent={AGENT}"

# The valve's two conditions, verbatim. The mutation proofs below remove exactly
# these pieces, so they and the positive tests cannot drift apart.
JOB_CLAUSE = ('MIND_AGENT="$HOOK_AGENT" bash \\\n'
              '                "$CORE_ROOT/scripts/background-jobs.sh" \\\n'
              '                has-pending --body-sid "$HOOK_SID" --types external-wait-sleep >/dev/null 2>&1 \\\n'
              '             && ')
CLAIM_CLAUSE = ('MIND_AGENT="$HOOK_AGENT" $PY "$CORE_ROOT/scripts/loop_exhaustion_fence.py" \\\n'
                '                --claim-held --sid "$HOOK_SID" >/dev/null 2>>"$LOG"; then')


def _job(**over) -> dict:
    """A job that cmd_has_pending counts: owner_sid matches, the type is on the
    allowlist, the PID is ALIVE (this pytest process) and a completion mechanism
    is registered (guard-1619: a dead pid registers fine and still returns rc=1)."""
    job = {"job_id": "fixture-job", "type": "external-wait-sleep", "pid": os.getpid(),
           "owner_sid": BODY_SID, "monitor_goal_id": "g-115-8152-fixture",
           "started_at": "2026-11-04T04:00:00"}
    job.update(over)
    return job


def _dead_pid() -> int:
    """The pid of a child that has already exited and been reaped."""
    child = subprocess.Popen([sys.executable, "-c", "pass"])
    child.wait()
    return child.pid


def _edit(*pairs):
    """A hook-source edit; each needle must occur exactly once, so a moved valve
    fails loudly instead of leaving a proof that mutates nothing."""
    def edit(src: str) -> str:
        for needle, repl in pairs:
            assert src.count(needle) == 1, (
                f"expected exactly 1 occurrence of {needle!r}; the valve moved, update this proof")
            src = src.replace(needle, repl)
        return src
    return edit


def _stage(tmp_path, jobs=None, edit=None, world_edit=None, root_edit=None):
    """A `mutate` for _drive: register the jobs in the root it just built, then
    optionally edit the world, the root and the hook source."""
    def mutate(src: str) -> str:
        root = tmp_path / "hookroot"
        assert (root / "core" / "scripts" / "stop-hook.sh").is_file(), (
            "_drive no longer builds its root at <tmp>/hookroot")
        if jobs is not None:
            (root / "agents" / AGENT / "session" / "background-jobs.yaml").write_text(
                yaml.safe_dump({"jobs": jobs}), encoding="utf-8")
        if world_edit is not None:
            world_edit(tmp_path / "world")
        if root_edit is not None:
            root_edit(root)
        return edit(src) if edit else src
    return mutate


def _run(tmp_path, jobs, *, runner_file=False, claimed_by_sid=BODY_SID,
         edit=None, world_edit=None, root_edit=None, **drive):
    """The production shape by default: no local runner file, env scrubbed."""
    proc, _shard, root = _drive(tmp_path, closing=False, scrub_env=True,
                                runner_file=runner_file, claimed_by_sid=claimed_by_sid,
                                mutate=_stage(tmp_path, jobs, edit, world_edit, root_edit),
                                **drive)
    assert proc.returncode == 0, f"hook must fail-open: {proc.stderr[-2000:]}"
    return proc, root


def _assert_allowed(proc, root):
    log = _hook_log(root)
    assert not _blocked(proc), (
        f"a claim holder behind a registered wait was BLOCKED.\nstdout:\n{proc.stdout}\nlog:\n{log}")
    assert VALVE in log, f"the ALLOW was not logged as the awaiting-runner valve; log:\n{log}"
    assert "BLOCK" not in log, f"a BLOCK was logged beside the ALLOW; log:\n{log}"
    assert "wakeup" not in proc.stdout, (
        f"the valve touched the deadman net (arm or cancel) while the Body is mid-unit:\n{proc.stdout}")


def _assert_blocked(proc, root):
    log = _hook_log(root)
    assert _blocked(proc), (
        f"the turn-end was ALLOWED without a live wait and a held claim.\nstdout:\n{proc.stdout}\nlog:\n{log}")
    assert f" BLOCK gate=worker-net sid={BODY_SID} agent={AGENT} " in log, (
        f"the BLOCK was not logged as the worker net; log:\n{log}")
    assert "awaiting-runner" not in log, f"the valve fired on a control; log:\n{log}"


# ── the valve ────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("runner_file", [False, True])
def test_a_claim_holder_behind_a_registered_wait_is_allowed(tmp_path, runner_file):
    """False is the cross-box production shape (no local runner); True is a Body
    beside a same-box reducer. The valve sits inside the per-Body branch, so both
    reach it."""
    proc, root = _run(tmp_path, [_job()], runner_file=runner_file)
    _assert_allowed(proc, root)


# ── the controls: one artifact varied from the positive fixture each ─────────

@pytest.mark.parametrize("jobs", [None, []], ids=["no-job-file", "empty-job-list"])
def test_a_claim_holder_with_nothing_registered_is_blocked(tmp_path, jobs):
    """The text-death shape the net exists for: a claim held and no wait to come
    back from. This is the case a widened valve would end quietly."""
    proc, root = _run(tmp_path, jobs)
    _assert_blocked(proc, root)


JOB_CONTROLS = {
    "another-bodys-job": lambda: _job(owner_sid=OTHER_SID),
    "another-job-type": lambda: _job(type="processor"),
    "dead-pid": lambda: _job(pid=_dead_pid()),
}


@pytest.mark.parametrize("which", sorted(JOB_CONTROLS))
def test_a_job_that_is_not_this_bodys_live_wait_keeps_the_block(tmp_path, which):
    proc, root = _run(tmp_path, [JOB_CONTROLS[which]()])
    _assert_blocked(proc, root)


def test_a_registered_wait_without_a_claim_keeps_the_block(tmp_path):
    """Someone else holds the goal, so this Body has no claim of its own: the valve
    stays shut and the turn-end is still BLOCKed, logged as gate=worker-net."""
    proc, root = _run(tmp_path, [_job()], claimed_by_sid=OTHER_SID)
    _assert_blocked(proc, root)


def test_a_terminal_claim_record_does_not_count_as_a_claim(tmp_path):
    """A unit that just closed leaves no claim to wait on; a leftover registered
    wait must not buy the Body a quiet end instead of its Phase 5 re-entry."""
    def complete(world):
        path = world / "aspirations.jsonl"
        asp = json.loads(path.read_text(encoding="utf-8"))
        assert [g["id"] for g in asp["goals"]] == [GOAL], "the fixture world changed"
        asp["goals"][0]["status"] = "completed"
        path.write_text(json.dumps(asp) + "\n", encoding="utf-8")

    proc, root = _run(tmp_path, [_job()], world_edit=complete)
    _assert_blocked(proc, root)


def test_a_claim_store_that_cannot_answer_keeps_the_block(tmp_path):
    """No aspiration store: the daemon refuses the query, claim_held is None, and
    the valve fails closed (the same input the worker fence holds on)."""
    proc, root = _run(tmp_path, [_job()],
                      world_edit=lambda world: (world / "aspirations.jsonl").unlink())
    _assert_blocked(proc, root)


def test_the_claim_check_names_the_bodys_agent(tmp_path):
    """The daemon picks the agent queue from the X-Mind-Agent header that _rt
    derives from MIND_AGENT (core/scripts/_rt.py), and the hook does not export
    it until Gate 0 (guard-1742), so the claim check must name it. The real chain
    cannot show this: the fixture root holds ONE agent, so the first-agent
    fallback picks the right one anyway. This stand-in answers the way the
    daemon does -- by the agent the CALLER named -- and a call that does not
    name it reads as holding nothing."""
    stub = ("#!/usr/bin/env bash\n"
            f'if [ "${{MIND_AGENT:-}}" = "{AGENT}" ]; then\n'
            f'  printf \'[{{"id":"g-1","claimed_by_sid":"{BODY_SID}","status":"in-progress"}}]\\n\'\n'
            "else\n"
            "  printf '[]\\n'\n"
            "fi\n")

    def stand_in(root):
        (root / "core" / "scripts" / "aspirations-query.sh").write_text(stub, encoding="utf-8")

    proc, root = _run(tmp_path, [_job()], root_edit=stand_in)
    _assert_allowed(proc, root)


@pytest.mark.parametrize("body_state,gate", [
    ("parked", "worker-net-body-parked"),
    ("closed-pending-merge", "worker-net-body-closed"),
])
def test_the_park_and_closed_valves_keep_precedence(tmp_path, body_state, gate):
    """Both print a wakeup payload (arm / cancel) that the awaiting-runner valve
    does not, so a Body whose manifest says parked or closed must reach them even
    with a live wait and a held claim."""
    proc, root = _run(tmp_path, [_job()], body_state=body_state)
    log = _hook_log(root)
    assert f"ALLOW gate={gate} " in log, f"the {gate} valve did not fire; log:\n{log}"
    assert "awaiting-runner" not in log, f"the new valve shadowed {gate}; log:\n{log}"


# ── mutation proofs: each condition is what stops its control ────────────────

def test_mutation_neutralizing_the_valve_turns_the_positive_red(tmp_path):
    """`false && <claim clause>` changes only the predicate; the block stays
    syntactically intact under `set -u`."""
    proc, _root = _run(tmp_path, [_job()], edit=_edit((JOB_CLAUSE, "false && ")))
    assert _blocked(proc), (
        "the turn-end was ALLOWED with the valve neutralized -- something ELSE is "
        f"allowing it, so the positive test is not testing this branch.\nstdout:\n{proc.stdout}")


def test_mutation_dropping_the_job_clause_turns_the_no_job_control_red(tmp_path):
    proc, _root = _run(tmp_path, None, edit=_edit((JOB_CLAUSE, "")))
    assert not _blocked(proc), (
        "the turn-end was still BLOCKED with no job condition -- the no-job control "
        f"is passing for some other reason.\nstdout:\n{proc.stdout}")


def test_mutation_dropping_the_claim_clause_turns_the_claimless_control_red(tmp_path):
    proc, _root = _run(tmp_path, [_job()], claimed_by_sid=OTHER_SID,
                       edit=_edit((' \\\n             && ' + CLAIM_CLAUSE, "; then")))
    assert not _blocked(proc), (
        "the turn-end was still BLOCKED with no claim condition -- the claimless "
        f"control is passing for some other reason.\nstdout:\n{proc.stdout}")


def test_mutation_an_always_alive_pid_turns_the_dead_pid_control_red(tmp_path):
    """The liveness filter belongs to has-pending, not to the hook, so this proof
    edits its copy in the tmp root: with the check neutralized, a job whose pid is
    gone must start buying the silent turn-end the control says it cannot."""
    def immortal(root):
        path = root / "core" / "scripts" / "background-jobs.py"
        src = path.read_text(encoding="utf-8")
        needle = 'if not pid_alive(job.get("pid")):'
        at = src.rfind(needle)  # cmd_has_pending is the last user of the check
        assert at > src.index("def cmd_has_pending"), "the liveness check moved; update this proof"
        path.write_text(src[:at] + "if False:" + src[at + len(needle):], encoding="utf-8")

    proc, _root = _run(tmp_path, [_job(pid=_dead_pid())], root_edit=immortal)
    assert not _blocked(proc), (
        "the turn-end was still BLOCKED with the liveness check neutralized -- the "
        f"dead-pid control is passing for some other reason.\nstdout:\n{proc.stdout}")


# ── the --claim-held flag: exit 0 only on a positive answer ──────────────────

@pytest.mark.parametrize("rows,rc,verdict", [
    ([{"claimed_by_sid": BODY_SID, "status": "in-progress"}], 0, True),
    ([{"claimed_by_sid": BODY_SID, "status": "completed"}], 1, False),
    ([], 1, False),
    (None, 1, None),
    ([{"claimed_by_sid": OTHER_SID, "status": "in-progress"}], 1, None),
], ids=["held", "terminal", "nobody-holds", "unreadable", "foreign-row"])
def test_claim_held_flag_exits_zero_only_on_a_held_claim(monkeypatch, capsys, rows, rc, verdict):
    calls = []
    monkeypatch.setattr(lef, "_query_goals",
                        lambda field, value, timeout=20: calls.append((field, value)) or rows)
    assert lef.main(["--claim-held", "--sid", BODY_SID]) == rc
    assert json.loads(capsys.readouterr().out) == {"claim_held": verdict}
    assert calls == [("claimed_by_sid", BODY_SID)], "the flag must ask the claim store once, by sid"


def test_claim_held_flag_without_a_sid_asks_nothing_and_fails_closed(monkeypatch, capsys):
    monkeypatch.setattr(lef, "_query_goals",
                        lambda *a, **k: pytest.fail("queried the claim store with no sid"))
    assert lef.main(["--claim-held", "--sid", ""]) == 1
    assert json.loads(capsys.readouterr().out) == {"claim_held": None}
