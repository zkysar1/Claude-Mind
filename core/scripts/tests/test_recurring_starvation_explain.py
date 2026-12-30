"""test_recurring_starvation_explain.py --  (gap-398) regression pins.

--explain prints the one-page triage packet for ONE recurring goal. What these pin:

  * scan() NAMES the disposition it gives each goal (the trace hook), and the hook
    changes nothing else: the same queue yields the same starved set and stats with
    and without it, and a diagnostic run (persist_parked=False) never writes the
    park log while still reading it;
  * the packet reports the detector's OWN disposition, the cadence signal's value
    from the selector's own function (an error shown as an error), a failed sweep
    as NOT READ, and a goal id found in both queues once per queue, labelled by
    whose queue it is;
  * rank, breakdown and the same-aspiration control come from a SAVED selection, an
    unreadable file reads as NOT READ and a compact one as UNKNOWN (never as
    absence), and only the file's base name is reported;
  * the CLI is read-only: --apply is refused and nothing is filed, a missing goal
    exits 2 and says what was read, and predicates run live (the probe variable).

Pattern follows test_recurring_starvation_parked_log.py (g-115-16927): importlib-load
the hyphenated module and monkeypatch _read_active so nothing touches a live queue,
the daemon or this agent's real park log.
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPT_DIR))

_spec = importlib.util.spec_from_file_location(
    "recurring_starvation_check_explain",
    str(SCRIPT_DIR / "recurring-starvation-check.py"),
)
rsc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rsc)

_PRESENT = str(Path(__file__).resolve())
_ABSENT = str(Path(__file__).resolve().parent / "definitely-not-here-explain.sentinel")
KEY = "world:g-999-01"
PROBE = "MIND_GOAL_SELECTOR_PROBE"

# The dispositions in which scan() has counted the goal in stats["examined"]:
# everything past the no-interval check, an unreadable anchor included.
EXAMINED = {"unreadable-anchor", "within-threshold", "cadence-parked", "deferred-until",
            "box-local-parked", "shelved", "recently-parked", "starved"}
# Row fields that move with the clock between two consecutive scans.
CLOCK_KEYS = {"age_hours", "ratio", "declared_ratio", "selector_excess_ratio"}


def _ago(hours: float) -> str:
    return (datetime.now() - timedelta(hours=hours)).replace(microsecond=0).isoformat()


def _at(hours: float) -> str:
    return (datetime.now() + timedelta(hours=hours)).replace(microsecond=0).isoformat()


def _goal(**over) -> dict:
    # breaks={} below: the basis stays the declared 6 h, so the threshold is 18 h
    # and a 100 h old anchor is far past it.
    g = {"id": "g-999-01", "title": "Recurring: synthetic sweep", "recurring": True,
         "status": "pending", "interval_hours": 6, "lastAchievedAt": _ago(100)}
    g.update(over)
    return g


def _gate(path: str, box_local=None) -> dict:
    g = {"type": "file_check", "path": path, "condition": "exists", "id": "pc-x"}
    if box_local is not None:
        g["box_local"] = box_local
    return g


@pytest.fixture(autouse=True)
def _isolate(monkeypatch):
    monkeypatch.delenv("MIND_AGENT", raising=False)
    # Set first so a test that runs the CLI (which sets it to 1 directly) is put
    # back to its original state at teardown. "0" is not the probe value ("1").
    monkeypatch.setenv(PROBE, "0")
    monkeypatch.setattr(rsc, "_read_active", lambda source: [])
    monkeypatch.setattr(rsc, "_parked_store_path", lambda: None)
    monkeypatch.setattr(rsc, "_load_break_actuals", lambda *a, **k: {})


def _install(monkeypatch, *goals, agent_goals=()):
    def read(source):
        if source == "world":
            return [{"id": "asp-999", "goals": list(goals)}]
        return [{"id": "asp-998", "goals": list(agent_goals)}] if agent_goals else []

    monkeypatch.setattr(rsc, "_read_active", read)


def _args(**over):
    base = dict(explain="g-999-01", source=None, selection=None, apply=False,
                output="human", multiplier=3.0)
    base.update(over)
    return SimpleNamespace(**base)


# -- the trace hook in scan() ------------------------------------------------

def _mixed_queue():
    return [
        ("g-t-starved", {}, "starved"),
        ("g-t-within", {"lastAchievedAt": _ago(1)}, "within-threshold"),
        ("g-t-nonrec", {"recurring": False}, "not-recurring"),
        ("g-t-status", {"status": "in-progress"}, "skip-status"),
        ("g-t-defer", {"defer_reason": "waiting on a peer"}, "defer-reason"),
        ("g-t-claimed", {"claimed_by": "bravo"}, "claimed"),
        ("g-t-nointerval", {"interval_hours": None}, "no-interval"),
        ("g-t-badstamp", {"lastAchievedAt": "not-a-timestamp"}, "unreadable-anchor"),
        ("g-t-cadence", {"cadence_signal": "demo_signal"}, "cadence-parked"),
        ("g-t-deferred", {"deferred_until": _at(48)}, "deferred-until"),
        ("g-t-shelved", {"fire_when": _gate(_ABSENT)}, "shelved"),
        ("g-t-boxlocal", {"fire_when": _gate(_ABSENT, box_local=True)},
         "box-local-parked"),
        ("g-t-recent", {"fire_when": _gate(_PRESENT, box_local=True)},
         "recently-parked"),
    ]


def _install_mixed(monkeypatch, *extra):
    goals = [_goal(id=gid, **over) for gid, over, _ in _mixed_queue()] + list(extra)
    _install(monkeypatch, *goals)
    monkeypatch.setattr(rsc, "evaluate_cadence_signal", lambda sig, goal: False)


def _park_log(tmp_path) -> Path:
    log = tmp_path / rsc.PARKED_STORE_NAME
    log.write_text(json.dumps({"world:g-t-recent": _ago(1)}), encoding="utf-8")
    return log


def test_trace_names_the_disposition_of_every_goal(monkeypatch, tmp_path):
    _install_mixed(monkeypatch)
    trace: dict = {}
    rsc.scan(3.0, breaks={}, trace=trace, parked_store=_park_log(tmp_path),
             persist_parked=False)
    got = {k.split(":", 1)[1]: v["disposition"] for k, v in trace.items()}
    assert got == {gid: want for gid, _, want in _mixed_queue()}


def test_trace_details_carry_what_the_loop_measured(monkeypatch, tmp_path):
    supp = _goal(id="g-t-supp", lastAchievedAt=_ago(30))
    _install_mixed(monkeypatch, supp)
    trace: dict = {}
    rsc.scan(3.0, breaks={"g-t-supp": [20.0, 20.0, 20.0]}, trace=trace,
             parked_store=_park_log(tmp_path), persist_parked=False)
    t = {k.split(":", 1)[1]: v for k, v in trace.items()}
    assert t["g-t-claimed"]["claimed_by"] == "bravo"
    assert t["g-t-status"]["status"] == "in-progress"
    assert t["g-t-nointerval"]["interval_hours"] == "None"
    assert t["g-t-badstamp"]["anchor_field"] == "lastAchievedAt"
    assert t["g-t-badstamp"]["anchor"] == "not-a-timestamp"
    assert t["g-t-cadence"]["reason"] == "signal-gate:demo_signal"
    assert t["g-t-deferred"]["deferred_until"]
    assert t["g-t-shelved"]["gate_type"] == "file_check"
    assert t["g-t-recent"]["hours_since_park"] == pytest.approx(1.0, abs=0.1)
    # The declared cadence alone would call this starved; a demonstrated p50 of 20 h
    # explains the age, and the trace says both facts ( defect 3).
    assert t["g-t-supp"] == {
        "disposition": "within-threshold", "age_hours": pytest.approx(30.0, abs=0.1),
        "limit_hours": 60.0, "basis_hours": 20.0, "basis_reason": "recent_actual_p50",
        "basis_measured": True, "basis_suppressed": True}
    within = t["g-t-within"]
    assert within["basis_hours"] == pytest.approx(6.0)
    assert (within["basis_reason"], within["basis_measured"],
            within["basis_suppressed"]) == ("interval", False, False)


def test_the_hook_changes_nothing_the_sweep_reports(monkeypatch):
    _install_mixed(monkeypatch)
    plain_starved, plain_stats = rsc.scan(3.0, breaks={}, parked_store=None)
    trace: dict = {}
    traced_starved, traced_stats = rsc.scan(3.0, breaks={}, trace=trace,
                                            parked_store=None)

    def strip(rows):
        return [{k: v for k, v in r.items() if k not in CLOCK_KEYS} for r in rows]

    assert plain_starved and strip(plain_starved) == strip(traced_starved)
    assert plain_stats == traced_stats
    assert plain_stats["examined"] == 8
    assert plain_stats["examined"] == sum(
        1 for v in trace.values() if v["disposition"] in EXAMINED)


def test_a_diagnostic_run_never_writes_the_park_log(monkeypatch, tmp_path):
    _install(monkeypatch, _goal(fire_when=_gate(_ABSENT, box_local=True)))
    quiet, loud = tmp_path / "quiet.json", tmp_path / "loud.json"
    rsc.scan(3.0, breaks={}, parked_store=quiet, persist_parked=False)
    rsc.scan(3.0, breaks={}, parked_store=loud)
    assert not quiet.exists()
    assert KEY in json.loads(loud.read_text(encoding="utf-8"))


def test_a_diagnostic_run_still_reads_the_park_log(monkeypatch, tmp_path):
    _install(monkeypatch, _goal(fire_when=_gate(_PRESENT, box_local=True)))
    log = tmp_path / "p.json"
    log.write_text(json.dumps({KEY: _ago(1)}), encoding="utf-8")
    trace: dict = {}
    starved, _ = rsc.scan(3.0, breaks={}, trace=trace, parked_store=log,
                          persist_parked=False)
    assert starved == [] and trace[KEY]["disposition"] == "recently-parked"


def test_the_packet_reads_the_park_log_and_never_writes_it(monkeypatch, tmp_path):
    log = tmp_path / rsc.PARKED_STORE_NAME
    monkeypatch.setattr(rsc, "_parked_store_path", lambda: log)
    _install(monkeypatch, _goal(fire_when=_gate(_ABSENT, box_local=True)))
    packet = rsc.build_packet("g-999-01", breaks={})
    assert packet["found"][0]["detector"]["disposition"] == "box-local-parked"
    assert not log.exists()
    log.write_text(json.dumps({KEY: _ago(1)}), encoding="utf-8")
    _install(monkeypatch, _goal(fire_when=_gate(_PRESENT, box_local=True)))
    packet = rsc.build_packet("g-999-01", breaks={})
    assert packet["found"][0]["detector"]["disposition"] == "recently-parked"


# -- the packet --------------------------------------------------------------

def test_packet_for_a_closed_signal_gate_leads_with_the_gate(monkeypatch):
    _install(monkeypatch, _goal(cadence_signal="demo_signal", interval_hours=2))
    monkeypatch.setattr(rsc, "evaluate_cadence_signal", lambda sig, goal: False)
    packet = rsc.build_packet("g-999-01", breaks={})
    g = packet["found"][0]
    assert g["gates"]["signal_value"] == "ABSENT"
    assert g["gates"]["selector_cadence_gate"] == "PARKED (signal-gate:demo_signal)"
    assert g["detector"]["disposition"] == "cadence-parked"
    text = rsc.render_packet(packet)
    assert "signal value" in text and "ABSENT" in text
    assert "NOT starved: the selector's own cadence gate parks it" in text
    assert "does not bear on why it has not fired" in text
    assert "The lane replaces the score, never a gate" in text


def test_packet_for_an_open_signal_gate_reads_present(monkeypatch):
    _install(monkeypatch, _goal(cadence_signal="demo_signal"))
    monkeypatch.setattr(rsc, "evaluate_cadence_signal", lambda sig, goal: True)
    g = rsc.build_packet("g-999-01", breaks={})["found"][0]
    assert g["gates"]["signal_value"] == "PRESENT"
    assert g["gates"]["selector_cadence_gate"] == "open"
    assert g["detector"]["disposition"] == "starved"
    assert "does not bear on why it has not fired" not in rsc.render_packet(
        {"found": [g]})


def test_packet_for_a_starved_goal_carries_the_detector_row(monkeypatch):
    _install(monkeypatch, _goal(executable_by_role="reducer", substantive_hits=3,
                                substantive_runs=5, achievedCount=9))
    packet = rsc.build_packet("g-999-01", breaks={})
    g = packet["found"][0]
    assert g["detector"]["disposition"] == "starved"
    assert g["detector"]["row"]["ratio"] > 3.0
    assert g["detector"]["row"]["basis_reason"] == "interval"
    text = rsc.render_packet(packet)
    assert "starved row:" in text
    assert "executable_by_role reducer" in text
    assert "substantive 3/5" in text
    assert "NOT RUN by this packet" in text
    assert g["control_run"] == {"skill": None, "run_by_packet": False}
    assert "no skill field" in text


def test_the_control_run_is_named_never_run(monkeypatch):
    _install(monkeypatch, _goal(skill="/demo-skill args"))
    packet = rsc.build_packet("g-999-01", breaks={})
    assert packet["found"][0]["control_run"] == {"skill": "/demo-skill args",
                                                 "run_by_packet": False}
    text = rsc.render_packet(packet)
    assert "skill: /demo-skill args" in text and "no skill field" not in text


def test_last_run_facts_come_from_the_record(monkeypatch):
    _install(monkeypatch, _goal(interval_hours=10, lastAchievedAt=_ago(25)))
    lr = rsc.build_packet("g-999-01", breaks={})["found"][0]["last_run"]
    assert lr["age_hours"] == pytest.approx(25.0, abs=0.2)
    assert lr["declared_ratio"] == pytest.approx(2.5, abs=0.05)
    assert lr["selector_excess_ratio"] == pytest.approx(1.5, abs=0.05)


def test_signal_value_is_present_absent_or_the_error(monkeypatch):
    goal = _goal(cadence_signal="demo_signal")
    monkeypatch.setattr(rsc, "evaluate_cadence_signal", lambda sig, g: True)
    assert rsc._explain_signal(goal) == "PRESENT"
    monkeypatch.setattr(rsc, "evaluate_cadence_signal", lambda sig, g: False)
    assert rsc._explain_signal(goal) == "ABSENT"

    def boom(sig, g):
        raise RuntimeError("probe broke")

    monkeypatch.setattr(rsc, "evaluate_cadence_signal", boom)
    assert rsc._explain_signal(goal) == "ERROR RuntimeError"
    assert rsc._explain_signal(_goal()) is None


def test_gate_rows_show_fails_and_errors_never_a_pass(monkeypatch):
    goal = _goal(fire_when=_gate(_ABSENT))
    assert rsc._explain_gate_rows(goal)[0]["reads"] == "FAILS"
    assert rsc._explain_gate_rows(_goal(fire_when=_gate(_PRESENT)))[0]["reads"] == "passes"
    skipped = _goal(fire_when=dict(_gate(_ABSENT), selector_skip=True))
    assert rsc._explain_gate_rows(skipped)[0]["reads"] == "skipped (selector_skip)"
    assert rsc._explain_gate_rows(_goal(
        fire_when=_gate(_PRESENT, box_local=True)))[0]["box_local"] is True

    def boom(*a, **k):
        raise RuntimeError("x")

    monkeypatch.setattr(rsc, "evaluate_all", boom)
    assert rsc._explain_gate_rows(goal)[0]["reads"] == "ERROR RuntimeError"


def test_a_failed_sweep_is_shown_not_read_as_clean(monkeypatch):
    _install(monkeypatch, _goal())

    def boom(*a, **k):
        raise RuntimeError("x")

    monkeypatch.setattr(rsc, "scan", boom)
    packet = rsc.build_packet("g-999-01", breaks={})
    det = packet["found"][0]["detector"]
    assert det["read"] is False and "RuntimeError" in det["note"]
    assert "NOT READ: the sweep raised RuntimeError" in rsc.render_packet(packet)


def test_a_goal_id_in_both_queues_is_labelled_per_queue(monkeypatch):
    monkeypatch.setenv("MIND_AGENT", "alpha-test")
    _install(monkeypatch, _goal(), agent_goals=(_goal(title="Recurring: agent copy"),))
    packet = rsc.build_packet("g-999-01", breaks={})
    assert [(g["source"], g["queue_owner"]) for g in packet["found"]] == [
        ("world", None), ("agent", "alpha-test")]
    text = rsc.render_packet(packet)
    assert "[world queue, asp-999]" in text
    assert "[agent queue of alpha-test, asp-998]" in text
    only = rsc.build_packet("g-999-01", "agent", breaks={})
    assert [g["source"] for g in only["found"]] == ["agent"]


# -- the lane ----------------------------------------------------------------

def test_lane_view_asks_the_lanes_own_predicate():
    now = datetime.now()
    due = rsc._explain_lane(_goal(dispatch_lane="always-run", interval_hours=2),
                            "world", now, "alpha")
    assert due["read"] and due["opted_in"] and due["would_pin_now"]
    assert due["hypothetical"] is False and due["overdue_x"] == pytest.approx(50.0, abs=0.5)
    hypo = rsc._explain_lane(_goal(interval_hours=2), "world", now, "alpha")
    assert hypo["hypothetical"] and hypo["would_pin_now"] and not hypo["opted_in"]
    other = rsc._explain_lane(_goal(dispatch_lane="always-run:bravo", interval_hours=2),
                              "world", now, "alpha")
    assert other["owner"] == "bravo" and not other["would_pin_now"]
    fresh = rsc._explain_lane(_goal(dispatch_lane="always-run", interval_hours=2,
                                    lastAchievedAt=_ago(0.5)), "world", now, "alpha")
    assert not fresh["would_pin_now"]
    claimed = rsc._explain_lane(_goal(dispatch_lane="always-run", interval_hours=2,
                                      claimed_by="bravo"), "world", now, "alpha")
    assert not claimed["would_pin_now"]


def test_lane_view_failure_is_shown_not_read_as_ineligible(monkeypatch):
    monkeypatch.setattr(rsc, "HERE", Path(__file__).resolve().parent / "no-such-dir")
    lane = rsc._explain_lane(_goal(), "world", datetime.now(), "alpha")
    assert lane["read"] is False and lane["error"]
    _install(monkeypatch, _goal())
    assert "NOT READ" in rsc.render_packet(rsc.build_packet("g-999-01", breaks={}))


# -- the saved selection -----------------------------------------------------

def _sel_rows():
    def row(gid, score, noise, asp="asp-999", src="world", rec=True):
        return {"goal_id": gid, "aspiration_id": asp, "source": src, "score": score,
                "recurring": rec, "exploration_params": {"noise_scale": 3},
                "breakdown": {"priority": 1.0, "recurring_urgency": 3.0,
                              "exploration_noise": noise, "starvation_boost": 0.0}}

    # File order is NOT rank order: the packet has to sort by score itself.
    return [row("g-999-02", 14.0, 0.0),                       # the true control
            row("g-999-03", 5.0, 0.0),
            row("g-other-1", 20.0, 0.1, asp="asp-111"),       # rank 1
            row("g-999-01", 15.0, 3.0),                       # the goal
            row("g-999-01", 13.0, 0.0, src="agent"),          # same id, other queue
            row("g-999-09", 14.5, 0.0, src="agent")]          # same aspiration, other queue


def _write_sel(tmp_path, rows=None, name="sel.json"):
    p = tmp_path / name
    p.write_text(json.dumps(_sel_rows() if rows is None else rows), encoding="utf-8")
    return p


def test_selection_gives_rank_noise_free_rank_terms_and_control(tmp_path):
    p = _write_sel(tmp_path)
    sel = rsc._explain_selection({"id": "g-999-01"}, "world", "asp-999", str(p))
    assert sel["read"] and sel["complete"] and sel["present"] and sel["rows"] == 6
    assert (sel["rank"], sel["score"]) == (2, 15.0)
    assert (sel["noise"], sel["noise_free_score"], sel["noise_free_rank"]) == (3.0, 12.0, 5)
    assert sel["rank1"] == {"goal_id": "g-other-1", "source": "world", "score": 20.0}
    # The control is the best OTHER row of the same aspiration AND queue: the agent
    # row  outranks it and shares the aspiration id, and is not the control.
    assert sel["control"] == {"goal_id": "g-999-02", "rank": 4, "score": 14.0,
                              "recurring": True}
    assert sel["same_aspiration_rows"] == 3
    names = [k for k, _ in sel["terms"]]
    assert names[-1] == "priority" and set(names) == {
        "recurring_urgency", "exploration_noise", "priority"}
    assert sel["terms_nonzero"] == 3
    assert sel["file"] == "sel.json"


def test_the_row_is_matched_on_id_and_queue(tmp_path):
    p = _write_sel(tmp_path)
    agent = rsc._explain_selection({"id": "g-999-01"}, "agent", "asp-999", str(p))
    assert agent["present"] and agent["rank"] == 5 and agent["score"] == 13.0
    assert agent["control"]["goal_id"] == "g-999-09" and agent["control"]["rank"] == 3
    solo = rsc._explain_selection({"id": "g-other-1"}, "world", "asp-111", str(p))
    assert solo["rank"] == 1 and "control" not in solo
    assert "none (it is the only row" in "\n".join(
        rsc._explain_render_selection(solo, False, None))


def test_absent_from_a_full_file_but_unknown_from_a_compact_one(tmp_path):
    rows = _sel_rows()
    full = _write_sel(tmp_path, rows, "full.json")
    compact = _write_sel(tmp_path, [{k: v for k, v in r.items()
                                     if k not in ("breakdown", "exploration_params")}
                                    for r in rows], "compact.json")
    ghost = {"id": "g-nope"}
    a = rsc._explain_selection(ghost, "world", "asp-999", str(full))
    b = rsc._explain_selection(ghost, "world", "asp-999", str(compact))
    assert (a["present"], a["complete"]) == (False, True)
    assert (b["present"], b["complete"]) == (False, False)
    assert "ABSENT" in "\n".join(rsc._explain_render_selection(a, False, None))
    text_b = "\n".join(rsc._explain_render_selection(b, False, None))
    assert "UNKNOWN" in text_b and "ABSENT" not in text_b


def test_absence_is_explained_by_design_when_a_gate_or_the_interval_says_so(tmp_path):
    p = _write_sel(tmp_path)
    sel = rsc._explain_selection({"id": "g-nope"}, "world", "asp-999", str(p))
    gated = "\n".join(rsc._explain_render_selection(sel, True, None))
    not_due = "\n".join(rsc._explain_render_selection(sel, False, False))
    unknown = "\n".join(rsc._explain_render_selection(sel, False, True))
    assert "a gate keeps the selector from handing it out" in gated
    assert "its interval has not elapsed" in not_due
    assert "read goal-selector.sh blocked" in unknown
    here = rsc._explain_selection({"id": "g-999-01"}, "world", "asp-999", str(p))
    assert "Rank does not bear on this goal" in "\n".join(
        rsc._explain_render_selection(here, True, None))
    assert "Rank does not bear on this goal" not in "\n".join(
        rsc._explain_render_selection(here, False, None))


@pytest.mark.parametrize("content", [None, "{not json", "{}", "[]", "[1, 2]"])
def test_an_unreadable_selection_is_not_read_never_absent(tmp_path, content):
    p = tmp_path / "bad.json"
    if content is not None:
        p.write_text(content, encoding="utf-8")
    sel = rsc._explain_selection({"id": "g-999-01"}, "world", "asp-999", str(p))
    assert sel["read"] is False and sel["file"] == "bad.json"
    assert "NOT READ" in "\n".join(rsc._explain_render_selection(sel, False, None))


def test_no_selection_file_says_how_to_make_one(monkeypatch):
    _install(monkeypatch, _goal())
    text = rsc.render_packet(rsc.build_packet("g-999-01", breaks={}))
    assert "NOT READ: no --selection file" in text
    assert "select --probe" in text


def test_only_the_base_name_of_the_selection_is_reported(monkeypatch, tmp_path):
    deep = tmp_path / "scratch-dir-with-a-session-id"
    deep.mkdir()
    p = _write_sel(deep)
    _install(monkeypatch, _goal())
    packet = rsc.build_packet("g-999-01", selection_path=str(p), breaks={})
    text = rsc.render_packet(packet) + json.dumps(packet, default=str)
    assert "sel.json" in text
    assert "scratch-dir-with-a-session-id" not in text


# -- the CLI -----------------------------------------------------------------

def test_a_missing_goal_exits_2_and_says_what_was_read(monkeypatch, capsys):
    _install(monkeypatch, _goal(id="g-999-77"))
    assert rsc._explain_main(_args()) == 2
    err = capsys.readouterr().err
    assert "NOT FOUND" in err and "1 aspirations, 1 goals" in err
    assert "NOT an all-clear" in err and "agent: NOT read" in err
    monkeypatch.setattr(rsc, "_read_active", lambda source: [])
    assert rsc._explain_main(_args()) == 2
    assert "READ FAILED OR EMPTY" in capsys.readouterr().err


def test_explain_refuses_apply_and_files_nothing(monkeypatch, capsys):
    _install(monkeypatch, _goal())

    def filed(*a, **k):
        raise AssertionError("--explain must never file an Unblock")

    monkeypatch.setattr(rsc, "_file_unblock", filed)
    assert rsc._explain_main(_args(apply=True)) == 2
    assert "read-only" in capsys.readouterr().err
    monkeypatch.setattr(sys, "argv", ["x", "--explain", "g-999-01", "--apply"])
    assert rsc.main() == 2


def test_main_prints_the_packet_and_runs_predicates_live(monkeypatch, capsys):
    _install(monkeypatch, _goal())
    monkeypatch.setattr(rsc, "_file_unblock",
                        lambda *a, **k: pytest.fail("--explain must not file"))
    monkeypatch.setattr(sys, "argv", ["x", "--explain", "g-999-01"])
    assert os.environ[PROBE] == "0"
    assert rsc.main() == 0
    out = capsys.readouterr().out
    assert out.startswith("PACKET g-999-01 [world queue, asp-999]")
    assert os.environ[PROBE] == "1"


def test_main_json_output_is_the_packet(monkeypatch, capsys):
    _install(monkeypatch, _goal())
    monkeypatch.setattr(sys, "argv", ["x", "--explain", "g-999-01", "--output", "json"])
    assert rsc.main() == 0
    data = json.loads(capsys.readouterr().out)
    assert data["goal_id"] == "g-999-01"
    assert data["found"][0]["detector"]["disposition"] == "starved"
    assert set(data["found"][0]) >= {"routing", "holds", "gates", "last_run",
                                     "detector", "lane", "selection", "control_run"}


def test_main_passes_the_selection_file_through(monkeypatch, capsys, tmp_path):
    _install(monkeypatch, _goal())
    p = _write_sel(tmp_path)
    monkeypatch.setattr(sys, "argv", ["x", "--explain", "g-999-01", "--selection", str(p)])
    assert rsc.main() == 0
    out = capsys.readouterr().out
    assert "sel.json" in out and "rank 2 of 6" in out


def test_source_flag_restricts_the_queue_read(monkeypatch, capsys):
    monkeypatch.setenv("MIND_AGENT", "alpha-test")
    _install(monkeypatch, _goal(), agent_goals=(_goal(),))
    monkeypatch.setattr(sys, "argv", ["x", "--explain", "g-999-01", "--source", "agent"])
    assert rsc.main() == 0
    out = capsys.readouterr().out
    assert "[agent queue of alpha-test, asp-998]" in out and "world queue" not in out


def test_source_and_selection_need_explain(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["x", "--source", "world"])
    assert rsc.main() == 2
    assert "need --explain" in capsys.readouterr().err


def test_the_mode_is_discoverable_from_help(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["x", "--help"])
    with pytest.raises(SystemExit) as exit_info:
        rsc.main()
    assert exit_info.value.code == 0
    out = capsys.readouterr().out
    assert "--explain" in out and "--selection" in out and "--source" in out


def test_the_mode_is_documented_in_the_module_docstring():
    doc = rsc.__doc__ or ""
    assert "--explain <goal-id>" in doc
    assert "READ-ONLY" in doc.upper()
