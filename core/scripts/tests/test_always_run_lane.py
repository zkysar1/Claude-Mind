"""Tests for always-run-lane.py decide() ()."""
import datetime as dt
import importlib.util
import json
import os
import subprocess

_HERE = os.path.dirname(os.path.abspath(__file__))
_spec = importlib.util.spec_from_file_location(
    "always_run_lane", os.path.join(_HERE, "..", "always-run-lane.py"))
arl = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(arl)

NOW = dt.datetime(2026, 9, 26, 12, 0, 0)


def goal(**kw):
    base = {"id": "g-900-01", "source": "world", "recurring": True, "status": "pending",
            "interval_hours": 36, "lastAchievedAt": "2026-09-21T12:00:00",
            "dispatch_lane": "always-run"}
    base.update(kw)
    return base


def test_overdue_goal_is_pinned():
    r = arl.decide([goal()], NOW, "alpha")
    assert r["pin"] == "g-900-01"
    assert r["overdue_x"] == round(120 / 36, 2)


def test_not_yet_due_is_not_pinned():
    r = arl.decide([goal(lastAchievedAt="2026-09-26T00:00:00")], NOW, "alpha")
    assert r["pin"] is None and r["due"] == []


def test_never_achieved_counts_as_due():
    r = arl.decide([goal(lastAchievedAt=None)], NOW, "alpha")
    assert r["pin"] == "g-900-01" and r["overdue_x"] == "never"


def test_owner_scoped_lane_pins_only_for_its_owner():
    g = goal(dispatch_lane="always-run:bravo")
    assert arl.decide([g], NOW, "bravo")["pin"] == "g-900-01"
    assert arl.decide([g], NOW, "alpha")["pin"] is None


def test_gated_states_are_never_pinned():
    for kw in ({"status": "in-progress"}, {"status": "blocked"},
               {"claimed_by": "zeta"}, {"defer_reason": "precondition_unmet: x"},
               {"recurring": False}, {"dispatch_lane": None},
               {"dispatch_lane": "always-run:"}, {"interval_hours": 0}):
        assert arl.decide([goal(**kw)], NOW, "alpha")["pin"] is None, kw


def test_own_claim_does_not_block_the_pin():
    assert arl.decide([goal(claimed_by="alpha")], NOW, "alpha")["pin"] == "g-900-01"


def test_most_overdue_wins_and_due_set_is_ordered():
    a = goal(id="g-900-01", lastAchievedAt="2026-09-24T12:00:00")  # 48h / 36h
    b = goal(id="g-900-02", lastAchievedAt="2026-09-20T12:00:00")  # 144h / 36h
    r = arl.decide([a, b], NOW, "alpha")
    assert r["pin"] == "g-900-02" and r["due"] == ["g-900-02", "g-900-01"]


def test_main_fails_open_without_an_agent(capsys):
    assert arl.main(["--agent", ""]) == 0
    out = capsys.readouterr().out
    assert '"pin": null' in out and '"error"' in out


def _stub_run(monkeypatch, stdout="", stderr=""):
    monkeypatch.setattr(arl.subprocess, "run", lambda *a, **kw: subprocess.CompletedProcess(
        a[0], 0, stdout=stdout, stderr=stderr))


def test_query_keeps_goals_when_a_narrative_quotes_the_refusal_token(monkeypatch):
    quoting = goal(progress_note="7 of 10 rows were unknown_goal_field refusals")
    _stub_run(monkeypatch, stdout=json.dumps([quoting, goal(id="g-900-02")]))
    assert [g["id"] for g in arl._query("always-run")] == ["g-900-01", "g-900-02"]


def test_query_reads_a_real_refusal_as_an_empty_set(monkeypatch):
    _stub_run(monkeypatch, stderr="400 unknown_goal_field: dispatch_lane")
    assert arl._query("always-run") == []
    _stub_run(monkeypatch, stdout=json.dumps({"error": "unknown_goal_field"}))
    assert arl._query("always-run") == []


# --- yield rule () ---------------------------------------------------
K = arl.YIELD_AFTER_PINS
CEILING = arl.YIELD_OVERDUE_CEILING
ROOT = os.path.abspath(os.path.join(_HERE, "..", "..", ".."))


def lane_result(x=1.26, pin="g-900-01"):
    return {"pin": pin, "source": "world", "overdue_x": x, "due": [pin], "scanned": 1}


def select_n(n, qualifies=True, x=1.26, top="g-900-99", state=None, pin="g-900-01"):
    """Feed n back-to-back selections through apply_yield -> (decisions, state)."""
    decisions, state = [], state or {}
    for _ in range(n):
        out, state = arl.apply_yield(lane_result(x, pin), top, qualifies, state)
        decisions.append(out)
    return decisions, state


def test_no_protected_top_never_yields():
    decisions, state = select_n(3 * K, qualifies=False)
    assert all(d["pin"] == "g-900-01" and d["yield"] is False for d in decisions)
    assert state["consecutive"] == 0


def test_fewer_than_k_consecutive_pins_do_not_yield():
    decisions, state = select_n(K)
    assert [d["pin"] for d in decisions] == ["g-900-01"] * K
    assert [d["consecutive"] for d in decisions] == list(range(K))
    assert state["consecutive"] == K


def test_yields_after_exactly_k_consecutive_pins():
    decisions, state = select_n(K + 1)
    last = decisions[-1]
    assert last["yield"] is True and last["pin"] is None and last["source"] is None
    assert last["yield_to"] == "g-900-99" and last["yielded_pin"] == "g-900-01"
    assert last["yielded_overdue_x"] == 1.26 and last["consecutive"] == K
    assert state == {"consecutive": 0, "last": "yield", "last_top": "g-900-99"}


def test_pin_at_or_past_the_ceiling_never_yields():
    for x in (CEILING, CEILING + 0.5, "never"):
        decisions, state = select_n(3 * K, x=x)
        assert all(d["yield"] is False and d["pin"] == "g-900-01" for d in decisions), x
        assert state["consecutive"] == 3 * K, x


def test_yield_lands_on_the_first_selection_under_the_ceiling():
    _, state = select_n(K, x=CEILING + 0.5)
    out, state = arl.apply_yield(lane_result(CEILING + 0.5), "g-900-99", True, state)
    assert out["yield"] is False and out["pin"] == "g-900-01"
    out, state = arl.apply_yield(lane_result(CEILING - 0.01), "g-900-99", True, state)
    assert out["yield"] is True and out["consecutive"] == K + 1


def test_streak_restarts_after_a_yield():
    decisions, _ = select_n(2 * (K + 1))
    assert [d["yield"] for d in decisions] == ([False] * K + [True]) * 2


def test_a_selection_that_displaced_nothing_breaks_the_streak():
    _, state = select_n(K - 1)
    _, state = select_n(1, qualifies=False, state=state)
    assert state["consecutive"] == 0
    decisions, _ = select_n(K, state=state)
    assert not any(d["yield"] for d in decisions)


def test_a_rotating_top_does_not_reset_the_streak():
    state, yields = {}, []
    for i in range(K + 1):
        out, state = arl.apply_yield(lane_result(), f"g-900-{10 + i}", True, state)
        yields.append(out["yield"])
    assert yields == [False] * K + [True]


def test_no_pin_or_a_pin_equal_to_the_top_displaces_nothing():
    _, state = select_n(K)
    nothing_due = {"pin": None, "source": None, "overdue_x": None, "due": []}
    out, state = arl.apply_yield(nothing_due, "g-900-99", True, state)
    assert out["yield"] is False and state["consecutive"] == 0
    _, state = select_n(K)
    out, state = arl.apply_yield(lane_result(), "g-900-01", True, state)
    assert out["pin"] == "g-900-01" and out["yield"] is False and state["consecutive"] == 0


def test_unreadable_state_counts_from_zero():
    for bad in (None, [], {"consecutive": "3"}, {"consecutive": -2}, {"consecutive": True}):
        out, _ = arl.apply_yield(lane_result(), "g-900-99", True, bad)
        assert out["consecutive"] == 0 and out["yield"] is False, bad


def test_apply_yield_does_not_mutate_its_inputs():
    r, s = lane_result(), {"consecutive": K}
    arl.apply_yield(r, "g-900-99", True, s)
    assert r == lane_result() and s == {"consecutive": K}


def test_reconstructed_release_cut_sequence_is_claimed_at_selection_k_plus_one():
    """A RECONSTRUCTION, not a replay.  asked for a replay of the ten
    selections it424-it433, and those rows no longer exist: the earliest row of the
    authoritative bravo diary read on 2026-11-01 was 2026-11-01T12:41:22, its journal
    for 2026-10-19..21 holds fresh-eyes decisions and no selections, and the reducer
    diaries rotate. What the goal recorded survives: at every one of those selections
    the scorer's index 0 was the same HIGH reducer-only release-cut goal and the pin
    was a recurring lane goal; the one overdue multiple it recorded is 1.26x (it434).
    Feed that sequence through the rule: the top is claimed at the K+1th selection,
    where today it is never claimed."""
    state, claimed_at = {}, None
    for n in range(1, 11):
        out, state = arl.apply_yield(lane_result(1.26), "g-115-12793", True, state)
        if out["yield"]:
            claimed_at = n
            break
    assert claimed_at == K + 1


def reducer_goal(**kw):
    base = {"id": "g-900-99", "priority": "HIGH", "executable_by_role": "reducer",
            "intended_agent": "either"}
    base.update(kw)
    return base


def never_routed(intended, agent):
    return False


def test_protected_top_needs_high_reducer_only_and_claimable():
    def prot(rec, away=never_routed):
        return arl.protected_top(rec, "alpha", routes_away=away)
    assert prot(reducer_goal()) and prot(reducer_goal(priority="high"))
    assert not prot(reducer_goal(priority="MEDIUM"))
    assert not prot(reducer_goal(executable_by_role=None))
    assert not prot(reducer_goal(executable_by_role="worker"))
    assert not prot(reducer_goal(), away=lambda intended, agent: True)
    assert not prot(None) and not prot("g-900-99") and not prot({})


def test_protected_top_hands_the_routing_test_the_goal_and_the_agent():
    seen = []
    arl.protected_top(reducer_goal(intended_agent="bravo"), "alpha",
                      routes_away=lambda intended, agent: seen.append((intended, agent)) or False)
    assert seen == [("bravo", "alpha")]


def test_protected_top_fails_open_to_no_yield(capsys):
    def boom(intended, agent):
        raise RuntimeError("roster unreadable")
    assert arl.protected_top(reducer_goal(), "alpha", routes_away=boom) is False
    assert "protected_top unreadable" in capsys.readouterr().err


# --- a HIGH goal in a strategic_focus lane also stops the streak () ---------
FOCUS = ({"asp-901", "asp-902"}, {"asp-902": {"critical"}})


def focus_goal(**kw):
    base = {"id": "g-901-05", "asp_id": "asp-901", "priority": "HIGH",
            "executable_by_role": None, "intended_agent": "bravo"}
    base.update(kw)
    return base


def test_protected_top_qualifies_a_high_goal_the_focus_directive_covers(monkeypatch):
    monkeypatch.setattr(arl, "_read_focus", lambda: FOCUS, raising=False)

    def prot(rec, away=never_routed):
        return arl.protected_top(rec, "bravo", routes_away=away)
    assert prot(focus_goal()) and prot(focus_goal(asp_id="asp-902", tags=["critical"]))
    assert not prot(focus_goal(asp_id="asp-902", tags=["follow-on"]))  # scoped lane, no scope tag
    assert not prot(focus_goal(asp_id="asp-903"))                      # not a focus lane
    assert not prot(focus_goal(asp_id=None))
    assert not prot(focus_goal(priority="MEDIUM"))
    assert not prot(focus_goal(), away=lambda intended, agent: True)   # routed to a peer


def test_no_focus_directive_leaves_the_reducer_only_rule(monkeypatch):
    monkeypatch.setattr(arl, "_read_focus", lambda: (set(), {}), raising=False)
    assert not arl.protected_top(focus_goal(), "bravo", routes_away=never_routed)
    assert arl.protected_top(reducer_goal(), "alpha", routes_away=never_routed)


def test_an_unreadable_focus_directive_falls_back_to_no_yield(monkeypatch, capsys):
    def boom():
        raise RuntimeError("team state unreadable")
    monkeypatch.setattr(arl, "_read_focus", boom, raising=False)
    assert arl.protected_top(reducer_goal(), "alpha", routes_away=never_routed)
    assert arl.protected_top(focus_goal(), "bravo", routes_away=never_routed) is False
    assert "protected_top unreadable" in capsys.readouterr().err


def test_state_round_trip_and_resident_guard(tmp_path, capsys):
    agent_root = tmp_path / "alpha"
    path = agent_root / "session" / arl.STATE_FILE
    arl.write_state(path, {"consecutive": 2})
    assert not path.exists() and "SUPPRESSED" in capsys.readouterr().err
    agent_root.mkdir(parents=True)
    (agent_root / "local-paths.conf").write_text("x\n", encoding="utf-8")
    arl.write_state(path, {"consecutive": 2, "last": "pin"})
    assert arl.read_state(path) == {"consecutive": 2, "last": "pin"}
    assert [p.name for p in path.parent.iterdir()] == [arl.STATE_FILE]
    path.write_text("{not json", encoding="utf-8")
    assert arl.read_state(path) == {}
    assert arl.read_state(tmp_path / "absent" / arl.STATE_FILE) == {}


LANE_GOAL = goal(interval_hours=100, lastAchievedAt="2026-09-21T06:00:00")  # 126 h = 1.26x


def wire_main(monkeypatch, tmp_path, top_record, lane_goals=(LANE_GOAL,)):
    """Stub the queue reads and the diary append (a yield here must not add a row to the bound
    agent's real diary), and point the streak at a resident tmp agent dir."""
    capture_diary(monkeypatch)
    agent_root = tmp_path / "alpha"
    (agent_root / "session").mkdir(parents=True)
    (agent_root / "local-paths.conf").write_text("x\n", encoding="utf-8")
    state = agent_root / "session" / arl.STATE_FILE

    def fake_query(value, field="dispatch_lane"):
        if field == "id":
            if isinstance(top_record, Exception):
                raise top_record
            return [top_record] if top_record else []
        return list(lane_goals) if value == "always-run" else []

    monkeypatch.setattr(arl, "_query", fake_query)
    monkeypatch.setattr(arl, "_state_path", lambda agent: state)
    monkeypatch.setattr(arl, "_read_focus", lambda: (set(), {}), raising=False)  # no live team state
    return state


def run_main_with_err(capsys, *extra):
    assert arl.main(["--agent", "alpha", "--now", "2026-09-26T12:00:00", *extra]) == 0
    cap = capsys.readouterr()
    return json.loads(cap.out), cap.err


def run_main(capsys, *extra):
    return run_main_with_err(capsys, *extra)[0]


def capture_diary(monkeypatch):
    """Stand in for the one subprocess call a committed yield makes."""
    calls = []

    def fake_run(argv, **kw):
        calls.append((argv, kw.get("input")))
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    monkeypatch.setattr(arl.subprocess, "run", fake_run)
    return calls


def test_main_yields_after_k_advanced_selections(monkeypatch, tmp_path, capsys):
    state = wire_main(monkeypatch, tmp_path, reducer_goal())
    outs = [run_main(capsys, "--top", "g-900-99", "--advance") for _ in range(K + 1)]
    assert [o["pin"] for o in outs] == ["g-900-01"] * K + [None]
    assert outs[-1]["yield"] is True and outs[-1]["yield_to"] == "g-900-99"
    saved = json.loads(state.read_text(encoding="utf-8"))
    assert (saved["consecutive"], saved["last"], saved["ts"]) == (0, "yield", "2026-09-26T12:00:00")


def test_main_ordinary_top_never_yields(monkeypatch, tmp_path, capsys):
    wire_main(monkeypatch, tmp_path, reducer_goal(executable_by_role=None))
    outs = [run_main(capsys, "--top", "g-900-99", "--advance") for _ in range(3 * K)]
    assert all(o["pin"] == "g-900-01" and o["top_qualifies"] is False for o in outs)


def test_main_without_advance_is_a_pure_read(monkeypatch, tmp_path, capsys):
    state = wire_main(monkeypatch, tmp_path, reducer_goal())
    for _ in range(3 * K):
        out = run_main(capsys, "--top", "g-900-99")
        assert out["pin"] == "g-900-01" and out["yield"] is False and out["consecutive"] == 0
    assert not state.exists()


def test_main_without_top_keeps_the_original_output_shape(monkeypatch, tmp_path, capsys):
    state = wire_main(monkeypatch, tmp_path, reducer_goal())
    out = run_main(capsys, "--advance")
    assert set(out) == {"pin", "source", "overdue_x", "due", "scanned"}
    assert not state.exists()


def test_main_leaves_the_pin_standing_when_the_yield_step_fails(monkeypatch, tmp_path, capsys):
    state = wire_main(monkeypatch, tmp_path, RuntimeError("queue unreadable"))
    out = run_main(capsys, "--top", "g-900-99", "--advance")
    assert out["pin"] == "g-900-01" and out["yield_error"] == "queue unreadable"
    assert not state.exists()


def test_a_committed_yield_logs_one_diary_row_and_a_banner(monkeypatch, tmp_path, capsys):
    wire_main(monkeypatch, tmp_path, reducer_goal())
    calls = capture_diary(monkeypatch)
    for _ in range(K):
        run_main(capsys, "--top", "g-900-99", "--advance")
    assert calls == []
    out, err = run_main_with_err(capsys, "--top", "g-900-99", "--advance")
    assert out["yield"] is True and len(calls) == 1
    argv, payload = calls[0]
    assert argv[-2].endswith("execution-diary.sh") and argv[-1] == "append"
    row = json.loads(payload)
    assert (row["entry_type"], row["goal_id"]) == ("decision", "g-900-99")
    assert f"displaced {K} selections" in row["content"] and "g-900-01 stays due" in row["content"]
    assert "always-run lane yield" in err and "g-900-99" in err


def test_measured_focus_lane_sequence_yields_at_selection_k_plus_one(monkeypatch, tmp_path,
                                                                     capsys):
    """2026-12-09: pins at 23:27, 00:37, 00:38 and 00:46 each displaced a HIGH focus-lane goal
    the scorer ranked first, and only a reducer-only top could stop the streak. With the
    focus clause the selection after the third pin yields."""
    wire_main(monkeypatch, tmp_path, focus_goal(id="g-900-99", intended_agent="either"))
    monkeypatch.setattr(arl, "_read_focus", lambda: FOCUS, raising=False)
    calls = capture_diary(monkeypatch)
    outs = [run_main(capsys, "--top", "g-900-99", "--advance") for _ in range(K + 1)]
    assert [o["pin"] for o in outs] == ["g-900-01"] * K + [None]
    assert outs[-1]["yield"] is True and outs[-1]["yield_to"] == "g-900-99"
    assert len(calls) == 1 and "focus lane" in json.loads(calls[0][1])["content"]


def test_a_plain_call_never_logs_or_writes_even_when_a_yield_is_due(monkeypatch, tmp_path,
                                                                   capsys):
    state = wire_main(monkeypatch, tmp_path, reducer_goal())
    state.write_text(json.dumps({"consecutive": K}), encoding="utf-8")
    calls = capture_diary(monkeypatch)
    out, err = run_main_with_err(capsys, "--top", "g-900-99")
    assert out["yield"] is True and out["pin"] is None
    assert calls == [] and "yield" not in err
    assert json.loads(state.read_text(encoding="utf-8")) == {"consecutive": K}


def test_a_failed_diary_append_does_not_stop_the_yield(monkeypatch, tmp_path, capsys):
    state = wire_main(monkeypatch, tmp_path, reducer_goal())
    state.write_text(json.dumps({"consecutive": K}), encoding="utf-8")

    def boom(*a, **kw):
        raise OSError("diary unreachable")

    monkeypatch.setattr(arl.subprocess, "run", boom)
    out, err = run_main_with_err(capsys, "--top", "g-900-99", "--advance")
    assert out["yield"] is True and out["pin"] is None
    assert "yield diary append skipped" in err
    assert json.loads(state.read_text(encoding="utf-8"))["last"] == "yield"


def test_wiring_phase_2_03_passes_the_top_the_candidates_flag_and_advances():
    """Source-text pin: the script's flags and the pseudocode that calls them must
    agree, or the rule ships inert (the lane is invoked only from this Phase)."""
    with open(os.path.join(ROOT, ".claude", "skills", "aspirations-select", "SKILL.md"),
              encoding="utf-8") as fh:
        text = fh.read()
    assert ("always-run-lane.sh --top <ranked_goals[0].goal_id> --candidates-only --advance"
            in text)


def test_state_file_is_registered_machine_local_in_the_session_manifest():
    """An unregistered session/*.json syncs and can wedge both-diverged (rb-12767)."""
    import yaml
    with open(os.path.join(ROOT, "core", "config", "session-manifest.yaml"),
              encoding="utf-8") as fh:
        manifest = yaml.safe_load(fh)
    rows = [r for r in manifest["files"] if r.get("file") == arl.STATE_FILE]
    assert len(rows) == 1
    assert rows[0]["sync_tier"] == "machine_local" and rows[0]["recovery_action"] == "clear"


def test_constants_are_the_measured_ones():
    """Every other test derives from the constants, so this is the one pin on their
    VALUES. Changing either needs a new measurement: update the module docstring and
    aspirations-select Phase 2.03 with it."""
    assert (K, CEILING) == (3, 2.0)


# --- : optional dispatch_when domain predicate ---------------------------
def _fresh(**kw):
    """Achieved 1 h ago on a 36 h interval: NOT due by the clock."""
    return goal(lastAchievedAt="2026-09-26T11:00:00", dispatch_when="pred.sh", **kw)


def test_predicate_due_pins_before_the_interval_elapses():
    r = arl.decide([_fresh()], NOW, "alpha", predicate=lambda g: True)
    assert r["pin"] == "g-900-01" and r["overdue_x"] == 1.0


def test_predicate_reporting_nothing_pending_leaves_the_interval_test():
    assert arl.decide([_fresh()], NOW, "alpha", predicate=lambda g: False)["pin"] is None
    # ... and the interval still pins it once elapsed, predicate or not
    old = goal(dispatch_when="pred.sh")
    assert arl.decide([old], NOW, "alpha", predicate=lambda g: False)["pin"] == "g-900-01"


def test_raising_predicate_falls_back_to_the_interval_test():
    def boom(g):
        raise RuntimeError("x")
    assert arl.decide([_fresh()], NOW, "alpha", predicate=boom)["pin"] is None


def test_predicate_is_not_asked_of_gated_or_already_due_goals():
    calls = []
    def spy(g):
        calls.append(g["id"])
        return True
    arl.decide([_fresh(status="blocked"), _fresh(defer_reason="precondition_unmet: x"),
                goal(dispatch_when="pred.sh")], NOW, "alpha", predicate=spy)
    assert calls == []


def test_predicate_never_overrides_a_gate():
    assert arl.decide([_fresh(defer_reason="precondition_unmet: x")], NOW, "alpha",
                      predicate=lambda g: True)["pin"] is None


def test_run_dispatch_when_exit_codes_timeout_and_unusable_names(tmp_path, monkeypatch):
    monkeypatch.setattr(arl, "_HERE", str(tmp_path))
    (tmp_path / "due.py").write_text("import sys; sys.exit(1)\n")
    (tmp_path / "idle.py").write_text("import sys; sys.exit(0)\n")
    (tmp_path / "slow.py").write_text("import time; time.sleep(30)\n")
    assert arl.run_dispatch_when({"dispatch_when": "due.py"}) is True
    assert arl.run_dispatch_when({"dispatch_when": "idle.py"}) is False
    assert arl.run_dispatch_when({"dispatch_when": "slow.py"}, timeout=1) is False
    for bad in ("missing.py", "../due.py", str(tmp_path / "due.py"), "", None, 5):
        assert arl.run_dispatch_when({"id": "g", "dispatch_when": bad}) is False, bad


# --- a held goal does not hold the goals behind it () ------------------------
# The two holds seen live. The lane reads neither field, so both goals are due here (3.33x);
# the selector lists neither. test_always_run_lane_candidates.py runs the selector's side.
HELD_GOALS = (
    goal(id="g-900-50", deferred_until="2026-10-03T00:00:00"),
    goal(id="g-900-50", verification={"preconditions": [
        {"type": "command_succeeds", "command": "false"}]}),
)
# What goal-selector leaves behind, exactly CANDIDATES_MAX_AGE_S old at NOW.
RECORD = {"top_goal_id": "g-900-99", "ts": "2026-09-26T11:50:00", "sid": "sid-a",
          "candidate_ids": ["g-900-99", "g-900-01"]}


def leave_record(monkeypatch, state, record=RECORD, sid="sid-a"):
    """Put `record` where goal-selector writes it, to be read by session `sid`."""
    state.with_name(arl.VERDICT_FILE).write_text(
        record if isinstance(record, str) else json.dumps(record), encoding="utf-8")
    monkeypatch.setenv("MIND_SID", sid)


def test_a_held_head_hands_the_pin_to_the_next_listed_goal():
    for held in HELD_GOALS:
        assert arl.decide([held, LANE_GOAL], NOW, "alpha")["pin"] == "g-900-50"  # the defect
        r = arl.decide([held, LANE_GOAL], NOW, "alpha", candidates={"g-900-99", "g-900-01"})
        assert (r["pin"], r["source"], r["overdue_x"]) == ("g-900-01", "world", 1.26)
        assert r["due"] == ["g-900-50", "g-900-01"] and r["held"] == ["g-900-50"]


def test_the_most_overdue_listed_goal_is_the_one_pinned():
    second = goal(id="g-900-51", interval_hours=60)  # 120 h = 2.0x
    r = arl.decide([LANE_GOAL, HELD_GOALS[0], second], NOW, "alpha",
                   candidates={"g-900-01", "g-900-51"})
    assert r["pin"] == "g-900-51" and r["overdue_x"] == 2.0 and r["held"] == ["g-900-50"]


def test_no_due_goal_listed_pins_nothing():
    r = arl.decide([HELD_GOALS[0], LANE_GOAL], NOW, "alpha", candidates={"g-900-99"})
    assert (r["pin"], r["source"], r["overdue_x"]) == (None, None, None)
    assert r["held"] == r["due"] == ["g-900-50", "g-900-01"]


def test_main_candidates_only_pins_the_next_listed_goal(monkeypatch, tmp_path, capsys):
    state = wire_main(monkeypatch, tmp_path, None, lane_goals=(HELD_GOALS[0], LANE_GOAL))
    leave_record(monkeypatch, state)
    assert run_main(capsys)["pin"] == "g-900-50"
    out = run_main(capsys, "--candidates-only")
    assert out["pin"] == "g-900-01" and out["held"] == ["g-900-50"]
    assert "candidates_error" not in out


def test_a_pin_the_selector_does_not_list_never_advances_the_streak(monkeypatch, tmp_path,
                                                                    capsys):
    """test_main_yields_after_k_advanced_selections is this run without the flag: the select
    phase refuses each of the K pins, and the lane still counts K displacements and yields."""
    state = wire_main(monkeypatch, tmp_path, reducer_goal())
    leave_record(monkeypatch, state, dict(RECORD, candidate_ids=["g-900-99"]))
    outs = [run_main(capsys, "--top", "g-900-99", "--candidates-only", "--advance")
            for _ in range(K + 1)]
    assert [(o["pin"], o["yield"], o["consecutive"]) for o in outs] == [(None, False, 0)] * (K + 1)
    assert json.loads(state.read_text(encoding="utf-8"))["consecutive"] == 0


def test_the_goal_pinned_behind_a_held_head_still_yields_after_k(monkeypatch, tmp_path, capsys):
    """The held head is past the ceiling, where a pin never yields; the 1.26x goal really
    pinned is under it, so its displacements count and the protected top gets its turn."""
    state = wire_main(monkeypatch, tmp_path, reducer_goal(),
                      lane_goals=(HELD_GOALS[0], LANE_GOAL))
    leave_record(monkeypatch, state)
    outs = [run_main(capsys, "--top", "g-900-99", "--candidates-only", "--advance")
            for _ in range(K + 1)]
    assert [o["pin"] for o in outs] == ["g-900-01"] * K + [None]
    assert outs[-1]["yield"] is True and outs[-1]["yielded_pin"] == "g-900-01"


def test_an_unusable_record_pins_as_without_the_flag_and_says_why(monkeypatch, tmp_path, capsys):
    state = wire_main(monkeypatch, tmp_path, None, lane_goals=(HELD_GOALS[0], LANE_GOAL))
    plain = run_main(capsys)

    def without(key):
        return {k: v for k, v in RECORD.items() if k != key}

    def falls_back():
        out = run_main(capsys, "--candidates-only")
        return bool(out.pop("candidates_error", "")) and out == plain

    monkeypatch.setenv("MIND_SID", "sid-a")
    assert falls_back(), "no record at all"
    for record in ("{not json", [], without("candidate_ids"), without("sid"), without("ts"),
                   dict(RECORD, candidate_ids="g-900-01"), dict(RECORD, candidate_ids=[]),
                   dict(RECORD, sid="sid-b"),
                   dict(RECORD, ts="2026-09-26T11:49:59"),    # 601 s old
                   dict(RECORD, ts="2026-09-26T12:00:01")):   # from the future
        leave_record(monkeypatch, state, record)
        assert falls_back(), record
    leave_record(monkeypatch, state, dict(RECORD, sid=""), sid="")
    assert falls_back(), "a session with no id matches no record, an unsigned one included"
