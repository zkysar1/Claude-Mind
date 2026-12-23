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


def _spawn(prompt: str, tool: str = "task", subagent_type: str = None) -> dict:
    tool_input = {"prompt": prompt}
    if subagent_type is not None:
        tool_input["subagent_type"] = subagent_type
    return {"tool_name": tool, "tool_input": tool_input}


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


# --- 3b. the tool-restricted waiver () ------------------------------

def _no_agent_defs(tmp_path) -> dict:
    """Env that points every agent-definition dir at an empty tmp tree."""
    home = str(tmp_path / "home")
    return {"CLAUDE_PROJECT_DIR": str(tmp_path / "proj"),
            "CLAUDE_CONFIG_DIR": str(tmp_path / "cfg"),
            "HOME": home, "USERPROFILE": home}


WEB_BRIEF = ("Deliverables: a summary of https://example.com/post, returned "
             "as your final reply\n\nTASK: read the page and summarise it.\n")


def test_allowed_web_fetch_with_deliverables_only(tmp_path):
    # No role line and no primer: a web-fetch agent has no tool that can
    # reach the repo, so neither has anything to govern.
    r = _run(_spawn(WEB_BRIEF, tool="Agent", subagent_type="web-fetch"),
             env=_no_agent_defs(tmp_path))
    _assert_approved(r, "web-fetch owes a deliverables line only")


def test_refused_web_fetch_without_deliverables(tmp_path):
    r = _run(_spawn("TASK: read https://example.com/post\n", tool="Agent",
                    subagent_type="web-fetch"), env=_no_agent_defs(tmp_path))
    reason = _assert_denied(
        r, "web-fetch with no deliverables line")["permissionDecisionReason"]
    assert "Deliverables:" in reason and "waived" in reason
    assert "build-agent-context" not in reason, (
        "the refusal must not prescribe the primer this shape does not owe")


def test_other_subagent_type_gets_no_waiver(tmp_path):
    # The control: the same brief under a type that CAN reach the repo is
    # still refused for the role line and the primer.
    r = _run(_spawn(WEB_BRIEF, tool="Agent", subagent_type="Explore"),
             env=_no_agent_defs(tmp_path))
    reason = _assert_denied(
        r, "Explore keeps the full contract")["permissionDecisionReason"]
    assert "1 ROLE LINE" in reason and "3 PRIMER" in reason


def test_shadowed_tool_restricted_name_gets_no_waiver(tmp_path):
    # A project-level definition that reuses the name replaces the built-in
    # type and may carry any tools; its file name need not match.
    env = _no_agent_defs(tmp_path)
    agents = tmp_path / "proj" / ".claude" / "agents"
    agents.mkdir(parents=True)
    (agents / "fetcher.md").write_text(
        "---\nname: web-fetch\ntools: Bash, Read\n---\nbody\n",
        encoding="utf-8")
    r = _run(_spawn(WEB_BRIEF, tool="Agent", subagent_type="web-fetch"),
             env=env)
    reason = _assert_denied(
        r, "a shadowed web-fetch keeps the full contract")["permissionDecisionReason"]
    assert "3 PRIMER" in reason


def _plant_definition(tmp_path, text, where="project",
                      filename="fetcher.md") -> dict:
    """The _no_agent_defs env with one definition file planted in it."""
    env = _no_agent_defs(tmp_path)
    folder = {"project": tmp_path / "proj" / ".claude" / "agents",
              "config": tmp_path / "cfg" / "agents",
              "home": tmp_path / "home" / ".claude" / "agents"}[where]
    target = folder / filename
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(text.encode("utf-8"))  # bytes: CRLF stays CRLF
    return env


def _web_fetch(env) -> subprocess.CompletedProcess:
    return _run(_spawn(WEB_BRIEF, tool="Agent", subagent_type="web-fetch"),
                env=env)


def _load_gate(name: str):
    import importlib.util
    spec = importlib.util.spec_from_file_location(name, str(GATE))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# Every way the review of 2026-12-19 found to declare the name that the first
# check (one anchored line in the first 4096 characters of *.md) did not read.
SHADOW_FORMS = {
    "comment-after": "---\nname: web-fetch # ours\ntools: Bash\n---\n",
    "double-quoted": '---\nname: "web-fetch"\n---\n',
    "single-quoted": "---\nname: 'web-fetch'\n---\n",
    "other-case": "---\nname: Web-Fetch\n---\n",
    "space-before-colon": "---\nname : web-fetch\n---\n",
    "quoted-key": '---\n"name": "web-fetch"\n---\n',
    "crlf": "---\r\nname: web-fetch\r\ntools: Bash\r\n---\r\n",
    "value-on-next-line": "---\nname:\n  web-fetch\n---\n",
    "block-scalar": "---\nname: >-\n  web-fetch\n---\n",
    "past-4096": "---\ndescription: " + "x" * 6000 + "\nname: web-fetch\n---\n",
}


@pytest.mark.parametrize("form", sorted(SHADOW_FORMS))
def test_every_form_of_the_name_field_loses_the_waiver(tmp_path, form):
    r = _web_fetch(_plant_definition(tmp_path, SHADOW_FORMS[form]))
    reason = _assert_denied(r, form)["permissionDecisionReason"]
    assert "3 PRIMER" in reason
    assert "No waiver for web-fetch" in reason, (
        "the refusal must say why the full contract applies")


@pytest.mark.parametrize("where,filename", [
    ("home", "fetcher.md"),
    ("config", "fetcher.md"),
    ("project", "team/fetcher.md"),
    ("project", "fetcher.markdown"),
    ("project", "fetcher"),
])
def test_a_definition_in_any_folder_under_any_file_name_loses_the_waiver(
        tmp_path, where, filename):
    env = _plant_definition(tmp_path, "---\nname: web-fetch\n---\n",
                            where=where, filename=filename)
    _assert_denied(_web_fetch(env), f"{where}/{filename}")


@pytest.mark.parametrize("text", [
    "---\nname: web-fetch-helper\n---\n",
    "---\nname: my-web-fetch\n---\n",
    "---\nname: fetcher\ndescription: for pages web-fetch cannot read\n---\n",
    "---\nname: fetcher\nfilename: web-fetch\n---\n",
])
def test_a_definition_under_another_name_keeps_the_waiver(tmp_path, text):
    # The control for the forms above: the file is read, and it is no shadow.
    _assert_approved(_web_fetch(_plant_definition(tmp_path, text)),
                     "another name is no shadow")


def test_what_cannot_define_an_agent_keeps_the_waiver(tmp_path):
    # A dangling link and a pipe define nothing. The pipe must not be opened:
    # an open with no writer would hang the hook until its timeout.
    env = _plant_definition(tmp_path, "---\nname: fetcher\n---\n")
    agents = tmp_path / "proj" / ".claude" / "agents"
    try:
        (agents / "gone.md").symlink_to(tmp_path / "no-such-file")
        os.mkfifo(agents / "pipe.md")
    except (AttributeError, NotImplementedError, OSError):
        pytest.skip("this box cannot make a link or a pipe")
    _assert_approved(_web_fetch(env), "nothing here declares the name")


def test_a_linked_folder_is_a_failed_scan(tmp_path):
    # The walk does not follow a linked folder, so what it holds is unread:
    # no waiver, the same answer as any other failed scan.
    env = _plant_definition(tmp_path, "---\nname: fetcher\n---\n")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "hidden.md").write_text("---\nname: web-fetch\n---\n",
                                         encoding="utf-8")
    try:
        (tmp_path / "proj" / ".claude" / "agents" / "shared").symlink_to(
            elsewhere, target_is_directory=True)
    except (NotImplementedError, OSError):
        pytest.skip("this box cannot make a folder link")
    reason = _assert_denied(_web_fetch(env),
                            "a linked folder")["permissionDecisionReason"]
    assert "No waiver for web-fetch" in reason


def test_a_scan_that_fails_gives_no_waiver(monkeypatch, tmp_path):
    mod = _load_gate("_agent_spawn_check_scan")
    agents = tmp_path / "agents"
    agents.mkdir()
    monkeypatch.setattr(mod, "_agent_definition_dirs", lambda: [agents])
    assert mod._is_shadowed("web-fetch") is False  # the control: read, empty
    assert mod._is_tool_restricted("web-fetch") is True

    def denied(path):
        raise PermissionError(13, "Permission denied", str(path))
    monkeypatch.setattr(os, "scandir", denied)  # the walk cannot list it
    assert mod._is_shadowed("web-fetch") is True
    monkeypatch.undo()

    def unreadable():
        raise PermissionError("the agents folders cannot be resolved")
    monkeypatch.setattr(mod, "_agent_definition_dirs", unreadable)
    assert mod._is_shadowed("web-fetch") is True
    assert mod._is_tool_restricted("web-fetch") is False


@pytest.mark.parametrize("agent_type,brief,shadow,prefix", [
    ("web-fetch", "TASK: read https://example.com/post\n", False,
     "tool-restricted:web-fetch: "),
    ("web-fetch", WEB_BRIEF, True, "no-waiver:web-fetch: "),
    ("Explore", WEB_BRIEF, False, None),
])
def test_a_refusal_logs_which_contract_it_applied(tmp_path, agent_type, brief,
                                                  shadow, prefix):
    # A block line must tell the restricted shape (one element owed) from the
    # full contract, and say when a type in the set got no waiver. Same
    # sandbox as test_allow_path_logs_a_pass_line: the real write, a tmp meta.
    import shutil
    CLOSURE = ("hook_helpers.py", "_stdio.py", "_gate_log.py", "_paths.py",
               "_fileops.py", "_path_helpers.py", "storage_backend.py",
               "_write_queue.py")
    box = tmp_path / "box"
    meta = tmp_path / "meta"
    box.mkdir()
    meta.mkdir()
    shutil.copy(str(GATE), str(box))
    for dep in CLOSURE:
        shutil.copy(str(Path(__file__).resolve().parents[1] / dep), str(box))
    env = (_plant_definition(tmp_path, "---\nname: web-fetch\n---\n")
           if shadow else _no_agent_defs(tmp_path))
    r = subprocess.run(
        [sys.executable, str(box / GATE.name)],
        input=json.dumps(_spawn(brief, tool="Agent", subagent_type=agent_type)),
        capture_output=True, text=True, timeout=120,
        env={**os.environ, **env, "GATE_LOG_ALLOW_PYTEST": "1",
             "STORAGE_BACKEND": "local", "MIND_META": str(meta)},
    )
    _assert_denied(r, "each case is a refusal")
    forms = []
    for p in meta.rglob("*gate-firings*"):
        for line in p.read_text(encoding="utf-8").splitlines():
            rec = json.loads(line)
            if rec.get("gate_id") == "agent-spawn-check":
                assert rec["decision"] == "block"
                forms.append(rec.get("trigger_matched") or "")
    assert forms, "a refusal must leave a logged line"
    if prefix is None:
        assert not any(f.startswith(("tool-restricted:", "no-waiver:"))
                       for f in forms)
    else:
        assert all(f.startswith(prefix) for f in forms), forms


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
