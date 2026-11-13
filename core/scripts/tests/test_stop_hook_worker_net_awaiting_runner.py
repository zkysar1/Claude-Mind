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

import inspect
import json
import os
import pathlib
import subprocess
import sys

import pytest
import yaml

SCRIPTS = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))

import hook_registry  # noqa: E402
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
    # An answer (even `[]`) is asked for once; only a read that got NO answer is asked
    # for again (), so an unreadable store costs exactly two asks.
    asks = 2 if rows is None else 1
    assert calls == [("claimed_by_sid", BODY_SID)] * asks, "the flag must ask the claim store by sid"


def test_claim_held_flag_without_a_sid_asks_nothing_and_fails_closed(monkeypatch, capsys):
    monkeypatch.setattr(lef, "_query_goals",
                        lambda *a, **k: pytest.fail("queried the claim store with no sid"))
    assert lef.main(["--claim-held", "--sid", ""]) == 1
    assert json.loads(capsys.readouterr().out) == {"claim_held": None}


# ── the second ask: a cold first read is an unanswered ask, not "no claim" () ──
#
# A first read of the claim store can run past the ask's bound (observed in :
# 20.07 s, then 0.32 s and 0.10 s for the same call; a cold daemon is the plausible
# reason, inferred and not verified). That one timeout read as "unreadable", the valve
# failed closed, and a Body waiting behind a registered runner was BLOCKed. An
# unanswered ask is now asked once more.

HELD_ROWS = [{"claimed_by_sid": BODY_SID, "status": "in-progress"}]
HELD_JSON = json.dumps([{"id": "g-1", "claimed_by_sid": BODY_SID, "status": "in-progress"}])
#: Seconds of the Stop hook's timeout kept for its own work outside the claim reads. The
#: valve is preceded by a handful of local process starts and no daemon read: the whole
#: hook ran in 0.3-0.5 s in this harness with instant claim reads (alpha, 2026-11-10),
#: so 5 s leaves ten times that for a real world's larger state.
STOP_HOOK_STARTUP_MARGIN = 5


def _ask_log(monkeypatch, answers):
    """Stand in for `_query_goals`: each ask gets the next of `answers` and is logged as
    (field, value, timeout). An ask beyond `answers` fails the test, so "no third ask"
    and "no needless second ask" are pinned rather than assumed."""
    asks = []

    def fake(field, value, timeout=20):
        asks.append((field, value, timeout))
        if len(asks) > len(answers):
            pytest.fail(f"the claim store was asked {len(asks)} times; this case allows {len(answers)}")
        return answers[len(asks) - 1]

    monkeypatch.setattr(lef, "_query_goals", fake)
    return asks


@pytest.mark.parametrize("answers,rows", [
    ([HELD_ROWS], HELD_ROWS),
    ([[]], []),
    ([None, HELD_ROWS], HELD_ROWS),
    ([None, []], []),
    ([None, None], None),
], ids=["warm", "empty-is-an-answer", "cold-then-held", "cold-then-nobody", "cold-twice"])
def test_query_claim_rows_asks_again_only_when_the_ask_is_unanswered(monkeypatch, answers, rows):
    asks = _ask_log(monkeypatch, answers)
    assert lef.query_claim_rows(BODY_SID) == rows
    assert len(asks) == len(answers)
    assert {(field, value) for field, value, _t in asks} == {("claimed_by_sid", BODY_SID)}
    assert [t for _f, _v, t in asks] == list(lef.CLAIM_HELD_ASK_TIMEOUTS)[:len(asks)], (
        "every ask must carry its own bound, the retry's shorter than the first's")


def test_claim_held_flag_rescues_a_cold_first_ask_and_says_so(monkeypatch, capsys):
    """The flag exits 0 on the second ask's answer, and the unanswered first ask is
    left in the hook log (stderr), so the rescue is a countable row and not an
    inference from the absence of a BLOCK."""
    asks = _ask_log(monkeypatch, [None, HELD_ROWS])
    assert lef.main(["--claim-held", "--sid", BODY_SID]) == 0
    captured = capsys.readouterr()
    assert json.loads(captured.out) == {"claim_held": True}
    assert len(asks) == 2
    assert f"claim-held: ask 1 of 2 for sid={BODY_SID} got no answer" in captured.err


def test_the_asks_fit_inside_the_stop_hook_timeout():
    """A Stop hook that outlives its timeout is cancelled, and its BLOCK never lands.
    When the valve fails, the BLOCK path's worker fence (loop-exhaustion-fence.sh) asks
    the same store once more at `_query_goals`'s own bound, so on a store that never
    answers the worst case is every valve ask running out its bound PLUS that one, with
    no sleep between them. That sum and the hook's startup work must stay under the
    configured timeout. Raising any of the numbers fails here instead of at a turn-end
    nobody is watching."""
    settings = hook_registry.effective_settings(json.loads(
        (SCRIPTS.parents[1] / ".claude" / "settings.json").read_text(encoding="utf-8")))
    timeouts = [h["timeout"] for group in settings["hooks"]["Stop"] for h in group["hooks"]
                if "stop-hook.sh" in h.get("command", "") and "timeout" in h]
    if not timeouts:
        pytest.skip("this deployment sets no timeout on its stop-hook.sh entry")
    fence_ask = inspect.signature(lef._query_goals).parameters["timeout"].default
    worst = sum(lef.CLAIM_HELD_ASK_TIMEOUTS) + fence_ask
    assert worst <= min(timeouts) - STOP_HOOK_STARTUP_MARGIN, (
        f"valve asks {lef.CLAIM_HELD_ASK_TIMEOUTS} + the worker fence's {fence_ask} s = {worst} s "
        f"leaves under {STOP_HOOK_STARTUP_MARGIN} s of the Stop hook's {min(timeouts)} s timeout")


def _claim_store(tmp_path, *, cold_asks, then):
    """A root_edit that replaces aspirations-query.sh with a stand-in whose first
    `cold_asks` claimed_by_sid reads fail the way a daemon that has not warmed does
    (nothing on stdout, rc 1) and whose later reads print `then`. Returns that edit and
    the file that gains one line per claimed_by_sid read, so a test can say how many
    asks the valve made."""
    asks = tmp_path / "claim-asks"
    stub = ("#!/usr/bin/env bash\n"
            'if [ "$1" = "--goal-field" ] && [ "$2" = "claimed_by_sid" ]; then\n'
            f'  echo ask >> "{asks}"\n'
            f'  if [ "$(wc -l < "{asks}")" -le {cold_asks} ]; then echo "daemon not ready" >&2; exit 1; fi\n'
            f"  printf '%s\\n' '{then}'\n"
            "else\n"
            "  printf '[]\\n'\n"
            "fi\n")

    def stand_in(root):
        (root / "core" / "scripts" / "aspirations-query.sh").write_text(stub, encoding="utf-8")

    return stand_in, asks


def _ask_count(asks) -> int:
    return len(asks.read_text(encoding="utf-8").splitlines()) if asks.exists() else 0


def _unanswered(root) -> int:
    """How many asks the VALVE made that got no answer, counted from the note each one
    leaves in the hook log. The stand-in's own count cannot say: when the valve fails,
    the BLOCK path's worker fence reads the same store once more."""
    return _hook_log(root).count("claim-held: ask ")


def test_a_cold_first_claim_read_does_not_block_a_legitimate_wait(tmp_path):
    """OUTCOME 1. The first read gets no answer, the second answers that the claim is
    held, and the claim holder behind a registered wait is ALLOWed. Before the second
    ask the one unanswered read fell through to the BLOCK."""
    stand_in, asks = _claim_store(tmp_path, cold_asks=1, then=HELD_JSON)
    proc, root = _run(tmp_path, [_job()], root_edit=stand_in)
    _assert_allowed(proc, root)
    assert _ask_count(asks) == 2, "expected the cold ask and exactly one more"
    assert f"claim-held: ask 1 of 2 for sid={BODY_SID} got no answer" in _hook_log(root)


def test_a_warm_claim_read_is_asked_once(tmp_path):
    stand_in, asks = _claim_store(tmp_path, cold_asks=0, then=HELD_JSON)
    proc, root = _run(tmp_path, [_job()], root_edit=stand_in)
    _assert_allowed(proc, root)
    assert _ask_count(asks) == 1, "an answered read must not be asked for again"
    assert _unanswered(root) == 0


def test_a_cold_first_read_then_no_claim_keeps_the_block(tmp_path):
    """OUTCOME 2, the negative control on the new path: the second ask turns an
    unanswered read into an ANSWER, and when that answer is that nobody holds a claim
    the claimless Body is still BLOCKed. Only a held claim opens the valve."""
    stand_in, _asks = _claim_store(tmp_path, cold_asks=1, then="[]")
    proc, root = _run(tmp_path, [_job()], root_edit=stand_in)
    _assert_blocked(proc, root)
    assert _unanswered(root) == 1, "the valve should have asked again once, and then had its answer"


def test_a_claim_store_that_stays_cold_keeps_the_block_after_two_asks(tmp_path):
    """The retry is bounded: a store that never answers costs the valve two asks and
    then the BLOCK stands, exactly as it did after one ask before."""
    stand_in, _asks = _claim_store(tmp_path, cold_asks=99, then=HELD_JSON)
    proc, root = _run(tmp_path, [_job()], root_edit=stand_in)
    _assert_blocked(proc, root)
    assert _unanswered(root) == 2, "the valve must stop asking after its second unanswered ask"
