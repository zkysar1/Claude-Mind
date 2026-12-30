"""sprint-facts: the /sprint-planning facts sheet (item 62 of the research hub's
LLM-call inventory). Pins the arithmetic the model used to do by hand, and that
an unreadable source prints NOT READ rather than a zero."""
import importlib.util
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path

import pytest

from _bash_helpers import BASH

SCRIPTS = Path(__file__).resolve().parents[1]
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

spec = importlib.util.spec_from_file_location("_sprint_facts_uut", SCRIPTS / "sprint-facts.py")
sf = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sf)

NOW = datetime(2026, 12, 10, 12, 0, 0)


def test_selftest_passes(capsys):
    assert sf.main(["--selftest"]) == 0
    assert "OK" in capsys.readouterr().out


def test_terminal_statuses_come_from_aspirations():
    import aspirations
    assert sf.TERMINAL_GOAL_STATUSES == aspirations.TERMINAL_GOAL_STATUSES


def test_recurring_ratio_matches_the_guard_4732_formula():
    g = {"id": "g-9-1", "status": "pending", "recurring": True, "interval_hours": 4,
         "created_at": "2026-12-01T00:00:00Z", "lastAchievedAt": "2026-12-08T00:00:00",
         "achievedCount": 14}
    (r,) = sf.recurring_ratios([{"goals": [g]}], NOW)
    assert r["avg_gap_h"] == 12.0          # 168 h / 14
    assert r["fiction"] == 3.0             # 12 / 4
    assert r["stale"] == 5.0               # 60 h since / 12


def test_closed_recurring_goals_are_not_listed():
    g = {"id": "g-9-2", "status": "completed", "recurring": True, "interval_hours": 4}
    assert sf.recurring_ratios([{"goals": [g]}], NOW) == []


def test_zombie_needs_both_the_ratio_and_an_all_parked_remainder():
    live = {"id": "asp-3", "goals": [{"status": "completed"}] * 8
            + [{"id": "g-3-9", "status": "pending"}, {"id": "g-3-10", "status": "blocked"}]}
    parked = {"id": "asp-4", "goals": [{"status": "completed"}] * 8
              + [{"id": "g-4-9", "status": "pending", "defer_reason": "precondition_unmet: x"},
                 {"id": "g-4-10", "status": "blocked"}]}
    young = {"id": "asp-5", "goals": [{"status": "completed"}, {"id": "g-5-2", "status": "blocked"}]}
    assert [z["id"] for z in sf.zombie_candidates([live, parked, young])] == ["asp-4"]


def test_routing_counts_each_goal_once_across_agents():
    rows = {"alpha": [{"goal_id": "g-1", "intended_agent": "ghost"}],
            "bravo": [{"goal_id": "g-1", "intended_agent": "ghost"}]}
    r = sf.routing_mismatches(rows, ["alpha", "bravo"])
    assert r == {"rows": 1, "intended_agent_present": 1, "mismatches": {"ghost": ["g-1"]}}


def test_unreadable_sources_print_not_read(monkeypatch, capsys):
    def fake_run(argv, agent=None, timeout=sf.TIMEOUT_S):
        name = Path(argv[1]).name
        if name == "team-state-read.sh":
            return json.dumps({"agent_status": {"alpha": {}}}), None
        if name == "aspirations-read.sh":
            return json.dumps([{"id": "asp-1", "goals": [{"id": "g-1-1", "status": "pending"}]}]), None
        if name == "goal-selector.sh":
            return None, "exit 1: daemon down"
        return None, "exit 2: no world"

    monkeypatch.setattr(sf, "_run", fake_run)
    monkeypatch.setenv("MIND_AGENT", "alpha")
    assert sf.main([]) == 0
    out = capsys.readouterr().out
    assert "NOT READ alpha selector: exit 1: daemon down" in out
    assert "flow ledger (verbatim): NOT READ" in out
    assert "NOT READ tier counts: exit 2: no world" in out
    assert "non_terminal_goals 2" in out    # world + alpha's queue, same fixture
    assert "selectable_for_alpha NOT READ" in out       # never a bare None or 0 (PR 833 note 2)


def test_unknown_argument_is_refused(capsys):
    assert sf.main(["--bogus"]) == 2


def test_every_selector_call_is_a_read_only_probe(monkeypatch, capsys):
    """A plain select writes the probed agent's drain-lane state, scorer verdict
    and applications_log entry even for a resident partner; only --probe writes
    nothing (g-115-15747). The sheet says it reads only, so every roster agent's
    selector call, the caller's own included, must carry --probe."""
    calls, timeouts = [], []

    def fake_run(argv, agent=None, timeout=sf.TIMEOUT_S):
        name = Path(argv[1]).name
        if name == "team-state-read.sh":
            return json.dumps({"agent_status": {"alpha": {}, "bravo": {}, "charlie": {}}}), None
        if name == "aspirations-read.sh":
            return "[]", None
        if name == "goal-selector.sh":
            calls.append((agent, list(argv[2:])))
            timeouts.append(timeout)
            return json.dumps([{"goal_id": f"g-{agent}", "score": 1.0, "title": "t"}]), None
        return "ok", None

    monkeypatch.setattr(sf, "_run", fake_run)
    monkeypatch.setenv("MIND_AGENT", "alpha")
    assert sf.main([]) == 0
    out = capsys.readouterr().out
    assert sorted(a for a, _ in calls) == ["alpha", "bravo", "charlie"]
    for agent, args in calls:
        assert args[0] == "select" and "--probe" in args, (agent, args)
    # The probe's rows feed the same facts as before.
    assert "selectable_for_alpha 1" in out
    assert "top 10 for bravo:" in out and "g-bravo" in out
    # A probe can pass 120 s on a loaded box: the selector gets SELECTOR_TIMEOUT_S, the rest share a budget.
    assert timeouts == [sf.SELECTOR_TIMEOUT_S] * 3 and sf.SELECTOR_TIMEOUT_S > sf.TIMEOUT_S


def test_the_selector_probes_run_side_by_side(monkeypatch, capsys):
    import threading
    started, gate = [], threading.Barrier(3, timeout=10)

    def fake_run(argv, agent=None, timeout=sf.TIMEOUT_S):
        name = Path(argv[1]).name
        if name == "team-state-read.sh":
            return json.dumps({"agent_status": {"alpha": {}, "bravo": {}, "charlie": {}}}), None
        if name == "goal-selector.sh":
            started.append(agent)
            gate.wait()   # breaks (and the test fails) unless all three probes are running at once
            return json.dumps([{"goal_id": f"g-{agent}", "score": 1.0, "title": "t"}]), None
        return "[]", None

    monkeypatch.setattr(sf, "_run", fake_run)
    monkeypatch.setenv("MIND_AGENT", "alpha")
    assert sf.main([]) == 0
    out = capsys.readouterr().out
    assert sorted(started) == ["alpha", "bravo", "charlie"]
    for a in ("alpha", "bravo", "charlie"):
        assert "NOT READ %s selector" % a not in out


def test_the_skill_gives_the_sheet_the_bash_timeout():
    skill = (SCRIPTS.parents[1] / ".claude" / "skills" / "sprint-planning" / "SKILL.md").read_text(encoding="utf-8")
    assert "`bash core/scripts/sprint-facts.sh` (reads only; Bash timeout 600000)" in skill


def test_the_other_reads_share_one_budget_and_a_spent_one_is_not_read(monkeypatch, capsys):
    """Each read but the selector had its own 120 s, one after another, so the call could pass
    the Bash tool's 600 s cap and lose the whole sheet (alpha, PR 818). They share
    OTHERS_BUDGET_S by the clock; a read it cannot cover is NOT READ, never a zero."""
    now, others, probes = [0.0], [], []

    def fake_run(argv, agent=None, timeout=sf.TIMEOUT_S):
        name = Path(argv[1]).name
        if name == "goal-selector.sh":
            probes.append(timeout)
            return json.dumps([{"goal_id": "g-1", "score": 1.0, "title": "t"}]), None
        others.append((name, timeout))
        if name == "team-state-read.sh":
            now[0] += 1
            return json.dumps({"agent_status": {"alpha": {}, "bravo": {}}}), None
        now[0] += timeout          # the world aspirations read times out, its kill included
        return None, "TimeoutExpired: timed out"

    monkeypatch.setattr(sf, "_run", fake_run)
    monkeypatch.setenv("MIND_AGENT", "alpha")
    f = sf.gather(10, clock=lambda: now[0])
    budget, cap, world = sf.OTHERS_BUDGET_S, sf.OTHER_READ_CAP_S, sf.WORLD_READ_CAP_S
    # Each read gets at most its cap (PR 833 note 2; the world queue its own, larger one),
    # and the last what is left of the budget.
    assert others == [("team-state-read.sh", cap), ("aspirations-read.sh", world),
                      ("aspirations-read.sh", budget - 1 - world)]
    assert probes == [sf.SELECTOR_TIMEOUT_S] * 2        # the probes keep their own limit
    spent = "not run: the %d s shared by the reads other than the selector was spent" % budget
    assert f["not_read"]["bravo aspirations"] == spent
    for k in ("flow ledger", "tier counts"):
        assert f["not_read"][k] == spent
    assert f["flow_ledger"] is None and f["tiers"] is None
    sheet = sf.render(f, 10)
    assert "NOT READ tier counts: " + spent in sheet and "flow ledger (verbatim): NOT READ" in sheet


def test_the_world_read_gets_room_and_leaves_some_for_the_rest():
    """The world queue read took up to 33.9 s on a Windows box, past the 30 s cap (alpha, PR 833)."""
    assert sf.WORLD_READ_CAP_S >= 45
    assert sf.OTHERS_BUDGET_S - sf.OTHER_READ_CAP_S - sf.WORLD_READ_CAP_S >= 0
    assert sf.OTHERS_BUDGET_S - 1 - sf.WORLD_READ_CAP_S >= 25     # a quick team-state read, then the rest


@pytest.mark.parametrize("unread, lead", [
    ("world", "counts: NOT READ in full (not read: world aspirations); over what was read:"),
    ("bravo", "counts: NOT READ in full (not read: bravo aspirations); over what was read:"),
])
def test_an_unread_queue_is_named_before_the_counts(monkeypatch, unread, lead):
    """The lead-ins for an unread world queue and an unread agent queue (alpha, PR 833 note 3)."""
    def fake_run(argv, agent=None, timeout=sf.TIMEOUT_S):
        name = Path(argv[1]).name
        if name == "team-state-read.sh":
            return json.dumps({"agent_status": {"alpha": {}, "bravo": {}}}), None
        if name == "goal-selector.sh":
            return json.dumps([{"goal_id": "g-1-1", "score": 1.0, "title": "t"}]), None
        if name == "aspirations-read.sh":
            who = agent if "--source" in argv else "world"
            if who == unread:
                return None, "TimeoutExpired: timed out"
            return json.dumps([{"id": "asp-%s" % who, "goals": [{"id": "g-1-1", "status": "pending"}]}]), None
        return "tier 1: 4", None

    monkeypatch.setattr(sf, "_run", fake_run)
    monkeypatch.setenv("MIND_AGENT", "alpha")
    sheet = sf.render(sf.gather(10), 10)
    assert lead in sheet
    assert "active_aspirations 2" in sheet


def test_the_budgets_fit_under_the_bash_cap():
    # The probes and the other reads, each with a Windows kill's two bounded waits, inside 600 s.
    assert sf.SELECTOR_TIMEOUT_S + sf.OTHERS_BUDGET_S + 4 * sf.REAP_S < 600


def _windows(monkeypatch, fake):
    """Take sprint-facts' Windows branch (no killpg) with _proc_tree replaced by ``fake``."""
    monkeypatch.delattr(sf.os, "killpg", raising=False)
    monkeypatch.setattr(sf, "run_with_tree_kill", fake)
    monkeypatch.setattr(sf.subprocess, "Popen", lambda *a, **k: pytest.fail("Popen outside _proc_tree"))


def test_windows_reads_go_through_the_job_object_tree_kill(monkeypatch):
    """taskkill /T lost the link at the bash shim `python3` is on Windows, so the python
    behind a timed-out read ran on (alpha, PR 833 note 1). The read goes through
    _proc_tree.run_with_tree_kill, whose Job Object holds the whole tree."""
    seen = []

    def fake(run, argv, **kw):
        seen.append((run, argv, kw))
        raise sf.subprocess.TimeoutExpired(argv, kw["timeout"])

    _windows(monkeypatch, fake)
    argv = [sys.executable, "-c", "pass"]
    out, err = sf._run(argv, agent="alpha", timeout=7)
    assert out is None and err.startswith("TimeoutExpired"), err
    ((run, got, kw),) = seen
    assert run is sf.subprocess.run and got == argv          # the stdlib run: _proc_tree's job path
    assert kw["timeout"] == 7 and kw["capture_output"] and kw["text"]
    assert kw["env"]["MIND_AGENT"] == kw["env"]["MIND_AGENT"] == "alpha"


def test_windows_reads_keep_the_result_rules(monkeypatch):
    done = sf.subprocess.CompletedProcess
    results = iter([done(["x"], 0, "[1]\n", ""), done(["x"], 3, "", "boom\n")])
    _windows(monkeypatch, lambda run, argv, **kw: next(results))
    assert sf._run(["x"]) == ("[1]\n", None)
    assert sf._run(["x"]) == (None, "exit 3: boom")


def test_the_windows_reap_fits_the_budget_arithmetic():
    # A timed-out Windows read runs at most _proc_tree's grace past its limit (PR 833 note 4).
    import _proc_tree
    assert _proc_tree._REAP_GRACE_S <= sf.REAP_S
    assert sf.SELECTOR_TIMEOUT_S + sf.OTHERS_BUDGET_S + 2 * sf.REAP_S < 600


def test_a_hung_first_read_leaves_budget_for_the_reads_after_it(monkeypatch):
    """A hung team-state read took all 80 s: no other read ran and the sheet printed
    `active_aspirations 0` and `0 open` (alpha, PR 833 note 2). It now takes the cap and
    the world aspirations, the flow ledger and the tiers are still read."""
    now, ran = [0.0], []

    def fake_run(argv, agent=None, timeout=sf.TIMEOUT_S):
        name = Path(argv[1]).name
        ran.append(name)
        if name == "team-state-read.sh":
            now[0] += timeout + sf.REAP_S                   # hung: its limit and the kill
            return None, "TimeoutExpired: timed out"
        now[0] += 1
        if name == "aspirations-read.sh":
            return json.dumps([{"id": "asp-1", "goals": [{"id": "g-1-1", "status": "pending"}]}]), None
        return "tier 1: 4", None

    monkeypatch.setattr(sf, "_run", fake_run)
    f = sf.gather(10, clock=lambda: now[0])
    assert ran == ["team-state-read.sh", "aspirations-read.sh", "groom-tiers.sh"]
    assert "world aspirations" not in f["not_read"] and f["tiers"] == "tier 1: 4"
    sheet = sf.render(f, 10)
    # The world was read but no agent queue was: the counts say so before the numbers.
    assert "counts: NOT READ in full (not read: the agents' queues (roster NOT READ)); over what was read:" in sheet
    assert "active_aspirations 1" in sheet and "routing: NOT READ" in sheet


def test_counts_from_reads_that_did_not_happen_print_not_read_never_zero(monkeypatch):
    """The owner's rule (guard-963): a script that cannot read its input never reports a
    confident empty or zero. With the roster and the world aspirations unread, no count,
    list length or routing figure on the sheet is a number."""
    def fake_run(argv, agent=None, timeout=sf.TIMEOUT_S):
        name = Path(argv[1]).name
        if name in ("team-state-read.sh", "aspirations-read.sh"):
            return None, "TimeoutExpired: timed out"
        return "tier 1: 4", None

    monkeypatch.setattr(sf, "_run", fake_run)
    monkeypatch.setenv("MIND_AGENT", "alpha")
    f = sf.gather(10)
    assert set(f["counts"].values()) == {None} and f["recurring"] is None and f["zombies"] is None
    sheet = sf.render(f, 10)
    assert "active_aspirations NOT READ" in sheet and "selectable_for_alpha NOT READ" in sheet
    assert "zombie candidates (completion >= 0.8, rest blocked or deferred): NOT READ" in sheet
    assert "stale = since last / avg gap): NOT READ" in sheet
    assert "routing: NOT READ" in sheet
    for line in sheet.splitlines():
        if line.startswith(("counts:", "recurring", "zombie", "routing")):
            assert " 0" not in line.replace("0.8", ""), line
    out = json.loads(json.dumps(f))                         # --json: null, not 0
    assert out["counts"]["active_aspirations"] is None


def test_a_selector_that_was_not_read_marks_routing_partial(monkeypatch):
    def fake_run(argv, agent=None, timeout=sf.TIMEOUT_S):
        name = Path(argv[1]).name
        if name == "team-state-read.sh":
            return json.dumps({"agent_status": {"alpha": {}, "bravo": {}}}), None
        if name == "goal-selector.sh":
            if agent == "bravo":
                return None, "TimeoutExpired: timed out"
            return json.dumps([{"goal_id": "g-1", "score": 1.0, "intended_agent": "ghost"}]), None
        if name == "aspirations-read.sh":
            return "[]", None
        return "ok", None

    monkeypatch.setattr(sf, "_run", fake_run)
    monkeypatch.setenv("MIND_AGENT", "alpha")
    sheet = sf.render(sf.gather(10), 10)
    assert "routing: NOT READ in full (not read: bravo selector); over what was read: 1 unlisted" in sheet
    assert "counts: active_aspirations 0," in sheet          # every aspiration read happened: a true zero


def test_the_linked_group_leaves_out_a_disowned_daemon_and_other_groups():
    table = {100: (50, 100),     # the read (its own group)
             101: (100, 100),    # bash's python child
             102: (101, 100),    # its child
             200: (1, 100),      # a daemon the read spawned and disowned: same group, parent now init
             201: (200, 100),    # the daemon's own worker
             300: (100, 300)}    # a child that made its own group
    assert sf._linked_group(100, table) == {100, 101, 102}


def _stat(pid):
    """(state, pgid) of a pid, or None once it is gone."""
    try:
        f = Path("/proc/%d/stat" % pid).read_text().rsplit(") ", 1)[1].split()
        return f[0], int(f[2])
    except (OSError, IndexError):
        return None


def _wait_for(path, limit=10):
    deadline = time.monotonic() + limit
    while not (path.exists() and path.read_text().strip()):
        assert time.monotonic() < deadline, path
        time.sleep(0.05)
    return [int(x) for x in path.read_text().split()]


@pytest.mark.skipif(not hasattr(os, "killpg") or not Path("/proc").is_dir(), reason="POSIX with /proc")
def test_a_timeout_spares_a_daemon_the_read_spawned(tmp_path):
    """rt_spawn (_runtime.sh) starts the shared daemon with `cmd & disown` in a subshell,
    no session of its own, so it shares the read's process group, and killpg killed it
    (alpha, PR 833 note 3). The same spawn shape with a stub daemon: the read's own python
    dies at the limit, the daemon keeps running. No real daemon is started."""
    sleeper = tmp_path / "sleeper.py"
    sleeper.write_text("import os, sys, time\n"
                       "open(sys.argv[1], 'w').write('%d %d' % (os.getpid(), os.getpgrp()))\n"
                       "time.sleep(60)\n")
    daemon_pid, child_pid = tmp_path / "daemon.pid", tmp_path / "child.pid"
    read = tmp_path / "read.sh"
    read.write_text("(\n"
                    "    cd / || exit 1\n"
                    "    \"$1\" \"$2\" \"$3\" </dev/null >> \"$5\" 2>&1 &\n"
                    "    disown $! 2>/dev/null || true\n"
                    ") >/dev/null 2>&1\n"
                    "\"$1\" \"$2\" \"$4\"\n")
    dpid = None
    try:
        out, err = sf._run([BASH, str(read), sys.executable, str(sleeper), str(daemon_pid),
                            str(child_pid), str(tmp_path / "daemon.log")], timeout=3)
        assert out is None and err.startswith("TimeoutExpired"), err
        dpid, dgroup = _wait_for(daemon_pid)
        cpid, cgroup = _wait_for(child_pid)
        assert dgroup == cgroup        # the daemon was in the read's group: killpg would reach it
        deadline = time.monotonic() + 5
        while (_stat(cpid) or ("Z",))[0] not in ("Z", "X"):
            assert time.monotonic() < deadline, "the read's python %d still running" % cpid
            time.sleep(0.05)
        state = _stat(dpid)
        assert state is not None and state[0] not in ("Z", "X"), "the daemon %d was killed" % dpid
    finally:
        if dpid is None and daemon_pid.exists() and daemon_pid.read_text().strip():
            dpid = int(daemon_pid.read_text().split()[0])
        if dpid:
            try:
                os.kill(dpid, 9)
            except OSError:
                pass


@pytest.mark.skipif(not hasattr(os, "killpg") or not Path("/proc").is_dir(), reason="POSIX with /proc")
def test_a_timeout_kills_the_grandchild_holding_the_pipe(tmp_path):
    # The child starts a grandchild that inherits stdout and sleeps; the read must come back at its
    # limit and leave no grandchild running.
    pid_file = tmp_path / "grandchild.pid"
    grandchild = tmp_path / "grandchild.py"
    grandchild.write_text("import os, sys, time\nopen(sys.argv[1], 'w').write(str(os.getpid()))\ntime.sleep(60)\n")
    child = tmp_path / "child.py"
    child.write_text("import subprocess, sys, time\n"
                     "subprocess.Popen([sys.executable, sys.argv[1], sys.argv[2]])\ntime.sleep(60)\n")
    t0 = time.monotonic()
    out, err = sf._run([sys.executable, str(child), str(grandchild), str(pid_file)], timeout=2)
    took = time.monotonic() - t0
    assert out is None and err.startswith("TimeoutExpired"), err
    assert took < 2 + sf.REAP_S, took
    pid = int(pid_file.read_text())
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        stat = Path("/proc/%d/stat" % pid)
        try:
            if stat.read_text().split(") ")[1].split()[0] in ("Z", "X"):
                break
        except (OSError, IndexError):
            break                                             # gone
        time.sleep(0.05)
    else:
        raise AssertionError("grandchild %d still running" % pid)
