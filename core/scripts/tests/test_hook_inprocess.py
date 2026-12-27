"""in_process: a child's answer worked out in the dispatcher's own process (hook_inprocess.py).

Three layers, each able to fail alone:
  - the engine uses an answer only where the entry's ``answers_on`` names this kind of box, starts the child whenever there is no
    answer, and on every other kind only compares the two, under both readings;
  - the registry names only answerers that exist and speak for that entry's command, and only kinds of box there are;
  - the answerer of bash-agent-inject runs beside the REAL launcher in a scratch project, over the corpus of
    test_bash_agent_inject_fast_path.py and on every system: what it answers is what the launcher answers (exit 0, the same
    stdout, nothing on stderr), and what its commit leaves on disk is what the launcher leaves.

To add an answerer: write it in hook_inprocess.ANSWERERS, name it on every registry block that runs its launcher with
``"answers_on": []``, and hold it against that launcher here. A kind of box goes on the list once its tally allows it
(core/config/conventions/hook-dispatcher.md).
"""
import contextlib
import ctypes
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
SCRIPTS = TESTS.parent
ROOT = SCRIPTS.parent.parent
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(TESTS))

import hook_dispatch as hd  # noqa: E402
import hook_inprocess as hi  # noqa: E402
import hook_registry as hr  # noqa: E402
import test_bash_agent_inject_fast_path as corpus  # noqa: E402
from _runtime_bash import BASH  # noqa: E402
from test_hook_dispatcher import DENY, Rig, payload_for  # noqa: E402

REGISTRY = json.loads((ROOT / "core" / "config" / "hook-registry.json").read_text(encoding="utf-8"))
SYSTEM = "windows" if os.name == "nt" else "posix"
KIND = {"parallel": SYSTEM, "sequential": "sequential-" + SYSTEM}  # the kind of box this test runs on, under each reading
SEMANTICS = sorted(KIND)


@pytest.fixture
def rig(tmp_path):
    made = Rig(tmp_path / "rig")
    (made.root / "core" / "logs").mkdir(parents=True)
    return made


def _registry(rig, names, on=None, index=0, **keys):
    """(registry, the hook at ``index``) of one Bash block, that hook naming the answerer "fake"."""
    reg = rig.registry([("Bash", names)])
    hook = reg["hooks"]["PreToolUse"][0]["hooks"][index]
    hook["in_process"] = "fake"
    if on is not None:
        hook["answers_on"] = on
    hook.update(keys)
    return reg, hook


def _environ(rig):
    return {"CLAUDE_PROJECT_DIR": str(rig.root), "PATH": os.environ["PATH"]}


def _payload(rig):
    return json.dumps(payload_for(cwd=str(rig.root))).encode()


def _tally(rig):
    folder = rig.root / "core" / "logs" / "hook-soak"
    return {p.name: p.stat().st_size for p in folder.iterdir()} if folder.is_dir() else {}


def _call(rig, monkeypatch, semantics, answer, name="inject", on=None, **keys):
    """((exit code, stdout, stderr), the children that started, the anomalies) of a call whose one child, the rig's ``name``, has
    the answerer ``answer``."""
    reg, hook = _registry(rig, [name], on, **keys)
    monkeypatch.setitem(hi.ANSWERERS, "fake", (hook["command"], answer, 7))
    rig.reset()
    launched = {}
    code, out, err, anomalies = hd.dispatch("pre", _payload(rig), reg, _environ(rig), semantics, launched)
    started = rig.names()
    assert launched["n"] == len(started)  # the ledger counts the children that started, not the calls that were answered
    return (code, out, err), started, anomalies


def _own(rig, name):
    """What the child itself writes to stdout for this call."""
    return hd.run_child(rig.hook(name)["command"], str(rig.root), _payload(rig), 60, dict(os.environ, **_environ(rig))).stdout


def _declines(payload, project_dir, env):
    return None


# --------------------------------------------------------------------------- an answer that is used


@pytest.mark.parametrize("semantics", SEMANTICS)
@pytest.mark.parametrize("name", ["inject", "deny", "plain", "ok"])
def test_an_answer_stands_for_the_child_and_no_process_starts(rig, monkeypatch, semantics, name):
    own = _own(rig, name)
    here = KIND[semantics]
    started_one = _call(rig, monkeypatch, semantics, _declines, name, on=[here])
    assert started_one[1:] == ([name], [])  # the control: an answerer that declines leaves the call to the child
    answered = _call(rig, monkeypatch, semantics, lambda payload, project_dir, env: (own, None, None), name, on=[here])
    assert answered == (started_one[0], [], [])
    assert _tally(rig) == {"fake.v7.%s.declined" % here: 1, "fake.v7.%s.answered" % here: 1}


@pytest.mark.parametrize("semantics", SEMANTICS)
def test_an_answerer_is_handed_what_the_child_would_have_been(rig, monkeypatch, semantics):
    reg, hook = _registry(rig, ["inject", "see"], on=[KIND[semantics]], index=1)
    seen = []

    def answer(payload, project_dir, env):
        seen.append((json.loads(payload)["tool_input"]["command"], project_dir, env.get("HOOK_DISPATCHER_STDIN_EOF")))
        return b"", None, None

    monkeypatch.setitem(hi.ANSWERERS, "fake", (hook["command"], answer, 1))
    rig.reset()
    hd.dispatch("pre", _payload(rig), reg, _environ(rig), semantics)
    # In the harness that runs its hooks in turn the second child is handed the first one's rewrite; in the other, the call as it came.
    assert seen == [("export INJECTED=1; echo hi" if semantics == "sequential" else "echo hi", str(rig.root), "1")]
    assert rig.names() == ["inject"]


@pytest.mark.parametrize("semantics", SEMANTICS)
@pytest.mark.parametrize("label,deadline,problem", [("works", 30, None), ("raises", 30, "ZeroDivisionError"), ("exits", 30, "SystemExit"),
                                                    ("overruns", 0.05, "still running after 0.05s")])
def test_the_commit_runs_once_and_its_failure_never_starts_the_child(rig, monkeypatch, semantics, label, deadline, problem):
    ran, began, release = [], threading.Event(), threading.Event()

    def commit():
        ran.append(label)
        began.set()
        if label == "raises":
            1 / 0
        if label == "exits":
            sys.exit(3)
        if label == "overruns":
            release.wait(30)

    def answer(payload, project_dir, env):
        monkeypatch.setattr(hi, "DEADLINE_S", deadline)  # from here on: the answerer itself has had its time
        return json.dumps(DENY).encode(), commit, None

    monkeypatch.setattr(hi, "DEADLINE_S", 30)
    folded, started, anomalies = _call(rig, monkeypatch, semantics, answer, on=[KIND[semantics]])
    assert began.wait(30)  # on a busy box the one that overruns may be given up before it has begun
    release.set()
    assert ran == [label] and started == []
    assert json.loads(folded[1])["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert [(a["kind"], a["detail"]) for a in anomalies] == ([("in-process-commit", problem)] if problem else [])
    verdicts = ["answered", "commit-failed"] if problem else ["answered"]
    assert _tally(rig) == {"fake.v7.%s.%s" % (KIND[semantics], verdict): 1 for verdict in verdicts}


# --------------------------------------------------------------------------- no answer: the child is started


@pytest.mark.parametrize("semantics", SEMANTICS)
@pytest.mark.parametrize("label,deadline,problem", [("raises", 30, "ZeroDivisionError"), ("exits", 30, "SystemExit"),
                                                    ("overruns", 0.05, "still running after 0.05s")])
def test_an_answerer_that_fails_or_overruns_starts_the_child_and_is_logged(rig, monkeypatch, semantics, label, deadline, problem):
    own = _call(rig, monkeypatch, semantics, _declines)
    release = threading.Event()

    def answer(payload, project_dir, env):
        if label == "raises":
            1 / 0
        if label == "exits":
            sys.exit(3)
        release.wait(30)

    monkeypatch.setattr(hi, "DEADLINE_S", deadline)
    folded, started, anomalies = _call(rig, monkeypatch, semantics, answer, on=[KIND[semantics]])
    release.set()
    assert (folded, started) == (own[0], ["inject"])
    assert [(a["kind"], a["detail"]) for a in anomalies] == [("in-process-failed", problem)]
    assert _tally(rig)["fake.v7.%s.failed" % KIND[semantics]] == 1


@pytest.mark.parametrize("semantics", SEMANTICS)
@pytest.mark.parametrize("label,detail", [
    ("bound to another command", "nothing answers for this name and command"), ("a name nothing has", "nothing answers for this name and command"),
    ("not a name", "nothing answers for this name and command"), ("no module", "ModuleNotFoundError")])
def test_an_entry_that_cannot_be_answered_starts_the_child_and_is_logged(rig, monkeypatch, semantics, label, detail):
    keys = {"a name nothing has": {"in_process": "nobody"}, "not a name": {"in_process": ["fake"]}}.get(label, {})
    reg, hook = _registry(rig, ["ok"], on=[KIND[semantics]], **keys)
    command = hook["command"] + (" stamp" if label == "bound to another command" else "")
    monkeypatch.setitem(hi.ANSWERERS, "fake", (command, lambda *_: (b"", None, None), 1))
    if label == "no module":
        monkeypatch.setitem(sys.modules, "hook_inprocess", None)  # makes the engine's import raise
    rig.reset()
    _, _, _, anomalies = hd.dispatch("pre", _payload(rig), reg, _environ(rig), semantics)
    assert rig.names() == ["ok"]
    assert [(a["command"], a["kind"], a["detail"]) for a in anomalies] == [(hook["command"], "in-process-failed", detail)]
    assert _tally(rig) == ({} if label == "no module" else {"unknown.v0.%s.failed" % KIND[semantics]: 1})


@pytest.mark.parametrize("said", [b"abc", (b"", None), ("", None, None), (b"", 1, None), (b"", None, 1), [b"", None, None]], ids=repr)
def test_what_is_no_answer_starts_the_child_and_is_logged(rig, monkeypatch, said):
    own = _call(rig, monkeypatch, "parallel", _declines)
    folded, started, anomalies = _call(rig, monkeypatch, "parallel", lambda *_: said, on=[KIND["parallel"]])
    assert (folded, started) == (own[0], ["inject"])
    assert [(a["kind"], a["detail"]) for a in anomalies] == [("in-process-failed", "no answer: " + type(said).__name__)]
    assert _tally(rig)["fake.v7.%s.failed" % KIND["parallel"]] == 1


# --------------------------------------------------------------------------- a kind of box the entry does not name: compared only


@pytest.mark.parametrize("semantics", SEMANTICS)
@pytest.mark.parametrize("listed", ["no list", "an empty list", "the other kinds"])
def test_where_the_entry_does_not_name_this_kind_of_box_the_child_answers_and_the_two_are_compared(rig, monkeypatch, semantics, listed):
    here = KIND[semantics]
    on = {"no list": None, "an empty list": [], "the other kinds": [k for k in hi.BOX_KINDS if k != here]}[listed]
    own = _call(rig, monkeypatch, semantics, _declines)
    rewrite = _own(rig, "inject")
    other = rewrite.replace(b"INJECTED=1", b"INJECTED=2; a-word-of-the-answer")
    asked_before, committed = [], []

    def saying(stdout):
        def answer(payload, project_dir, env):
            asked_before.append(rig.names())
            return stdout, lambda: committed.append(1), None
        return answer

    same = _call(rig, monkeypatch, semantics, saying(b"\n " + rewrite.strip() + b"\r\n"), on=on)  # both readings strip a child's stdout
    assert same == (own[0], ["inject"], [])
    differs = _call(rig, monkeypatch, semantics, saying(other), on=on)
    assert differs[:2] == (own[0], ["inject"])
    (row,) = differs[2]
    assert row["kind"] == "in-process-mismatch" and row["command"] == rig.hook("inject")["command"]
    # The whole row: lengths and the place they part, and not a word or a digest of either text, because a command can hold a secret.
    assert row["detail"] == "child: exit 0, %d B, stderr 0 B; here: %d B; they part at byte %d; files unlike: none" % (
        len(rewrite.strip()), len(other.strip()), rewrite.strip().index(b"1; echo"))
    assert asked_before == [[], []]  # asked before its child starts: the child leaves files the answer is read from
    assert committed == []
    assert _tally(rig) == {"fake.v7.%s.declined" % here: 1, "fake.v7.%s.match" % here: 1, "fake.v7.%s.mismatch" % here: 1}


@pytest.mark.parametrize("name,verdict", [("inject", "match"), ("ok", "match"), ("adv", "mismatch"), ("exit2empty", "mismatch"),
                                          ("crash", "unpaired"), ("slow", "unpaired"), ("/no/such/program", "unpaired")])
def test_the_same_stdout_is_a_match_only_beside_exit_0_and_an_empty_stderr(rig, monkeypatch, name, verdict):
    """adv also writes to stderr, exit2empty blocks the call, crash exits 1, slow outlives its timeout, the last cannot be started."""
    own = b"" if name in ("slow", "/no/such/program") else _own(rig, name)
    reg, hook = _registry(rig, [(name, 0.5 if name == "slow" else 60)], on=[])
    monkeypatch.setitem(hi.ANSWERERS, "fake", (hook["command"], lambda *_: (own, None, None), 1))
    _, _, _, anomalies = hd.dispatch("pre", _payload(rig), reg, _environ(rig), "parallel")
    assert _tally(rig) == {"fake.v1.%s.%s" % (KIND["parallel"], verdict): 1}
    assert ("in-process-mismatch" in [a["kind"] for a in anomalies]) == (verdict == "mismatch")


@pytest.mark.parametrize("unlike,verdict,named", [(lambda child: "", "match", None), (lambda child: "memo tick", "mismatch", "memo tick"),
                                                  (lambda child: 1 / 0, "mismatch", "ZeroDivisionError"), (lambda child: None, "unpaired", None)],
                         ids=["alike", "unlike", "raises", "moved by the calls beside it"])
def test_the_same_stdout_is_a_match_only_where_the_child_left_the_same_on_disk(rig, monkeypatch, unlike, verdict, named):
    own, asked = _own(rig, "inject"), []

    def answer(payload, project_dir, env):
        return own, None, lambda child: asked.append((rig.names(), child.code, child.stdout.strip())) or unlike(child)

    _, started, anomalies = _call(rig, monkeypatch, "parallel", answer)
    assert started == ["inject"] and asked == [(["inject"], 0, own.strip())]  # asked once the child has ended, with what it said
    assert _tally(rig) == {"fake.v7.%s.%s" % (KIND["parallel"], verdict): 1}
    assert [(a["kind"], a["detail"].rsplit("; ", 1)[1]) for a in anomalies] == ([("in-process-mismatch", "files unlike: " + named)] if named else [])
    assert _call(rig, monkeypatch, "parallel", answer, on=[KIND["parallel"]])[1:] == ([], []) and len(asked) == 1  # an answer that is used left them itself


def test_a_pair_the_answerer_says_was_moved_is_unpaired_whatever_the_child_said(rig, monkeypatch):
    _, started, anomalies = _call(rig, monkeypatch, "parallel", lambda payload, project_dir, env: (b"another answer", None, lambda child: None))
    assert (started, anomalies, _tally(rig)) == (["inject"], [], {"fake.v7.%s.unpaired" % KIND["parallel"]: 1})


def _troubles(rig, monkeypatch):
    """How many rows each of these calls puts in the log: a mismatch, an answerer that raises, a commit that raises, a name nothing has."""
    def broken(*_):
        1 / 0

    return [len(_call(rig, monkeypatch, "parallel", answer, on=on, **keys)[2]) for answer, on, keys in (
        (lambda *_: (b"x", None, None), None, {}), (broken, None, {}), (lambda *_: (b"", broken, None), [KIND["parallel"]], {}),
        (_declines, None, {"in_process": "nobody"}))]


def test_the_tallies_go_on_after_the_log_has_described_enough_calls(rig, monkeypatch):
    monkeypatch.setattr(hi, "ROWS", 2)
    assert [_troubles(rig, monkeypatch) for _ in range(3)] == [[1, 1, 1, 1], [1, 1, 1, 1], [0, 0, 0, 0]]
    names = ["fake.v7.%s." + verdict for verdict in ("mismatch", "failed", "commit-failed", "answered")] + ["unknown.v0.%s.failed"]
    assert _tally(rig) == {name % KIND["parallel"]: 3 for name in names}


@pytest.mark.parametrize("why", ["no log folder", "a file where the tallies go", "a call made by a test run"])
def test_a_tally_that_is_not_kept_changes_no_answer_and_describes_no_call(rig, monkeypatch, why):
    if why == "no log folder":
        (rig.root / "core" / "logs").rmdir()
    elif why == "a call made by a test run":  # a suite that starts the live dispatcher must not count as evidence about real calls
        plain = _environ
        monkeypatch.setitem(globals(), "_environ", lambda rig: dict(plain(rig), PYTEST_CURRENT_TEST="test_x.py::test_y (call)"))
    else:
        (rig.root / "core" / "logs" / "hook-soak").write_bytes(b"")
    own = _own(rig, "inject")
    assert _call(rig, monkeypatch, "parallel", lambda *_: (own, None, None), on=[KIND["parallel"]])[1:] == ([], [])
    assert _troubles(rig, monkeypatch) == [0, 0, 0, 0]  # nothing would end the rows
    assert _tally(rig) == {}


# --------------------------------------------------------------------------- the registry


def _declared():
    return [(event, block.get("matcher"), hook) for event, blocks in REGISTRY["hooks"].items()
            for block in blocks for hook in block["hooks"] if "in_process" in hook or "answers_on" in hook]


def test_select_children_carries_both_keys(rig):
    reg, _ = _registry(rig, ["ok", "see"], on=["posix"], index=1)
    assert [(row.get("in_process"), row.get("answers_on")) for row in hr.select_children(reg, "PreToolUse", "Bash")] == [(None, None), ("fake", ["posix"])]


def test_the_registry_names_answerers_that_speak_for_the_command_beside_them_and_kinds_of_box_there_are():
    declared = _declared()
    assert declared, "the registry names no answerer, so this file would pin nothing"
    for event, matcher, hook in declared:
        assert hook["command"] == hi.ANSWERERS[hook["in_process"]][0], (event, matcher)
        assert isinstance(hook["answers_on"], list) and set(hook["answers_on"]) <= set(hi.BOX_KINDS), (event, matcher)


def test_every_block_that_runs_an_answered_launcher_says_the_same_of_it():
    """A block left without the keys still pays the start on every call, and nothing else would say so."""
    assert {hook["in_process"] for _, _, hook in _declared()} == set(hi.ANSWERERS)
    for name, (command, _, version) in hi.ANSWERERS.items():
        hooks = [hook for blocks in REGISTRY["hooks"].values() for block in blocks for hook in block["hooks"] if hook["command"] == command]
        assert {hook.get("in_process") for hook in hooks} == {name} and len({tuple(hook["answers_on"]) for hook in hooks}) == 1
        assert (SCRIPTS / command.rsplit("/", 1)[1]).is_file() and isinstance(version, int)


def test_the_pulse_launcher_is_answered_on_posix_and_windows_and_compared_where_hooks_run_in_turn():
    """A kind of box goes on the list once its tally of the calls allows it (core/config/conventions/hook-dispatcher.md): posix did on
    2026-12-19 (g-378-19207), windows on 2026-12-24 (g-378-18700)."""
    command = hi.ANSWERERS["retrieval-pulse"][0]
    hooks = [hook for blocks in REGISTRY["hooks"].values() for block in blocks for hook in block["hooks"] if hook["command"] == command]
    assert [(hook.get("in_process"), hook.get("answers_on")) for hook in hooks] == [("retrieval-pulse", ["posix", "windows"])]
    assert command.endswith("/retrieval-pulse-hook.sh")

# --------------------------------------------------------------------------- bash-agent-inject beside its real launcher

NAME = "bash-agent-inject"
COMMAND = hi.ANSWERERS[NAME][0]
UNCHANGED = COMMAND + " --full"  # the authority: on Linux the launcher may otherwise answer from the module this answerer also asks
SCENARIOS = [s for s in corpus.SCENARIOS if not s.args]
OVER_THE_WINDOWS_ARGV = ("a command of 200 KB",)
OWN_LOGS = ("core/logs/hook-soak/", "core/logs/hook-launches/", "core/logs/hook-dispatcher-python")
MEMO = "core/logs/bash-inject-resolved/" + corpus.SID_A
SID8 = corpus.SID_A[:8]  # as the memo's word names the session
STAMP = "core/logs/heartbeat-hook/" + corpus.SID_A
INTERVAL = corpus.fast.SHARED_HEARTBEAT_INTERVAL_S


@pytest.fixture(scope="module")
def stage(tmp_path_factory):
    made = corpus.Stage(tmp_path_factory.mktemp("in-process"), "s")
    if os.name == "nt":  # _paths.sh makes this folder where python3 does not start, so a Windows checkout in use has it; here one starts
        folder = made.root / "core" / "scripts" / ".python-shim"
        folder.mkdir(exist_ok=True)
        for name in ("python3", "python"):
            made._exe(folder / name, '#!/usr/bin/env bash\nexec "%s" "$@"\n' % Path(sys.executable).as_posix())
    return made


@contextlib.contextmanager
def _zone(monkeypatch, name):
    """This process in the time zone the launcher is started in, as a dispatcher and its child are in one."""
    if os.name == "nt" and name != "UTC":
        pytest.skip("a Windows process does not know a zone by this name")
    tzset = ctypes.CDLL("ucrtbase")._tzset if os.name == "nt" else time.tzset
    try:
        with monkeypatch.context() as patched:
            patched.setenv("TZ", name)
            tzset()
            yield
    finally:
        tzset()


def _observe(st, s, act):
    """(what ``act(payload, project dir, environment)`` returns for this scenario's call, the files the call leaves)."""
    st.build()
    project = st.root
    try:
        if s.prepare:
            s.prepare(st)
        if s.link:
            project = st.base / "link"
            if not project.is_symlink():
                project.symlink_to(st.root, target_is_directory=True)
    except OSError as exc:
        if getattr(exc, "winerror", None) == 1314:
            pytest.skip("this Windows account may not make a symbolic link")
        raise
    command = s.command(st) if callable(s.command) else s.command
    payload = (s.doc or corpus.default_doc)(st, s, command)
    st.old_news()
    before = st.snapshot()
    env = dict(st.env(), CLAUDE_PROJECT_DIR=str(project), HOOK_DISPATCHER_STDIN_EOF="1")
    answer = act(payload, str(project), dict(env, **s.env))
    files = st.diff(before, st.snapshot())
    return answer, {rel: fx for rel, fx in files.items() if not rel.startswith(OWN_LOGS)}


def _here(payload, project, env):
    """The answer as the dispatcher takes it, its effects left on disk; None when the call is the child's."""
    notes = []
    ask = hi.Ask({"command": COMMAND, "in_process": NAME, "answers_on": list(hi.BOX_KINDS)}, payload, project, env, "parallel", notes)
    if not ask.answers:
        return None
    stdout = ask.take(notes)
    assert notes == []
    return stdout


def _launcher(payload, project, env):
    return hd.run_child(UNCHANGED, project, payload, 120, env)


def _compared(payload, project, env):
    """The launcher started beside the answer, as on a box that only compares the two: its result, and what the answerer says of the
    files it left."""
    unlike = hi.ANSWERERS[NAME][1](payload, project, env)[2]
    return _launcher(payload, project, env), unlike()


def _agrees(st, monkeypatch, s, stdout, files):
    with _zone(monkeypatch, s.env.get("TZ", "UTC")):
        (res, unlike), left = _observe(st, s, _compared)
    assert (res.code, res.stdout.strip(), res.stderr.strip()) == (0, stdout.strip(), b"")
    assert files == left and unlike == ""


@pytest.mark.parametrize("s", SCENARIOS, ids=[s.name for s in SCENARIOS])
def test_the_injectors_answer_and_files_are_its_launchers(stage, monkeypatch, s):
    monkeypatch.setattr(hi, "DEADLINE_S", 60)
    with _zone(monkeypatch, s.env.get("TZ", "UTC")):
        stdout, files = _observe(stage, s, _here)
    if not s.served or (os.name == "nt" and s.name in OVER_THE_WINDOWS_ARGV):
        assert stdout is None and files == {}  # the launcher decides it, from a project nothing has touched
        return
    assert stdout is not None
    text = stdout.decode("ascii")
    problems = s.expect(stage, corpus.Run(0, text, "", [], text), files) if s.expect else []
    assert problems == []
    _agrees(stage, monkeypatch, s, stdout, files)


def _no_carrier(st):
    st.fork_wm()


def _only_window(st):
    (path,) = (st.sdir() / corpus.bif.DIRNAME).iterdir()
    return path


def _moved(**by):
    """Move these times of the call's window by so many seconds."""
    def change(st):
        path = _only_window(st)
        times = json.loads(path.read_text(encoding="utf-8"))
        corpus.put_text(path, json.dumps({key: value + by.get(key, 0) for key, value in times.items()}))
    return change


def _stamped(seconds):
    """Make the stamp of the last tick so many seconds younger."""
    def change(st):
        at = (st.root / STAMP).stat().st_mtime + seconds
        os.utime(st.root / STAMP, (at, at))
    return change


def _memo_of(text, seconds):
    """A memo of this text, last written so many seconds ago."""
    def change(st):
        corpus.put_text(st.root / MEMO, text)
        at = time.time() - seconds
        os.utime(st.root / MEMO, (at, at))
    return change


@pytest.mark.parametrize("label,prepare,change,named", [
    ("nothing is unlike", corpus._worker, lambda st: None, ""),
    ("no memo", corpus._worker, lambda st: (st.root / MEMO).unlink(), r"memo\(missing,-,%s\)" % SID8),
    ("an empty memo", corpus._worker, lambda st: corpus.put_text(st.root / MEMO, ""), r"memo\(empty,\d+\.\d\ds,%s\)" % SID8),
    ("the memo of another agent", corpus._worker, _memo_of("bravo", 1000), r"memo\(other:5B,1\d\d\d\.\d\ds,%s\)" % SID8),
    ("a memo that cannot be opened", corpus._worker, lambda st: ((st.root / MEMO).unlink(), (st.root / MEMO).mkdir()), r"memo\(unreadable:\w+:\d+,\d+\.\d\ds,%s\)" % SID8),
    ("no window", corpus._worker, lambda st: _only_window(st).unlink(), "window"),
    ("the window of an earlier call", corpus._worker, _moved(start=-60, expires=-60), "window"),
    ("a window of another length", corpus._worker, _moved(expires=60), "window"),
    ("a tick before it was due", corpus._worker, _stamped(30), "tick"),
    ("a tick that came due meanwhile", corpus._worker, _stamped(INTERVAL), ""),
    ("a tick of a session that never ticks", _no_carrier, lambda st: st.put(st.root / STAMP), "tick"),
    ("the old stamp of a session that never ticks", lambda st: (st.fork_wm(), st.stamp(corpus.SID_A, 60)), lambda st: None, ""),
    ("neither file", corpus._worker, lambda st: ((st.root / MEMO).unlink(), _only_window(st).unlink()), r"memo\(missing,-,%s\) window" % SID8),
])
def test_a_file_the_launcher_would_have_left_otherwise_is_named(stage, monkeypatch, label, prepare, change, named):
    """What makes the empty word of the test above worth something: one change each to the files the answerer itself leaves. Each word
    is a pattern: the memo's also says what the memo held, how long before the read it was written and whose it is."""
    monkeypatch.setattr(hi, "DEADLINE_S", 60)

    def act(payload, project, env):
        _, commit, unlike = hi.ANSWERERS[NAME][1](payload, project, env)
        commit()
        change(stage)
        return unlike()

    with _zone(monkeypatch, "UTC"):
        said = _observe(stage, corpus.Scn(label, prepare=prepare), act)[0]
    assert re.fullmatch(named, said), said


def _ask_compare(st, monkeypatch, prepare, before_child=None, after_child=None, wrong=False):
    """One asked call through the real compare: the answerer works its answer out and commits it, ``before_child`` and ``after_child``
    run where the sibling calls of the session would land (around the unchanged hook's run), and Ask.compare counts the pair.
    Returns (the verdicts of the tally, the anomaly rows). ``wrong`` plants a child that answers differently with nothing moved:
    the wrong answer a mismatch must keep."""
    s = corpus.Scn("race", prepare=prepare)
    st.build()
    if prepare:
        prepare(st)
    project = str(st.root)
    env = dict(st.env(), CLAUDE_PROJECT_DIR=project)
    payload = corpus.default_doc(st, s, "echo hi")
    monkeypatch.setattr(hi, "DEADLINE_S", 60)
    with _zone(monkeypatch, "UTC"):
        notes = []
        ask = hi.Ask({"command": COMMAND, "in_process": NAME, "answers_on": list(hi.BOX_KINDS)}, payload, project, env, "parallel", notes)
        assert ask.answers, notes
        stdout = ask.take(notes)
        assert stdout is not None and notes == []
        if before_child:
            before_child(st)
        res = hd.run_child(UNCHANGED, project, payload, 120, env)
        if after_child:
            after_child(st)
        if wrong:
            res.stdout = stdout[:-1] + (b"X" if res.stdout[-1:] != b"X" else b"Y")
        ask.compare(res, notes)
    folder = st.root / "core" / "logs" / "hook-soak"
    tally = {p.name: p.stat().st_size for p in folder.iterdir()} if folder.is_dir() else {}
    return tally, notes


def _only_verdict(tally):
    """The one compared verdict of a tally, or None when the call was not compared. The compared verdicts (match / mismatch /
    unpaired) sit beside ``answered`` and ``declined``, which every asked-and-compared call leaves, so those are not verdicts."""
    kinds = [name.rsplit(".", 1)[1] for name in tally
             if name.startswith(NAME + ".v") and name.rsplit(".", 1)[1] in ("match", "mismatch", "unpaired")]
    assert len(kinds) <= 1, tally
    return kinds[0] if kinds else None


def _sibling_rewrites_window(st):
    """A second call of the same command text opened its window after the child's own open did, and the compare reads the sibling's
    (g-378-19320 class 1 — the fleet rows' "only the in-flight WINDOW file unlike", answers the same length, parting nowhere)."""
    windows = list((st.sdir() / corpus.fast.INFLIGHT_DIRNAME).iterdir())
    assert len(windows) == 1, windows
    w = json.loads(windows[0].read_text())
    w["start"] += 1.0  # the sibling started a second later; same command, same timeout, so the same duration
    tmp = windows[0].with_suffix(".tmp")
    tmp.write_text(json.dumps(w))
    os.replace(tmp, windows[0])  # whole in one rename, as _open_window now does: never the half-emptied file O_TRUNC left


def test_a_window_a_sibling_call_rewrote_reads_match_not_mismatch(stage, monkeypatch):
    """ class 1 of the five mismatch rows: two calls of one second share the window key, so the window file the compare
    reads is the sibling's. The answers are the same length and part nowhere; against the compare as it stood the half-emptied
    window the sibling left read as a mismatch. _open_window now writes whole in one rename, so the window a compare reads is
    complete and the pair reads match — the race is gone at the source, not papered over in the verdict."""
    tally, _ = _ask_compare(stage, monkeypatch, corpus._worker, after_child=_sibling_rewrites_window)
    assert _only_verdict(tally) == "match", tally


def test_a_checkpoint_removed_between_the_reads_reads_unpaired_not_mismatch(stage, monkeypatch):
    """ class 2 of the five mismatch rows: the iteration close removed the goal checkpoint between the answerer's read
    (which built the goal clause) and the child's (which found none), so the two answers part at the clause. The pair is moved by
    calls beside this one and rb-103072 counts it unpaired. Against the compare as it stands this reads mismatch."""
    def before_child(st):
        (st.sdir() / "iteration-checkpoint.json").unlink()
    tally, _ = _ask_compare(stage, monkeypatch, corpus._worker_ckpt(60), before_child=before_child)
    assert _only_verdict(tally) == "unpaired", tally


def test_a_wrong_answer_with_nothing_moved_still_reads_mismatch(stage, monkeypatch):
    """The control rb-103072 keeps: with no sibling call in flight the pair proves everything, and a different answer is a mismatch
    that can be shown. The fix must not swallow it into unpaired."""
    tally, notes = _ask_compare(stage, monkeypatch, corpus._worker, wrong=True)
    assert _only_verdict(tally) == "mismatch", tally
    assert notes and notes[0]["kind"] == "in-process-mismatch"


def test_an_identical_answer_with_nothing_moved_still_reads_match(stage, monkeypatch):
    """The other control: the quiet pair still matches, so the unpaired verdict is not a blanket."""
    tally, _ = _ask_compare(stage, monkeypatch, corpus._worker)
    assert _only_verdict(tally) == "match", tally


@pytest.mark.skipif(os.name != "nt", reason="only a Windows checkout has the folder")
@pytest.mark.parametrize("gone", [("python",), ("python3",), ("python", "python3")], ids="+".join)
def test_a_checkout_without_the_programs_the_prefix_puts_on_the_path_is_left_to_the_launcher(stage, monkeypatch, gone):
    """Sourcing _paths.sh makes them, and an answer that stood for the launcher would not."""
    monkeypatch.setattr(hi, "DEADLINE_S", 60)
    folder = stage.root / "core" / "scripts" / ".python-shim"
    for name in gone:
        (folder / name).rename(folder / (name + ".away"))
    try:
        with _zone(monkeypatch, "UTC"):
            assert _observe(stage, corpus.BASIC, _here) == (None, {})
        if gone == ("python",):  # the one of the three this test can show: with a python3 on its PATH the launcher makes no new python3
            _observe(stage, corpus.BASIC, _launcher)
            assert (folder / "python").is_file()
    finally:
        for name in gone:
            (folder / (name + ".away")).replace(folder / name)
    with _zone(monkeypatch, "UTC"):
        assert _observe(stage, corpus.BASIC, _here)[0] is not None


@pytest.mark.skipif(os.name == "nt", reason="a python of MSYS calls its system posix")
@pytest.mark.parametrize("platform", ["msys", "cygwin"])
def test_a_python_of_msys_leaves_every_call_to_the_launcher(stage, monkeypatch, platform):
    monkeypatch.setattr(hi, "DEADLINE_S", 60)

    def act(payload, project, env):
        with monkeypatch.context() as patched:
            patched.setattr(sys, "platform", platform)
            return _here(payload, project, env)

    with _zone(monkeypatch, "UTC"):
        assert _observe(stage, corpus.BASIC, act) == (None, {})
        assert _observe(stage, corpus.BASIC, _here)[0] is not None


def test_a_project_without_the_unchanged_hook_is_left_to_the_launcher(stage, monkeypatch):
    """There the launcher exits 0 in silence: an answer would put a prefix on a command that gets none."""
    monkeypatch.setattr(hi, "DEADLINE_S", 60)
    script = stage.root / "core" / "scripts" / corpus.OLD
    script.rename(script.with_suffix(".away"))
    try:
        assert _observe(stage, corpus.BASIC, _here) == (None, {})
        assert _observe(stage, corpus.BASIC, _launcher)[0].stdout == b""
    finally:
        script.with_suffix(".away").rename(script)


@pytest.mark.skipif(os.name != "nt", reason="the argv limit is a Windows host's")
@pytest.mark.parametrize("over", [-1, 0, 1])
def test_a_command_is_left_to_the_launcher_from_the_byte_at_which_the_launcher_refuses_it(stage, monkeypatch, over):
    monkeypatch.setattr(hi, "DEADLINE_S", 60)
    room = corpus.fast.ARGV_MAX_COMMAND - len((corpus.expected_prefix(stage) + " ").encode()) + over
    command = "echo é" + "x" * (room - len("echo é".encode()))  # two bytes in one letter: the limit counts bytes
    s = corpus.Scn("argv", command=command)
    stdout, files = _observe(stage, s, _here)
    assert (stdout is None) == (over > 0)
    if stdout is not None:
        _agrees(stage, monkeypatch, s, stdout, files)
    else:
        assert b"Bash argv gate" in _observe(stage, s, _launcher)[0].stdout
        assert _observe(stage, corpus.Scn("argv off", env={"MIND_ARGV_CAP": "0"}), _here)[0] is None  # a limit of its own is the launcher's


def test_a_real_dispatcher_process_answers_for_the_injector_and_starts_no_child(stage, monkeypatch):
    """The slot as the harness starts it, over a registry that holds the injector alone: first compared with its child, then answered.
    The dispatcher is a copy in the scratch project, because it notes its interpreter beside its own folder."""
    registry = stage.root / "core" / "config" / "hook-registry.json"
    logs, scripts = stage.root / "core" / "logs", stage.root / "core" / "scripts"
    for name in ("hook-dispatcher.sh", "_python_launcher.sh", "hook-dispatch-entry.py", "hook_dispatch.py", "hook_registry.py", "path_scope.py", "hook_inprocess.py"):
        shutil.copy(SCRIPTS / name, scripts / name)

    def slot(payload, project, env):
        done = subprocess.run([BASH, (scripts / "hook-dispatcher.sh").as_posix(), "pre"], input=payload, env=dict(env, CLAUDECODE="1"),
                              capture_output=True, timeout=120)
        return done.returncode, done.stdout, done.stderr, sorted(p.name for top in ("hook-soak", "hook-launches") for p in (logs / top).rglob("*") if p.is_file())

    seen = {}
    for label, on in (("compared", []), ("answered", list(hi.BOX_KINDS))):
        hook = {"type": "command", "command": COMMAND, "timeout": 60, "in_process": NAME, "answers_on": on}
        registry.parent.mkdir(exist_ok=True)
        corpus.put_text(registry, json.dumps({"schema": 1, "hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [hook]}]}}))
        seen[label] = _observe(stage, corpus.BASIC, slot)
    (code, out, err, names), files = seen["compared"]
    version = "%s.v%d.%s" % (NAME, hi.ANSWERERS[NAME][2], KIND["parallel"])
    assert (code, err, names) == (0, b"", [version + ".match", "pre.1.Bash"])
    assert json.loads(out)["hookSpecificOutput"]["updatedInput"]["command"] == corpus.expected_prefix(stage, body=True, goal="g-12-34") + " echo hi"
    assert seen["answered"] == ((code, out, err, [version + ".answered", "pre.0.Bash"]), files)
