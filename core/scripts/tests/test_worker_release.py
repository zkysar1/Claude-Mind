"""worker-release: worker-loop's unfinished-unit release and defer, by script.

Pins the write plan for each kind (plain release; not-due long window with and
without a predicate; not-due short window: predicate, deferred_until at the
release time, no defer_reason; locus: requires_capability, intended_agent, no
defer), the argument refusals before any write (short window without a
predicate, a capability outside KNOWN_CAPABILITIES, flags for another kind, a
gate that is only a --window word or an unfilled placeholder),
a failed step stopping the run and naming the commands left (with the rank-1
warning once the release landed), --dry-run, and the skill wiring, including
the goal-precondition-set.sh pointer verify-learning greps for. No daemon.

g-115-14563 adds: a not-due release with a predicate and no --window takes the predicate-only
shape exactly when the writer's dry run says the predicate withholds the goal now (holds_now),
keeps the long-window pair when it does not or the dry run could not say, and reads the clock
for deferred_until when that step runs, after the release stamped its own time. The selector
side of the same change is test_worker_release_wake.py.
"""

import importlib.util
import json
from datetime import datetime, timedelta
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
REPO = SCRIPTS.parent.parent
_spec = importlib.util.spec_from_file_location("wrel", SCRIPTS / "worker-release.py")
wrel = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(wrel)

PRED = '{"id": "pc-x", "kind": "command_succeeds", "command": "true"}'
HOLD_EXPIRY = wrel._hold_expiry
RECORD = wrel._record


@pytest.fixture(autouse=True)
def no_stored_hold(monkeypatch):
    """A gate in words makes plan() read the goal's record: no test here asks a live store. The stand-in
    was read and carries no hold; a read that failed (None) refuses nothing and would prove nothing."""
    monkeypatch.setattr(wrel, "_hold_expiry", lambda *_a: None)
    monkeypatch.setattr(wrel, "_record", lambda *_a: {"id": "g-1-01"})


@pytest.fixture
def held(monkeypatch):
    """The goal's record already says what ends its wait, so words may stand beside it ()."""
    monkeypatch.setattr(wrel, "_record", lambda *_a: {"id": "g-1-01", "blocked_by": ["g-1-02"]})


def ns(**kw):
    base = dict(goal="g-1-01", source="world", reason="partial", kind="other", gate=None, window=None,
                predicate_file=None, capability=None, intended_agent=None)
    base.update(kw)
    return SimpleNamespace(**base)


def labels(steps):
    return [s[0] for s in steps]


def test_plans(held):
    assert labels(wrel.plan(ns(kind="progress"))) == ["release"]
    rel = wrel.plan(ns(kind="role", role_act="store-write"))[0]
    assert rel[1] == "aspirations-release.sh"
    assert rel[2][-4:] == ["--reason-kind", "role", "--role-act", "store-write"]
    long_no_pred = wrel.plan(ns(kind="not-due", gate="deploy lands"))
    assert labels(long_no_pred) == ["release", "defer_reason"]
    assert long_no_pred[1][2][-1] == "precondition_unmet: deploy lands (not machine-checkable)"
    long_pred = wrel.plan(ns(kind="not-due", gate="deploy lands", predicate_file="p"), PRED)
    assert labels(long_pred) == ["predicate", "release", "defer_reason"]
    assert long_pred[0][3] == PRED and long_pred[2][2][-1] == "precondition_unmet: deploy lands"
    short = wrel.plan(ns(kind="not-due", gate="peer post", window="short", predicate_file="p"), PRED,
                      now="2026-12-19T07:00:00")
    assert labels(short) == ["predicate", "release", "deferred_until"]
    assert short[2][2][-2:] == ["deferred_until", "2026-12-19T07:00:00"]
    loc = wrel.plan(ns(kind="locus", capability="gpu", intended_agent="beta"))
    assert labels(loc) == ["release", "requires_capability", "intended_agent"]
    assert loc[1][2][-1] == '["gpu"]'
    bound = wrel.plan(ns(kind="other", predicate_file="p"), PRED)
    assert labels(bound) == ["release", "predicate"] and bound[1][3] == PRED
    worded = wrel.plan(ns(kind="not-due", gate="net 2099-01-02, by 2099-02-01; since 2020-01-01"),
                       now="2026-12-19T07:00:00")
    assert labels(worded) == ["predicate", "release"]
    entry = json.loads(worded[0][3])
    assert entry["type"] == "after_time" and entry["anchor"] == "2099-01-02T00:00:00"


@pytest.mark.parametrize("kw,needle", [
    (dict(kind="role"), "needs --role-act"),
    (dict(kind="role", role_act="my-own-review"), "needs --role-act"),
    (dict(kind="other", role_act="store-write"), "--role-act is for --kind role"),
    (dict(kind="not-due"), "needs --gate"),
    (dict(kind="not-due", gate="x", window="short"), "needs --predicate-file"),
    (dict(kind="locus", capability="teleport"), "must be one of"),
    (dict(kind="other", gate="x"), "for --kind not-due"),
    (dict(kind="not-due", gate="wait to 2099-01-02"), "auto-pair"),
    (dict(kind="not-due", gate="short"), "not a gate"),
    (dict(kind="not-due", gate=" Long ", window="short"), "not a gate"),
    (dict(kind="not-due", gate="<the condition>"), "not a gate"),
    (dict(kind="not-due", gate="x", capability="gpu"), "for --kind locus"),
    (dict(kind="other", reason="  "), "must say why"),
])
def test_refusals(kw, needle):
    with pytest.raises(ValueError, match=needle):
        wrel.plan(ns(**kw))


def test_execute_stops_and_names_the_rest():
    steps = wrel.plan(ns(kind="not-due", gate="g", predicate_file="p"), PRED)
    seen = []

    def run(script, args, stdin=None):
        seen.append(script)
        rc = 1 if args[-2:] == ["defer_reason", "precondition_unmet: g"] else 0
        return SimpleNamespace(returncode=rc, stdout="", stderr="refused" if rc else "")
    done, rest = wrel.execute(steps, run=run)
    assert [d["ok"] for d in done] == [True, True, False] and done[2]["error"] == "refused"
    assert seen == ["goal-precondition-set.sh", "aspirations-release.sh", "aspirations-update-goal.sh"]
    assert len(rest) == 1 and "defer_reason" in rest[0]


def test_main_dry_run_and_bad_args(tmp_path, capsys):
    f = tmp_path / "p.json"
    f.write_text(PRED)
    assert wrel.main(["--goal", "g-1-01", "--source", "agent", "--reason", "wait", "--kind", "not-due",
                      "--gate", "peer post", "--window", "short", "--predicate-file", str(f), "--dry-run"]) == 0
    steps = json.loads(capsys.readouterr().out)["steps"]
    assert len(steps) == 3 and "--source agent" in steps[0]
    f.write_text("[1]")
    assert wrel.main(["--goal", "g-1-01", "--source", "world", "--reason", "w", "--kind", "not-due",
                      "--gate", "x", "--predicate-file", str(f)]) == 2


def test_main_warns_when_defer_fails_after_release(held, monkeypatch, capsys):
    def run(script, args, stdin=None):
        return SimpleNamespace(returncode=0 if script == "aspirations-release.sh" else 3, stdout="", stderr="no")
    monkeypatch.setattr(wrel, "_run", run)
    assert wrel.main(["--goal", "g-1-01", "--source", "world", "--reason", "w", "--kind", "not-due",
                      "--gate", "x"]) == 1
    out = json.loads(capsys.readouterr().out)
    assert "rank 1" in out["warning"] and out["not_done"]


@pytest.mark.parametrize("window", ["short", "long"])
@pytest.mark.parametrize("refused", ["goal-precondition-set.sh", "aspirations-release.sh"])
def test_main_says_the_claim_is_still_held_when_the_release_did_not_happen(monkeypatch, capsys, tmp_path,
                                                                         window, refused):
    """The wait is stored before the release (), so a first step that worked is no sign
    that the claim went back."""
    def run(script, args, stdin=None):
        return SimpleNamespace(returncode=1 if script == refused else 0, stdout="", stderr="no")
    monkeypatch.setattr(wrel, "_run", run)
    f = tmp_path / "p.json"
    f.write_text(PRED)
    assert wrel.main(["--goal", "g-1-01", "--source", "world", "--reason", "w", "--kind", "not-due",
                      "--gate", "x", "--window", window, "--predicate-file", str(f)]) == 1
    out = json.loads(capsys.readouterr().out)
    assert "NOT released" in out["warning"] and "rank 1" not in out["warning"]
    assert any("aspirations-release.sh" in c for c in out["not_done"])


def test_skill_calls_script():
    text = (REPO / ".claude/skills/worker-loop/SKILL.md").read_text(encoding="utf-8")
    assert "worker-release.sh --goal <goal-id>" in text and "goal-precondition-set.sh" in text
    assert "--kind not-due --gate" in text and "--kind locus --capability" in text


# ---- a not-due release at a goal's OWN open TURN does not re-create the hide () -----------------------
# 2026-12-20: PR 1491's TURN for  opened 19:54Z and lapsed unstarted 20:26Z. The 7th
# not-due release landed 20:23:51Z — 25 s before the 20:24:16Z start-by — stamping
# defer_reason "precondition_unmet: pc-g3742614-pr1491-approve" while the TURN was still open. That
# defer hid the goal from every worker (handoff-watch cause=defer) and the turn lapsed. A long-window
# defer written AT the goal's own open TURN re-creates exactly the hide the turn is there to end;
# the short-window shape (deferred_until at the release time, NO defer_reason) is the bounded one.
# RED on the old code: plan() wrote the defer_reason whatever the TURN.

def _open_turn(goal, at, minutes=30):
    return {"id": "msg-open", "text": "TURN: Acme-Environment-Server PR 1491 -> dev (%s). The turn is open now." % goal,
            "tags": ["turn-open", "target:" + goal, "expires:" + (at + timedelta(minutes=minutes)).isoformat()]}


def test_a_not_due_release_at_an_open_turn_is_refused_when_the_window_is_long(monkeypatch):
    """A not-due release whose goal has an OPEN, unstarted TURN must not write the long-window
    defer_reason: the release is refused (rc 2) and told to use --window short. RED on the old code."""
    monkeypatch.setattr(wrel, "_goal_has_open_turn", lambda goal, now=None: True)
    with pytest.raises(ValueError, match="open merge TURN"):
        wrel.plan(ns(kind="not-due", gate="the seat's merge of PR 1491"), now="2026-12-20T20:23:51")


def test_a_not_due_short_window_at_an_open_turn_is_allowed(monkeypatch):
    """The short-window shape at an open TURN is the bounded net (deferred_until at the release time,
    no defer_reason) and stays allowed: it does not re-create a long hide."""
    monkeypatch.setattr(wrel, "_goal_has_open_turn", lambda goal, now=None: True)
    steps = wrel.plan(ns(kind="not-due", gate="the seat's merge of PR 1491", window="short", predicate_file="p"), PRED,
                      now="2026-12-20T20:23:51")
    assert labels(steps) == ["predicate", "release", "deferred_until"]


def test_a_not_due_release_with_no_open_turn_is_unchanged(held, monkeypatch):
    """No open TURN: the long-window defer_reason is written exactly as before (no regression)."""
    monkeypatch.setattr(wrel, "_goal_has_open_turn", lambda goal, now=None: False)
    steps = wrel.plan(ns(kind="not-due", gate="the seat's merge of PR 1491"), now="2026-12-20T20:23:51")
    assert labels(steps) == ["release", "defer_reason"]


def test_a_main_call_at_an_open_turn_exits_2(monkeypatch, capsys):
    """main() maps the plan refusal to rc 2 with the error named, before any write."""
    monkeypatch.setattr(wrel, "_goal_has_open_turn", lambda goal, now=None: True)
    assert wrel.main(["--goal", "g-374-2614", "--source", "agent", "--reason", "waiting on the seat",
                      "--kind", "not-due", "--gate", "the seat's merge of PR 1491"]) == 2
    out = json.loads(capsys.readouterr().out)
    assert "open merge TURN" in out["error"]


def test_goal_has_open_turn_reads_the_board_through_the_ssot(monkeypatch, tmp_path):
    """_goal_has_open_turn resolves the board under the world dir and delegates to turn_open's SSOT
    recogniser, failing open (False) when the board cannot be read."""
    world = tmp_path / "world"
    (world / "board").mkdir(parents=True)
    (world / "board" / "coordination.jsonl").write_text(
        json.dumps(_open_turn("g-374-2614", datetime(2026, 12, 20, 19, 54, 40))) + "\n", encoding="utf-8")
    monkeypatch.setenv("MIND_WORLD", str(world))
    assert wrel._goal_has_open_turn("g-374-2614", now=datetime(2026, 12, 20, 20, 23, 51)) is True
    assert wrel._goal_has_open_turn("g-9-99", now=datetime(2026, 12, 20, 20, 23, 51)) is False
    # a missing board fails open, never raises
    monkeypatch.setenv("MIND_WORLD", str(tmp_path / "nowhere"))
    assert wrel._goal_has_open_turn("g-374-2614", now=datetime(2026, 12, 20, 20, 23, 51)) is False
PRED_ARGS = dict(kind="not-due", gate="deploy lands", predicate_file="p")


def test_auto_shape_is_predicate_only_exactly_when_the_predicate_holds(held):
    auto = wrel.plan(ns(**PRED_ARGS), PRED, now="2026-12-19T07:00:00", holds=True)
    assert labels(auto) == ["predicate", "release", "deferred_until"]
    assert auto[2][2][-2:] == ["deferred_until", "2026-12-19T07:00:00"]
    for holds in (False, None):
        assert labels(wrel.plan(ns(**PRED_ARGS), PRED, holds=holds)) == ["predicate", "release", "defer_reason"]
    # an explicit --window wins over what the writer said, in both directions
    forced_long = wrel.plan(ns(**PRED_ARGS, window="long"), PRED, holds=True)
    assert labels(forced_long) == ["predicate", "release", "defer_reason"]
    forced_short = wrel.plan(ns(**PRED_ARGS, window="short"), PRED, holds=False)
    assert labels(forced_short) == ["predicate", "release", "deferred_until"]
    # holds says nothing about a release that brings no predicate: the defer is its only net
    assert labels(wrel.plan(ns(kind="not-due", gate="deploy lands"), None, holds=True)) == ["release", "defer_reason"]


def test_the_date_check_guards_the_defer_text_only():
    dated = ns(kind="not-due", gate="wait to 2099-01-02", predicate_file="p")
    assert labels(wrel.plan(dated, PRED, holds=True)) == ["predicate", "release", "deferred_until"]
    with pytest.raises(ValueError, match="auto-pair"):
        wrel.plan(dated, PRED, holds=False)


def test_deferred_until_is_read_when_its_step_runs(monkeypatch):
    events, seen = [], []
    monkeypatch.setattr(wrel, "_now", lambda: events.append("clock") or "2026-12-21T01:00:09")
    steps = wrel.plan(ns(**PRED_ARGS), PRED, holds=True)
    assert steps[2][2][-1] is wrel.NOW_AT_RUN and events == [], "planning must read no clock"

    def run(script, args, stdin=None):
        events.append(script)
        seen.append((script, list(args)))
        return SimpleNamespace(returncode=0, stdout="", stderr="")
    done, rest = wrel.execute(steps, run=run)
    assert not rest and [d["ok"] for d in done] == [True, True, True]
    assert events == ["goal-precondition-set.sh", "aspirations-release.sh", "clock", "aspirations-update-goal.sh"]
    assert seen[-1][1][-2:] == ["deferred_until", "2026-12-21T01:00:09"]


def test_a_failed_step_names_the_deferred_until_command_with_a_real_time(monkeypatch):
    monkeypatch.setattr(wrel, "_now", lambda: "2026-12-21T01:00:09")
    steps = wrel.plan(ns(**PRED_ARGS), PRED, holds=True)

    def run(script, args, stdin=None):
        return SimpleNamespace(returncode=0 if script in ("goal-precondition-set.sh", "aspirations-release.sh") else 3,
                               stdout="", stderr="no")
    done, rest = wrel.execute(steps, run=run)
    assert [d["step"] for d in done] == ["predicate", "release", "deferred_until"] and done[2]["ok"] is False
    assert len(rest) == 1 and rest[0].endswith("deferred_until 2026-12-21T01:00:09")


@pytest.mark.parametrize("rc,stdout,want", [
    (0, '{"holds_now": true}', True),
    (0, '{"holds_now": false, "written": false}', False),
    (3, '{"holds_now": true}', None),  # a refusal says nothing about the wait
    (0, "not json", None),
    (0, "[true]", None),
    (0, '{"holds_now": "yes"}', None),
    (0, "{}", None),
])
def test_holds_now_reads_the_writers_dry_run(rc, stdout, want):
    calls = []

    def run(script, args, stdin=None):
        calls.append((script, list(args), stdin))
        return SimpleNamespace(returncode=rc, stdout=stdout, stderr="")
    holds, refusal = wrel.holds_now(ns(kind="not-due"), PRED, run=run)
    assert holds is want and refusal is None
    assert calls == [("goal-precondition-set.sh", ["--source", "world", "g-1-01", "--entry-stdin", "--dry-run"], PRED)]


@pytest.mark.parametrize("exc", [OSError("no bash"), subprocess.TimeoutExpired("x", 1)])
def test_holds_now_is_none_when_the_writer_cannot_run(exc):
    def run(script, args, stdin=None):
        raise exc
    holds, refusal = wrel.holds_now(ns(kind="not-due"), PRED, run=run)
    assert holds is None and refusal is None


def _recording_run(dry_stdout, dry_rc=0):
    calls = []

    def run(script, args, stdin=None):
        calls.append((script, list(args)))
        if "--dry-run" in args:
            return SimpleNamespace(returncode=dry_rc, stdout=dry_stdout, stderr="")
        return SimpleNamespace(returncode=0, stdout="{}", stderr="")
    return run, calls


def _main_args(tmp_path, *extra):
    f = tmp_path / "p.json"
    f.write_text(PRED)
    return ["--goal", "g-1-01", "--source", "world", "--reason", "gate shut", "--kind", "not-due",
            "--gate", "deploy lands", "--predicate-file", str(f), *extra]


@pytest.mark.parametrize("dry_stdout,dry_rc,steps,holds", [
    ('{"holds_now": true}', 0, ["predicate", "release", "deferred_until"], True),
    ('{"holds_now": false}', 0, ["predicate", "release", "defer_reason"], False),
    ("", 3, ["predicate", "release", "defer_reason"], None),
])
def test_main_follows_the_writers_dry_run(monkeypatch, capsys, tmp_path, dry_stdout, dry_rc, steps, holds):
    run, calls = _recording_run(dry_stdout, dry_rc)
    monkeypatch.setattr(wrel, "_run", run)
    assert wrel.main(_main_args(tmp_path)) == 0
    out = json.loads(capsys.readouterr().out)
    assert [s["step"] for s in out["steps"]] == steps
    assert out.get("holds_now", "absent") == (holds if holds is not None else "absent")
    # the dry run is the first call and the only one that does not write
    assert "--dry-run" in calls[0][1] and all("--dry-run" not in c[1] for c in calls[1:])
    assert calls[1][0] == "goal-precondition-set.sh" and calls[2][0] == "aspirations-release.sh"


@pytest.mark.parametrize("window", ["short", "long"])
def test_main_asks_the_writer_only_when_no_window_was_given(monkeypatch, capsys, tmp_path, window):
    run, calls = _recording_run('{"holds_now": true}')
    monkeypatch.setattr(wrel, "_run", run)
    assert wrel.main(_main_args(tmp_path, "--window", window)) == 0
    assert all("--dry-run" not in c[1] for c in calls)
    assert "holds_now" not in json.loads(capsys.readouterr().out)


def test_main_refuses_bad_arguments_before_the_dry_run(monkeypatch, capsys, tmp_path):
    run, calls = _recording_run('{"holds_now": true}')
    monkeypatch.setattr(wrel, "_run", run)
    args = _main_args(tmp_path)
    args[args.index("--gate") + 1] = "short"  # a window word is not a gate
    assert wrel.main(args) == 2 and calls == []
    assert "not a gate" in json.loads(capsys.readouterr().out)["error"]


def test_main_dry_run_shows_the_chosen_shape_and_writes_nothing(monkeypatch, capsys, tmp_path):
    run, calls = _recording_run('{"holds_now": true}')
    monkeypatch.setattr(wrel, "_run", run)
    assert wrel.main(_main_args(tmp_path, "--dry-run")) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["holds_now"] is True and len(out["steps"]) == 3 and "deferred_until 20" in out["steps"][2]
    assert [c[0] for c in calls] == ["goal-precondition-set.sh"] and "--dry-run" in calls[0][1]


def test_holds_now_reads_what_the_real_writer_prints_on_a_dry_run(monkeypatch, capsys):
    """The seam: holds_now consumes the JSON goal-precondition-set.py prints for --dry-run. Every
    other test here hands holds_now a hand-written verdict, so the writer printing a banner line, or
    the key changing its name or type, would leave them green while each release quietly fell back
    to the pair. This drives the writer's real main() on its own stubbed store and gives holds_now
    the real stdout."""
    import test_goal_precondition_set as writer
    for entry, passed, want in [(writer.NEW, False, True),           # fails now: withholds the goal
                                (writer.NEW, True, False),           # passes now: does not
                                (writer.SKIP_ENTRY, False, False)]:  # selector_skip: the selector drops it
        rc, out, _err = writer._main(monkeypatch, capsys, writer._Store(), entry, "--dry-run", passed=passed)
        assert rc == 0, out

        def run(script, args, stdin=None, _out=out):
            return SimpleNamespace(returncode=0, stdout=_out, stderr="")
        holds, refusal = wrel.holds_now(ns(kind="not-due"), json.dumps(entry), run=run)
        assert holds is want and refusal is None


# --- : a not-due release whose predicate the net backoff refuses must not end half-done -------
# The defect: holds_now() treated the writer's rc-10 refusal as "could not say" (None), so the
# long-window shape was chosen, defer_reason was written FIRST, and the predicate step was then
# refused (rc 10). The goal was left hidden behind the free-text defer with no predicate, and
# not_done named only the predicate command — no override flag, no defer_reason clear.
# The fix: holds_now() now returns (holds, refusal); main() detects the refusal and exits rc 2
# BEFORE any write, so no defer_reason is ever written for a backoff-refused predicate.


def _recording_run_with_net_backoff(dry_rc=10, dry_stderr="the stored wait opens inside the goal's net backoff"):
    """A fake _run that returns a net-backoff refusal on the dry run, then rc 0 on writes."""
    calls = []

    def run(script, args, stdin=None):
        calls.append((script, list(args), stdin))
        if "--dry-run" in args:
            return SimpleNamespace(returncode=dry_rc, stdout="", stderr=dry_stderr)
        return SimpleNamespace(returncode=0, stdout="{}", stderr="")
    return run, calls


def test_holds_now_distinguishes_a_net_backoff_refusal_from_a_silent_failure():
    """holds_now returns (None, message) for rc 10 (the writer said no) vs (None, None) for
    rc 3 (the writer could not say). The caller must not write a defer for a refused predicate."""
    def run(script, args, stdin=None):
        return SimpleNamespace(returncode=10, stdout="", stderr="the stored wait opens inside the net backoff")
    holds, refusal = wrel.holds_now(ns(kind="not-due"), PRED, run=run)
    assert holds is None
    assert refusal is not None and "net backoff" in refusal

    def run3(script, args, stdin=None):
        return SimpleNamespace(returncode=3, stdout="", stderr="")
    holds3, refusal3 = wrel.holds_now(ns(kind="not-due"), PRED, run=run3)
    assert holds3 is None and refusal3 is None


def test_main_refuses_a_net_backoff_predicate_before_any_write(monkeypatch, capsys, tmp_path):
    """A not-due release whose predicate the net backoff refuses exits rc 2 with an error naming
    the refusal and the override path. No release, no defer_reason, no predicate is written.
    RED on the old code: the old holds_now returned None for rc 10, so the long-window shape was
    chosen, defer_reason was written, then the predicate step was refused (rc 10), leaving the
    goal hidden behind the free-text defer."""
    run, calls = _recording_run_with_net_backoff()
    monkeypatch.setattr(wrel, "_run", run)
    f = tmp_path / "p.json"
    f.write_text(PRED)
    args = ["--goal", "g-1-01", "--source", "world", "--reason", "gate shut", "--kind", "not-due",
            "--gate", "deploy lands", "--predicate-file", str(f)]
    rc = wrel.main(args)
    assert rc == 2, "the net-backoff refusal must exit rc 2, not write and fail"
    out = json.loads(capsys.readouterr().out)
    assert "net backoff" in out["error"] and "--override-net-backoff" in out["error"]
    assert "No defer_reason was written" in out["error"]
    # only the dry run was called; no release, no defer, no predicate
    assert len(calls) == 1 and calls[0][0] == "goal-precondition-set.sh" and "--dry-run" in calls[0][1]


def test_the_long_window_still_writes_when_the_dry_run_says_nothing_about_the_backoff(monkeypatch, capsys, tmp_path):
    """A dry-run rc 3 (the writer could not say, not a net-backoff refusal) still takes the
    long-window shape: predicate, release, defer_reason. The fix must not regress the
    'could not say' path."""
    run, calls = _recording_run_with_net_backoff(dry_rc=3, dry_stderr="")
    monkeypatch.setattr(wrel, "_run", run)
    f = tmp_path / "p.json"
    f.write_text(PRED)
    args = ["--goal", "g-1-01", "--source", "world", "--reason", "gate shut", "--kind", "not-due",
            "--gate", "deploy lands", "--predicate-file", str(f)]
    rc = wrel.main(args)
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert [s["step"] for s in out["steps"]] == ["predicate", "release", "defer_reason"]
    assert out.get("holds_now", "absent") == "absent"


# --- a not-due gate that waits on a pull request verdict in words only () -------

WAIT_CHECKS = """\
pr_checks:
  - id: verdict
    words: [verdict, approv, review]
    command: "bash world/scripts/x-verdict-wait.sh --repo {repo} --pr {pr}"
    description: "True once PR {pr} of {repo} has a verdict."
repos:
  Widget: acme/widget
  Widget-Server: acme/widget-server
"""


@pytest.fixture
def wait_checks(tmp_path, monkeypatch):
    import _world_config
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "release-wait-checks.yaml").write_text(WAIT_CHECKS, encoding="utf-8")
    monkeypatch.setenv("MIND_WORLD", str(tmp_path))
    _world_config.clear_cache("release-wait-checks")
    yield tmp_path
    _world_config.clear_cache("release-wait-checks")


def _refusal(gate, **kw):
    with pytest.raises(ValueError) as e:
        wrel.plan(ns(kind="not-due", gate=gate, **kw))
    return str(e.value)


@pytest.mark.parametrize("gate", [
    "independent verdict on PR 12 of Widget at head abc123",
    "PR #12 (acme/widget) approved",
    "review of acme/widget#12",
    "pull request 12 in Widget needs a reviewer",
])
def test_a_verdict_wait_in_words_is_refused_with_an_entry_the_writer_takes(
        wait_checks, monkeypatch, capsys, gate):
    msg = _refusal(gate)
    entry = json.loads(msg[msg.index('{"id"'):])
    assert entry == {"id": "pc-g101-pr12-verdict", "type": "command_succeeds", "timeout_seconds": 90,
                     "command": "bash world/scripts/x-verdict-wait.sh --repo acme/widget --pr 12",
                     "description": "True once PR 12 of acme/widget has a verdict."}
    import test_goal_precondition_set as writer
    rc, out, _err = writer._main(monkeypatch, capsys, writer._Store(), entry, "--dry-run")
    assert rc == 0, out


def test_a_predicate_file_or_another_gate_is_not_refused(wait_checks, held):
    gate = "independent verdict on PR 12 of Widget"
    assert labels(wrel.plan(ns(kind="not-due", gate=gate, predicate_file="p"), PRED)) == [
        "predicate", "release", "defer_reason"]
    for other in ["deploy lands", "PR 12 of Widget merges", "PR 12 of Widget is deployed",
                  "the run's verdict page is published"]:
        assert labels(wrel.plan(ns(kind="not-due", gate=other))) == ["release", "defer_reason"]


def test_a_short_window_without_a_predicate_gets_the_entry_too(wait_checks):
    assert '{"id"' in _refusal("verdict on PR 12 of Widget", window="short")


@pytest.mark.parametrize("gate", ["review of PR 12", "PR 12 approved, Widget or Widget-Server"])
def test_a_repository_the_gate_does_not_settle_is_asked_for(wait_checks, gate):
    msg = _refusal(gate)
    assert "<owner>/<name>" in msg and '{"id"' not in msg


def test_main_refuses_a_verdict_wait_in_words_before_any_write(wait_checks, monkeypatch, capsys):
    calls = []
    monkeypatch.setattr(wrel, "_run", lambda *a, **k: calls.append(a))
    rc = wrel.main(["--goal", "g-1-01", "--source", "world", "--reason", "r", "--kind", "not-due",
                    "--gate", "verdict on PR 12 of Widget"])
    assert rc == 2 and not calls
    assert "--predicate-file" in json.loads(capsys.readouterr().out)["error"]


def test_with_no_world_checks_nothing_is_refused(held, tmp_path, monkeypatch):
    import _world_config
    monkeypatch.setenv("MIND_WORLD", str(tmp_path))
    _world_config.clear_cache("release-wait-checks")
    assert labels(wrel.plan(ns(kind="not-due", gate="verdict on PR 12 of Widget"))) == [
        "release", "defer_reason"]
    _world_config.clear_cache("release-wait-checks")


# --- a not-due gate that waits on a pull request's landing in words only () -----

NOW = "2026-12-19T07:00:00"
LANDING_CHECKS = WAIT_CHECKS.replace("repos:\n", """\
  - id: landing
    words: [merg, land, turn]
    timeout_seconds: 120
    cache_ttl_minutes: 5
    command: "bash world/scripts/x-turn.sh check --goal {goal} --after {now} --safety-after {net} || gh pr view {pr} --repo {repo} --json state -q .state | grep -qxE 'MERGED|CLOSED'"
    description: "True once the turn of {goal} is posted, PR {pr} of {repo} is merged or closed, or {net} has passed."
repos:
""")


@pytest.fixture
def landing_checks(wait_checks):
    import _world_config
    (wait_checks / "config" / "release-wait-checks.yaml").write_text(LANDING_CHECKS, encoding="utf-8")
    _world_config.clear_cache("release-wait-checks")
    return wait_checks


def _not_due(n):
    """n not-due hand-backs, an hour apart, the newest an hour before NOW."""
    at = datetime.fromisoformat(NOW)
    return [{"kind": "not-due", "at": (at - timedelta(hours=n - i)).isoformat()} for i in range(n)]


def _printed(monkeypatch, gate, hand_backs=(), goal="g-1-01"):
    """The entry the refusal prints for this gate on a goal with this hand-back history."""
    monkeypatch.setattr(wrel, "_hand_backs",
                        lambda _goal, _source: None if hand_backs is None else list(hand_backs))
    with pytest.raises(ValueError) as e:
        wrel.plan(ns(kind="not-due", gate=gate, goal=goal), now=NOW)
    return json.loads(str(e.value)[str(e.value).index('{"id"'):])


def test_the_landing_entry_carries_the_goal_the_clock_and_a_net(landing_checks, monkeypatch):
    assert _printed(monkeypatch, "merge turn of PR 12 in Widget") == {
        "id": "pc-g101-pr12-landing", "type": "command_succeeds",
        "timeout_seconds": 120, "cache_ttl_minutes": 5,
        "command": "bash world/scripts/x-turn.sh check --goal g-1-01 --after 2026-12-19T07:00:00 "
                   "--safety-after 2026-12-20T08:00:00 || gh pr view 12 --repo acme/widget "
                   "--json state -q .state | grep -qxE 'MERGED|CLOSED'",
        "description": "True once the turn of g-1-01 is posted, PR 12 of acme/widget is merged or "
                       "closed, or 2026-12-20T08:00:00 has passed."}


@pytest.mark.parametrize("gate", [
    "TURN STARTED for PR 12",
    "waiting for PR 12 merge turn",
    "net 2026-12-24T00:00:00Z PR #12 merged and deployed to DEV",
    "PR #12 merge into dev",
    "PR 12 merge into Widget-Server dev (sequencer's turn)",
    "DEV TURN post naming PR 12 on the coordination board",
])
def test_the_six_texts_that_hid_a_goal_behind_a_landed_pr_are_refused(landing_checks, monkeypatch, gate):
    """The texts found on 22 December 2026, number and repository changed. Each pull request had
    merged and each goal was still hidden. Five name no repository: those are asked for it first."""
    if "Widget-Server" not in gate:
        msg = _refusal(gate)
        assert "<owner>/<name>" in msg and '{"id"' not in msg
        gate += " (acme/widget-server)"
    entry = _printed(monkeypatch, gate)
    assert entry["id"] == "pc-g101-pr12-landing" and "--repo acme/widget-server " in entry["command"]


@pytest.mark.parametrize("hand_backs, net", [
    (_not_due(1), "2026-12-20T08:00:00"), (_not_due(2), "2026-12-21T08:00:00"),
    (_not_due(4), "2026-12-23T08:00:00"), (None, "2026-12-23T08:00:00")])
def test_the_printed_net_follows_the_goals_hand_backs(landing_checks, monkeypatch, hand_backs, net):
    entry = _printed(monkeypatch, "merge of PR 12 in Widget", hand_backs)
    assert f"--safety-after {net} " in entry["command"] and f"or {net} has passed" in entry["description"]


@pytest.mark.parametrize("earlier", [0, 2, 4])
def test_the_writer_takes_the_landing_entry_on_the_goals_own_pr(landing_checks, monkeypatch, capsys, earlier):
    """The writer refuses a wait on the goal's own pull request () and a net inside the
    goal's backoff (g-378-18928). The printed entry passes both on the row this release leaves."""
    import test_goal_precondition_set as writer
    monkeypatch.setattr(writer.PCS, "_pr_facts", lambda entry: {})  # no test asks the code host
    entry = _printed(monkeypatch, "merge turn of PR 1222 in Widget", _not_due(earlier), goal="g-001-01")
    store = writer._OwnPrStore()
    store.goal["release_negatives"] = _not_due(earlier) + [{"kind": "not-due", "at": "2026-12-19T07:40:00"}]
    rc, _out, err = writer._main(monkeypatch, capsys, store, entry)
    assert rc == 0, err
    assert store.writes[0]["preconditions"][-1]["command"] == entry["command"]
    # controls: the same store refuses a net one hour shorter, and the typed wait on that PR
    hour_less = entry["command"].replace("T08:00:00", "T07:00:00", 1)
    assert hour_less != entry["command"]
    rc, _out, err = writer._main(monkeypatch, capsys, store, dict(entry, id="pc-short", command=hour_less))
    assert rc == writer.PCS.RC_NET_BACKOFF, err
    assert writer._main(monkeypatch, capsys, store, writer.OWN_PR_WAIT)[0] == writer.PCS.RC_USAGE


def test_the_first_check_whose_word_matches_wins_and_reads_no_record(landing_checks, monkeypatch):
    def read(*_a):
        raise AssertionError("a command with no {net} must not read the goal's record")
    monkeypatch.setattr(wrel, "_hand_backs", read)
    assert '"id": "pc-g101-pr12-verdict"' in _refusal("PR 12 of Widget approved and merged")


def test_main_prints_the_landing_entry_before_any_write(landing_checks, monkeypatch, capsys):
    writes, reads = [], []
    monkeypatch.setattr(wrel, "_run", lambda *a, **k: writes.append(a))
    monkeypatch.setattr(wrel, "_hand_backs", lambda goal, source: reads.append((goal, source)) or [])
    before = wrel._now()
    rc = wrel.main(["--goal", "g-1-01", "--source", "agent", "--reason", "r", "--kind", "not-due",
                    "--gate", "merge of PR 12 in Widget"])
    error = json.loads(capsys.readouterr().out)["error"]
    assert rc == 2 and not writes and reads == [("g-1-01", "agent")]
    after = json.loads(error[error.index('{"id"'):])["command"].split("--after ")[1].split()[0]
    assert before <= after <= wrel._now(), "the wait starts at the release's own clock"


@pytest.mark.parametrize("stdout, rc, want", [
    ([{"id": "g-1-01", "description": "d", "release_negatives": _not_due(2)}], 0, _not_due(2)),
    ([{"id": "g-1-01", "description": "d"}], 0, []),   # a record with no hand-back yet
    ([], 0, None),                                       # no record came back: unread, not "none"
    ([{"id": "g-1-01", "title": "t"}], 0, None),       # a projected record hides the field
    ([{"id": "g-1-01", "description": "d"}], 1, None),
])
def test_hand_backs_are_read_whole_or_said_to_be_unread(monkeypatch, stdout, rc, want):
    asked = []

    def run(argv, **_kw):
        asked.append(" ".join(str(x) for x in argv))
        return SimpleNamespace(returncode=rc, stdout=json.dumps(stdout), stderr="")
    monkeypatch.setattr(subprocess, "run", run)
    assert wrel._hand_backs("g-1-01", "world") == want
    assert len(asked) == 1 and "aspirations-query.sh" in asked[0] and "g-1-01 --full" in asked[0]


# ---- : a not-due wait that outlasts the goal's own live deploy hold is refused ---------------

HOLD_AT = "2026-12-24T07:00:00"
HOLD = {"type": "resource", "external_id": "deploy-hold:site", "expires_at": "2026-12-25T12:00:00"}


@pytest.fixture
def stored(monkeypatch):
    """The goal's stored record for one test, and the real _hold_expiry over it."""
    record = {"id": "g-1-01", "blocker_ref": HOLD}
    real = wrel._load_script
    monkeypatch.setattr(wrel, "_hold_expiry", HOLD_EXPIRY)
    monkeypatch.setattr(wrel, "_load_script", lambda name: SimpleNamespace(
        read_goal=lambda goal, source: record if (goal, source) == ("g-1-01", "world") else {})
        if name == "goal-field-append" else real(name))
    return record


def _after(anchor, delay=0):
    return json.dumps({"id": "pc-x", "type": "after_time", "anchor": anchor, "delay_seconds": delay})


@pytest.mark.parametrize("gate, predicate, window", [
    ("net 2026-12-26", None, None),
    ("the cut carries the merge", _after("2026-12-26"), None),
    ("the cut carries the merge", _after("2026-12-26"), "short"),
    ("the cut carries the merge", _after("2026-12-25T12:00:00"), None),
    # the ordinary window: it starts before the expiry and ends after it
    ("three days after the cut", _after("2026-12-24T06:00:00", 3 * 86400), None),
    ("the cut, net 2026-12-26", _after("2026-12-24T09:00:00"), None),      # two ends: the later one counts
])
def test_a_wait_that_outlasts_the_live_hold_is_refused(stored, gate, predicate, window):
    with pytest.raises(ValueError, match="hold has lapsed") as refused:
        wrel.plan(ns(kind="not-due", gate=gate, window=window), predicate, now=HOLD_AT)
    assert "--window short" not in str(refused.value), "that shape waits just as long"


@pytest.mark.parametrize("gate, predicate", [
    ("net 2026-12-25", None),
    ("a day after the cut", _after("2026-12-24T06:00:00", 86400)),
    ("the cut carries the merge", PRED),
    ("an entry without a moment", _after(None)),
    ("an entry that ends past the calendar", _after("2026-12-24", 1e300)),
])
def test_a_wait_that_ends_before_the_hold_or_names_no_end_is_written(stored, gate, predicate):
    assert "release" in labels(wrel.plan(ns(kind="not-due", gate=gate), predicate, now=HOLD_AT))


@pytest.mark.parametrize("ref", [
    None,
    "deploy-hold:site",
    {**HOLD, "expires_at": "2026-12-20T12:00:00"},           # lapsed: there is nothing left to renew
    {**HOLD, "expires_at": None},
    {**HOLD, "external_id": "msg-20261224-1"},               # an ordinary block: its expiry is a TTL
])
def test_only_a_live_deploy_hold_refuses_a_wait(stored, ref):
    stored["blocker_ref"] = ref
    assert labels(wrel.plan(ns(kind="not-due", gate="net 2026-12-26"), now=HOLD_AT)) == ["predicate", "release"]


def test_a_wait_that_names_no_end_asks_for_no_record_and_an_unread_one_refuses_nothing(stored, monkeypatch):
    def unread(goal, source):
        raise SystemExit(4)
    monkeypatch.setattr(wrel, "_load_script", lambda name: SimpleNamespace(read_goal=unread))
    monkeypatch.setattr(wrel, "_record", RECORD)
    assert labels(wrel.plan(ns(kind="not-due", gate="net 2026-12-26"), now=HOLD_AT)) == ["predicate", "release"]
    monkeypatch.setattr(wrel, "_hold_expiry", lambda *_a: pytest.fail("no end to compare, no read"))
    assert labels(wrel.plan(ns(kind="not-due", gate="the deploy lands"), now=HOLD_AT)) == ["release", "defer_reason"]


# ---- : the predicate is the hold, stored BEFORE the release --------------------------
# The daemon retypes a not-due release to `other` when the goal carries no hold at all
# (_no_hold_release_kind, ): nothing says WHEN it is due, so a not-due hold would
# only re-offer it after 12 h. On a FIRST not-due release the only hold is the gate the plan is
# about to write — and the old plan wrote it AFTER the release, so the kind check saw a hold-free
# goal and lost the kind. The fix stores the predicate first; these tests pin the shape and the
# kind it keeps.

def _daemon_no_hold_kind():
    """The daemon's _no_hold_release_kind, extracted from its source and run in isolation.

    The daemon file is a huge endpoint module that cannot be imported without the mind_api
    stack; the function is pure over (entry_kind, goal) and names only `sys` (its fail-open
    stderr), so ast-extract it and exec it in a namespace with just that — the same
    extract-and-exercise technique test_release_reason_kind.py uses on the wrapper."""
    import ast
    import sys
    src = (REPO / "mind_api" / "src" / "endpoints" / "aspirations_write.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    fn = next(n for n in tree.body
              if isinstance(n, ast.FunctionDef) and n.name == "_no_hold_release_kind")
    ns = {"sys": sys}
    exec(compile(ast.Module(body=[fn], type_ignores=[]), "<daemon>", "exec"), ns)
    return ns["_no_hold_release_kind"]


def test_first_not_due_release_with_predicate_keeps_the_not_due_kind():
    """A first not-due release carrying a predicate on a goal with no other hold is recorded as
    kind not-due, not other. RED on the old code: its plan put the predicate AFTER the release,
    so the goal met the kind check with no hold at all."""
    kind_of = _daemon_no_hold_kind()
    # the goal as a FIRST not-due release meets it: no recurring, no blocked_by, no defer_reason,
    # no deferred_until, no fire_when, no preconditions — the shape the old ordering produced.
    assert kind_of("not-due", {"id": "g-306-857"})[0] == "other"  # the retype the fix prevents
    # the goal after the plan's predicate step lands: goal-precondition-set.sh seeds a hold-free
    # goal with {outcomes: [], checks: [], preconditions: []} and appends the entry (its
    # NO_VERIFICATION), and verification.preconditions is one of the daemon's hold fields.
    stored = {"id": "g-306-857",
              "verification": {"outcomes": [], "checks": [], "preconditions": [json.loads(PRED)]}}
    assert kind_of("not-due", stored) == ("not-due", None)
    # and the plan is what puts the hold there first, in both window shapes.
    for holds in (True, False):
        steps = wrel.plan(ns(kind="not-due", gate="deploy lands", predicate_file="p"), PRED,
                          holds=holds)
        labels = [s[0] for s in steps]
        assert labels.index("predicate") < labels.index("release"), labels


def test_a_failed_predicate_write_stops_before_the_release():
    """A predicate write the writer refuses stops the run BEFORE the release and names the
    commands left (outcome 3). RED on the old code: the release ran first, so a refusal arrived
    after the claim was gone. Also pins that main() does not fire the misleading "released, but
    the defer is incomplete" warning when the FIRST step failed."""
    steps = wrel.plan(ns(kind="not-due", gate="deploy lands", predicate_file="p"), PRED)
    seen = []

    def run(script, args, stdin=None):
        seen.append(script)
        rc = 3 if script == "goal-precondition-set.sh" else 0
        return SimpleNamespace(returncode=rc, stdout="",
                               stderr="refused: the writer's own-artifact gate" if rc else "")
    done, rest = wrel.execute(steps, run=run)
    assert [d["step"] for d in done] == ["predicate"] and done[0]["ok"] is False
    assert seen == ["goal-precondition-set.sh"]  # the release never ran
    assert len(rest) == 3 and "goal-precondition-set.sh" in rest[0] \
        and "aspirations-release.sh" in rest[1] and "defer_reason" in rest[2]
