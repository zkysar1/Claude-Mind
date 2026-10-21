"""Tests for core/scripts/agent-spawn-check.py (goal ).

The PreToolUse[Agent|Task] spawn check (owner item 1, 2026-10-15): refuse a
subagent brief without a role line, a deliverables list or the context-
builder primer; refuse a fork for multi-step work unless the brief opens
with the literal not-the-parent line.

Two properties matter most and are pinned hardest:
  1. it DENIES a genuinely unprimed spawn (else the check is decorative —
     0 of 34 historic briefs were built with the mandated builder);
  2. it FAILS OPEN on everything else. A false refusal blocks legitimate
     spawns fleet-wide, so every not-missing-element path must produce
     empty stdout + exit 0.

Outcome pins (g-115-12588 outcome 1):
  - a brief carrying a role line, a deliverables list and the primer is
    ALLOWED;
  - a brief missing ANY ONE of the three is REFUSED with a message naming
    what is missing and the builder command that fixes it;
Outcome pins (outcome 2):
  - a fork brief that does NOT open with the literal line is refused;
  - one that does (and carries role + deliverables) is allowed.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

GATE = Path(__file__).resolve().parents[1] / "agent-spawn-check.py"
REPO = Path(__file__).resolve().parents[3]

ROLE_RESEARCHER = "Role: researcher (READ-ONLY - do not write files, invoke skills, or call state-mutating scripts)"
ROLE_EXECUTOR = "Role: executor (Can write/commit/push - follow all CONSTRAINTS below)"
# The real builder primer CARRIES the role line (build-agent-context.py
# prints Role: ... inside the AGENT CONTEXT block) — that is the sanctioned
# shape, pinned in test_allowed_primer_carrying_role_counts_for_both.
PRIMER = ("================ AGENT CONTEXT =================\n"
          "Role: researcher (READ-ONLY - do not write files, invoke skills, or call state-mutating scripts)\n"
          "Category: framework-engineering\n"
          "-- IDENTITY --\nalpha\n"
          "-- CONSTRAINTS (3 guardrails) --\n- guard-323: spawn with the builder\n")
# A primer block WITHOUT the role line: the only way to isolate the role
# element (role detection and primer detection are independent in the hook).
PRIMER_NO_ROLE = ("================ AGENT CONTEXT =================\n"
                  "Category: framework-engineering\n"
                  "-- IDENTITY --\nalpha\n"
                  "-- CONSTRAINTS (3 guardrails) --\n- guard-323: spawn with the builder\n")
DELIVERABLES = ("Deliverables:\n"
                "- core/scripts/spawn-audit/report.md\n"
                "- g-115-12588 closure narrative\n")


def _run(payload, env=None) -> subprocess.CompletedProcess:
    body = payload if isinstance(payload, str) else json.dumps(payload)
    full_env = dict(os.environ)
    if env:
        full_env.update(env)
    return subprocess.run(
        [sys.executable, str(GATE)],
        input=body, capture_output=True, text=True, cwd=str(REPO),
        timeout=120, env=full_env,
    )


def _spawn(prompt: str, tool: str = "task") -> dict:
    return {"tool_name": tool, "tool_input": {"prompt": prompt}}


def _assert_approved(r: subprocess.CompletedProcess, why: str) -> None:
    assert r.returncode == 0, f"{why}: rc={r.returncode}"
    assert r.stdout.strip() == "", f"{why}: expected empty stdout, got {r.stdout!r}"


def _assert_denied(r: subprocess.CompletedProcess, why: str) -> dict:
    assert r.returncode == 0, f"{why}: hook contract: deny is exit 0 + JSON, not nonzero"
    assert r.stdout.strip(), f"{why}: expected a deny payload on stdout"
    out = json.loads(r.stdout)
    hso = out["hookSpecificOutput"]
    assert hso["hookEventName"] == "PreToolUse"
    assert hso["permissionDecision"] == "deny", f"{why}: {hso!r}"
    return hso


def _complete_fresh_brief() -> str:
    return (ROLE_RESEARCHER + "\n\n" + PRIMER + "\n" + DELIVERABLES +
            "\nTASK: read the tree and report findings.\n")


# --- 1. the three missing-element refusals (outcome 1) ----------------------

def test_refused_missing_role_line():
    # PRIMER_NO_ROLE: the sanctioned builder primer carries the role line,
    # so isolating the role element requires a primer block without it.
    r = _run(_spawn(PRIMER_NO_ROLE + "\n" + DELIVERABLES + "TASK: do the thing.\n"))
    hso = _assert_denied(r, "missing role line")
    reason = hso["permissionDecisionReason"]
    assert "ROLE LINE" in reason
    assert "build-agent-context.sh" in reason, "refusal must name the builder command"


def test_refused_missing_deliverables():
    r = _run(_spawn(ROLE_RESEARCHER + "\n\n" + PRIMER + "\nTASK: report back.\n"))
    hso = _assert_denied(r, "missing deliverables")
    assert "DELIVERABLES" in hso["permissionDecisionReason"]
    assert "build-agent-context.sh" in hso["permissionDecisionReason"]


def test_refused_missing_primer():
    r = _run(_spawn(ROLE_RESEARCHER + "\n\n" + DELIVERABLES + "TASK: do the thing.\n"))
    hso = _assert_denied(r, "missing primer")
    assert "PRIMER" in hso["permissionDecisionReason"]
    assert "build-agent-context.sh" in hso["permissionDecisionReason"]


def test_refused_missing_all_three_names_all_three():
    r = _run(_spawn("go read some files and tell me stuff"))
    hso = _assert_denied(r, "missing all three")
    reason = hso["permissionDecisionReason"]
    assert "ROLE LINE" in reason and "DELIVERABLES" in reason and "PRIMER" in reason


# --- 2. the allow case (outcome 1) ------------------------------------------

def test_allowed_complete_fresh_brief():
    _assert_approved(_run(_spawn(_complete_fresh_brief())), "complete fresh brief")


def test_allowed_complete_executor_brief():
    brief = (ROLE_EXECUTOR + "\n\n" +
             PRIMER.replace(ROLE_RESEARCHER, ROLE_EXECUTOR, 1) + "\n" +
             DELIVERABLES + "TASK: fix the script.\n")
    _assert_approved(_run(_spawn(brief)), "complete executor brief")


def test_allowed_primer_carrying_role_counts_for_both():
    # The builder's own output contains the role line; a brief that embeds
    # the primer plus a deliverables list is complete even without a
    # separately written role line (the role line is INSIDE the primer).
    brief = PRIMER + "\n" + DELIVERABLES + "TASK: research.\n"
    _assert_approved(_run(_spawn(brief)), "primer-embedded role line")


# --- 3. the fork rule (outcome 2) -------------------------------------------

FORK_LINE = "You are not the parent; do only this; write only these files."


def test_refused_fork_line_without_role_and_deliverables():
    r = _run(_spawn(FORK_LINE + "\njust continue what you were doing\n"))
    hso = _assert_denied(r, "fork without role/deliverables")
    reason = hso["permissionDecisionReason"]
    assert "ROLE LINE" in reason and "DELIVERABLES" in reason
    # The primer must NOT be demanded of a fork (it is waived by design).
    assert "3 PRIMER" not in reason


def test_allowed_fork_line_with_role_and_deliverables():
    brief = FORK_LINE + "\n" + ROLE_EXECUTOR + "\n" + DELIVERABLES + \
        "Do exactly this one thing and stop.\n"
    _assert_approved(_run(_spawn(brief)), "fork with role+deliverables, primer waived")


def test_refused_fork_line_not_at_opening():
    # The line must OPEN the brief: a mid-brief occurrence does not make a
    # fork of an otherwise unprimed brief.
    brief = ("TASK: keep going with the parent plan.\n" + FORK_LINE + "\n" +
             ROLE_RESEARCHER + "\n" + DELIVERABLES)
    r = _run(_spawn(brief))
    hso = _assert_denied(r, "fork line not at the opening")
    assert "PRIMER" in hso["permissionDecisionReason"]


def test_refused_role_and_deliverables_but_no_fork_line_and_no_primer():
    # A brief that looks fork-ish but never says so is judged fresh.
    brief = ("do only this; write only these files\n" + ROLE_RESEARCHER + "\n" +
             DELIVERABLES)
    r = _run(_spawn(brief))
    hso = _assert_denied(r, "fork-like text, no literal fork line")
    assert "PRIMER" in hso["permissionDecisionReason"]


# --- 4. the audited override (outcome 4) ------------------------------------

def test_override_allows_a_missing_brief():
    env = {"AGENT_SPAWN_CHECK_OVERRIDE": "one-step probe, no stores touched"}
    _assert_approved(_run(_spawn("throwaway probe, no primer"), env=env),
                     "override with justification")


def test_empty_override_is_not_an_override():
    env = {"AGENT_SPAWN_CHECK_OVERRIDE": "   "}
    _assert_denied(_run(_spawn("no primer here"), env=env),
                   "blank override must not allow")


# --- 5. scope + fail-open (outcome 4) ---------------------------------------

def test_non_spawn_tool_is_approved():
    _assert_approved(_run({"tool_name": "Bash",
                           "tool_input": {"command": "ls"}}),
                     "non-spawn tool")


def test_spawn_tool_name_casing_variants():
    for tool in ("Agent", "Task", "task"):
        _assert_approved(_run(_spawn(_complete_fresh_brief(), tool=tool)),
                         f"complete brief under tool name {tool!r}")


def test_empty_prompt_is_approved():
    _assert_approved(_run(_spawn("")), "empty prompt (uncheckable text)")


def test_missing_prompt_field_is_approved():
    _assert_approved(_run({"tool_name": "task", "tool_input": {}}),
                     "missing prompt field")


def test_garbage_stdin_fails_open():
    _assert_approved(_run("this is not json"), "garbage stdin")


def test_deliverables_header_with_no_entry_is_not_enough():
    r = _run(_spawn(ROLE_RESEARCHER + "\n\n" + PRIMER +
                    "\nDeliverables:\n (to be determined)\nTASK: go.\n"))
    _assert_denied(r, "Deliverables: header with no file/record name")


def test_deliverables_record_id_counts():
    brief = (ROLE_RESEARCHER + "\n\n" + PRIMER + "\n" +
             "Deliverables: closure narrative for g-115-4638\nTASK: write it.\n")
    _assert_approved(_run(_spawn(brief)), "record-id deliverable")


def test_allow_path_logs_a_pass_line():
    # Outcome 1's "gate log records an allow" half: a complete brief must
    # leave a `pass` firing (gate_id=agent-spawn-check, form=brief-complete).
    # Measured before the pin: the allow call carried extra=None, a kwarg
    # _log() does not accept — TypeError swallowed by _log's never-raises
    # contract, so allows left NO line at all. This test makes that
    # regression impossible (the sandbox closure carries hook_helpers +
    # _stdio so the real allow path runs end-to-end).
    import shutil
    import tempfile
    CLOSURE = ("hook_helpers.py", "_stdio.py", "_gate_log.py", "_paths.py",
               "_fileops.py", "_path_helpers.py", "storage_backend.py",
               "_write_queue.py")
    with tempfile.TemporaryDirectory(prefix="spawn-check-allow-") as td:
        meta = Path(td) / "meta"
        meta.mkdir()
        shutil.copy(str(GATE), td)
        for dep in CLOSURE:
            shutil.copy(str(Path(__file__).resolve().parents[1] / dep), td)
        r = subprocess.run(
            [sys.executable, str(Path(td) / GATE.name)],
            input=json.dumps(_spawn(_complete_fresh_brief())),
            capture_output=True, text=True, timeout=120,
            env={**os.environ, "GATE_LOG_ALLOW_PYTEST": "1",
                 "STORAGE_BACKEND": "local",
                 "MIND_META": str(meta)},
        )
        _assert_approved(r, "complete brief must be allowed")
        fired = []
        for p in meta.rglob("*gate-firings*"):
            for line in p.read_text(encoding="utf-8").splitlines():
                rec = json.loads(line)
                if rec.get("gate_id") == "agent-spawn-check":
                    fired.append(rec)
        assert fired, "an allow must leave a logged line (outcome 1)"
        assert all(rec["decision"] == "pass" for rec in fired)
        assert any(rec.get("trigger_matched") == "brief-complete"
                   for rec in fired)


# --- 6. own-error logging (outcome 4: "fails open on its own error with a
#        logged line") --------------------------------------------------------

def test_own_error_logs_fail_open_with_repr(monkeypatch):
    # Driver-level: an exception inside main (here: the hook_helpers import
    # blown away) must NOT propagate out of _main_guarded, and must leave a
    # fail_open firing carrying the exception's repr. The _log stub is the
    # seam: in THIS process the real _gate_log self-suppresses under
    # PYTEST_CURRENT_TEST; the subprocess test below pins the real write.
    import importlib.util
    spec = importlib.util.spec_from_file_location("_agent_spawn_check_mod", str(GATE))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    calls = []
    monkeypatch.setattr(mod, "_log",
                        lambda *a, **kw: calls.append((a, kw)))
    monkeypatch.setitem(sys.modules, "hook_helpers", None)
    mod._main_guarded()  # must return, not raise (fail open)
    assert calls, "own error must log a line (outcome 4)"
    args, kwargs = calls[0]
    assert args[0] == "fail_open"
    assert "own-error fail-open" in kwargs["form"]
    assert "hook_helpers" in kwargs["error"]


def test_corrupted_hook_helpers_fails_open_and_logs_line():
    # Subprocess-level end-to-end: a hook_helpers.py that cannot be imported
    # must (a) still yield an APPROVED spawn (exit 0, empty stdout) and
    # (b) leave a fail_open firing with the error in the gate-firings store.
    # The sandbox copies the hook plus the FULL import closure of
    # _gate_log.log() (verified by probe: a missing _write_queue — a lazy
    # import inside _fileops.acquire_lock — silently kills the write via
    # log()'s never-raises contract, leaving only the fail-open verdict).
    # MIND_META points at a private tmp dir so the pinned write cannot touch
    # the shared store; GATE_LOG_ALLOW_PYTEST=1 is the canonical opt-out of
    # _gate_log's PYTEST_CURRENT_TEST suppression ( pattern).
    import shutil
    import tempfile
    CLOSURE = ("_gate_log.py", "_paths.py", "_fileops.py", "_path_helpers.py",
               "storage_backend.py", "_write_queue.py")
    with tempfile.TemporaryDirectory(prefix="spawn-check-corrupt-") as td:
        meta = Path(td) / "meta"
        meta.mkdir()
        shutil.copy(str(GATE), td)
        for dep in CLOSURE:
            shutil.copy(str(Path(__file__).resolve().parents[1] / dep), td)
        (Path(td) / "hook_helpers.py").write_text(
            "raise RuntimeError('simulated corrupted helper module')\n",
            encoding="utf-8",
        )
        r = subprocess.run(
            [sys.executable, str(Path(td) / GATE.name)],
            input=json.dumps(_spawn("no primer, corrupted helper")),
            capture_output=True, text=True, timeout=120,
            env={**os.environ, "GATE_LOG_ALLOW_PYTEST": "1",
                 "STORAGE_BACKEND": "local",
                 "MIND_META": str(meta)},
        )
        _assert_approved(r, "corrupted hook_helpers must fail open")
        fired = []
        for p in meta.rglob("*gate-firings*"):
            for line in p.read_text(encoding="utf-8").splitlines():
                rec = json.loads(line)
                if rec.get("gate_id") == "agent-spawn-check":
                    fired.append(rec)
        assert fired, "own error must leave a logged line (outcome 4)"
        assert all(rec["decision"] == "fail_open" for rec in fired)
        # `import` re-raises the module's own top-level exception, so the
        # logged repr carries the corrupted module's message (measured:
        # gate_error="RuntimeError('simulated corrupted helper module')"),
        # not the module name.
        assert any("simulated corrupted helper module"
                   in (rec.get("gate_error") or "") for rec in fired)
