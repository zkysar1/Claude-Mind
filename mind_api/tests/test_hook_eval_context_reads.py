"""context-reads-record on the daemon fast path: the engine seam, the byte-compat table and the launcher ( u22).

context-reads-record.sh ends in `context-reads.py record`, which since the u21 split only parses its arguments and
calls the importable engine core/scripts/context_reads.py. The endpoint calls the same engine function, so what is
left to go wrong is the SEAM, and that is what this file pins:

  1. The path context. The CLI builds its Scope from `_paths` at import; the daemon builds one per request from
     ctx.paths and the agent's local-paths.conf. If the two differ, the daemon records into a different scope than
     the script would (a read tracked by one and not the other). test_the_scope_... compares every derived field.
  2. The arguments. The wrapper takes file_path, session_id and "partial" out of the payload in its own way; the
     handler does it again. The byte-compat table drives the same call sequences through the real CLI (a staged
     copy of it, as the wrapper invokes it) and through the endpoint over one staged world, resets the trackers
     between the two, and compares every tracker byte. Each scenario also states what the CLI's own run must have
     left, so two empty worlds cannot match by accident (guard-2903).
  3. The declines. A call the daemon cannot do as the script does is answered 409 and leaves the world alone; the
     control is a valid call right after it, which is served and records.
  4. The launcher. The REAL context-reads-record.sh and _hook_eval.sh run in a project root the in-thread daemon
     serves, with a stub in place of context-reads.py that records its argv: a served call never reaches the stub,
     and every other outcome hands the stub exactly the arguments the wrapper always built.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import socket
import subprocess
import sys
import types
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, List, Optional

import pytest

from mind_api.src.endpoints import hooks_eval as he

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="drives a .sh and a staged CLI through bash with a Windows path (guard-1040)")

CORE_SCRIPTS = Path(__file__).resolve().parents[2] / "core" / "scripts"
if str(CORE_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(CORE_SCRIPTS))

import urllib.error  # noqa: E402
import urllib.request  # noqa: E402

AGENT = "alpha"
SID = "sid-context-reads-hop-0001"
OLD_SID = "sid-context-reads-hop-0000"
HOOK = ("context-reads-record", "PostToolUse")
SILENT = ('{"ok": true, "hook_id": "context-reads-record", "event": "PostToolUse", '
          '"decision": "pass", "exit_code": 0, "stdout": "", "stderr": ""}')

# What the staged CLI needs to run as the wrapper runs it: _paths binds PROJECT_ROOT from its own location.
CLI_FILES = ("context-reads.py", "context_reads.py", "_paths.py", "_path_helpers.py", "_path_roots.py",
             "_deletion_record.py")
WRAPPER_FILES = ("context-reads-record.sh", "_hook_eval.sh", "_hook_payload.sh")


# --- the staged world --------------------------------------------------------------------------------------

def _write(path: Path, text: str = "x\n") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _conf(root: Path, write_path: str) -> None:
    world, meta = root / "world", root / "meta"
    (root / "agents" / AGENT / "local-paths.conf").write_text(
        f"WORLD_PATH={world.as_posix()}\nMETA_PATH={meta.as_posix()}\nAGENT_WRITE_PATH={write_path}\n",
        encoding="utf-8")


@pytest.fixture
def world(running_daemon, tmp_path):
    """The daemon's project root with a file in every class of place the recorder cares about."""
    root, port = running_daemon
    base = tmp_path.resolve()
    prod, prod2 = base / "prod", base / "prod2"
    w = types.SimpleNamespace(
        root=root, port=port, base=base, work=base / "work", prod=prod, prod2=prod2,
        tree=_write(root / "world" / "knowledge" / "tree" / "area" / "node.md"),
        conv=_write(root / "world" / "conventions" / "conv.md"),
        cfg=_write(root / "core" / "config" / "cfg.md"),
        skill=_write(root / ".claude" / "skills" / "s" / "SKILL.md"),
        script=_write(root / "core" / "scripts" / "z.py"),
        readme=_write(root / "README.md"),
        compact=_write(root / "agents" / AGENT / "session" / "aspirations-compact.json", "{}\n"),
        product=_write(prod / "src" / "app.txt"),
        product2=_write(prod2 / "src" / "app2.txt"),
        out=_write(base / "elsewhere" / "b.txt"),
    )
    w.work.mkdir()
    (root / "agents" / AGENT / "sessions" / SID).mkdir(parents=True)
    _write(root / "agents" / AGENT / "sessions" / SID / "binding.yaml", f"agent: {AGENT}\n")
    _conf(root, f'"{prod.as_posix()};{prod2.as_posix()}"')
    state = root / "mind_api" / "state"
    state.mkdir(parents=True, exist_ok=True)
    (state / "daemon.port").write_text(f"{port}\n", encoding="utf-8")
    return w


def _post(port: int, env: dict, *, agent: str = AGENT):
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/v1/hooks/eval", data=json.dumps(env).encode("utf-8"), method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("X-Mind-Agent", agent)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


@dataclass
class Call:
    path: str
    partial: bool = False
    sid: str = SID


def _payload(call: Call) -> dict:
    tool_input: dict = {"file_path": call.path}
    if call.partial:
        tool_input["offset"] = 5
    return {"session_id": call.sid, "transcript_path": "/x/t.jsonl", "cwd": "/x", "hook_event_name": "PostToolUse",
            "tool_name": "Read", "tool_input": tool_input, "tool_response": {"type": "text"}}


def _envelope(payload: dict, *, sid: str = SID, **over) -> dict:
    env = {"v": 1, "agent": AGENT, "sid": sid, "cwd": "/work/repo", "event": "PostToolUse",
           "hook_id": "context-reads-record", "payload": payload}
    env.update(over)
    return env


def _daemon(w, call: Call):
    return _post(w.port, _envelope(_payload(call), sid=call.sid))


# --- the oracle: the CLI, staged and run as the wrapper runs it ----------------------------------------------

def _stage_cli(w) -> Path:
    scripts = w.root / "core" / "scripts"
    for name in CLI_FILES:
        if (CORE_SCRIPTS / name).exists():
            shutil.copy(CORE_SCRIPTS / name, scripts / name)
    return scripts / "context-reads.py"


def _cli_env() -> dict:
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("MIND_", "RT_", "MIND_API_")) and k not in ("STORAGE_BACKEND", "WORLD_PATH", "META_PATH")}
    env.update(MIND_AGENT=AGENT, STORAGE_BACKEND="local", PYTHONIOENCODING="utf-8")
    return env


def _run_cli(w, cli: Path, call: Call):
    """`context-reads.py record [--session-id S] [--partial] FILE` under MIND_AGENT, as context-reads-record.sh execs it."""
    argv = [sys.executable, str(cli), "record"]
    if call.sid:
        argv += ["--session-id", call.sid]
    if call.partial:
        argv.append("--partial")
    argv.append(call.path)
    return subprocess.run(argv, env=_cli_env(), cwd=str(w.work), capture_output=True, timeout=120)


def _snapshot(root: Path) -> dict:
    agent = root / "agents" / AGENT
    return {str(p.relative_to(root)): p.read_bytes() for p in sorted(agent.rglob("*context-reads*")) if p.is_file()}


def _text(snap: dict) -> str:
    return "".join(f"== {name}\n{body.decode('utf-8')}" for name, body in snap.items())


def _clear_trackers(root: Path) -> None:
    for p in (root / "agents" / AGENT).rglob("*context-reads*"):
        if p.is_file():
            p.unlink()


# --- scenarios -----------------------------------------------------------------------------------------------

@dataclass
class Scenario:
    calls: List[Call]
    contains: List[str] = field(default_factory=list)   # in the tracker text the CLI leaves
    absent: List[str] = field(default_factory=list)
    once: List[str] = field(default_factory=list)       # exactly one occurrence
    setup: Optional[Callable] = None


def _sc_full_read_of_a_tree_node(w):
    return Scenario([Call(str(w.tree))], contains=[f"#session:{SID}", f"\n{w.tree}\n"])


def _sc_a_repeat_full_read_adds_nothing(w):
    return Scenario([Call(str(w.tree)), Call(str(w.tree))], once=[f"\n{w.tree}\n"])


def _sc_a_ranged_read_is_recorded_as_partial(w):
    return Scenario([Call(str(w.tree), partial=True)], contains=[f"#partial:{w.tree}\n"], absent=[f"\n{w.tree}\n"])


def _sc_a_repeat_ranged_read_adds_nothing(w):
    return Scenario([Call(str(w.tree), partial=True)] * 2, once=[f"#partial:{w.tree}\n"])


def _sc_a_full_read_supersedes_a_partial(w):
    return Scenario([Call(str(w.tree), partial=True), Call(str(w.tree))], once=[f"\n{w.tree}\n"], absent=["#partial:"])


def _sc_a_ranged_read_after_a_full_read_adds_nothing(w):
    return Scenario([Call(str(w.tree)), Call(str(w.tree), partial=True)], once=[f"\n{w.tree}\n"], absent=["#partial:"])


def _sc_every_tracked_prefix_and_file(w):
    paths = [w.tree, w.conv, w.cfg, w.skill, w.compact]
    return Scenario([Call(str(p)) for p in paths], contains=[f"\n{p}\n" for p in paths])


def _sc_a_script_is_recorded_for_the_advisory(w):
    return Scenario([Call(str(w.script))], contains=[f"\n{w.script}\n"])


def _sc_product_files_under_every_write_root_are_recorded(w):
    return Scenario([Call(str(w.product)), Call(str(w.product2))],
                    contains=[f"\n{w.product}\n", f"\n{w.product2}\n"])


def _sc_a_file_outside_every_scope_is_not(w):
    return Scenario([Call(str(w.out))])


def _sc_a_file_in_the_repo_outside_every_tracked_prefix_is_not(w):
    return Scenario([Call(str(w.readme))])


def _sc_a_write_root_spanning_the_repo_still_leaves_the_repo_out(w):
    def widen():
        _conf(w.root, w.base.as_posix())
    return Scenario([Call(str(w.readme)), Call(str(w.out))], contains=[f"\n{w.out}\n"], absent=[str(w.readme)],
                    setup=widen)


def _sc_a_session_without_a_dir_uses_the_agent_wide_tracker(w):
    def drop():
        shutil.rmtree(w.root / "agents" / AGENT / "sessions" / SID)
        (w.root / "agents" / AGENT / "session").mkdir(parents=True, exist_ok=True)
    return Scenario([Call(str(w.tree))],
                    contains=["== agents/alpha/session/context-reads.txt", f"#session:{SID}", f"\n{w.tree}\n"],
                    setup=drop)


def _sc_a_new_session_clears_the_previous_agent_wide_tracker(w):
    def drop():
        shutil.rmtree(w.root / "agents" / AGENT / "sessions" / SID)
        (w.root / "agents" / AGENT / "session").mkdir(parents=True, exist_ok=True)
    return Scenario([Call(str(w.tree), sid=OLD_SID), Call(str(w.conv), sid=SID)],
                    contains=[f"#session:{SID}", f"\n{w.conv}\n"], absent=[f"#session:{OLD_SID}", str(w.tree)],
                    setup=drop)


def _sc_a_symlink_is_recorded_as_its_target(w):
    def link():
        (w.tree.parent / "link.md").symlink_to(w.tree)
    return Scenario([Call(str(w.tree.parent / "link.md"))], contains=[f"\n{w.tree}\n"], absent=["link.md"], setup=link)


def _sc_dotdot_is_collapsed_before_recording(w):
    return Scenario([Call(f"{w.tree.parent}/../area/node.md")], contains=[f"\n{w.tree}\n"], absent=[".."])


def _sc_an_empty_path_is_the_wrappers_nothing_to_record(w):
    return Scenario([Call("")])


SCENARIOS = [
    # the recorded cases are their own controls: the CLI's run must leave exactly what each states
    _sc_full_read_of_a_tree_node, _sc_a_repeat_full_read_adds_nothing, _sc_a_ranged_read_is_recorded_as_partial,
    _sc_a_repeat_ranged_read_adds_nothing, _sc_a_full_read_supersedes_a_partial,
    _sc_a_ranged_read_after_a_full_read_adds_nothing, _sc_every_tracked_prefix_and_file,
    _sc_a_script_is_recorded_for_the_advisory, _sc_product_files_under_every_write_root_are_recorded,
    # the three scopes' edges
    _sc_a_file_outside_every_scope_is_not, _sc_a_file_in_the_repo_outside_every_tracked_prefix_is_not,
    _sc_a_write_root_spanning_the_repo_still_leaves_the_repo_out,
    # where the tracker lives and when a stale one is cleared
    _sc_a_session_without_a_dir_uses_the_agent_wide_tracker, _sc_a_new_session_clears_the_previous_agent_wide_tracker,
    # path normalisation is the engine's, not a guess
    _sc_a_symlink_is_recorded_as_its_target, _sc_dotdot_is_collapsed_before_recording,
    _sc_an_empty_path_is_the_wrappers_nothing_to_record,
]


@pytest.mark.parametrize("build", SCENARIOS, ids=[b.__name__[4:] for b in SCENARIOS])
def test_the_daemon_leaves_the_tracker_exactly_as_the_cli_does(world, build):
    cli = _stage_cli(world)
    scenario = build(world)
    if scenario.setup:
        scenario.setup()

    for call in scenario.calls:
        if not call.path:
            continue                      # the wrapper exits 0 before it execs the script
        proc = _run_cli(world, cli, call)
        assert (proc.returncode, proc.stdout) == (0, b""), proc.stderr
    want = _snapshot(world.root)
    text = _text(want)
    for needle in scenario.contains:
        assert needle in text, f"the CLI's own run did not leave {needle!r}; the scenario is not a control:\n{text}"
    for needle in scenario.once:
        assert text.count(needle) == 1, f"the CLI left {text.count(needle)} of {needle!r}, expected one:\n{text}"
    for needle in scenario.absent:
        assert needle not in text, f"the CLI's own run left {needle!r}:\n{text}"
    if not (scenario.contains or scenario.once):
        assert want == {}, f"the scenario says nothing is recorded but the CLI left:\n{text}"

    _clear_trackers(world.root)
    for call in scenario.calls:
        status, body = _daemon(world, call)
        assert (status, body.decode("utf-8")) == (200, SILENT), (call, status, body)
    assert _snapshot(world.root) == want, "the daemon's tracker differs from the CLI's"


# --- the seam: the scope each side builds ----------------------------------------------------------------------

SCOPE_FIELDS = ("project_root", "world_dir", "agent_dir", "agent_name", "config_dir", "tracked_prefixes",
                "tracked_files", "advisory_extra_prefixes", "identity_files", "agent_write_roots", "session_dir",
                "sessions_root", "tree_prefix")

# The probe runs the CLI's own import and prints its module-level Scope; the daemon side is fields_of() below.
_SCOPE_PROBE = r'''
import importlib.util, json, os, sys
sys.path.insert(0, os.path.dirname(sys.argv[1]))
spec = importlib.util.spec_from_file_location("cr_cli", sys.argv[1])
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
getattr(mod, "_timer", None) and mod._timer.cancel()   # armed only under __main__ now ()
def jsonable(v):
    return None if v is None else [str(x) for x in v] if isinstance(v, (list, tuple)) else str(v)
print(json.dumps({k: jsonable(getattr(mod._SCOPE, k)) for k in json.loads(sys.argv[2])}))
'''


def _fields_of(scope) -> dict:
    def jsonable(v):
        return None if v is None else [str(x) for x in v] if isinstance(v, (list, tuple)) else str(v)
    return {k: jsonable(getattr(scope, k)) for k in SCOPE_FIELDS}


@pytest.mark.parametrize("write_path,roots", [
    ('"{prod};{prod2}"', 2), ("{prod}", 1), ("{prod};;{prod2};", 2), ("", 0), ("'{prod}'", 1),
], ids=["quoted-two-roots", "one-root", "empty-parts", "none", "single-quoted"])
def test_the_scope_built_per_request_is_the_scope_the_cli_builds_at_import(world, write_path, roots):
    from mind_api.src.agent_paths import AgentPathResolver
    _conf(world.root, write_path.format(prod=world.prod.as_posix(), prod2=world.prod2.as_posix()))
    cli = _stage_cli(world)
    proc = subprocess.run([sys.executable, "-c", _SCOPE_PROBE, str(cli), json.dumps(SCOPE_FIELDS)],
                          env=_cli_env(), cwd=str(world.work), capture_output=True, timeout=120)
    assert proc.returncode == 0, proc.stderr
    cli_scope = json.loads(proc.stdout)

    paths = AgentPathResolver(world.root).resolve(AGENT)
    daemon_scope = _fields_of(he._context_reads_scope(types.SimpleNamespace(paths=paths)))
    assert daemon_scope == cli_scope
    # control: the probe is not comparing two empty things, and the roots really follow the conf
    assert cli_scope["tracked_prefixes"] and cli_scope["agent_name"] == AGENT
    assert len(cli_scope["agent_write_roots"]) == roots


def test_the_two_resolvers_name_one_tracker_directory(world):
    """The Scope hard-codes `session` and `sessions`; agent_paths composes them from its constants. One dir, two resolvers."""
    from mind_api.src.agent_paths import AgentPathResolver
    paths = AgentPathResolver(world.root).resolve(AGENT)
    scope = he._context_reads_scope(types.SimpleNamespace(paths=paths))
    assert scope.session_dir == paths.state_dir
    assert scope.sessions_root == paths.sessions_root
    assert scope.sessions_root / SID == paths.session_dir(SID)


# --- the declines ----------------------------------------------------------------------------------------------

def _declined(payload_edit: Callable[[dict], None], *, sid: str = SID) -> dict:
    payload = _payload(Call(str(Path("/x/ok.md"))))
    payload["session_id"] = sid
    payload_edit(payload)
    return payload


DECLINES = {
    "relative-path": lambda p: p["tool_input"].update(file_path="rel/x.md"),
    "drive-letter-path": lambda p: p["tool_input"].update(file_path="C:/x/y.md"),
    "backslash-path": lambda p: p["tool_input"].update(file_path="\\x\\y.md"),
    "control-character-in-path": lambda p: p["tool_input"].update(file_path="/x/a\nb.md"),
    "tool-input-is-a-string": lambda p: p.update(tool_input="text"),
    "tool-input-is-a-list": lambda p: p.update(tool_input=["x"]),
    "file-path-is-a-number": lambda p: p["tool_input"].update(file_path=7),
    "file-path-is-null": lambda p: p["tool_input"].update(file_path=None),
    "payload-names-no-session": lambda p: p.pop("session_id"),
}


@pytest.mark.parametrize("name", sorted(DECLINES))
def test_a_call_the_daemon_cannot_do_as_the_script_does_is_declined_and_leaves_the_tracker_alone(world, name):
    payload = _declined(DECLINES[name])
    status, body = _post(world.port, _envelope(payload))
    assert status == 409, (status, body)
    assert json.loads(body) == {
        "error": "needs_local_body", "fields": [],
        "detail": "context-reads-record / PostToolUse: this call needs the local hook body"}
    assert _snapshot(world.root) == {}
    # control: the same harness, a valid call, served and recorded
    status, body = _daemon(world, Call(str(world.tree)))
    assert (status, body.decode("utf-8")) == (200, SILENT)
    assert str(world.tree) in _text(_snapshot(world.root))


def test_an_empty_path_is_a_silent_pass_even_when_this_process_sits_inside_a_tracked_prefix(world, monkeypatch):
    """The engine would resolve "" against the process cwd. The daemon's cwd is not the hook's, so the handler
    must never hand it an empty path: with the cwd inside a tracked prefix that would record the directory."""
    monkeypatch.chdir(world.script.parent)
    status, body = _daemon(world, Call(""))
    assert (status, body.decode("utf-8")) == (200, SILENT)
    assert _snapshot(world.root) == {}
    # control: from the same cwd the engine does record a directory it is handed
    import context_reads
    scope = he._context_reads_scope(types.SimpleNamespace(
        paths=__import__("mind_api.src.agent_paths", fromlist=["AgentPathResolver"]).AgentPathResolver(
            world.root).resolve(AGENT)))
    context_reads.run_record(scope, "", session_id=SID)
    assert str(world.script.parent) in _text(_snapshot(world.root))


def test_a_session_id_the_wrappers_split_cannot_carry_is_declined(world):
    sid = "sid|with-a-pipe"
    payload = _payload(Call(str(world.tree), sid=sid))
    status, _ = _post(world.port, _envelope(payload, sid=sid))
    assert status == 409 and _snapshot(world.root) == {}


def test_an_engine_failure_is_never_a_silent_pass(world, monkeypatch):
    """A raise reaches the caller as a 5xx, which the launcher treats as `run the local body`."""
    import context_reads

    def boom(*a, **k):
        raise OSError("tracker unwritable")

    with monkeypatch.context() as m:
        m.setattr(context_reads, "run_record", boom)
        status, body = _daemon(world, Call(str(world.tree)))
    assert status >= 500, (status, body)
    assert _snapshot(world.root) == {}
    assert _daemon(world, Call(str(world.tree)))[0] == 200, "control: with the engine back the same call is served"


def test_the_pair_is_served_for_post_tool_use_only(world):
    assert HOOK in he.HOOKS
    assert ("context-reads-record", "PreToolUse") not in he.HOOKS
    payload = {**_payload(Call(str(world.tree))), "hook_event_name": "PreToolUse"}
    status, body = _post(world.port, _envelope(payload, event="PreToolUse"))
    assert status == 404 and json.loads(body)["error"] == "hook_not_served"


# --- the launcher ------------------------------------------------------------------------------------------------

STUB_CLI = r'''import json, os, sys
with open(os.environ["STUB_OUT"], "w") as fh:
    json.dump(sys.argv[1:], fh)
'''


class _Spy:
    def __init__(self, monkeypatch):
        self.events: list = []
        original_handler, original_reject = he.HOOKS[HOOK], he._reject

        def handler(ctx, env):
            self.events.append(("handler", env["agent"], env["sid"]))
            return original_handler(ctx, env)

        def reject(status, code, detail, fields=()):
            self.events.append(("reject", status, code))
            return original_reject(status, code, detail, fields)

        monkeypatch.setitem(he.HOOKS, HOOK, handler)
        monkeypatch.setattr(he, "_reject", reject)


@pytest.fixture
def staged(world, monkeypatch):
    root = world.root
    scripts = root / "core" / "scripts"
    for name in WRAPPER_FILES:
        shutil.copy(CORE_SCRIPTS / name, scripts / name)
    _write(scripts / "_paths.sh",
           'PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"\nCORE_ROOT="$PROJECT_ROOT/core"\n')
    _write(scripts / "_platform.sh", "")
    _write(scripts / "session-binding-read.sh", "echo alpha\n")
    _write(scripts / "context-reads.py", STUB_CLI)
    (root / "tmp").mkdir(exist_ok=True)
    world.spy = _Spy(monkeypatch)
    return world


def _payload_bytes(path: str, *, sid: str = SID, partial: bool = False, session_first: bool = True) -> bytes:
    tool_input = {"file_path": path}
    if partial:
        tool_input["offset"] = 3
    body = {"session_id": sid, "transcript_path": "/x/t.jsonl", "cwd": "/x", "hook_event_name": "PostToolUse",
            "tool_name": "Read", "tool_input": tool_input, "tool_response": {"type": "text"}}
    if not session_first:               # a key order the bash reader does not serve: the python line parses stdin
        body = {"transcript_path": body["transcript_path"], "session_id": sid, **{k: v for k, v in body.items()
                                                                                  if k not in ("transcript_path", "session_id")}}
    return json.dumps(body).encode("utf-8")


def _launcher_env(root: Path, extra: dict | None = None) -> dict:
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("MIND_", "RT_", "HOOK", "MIND_API_", "CLAUDE"))
           and k not in ("TMPDIR", "STORAGE_BACKEND", "WORLD_PATH")}
    env.update(STUB_OUT=str(root / "stub-out.json"), TMPDIR=str(root / "tmp"), STORAGE_BACKEND="own-cloud",
               CLAUDECODE="1", CLAUDE_PROJECT_DIR=str(root))
    env.update(extra or {})
    return env


def _launch(root: Path, stdin: bytes, extra: dict | None = None):
    return subprocess.run(["bash", str(root / "core" / "scripts" / "context-reads-record.sh")], input=stdin,
                          env=_launcher_env(root, extra), cwd=str(root), capture_output=True, timeout=60)


def _stub_argv(root: Path):
    out = root / "stub-out.json"
    return json.loads(out.read_text(encoding="utf-8")) if out.exists() else None


def _no_leaks(root: Path) -> None:
    assert not list((root / "tmp").glob("hook-eval.*")), "a response file was left behind"


def test_a_served_call_records_in_the_daemon_and_never_reaches_the_script(staged):
    proc = _launch(staged.root, _payload_bytes(str(staged.tree)))
    assert (proc.returncode, proc.stdout, proc.stderr) == (0, b"", b"")
    assert _stub_argv(staged.root) is None, "the daemon answered, so the interpreter must not have been launched"
    assert staged.spy.events == [("handler", AGENT, SID)]
    assert f"\n{staged.tree}\n" in _text(_snapshot(staged.root))
    _no_leaks(staged.root)


def test_a_ranged_read_is_served_and_recorded_as_partial(staged):
    proc = _launch(staged.root, _payload_bytes(str(staged.tree), partial=True))
    assert (proc.returncode, proc.stdout) == (0, b"")
    assert _stub_argv(staged.root) is None
    assert f"#partial:{staged.tree}\n" in _text(_snapshot(staged.root))


@pytest.mark.parametrize("case", ["daemon-down", "flag-off", "token-configured", "declined"])
@pytest.mark.parametrize("partial", [False, True], ids=["full", "ranged"])
def test_every_other_outcome_runs_the_original_body_with_the_arguments_it_always_built(staged, case, partial):
    extra: dict = {}
    path = str(staged.tree)
    if case == "daemon-down":
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        dead = s.getsockname()[1]
        s.close()
        (staged.root / "mind_api" / "state" / "daemon.port").write_text(f"{dead}\n", encoding="utf-8")
    elif case == "flag-off":
        extra = {"HOOKS_DAEMON_ENABLED": "0"}
    elif case == "token-configured":
        extra = {"MIND_API_TOKEN": "t"}
    else:
        path = "rel/x.md"               # the daemon resolves nothing against a cwd that is not the hook's
    proc = _launch(staged.root, _payload_bytes(path, partial=partial), extra)
    assert proc.returncode == 0, proc.stderr
    assert _stub_argv(staged.root) == ["record", "--session-id", SID] + (["--partial"] if partial else []) + [path]
    assert _snapshot(staged.root) == {}, "the daemon recorded a call it was not asked to serve"
    if case == "declined":
        assert staged.spy.events == [("handler", AGENT, SID), ("reject", 409, "needs_local_body")]
    else:
        assert staged.spy.events == []
    _no_leaks(staged.root)


def test_a_payload_the_bash_reader_does_not_serve_reaches_the_python_line_on_every_byte(staged):
    """Two put-backs in a row: the hop reads stdin, is refused, and gives it back; the bash reader then declines
    the key order and gives it back again; the python line parses what is left."""
    raw = _payload_bytes(str(staged.tree), session_first=False)
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    dead = s.getsockname()[1]
    s.close()
    (staged.root / "mind_api" / "state" / "daemon.port").write_text(f"{dead}\n", encoding="utf-8")
    proc = _launch(staged.root, raw)
    assert proc.returncode == 0, proc.stderr
    assert _stub_argv(staged.root) == ["record", "--session-id", SID, str(staged.tree)]
    assert staged.spy.events == [], "the daemon was never reached, so the hop had read stdin and given it back"


def test_a_missing_path_is_the_wrappers_nothing_to_record_whether_or_not_the_daemon_answers(staged):
    for extra in (None, {"HOOKS_DAEMON_ENABLED": "0"}):
        proc = _launch(staged.root, _payload_bytes(""), extra)
        assert (proc.returncode, proc.stdout) == (0, b"")
        assert _stub_argv(staged.root) is None
    assert _snapshot(staged.root) == {}


# --- what the launcher says about itself ----------------------------------------------------------------------

LAUNCHER = CORE_SCRIPTS / "context-reads-record.sh"


def test_the_marker_still_names_the_file_to_the_bucket_classifier_and_says_what_changed():
    marker = LAUNCHER.read_text(encoding="utf-8").splitlines()[1]
    assert "IRREDUCIBLY LOCAL" in marker, "daemon-migration-classify.py keys on this substring"
    # no goal id among the needles: the plant strips goal ids from comments, so the shipped marker does not carry one
    for needle in ("_hook_eval.sh", "c142", "never spawns the daemon"):
        assert needle in marker, f"the marker must say the exception is bounded: {needle!r}"


def test_the_block_is_guarded_by_the_flag_and_runs_before_anything_slow():
    text = LAUNCHER.read_text(encoding="utf-8")
    at = text.index("hook_eval_try context-reads-record PostToolUse")
    guard = [ln for ln in text[:at].splitlines() if ln.startswith("if ")][-1]
    assert "HOOKS_DAEMON_ENABLED" in guard
    assert at < text.index("_hook_payload.sh"), "the hop reads stdin first; the bash reader comes after it"
    assert at < text.index("_paths.sh"), "sourcing _paths.sh is the cost the hop avoids"
    assert at < text.index('exec env MIND_AGENT='), "the body must come after the hop"
    assert text.count("hook_eval_try") == 1


def test_the_events_the_launcher_claims_are_exactly_the_ones_the_daemon_serves_for_it():
    claim = re.search(r"hook_eval_try (\S+)((?: [A-Za-z]+)+)", LAUNCHER.read_text(encoding="utf-8"))
    assert claim
    hook_id, events = claim.group(1), claim.group(2).split()
    assert events and len(set(events)) == len(events)
    assert set(events) == {event for (hook, event) in he.HOOKS if hook == hook_id}


def test_the_engine_is_in_the_daemon_code_boundary():
    """The handler imports core/scripts/context_reads.py, a non-underscore module the boundary lists by name."""
    out = subprocess.run(["bash", str(CORE_SCRIPTS / "mind-api-code-changed.sh"), "--print-pathspec"],
                         capture_output=True, timeout=60)
    assert "core/scripts/context_reads.py" in out.stdout.decode("utf-8").splitlines()
