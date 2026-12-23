"""Unit tests for curriculum-gate-run.py — the /curriculum-gates skill as a script.

Every store read and write goes through `_run` / `_run_cmd`, which the tests
replace with a FakeStore, and `_paths` is replaced so no live world or agent
dir is touched. The load-bearing property is guard-33: curriculum-promote.sh
is called ONLY when the newest record for THIS graduation is `confirmed`.
"""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[3]
SCRIPT_DIR = PROJECT_ROOT / "core" / "scripts"
sys.path.insert(0, str(SCRIPT_DIR))


def _load():
    spec = importlib.util.spec_from_file_location(
        "curriculum_gate_run", str(SCRIPT_DIR / "curriculum-gate-run.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


GATES = [
    {"gate_index": 0, "id": "g1", "type": "count_check", "description": "goals done",
     "passed": True, "current_value": 40},
    {"gate_index": 1, "id": "g2", "type": "metric_threshold", "description": "accuracy",
     "passed": True, "current_value": 0.8},
]


def _eval(**kw):
    base = {"configured": True, "current_stage": "stage-0", "stage_name": "Novice",
            "all_passed": True, "gates_total": 2, "gates_passed_count": 2,
            "next_stage": "stage-1", "gates": GATES}
    base.update(kw)
    return base


STATUS_BEFORE = {"configured": True, "current_stage": "stage-0", "next_stage": "stage-1",
                 "stage_description": "Learn", "unlocks": {"self_edits": False, "forge": False}}
STATUS_AFTER = {"configured": True, "current_stage": "stage-1", "next_stage": "stage-2",
                "stage_description": "Build tools", "unlocks": {"self_edits": True, "forge": False}}
PROMOTED = {"promoted": True, "from_stage": "stage-0", "from_name": "Novice",
            "to_stage": "stage-1", "to_name": "Apprentice",
            "unlocks": {"self_edits": True, "forge": False}, "date": "2026-12-18"}


class FakeStore:
    def __init__(self, evaluate=None, records=None, list_rc=0, promote=None,
                 register=None, register_rc=0, evo_rc=0, wm_rc=0):
        self.evaluate = evaluate if evaluate is not None else _eval()
        self.records = records
        self.list_rc = list_rc
        self.promote = promote if promote is not None else PROMOTED
        self.register = register if register is not None else {
            "correlation_id": "esc-7", "outbound_subject": "[esc-7] graduate?",
            "expires_at": "2026-12-20", "body_correlation_line": "ref: esc-7"}
        self.register_rc = register_rc
        self.evo_rc = evo_rc
        self.wm_rc = wm_rc
        self.calls = []
        self.promoted = False

    def run(self, name, *argv, stdin=None):
        self.calls.append((name, argv, stdin))
        if name == "curriculum-evaluate.sh":
            return 0, json.dumps(self.evaluate), ""
        if name == "curriculum-status.sh":
            return 0, json.dumps(STATUS_AFTER if self.promoted else STATUS_BEFORE), ""
        if name == "curriculum-promote.sh":
            self.promoted = bool(self.promote.get("promoted"))
            return 0, json.dumps(self.promote), ""
        if name == "evolution-log-append.sh":
            return self.evo_rc, "", "evo down" if self.evo_rc else ""
        if name == "wm-append.sh":
            return self.wm_rc, "", "wm down" if self.wm_rc else ""
        raise AssertionError(f"unexpected script {name}")

    def run_cmd(self, cmd, stdin=None):
        self.calls.append((Path(cmd[1]).name, tuple(cmd[2:]), stdin))
        if Path(cmd[1]).name == "pending_escalations.py":
            return self.list_rc, json.dumps(self.records or []), "boom" if self.list_rc else ""
        if Path(cmd[1]).name == "self-escalation-register.sh":
            return self.register_rc, json.dumps(self.register), ""
        raise AssertionError(f"unexpected command {cmd}")

    def names(self):
        return [c[0] for c in self.calls]


@pytest.fixture
def env(tmp_path, monkeypatch):
    """Returns a factory: make(store, store_file=True, transport=True)."""
    mod = _load()
    world = tmp_path / "world"
    (world / "scripts").mkdir(parents=True)
    (world / "scripts" / "pending_escalations.py").write_text("# fake\n")
    store_path = tmp_path / "agent" / "session" / "pending-escalations.yaml"
    store_path.parent.mkdir(parents=True)

    def make(store, store_file=True, transport=True):
        if store_file:
            store_path.write_text("[]\n")
        if transport:
            (world / "scripts" / "self-escalation-register.sh").write_text("# fake\n")
        monkeypatch.setattr(mod, "_run", store.run)
        monkeypatch.setattr(mod, "_run_cmd", store.run_cmd)
        monkeypatch.setattr(mod, "_paths", lambda: (world, store_path))
        return mod
    return make


def rec(status, created="2026-12-10T00:00:00", to="stage-1", etype="curriculum-graduation", cid="esc-1"):
    return {"escalation_type": etype, "action": f"graduate curriculum stage-0 -> {to}",
            "status": status, "created_at": created, "correlation_id": cid}


def test_not_configured(env):
    s = FakeStore(evaluate={"configured": False})
    r = env(s).run()
    assert r["verdict"] == "not_configured" and "Not configured" in r["lines"][0]
    assert s.names() == ["curriculum-evaluate.sh"]


def test_terminal(env):
    s = FakeStore(evaluate={"configured": True, "terminal_stage": True})
    assert env(s).run()["verdict"] == "terminal"


def test_not_ready_lists_failing_gates(env):
    gates = [dict(GATES[0]), dict(GATES[1], passed=False)]
    s = FakeStore(evaluate=_eval(all_passed=False, gates_passed_count=1, gates=gates))
    r = env(s).run()
    assert r["verdict"] == "not_ready"
    assert "Gates passed: 1/2" in r["lines"]
    assert any(line.startswith("  g2:") and "currently at 0.8" in line for line in r["lines"])
    assert "curriculum-promote.sh" not in s.names()


def test_evaluate_failure_is_read_failed(env):
    s = FakeStore(evaluate={"error": "no curriculum file"})
    r = env(s).run()
    assert r["verdict"] == "read_failed" and r["failures"]


def test_no_next_stage(env, monkeypatch):
    s = FakeStore(evaluate=_eval(next_stage=None))
    mod = env(s)
    monkeypatch.setitem(STATUS_BEFORE, "next_stage", None)
    assert mod.run()["verdict"] == "no_next_stage"
    assert "curriculum-promote.sh" not in s.names()


def test_confirmed_promotes_logs_and_queues(env):
    s = FakeStore(records=[rec("confirmed", cid="esc-9")])
    r = env(s).run(now=__import__("datetime").datetime(2026, 12, 18))
    assert r["verdict"] == "promoted"
    assert s.names().count("curriculum-promote.sh") == 1
    assert "  self_edits: now enabled" in r["lines"]
    evo = json.loads(next(c[2] for c in s.calls if c[0] == "evolution-log-append.sh"))
    assert evo["event"] == "curriculum_promotion" and "guard-33 confirmed esc-9" in evo["details"]
    assert evo["date"] == "2026-12-18"
    wm = next(c for c in s.calls if c[0] == "wm-append.sh")
    assert wm[1] == ("sensory_buffer",)
    item = json.loads(wm[2])
    assert "self_edits" in item["observation"] and "Build tools" in item["observation"]
    assert item["source_goal"] == "curriculum-gates-promotion" and item["target_article"] is None
    assert not r["failures"]


def test_wm_append_failure_is_fail_open(env):
    s = FakeStore(records=[rec("confirmed")], wm_rc=1)
    r = env(s).run()
    assert r["verdict"] == "promoted" and not r["failures"] and r["warnings"]


def test_evolution_log_failure_is_reported(env):
    s = FakeStore(records=[rec("confirmed")], evo_rc=1)
    mod = env(s)
    r = mod.run()
    assert r["verdict"] == "promoted" and r["failures"]


def test_confirmed_but_blocked(env):
    s = FakeStore(records=[rec("confirmed")], promote={"promoted": False, "reason": "gates stale"})
    r = env(s).run()
    assert r["verdict"] == "promote_blocked" and "gates stale" in r["lines"][-1]
    assert "evolution-log-append.sh" not in s.names()


@pytest.mark.parametrize("status,verdict", [("awaiting_reply", "awaiting_reply"),
                                            ("denied", "denied")])
def test_deferring_states_never_promote_or_register(env, status, verdict):
    s = FakeStore(records=[rec(status)])
    r = env(s).run()
    assert r["verdict"] == verdict
    assert "curriculum-promote.sh" not in s.names()
    assert "self-escalation-register.sh" not in s.names()


@pytest.mark.parametrize("records", [None, [rec("timed_out")]])
def test_never_asked_or_timed_out_registers_and_returns_notify(env, records):
    s = FakeStore(records=records)
    r = env(s).run()
    assert r["verdict"] == "registered" and r["correlation_id"] == "esc-7"
    assert "curriculum-promote.sh" not in s.names()
    reg = next(c for c in s.calls if c[0] == "self-escalation-register.sh")
    assert reg[1][:4] == ("--action", "graduate curriculum stage-0 -> stage-1",
                          "--escalation-type", "curriculum-graduation")
    n = r["notify"]
    assert n["category"] == "decision-needed" and n["subject"] == "[esc-7] graduate?"
    assert n["message"].rstrip().splitlines()[-1] == "ref: esc-7"
    assert "Reply YES to approve or NO to deny." in n["message"]


def test_missing_store_reads_as_never_asked(env):
    s = FakeStore()
    r = env(s, store_file=False).run()
    assert r["verdict"] == "registered"
    assert "pending_escalations.py" not in s.names()


def test_unreadable_store_defers_without_register(env):
    s = FakeStore(list_rc=1)
    r = env(s).run()
    assert r["verdict"] == "read_failed"
    assert "self-escalation-register.sh" not in s.names()
    assert "curriculum-promote.sh" not in s.names()


def test_transport_missing_fails_closed(env):
    s = FakeStore()
    r = env(s, transport=False).run()
    assert r["verdict"] == "transport_missing"
    assert "curriculum-promote.sh" not in s.names()


def test_register_failure(env):
    s = FakeStore(register={}, register_rc=1)
    r = env(s).run()
    assert r["verdict"] == "register_failed" and "notify" not in r


def test_newest_matching_record_decides(env):
    # An older confirmed record must not authorize when a newer one is denied,
    # and records for another graduation or type are ignored.
    recs = [rec("confirmed", created="2026-12-01T00:00:00"),
            rec("denied", created="2026-12-05T00:00:00"),
            rec("confirmed", created="2026-12-09T00:00:00", to="stage-2"),
            rec("confirmed", created="2026-12-09T00:00:00", etype="other")]
    s = FakeStore(records=recs)
    r = env(s).run()
    assert r["verdict"] == "denied"
    assert "curriculum-promote.sh" not in s.names()


def test_dry_run_neither_promotes_nor_registers(env):
    s = FakeStore(records=[rec("confirmed")])
    assert env(s).run(dry_run=True)["verdict"] == "would_promote"
    assert "curriculum-promote.sh" not in s.names()
    s2 = FakeStore()
    assert env(s2).run(dry_run=True)["verdict"] == "would_register"
    assert "self-escalation-register.sh" not in s2.names()


def test_promote_only_called_from_confirmed_branch():
    # Static guard-33 check: exactly one call site of curriculum-promote.sh,
    # inside _promote, and _promote is reached only from the confirmed branch.
    src = (SCRIPT_DIR / "curriculum-gate-run.py").read_text()
    assert src.count('_run("curriculum-promote.sh")') == 1
    body = src.split("def _promote", 1)[1]
    assert '_run("curriculum-promote.sh")' in body
    assert src.count("return _promote(") == 1
    assert 'if status == "confirmed":\n        return _promote(' in src


def test_main_exit_codes(env, capsys):
    s = FakeStore(evaluate={"configured": False})
    mod = env(s)
    assert mod.main([]) == 0
    assert json.loads(capsys.readouterr().out)["verdict"] == "not_configured"
    s2 = FakeStore(list_rc=1)
    mod2 = env(s2)
    assert mod2.main([]) == 1


def _split_lines_output(out):
    """--lines output -> (printed lines, parsed one-line JSON)."""
    rows = out.split("\n")
    assert rows[-1] == "" and rows[-2].startswith("{")
    return rows[:-2], json.loads(rows[-2])


def test_lines_prints_the_table_then_the_same_json(env, capsys):
    # A gate evaluate could not score (no `passed`, an error as its value)
    # must read FAIL in the table, never PASS and never a blank row.
    gates = [dict(GATES[0]), {"id": "g2", "description": "accuracy",
                              "current_value": "unknown gate type"}]
    ev = _eval(all_passed=False, gates_passed_count=1, gates=gates)
    mod = env(FakeStore(evaluate=ev))
    assert mod.main([]) == 0
    plain = capsys.readouterr().out
    assert env(FakeStore(evaluate=ev)).main(["--lines"]) == 0
    printed, got = _split_lines_output(capsys.readouterr().out)
    # Without the flag the output is today's indented JSON, unchanged.
    assert plain == json.dumps(got, indent=2, ensure_ascii=False) + "\n"
    assert printed == got["lines"] and got["verdict"] == "not_ready"
    assert "  g2: FAIL (current: unknown gate type) — accuracy" in printed
    assert all(printed) and not any("g2: PASS" in p for p in printed)


def test_lines_keeps_exit_codes_and_prints_no_blank_row(env, capsys):
    # read_failed before the table: no lines, so only the JSON, exit 1.
    mod = env(FakeStore(evaluate={"error": "no curriculum file"}))
    assert mod.main(["--lines"]) == 1
    printed, got = _split_lines_output(capsys.readouterr().out)
    assert printed == [] and got["verdict"] == "read_failed"
    # Unreadable store: the table plus the DEFERRED sentence, exit 1.
    mod2 = env(FakeStore(list_rc=1))
    assert mod2.main(["--lines"]) == 1
    printed, got = _split_lines_output(capsys.readouterr().out)
    assert got["verdict"] == "read_failed" and printed == got["lines"]
    assert printed[-1].startswith("Curriculum: gates passed for stage-1 but the escalation store")
