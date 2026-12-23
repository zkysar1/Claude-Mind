"""consolidation-health.py `--gate` and `--per-aspiration` (LLM-reduction item 322).

The consolidation gate used to live in three places with their own thresholds: create-aspiration
from-self Phase A.0 (6 / 0.35), aspirations-evolve Step 3 (3 / 0.25) and precheck-eval.py
`consolidation` (3 / 0.25 for shallow_portfolio). All three now read
`consolidation_health.gates` in core/config/aspirations.yaml through one rule, gate_refuses().

Every case runs offline: the slot read, the evolution-log append and the aspiration read are
patched seams, so nothing reaches the daemon or a live store.
"""
import importlib.util
import json
import pathlib
import sys

import pytest

_SCRIPTS = pathlib.Path(__file__).resolve().parents[1]
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

_spec = importlib.util.spec_from_file_location("consolidation_health", _SCRIPTS / "consolidation-health.py")
ch = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ch)

_pspec = importlib.util.spec_from_file_location("precheck_eval", _SCRIPTS / "precheck-eval.py")
pe = importlib.util.module_from_spec(_pspec)
_pspec.loader.exec_module(pe)


@pytest.fixture
def run(monkeypatch, capsys):
    """Run `--gate ...` against a slot body; returns (rc, payload, logged events)."""
    logged = []
    monkeypatch.setattr(ch, "_log_event", lambda event: logged.append(event) or (True, ""))
    monkeypatch.setattr(ch, "_load_active", lambda source: [])

    def _run(slot, *argv):
        if isinstance(slot, Exception):
            def _boom():
                raise slot
            monkeypatch.setattr(ch, "_read_slot_body", _boom)
        else:
            body = slot if isinstance(slot, str) else json.dumps(slot)
            monkeypatch.setattr(ch, "_read_slot_body", lambda: body)
        monkeypatch.setattr(sys, "argv", ["consolidation-health.py", *argv])
        rc = ch.main()
        return rc, json.loads(capsys.readouterr().out), logged
    return _run


def _slot(active, avg):
    return {"active_count": active, "avg_completion": avg}


def test_config_carries_todays_thresholds():
    gates = ch._load_gates()
    assert gates["from-self"] == {"min_active": 6, "max_avg": 0.35}
    assert gates["gap-analysis"] == {"min_active": 3, "max_avg": 0.25}


@pytest.mark.parametrize("active,avg,rc", [(6, 0.34, 1), (5, 0.10, 0), (6, 0.35, 0)])
def test_from_self_boundaries(run, active, avg, rc):
    got, out, _ = run(_slot(active, avg), "--gate", "from-self")
    assert got == rc
    assert out["verdict"] == ("refuse" if rc else "pass")
    assert out["thresholds"] == "active_count>=6 AND avg_completion<0.35"


def test_gap_analysis_refuses_at_3_and_024_and_logs_nothing(run):
    rc, out, logged = run(_slot(3, 0.24), "--gate", "gap-analysis")
    assert (rc, out["verdict"]) == (1, "refuse")
    assert logged == []  # evolve's refusal was never an evolution-log event
    assert run(_slot(3, 0.25), "--gate", "gap-analysis")[0] == 0


@pytest.mark.parametrize("body,reason", [("null", "fail_open_no_slot"),
                                         ("not json", "fail_open_malformed_slot"),
                                         (json.dumps({"active_count": "x"}), "fail_open_malformed_slot")])
def test_missing_or_malformed_slot_passes_with_its_reason(run, body, reason):
    rc, out, logged = run(body, "--gate", "from-self")
    assert (rc, out["verdict"], out["reason"]) == (0, "pass", reason)
    assert logged == []


def test_unreadable_slot_is_exit_2_never_a_pass(run):
    rc, out, logged = run(RuntimeError("daemon down"), "--gate", "gap-analysis")
    assert (rc, out["verdict"], out["reason"]) == (2, "error", "slot_unreadable")
    assert "daemon down" in out["error"] and logged == []


def test_refuse_writes_one_fired_event(run):
    rc, out, logged = run(_slot(8, 0.2), "--gate", "from-self")
    assert rc == 1 and out["logged"] is True
    assert logged == [{"event": "consolidation_gate_fired",
                       "details": "from-self refused: active_count=8, avg_completion=0.2",
                       "thresholds": "active_count>=6 AND avg_completion<0.35"}]


def test_override_writes_one_override_event_and_passes(run):
    rc, out, logged = run(_slot(8, 0.2), "--gate", "from-self", "--override", "owner asked for it")
    assert (rc, out["verdict"], out["would_refuse"]) == (0, "override", True)
    assert [e["event"] for e in logged] == ["consolidation_gate_override"]
    assert logged[0]["details"] == "from-self override: owner asked for it"


def test_a_failed_log_write_still_refuses_and_says_so(run, monkeypatch):
    monkeypatch.setattr(ch, "_log_event", lambda event: (False, "daemon refused"))
    rc, out, _ = run(_slot(8, 0.2), "--gate", "from-self")
    assert rc == 1 and out["logged"] is False and out["log_error"] == "daemon refused"


def test_override_needs_a_justification(run):
    with pytest.raises(SystemExit):
        run(_slot(8, 0.2), "--gate", "from-self", "--override", "  ")


def _goal(status, **kw):
    return {"id": "g", "status": status, **kw}


def _asp(asp_id, done, total, goals, sessions=0):
    return {"id": asp_id, "title": asp_id, "status": "active", "sessions_active": sessions,
            "progress": {"completed_goals": done, "total_goals": total}, "goals": goals}


def test_unblock_target_skips_an_aspiration_with_an_unblocked_goal():
    asps = [
        _asp("asp-high", 9, 10, [_goal("completed")] * 9 + [_goal("blocked"), _goal("pending")]),
        _asp("asp-zombie", 6, 10, [_goal("completed")] * 6 + [_goal("blocked")] * 4),
        _asp("asp-none", 9, 10, [_goal("completed")] * 9 + [_goal("pending")]),
        _asp("asp-recurring", 9, 10, [_goal("blocked", recurring=True)]),
    ]
    got = ch.unblock_target(asps)
    assert got["id"] == "asp-zombie" and got["all_unfinished_blocked"] is True
    # With no zombie, the highest ratio with a blocked goal is still named.
    assert ch.unblock_target([asps[0], asps[2]])["id"] == "asp-high"
    assert ch.unblock_target([asps[2], asps[3]]) is None


def test_refuse_names_the_unblock_target_from_the_world_queue(run, monkeypatch):
    seen = []
    zombie = _asp("asp-zombie", 6, 10, [_goal("blocked")])
    monkeypatch.setattr(ch, "_load_active", lambda source: seen.append(source) or [zombie])
    rc, out, _ = run(_slot(8, 0.2), "--gate", "from-self")
    assert rc == 1 and out["unblock_target"]["id"] == "asp-zombie" and seen == ["world"]


def test_per_aspiration_bands_and_skip():
    rows = [("world", _asp("deepen", 6, 10, [], sessions=1)),
            ("world", _asp("stuck", 2, 10, [], sessions=3)),
            ("agent", _asp("young", 2, 10, [], sessions=1)),
            ("world", _asp("done", 10, 10, [], sessions=5))]
    out = ch.per_aspiration(rows)
    assert [(r["id"], r["band"]) for r in out["aspirations"]] == [
        ("deepen", "deepen"), ("stuck", "stuck"), ("young", None), ("done", None)]
    assert out["aspirations"][2]["source"] == "agent"
    assert out["skip"] is False  # "stuck" is neither new nor nearly done
    assert ch.per_aspiration([rows[2], rows[3]])["skip"] is True


def _compact(n, done, total=4):
    goals = [{"id": f"g{i}", "status": "completed" if i < done else "pending"} for i in range(total)]
    return [{"id": f"asp-{k}", "status": "active", "sessions_active": 0,
             "progress": {"completed_goals": done, "total_goals": total}, "goals": goals}
            for k in range(n)]


@pytest.mark.parametrize("n,done", [(3, 0), (3, 1), (2, 0)])
def test_precheck_shallow_portfolio_agrees_with_the_gap_analysis_gate(run, n, done):
    compact = _compact(n, done)
    pre = pe.cmd_consolidation(None, {}, compact)
    rc, out, _ = run(_slot(n, done / 4), "--gate", "gap-analysis")
    assert ("shallow_portfolio" in pre["flags"]) == (rc == 1)


def test_precheck_reads_the_gate_and_near_complete_from_config(monkeypatch):
    real = ch._load_gates
    monkeypatch.setattr(pe, "_consolidation_health", lambda: ch)
    monkeypatch.setattr(ch, "_load_gates",
                        lambda: {**real(), "gap-analysis": {"min_active": 1, "max_avg": 0.9}})
    pre = pe.cmd_consolidation(None, {}, _compact(1, 3))  # one aspiration at exactly 0.75
    assert "shallow_portfolio" in pre["flags"]
    assert pre["near_complete"] == 1  # config says at/above 0.75 is nearly done


def test_prose_sites_call_the_gate():
    root = _SCRIPTS.parents[1]
    evolve = (root / ".claude/skills/aspirations-evolve/SKILL.md").read_text(encoding="utf-8")
    phases = (root / "core/config/create-aspiration-from-self-phases.md").read_text(encoding="utf-8")
    assert "consolidation-health.sh --gate gap-analysis" in evolve
    assert "wm-read.sh consolidation_health" not in evolve
    assert "consolidation-health.sh --gate from-self" in phases
    assert "consolidation-health.sh --per-aspiration" in phases
    assert "avg_completion < 0.35" not in phases and "evolution-log-append.sh" not in phases
