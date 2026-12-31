"""Each ported gate's evaluate() answers exactly as its hook does ().

One payload goes three ways: evaluate() in this process, the gate's .py, and its
.sh wrapper, which is the path that runs today. evaluate() must give the .py's
exit code and both streams byte for byte, and the .sh's exit code and stdout (the
wrappers drop or file stderr), so the refused set is the same on every path. The
inputs come from each gate's own tests.
"""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
SCRIPTS = TESTS.parent
REPO = SCRIPTS.parent.parent
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(TESTS))

import hook_helpers  # noqa: E402
from _domain_leak_marker import MARKER_TOKEN  # noqa: E402
from _hermetic_env import hermetic_env  # noqa: E402
from _paths import agent_dir  # noqa: E402
from _runtime_bash import bash_cmd  # noqa: E402  (guard-580: never bare "bash")
from test_bare_bash_authoring_gate_telemetry import CLEAN_CMD, DENY_CMD  # noqa: E402
from test_embedded_block_predicate import BRAVO, ECHO, FOXTROT  # noqa: E402
from test_full_suite_no_change_deny import LAUNCH, WORKER, _commit, _git  # noqa: E402
from test_post_recovery_edit_gate_worker import IN_SCOPE_FILE, _stage  # noqa: E402
from test_silent_zero_gate import FOUNDING, SHAPE_FOUNDING  # noqa: E402
from test_xtrace_credential_gate import _kit, _tree  # noqa: E402

BARE = "bare-bash-authoring-gate"
BLOCK = "embedded-block-extraction-gate"
ZERO = "silent-zero-gate"
XTRACE = "xtrace-credential-gate"
MPROOF = "mutation-proof-hand-roll-gate"
GRADLE = "gradle-tests-gate"
SUITE = "full-suite-imperative-gate"
ECHOEXIT = "trailing-echo-exit-gate"
HOOKBYPASS = "git-hook-bypass-gate"
CITE = "ground-truth-citation-gate"
RULEPLACE = "rule-vs-convention-gate"
MARKPLACE = "marker-placement-gate"
RECOVERY = "post-recovery-edit-gate"
TREEYAML = "tree-yaml-validate-gate"
RESTORE = "git-restore-uncommitted-gate"
SESSIONW = "session-manifest-write-gate-hook"
STORE = "bash-store-write-guard"
PATHRES = "bash-path-resolution-hook"
INDEX = "{}/knowledge/tree/_tree.yaml"
GATES = (BARE, BLOCK, ZERO, XTRACE, MPROOF, GRADLE, SUITE, ECHOEXIT, HOOKBYPASS, CITE, RULEPLACE, MARKPLACE,
         RECOVERY, TREEYAML, RESTORE, SESSIONW, STORE, PATHRES)
# A term from the live blocklist, read at run time so this file names none itself.
TERM = next(line.strip() for line in (REPO / "core" / "config" / "domain-term-blocklist.txt")
            .read_text(encoding="utf-8").splitlines() if line.strip().isalpha())
MARK = "# " + MARKER_TOKEN + " rationale\n"
RULE = (REPO / ".claude" / "rules" / "pytest-throwaway-fixture.md").as_posix()
SKILL = (REPO / ".claude" / "skills" / "pytest-throwaway" / "SKILL.md").as_posix()
SCRIPT = (SCRIPTS / "pytest_throwaway_marker_fixture.py").as_posix()
FACT = "## Findings\n\nAcme Corporation reported revenue of $4.2 billion in 2024.\n"
NODE = "world/knowledge/tree/system/pytest-throwaway-citation-fixture.md"
NO_VERIFY = "git commit --no-verify -m wip"

PROOF = ("cp core/scripts/x.py /tmp/x.py && python3 -m pytest core/scripts/tests "
         "&& cp /tmp/x.py core/scripts/x.py")
BAD_GRADLE = "./gradlew test --tests 'MyPackage.MyTest'"
MASKED = 'make build > log 2>&1; echo "EXIT=$?"'


def _fixed(command):
    return lambda tmp: command


def _traced(script):
    return lambda tmp: f"bash -x {tmp.as_posix()}/scripts/{script}"


def _background(command):
    return lambda tmp: {"tool_name": "Bash",
                        "tool_input": {"command": command, "run_in_background": True}}


def _file_call(tool, path, text):
    field = {"Write": {"content": text}, "Edit": {"new_string": text},
             "MultiEdit": {"edits": [{"new_string": text}]}}[tool]
    return lambda tmp: {"tool_name": tool, "tool_input": dict(field, file_path=path)}


def _level_checkout(tmp):
    """A worker's suite launch in a checkout level with origin/main: the one refusal."""
    repo = tmp / "mind"
    repo.mkdir()
    _git(repo, "init", "-q")
    _commit(repo, "core/scripts/run-full-suite.sh", "#!/bin/sh\n")
    _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    return {"tool_name": "Bash", "cwd": str(repo), "tool_input": {"command": WORKER + LAUNCH}}


# (gate, expected permissionDecision or "pass", command or whole payload built from
# the fixture tree)
def _index_write(text):
    return lambda tmp: _file_call("Write", INDEX.format(tmp.as_posix()), text)(tmp)


def _dirty_checkout(command):
    """A repo with one tracked file carrying uncommitted work."""
    def build(tmp):
        repo = tmp / "dirty"
        repo.mkdir()
        _git(repo, "init", "-q")
        _commit(repo, "kept.txt", "one\n")
        (repo / "kept.txt").write_text("two\n", encoding="utf-8")
        return command.format(repo.as_posix())
    return build


CASES = [
    pytest.param(RESTORE, "allow", _dirty_checkout("cd {} && git checkout -- kept.txt"), id="restore-dirty"),
    pytest.param(RESTORE, "pass", _dirty_checkout("cd {} && git checkout -b other"), id="restore-branch"),
    pytest.param(RESTORE, "pass", _dirty_checkout(
        'cd {} && GIT_RESTORE_UNCOMMITTED_OVERRIDE="x" git restore kept.txt'), id="restore-override"),
    pytest.param(TREEYAML, "deny", _index_write("nodes:\n  a: [\n"), id="treeyaml-unparseable"),
    pytest.param(TREEYAML, "deny", _index_write("nodes: {}\nnodes: {}\n"), id="treeyaml-duplicate-key"),
    pytest.param(TREEYAML, "deny", _index_write("nodes:\n  a:\n    file: world/knowledge/tree/a.md\n"),
                 id="treeyaml-missing-body"),
    pytest.param(TREEYAML, "pass", _index_write("nodes: {}\n"), id="treeyaml-clean"),
    pytest.param(RECOVERY, "pass", _file_call("Write", (SCRIPTS / "x.py").as_posix(), "x = 1\n"),
                 id="recovery-no-session"),
    pytest.param(RULEPLACE, "deny", _file_call("Write", RULE, f"Restart the {TERM} first.\n"), id="rule-term"),
    pytest.param(RULEPLACE, "pass", _file_call("Write", RULE, "Restart the service first.\n"), id="rule-clean"),
    pytest.param(RULEPLACE, "pass", _file_call("Write", RULE, MARK + f"{TERM}\n"), id="rule-exempt"),
    pytest.param(MARKPLACE, "deny", _file_call("Write", SKILL, MARK + "text\n"), id="marker-skill"),
    pytest.param(MARKPLACE, "pass", _file_call(
        "Write", SKILL, MARK + '# MARKER_PLACEMENT_OVERRIDE="sentinel"\n'), id="marker-override"),
    pytest.param(MARKPLACE, "deny", _file_call("Write", SCRIPT, MARK + "x = 1\n"), id="marker-hides-nothing"),
    pytest.param(MARKPLACE, "allow", _file_call("Write", SCRIPT, MARK + "def (:\n" + f"# {TERM}\n"),
                 id="marker-unparseable"),
    pytest.param(MARKPLACE, "pass", _file_call("Write", SCRIPT, "x = 1\n"), id="marker-none"),
    pytest.param(CITE, "allow", _file_call("Write", NODE, FACT), id="cite-write-uncited"),
    pytest.param(CITE, "allow", _file_call("Edit", NODE, FACT), id="cite-edit-uncited"),
    pytest.param(CITE, "allow", _file_call("MultiEdit", NODE, FACT), id="cite-multiedit-uncited"),
    pytest.param(CITE, "pass", _file_call("Write", NODE, "## Notes\n\n- fixed a typo\n"), id="cite-nonfactual"),
    pytest.param(CITE, "pass", _file_call("Write", "core/notes.md", FACT), id="cite-out-of-scope"),
    pytest.param(HOOKBYPASS, "deny", _fixed(NO_VERIFY), id="hookbypass-no-verify"),
    pytest.param(HOOKBYPASS, "deny", _fixed("git -c core.hooksPath=/dev/null commit -m wip"),
                 id="hookbypass-hookspath"),
    pytest.param(HOOKBYPASS, "deny", _fixed('GIT_HOOK_BYPASS_OVERRIDE="" ' + NO_VERIFY),
                 id="hookbypass-empty-override"),
    pytest.param(HOOKBYPASS, "pass", _fixed('GIT_HOOK_BYPASS_OVERRIDE="wedged hook" ' + NO_VERIFY),
                 id="hookbypass-override"),
    pytest.param(HOOKBYPASS, "pass", _fixed("git status --short"), id="hookbypass-clean"),
    pytest.param(BARE, "deny", _fixed(DENY_CMD), id="bare-argv"),
    pytest.param(BARE, "deny", _fixed("py -3 - <<'PY'\nimport subprocess\nsubprocess.run([\"bash\", \"a\"])\nPY"),
                 id="bare-argv-heredoc"),
    pytest.param(BARE, "pass", _fixed(CLEAN_CMD), id="bare-clean"),
    pytest.param(BLOCK, "allow", _fixed(BRAVO), id="block-bravo"),
    pytest.param(BLOCK, "allow", _fixed(ECHO), id="block-echo"),
    pytest.param(BLOCK, "allow", _fixed(FOXTROT), id="block-foxtrot"),
    pytest.param(BLOCK, "pass", _fixed("sed -n '1,9p' core/scripts/hook_helpers.py"), id="block-plain-read"),
    pytest.param(ZERO, "deny", _fixed(FOUNDING), id="zero-coerced"),
    pytest.param(ZERO, "deny", _fixed(SHAPE_FOUNDING), id="zero-shape-filter"),
    pytest.param(ZERO, "pass", _fixed('SILENT_ZERO_GATE_OVERRIDE="x" ' + FOUNDING), id="zero-override"),
    pytest.param(XTRACE, "deny", _traced("wrapper.sh s3 ls"), id="xtrace-wrapper"),
    pytest.param(XTRACE, "deny", _traced("wrapper.sh  # XTRACE_CREDENTIAL_GATE_OVERRIDE"), id="xtrace-mention"),
    pytest.param(XTRACE, "deny", lambda tmp: f"cd {tmp.as_posix()}/kits/g-115-151 && bash -x tools/wait-window.sh",
                 id="xtrace-cd"),
    pytest.param(XTRACE, "deny", _fixed('bash -x "$WORLD_PATH/kits/g-115-151/tools/wait-window.sh"'),
                 id="xtrace-world-var"),
    pytest.param(XTRACE, "deny", _fixed("env | grep -i token"), id="xtrace-env-print"),
    pytest.param(XTRACE, "pass", _traced("plain.sh"), id="xtrace-plain"),
    pytest.param(XTRACE, "pass", lambda tmp: 'XTRACE_CREDENTIAL_GATE_OVERRIDE="x" ' + _traced("wrapper.sh")(tmp),
                 id="xtrace-override"),
    pytest.param(MPROOF, "allow", _fixed(PROOF), id="proof-copy-pair"),
    pytest.param(MPROOF, "allow", _fixed("git stash && pytest -q tests/test_x.py && git stash pop"),
                 id="proof-stash-pair"),
    pytest.param(MPROOF, "pass", _fixed("cp important.conf important.conf.bak"), id="proof-backup-only"),
    pytest.param(GRADLE, "deny", _fixed(BAD_GRADLE), id="gradle-uppercase-package"),
    pytest.param(GRADLE, "pass", _fixed("./gradlew test --tests 'com.foo.bar.MyTest'"), id="gradle-lowercase"),
    pytest.param(GRADLE, "pass", _fixed("GRADLE_TESTS_GATE_OVERRIDE=1 " + BAD_GRADLE), id="gradle-override"),
    pytest.param(SUITE, "deny", _level_checkout, id="suite-worker-no-change"),
    pytest.param(SUITE, "allow", _fixed("python3 -m pytest core/scripts/tests"), id="suite-advisory"),
    pytest.param(SUITE, "pass", _fixed("cat pytest.ini"), id="suite-mention"),
    pytest.param(ECHOEXIT, "allow", _background(MASKED), id="echo-masked"),
    pytest.param(ECHOEXIT, "allow", _background('x > log 2>&1 || echo "' + "a" * 200 + '"'), id="echo-long"),
    pytest.param(ECHOEXIT, "pass", _background('cmd > log 2>&1; rc=$?; echo "$rc"; exit $rc'),
                 id="echo-truthful"),
    pytest.param(ECHOEXIT, "pass", _fixed(MASKED), id="echo-foreground"),
    # Its refusal needs an agent dir under the checkout, so it runs on a throwaway
    # tree in mind_api/tests/test_session_manifest_write_gate.py.
    pytest.param(SESSIONW, "pass", _file_call("Write", (SCRIPTS / "x.py").as_posix(), "x = 1\n"),
                 id="session-out-of-scope"),
    pytest.param(SESSIONW, "pass", _file_call("Write", "agents/a/session/x.txt", "x"), id="session-relative"),
    pytest.param(STORE, "deny", _fixed("echo '{}' >> world/aspirations.jsonl"), id="store-redirect"),
    pytest.param(STORE, "deny", _fixed("python3 -c \"import json; [json.loads(l) for l in open('world/pipeline.jsonl')]\""),
                 id="store-parse"),
    pytest.param(STORE, "deny", _fixed("bash core/scripts/acme-tool.py"), id="store-shell-runs-python"),
    # The destructive refusal needs a governed tree, so it runs on a staged one in test_destructive_op_gate.py.
    pytest.param(STORE, "pass", _fixed("echo x >> /tmp/aspirations.jsonl"), id="store-temp-copy"),
    pytest.param(STORE, "pass", _fixed("ls -la core/scripts"), id="store-clean"),
    # Its root refusals need a bound agent's conf, so they run on a staged tree below.
    pytest.param(PATHRES, "deny", _fixed("echo x > /tmp/claude-0/pytest-throwaway/scratchpad/x"),
                 id="path-scratchpad"),
    pytest.param(PATHRES, "deny", _fixed("touch agents/a/session/scratch/x"), id="path-retired-scratch"),
    pytest.param(PATHRES, "pass", _fixed("ls -la core/scripts"), id="path-clean"),
]

ODD_PAYLOADS = {
    "other-tool": {"tool_name": "Read", "tool_input": {"file_path": "/x"}},
    "list": [1],
    "string": "x",
    "null": None,
    "no-input": {"tool_name": "Bash", "tool_input": None},
    "int-command": {"tool_name": "Bash", "tool_input": {"command": 5}},
    "empty-command": {"tool_name": "Bash", "tool_input": {"command": ""}},
}


def _bash(command):
    return {"tool_name": "Bash", "tool_input": {"command": command}}


def _load(gate):
    spec = importlib.util.spec_from_file_location("eq_" + gate.replace("-", "_"), SCRIPTS / f"{gate}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _env(**wanted):
    # Never os.environ whole: a failing test prints the env it was given, credentials included. The two names
    # added here keep a child out of the real stores (the storage pin, and the mark of a test run).
    return dict(hermetic_env(), STORAGE_BACKEND="local",
                PYTEST_CURRENT_TEST=os.environ["PYTEST_CURRENT_TEST"], **wanted)


@pytest.fixture
def env(tmp_path, monkeypatch):
    # The wrappers re-export PROJECT_ROOT from the checkout and take the world
    # path from MIND_WORLD first, so both are pinned for every path.
    _tree(tmp_path)
    _kit(tmp_path)
    monkeypatch.chdir(REPO)
    # _paths warns on stderr when no agent is named beside agents that have a conf, and when the named one has
    # none (a worktree): name the run's agent only where its conf is.
    name = os.environ.get("MIND_AGENT", "")
    agent = {"MIND_AGENT": name} if name and (agent_dir(name) / "local-paths.conf").is_file() else {}
    return _env(PROJECT_ROOT=str(REPO), WORLD_PATH=str(tmp_path), MIND_WORLD=str(tmp_path),
                GIT_HOOK_BYPASS_LEDGER=str(tmp_path / "bypass.jsonl"), **agent)


def _evaluate(gate, payload, env):
    try:
        result = _load(gate).evaluate(payload, env)
    except Exception:
        result = None  # could not judge: the hook approves
    return hook_helpers.PASS_RESULT if result is None else result


def _process(argv, payload, env):
    proc = subprocess.run(argv, input=json.dumps(payload), capture_output=True, text=True,
                          cwd=str(REPO), env=env, timeout=60)
    return proc.returncode, proc.stdout, proc.stderr


def _decision(result):
    return json.loads(result[1])["hookSpecificOutput"]["permissionDecision"] if result[1] else "pass"


@pytest.mark.parametrize("gate, expected, command", CASES)
def test_evaluate_answers_as_the_hook_does(gate, expected, command, tmp_path, env):
    built = command(tmp_path)
    payload = built if isinstance(built, dict) else _bash(built)
    got = _evaluate(gate, payload, env)
    assert _decision(got) == expected, got[1][:300]
    assert got == _process([sys.executable, str(SCRIPTS / f"{gate}.py")], payload, env)
    assert got[:2] == _process(bash_cmd(str(SCRIPTS / f"{gate}.sh")), payload, env)[:2]


@pytest.mark.parametrize("gate", GATES)
@pytest.mark.parametrize("name", sorted(ODD_PAYLOADS))
def test_odd_payloads_answer_alike(gate, name, env):
    payload = ODD_PAYLOADS[name]
    got = _evaluate(gate, payload, env)
    assert _decision(got) == "pass"
    assert got == _process([sys.executable, str(SCRIPTS / f"{gate}.py")], payload, env)


def test_a_gate_that_cannot_judge_returns_none_not_a_pass(monkeypatch):
    # A second caller must be able to tell "judged and allowed" from "could not judge".
    bare = _load(BARE)
    monkeypatch.setattr(bare, "_load_engine", lambda: None)
    monkeypatch.setattr(bare, "_log", lambda *a, **k: None)
    assert bare.evaluate(_bash(DENY_CMD), _env()) is None

    import _embedded_block_predicate

    def _boom(command):
        raise RuntimeError("predicate failure")

    monkeypatch.setattr(_embedded_block_predicate, "detect", _boom)
    assert _load(BLOCK).evaluate(_bash(BRAVO), _env()) is None

    import _mutation_proof_predicate

    monkeypatch.setattr(_mutation_proof_predicate, "detect", _boom)
    assert _load(MPROOF).evaluate(_bash(PROOF), _env()) is None


def test_the_store_guard_that_cannot_judge_returns_none(monkeypatch):
    guard = _load(STORE)

    def boom(cmd):
        raise RuntimeError("parse fault")

    monkeypatch.setattr(guard, "direct_store_writes", boom)
    assert guard.evaluate(_bash("echo x >> world/aspirations.jsonl"), _env()) is None


def test_the_path_gate_answers_alike_on_a_staged_tree(tmp_path):
    # The root refusals and advisories need a bound agent's conf, so the tree is
    # staged. The .sh resolves the live checkout, so it is not on this path.
    ext = tmp_path / "ext"
    for made in (tmp_path / "agents" / "a" / "temp", ext / "world", ext / "meta"):
        made.mkdir(parents=True)
    (tmp_path / "agents" / "a" / "local-paths.conf").write_text(
        f"WORLD_PATH={ext.as_posix()}/world\nMETA_PATH={ext.as_posix()}/meta\n", encoding="utf-8")
    env = _env(PROJECT_ROOT=str(tmp_path), MIND_AGENT="a")

    def both(command):
        got = _evaluate(PATHRES, _bash(command), env)
        assert got == _process([sys.executable, str(SCRIPTS / f"{PATHRES}.py")], _bash(command), env), command
        return _decision(got), got[1]

    new_top = f"mkdir {ext.as_posix()}/world/new-top"
    assert both(new_top)[0] == "deny"
    assert both("echo x > /opt/acme-not-a-configured-root/x.txt")[0] == "deny"
    for command in ("echo x > /var/tmp/acme.txt", "echo x > /tmp/claude-0/p/s/scratchpad/x"):
        decision, out = both(command)
        assert decision == "deny" and "agents/a/temp/scratch/" in out, command  # the env's agent
    assert both(f"touch {tmp_path.as_posix()}/agents/b/notes.txt")[0] == "allow"
    assert both("echo x > agents/a/temp/x.txt")[0] == "pass"
    (tmp_path / "world").mkdir()  # a stray root directory
    assert both("echo x > agents/a/temp/x.txt")[0] == "allow"
    assert both(new_top)[0] == "deny"


def test_the_path_gate_that_cannot_judge_returns_none(monkeypatch):
    gate = _load(PATHRES)

    def boom(*args):
        raise RuntimeError("predicate failure")

    monkeypatch.setattr(gate, "retired_scratch_redirect", boom)
    assert gate.evaluate(_bash("touch x"), _env()) is None


def test_the_suite_refusal_reads_the_env_it_is_given(tmp_path):
    # A payload with no cwd falls back to PROJECT_ROOT from the env handed in.
    payload = _level_checkout(tmp_path)
    repo = payload.pop("cwd")
    gate = _load(SUITE)
    assert _decision(gate.evaluate(payload, {"PROJECT_ROOT": repo})) == "deny"
    assert _decision(gate.evaluate(payload, {})) == "allow"


def test_the_recovery_refusal_is_the_same_on_all_three_paths(tmp_path):
    # The gate finds its checkout from its own file, so the refusing case needs a staged copy: a crashed reducer's.
    root, sid = _stage(tmp_path)
    payload = {"tool_name": "Edit", "session_id": sid,
               "tool_input": {"file_path": str(root / IN_SCOPE_FILE), "old_string": "x = 0", "new_string": "x = 1"}}
    clean = _env()
    driver = ("import importlib.util, json, os, sys\n"
              "sys.path.insert(0, os.path.dirname(sys.argv[1]))\n"
              "spec = importlib.util.spec_from_file_location('gate', sys.argv[1])\n"
              "gate = importlib.util.module_from_spec(spec)\n"
              "spec.loader.exec_module(gate)\n"
              "print(json.dumps(gate.evaluate(json.load(sys.stdin), os.environ)))\n")

    def run(argv):
        proc = subprocess.run(argv, input=json.dumps(payload), capture_output=True, text=True,
                              cwd=str(root), env=clean, timeout=120)
        return proc.returncode, proc.stdout, proc.stderr

    gate = root / "core" / "scripts" / f"{RECOVERY}.py"
    judged = run([sys.executable, "-c", driver, str(gate)])
    assert judged[0] == 0, judged[2][-600:]
    got = tuple(json.loads(judged[1].strip().splitlines()[-1]))
    assert _decision(got) == "deny", got
    assert got == run([sys.executable, str(gate)])
    assert got[:2] == run(bash_cmd(str(gate.with_suffix(".sh"))))[:2]


def test_the_citation_refusal_reads_the_env_it_is_given():
    gate = _load(CITE)
    payload = _file_call("Write", NODE, FACT)(None)
    assert _decision(gate.evaluate(payload, {"GROUND_TRUTH_CITATION_GATE": "refuse"})) == "deny"
    assert _decision(gate.evaluate(payload, {})) == "allow"


def test_the_wire_shape_of_both_verdicts(capsys):
    assert hook_helpers.deny_result("no") == (0, (
        '{"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny", '
        '"permissionDecisionReason": "no"}}\n'), "")
    assert hook_helpers.advisory_result("note") == (0, (
        '{"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "allow", '
        '"permissionDecisionReason": "note", "additionalContext": "note"}, "systemMessage": "note"}\n'), "note\n")
    for emit, result in ((hook_helpers.emit_deny, hook_helpers.deny_result("no")),
                         (hook_helpers.emit_advisory, hook_helpers.advisory_result("no"))):
        with pytest.raises(SystemExit) as exit_:
            emit("no")
        seen = capsys.readouterr()
        assert (exit_.value.code, seen.out, seen.err) == result
    with pytest.raises(SystemExit) as exit_:
        hook_helpers.finish(None)
    seen = capsys.readouterr()
    assert (exit_.value.code, seen.out, seen.err) == hook_helpers.PASS_RESULT


def test_post_recovery_edit_refusal_answers_as_the_hook_does(tmp_path):
    # The one refusing shape of RECOVERY: a crashed reducer (IDLE, autonomous, no
    # forked WM, no stop checkpoint). The gate derives PROJECT_ROOT from its own
    # location, so the staged copy is loaded and run, never the live one.
    from test_post_recovery_edit_gate_worker import _run, _stage

    root, sid = _stage(tmp_path, worker=False, stopping=False)
    payload = {"tool_name": "Edit", "session_id": sid,
               "tool_input": {"file_path": str(root / "core/scripts/some_framework_script.py"),
                              "old_string": "x = 0", "new_string": "x = 1"}}
    # In-process loading would resolve sibling imports (_paths) from the LIVE
    # scripts dir and judge the live checkout, so evaluate() runs in the staged one.
    code = ("import importlib.util, json, sys; "
            "s = importlib.util.spec_from_file_location('g', 'core/scripts/post-recovery-edit-gate.py'); "
            "mod = importlib.util.module_from_spec(s); s.loader.exec_module(mod); "
            "r = mod.evaluate(json.loads(sys.stdin.read()), {}); print(json.dumps([r[0], r[1]]))")
    proc = subprocess.run([sys.executable, "-c", code], input=json.dumps(payload), capture_output=True,
                          text=True, cwd=str(root), timeout=120)
    assert proc.returncode == 0, proc.stderr[-400:]
    got = json.loads(proc.stdout.strip().splitlines()[-1])
    assert _decision((got[0], got[1], "")) == "deny", got
    ran = _run(root, sid)
    assert (ran.returncode, ran.stdout) == tuple(got)
