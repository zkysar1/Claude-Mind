""": the nine gates the v1 census could not judge write a gate-firings row.

The g-393-09 census listed seven gates as uninstrumented and found two more (the generation
phase gate, the lane-terminal check) registered as instrumented with no logging call, so a zero
for any of them was an unmeasured zero. Each test below drives one gate through its own entry
point and reads the row back from a tmp store: the positive control a zero needs. The three
defer-family gates the daemon enforces are in mind_api/tests/test_gate_firings_defer_family.py.

ONE ROW PER DECISION THE HOOKS TAKE (g-393-17, audit g-378-17391 reopen): each hook gate logs every
decision it takes through _gate_log, in that module's taxonomy: block, override, fail_open, pass (a
trigger matched and the gate allowed) and noop (the gate was invoked and no trigger of its own
matched). A noop is not a fire (count(decision != noop) is the retirement signal) but it is the
invocation count a zero is read against, so a gate that ran and found nothing is told apart from a
gate nobody ran (guard-502, rb-5595). The first version wrote events only; the second labelled two
allows pass though neither held a trigger match: owner-proof-write-gate for every judged write and
destructive-op-gate for every call its word-list prefilter hit (measured 2026-12-11: none of 179
prefilter hits held a destructive operation). The write-lane test and
test_a_prefilter_hit_that_holds_no_destructive_operation_is_a_noop_not_a_pass pin the correction.
Unlogged by design: a call the dispatcher's needle test (hook_registry.can_fire) never hands to the
guard (92.8% of 7,665 recorded Bash calls: the needles are necessary conditions of every trigger),
a non-Bash payload and an empty command, which hold no decision to count. The spool lane (g-115-2405:
O(1) lockless append) removed the cost objection of rb-3728 (a 4-10s whole-object RMW per row).
"""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

SCRIPTS = Path(__file__).resolve().parent.parent
REPO = SCRIPTS.parent.parent
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import _gate_log  # noqa: E402
import generation_phase_gate as GPG  # noqa: E402
import lane_terminal_check as LTC  # noqa: E402
import test_goal_precondition_set as PCS_TESTS  # noqa: E402  (its harness drives goal-precondition-set.main)

GUARD_PY = SCRIPTS / "bash-store-write-guard.py"
HOOK_PY = SCRIPTS / "path-resolution-hook.py"
SID = "sid-g393-17"


@pytest.fixture(autouse=True)
def meta(tmp_path, monkeypatch):
    """A tmp gate-firings store. GATE_LOG_ALLOW_PYTEST re-enables the writer, and under pytest it
    writes only below the temp root, which META_DIR now is."""
    monkeypatch.setenv("GATE_LOG_ALLOW_PYTEST", "1")
    m = tmp_path / "meta"
    m.mkdir()
    monkeypatch.setattr(_gate_log, "META_DIR", m)
    return m


def rows(meta, gate_id=None):
    out = []
    for path in _gate_log.firings_paths(meta):
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                r = json.loads(line)
                if gate_id is None or r.get("gate_id") == gate_id:
                    out.append(r)
    return out


def events(meta, gate_id=None):
    """The rows the retirement signal counts: every decision but noop (the _gate_log taxonomy)."""
    return [r for r in rows(meta, gate_id) if r["decision"] != "noop"]


# --- the Bash hook: four gates, one choke point ------------------------------------------------

@pytest.fixture
def guard():
    spec = importlib.util.spec_from_file_location("bash_store_write_guard_g39317", GUARD_PY)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def env(tmp_path):
    return {"PROJECT_ROOT": str(tmp_path / "proj"), "MIND_AGENT": "alpha", "MIND_SID": SID}


def _eval(guard, env, cmd):
    return guard.evaluate({"tool_name": "Bash", "tool_input": {"command": cmd},
                           "cwd": env["PROJECT_ROOT"]}, env)


STORE_WRITE = "cp snap.jsonl world/guardrails.jsonl"
HAND_PARSER = "python3 - <<'EOF'\nimport json\nfor l in open('agents/alpha/aspirations.jsonl'):\n    print(json.loads(l)['id'])\nEOF"
PROOF_WRITE = "echo x > agents/alpha/sessions/s1/owner-prompts.jsonl"
SHELL_PY = "bash core/scripts/foo.py"
OVERRIDE_WRITE = "STORE_WRITE_GUARD_OVERRIDE=restore-from-history " + STORE_WRITE


@pytest.mark.parametrize("cmd, gate_id, kind", [
    (STORE_WRITE, "bash-store-write-guard", "deny"),
    (HAND_PARSER, "bash-store-write-guard", "deny-parse"),
    (PROOF_WRITE, "owner-proof-write-gate", "deny-proof"),
    (SHELL_PY, "shell-runs-python-gate", "deny-shell-python"),
])
def test_a_refusal_leaves_one_block_row_under_its_own_gate_id(guard, env, meta, cmd, gate_id, kind):
    _eval(guard, env, cmd)
    [row] = events(meta)
    assert (row["gate_id"], row["decision"], row["caller"]) == (gate_id, "block", "bash-store-write-guard")
    assert row["extra"]["kind"] == kind
    assert (row["agent"], row["session_id"]) == ("alpha", SID)
    assert row["payload_hash"] == _gate_log._hash_payload(cmd)
    # the gate that refused did not also count the call as one it found nothing in
    assert [r for r in rows(meta, gate_id) if r["decision"] == "noop"] == []


def test_an_honored_override_leaves_an_override_row_that_never_names_the_token(guard, env, meta, monkeypatch):
    monkeypatch.setattr(guard, "running_agents", lambda root: [])
    monkeypatch.setattr(guard, "box_busy_verdict", lambda root, env=None: "NONE_SEEN")
    _eval(guard, env, OVERRIDE_WRITE)
    [row] = events(meta)
    assert (row["gate_id"], row["decision"], row["extra"]["kind"]) == ("bash-store-write-guard", "override", "override")
    assert row["override_reason"] and "OVERRIDE" not in row["override_reason"]


@pytest.mark.parametrize("running, box, kind", [(["coach"], "NONE_SEEN", "override-refused"),
                                                ([], "UNKNOWN", "override-refused-box")])
def test_a_refused_override_is_a_block_not_an_override(guard, env, meta, monkeypatch, running, box, kind):
    monkeypatch.setattr(guard, "running_agents", lambda root: running)
    monkeypatch.setattr(guard, "box_busy_verdict", lambda root, env=None: box)
    _eval(guard, env, OVERRIDE_WRITE)
    [row] = events(meta)
    assert (row["decision"], row["extra"]["kind"]) == ("block", kind)
    assert not row.get("override_reason")


class _Verdict:
    """The destructive gate's verdict API as the guard reads it: refuse, notes, log_hits(), text()."""

    def __init__(self, refuse, notes=()):
        self.refuse, self.notes = refuse, list(notes)

    def log_hits(self):
        return [["recursive delete", "agents/zeta"]]

    def text(self):
        return "destructive operation refused"


def _stub_destructive(monkeypatch, verdict=None, raises=None):
    def evaluate(cmd, ctx):
        if raises:
            raise raises
        return verdict

    monkeypatch.setitem(sys.modules, "destructive_op_gate", SimpleNamespace(
        prefilter=lambda cmd: True, build_context=lambda *a, **k: object(), evaluate=evaluate))


def test_a_destructive_refusal_leaves_a_block_row_under_the_destructive_gate(guard, env, meta, monkeypatch):
    _stub_destructive(monkeypatch, _Verdict(True))
    _eval(guard, env, "rm -rf agents/zeta")
    [row] = events(meta)
    assert (row["gate_id"], row["decision"], row["extra"]["kind"]) == ("destructive-op-gate", "block", "deny-destructive")
    assert row["trigger_matched"] == "recursive delete agents/zeta"


def test_the_destructive_gate_logs_pass_only_for_a_delete_whose_archive_it_verified(guard, env, meta, monkeypatch):
    # : pass is "a trigger matched and the gate allowed". This gate's one such outcome is a
    # recursive delete of governed data whose archive it re-read, which it reports as a verified: note.
    _stub_destructive(monkeypatch, _Verdict(False, ["verified:agents/zeta:archive receipt read"]))
    _eval(guard, env, "rm -rf agents/zeta")
    [row] = events(meta)
    assert (row["gate_id"], row["decision"], row["extra"]["kind"]) == ("destructive-op-gate", "pass", "allow-destructive")
    assert row["trigger_matched"] == "verified:agents/zeta:archive receipt read"
    assert [r for r in rows(meta, "destructive-op-gate") if r["decision"] == "noop"] == []


@pytest.mark.parametrize("notes", [[], ["partial_parse"], ["unresolved_target:agents/zeta"]])
def test_a_prefilter_hit_that_holds_no_destructive_operation_is_a_noop_not_a_pass(guard, env, meta, monkeypatch, notes):
    # The prefilter is a word list ("worth building a context for"), not the trigger. Measured
    # 2026-12-11: none of 179 prefilter hits among recorded Bash calls held a destructive operation,
    # so a pass row per hit counted fires of a gate that fired on none.
    _stub_destructive(monkeypatch, _Verdict(False, notes))
    _eval(guard, env, "echo remove the old notes")
    [row] = rows(meta, "destructive-op-gate")
    assert (row["decision"], row["extra"]["kind"]) == ("noop", "noop-destructive")
    assert events(meta) == []


def test_a_call_the_destructive_prefilter_skips_is_a_noop(guard, env, meta, monkeypatch):
    monkeypatch.setitem(sys.modules, "destructive_op_gate", SimpleNamespace(prefilter=lambda cmd: False))
    _eval(guard, env, "echo hi")
    [row] = rows(meta, "destructive-op-gate")
    assert (row["decision"], row["extra"]["kind"]) == ("noop", "noop-destructive")


def test_the_destructive_gates_own_fail_open_note_is_a_fail_open_row(guard, env, meta, monkeypatch):
    _stub_destructive(monkeypatch, _Verdict(False, ["fail_open: registry unreadable"]))
    _eval(guard, env, "rm -rf agents/zeta")
    [row] = events(meta)
    assert (row["gate_id"], row["decision"]) == ("destructive-op-gate", "fail_open")
    assert row["gate_error"] == "fail_open: registry unreadable"


def test_a_fault_in_a_check_is_a_fail_open_row_for_that_gate(guard, env, meta, monkeypatch):
    _stub_destructive(monkeypatch, raises=RuntimeError("boom"))
    _eval(guard, env, "rm -rf agents/zeta")
    [row] = events(meta)
    assert (row["gate_id"], row["decision"], row["gate_error"]) == ("destructive-op-gate", "fail_open", "RuntimeError")


def test_a_fault_in_the_shell_python_check_is_that_gates_fail_open_row(guard, env, meta, monkeypatch):
    def boom(cmd):
        raise ValueError("boom")

    monkeypatch.setitem(sys.modules, "shell_runs_python", SimpleNamespace(find=boom, refusal=lambda *a: ""))
    _stub_destructive(monkeypatch, _Verdict(False))
    _eval(guard, env, "echo hi")
    [row] = rows(meta, "shell-runs-python-gate")
    assert (row["decision"], row["gate_error"]) == ("fail_open", "ValueError")
    # the fault stops that one check: the destructive check still ran and counted the call
    [dest] = rows(meta, "destructive-op-gate")
    assert (dest["decision"], dest["extra"]["kind"]) == ("noop", "noop-destructive")


def test_a_fault_in_the_guard_itself_is_its_fail_open_row(guard, env, meta, monkeypatch):
    def boom(cmd):
        raise OSError("boom")

    monkeypatch.setattr(guard, "direct_store_writes", boom)
    assert _eval(guard, env, "echo hi") is None
    [row] = rows(meta)
    assert (row["gate_id"], row["decision"], row["gate_error"]) == ("bash-store-write-guard", "fail_open", "OSError")
    assert "payload_hash" not in row


CLEAN = ["echo hi", "ls agents", "git status", "bash core/scripts/foo.sh", "cat world/guardrails.jsonl | wc -l"]
NOOP_KINDS = {"bash-store-write-guard": "noop-store-write-guard",
              "shell-runs-python-gate": "noop-shell-python",
              "destructive-op-gate": "noop-destructive"}


@pytest.mark.parametrize("cmd", CLEAN)
def test_a_clean_call_leaves_one_noop_row_per_gate_that_judged_it_and_no_event(guard, env, meta, cmd):
    # : the call reached the guard and matched no trigger of its three gates. Each gate was
    # invoked, so each counts it: the denominator a zero is read against. None of them fired.
    _eval(guard, env, cmd)
    got = rows(meta)
    assert len(got) == 3
    assert {r["gate_id"]: r["extra"]["kind"] for r in got} == NOOP_KINDS
    for r in got:
        assert (r["decision"], r["caller"]) == ("noop", "bash-store-write-guard")
        assert r.get("trigger_matched") is None
        assert (r["agent"], r["session_id"]) == ("alpha", SID)
        assert r["payload_hash"] == _gate_log._hash_payload(cmd)
    assert events(meta) == []


@pytest.mark.parametrize("cmd, want", [
    (STORE_WRITE, [("bash-store-write-guard", "block"), ("owner-proof-write-gate", "noop")]),
    (HAND_PARSER, [("bash-store-write-guard", "block")]),
    (PROOF_WRITE, [("owner-proof-write-gate", "block")]),
    (SHELL_PY, [("bash-store-write-guard", "noop"), ("shell-runs-python-gate", "block")]),
    ("echo hi", [("bash-store-write-guard", "noop"), ("destructive-op-gate", "noop"), ("shell-runs-python-gate", "noop")]),
])
def test_each_call_leaves_exactly_the_rows_of_the_gates_that_judged_it(guard, env, meta, cmd, want):
    # One decision, one row; a gate that did not judge the call writes none. A store write is read by
    # the owner-proof lane (none of its files here: a noop) and refused by the store guard; a parse hit
    # and an owner-proof hit refuse before the lanes after them run; a shell handed a .py is refused
    # before the destructive check.
    _eval(guard, env, cmd)
    assert sorted((r["gate_id"], r["decision"]) for r in rows(meta)) == want


@pytest.mark.parametrize("payload", [
    {"tool_name": "Read", "tool_input": {"file_path": "world/guardrails.jsonl"}},
    {"tool_name": "Bash", "tool_input": {"command": "   "}},
    {"tool_name": "Bash", "tool_input": {}},
    "not-a-payload",
])
def test_a_payload_with_no_command_to_judge_leaves_no_row(guard, env, meta, payload):
    # No command, no decision: a non-Bash tool or an empty command is no invocation of any gate.
    guard.evaluate(payload, env)
    assert rows(meta) == []


def test_a_noop_is_a_store_row_only_and_the_local_log_keeps_events(guard, env, meta):
    local = Path(env["PROJECT_ROOT"]) / "core" / "logs" / "hook-fires" / "store-write-guard.jsonl"
    _eval(guard, env, "echo hi")
    assert len(rows(meta)) == 3 and not local.exists()
    _eval(guard, env, STORE_WRITE)  # the positive control: an event is listed in the local log
    assert [json.loads(line)["kind"] for line in local.read_text(encoding="utf-8").splitlines()] == ["deny"]


# --- the Write lane of the owner-proof gate, through the hook process ---------------------------

def _hook_env(tmp_path):
    (tmp_path / "world").mkdir(exist_ok=True)
    env = {k: v for k, v in os.environ.items() if k not in ("MIND_AGENT", "MIND_SID")}
    env.update({"STORAGE_BACKEND": "local", "PROJECT_ROOT": str(REPO), "MIND_META": str(tmp_path / "meta"),
                "MIND_WORLD": str(tmp_path / "world"), "GATE_LOG_ALLOW_PYTEST": "1"})
    return env


def _write_hook(tmp_path, target):
    payload = json.dumps({"tool_name": "Write", "session_id": "g393-17",
                          "tool_input": {"file_path": target, "content": "{}"}})
    r = subprocess.run([sys.executable, str(HOOK_PY)], input=payload, capture_output=True, text=True,
                       env=_hook_env(tmp_path), cwd=str(REPO), timeout=120)
    decision = json.loads(r.stdout)["hookSpecificOutput"]["permissionDecision"] if r.stdout.strip() else "approve"
    return r.returncode, decision


def test_the_write_lane_leaves_a_block_row_on_a_deny_and_a_noop_row_on_an_admitted_write(tmp_path, meta):
    assert _write_hook(tmp_path, "/nonexistent-ayoai-proof-dir/aspirations.jsonl") == (0, "deny")
    [row] = rows(meta, "owner-proof-write-gate")
    assert (row["decision"], row["caller"], row["trigger_matched"]) == ("block", "path-resolution-hook", "aspirations.jsonl")
    assert row["extra"] == {"kind": "deny-proof"}
    # A write the lane judged and admitted is the lane finding no owner-proof file: a noop row, the
    # judged-write count a zero is read against. Every owner-proof path is refused above, so this lane
    # has no trigger-matched-and-allowed outcome and never writes a pass row: pass counts as fired.
    assert _write_hook(tmp_path, str(tmp_path / "notes.md")) == (0, "approve")
    lane = rows(meta, "owner-proof-write-gate")
    assert [r for r in lane if r["decision"] == "block"] == [row]
    [noop] = [r for r in lane if r["decision"] == "noop"]
    assert (noop["caller"], noop["extra"]["kind"]) == ("path-resolution-hook", "noop-proof")
    assert noop.get("trigger_matched") is None
    assert [r for r in lane if r["decision"] == "pass"] == []


# --- the generation-phase gate: it logs its own verdicts -----------------------------------------

CALENDAR = """# Domain Calendar (fixture)

```yaml
phases:
  - id: preparation
    starts: 2026-01-01
    ends:   2026-06-30
    valid_categories:   [preparation-strategy, design]
    invalid_categories: [live-operations]
  - id: execution
    starts: 2026-07-01
    ends:   2026-12-31
    valid_categories:   [live-operations, support]
    invalid_categories: [preparation-strategy]
demand:
  actionable_types: [directive, escalation, question]
  max_unconsumed: 0
```
"""


def _gpg(tmp_path, capsys, sub, *flags, calendar=True):
    cal = tmp_path / "domain-calendar.md"
    cal.write_text(CALENDAR, encoding="utf-8")
    rc = GPG.main([sub, "--calendar", str(cal if calendar else tmp_path / "absent.md"), "--json", *flags])
    capsys.readouterr()
    return rc


def test_phase_check_logs_a_refusal_as_block_and_an_allow_as_pass(tmp_path, capsys, meta):
    now = ("--now", "2026-03-01T12:00:00")
    assert _gpg(tmp_path, capsys, "phase-check", "--category", "live-operations", *now) == 1
    assert _gpg(tmp_path, capsys, "phase-check", "--category", "design", *now) == 0
    first, second = rows(meta, "generation-phase-gate")
    assert (first["decision"], first["trigger_matched"], first["extra"]["check"]) == ("block", "preparation", "phase")
    assert (second["decision"], second["trigger_matched"]) == ("pass", "preparation")
    assert first["caller"] == "generation_phase_gate:phase-check"


def test_an_absent_calendar_is_a_named_fail_open_row_not_silence(tmp_path, capsys, meta):
    assert _gpg(tmp_path, capsys, "phase-check", "--category", "design", calendar=False) == 0
    [row] = rows(meta, "generation-phase-gate")
    assert row["decision"] == "fail_open" and "no domain calendar" in row["extra"]["reason"]


def test_demand_check_logs_a_defer_as_block_and_a_missing_identity_as_fail_open(tmp_path, capsys, meta):
    posts = tmp_path / "posts.jsonl"
    posts.write_text(json.dumps({"id": "m1", "type": "directive", "author": "bravo", "text": "do x",
                                 "tags": ["requires_action_by:alpha"], "timestamp": "2026-09-02T10:00:00"}) + "\n",
                     encoding="utf-8")
    assert _gpg(tmp_path, capsys, "demand-check", "--posts-file", str(posts), "--author", "alpha") == 1
    assert _gpg(tmp_path, capsys, "demand-check", "--posts-file", str(posts), "--author", "") == 0
    first, second = rows(meta, "generation-phase-gate")
    assert (first["decision"], first["extra"]["check"], first["extra"]["unconsumed_count"]) == ("block", "demand", 1)
    assert second["decision"] == "fail_open"


def test_resolve_phase_is_a_lookup_and_logs_nothing(tmp_path, capsys, meta):
    assert _gpg(tmp_path, capsys, "resolve-phase") == 0
    assert rows(meta) == []


# --- the lane-terminal check ---------------------------------------------------------------------

def _reader(statuses):
    def reader(lane, source="world"):
        if lane in statuses:
            return statuses[lane], None
        return None, "reader error not_found: Aspiration " + lane + " not found"
    return reader


@pytest.mark.parametrize("lanes, decision, trigger, extra", [
    ("asp-011", "noop", None, {"excluded_terminal": 0, "degraded": 0}),
    ("asp-011,asp-014", "block", "asp-014", {"excluded_terminal": 1, "degraded": 0}),
    ("asp-011,asp-099", "fail_open", None, {"excluded_terminal": 0, "degraded": 1,
                                            "decision_path": "unreadable_lane_kept_in_floor"}),
    ("asp-014,asp-099", "block", "asp-014", {"excluded_terminal": 1, "degraded": 1}),
])
def test_the_lane_check_logs_its_own_decision_and_still_exits_zero(monkeypatch, capsys, meta, lanes, decision, trigger, extra):
    monkeypatch.setattr(LTC, "shell_read_status", _reader({"asp-011": "active", "asp-014": "completed"}))
    assert LTC.main(["check", "--lanes", lanes]) == 0
    verdict = json.loads(capsys.readouterr().out)
    assert verdict["excluded_terminal"] == (["asp-014"] if "asp-014" in lanes else [])
    [row] = rows(meta, "lane-terminal-gate")
    assert (row["decision"], row.get("trigger_matched"), row["caller"]) == (decision, trigger, "lane_terminal_check:check")
    for key, want in extra.items():
        assert row["extra"][key] == want, key


# --- the precondition CLI: only the refusal the daemon cannot see --------------------------------

def test_the_cli_logs_its_client_side_refusal_and_leaves_an_override_to_the_daemon(monkeypatch, capsys, meta):
    store = PCS_TESTS._OwnPrStore()
    rc, _, err = PCS_TESTS._main(monkeypatch, capsys, store, PCS_TESTS.OWN_PR_WAIT)
    assert rc == PCS_TESTS.PCS.RC_USAGE and "NOTHING WAS WRITTEN" in err
    [row] = rows(meta, "precondition-self-artifact")
    assert (row["decision"], row["caller"]) == ("block", "goal-precondition-set")
    assert row["extra"] == {"goal_id": "g-001-01", "layer": "client"}
    PCS_TESTS._main(monkeypatch, capsys, PCS_TESTS._OwnPrStore(), PCS_TESTS.OWN_PR_WAIT,
                    "--force-defer", PCS_TESTS.WHY)
    assert len(rows(meta, "precondition-self-artifact")) == 1


# --- the registry and the code agree --------------------------------------------------------------

LOGGED_IN = {
    "bash-store-write-guard": ["core/scripts/bash-store-write-guard.py"],
    "destructive-op-gate": ["core/scripts/bash-store-write-guard.py"],
    "shell-runs-python-gate": ["core/scripts/bash-store-write-guard.py"],
    "owner-proof-write-gate": ["core/scripts/bash-store-write-guard.py", "core/scripts/path-resolution-hook.py"],
    "defer-self-artifact": ["mind_api/src/endpoints/aspirations_write.py"],
    "defer-self-holder": ["mind_api/src/endpoints/aspirations_write.py"],
    "precondition-self-artifact": ["mind_api/src/endpoints/aspirations_write.py", "core/scripts/goal-precondition-set.py"],
    "generation-phase-gate": ["core/scripts/generation_phase_gate.py"],
    "lane-terminal-gate": ["core/scripts/lane_terminal_check.py"],
}


@pytest.mark.parametrize("gate_id", sorted(LOGGED_IN))
def test_the_registry_flag_and_the_logging_call_agree(gate_id):
    reg = yaml.safe_load((REPO / "core" / "config" / "gates.yaml").read_text(encoding="utf-8"))
    gate = {g["id"]: g for g in reg["gates"]}[gate_id]
    assert gate["instrumented"] is True
    for rel in LOGGED_IN[gate_id]:
        src = (REPO / rel).read_text(encoding="utf-8")
        assert "_gate_log" in src and '"%s"' % gate_id in src, (gate_id, rel)


@pytest.mark.parametrize("rel", ["core/scripts/gates/defer_self_artifact.py", "core/scripts/gates/defer_self_holder.py"])
def test_the_pure_gate_modules_stay_pure(rel):
    # their docstrings promise no env reads and no paths; the daemon and the CLI log for them
    assert "_gate_log" not in (REPO / rel).read_text(encoding="utf-8")
