"""owner_pii_write_gate.py -- the write-time owner-address gate (, guard-4061).

guard-4061 (the owner's personal address is written only in shape) was honor-system at
the file write: outbound_data_class (g-306-571) checks a post or a notification, and
nothing checked the Write / Edit / MultiEdit calls that author the files those records
are built from. This file pins the gate -- a refusal per tool, the net-increase rule
that lets a cleanup through, the one exemption, the fail-open paths -- and the hook
that calls it, through the production shape (the bash wrapper, no agent bound).

BOTH DIRECTIONS ARE PINNED (rb-8987): a fence that only proves it REFUSES has not been
shown to still ADMIT the work it must not block.

Fixtures use example.com only. The real owner address appears nowhere in this file.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
REPO = SCRIPTS.parent.parent
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(Path(__file__).resolve().parent))    # _bash_helpers lives beside the tests

import owner_pii_write_gate as opwg  # noqa: E402
from _bash_helpers import BASH  # noqa: E402

HOOK_SH = SCRIPTS / "path-resolution-hook.sh"
HOOK_PY = SCRIPTS / "path-resolution-hook.py"
OWNER = "operator@example.com"
SHAPED = "o***@e***.com"
OTHER = "ops@example.org"                 # a work/role address: guard-4061 permits it in full
NOWHERE = "/nonexistent-ayoai-pii-dir"    # a path whose file cannot exist, so a Write has no baseline
PATH = NOWHERE + "/notes.md"


def _check(tool, tool_input, path=PATH, owner=OWNER):
    return opwg.check(tool, tool_input, path, user_email=owner, record=False)


def _write(content, path=PATH, owner=OWNER):
    return _check("Write", {"file_path": path, "content": content}, path, owner)


def _edit(old, new, path=PATH, owner=OWNER):
    return _check("Edit", {"file_path": path, "old_string": old, "new_string": new}, path, owner)


def _multi(pairs, path=PATH, owner=OWNER):
    edits = [{"old_string": o, "new_string": n} for o, n in pairs]
    return _check("MultiEdit", {"file_path": path, "edits": edits}, path, owner)


# --- refusals: one per tool --------------------------------------------------------------------

def test_write_that_adds_the_address_is_refused_and_the_message_masks_it():
    v = _write("status\nping " + OWNER + "\n")
    assert v.decision == "refuse"
    assert "line 2" in v.message and SHAPED in v.message and "guard-4061" in v.message
    assert OWNER not in v.message


def test_edit_that_adds_the_address_is_refused():
    assert _edit("ping", "ping " + OWNER).decision == "refuse"


def test_multiedit_names_the_edit_that_adds_it():
    v = _multi([("a", "b"), ("c", "c " + OWNER)])
    assert v.decision == "refuse" and "edit 2 of 2" in v.message


@pytest.mark.parametrize("text", [OWNER.upper(), "<" + OWNER + ">", "mailto:" + OWNER, "x" + OWNER + "y"])
def test_the_match_is_case_insensitive_and_unanchored(text):
    assert _write(text).decision == "refuse"


# --- admits: the remedy, other addresses, and the work that removes the address -----------------

@pytest.mark.parametrize("text", [SHAPED, OTHER, "user@host", "a@b", "no address here", ""])
def test_the_shaped_address_and_other_addresses_pass(text):
    assert _write(text).decision == "allow"


def test_an_edit_that_removes_or_keeps_the_count_is_never_refused():
    assert _edit("ping " + OWNER, "ping " + SHAPED).decision == "allow"        # the cleanup
    assert _edit("ping " + OWNER, "ping").decision == "allow"                  # removed outright
    assert _edit("ping " + OWNER, "pong " + OWNER).decision == "allow"         # count unchanged
    assert _edit("ping", "ping " + OWNER).decision == "refuse"                 # +1 from none
    assert _edit("ping " + OWNER, "ping " + OWNER + " " + OWNER).decision == "refuse"   # +1 from one


def test_multiedit_is_judged_per_edit_not_in_aggregate():
    # edit 1 removes an address, edit 2 adds one elsewhere: the aggregate is 0, edit 2 still adds
    v = _multi([("x " + OWNER, "x"), ("y", "y " + OWNER)])
    assert v.decision == "refuse" and "edit 2 of 2" in v.message
    assert _multi([("x " + OWNER, "x " + SHAPED), ("y", "z")]).decision == "allow"


def test_write_is_judged_against_the_file_as_it_stands(tmp_path):
    f = tmp_path / "doc.md"
    f.write_text("old leak " + OWNER + "\n", encoding="utf-8")
    p = str(f)
    assert _write("rewrite keeping it " + OWNER, p).decision == "allow"        # count unchanged
    assert _write(OWNER + " and " + OWNER, p).decision == "refuse"             # +1
    assert _write("rewrite with it shaped " + SHAPED, p).decision == "allow"   # the cleanup
    assert _write("new leak " + OWNER, str(tmp_path / "fresh.md")).decision == "refuse"   # no baseline


def test_a_none_old_string_is_an_empty_baseline_not_the_file_on_disk(tmp_path):
    f = tmp_path / "doc.md"
    f.write_text("old leak " + OWNER + "\n", encoding="utf-8")
    assert _check("Edit", {"old_string": None, "new_string": OWNER}, str(f)).decision == "refuse"


# --- the one exemption: a gitignored env file ---------------------------------------------------

@pytest.mark.parametrize("name,decision", [
    (".env", "allow"), (".env.local", "allow"), (".env.local.bak", "allow"),
    (".env.example", "refuse"), (".env.production", "refuse"), ("notes.env", "refuse"),
    (".envrc", "refuse"), ("env.local", "refuse"),
])
def test_only_gitignored_env_files_are_exempt(name, decision):
    assert _write("USER_EMAIL=" + OWNER, NOWHERE + "/" + name).decision == decision


def test_a_windows_spelling_of_the_exempt_path_is_exempt():
    assert _write("USER_EMAIL=" + OWNER, "C:\\repo\\.env.local").decision == "allow"


# --- the gate's own failures fail OPEN, and say so ----------------------------------------------

def test_an_unset_owner_address_is_unavailable_never_clean_and_never_a_refusal():
    v = _write("ping " + OWNER, owner="")
    assert v.decision == "unavailable" and "NOT checked" in v.notes[0]
    assert _write("nothing to check", owner="").decision == "allow"   # no '@': nothing can carry an address


@pytest.mark.parametrize("tool,tool_input", [
    ("Write", None), ("Write", "text"), ("Write", {}), ("Write", {"content": 7}),
    ("Edit", {"new_string": None, "old_string": 3}),
    ("MultiEdit", {"edits": "no"}), ("MultiEdit", {"edits": [None, 5]}),
])
def test_malformed_input_is_allowed_and_never_raises(tool, tool_input):
    assert opwg.check(tool, tool_input, PATH, user_email=OWNER, record=False).decision == "allow"


class _Boom(dict):
    def get(self, *a, **k):
        raise RuntimeError("boom")


def test_an_internal_error_is_unavailable_and_names_its_type():
    v = opwg.check("Edit", _Boom(), PATH, user_email=OWNER, record=False)
    assert v.decision == "unavailable" and "RuntimeError" in v.notes[0]


def test_other_tools_are_not_judged():
    assert _check("Bash", {"command": "echo " + OWNER}).decision == "allow"
    assert _check("NotebookEdit", {"new_source": OWNER}).decision == "allow"


def test_a_text_with_no_at_sign_never_resolves_the_owner_or_logs(monkeypatch):
    monkeypatch.setattr(opwg.odc, "owner_email", lambda: pytest.fail("owner resolved for a text with no '@'"))
    monkeypatch.setattr(opwg, "_telemetry", lambda *a, **k: pytest.fail("logged for a text with no '@'"))
    assert opwg.check("Write", {"content": "x" * 1_000_000}, PATH).decision == "allow"


def test_the_owner_address_is_resolved_through_outbound_data_class_when_not_given(monkeypatch):
    monkeypatch.setattr(opwg.odc, "owner_email", lambda: OWNER)
    assert opwg.check("Write", {"content": "ping " + OWNER}, PATH, record=False).decision == "refuse"
    monkeypatch.setattr(opwg.odc, "owner_email", lambda: "")
    assert opwg.check("Write", {"content": "ping " + OWNER}, PATH, record=False).decision == "unavailable"


def test_the_message_never_carries_the_address_names_no_bypass_and_survives_braces():
    msgs = [_write("a " + OWNER, NOWHERE + "/{x}/{0}.md").message,
            _edit("a", OWNER, NOWHERE + "/{name}").message,
            _multi([("a", OWNER)]).message]
    for m in msgs:
        assert m and OWNER not in m and OWNER.upper() not in m
        assert SHAPED in m and "guard-4061" in m
        low = m.lower()
        assert not any(w in low for w in ("override", "bypass", "waive", "--force"))


# --- the registry names the gate and the hook really calls it -----------------------------------

def test_the_gate_is_registered_and_the_hook_calls_it():
    import yaml
    reg = yaml.safe_load((REPO / "core" / "config" / "gates.yaml").read_text(encoding="utf-8"))
    gate = {g["id"]: g for g in reg["gates"]}[opwg.GATE_ID]
    assert gate["script"] == "core/scripts/owner_pii_write_gate.py" and (REPO / gate["script"]).is_file()
    assert gate["instrumented"] is True and gate["retirement_eligible"] is False
    assert {Path(s["file"]).name for s in gate["sites"]} == {"path-resolution-hook.py"}
    src = HOOK_PY.read_text(encoding="utf-8")
    assert "owner_pii_write_gate" in src and opwg.GATE_ID in src


# --- the hook, through the production shape ------------------------------------------------------
# The harness runs `bash core/scripts/path-resolution-hook.sh` with the tool call as JSON on stdin and
# no MIND_AGENT in its environment (guard-1742: a hand-run with the agent set is a different shape).

pytestmark_hook = pytest.mark.skipif(shutil.which(BASH) is None, reason="needs bash")


def _env(tmp_path, owner, log):
    (tmp_path / "meta").mkdir(exist_ok=True)
    (tmp_path / "world").mkdir(exist_ok=True)
    env = {k: v for k, v in os.environ.items()
           if k not in ("MIND_AGENT", "MIND_SID", "USER_EMAIL", "GATE_LOG_ALLOW_PYTEST")}
    env.update({"STORAGE_BACKEND": "local", "PROJECT_ROOT": str(REPO).replace("\\", "/"),
                "MIND_META": str(tmp_path / "meta"), "MIND_WORLD": str(tmp_path / "world")})
    if owner is not None:
        env["USER_EMAIL"] = owner
    if log:
        env["GATE_LOG_ALLOW_PYTEST"] = "1"
    return env


def _payload(tmp_path, tool, content):
    path = str(tmp_path / "notes.md")
    tin = {"Write": {"file_path": path, "content": content},
           "Edit": {"file_path": path, "old_string": "ping", "new_string": content},
           "MultiEdit": {"file_path": path, "edits": [{"old_string": "ping", "new_string": content}]}}[tool]
    return {"tool_name": tool, "tool_input": tin, "session_id": "unbound-test"}


def _run_hook(tmp_path, payload, *, owner=OWNER, log=False):
    return subprocess.run([BASH, HOOK_SH.as_posix()], input=json.dumps(payload), env=_env(tmp_path, owner, log),
                          cwd=str(REPO), capture_output=True, text=True, timeout=120)


def _decision(p):
    if not p.stdout.strip():
        return "approve", ""
    hs = json.loads(p.stdout)["hookSpecificOutput"]
    return hs["permissionDecision"], hs["permissionDecisionReason"]


def _gate_rows(tmp_path):
    rows = []
    for f in sorted((tmp_path / "meta").glob("gate-firings*.jsonl")):
        rows += [json.loads(line) for line in f.read_text(encoding="utf-8").splitlines() if line.strip()]
    return [r for r in rows if r["gate_id"] == opwg.GATE_ID]


@pytestmark_hook
@pytest.mark.parametrize("tool", ["Write", "Edit", "MultiEdit"])
def test_the_hook_denies_each_write_tool_with_no_agent_bound(tmp_path, tool):
    p = _run_hook(tmp_path, _payload(tmp_path, tool, "ping " + OWNER))
    decision, reason = _decision(p)
    assert (p.returncode, decision) == (0, "deny"), p.stderr
    assert SHAPED in reason and "guard-4061" in reason
    assert OWNER not in p.stdout + p.stderr


@pytestmark_hook
@pytest.mark.parametrize("content", ["an ordinary note", "shaped " + SHAPED, "other " + OTHER])
def test_the_hook_still_admits_a_clean_write_and_the_shaped_remedy(tmp_path, content):
    p = _run_hook(tmp_path, _payload(tmp_path, "Write", content))
    assert (p.returncode, p.stdout.strip()) == (0, "")


@pytestmark_hook
def test_the_hook_leaves_a_block_row_and_a_noop_row_and_never_the_value(tmp_path):
    assert _decision(_run_hook(tmp_path, _payload(tmp_path, "Write", "ping " + OWNER), log=True))[0] == "deny"
    assert _decision(_run_hook(tmp_path, _payload(tmp_path, "Write", "contact " + OTHER), log=True))[0] == "approve"
    assert _decision(_run_hook(tmp_path, _payload(tmp_path, "Write", "no at sign"), log=True))[0] == "approve"
    rows = _gate_rows(tmp_path)
    assert [r["decision"] for r in rows] == ["block", "noop"]      # a text with no '@' leaves no row
    assert rows[0]["trigger_matched"] == "owner-email" and rows[0]["caller"] == "path-resolution-hook"
    assert (rows[0]["extra"]["added"], rows[0]["extra"]["baseline"]) == (1, 0)
    blob = "\n".join(f.read_text(errors="replace") for f in tmp_path.rglob("*") if f.is_file())
    assert OWNER not in blob and OWNER.upper() not in blob, "no store may receive the matched value"


@pytestmark_hook
def test_an_unset_owner_address_approves_and_leaves_a_fail_open_row(tmp_path):
    p = _run_hook(tmp_path, _payload(tmp_path, "Write", "ping " + OWNER), owner="", log=True)
    assert _decision(p)[0] == "approve"
    [row] = _gate_rows(tmp_path)
    assert row["decision"] == "fail_open" and "user_email_unset" in row["gate_error"]


@pytestmark_hook
def test_a_broken_gate_module_fails_open_and_the_hook_leaves_a_fail_open_row(tmp_path):
    # the hook's own except branch: the module is present in sys.modules but has no `check`
    code = ("import sys, types, runpy; sys.modules['owner_pii_write_gate'] = types.ModuleType('owner_pii_write_gate'); "
            "runpy.run_path(%r, run_name='__main__')" % str(HOOK_PY))
    p = subprocess.run([sys.executable, "-c", code], input=json.dumps(_payload(tmp_path, "Write", "ping " + OWNER)),
                       env=_env(tmp_path, OWNER, True), cwd=str(REPO), capture_output=True, text=True, timeout=120)
    assert (p.returncode, p.stdout.strip()) == (0, "")
    [row] = _gate_rows(tmp_path)
    assert (row["decision"], row["gate_error"], row["caller"]) == ("fail_open", "ImportError", "path-resolution-hook")
