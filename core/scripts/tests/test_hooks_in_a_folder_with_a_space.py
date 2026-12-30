"""Every hook runs from a project folder with a space in its path, such as "My Projects".

Until 2026-12-26 no hook line had quotes around the project folder. A shell cut the path at the first space, so in such
a folder no start hook and no guard ran, and nothing said so. These tests put a recorder where each hook script stands,
in a folder with a space, and start every registered command the way its runner starts it: a settings.json line through
a shell, a registry line through hook_registry.command_argv. One more sends a call through the real dispatcher to a real
guard. A new hook line without quotes fails here, and says which.
"""
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

TESTS = Path(__file__).resolve().parent
SCRIPTS = TESTS.parent
ROOT = SCRIPTS.parents[1]
sys.path[:0] = [str(SCRIPTS), str(TESTS)]

import hook_registry as hr  # noqa: E402
from _bash_helpers import BASH  # noqa: E402

ENV = {k: v for k, v in os.environ.items() if not k.startswith(("MIND_", "CLAUDE", "ZAKCODE", "HOOK_", "GIT_"))}


def load(rel):
    return json.loads((ROOT / rel).read_text(encoding="utf-8"))


def commands(doc):
    return [h["command"] for blocks in doc["hooks"].values() for b in blocks for h in b["hooks"]]


SHELL = {
    ".claude/settings.json": commands(load(".claude/settings.json")),
    ".zakcode/settings.json": commands(load(".zakcode/settings.json")),
    "core/config/settings-hooks-required.json": [i["command"] for items in load("core/config/settings-hooks-required.json")["events"].values() for i in items],
}
REGISTRY = commands(load("core/config/hook-registry.json"))


@pytest.fixture(scope="module")
def home(tmp_path_factory):
    """A project folder with a space, where each hook script only says what it was started as."""
    root = tmp_path_factory.mktemp("spaces") / "My Projects" / "mind"
    for command in {*sum(SHELL.values(), []), *REGISTRY}:
        script = root / re.search(r"core/scripts/[\w.-]+", command).group(0)
        script.parent.mkdir(parents=True, exist_ok=True)
        script.write_text("printf '%s\\n' \"$0\" \"$@\"\n", encoding="utf-8")
    return root


def ran(argv, home):
    r = subprocess.run(argv, cwd=str(home), env=dict(ENV, CLAUDE_PROJECT_DIR=home.as_posix()), capture_output=True, text=True, timeout=60)
    return r.returncode, r.stdout.splitlines(), r.stderr


def expected(command, home):
    """The script's full path, then its arguments."""
    script, *args = re.search(r"core/scripts/.*", command).group(0).split()
    return [(home / script).as_posix(), *args]


@pytest.mark.parametrize("source", SHELL)
def test_every_hook_line_runs_through_a_shell(home, source):
    assert SHELL[source]
    failed = {}
    for command in dict.fromkeys(SHELL[source]):
        rc, out, err = ran([BASH, "-c", command], home)
        if rc or out != expected(command, home):
            failed[command] = err or out
    assert not failed, "write the project folder as \"$CLAUDE_PROJECT_DIR\", with the quotes: %s" % failed


def test_a_line_without_quotes_does_not_run_there(home):
    """The control: this is what the test above has to see."""
    rc, out, err = ran([BASH, "-c", SHELL[".claude/settings.json"][0].replace('"', "")], home)
    assert rc == 127 and not out and "No such file" in err


def test_every_registry_hook_runs_from_the_dispatcher(home):
    assert REGISTRY
    failed = {}
    for command in dict.fromkeys(REGISTRY):
        rc, out, err = ran(hr.command_argv(command, home.as_posix()), home)
        if rc or out != expected(command, home):
            failed[command] = err or out
    assert not failed, failed


@pytest.mark.parametrize("command", ['bash $CLAUDE_PROJECT_DIR/x.sh a', 'bash "$CLAUDE_PROJECT_DIR"/x.sh a', 'bash "$CLAUDE_PROJECT_DIR/x.sh" a',
                                     "bash ${CLAUDE_PROJECT_DIR}/x.sh a"])
@pytest.mark.parametrize("system, folder", [("posix", "/home/jo/My Projects"), ("nt", "C:/Users/Jo Doe/m"), ("nt", "C:\\Users\\Jo Doe\\m")])
def test_the_folder_stays_one_word_however_it_is_quoted(monkeypatch, command, system, folder):
    monkeypatch.setattr(hr, "os", SimpleNamespace(name=system))
    assert hr.command_argv(command, folder)[1:] == [folder + "/x.sh", "a"]


def test_a_backslash_is_a_path_separator_on_windows_only(monkeypatch):
    monkeypatch.setattr(hr, "os", SimpleNamespace(name="nt"))
    assert hr.command_words('"C:\\Program Files\\x.exe" C:\\a\\b') == ["C:\\Program Files\\x.exe", "C:\\a\\b"]


def test_a_real_guard_still_refuses_there(tmp_path):
    """The whole way: the settings line, the dispatcher, the registry, and the guard on a commit that skips its checks."""
    home = tmp_path / "My Projects" / "mind"
    shutil.copytree(SCRIPTS, home / "core/scripts", ignore=lambda folder, names: [
        n for n in names if Path(folder) != SCRIPTS or not n.endswith((".py", ".sh"))])
    (home / "core/config").mkdir()
    registry = load("core/config/hook-registry.json")
    guard = [h for b in registry["hooks"]["PreToolUse"] for h in b["hooks"] if h["command"].endswith("/git-hook-bypass-gate.sh")]
    assert len(guard) == 1
    registry["hooks"] = {"PreToolUse": [{"matcher": "Bash", "hooks": guard}]}
    (home / "core/config/hook-registry.json").write_text(json.dumps(registry), encoding="utf-8")
    slot = next(c for c in SHELL[".claude/settings.json"] if hr.DISPATCHER_SCRIPT in c)

    def ask(command):
        payload = {"session_id": "s-1", "cwd": str(home), "hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": command}}
        r = subprocess.run([BASH, "-c", slot], cwd=str(home), env=dict(ENV, CLAUDE_PROJECT_DIR=home.as_posix(), CLAUDECODE="1"),
                           input=json.dumps(payload), capture_output=True, text=True, timeout=120)
        return r.returncode, r.stdout + r.stderr

    rc, said = ask("git commit --no-verify -m x")
    assert "git-hook-bypass-gate" in said and (rc == 2 or '"deny"' in said), (rc, said)
    rc, said = ask("git commit -m x")
    assert rc == 0 and "deny" not in said, (rc, said)
