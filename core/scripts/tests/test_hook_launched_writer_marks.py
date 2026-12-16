"""Hook-launched Mind-store writes carry a session mark ().

The subagent write guard (core/scripts/subagent-write-guard.py, g-115-12589) refuses
a writer wrapper call when a harness marker (CLAUDECODE or ZAKCODE_SESSION) is set
and MIND_SID is not. Hook subprocesses are exactly that shape. Measured on a Claude
Code box (cc-02, 2026-10-19): 2,181 hook-launcher processes across 47 scripts all
carried CLAUDECODE and CLAUDE_PROJECT_DIR and none carried MIND_SID, MIND_AGENT or
ZAKCODE_SESSION. So every hook-launched writer call is refused unless the call itself
carries MIND_SID, and nothing in the hook or the writer says so when it happens:
loop-exhaustion-fence and recovery-yank-reverse swallow the exit code, and a refused
suppression breadcrumb makes stop-reason-record.py SEND the email it had suppressed.

The suite has the same shape (measured by the 322-file scoped run that landed the
guard: 157 failures in 23 files): its conftests scrub MIND_SID and leave CLAUDECODE,
and tests copy a wrapper into a sandbox tree that holds no guard script.

Four groups of cases:

  1. The guard's own env matrix, run against a tmp COPY of the module so its audit
     log lands in the tmp tree and not in core/logs/. Case 2 is the measured hook env.
  2. One static case per hook-launched call site: the executed command carries the
     mark. Each is paired with a negative control that strips the mark from the real
     source line and requires the same pattern to REJECT it, so a pattern that
     matches everything cannot pass (guard-1742).
  3. One behavioural case for the Python site (housekeeping-tick `_add_goal`): a stub
     writer runs the REAL guard under the measured hook env, so the case goes red
     when the mark is missing and green when it is present.
  4. The ten guarded wrappers: each refuses an unmarked harness call when the guard
     script is beside it, and fails OPEN when the script is absent.
"""

import importlib.util
import os
import pathlib
import re
import shutil
import subprocess
import sys

import pytest

SCRIPT_DIR = pathlib.Path(__file__).resolve().parents[1]
CORE_ROOT = SCRIPT_DIR.parent
sys.path.insert(0, str(SCRIPT_DIR))

GUARD_SRC = SCRIPT_DIR / "subagent-write-guard.py"
CENSUS_DOC = CORE_ROOT / "config" / "conventions" / "subagent-write-census.md"


# ---------------------------------------------------------------- 1. the guard's env matrix

def _guard_copy(tmp_path):
    """A tmp copy of the module: it derives its audit-log root from its own location."""
    dest = tmp_path / "core" / "scripts"
    dest.mkdir(parents=True)
    copy = dest / "subagent-write-guard.py"
    shutil.copy2(GUARD_SRC, copy)
    return copy


def _run_guard(copy, extra_env):
    """rc of the guard under an env holding ONLY PATH/HOME plus extra_env (no ambient MIND_*)."""
    env = {"PATH": os.environ.get("PATH", ""), "HOME": os.environ.get("HOME", "")}
    env.update(extra_env)
    proc = subprocess.run([sys.executable, str(copy), "probe-caller"], env=env,
                          capture_output=True, text=True, timeout=30)
    return proc.returncode, proc.stderr


GUARD_MATRIX = [
    ("no-harness-bare", {}, 0),
    # the measured hook env on a Claude Code box: refused unless the call is marked
    ("claudecode-hook-env", {"CLAUDECODE": "1", "CLAUDE_PROJECT_DIR": "/x"}, 3),
    ("zakcode-only", {"ZAKCODE_SESSION": "s1"}, 3),
    ("claudecode-marked", {"CLAUDECODE": "1", "MIND_SID": "s1"}, 0),
    ("zakcode-marked", {"ZAKCODE_SESSION": "s1", "MIND_SID": "s1"}, 0),
    ("both-markers-unmarked", {"CLAUDECODE": "1", "ZAKCODE_SESSION": "s1"}, 3),
    ("both-markers-marked", {"CLAUDECODE": "1", "ZAKCODE_SESSION": "s1", "MIND_SID": "s1"}, 0),
    ("researcher-role-beats-the-mark",
     {"CLAUDECODE": "1", "MIND_SID": "s1", "MIND_SUBAGENT_ROLE": "researcher"}, 3),
    ("executor-role-needs-no-mark", {"CLAUDECODE": "1", "MIND_SUBAGENT_ROLE": "executor"}, 0),
    ("researcher-with-override",
     {"CLAUDECODE": "1", "MIND_SID": "s1", "MIND_SUBAGENT_ROLE": "researcher",
      "MIND_WRITE_OVERRIDE": "operator"}, 0),
    ("unmarked-with-override", {"CLAUDECODE": "1", "MIND_WRITE_OVERRIDE": "operator"}, 0),
    ("researcher-role-without-harness-marker", {"MIND_SUBAGENT_ROLE": "researcher"}, 0),
    ("executor-role-on-zakcode", {"ZAKCODE_SESSION": "s1", "MIND_SUBAGENT_ROLE": "executor"}, 0),
    ("empty-sid-is-unmarked", {"CLAUDECODE": "1", "MIND_SID": ""}, 3),
    ("agent-name-is-not-a-marker", {"CLAUDECODE": "1", "MIND_AGENT": "alpha"}, 3),
    # : once zakcode fires the session's hooks inside a subagent (its ADR-0367) the call
    # carries the parent's MIND_SID and its own MIND_SUBAGENT_ID: still a subagent on zakcode,
    # unchanged on Claude Code, and an explicit executor still writes.
    ("zakcode-subagent-carrying-the-parents-sid",
     {"ZAKCODE_SESSION": "s1", "MIND_SID": "s1", "MIND_SUBAGENT_ID": "c1"}, 3),
    ("claudecode-subagent-id-changes-nothing",
     {"CLAUDECODE": "1", "MIND_SID": "s1", "MIND_SUBAGENT_ID": "c1"}, 0),
    ("executor-role-beats-the-zakcode-subagent-id",
     {"ZAKCODE_SESSION": "s1", "MIND_SID": "s1", "MIND_SUBAGENT_ID": "c1",
      "MIND_SUBAGENT_ROLE": "executor"}, 0),
]


# The suite's own shape (): the conftests scrub MIND_SID and leave CLAUDECODE, so
# a wrapper a test launches is an unmarked harness writer unless layer 2 sees the pytest run.
# Layer 1 (the explicit role marker) must stay live under pytest.
PYTEST_MATRIX = [
    ("pytest-run-is-a-fixture-not-a-subagent",
     {"CLAUDECODE": "1", "PYTEST_CURRENT_TEST": "t.py::x (call)"}, 0),
    ("pytest-run-keeps-the-layer-1-role-marker",
     {"CLAUDECODE": "1", "MIND_SID": "s1", "PYTEST_CURRENT_TEST": "t.py::x (call)",
      "MIND_SUBAGENT_ROLE": "researcher"}, 3),
]


def test_guard_matrix_has_eighteen_cases():
    assert len(GUARD_MATRIX) == 18


@pytest.mark.parametrize("name,extra_env,expected_rc", GUARD_MATRIX + PYTEST_MATRIX,
                         ids=[c[0] for c in GUARD_MATRIX + PYTEST_MATRIX])
def test_guard_env_matrix(tmp_path, name, extra_env, expected_rc):
    rc, err = _run_guard(_guard_copy(tmp_path), extra_env)
    assert rc == expected_rc, f"{name}: rc={rc} stderr={err[:200]!r}"
    if expected_rc == 3:
        assert "REFUSED" in err
        # Its usual reader is a refused sub-agent: it is told to stop and hand the write back, and
        # the refusal names no variable that gets past the guard (guard-5593, guard-3803).
        assert "Return to your parent now" in err, err[:400]
        assert "=executor" not in err and "MIND_WRITE_OVERRIDE" not in err, err[:400]


# ---------------------------------------------------------------- 2. static, one case per call site

def _logical_lines(path):
    """Non-comment logical lines of a shell file, backslash continuations joined."""
    out, buf = [], ""
    for raw in path.read_text(encoding="utf-8").splitlines():
        buf = f"{buf} {raw.strip()}" if buf else raw.rstrip()
        if buf.endswith("\\"):
            buf = buf[:-1].rstrip()
            continue
        out.append(buf)
        buf = ""
    if buf:
        out.append(buf)
    return [ln for ln in out if not ln.lstrip().startswith("#")]


# (id, script, hook event, executed-invocation filter, mark pattern, invocations expected)
SITES = [
    ("loop-exhaustion-fence/board-post", "loop-exhaustion-fence.sh", "Stop",
     r'bash\s+"\$SCRIPT_DIR/board-post\.sh"',
     r'MIND_SID="\$HOOK_SID"\s+bash\s+"\$SCRIPT_DIR/board-post\.sh"', 1),
    ("loop-exhaustion-fence/recorder", "loop-exhaustion-fence.sh", "Stop",
     r'"\$SCRIPT_DIR/stop-reason-record\.py"',
     r'MIND_SID="\$HOOK_SID"\s+"\$\{PYRUN\[@\]\}"\s+"\$SCRIPT_DIR/stop-reason-record\.py"', 1),
    ("recovery-yank-reverse/board-post", "recovery-yank-reverse.sh", "Stop",
     r'bash\s+"\$SCRIPT_DIR/board-post\.sh"',
     r'\|\s*MIND_SID="\$SID"\s+\$TMO\s+bash\s+"\$SCRIPT_DIR/board-post\.sh"', 1),
    ("recovery-gate/recorder", "recovery-gate.sh", "SessionStart",
     r'python3\s+"\$SCRIPT_DIR/stop-reason-record\.py"',
     r'env\s+\$\{SESSION_ID:\+"MIND_SID=\$SESSION_ID"\}\s+python3\s+"\$SCRIPT_DIR/stop-reason-record\.py"', 2),
    # MIND_AGENT rides along since 2026-11-09 (one temp home): lane S sweeps the
    # bound agent's scratch, and a SessionStart hook inherits no MIND_* env.
    ("sessionstart-orchestrator/housekeeping-tick", "sessionstart-orchestrator.sh", "SessionStart",
     r'python3\s+"\$_hk"\s+--tick',
     r'env\s+\$\{_hk_sid:\+"HK_FILER_SID=\$_hk_sid"\}\s+\$\{_hk_agent:\+"MIND_AGENT=\$_hk_agent"\}'
     r'\s+python3\s+"\$_hk"\s+--tick', 1),
]


def _site_lines(script, invocation):
    return [ln for ln in _logical_lines(SCRIPT_DIR / script) if re.search(invocation, ln)]


@pytest.mark.parametrize("site_id,script,event,invocation,mark,expected", SITES,
                         ids=[s[0] for s in SITES])
def test_hook_launched_call_carries_the_mark(site_id, script, event, invocation, mark, expected):
    lines = _site_lines(script, invocation)
    assert len(lines) == expected, f"{site_id}: found {len(lines)} invocation(s), expected {expected}"
    for ln in lines:
        assert re.search(mark, ln), f"{site_id} ({event} hook): invocation is unmarked: {ln[:160]}"


@pytest.mark.parametrize("site_id,script,event,invocation,mark,expected", SITES,
                         ids=[s[0] for s in SITES])
def test_mark_pattern_rejects_the_unmarked_line(site_id, script, event, invocation, mark, expected):
    """Negative control: strip the mark from the real line; the same pattern must fail."""
    lines = _site_lines(script, invocation)
    assert lines
    if not all(re.search(mark, ln) for ln in lines):
        pytest.skip("source line is already unmarked; test_hook_launched_call_carries_the_mark reports it")
    strip = re.compile(r'(env\s+\$\{\w+:\+"[A-Z_]+=\$\w+"\}\s+|MIND_SID="\$\w+"\s+)')
    for ln in lines:
        unmarked = strip.sub("", ln)
        assert unmarked != ln, f"{site_id}: nothing to strip, the control is vacuous"
        assert not re.search(mark, unmarked), f"{site_id}: pattern accepts an unmarked line"


def test_recorder_clear_is_the_documented_exempt_invocation():
    """recovery-yank-reverse calls the recorder only with --clear, which never notifies."""
    import ast
    lines = _site_lines("recovery-yank-reverse.sh", r'stop-reason-record\.py')
    assert len(lines) == 1 and "--clear" in lines[0]
    tree = ast.parse((SCRIPT_DIR / "stop-reason-record.py").read_text(encoding="utf-8"))
    funcs = {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}
    assert "clear" in funcs
    seen, todo = set(), ["clear"]
    while todo:
        name = todo.pop()
        if name in seen:
            continue
        seen.add(name)
        called = {n.id for n in ast.walk(funcs[name]) if isinstance(n, ast.Name)}
        called |= {n.attr for n in ast.walk(funcs[name]) if isinstance(n, ast.Attribute)}
        todo.extend(c for c in called if c in funcs)
    assert not seen & {"_send_notification", "post_suppression_breadcrumb", "record"}, seen


def test_reducer_self_fence_recorder_inherits_the_heartbeat_mark():
    """reducer-self-fence.sh runs from heartbeat-tick.sh, whose hook-side launcher marks it."""
    text = (SCRIPT_DIR / "_shared_tick.py").read_text(encoding="utf-8")
    assert re.search(r'env\["MIND_SID"\]\s*=\s*sid', text)
    fence = _site_lines("reducer-self-fence.sh", r'python3\s+"\$SCRIPT_DIR/stop-reason-record\.py"')
    assert len(fence) == 1, "the inherited-mark claim covers exactly one invocation"


def test_census_doc_names_every_hook_launched_site():
    doc = CENSUS_DOC.read_text(encoding="utf-8")
    assert re.search(r"^## HOOK-LAUNCHED CALLS", doc, re.M)
    for site_id, script, *_ in SITES:
        assert script in doc, f"{CENSUS_DOC.name} does not list {script}"
    for token in ("housekeeping-tick.py", "reducer-self-fence.sh", "recovery-yank-reverse.sh"):
        assert token in doc


# ---------------------------------------------------------------- 3. behavioural, the Python site

def _load_housekeeping():
    spec = importlib.util.spec_from_file_location(
        "housekeeping_tick_marks", SCRIPT_DIR / "housekeeping-tick.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def stub_writer(tmp_path, monkeypatch):
    """An aspirations-add-goal.sh stand-in that runs the REAL guard, then records MIND_SID."""
    copy = _guard_copy(tmp_path)
    fake_dir = tmp_path / "fake-scripts"
    fake_dir.mkdir()
    seen = tmp_path / "seen-sid.txt"
    script = fake_dir / "aspirations-add-goal.sh"
    script.write_text(
        "#!/usr/bin/env bash\n"
        # pytest exports PYTEST_CURRENT_TEST and the guard exempts a pytest run, so drop it here:
        # this stub stands for a hook-launched writer, which is never a pytest run.
        f'env -u PYTEST_CURRENT_TEST "{sys.executable}" "{copy}" "$0" || exit 3\n'
        "cat >/dev/null\n"
        f'printf "%s" "${{MIND_SID:-}}" > "{seen}"\n'
        "echo '{\"ok\":true}'\n", encoding="utf-8")
    script.chmod(0o755)
    for name in ("MIND_SID", "MIND_AGENT", "ZAKCODE_SESSION", "HK_FILER_SID", "MIND_WRITE_OVERRIDE",
                 "MIND_SUBAGENT_ROLE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("CLAUDECODE", "1")          # the measured hook env: harness marker, no MIND_SID
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(CORE_ROOT.parent))
    mod = _load_housekeeping()
    monkeypatch.setattr(mod, "SCRIPT_DIR", fake_dir)
    return mod, seen


def test_add_goal_without_a_hook_session_is_refused_by_the_real_guard(stub_writer):
    mod, seen = stub_writer
    result = mod._add_goal({"title": "probe"})
    assert result.get("filed") is False and result.get("rc") == 3
    assert not seen.exists()


def test_add_goal_with_the_hook_session_passes_the_real_guard(stub_writer, monkeypatch):
    mod, seen = stub_writer
    monkeypatch.setenv("HK_FILER_SID", "hook-session-1")
    assert mod._add_goal({"title": "probe"}) == {"filed": True}
    assert seen.read_text() == "hook-session-1"


def test_add_goal_keeps_a_real_ambient_mark(stub_writer, monkeypatch):
    mod, seen = stub_writer
    monkeypatch.setenv("MIND_SID", "ambient-session")
    monkeypatch.setenv("HK_FILER_SID", "hook-session-1")
    assert mod._add_goal({"title": "probe"}) == {"filed": True}
    assert seen.read_text() == "ambient-session"


# ---------------------------------------------------------------- 4. the guarded wrappers

WRITER_WRAPPERS = (
    "board-post.sh", "aspirations-claim.sh", "aspirations-release.sh", "aspirations-add-goal.sh",
    "aspirations-update-goal.sh", "goal-field-append.sh", "reasoning-bank-add.sh",
    "reasoning-bank-update-field.sh", "guardrails-add.sh", "guardrails-update-field.sh",
    "category-registry.sh",
)
GUARD_SH = "subagent-write-guard.sh"


def _sandbox(tmp_path, wrapper, with_guard):
    """A throwaway project tree holding one wrapper and, optionally, the real guard beside it."""
    scripts = tmp_path / "core" / "scripts"
    scripts.mkdir(parents=True)
    shutil.copy2(SCRIPT_DIR / wrapper, scripts / wrapper)
    # goal-field-append.sh and category-registry.sh source a helper BEFORE their guard line
    shutil.copy2(SCRIPT_DIR / "_paths.sh", scripts / "_paths.sh")
    if with_guard:
        shutil.copy2(SCRIPT_DIR / GUARD_SH, scripts / GUARD_SH)
        shutil.copy2(GUARD_SRC, scripts / "subagent-write-guard.py")
    return scripts / wrapper


def _run_wrapper(path):
    """The measured hook env: a harness marker, no MIND_SID, no pytest signal."""
    from _runtime_bash import BASH
    env = {"PATH": os.environ.get("PATH", ""), "HOME": os.environ.get("HOME", ""), "CLAUDECODE": "1"}
    return subprocess.run([BASH, str(path), "--help"], env=env, stdin=subprocess.DEVNULL,
                          capture_output=True, text=True, timeout=60)


@pytest.mark.parametrize("wrapper", WRITER_WRAPPERS)
def test_a_guarded_wrapper_refuses_an_unmarked_harness_call(tmp_path, wrapper):
    r = _run_wrapper(_sandbox(tmp_path, wrapper, with_guard=True))
    assert r.returncode == 3 and "REFUSED" in r.stderr, (r.returncode, r.stderr[:300])


@pytest.mark.parametrize("wrapper", WRITER_WRAPPERS)
def test_a_guarded_wrapper_fails_open_when_the_guard_script_is_absent(tmp_path, wrapper):
    r = _run_wrapper(_sandbox(tmp_path, wrapper, with_guard=False))
    assert "subagent-write-guard" not in r.stderr, r.stderr[:300]
    assert r.returncode != 3, (r.returncode, r.stderr[:300])


@pytest.mark.parametrize("wrapper", WRITER_WRAPPERS)
def test_the_guard_line_tests_for_the_guard_script_before_calling_it(wrapper):
    lines = [ln for ln in _logical_lines(SCRIPT_DIR / wrapper) if GUARD_SH in ln]
    assert len(lines) == 1, lines
    assert re.search(
        r'^if \[ -f "\$CORE_ROOT/scripts/subagent-write-guard\.sh" \] '
        r'&& ! bash "\$CORE_ROOT/scripts/subagent-write-guard\.sh" "\$0"; then exit 3; fi$',
        lines[0]), lines[0]
