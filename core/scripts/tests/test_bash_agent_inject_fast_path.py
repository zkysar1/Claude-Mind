"""bash-agent-inject.sh answers the common Bash call in one lean interpreter and hands every other call to the unchanged hook
(g-115-12620 unit u13).

The hook is a PreToolUse hook on the Bash call (83.6% of this box's tool calls) and the slowest one the harness timed in its own transcript:
144 ms median over 3,604 calls of one session (plan section 19). It sourced two scripts and started an interpreter that imported yaml, json, re,
pathlib, datetime and threading before it read a file. Now `_bash_inject_fast.py` runs under `python3 -S` with four C modules and serves the call
when it can show the unchanged hook (bash-agent-inject.py, not edited) would print the same bytes and leave the same files; everything else is
handed over, with its payload, to `bash-agent-inject.sh --full`, which is that hook.

Seven things are pinned, because any one alone proves little:

  * AGREEMENT. Every scenario runs through the unchanged path (`--full`) and through the new wrapper from the same starting tree. Both must
    answer the same bytes (stdout and exit code) and leave the same files (created, changed, touched or removed; clocks and the hook's own
    caches left out). This is the load-bearing check: the rules the module serves under are only as good as this corpus.
  * EXPECTATIONS OF THEIR OWN. Scenarios that serve name the prefix they must produce, built here from first principles, so a regression that
    hit both paths alike is still seen.
  * MECHANISM. A python3 shim on PATH logs every launch: a served call starts ONE interpreter (`-S` on the fast file); a handed-over call starts
    that one and then the unchanged hook's; `--full`, a host that is not Linux and a missing fast file start only the unchanged hook's.
  * ROBUST. A fast file that does not compile, that fails at import, or that fails inside the call, leaves the answer the unchanged hook gives.
  * BOUNDED. A stdin that never reaches EOF ends the hook with exit 0, no stdout and the unchanged hook's log line, at the documented bound.
  * HELPERS. The pieces that stand in for json, datetime, pathlib and _bash_inflight agree with them on corpora, and every constant the module
    mirrors equals its source. The binding reader is pinned as SOUND: whatever it accepts, PyYAML reads the same way.
  * MUTANTS. Each load-bearing line is broken in a copy; the scenarios named for it must go red.

Runs under the environment the harness gives a PreToolUse[Bash] hook (no MIND_* variables, guard-1742). POSIX only: the shims are shell
scripts. HOOK_BASELINE_REF=<commit before u13> adds a comparison with the old wrapper, from git.
"""
from __future__ import annotations

import importlib.util
import json
import os
import random
import re
import shutil
import stat
import subprocess
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
sys.path.insert(0, str(SCRIPT_DIR))
sys.path.insert(0, str(CORE_SCRIPTS))
from _bash_helpers import BASH  # noqa: E402  guard-580: never a bare "bash" argv

pytestmark = pytest.mark.skipif(os.name == "nt", reason="the python shim and the shell snippets are POSIX mechanisms")

HOOK = "bash-agent-inject.sh"
OLD = "bash-agent-inject.py"
FAST = "_bash_inject_fast.py"
STAGED = (HOOK, OLD, FAST, "_paths.sh", "_platform.sh", "_session_binding.py", "hook_helpers.py", "_stdio.py", "_shared_tick.py",
          "_bash_inflight.py", "_runtime_bash.py")
AGENT = "alpha"
SID_A = "aaaaaaaa-1111-4111-8111-aaaaaaaaaaaa"
SID_B = "bbbbbbbb-2222-4222-8222-bbbbbbbbbbbb"
SID_C = "cccccccc-3333-4333-8333-cccccccccccc"       # bound to bravo
SID_UNBOUND = "eeeeeeee-5555-4555-8555-eeeeeeeeeeee"
SID_PLAIN = "test-sid-1"                             # not a uuid: the unchanged hook's
SID_LEGACY = "dddddddd-4444-4444-8444-dddddddddddd"
SID_YES = "ffffffff-6666-4666-8666-ffffffffffff"      # bound to an agent whose name YAML reads as a boolean
HOLD = 1                                            # seconds; HOOK_STDIN_TIMEOUT_S for the bounded-read cases
TS_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}")
AGO_RE = re.compile(r"was set \d+s ago")

_WINDOWS_ENV = ("SYSTEMROOT", "SYSTEMDRIVE", "COMSPEC", "PATHEXT", "TEMP", "TMP", "USERPROFILE", "LOCALAPPDATA", "APPDATA", "PROGRAMDATA",
                "PROGRAMFILES")

_SHIM = """#!/bin/sh
case "$1" in
    -c) echo "LAUNCH -c" >> "$SHIM_LOG" ;;
    *) echo "LAUNCH $1 $2" >> "$SHIM_LOG" ;;
esac
exec "$REAL_PYTHON" "$@"
"""
_TICK_STUB = """#!/bin/bash
printf 'tick %s agent=%s sid=%s\\n' "$*" "$MIND_AGENT" "$MIND_SID" >> "$(dirname "$0")/../logs/tick.log"
"""


def put_text(path: Path, text: str) -> None:
    """These characters and no others: on Windows Path.write_text puts a carriage return before every newline, which none of these files has."""
    path.write_bytes(text.encode("utf-8"))


def load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


fast = load_module("bash_inject_fast_under_test", CORE_SCRIPTS / FAST)
old = load_module("bash_agent_inject_old", CORE_SCRIPTS / OLD)
import _bash_inflight as bif  # noqa: E402
import _session_binding as sb  # noqa: E402
import _shared_tick as stick  # noqa: E402


# =============================================================================================================================
# payloads and the sandbox
# =============================================================================================================================

def envelope(sid: str, command, extra: dict | None = None) -> dict:
    ti = {"command": command, "description": "d"}
    ti.update(extra or {})
    return {"session_id": sid, "transcript_path": f"/root/.claude/projects/-opt-x/{sid}.jsonl", "cwd": "/opt/x",
            "permission_mode": "bypassPermissions", "effort": {"level": "max"}, "hook_event_name": "PreToolUse", "tool_name": "Bash",
            "tool_input": ti, "tool_use_id": "toolu_01ABCDEFGHIJKLMNOPQRSTUV"}


def compact(d) -> bytes:
    """How the harness writes a hook payload."""
    return json.dumps(d, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def spaced(d) -> bytes:
    return json.dumps(d, indent=1).encode("utf-8")


@dataclass
class Run:
    rc: int
    out: str            # stdout with the sandbox root written as <ROOT>: what two sandboxes are compared on
    err: str
    launches: list
    raw: str = ""       # stdout as written: what an expectation built from this sandbox's real paths is compared on


class Stage:
    """One scratch project root with the hook, the unchanged hook and its helpers, two agents, and the shims that count what the hook starts."""

    def __init__(self, tmp: Path, label: str, patch: dict | None = None, ref: str | None = None, skip: tuple = ()):
        base = tmp / label
        scripts = base / "root" / "core" / "scripts"
        scripts.mkdir(parents=True)
        self.base = base
        self.root = (base / "root").resolve()
        scripts = self.root / "core" / "scripts"
        patch = patch or {}
        for name in STAGED:
            if name in skip:
                continue
            if name == HOOK and ref:
                text = subprocess.run(["git", "show", f"{ref}:core/scripts/{HOOK}"], cwd=CORE_SCRIPTS, check=True, capture_output=True).stdout.decode()
            else:
                text = (CORE_SCRIPTS / name).read_text(encoding="utf-8")
            for old_s, new_s in patch.get(name, ()):
                assert old_s in text, f"mutant text not found in {name}: {old_s!r}"
                text = text.replace(old_s, new_s, 1)
            put_text(scripts / name, text)
            (scripts / name).chmod(0o755)
        self._exe(scripts / "heartbeat-tick.sh", _TICK_STUB)
        self.shim_dir = base / "shim"
        self.shim_dir.mkdir()
        self._exe(self.shim_dir / "python3", _SHIM)
        self.launch_log = base / "launch.log"
        subprocess.run([BASH, "-c", 'source "$1" 2>/dev/null', "_", (scripts / "_paths.sh").as_posix()], env=self.env(), capture_output=True, timeout=60)
        self.t0 = time.time()

    @staticmethod
    def _exe(path: Path, text: str) -> None:
        put_text(path, text)
        path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    def env(self, extra: dict | None = None) -> dict:
        """What the harness gives a PreToolUse[Bash] hook: PATH, HOME, locale and the settings env; no MIND_* and no PROJECT_ROOT (guard-1742)."""
        e = {"PATH": f"{self.shim_dir}{os.pathsep}{os.environ['PATH']}", "HOME": os.environ.get("HOME", "/"), "LANG": os.environ.get("LANG", "C.UTF-8"),
             "TZ": "UTC", "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8", "SHIM_LOG": str(self.launch_log), "REAL_PYTHON": sys.executable}
        if os.name == "nt":                           # what every Windows process is started with; python3 is the hook's own .python-shim there
            e.update({k: os.environ[k] for k in _WINDOWS_ENV if k in os.environ}, PATH=os.environ["PATH"])
        e.update(extra or {})
        return e

    # -- the tree a scenario starts from --
    def build(self) -> None:
        """Back to the base tree: agents alpha (sessions A and B, both autonomous) and bravo (session C), nothing in core/logs, every file old."""
        for sub in ("agents", "agents_real", "core/logs"):
            shutil.rmtree(self.root / sub, ignore_errors=True)
        (self.root / "core" / "logs").mkdir(parents=True)
        for f in self.root.glob(".active-agent-*"):
            f.unlink()
        for sub in ("world", "meta"):
            (self.root / sub).mkdir(exist_ok=True)
        for agent in (AGENT, "bravo"):
            self.agent_conf(agent)
        for sid in (SID_A, SID_B):
            self.bind(sid)
        self.bind(SID_C, agent="bravo")
        self.t0 = time.time()
        self.old_news()

    def agent_conf(self, agent: str) -> None:
        """A resolvable agent dir: its session dir and a local-paths.conf that names the sandbox's own world and meta."""
        a = self.root / "agents" / agent
        (a / "session").mkdir(parents=True, exist_ok=True)
        put_text(a / "local-paths.conf", f"WORLD_PATH={self.root.as_posix()}/world\nMETA_PATH={self.root.as_posix()}/meta\n")

    def old_news(self) -> None:
        """Every file written so far counts as old: a rewrite by the hook then always moves its mtime."""
        for top in (self.root / "agents", self.root / "agents_real", self.root / "core" / "logs"):
            for p in top.rglob("*"):
                if p.is_file() and p.stat().st_mtime > self.t0 - 5:
                    os.utime(p, (self.t0 - 7200, self.t0 - 7200))

    def sdir(self, sid: str = SID_A, agent: str = AGENT) -> Path:
        return self.root / "agents" / agent / "sessions" / sid

    def asd(self, agent: str = AGENT) -> Path:
        return self.root / "agents" / agent / "session"

    def bind(self, sid: str, agent: str = AGENT, text: str | None = None, mode: str = "autonomous") -> Path:
        d = self.sdir(sid, agent)
        d.mkdir(parents=True, exist_ok=True)
        put_text(d / "binding.yaml",
                 text if text is not None else
                 f"session_id: {sid}\nagent: {agent}\nmode: {mode}\nstarted_at: '2026-10-19T10:00:00'\nstarted_by: claude-code\n")
        return d / "binding.yaml"

    def put(self, path: Path, text: str = "", age: float | None = None) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        put_text(path, text)
        if age is not None:
            os.utime(path, (self.t0 - age, self.t0 - age))
        return path

    def fork_wm(self, sid: str = SID_A) -> None:
        self.put(self.sdir(sid) / "working-memory.yaml", "slots: {}\n")

    def carrier(self, sid: str = SID_A) -> None:
        self.put(self.asd() / f"body-heartbeat-{sid}.json", "{}")

    def stamp(self, sid: str, age: float, reducer: bool = False) -> None:
        p = self.asd() / "claim-renewal-last" if reducer else self.root / "core" / "logs" / "heartbeat-hook" / sid
        self.put(p, "", age)

    def checkpoint(self, where: str, goal, age: float, tz_offset: int = 0, sid: str = SID_A, stamped=None) -> None:
        d = self.sdir(sid) if where == "session" else self.asd()
        stamp = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(self.t0 - age + tz_offset))
        body = {"goal_id": goal, "selected_at": stamp, "phase": "selected"}
        if stamped is not None:                       # the session that wrote it, as loop-state-save init stamps it ()
            body["session_id"] = stamped
        self.put(d / "iteration-checkpoint.json", json.dumps(body))

    def window(self, sid: str, name: str, start_age: float, expires_in: float) -> None:
        self.put(self.sdir(sid) / bif.DIRNAME / name, json.dumps({"start": self.t0 - start_age, "expires": self.t0 + expires_in}))

    # -- running and reading back --
    def run_hook(self, payload: bytes, args=(), env=None, link: bool = False) -> Run:
        self.launch_log.write_text("")
        top = self.root
        if link:                                      # the project reached through a symlink, as a harness whose project dir is one would
            top = self.base / "link"
            if not top.is_symlink():
                top.symlink_to(self.root, target_is_directory=True)
        target = (top / "core" / "scripts" / HOOK).as_posix()
        p = subprocess.run([BASH, target, *args], input=payload, env=self.env(env), cwd=str(self.root), capture_output=True, timeout=120)
        return Run(p.returncode, self.norm(p.stdout), self.norm(p.stderr), self.launched(), p.stdout.decode("utf-8", "replace"))

    def norm(self, b: bytes) -> str:
        return AGO_RE.sub("was set <N>s ago", b.decode("utf-8", "replace").replace(str(self.root), "<ROOT>"))

    def launched(self) -> list:
        out = []
        for ln in self.launch_log.read_text().splitlines():
            if not ln.startswith("LAUNCH "):
                continue
            ln = ln[len("LAUNCH "):]
            if ln.startswith("-S ") and ln.endswith("/core/scripts/" + FAST):
                out.append("S")
            elif ln.strip().endswith("/core/scripts/" + OLD):
                out.append("P")
            else:
                out.append(ln.strip())
        return out

    def snapshot(self) -> dict:
        snap = {}
        for p in self.root.rglob("*"):
            if p.is_symlink() or not p.is_file():
                continue
            rel = p.relative_to(self.root).as_posix()
            if rel.startswith(("core/.pycache/", "core/scripts/")) or "__pycache__" in rel:
                continue
            # The unchanged hook imports hook_helpers, which opens its self-destruct log at import; the fast path does not import it.
            # An EMPTY log is that import, not an effect of the hook under test ().
            if rel == "core/logs/hook-watchdog.log" and not p.stat().st_size:
                continue
            snap[rel] = (p.stat().st_mtime_ns, p.read_bytes())
        return snap

    def norm_file(self, rel: str, data: bytes):
        text = data.decode("utf-8", "replace").replace(str(self.root), "<ROOT>")
        if f"/{bif.DIRNAME}/" in rel:
            try:
                w = json.loads(text)
                return {"span": round(w["expires"] - w["start"], 3), "fresh": abs(w["start"] - time.time()) < 60}
            except Exception:
                return text
        if rel.startswith("core/logs/"):
            text = AGO_RE.sub("was set <N>s ago", TS_RE.sub("<TS>", text))
        return text

    def diff(self, before: dict, after: dict) -> dict:
        fx = {}
        for rel, (mt, data) in after.items():
            b = before.get(rel)
            if b is None:
                fx[rel] = ("new", self.norm_file(rel, data))
            elif b[1] != data:
                fx[rel] = ("changed", self.norm_file(rel, data))
            elif b[0] != mt:
                fx[rel] = ("touched", None)
        for rel in before:
            if rel not in after:
                fx[rel] = ("removed", None)
        return fx

    def wait_for(self, rel: str, seconds: float) -> None:
        end = time.time() + seconds
        while time.time() < end and not (self.root / rel).exists():
            time.sleep(0.05)


def expected_prefix(st: Stage, sid: str = SID_A, agent: str = AGENT, body: bool = False, goal: str | None = None) -> str:
    """The text bash-agent-inject must put before a command, built from first principles. Windows has two spellings of the root in it: MSYS bash
    looks a program up only in the /c/ form, and a path handed to a Windows program has to be in the C:/ form."""
    root = st.root.as_posix()
    on_path = "/" + root[0].lower() + root[2:] if os.name == "nt" else root
    s = f'export PATH="{on_path}/core/scripts/.python-shim:$PATH"; export MIND_AGENT={agent}; '
    if body:
        s += f'export BODY_WM_PATH="{root}/agents/{agent}/sessions/{sid}/working-memory.yaml"; export BODY_ROLE=worker; '
    if goal:
        s += f"export MIND_GOAL_ID={goal}; "
    return s + f"export MIND_SID={sid};"


def updated_input(out: str) -> dict:
    return json.loads(out)["hookSpecificOutput"]["updatedInput"]


# =============================================================================================================================
# the corpus
# =============================================================================================================================

@dataclass
class Scn:
    name: str
    command: object = "echo hi"                       # str, or callable(stage) -> str
    extra: dict = field(default_factory=dict)         # more keys in tool_input
    sid: str = SID_A
    prepare: object = None                            # callable(stage) -> None, after the base tree
    doc: object = None                                # callable(stage, scn, command) -> bytes
    env: dict = field(default_factory=dict)
    served: bool = True                               # the new wrapper answers without the unchanged hook
    launches: object = None                           # overrides the interpreter launches expected of the new wrapper
    expect: object = None                             # callable(stage, run, fx) -> list of problems (the new wrapper's run)
    tick: object = None                               # True: a heartbeat tick must fire; False: none may; None: not looked at
    args: tuple = ()                                  # arguments for the wrapper itself
    link: bool = False                                # start the wrapper through a symlink to the project root


def default_doc(st: Stage, s: Scn, command) -> bytes:
    return compact(envelope(s.sid, command, s.extra))


def ascii_doc(st: Stage, s: Scn, command) -> bytes:
    """The payload with every non-ASCII character escaped: the one way to write a lone surrogate into a JSON document."""
    return json.dumps(envelope(s.sid, command, s.extra), separators=(",", ":")).encode("ascii")


def _worker(st: Stage) -> None:
    st.fork_wm()
    st.carrier()
    st.stamp(SID_A, 100)


def _worker_ckpt(age: float, goal: str = "g-12-34", tz_offset: int = 0):
    def go(st: Stage) -> None:
        _worker(st)
        st.checkpoint("session", goal, age, tz_offset)
    return go


def _reducer_ckpt(age: float, goal: str = "g-12-34", stamped=SID_A):
    """The agent-wide checkpoint, stamped with the writing session as init stamps it (); stamped=None writes it unstamped."""
    return lambda st: st.checkpoint("agent", goal, age, stamped=stamped)


def _agent_stamp(value):
    """An agent-wide checkpoint whose session_id is exactly this value, whatever its type or padding ()."""
    def go(st: Stage) -> None:
        stamp = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(st.t0 - 60))
        st.put(st.asd() / "iteration-checkpoint.json", json.dumps({"goal_id": "g-12-34", "selected_at": stamp, "session_id": value}))
    return go


def _raw_ckpt(goal="g-12-34", selected=None, age: float = 60):
    """A worker whose checkpoint holds exactly these values. `selected` may be a function of the fresh stamp, to pad or reshape it."""
    def go(st: Stage) -> None:
        _worker(st)
        stamp = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(st.t0 - age))
        st.put(st.sdir() / "iteration-checkpoint.json",
               json.dumps({"goal_id": goal, "selected_at": stamp if selected is None else selected(stamp) if callable(selected) else selected}))
    return go


def _landed(mode: str):
    def go(st: Stage) -> None:
        st.bind(SID_A, mode=mode)
        st.fork_wm()
        st.carrier()
        st.checkpoint("session", "g-12-34", 60)
    return go


def _all(*fs):
    def go(st: Stage) -> None:
        for f in fs:
            f(st)
    return go


def _binding_text(**over) -> str:
    base = {"session_id": SID_A, "agent": AGENT, "mode": "autonomous", "started_at": "'2026-10-19T10:00:00'", "started_by": "claude-code"}
    base.update(over)
    return "".join(f"{k}: {v}\n" if v != "" else f"{k}:\n" for k, v in base.items() if v is not None)


def _with_binding(text: str):
    return lambda st: st.bind(SID_A, text=text)


def _yes_agent(st: Stage) -> None:
    """An agent dir named like a YAML boolean, whose flat binding quotes the name (so YAML reads it as text): only the name test hands it over."""
    st.agent_conf("yes")
    st.bind(SID_YES, agent="yes", text=_binding_text(session_id=SID_YES, agent="'yes'"))


def _symlinked_agent(st: Stage) -> None:
    """agents/alpha is a symlink to a real directory kept elsewhere under the root."""
    real = st.root / "agents_real"
    real.mkdir(exist_ok=True)
    shutil.move(str(st.root / "agents" / AGENT), str(real / AGENT))
    (st.root / "agents" / AGENT).symlink_to(real / AGENT, target_is_directory=True)


def _symlinked_binding(st: Stage) -> None:
    """The session's binding.yaml is a symlink to a regular file kept elsewhere under the root."""
    b = st.sdir() / "binding.yaml"
    real = st.root / "agents_real" / "binding-real.yaml"
    real.parent.mkdir(exist_ok=True)
    shutil.move(str(b), str(real))
    b.symlink_to(real)


def _expect_prefix(**kw):
    def go(st: Stage, run: Run, fx: dict) -> list:
        ui = updated_input(run.raw)
        want = expected_prefix(st, **kw) + " "
        return [] if ui["command"].startswith(want) else [f"command starts {ui['command'][:len(want) + 20]!r}, wanted {want!r}"]
    return go


def _expect_no_output(st: Stage, run: Run, fx: dict) -> list:
    return [] if run.out == "" else [f"stdout {run.out[:100]!r}, wanted none"]


def _expect_in(*needles):
    def go(st: Stage, run: Run, fx: dict) -> list:
        return [f"{n!r} not in stdout" for n in needles if n not in run.out]
    return go


def _expect_denied(name: str, at: int):
    """expect: the call is refused for naming another session in `name`, at character `at`, and the refusal changed no file ()."""
    def go(st: Stage, run: Run, fx: dict) -> list:
        h = json.loads(run.out)["hookSpecificOutput"]
        reason = h.get("permissionDecisionReason") or ""
        problems = [] if h.get("permissionDecision") == "deny" else [f"decision {h.get('permissionDecision')!r}, wanted deny"]
        problems += [f"{n!r} not in the reason {reason[:160]!r}" for n in (f"export {name}=", f"at character {at})", "g-353-13570") if n not in reason]
        return problems + ([f"a refused call changed files: {sorted(fx)[:6]}"] if fx else [])
    return go


def _window_for(sid: str, command_fn):
    """expect: the window of the command that will RUN exists for the session, and it is fresh."""
    def go(st: Stage, run: Run, fx: dict) -> list:
        ran = command_fn(st, run)
        key = bif.command_key(ran)
        rel = f"agents/{AGENT}/sessions/{sid}/{bif.DIRNAME}/{key}"
        return [] if rel in fx and fx[rel][1] and fx[rel][1].get("fresh") else [f"no fresh window {key} (effects: {sorted(fx)[:6]})"]
    return go


def _ran(st: Stage, run: Run) -> str:
    return updated_input(run.raw)["command"]


def _checks(*fs):
    def go(st: Stage, run: Run, fx: dict) -> list:
        return [p for f in fs for p in f(st, run, fx)]
    return go


def _from_subagent(sub_id):
    """doc: the call as a subagent's. The harness names it in agent_id, beside its parent's session id."""
    return lambda st, s, c: compact({**envelope(s.sid, c, s.extra), "agent_id": sub_id, "agent_type": "general-purpose"})


def _names_no_subagent(st: Stage, run: Run, fx: dict) -> list:
    return ["MIND_SUBAGENT_ID in the answer"] if "MIND_SUBAGENT_ID" in run.out else []


def _prefixed_command(st: Stage) -> str:
    return expected_prefix(st) + " ls -la"


BIG = "x" * 200_000
CMD_ODD = 'echo "é \\ \\n" && printf \'%s\\n\' "ü"\tx\nls | wc -l'
BINDING_HAND_OVERS = {
    "a comment line": f"# a comment\n{_binding_text()}",
    "a double-quoted agent": _binding_text(agent='"alpha"'),
    "a nested block": _binding_text() + "meta:\n  k: v\n",
    "a list": _binding_text() + "- a\n",
    "windows line endings": _binding_text().replace("\n", "\r\n"),
    "a byte order mark": "\ufeff" + _binding_text(),
    "more than sixteen lines": _binding_text() + "".join(f"extra_{c}: v\n" for c in "abcdefghijkl"),
    "a duplicated mode": _binding_text() + "mode: reader\n",
    "a duplicated agent": _binding_text() + f"agent: {AGENT}\n",
    "a date as a plain value": _binding_text(started_at="2026-10-19"),
    "a date that is not one": _binding_text(started_at="2026-13-45"),
    "a time as a plain value": _binding_text(started_at="2026-10-19T10:00:00"),
    "a number as a plain value": _binding_text(started_by="12345"),
    "a key with a digit": _binding_text() + "key2: v\n",
    "a flow mapping": "{session_id: x}\n",
    "an empty file": "",
    "another session id": _binding_text(session_id=SID_B),
    "another agent": _binding_text(agent="bravo"),
    "a missing agent line": _binding_text(agent=None),
    "an unclosed quote": _binding_text(started_at="'2026-10-19T10:00:00"),
    "a tab after the colon": _binding_text().replace("agent: ", "agent:\t", 1),
    "a value with a space": _binding_text(started_by="claude code"),
    "a boolean word as a plain mode": _binding_text(mode="yes"),
    "a null word as a plain value": _binding_text(started_by="Null"),
}

SCENARIOS = [
    # ---- served: the roles ----
    Scn("a bound session, nothing else", expect=_expect_prefix()),
    Scn("a reducer, fresh agent-wide checkpoint", prepare=_reducer_ckpt(60), expect=_expect_prefix(goal="g-12-34")),
    Scn("a reducer, checkpoint 5 h 50 min old", prepare=_reducer_ckpt(5 * 3600 + 3000), expect=_expect_prefix(goal="g-12-34")),
    Scn("a reducer, checkpoint 6 h 10 min old", prepare=_reducer_ckpt(6 * 3600 + 600), expect=_expect_prefix()),
    Scn("a reducer, checkpoint dated 1 h ahead", prepare=_reducer_ckpt(-3600), expect=_expect_prefix(goal="g-12-34")),
    # ---- served: whose anchor the agent-wide checkpoint is () ----
    Scn("a reducer, checkpoint stamped by a sibling session", prepare=_reducer_ckpt(60, stamped=SID_B), expect=_expect_prefix()),
    Scn("a reducer, checkpoint with no session stamp", prepare=_reducer_ckpt(60, stamped=None), expect=_expect_prefix()),
    Scn("a reducer, checkpoint whose session stamp is empty", prepare=_agent_stamp(""), expect=_expect_prefix()),
    Scn("a reducer, checkpoint whose session stamp is padded", prepare=_agent_stamp(f" {SID_A}\n"), expect=_expect_prefix(goal="g-12-34")),
    Scn("a reducer, checkpoint whose session stamp is a number", prepare=_agent_stamp(12345), served=False, expect=_expect_prefix()),
    Scn("a worker, its own checkpoint stamped by a sibling session",
        prepare=_all(_worker, lambda st: st.checkpoint("session", "g-12-34", 60, stamped=SID_B)), expect=_expect_prefix(body=True, goal="g-12-34")),
    Scn("a worker, fresh checkpoint", prepare=_worker_ckpt(60), expect=_expect_prefix(body=True, goal="g-12-34")),
    Scn("a worker, checkpoint 5 h 50 min old", prepare=_worker_ckpt(5 * 3600 + 3000), expect=_expect_prefix(body=True, goal="g-12-34")),
    Scn("a worker, checkpoint 6 h 10 min old", prepare=_worker_ckpt(6 * 3600 + 600), expect=_expect_prefix(body=True)),
    Scn("a worker, no checkpoint", prepare=_worker, expect=_expect_prefix(body=True)),
    Scn("a worker, the agent-wide checkpoint is not its own", prepare=_all(_worker, _reducer_ckpt(60, "g-99-99")), expect=_expect_prefix(body=True)),
    Scn("a worker, checkpoint stamp written in a zone 5 h 30 min ahead", prepare=_worker_ckpt(60, tz_offset=19800), env={"TZ": "Asia/Kolkata"},
        expect=_expect_prefix(body=True, goal="g-12-34")),
    Scn("a worker, checkpoint stamp 7 h old in a zone 5 h 30 min ahead", prepare=_worker_ckpt(7 * 3600, tz_offset=19800), env={"TZ": "Asia/Kolkata"},
        expect=_expect_prefix(body=True)),
    Scn("a checkpoint with a goal id the shell must not see", prepare=_all(_worker, lambda st: st.checkpoint("session", "g-1;rm -rf x", 60)),
        expect=_expect_prefix(body=True)),
    Scn("a checkpoint whose goal id is 65 characters", prepare=_all(_worker, lambda st: st.checkpoint("session", "g" * 65, 60)),
        expect=_expect_prefix(body=True)),
    Scn("a checkpoint that is not json", prepare=_all(_worker, lambda st: st.put(st.sdir() / "iteration-checkpoint.json", "{not json")),
        expect=_expect_prefix(body=True)),
    Scn("a checkpoint that is a list", prepare=_all(_worker, lambda st: st.put(st.sdir() / "iteration-checkpoint.json", "[1, 2]")),
        expect=_expect_prefix(body=True)),
    Scn("a checkpoint that is not utf-8", prepare=_all(_worker, lambda st: (st.sdir() / "iteration-checkpoint.json").write_bytes(b"\xff\xfe{}")),
        expect=_expect_prefix(body=True)),
    Scn("a checkpoint whose goal id is padded with spaces and a newline", prepare=_raw_ckpt(goal="  g-12-34\n "), expect=_expect_prefix(body=True, goal="g-12-34")),
    Scn("a checkpoint whose selected_at is padded", prepare=_raw_ckpt(selected=lambda s: f"\t{s} \n"), expect=_expect_prefix(body=True, goal="g-12-34")),
    Scn("a checkpoint whose goal id is exactly 64 characters", prepare=_raw_ckpt(goal="g" * 64), expect=_expect_prefix(body=True, goal="g" * 64)),
    Scn("a checkpoint whose goal id is empty", prepare=_raw_ckpt(goal=""), expect=_expect_prefix(body=True)),
    Scn("a checkpoint whose goal id is false", prepare=_raw_ckpt(goal=False), expect=_expect_prefix(body=True)),
    Scn("a checkpoint whose goal id and selected_at are null",
        prepare=_all(_worker, lambda st: st.put(st.sdir() / "iteration-checkpoint.json", '{"goal_id": null, "selected_at": null}')),
        expect=_expect_prefix(body=True)),
    Scn("a checkpoint whose goal id has a non-ASCII letter", prepare=_raw_ckpt(goal="gé-1"), expect=_expect_prefix(body=True)),
    Scn("a checkpoint whose goal id is a number", prepare=_raw_ckpt(goal=12345), served=False),
    Scn("a checkpoint whose goal id is a list", prepare=_raw_ckpt(goal=["g-1"]), served=False),
    Scn("a checkpoint whose selected_at is a number", prepare=_raw_ckpt(selected=12345), served=False),
    Scn("a checkpoint whose selected_at is lower-case t", prepare=_raw_ckpt(selected=lambda s: s.replace("T", "t")), served=False),
    Scn("a landed worker (reader)", prepare=_landed("reader"), expect=_expect_prefix()),
    Scn("a landed worker (assistant)", prepare=_landed("assistant"), expect=_expect_prefix()),
    Scn("a session in reader mode that never forked", prepare=lambda st: st.bind(SID_A, mode="reader"), expect=_expect_prefix()),
    Scn("a worker session of agent bravo", sid=SID_C,
        prepare=lambda st: (st.put(st.sdir(SID_C, "bravo") / "working-memory.yaml", "x: 1\n"),
                            st.put(st.asd("bravo") / f"body-heartbeat-{SID_C}.json", "{}"),
                            st.put(st.root / "core" / "logs" / "heartbeat-hook" / SID_C, "", 100)),
        expect=lambda st, run, fx: [] if updated_input(run.raw)["command"].startswith(expected_prefix(st, SID_C, "bravo", body=True) + " ") else ["bravo prefix"]),
    # ---- served: the pieces around the command ----
    Scn("description, timeout and run_in_background", extra={"timeout": 5000, "run_in_background": True}, expect=_expect_prefix()),
    Scn("a float timeout", extra={"timeout": 2.5}),
    Scn("a null timeout", extra={"timeout": None}),
    Scn("a string timeout", extra={"timeout": "5000"}),
    Scn("a zero timeout and a false background flag", extra={"timeout": 0, "run_in_background": False}),
    Scn("an empty description", extra={"description": ""}),
    Scn("a description with quotes, a surrogate pair and a lone surrogate", extra={"description": 'q" \\ \U0001F600 \ud800 é'}, doc=ascii_doc),
    Scn("no description at all", doc=lambda st, s, c: compact({"session_id": s.sid, "tool_input": {"command": c}})),
    Scn("a list timeout goes to the unchanged hook", extra={"timeout": [1]}, served=False),
    Scn("an object description goes to the unchanged hook", extra={"description": {"a": 1}}, served=False),
    Scn("an empty command", command="", expect=_expect_prefix()),
    Scn("a command of spaces", command="   "),
    Scn("a command with quotes, a tab, a newline and non-ASCII", command=CMD_ODD, expect=_expect_prefix()),
    Scn("a command of 200 KB", command=BIG),
    Scn("a command already carrying the prefix", command=_prefixed_command, expect=_checks(_expect_no_output, _window_for(SID_A, lambda st, run: _prefixed_command(st)))),
    # ---- a pasted prefix naming another session (): handed over, and the unchanged hook refuses it ----
    Scn("a pasted prefix whose MIND_SID is mistyped is refused", served=False,
        command=lambda st: expected_prefix(st, sid=SID_A[:-1] + "b") + " ls -la", expect=_expect_denied("MIND_SID", 36)),
    Scn("the exact prefix and then another session's MIND_SID is refused", served=False,
        command=lambda st: expected_prefix(st) + f" export MIND_SID={SID_B}; ls -la", expect=_expect_denied("MIND_SID", 1)),
    Scn("a worker's pasted prefix whose BODY_WM_PATH names another session is refused", served=False, prepare=_worker,
        command=lambda st: expected_prefix(st, body=True).replace(f"/sessions/{SID_A}/", f"/sessions/{SID_A[:-1]}b/") + " ls -la",
        expect=_expect_denied("BODY_WM_PATH", 36)),
    Scn("MIND_SID= inside a quoted argument is handed over and prefixed", served=False,
        command="grep -c 'export MIND_SID=' core/scripts/bash-agent-inject.py", expect=_expect_prefix()),
    Scn("a head export of MIND_SID from a variable is handed over and prefixed", served=False,
        command='export MIND_SID="$MIND_SID"; ls -la', expect=_expect_prefix()),
    Scn("a command that names a session path", command=f"ls agents/{AGENT}/sessions/{SID_A}/ && cat agents/{AGENT}/session/agent-state"),
    Scn("a redirect into a path under agents/", command=f"echo x > agents/{AGENT}/session/y 2>&1; mkdir -p agents/{AGENT}/session/z"),
    Scn("a redirect into sessions/ of a bare agent name", command=f"echo x > {AGENT}/sessions/y"),
    Scn("pretty-printed json", doc=lambda st, s, c: spaced(envelope(s.sid, c, s.extra))),
    Scn("keys in another order", doc=lambda st, s, c: compact({"tool_input": {"description": "d", "command": c}, "session_id": s.sid})),
    Scn("a session id written with escapes", doc=lambda st, s, c: compact(envelope(s.sid, c)).replace(
        b'"session_id":"aaaaaaaa', b'"session_id":"\\u0061aaaaaaa', 1)),
    Scn("a command written with escapes", doc=lambda st, s, c: b'{"session_id":"%s","tool_input":{"command":"echo \\u00e9\\ud83d\\ude00 \\/ \\"q\\""}}' % s.sid.encode()),
    Scn("invalid utf-8 in the command", doc=lambda st, s, c: b'{"session_id":"%s","tool_input":{"command":"echo \xff\xfe"}}' % s.sid.encode()),
    # ---- served: windows and clocks ----
    Scn("an expired window of another command is dropped, a live one kept",
        prepare=lambda st: (st.window(SID_A, "0" * 20, 900, -300), st.window(SID_A, "1" * 20, 5, 600), st.window(SID_B, "2" * 20, 900, -300)),
        expect=_window_for(SID_A, _ran)),
    Scn("a corrupt window file stays, an old one goes",
        prepare=lambda st: (st.put(st.sdir() / bif.DIRNAME / ("a" * 20), "{half", 5), st.put(st.sdir() / bif.DIRNAME / ("b" * 20), "{half", 5000))),
    Scn("a window directory holding a directory",
        prepare=lambda st: (st.sdir() / bif.DIRNAME / "sub").mkdir(parents=True)),
    Scn("a long timeout is capped", extra={"timeout": 99_999_999}),
    Scn("BASH_MAX_TIMEOUT_MS and BASH_DEFAULT_TIMEOUT_MS", extra={"timeout": "x"}, env={"BASH_MAX_TIMEOUT_MS": "7000", "BASH_DEFAULT_TIMEOUT_MS": "3000"}),
    Scn("garbage timeout limits", extra={"timeout": "x"}, env={"BASH_MAX_TIMEOUT_MS": "abc", "BASH_DEFAULT_TIMEOUT_MS": "-5"}),
    Scn("an infinite timeout limit", extra={"timeout": 1}, env={"BASH_MAX_TIMEOUT_MS": "inf"}),
    Scn("a memo from an earlier call is rewritten", prepare=lambda st: st.put(st.root / "core" / "logs" / "bash-inject-resolved" / SID_A, "alpha", 3000)),
    # ---- served: bindings and directories ----
    Scn("a binding with an unquoted mode and a quoted time", prepare=_with_binding(_binding_text(mode="autonomous"))),
    Scn("a binding with an empty mode", prepare=_with_binding(_binding_text(mode="")), expect=_expect_prefix()),
    Scn("a binding with no trailing newline", prepare=_with_binding(_binding_text().rstrip("\n"))),
    Scn("a binding with blank lines", prepare=_with_binding("\n" + _binding_text().replace("mode", "\nmode"))),
    Scn("a binding with a quoted session id and agent", prepare=_with_binding(_binding_text(session_id=f"'{SID_A}'", agent="'alpha'"))),
    Scn("a binding with a quoted boolean word", prepare=_with_binding(_binding_text(started_by="'yes'"))),
    Scn("dirs the resolver does not count hold bindings for this session",
        prepare=lambda st: [st.bind(SID_A, agent=a) for a in ("world", "a.b", ".hidden")] and None),
    Scn("a file and an upper-case dir among the agents",
        prepare=lambda st: (st.put(st.root / "agents" / "readme.txt", "x"), (st.root / "agents" / "Odd Name").mkdir())),
    Scn("an agent dir that is a symlink", prepare=_symlinked_agent),
    Scn("a broken symlink among the agents", prepare=lambda st: (st.root / "agents" / "ghost").symlink_to(st.root / "nowhere")),
    Scn("a binding that is a symlink to a regular file", prepare=_symlinked_binding),
    Scn("a binding and a legacy file naming another agent", prepare=lambda st: (st.root / f".active-agent-{SID_A}").write_text("bravo\n")),
    Scn("MIND_AGENT, MIND_SID and PROJECT_ROOT inherited from the shell",
        env={"MIND_AGENT": "bravo", "MIND_SID": "zzz", "PROJECT_ROOT": "/nonexistent", "CLAUDE_PROJECT_DIR": "/nonexistent"}),
    Scn("the project reached through a symlink", link=True),
    Scn("a worker, the project reached through a symlink", prepare=_worker_ckpt(60), link=True),
    Scn("stop-requested is a directory", prepare=lambda st: (st.asd() / "stop-requested").mkdir()),
    Scn("the heartbeat carrier is a directory", prepare=lambda st: (st.fork_wm(), (st.asd() / f"body-heartbeat-{SID_A}.json").mkdir())),
    Scn("a quoted reader mode with a stop pending",
        prepare=_all(_with_binding(_binding_text(mode="'reader'")), lambda st: st.put(st.asd() / "stop-requested", "", 30))),
    # ---- handed over: the unchanged hook decides ----
    *[Scn(f"binding: {name}", prepare=_with_binding(text), served=False) for name, text in BINDING_HAND_OVERS.items()],
    Scn("a session id that is not a uuid", sid=SID_PLAIN, prepare=lambda st: st.bind(SID_PLAIN), served=False),
    Scn("a session with no binding", sid=SID_UNBOUND, served=False),
    Scn("a session with no binding and its own MIND_AGENT", sid=SID_UNBOUND, command="MIND_AGENT=bravo ls", served=False),
    Scn("a session with no binding but a memo", sid=SID_UNBOUND, served=False,
        prepare=lambda st: st.put(st.root / "core" / "logs" / "bash-inject-resolved" / SID_UNBOUND, "bravo")),
    Scn("a legacy binding file", sid=SID_LEGACY, served=False,
        prepare=lambda st: (st.root / f".active-agent-{SID_LEGACY}").write_text("alpha\n")),
    Scn("two agents hold a binding for the session", served=False,
        prepare=lambda st: st.bind(SID_A, agent="bravo")),
    Scn("a binding whose agent dir has no local-paths.conf", served=False, prepare=lambda st: (st.asd().parent / "local-paths.conf").unlink()),
    Scn("local-paths.conf is a directory", served=False,
        prepare=lambda st: ((st.asd().parent / "local-paths.conf").unlink(), (st.asd().parent / "local-paths.conf").mkdir())),
    Scn("running-session-id is a directory", served=False, prepare=lambda st: (st.carrier(), (st.asd() / "running-session-id").mkdir())),
    Scn("an agent named like a yaml boolean", sid=SID_YES, prepare=_yes_agent, served=False),
    Scn("a session with no id", sid="", served=False),
    *[Scn(f"F4 gate: {cmd}", command=cmd, served=False, expect=_expect_in("Bash cruft gate (F4)") if deny else None)
      for cmd, deny in (("mkdir -p alpha/session/x", True), ("echo x > alpha/session/y", True), ("echo x >alpha/session/y", True),
                        ("mkdir bravo/session", True), ("echo x >> bravo/session/log", True), ("echo \"> alpha/session/x\"", False),
                        ("grep -F alpha/session notes.txt", False), ("ls alpha/session", False))],
    # ---- handed over: ticks and stops ----
    Scn("a worker whose tick is due (no stamp)", prepare=lambda st: (st.fork_wm(), st.carrier()), served=False, tick=True,
        expect=lambda st, run, fx: [] if "core/logs/heartbeat-hook/" + SID_A in fx else ["no tick stamp"]),
    Scn("a worker whose tick is due (stamp 700 s old)", prepare=lambda st: (st.fork_wm(), st.carrier(), st.stamp(SID_A, 700)), served=False, tick=True),
    Scn("a worker whose tick is not due (stamp 100 s old)", prepare=_worker, tick=False),
    Scn("a reducer whose tick is due", served=False, tick=True,
        prepare=lambda st: (st.carrier(), st.put(st.asd() / "running-session-id", SID_A), st.stamp(SID_A, 700, reducer=True))),
    Scn("a reducer whose tick is not due", tick=False,
        prepare=lambda st: (st.carrier(), st.put(st.asd() / "running-session-id", SID_A), st.stamp(SID_A, 100, reducer=True))),
    Scn("a reducer holding another reducer's id: a body tick", served=False, tick=True,
        prepare=lambda st: (st.carrier(), st.put(st.asd() / "running-session-id", SID_B), st.stamp(SID_A, 700))),
    Scn("a running-session-id that is not utf-8: no tick", tick=False,
        prepare=lambda st: (st.carrier(), (st.asd() / "running-session-id").write_bytes(b"\xff\xfe"))),
    Scn("a tick under pytest is suppressed", prepare=lambda st: (st.fork_wm(), st.carrier()), env={"PYTEST_CURRENT_TEST": "t (call)"}, tick=False),
    Scn("a tick under pytest with the opt-in", prepare=lambda st: (st.fork_wm(), st.carrier()), served=False, tick=True,
        env={"PYTEST_CURRENT_TEST": "t (call)", "MIND_DIARY_SHARED_TICK_TEST": "1"}),
    Scn("a landed worker never ticks", prepare=lambda st: (_landed("reader")(st)), tick=False),
    Scn("a session with no carrier never ticks", prepare=lambda st: st.fork_wm(), tick=False),
    Scn("a stop is pending for a reducer", served=False, prepare=lambda st: st.put(st.asd() / "stop-requested", "", 30),
        expect=_expect_in("[stop-pending]")),
    Scn("a stop is pending and stop-loop is set", served=False,
        prepare=lambda st: (st.put(st.asd() / "stop-requested", "", 30), st.put(st.asd() / "stop-loop", ""))),
    Scn("a stop is pending for a worker", prepare=_all(_worker, lambda st: st.put(st.asd() / "stop-requested", "", 30)),
        expect=_expect_prefix(body=True)),
    Scn("a stop is pending for a session in reader mode", prepare=_all(lambda st: st.bind(SID_A, mode="reader"),
                                                                       lambda st: st.put(st.asd() / "stop-requested", "", 30))),
    Scn("a stop is pending for a session in assistant mode", prepare=_all(lambda st: st.bind(SID_A, mode="assistant"),
                                                                          lambda st: st.put(st.asd() / "stop-requested", "", 30))),
    Scn("a stop was already announced a moment ago", served=False,
        prepare=_all(lambda st: st.put(st.asd() / "stop-requested", "", 30), lambda st: st.put(st.root / "core" / "logs" / "stop-surface-hook" / SID_A, "", 5))),
    # ---- handed over: payloads the unchanged hook alone reads ----
    Scn("an empty payload", doc=lambda st, s, c: b"", served=False),
    Scn("a payload of whitespace", doc=lambda st, s, c: b" \n\t ", served=False),
    Scn("a payload of null", doc=lambda st, s, c: b"null", served=False),
    Scn("a payload that is a list", doc=lambda st, s, c: b"[1,2]", served=False),
    Scn("a payload that is not json", doc=lambda st, s, c: b"session_id: x", served=False),
    Scn("a payload cut off after its first keys", doc=lambda st, s, c: ('{"session_id":"%s","tool_input":{"command":"ls"' % s.sid).encode(), served=False),
    Scn("a payload with trailing text", doc=lambda st, s, c: compact(envelope(s.sid, c)) + b" x", served=False),
    Scn("a payload with a byte order mark", doc=lambda st, s, c: b"\xef\xbb\xbf" + compact(envelope(s.sid, c)), served=False),
    Scn("a payload nested 100000 deep", doc=lambda st, s, c: b"[" * 100_000 + b"]" * 100_000, served=False),
    Scn("a numeric session id", doc=lambda st, s, c: b'{"session_id":123,"tool_input":{"command":"ls"}}', served=False),
    Scn("a tool_input that is a list", doc=lambda st, s, c: b'{"session_id":"%s","tool_input":["ls"]}' % s.sid.encode(), served=False),
    Scn("a command that is a number", doc=lambda st, s, c: b'{"session_id":"%s","tool_input":{"command":5}}' % s.sid.encode(), served=False),
    Scn("a command that is null", doc=lambda st, s, c: b'{"session_id":"%s","tool_input":{"command":null}}' % s.sid.encode(), expect=_expect_prefix()),
    Scn("a document with no tool_input", doc=lambda st, s, c: b'{"session_id":"%s"}' % s.sid.encode(), expect=_expect_prefix()),
    Scn("a payload with NaN and a repeated key", doc=lambda st, s, c: b'{"session_id":"%s","x":NaN,"tool_input":{"command":"a","command":"b"}}' % s.sid.encode()),
    # ---- served: a subagent's call (): the payload's agent_id becomes MIND_SUBAGENT_ID ----
    Scn("a subagent's call names its agent id", doc=_from_subagent("a1b2c3d4"),
        expect=_expect_in(f"export MIND_SUBAGENT_ID=a1b2c3d4; export MIND_SID={SID_A};")),
    Scn("a subagent of a worker that holds a goal", prepare=_worker_ckpt(60), doc=_from_subagent("a1b2c3d4"),
        expect=_expect_in(f"export BODY_ROLE=worker; export MIND_GOAL_ID=g-12-34; export MIND_SUBAGENT_ID=a1b2c3d4; export MIND_SID={SID_A};")),
    Scn("a subagent id of 64 characters, of every kind it may hold", doc=_from_subagent("Az09._-" + "x" * 57),
        expect=_expect_in("export MIND_SUBAGENT_ID=Az09._-" + "x" * 57 + "; ")),
    *[Scn(f"a subagent id left out: {name}", doc=_from_subagent(sub_id), expect=_checks(_expect_prefix(), _names_no_subagent)) for name, sub_id in (
        ("the shell must not see it", "a;rm -rf x"), ("65 characters", "x" * 65), ("empty", ""), ("a letter outside ASCII", "a\xe91"),
        ("a newline at its end", "a1b2\n"), ("null", None), ("a number", 12345), ("a list", ["a1b2"]), ("true", True))],
    Scn("a subagent's command already carrying its prefix", doc=_from_subagent("a1b2c3d4"), command=lambda st: _prefixed_command(st).replace(
        "export MIND_SID=", "export MIND_SUBAGENT_ID=a1b2c3d4; export MIND_SID="), expect=_expect_no_output),
    Scn("a subagent's command carrying its parent's prefix", served=False, doc=_from_subagent("a1b2c3d4"), command=_prefixed_command),
    # ---- the wrapper's own switches ----
    Scn("--full runs only the unchanged hook", served=False, launches=["P"], args=("--full",)),
]
IDS = [s.name for s in SCENARIOS]
assert len(set(IDS)) == len(IDS), [n for n in IDS if IDS.count(n) > 1]


def observe(st: Stage, s: Scn, mode: str):
    """mode: 'full' = the unchanged path (or the baseline wrapper, when HOOK_BASELINE_REF names one); 'new' = the wrapper as shipped."""
    st.build()
    if s.prepare:
        s.prepare(st)
    command = s.command(st) if callable(s.command) else s.command
    payload = (s.doc or default_doc)(st, s, command)
    st.old_news()
    before = st.snapshot()
    args = s.args or (("--full",) if mode == "full" and not os.environ.get("HOOK_BASELINE_REF") else ())
    run = st.run_hook(payload, args=args, env=s.env, link=s.link)
    if s.tick is True:
        st.wait_for("core/logs/tick.log", 4)
    elif s.tick is False:
        time.sleep(0.3)
    return run, st.diff(before, st.snapshot())


def want_launches(s: Scn) -> list:
    return list(s.launches) if s.launches is not None else (["S"] if s.served else ["S", "P"])


def problems_of(st: Stage, s: Scn, oracle) -> list:
    run, fx = observe(st, s, "new")
    problems = []
    if (run.rc, run.out) != (oracle[0], oracle[1]):
        problems.append(f"{s.name}: answer differs: rc {run.rc}/{oracle[0]}, stdout {run.out[:260]!r} / {oracle[1][:260]!r}")
    if fx != oracle[2]:
        keys = sorted(set(fx) | set(oracle[2]))
        problems.append(f"{s.name}: files differ: " + "; ".join(f"{k}: new {fx.get(k)} / unchanged {oracle[2].get(k)}" for k in keys if fx.get(k) != oracle[2].get(k))[:900])
    if run.launches != want_launches(s):
        problems.append(f"{s.name}: interpreters started {run.launches}, wanted {want_launches(s)} (S = fast file, P = unchanged hook)")
    if s.expect and run.out is not None:
        try:
            problems.extend(f"{s.name}: {m}" for m in s.expect(st, run, fx))
        except Exception as e:  # an expectation that cannot even read the answer is a failure
            problems.append(f"{s.name}: expectation raised {type(e).__name__}: {e}")
    return problems


@pytest.fixture(scope="module")
def base(tmp_path_factory):
    """ONE directory for the whole module: every Stage lives at base/s, one at a time. A call's in-flight window is named for the sha1 of the
    command it will run, and that command holds the project root, so two roots would name the same window differently and the comparison
    would report a difference that is only a path."""
    return tmp_path_factory.mktemp("u13")


def make_stage(base: Path, **kw) -> Stage:
    shutil.rmtree(base / "s", ignore_errors=True)
    return Stage(base, "s", **kw)


class Oracle:
    """What the unchanged path answers for each scenario, asked on first use and kept. An ask builds its own Stage at the one shared path, so
    it must come BEFORE the Stage of the run it is compared with is built."""

    def __init__(self, base: Path):
        self.base = base
        self.cache: dict = {}
        self.byname = {s.name: s for s in SCENARIOS}

    def __getitem__(self, name: str):
        if name not in self.cache:
            st = make_stage(self.base, ref=os.environ.get("HOOK_BASELINE_REF") or None)
            run, fx = observe(st, self.byname[name], "full")
            self.cache[name] = (run.rc, run.out, fx)
        return self.cache[name]


@pytest.fixture(scope="module")
def oracle(base):
    return Oracle(base)


@pytest.mark.parametrize("s", SCENARIOS, ids=IDS)
def test_scenario(base, oracle, s):
    ref = oracle[s.name]
    problems = problems_of(make_stage(base), s, ref)
    assert not problems, problems


def test_the_corpus_serves_most_of_its_scenarios_and_hands_over_the_rest():
    """A corpus that hands everything over would pass AGREEMENT trivially. The shape of what it serves is a number, not a hope."""
    served = sum(1 for s in SCENARIOS if s.served and s.launches is None)
    assert served >= 80 and len(SCENARIOS) - served >= 60, (served, len(SCENARIOS))


# =============================================================================================================================
# the wrapper's switches and its robustness
# =============================================================================================================================

def _run(st: Stage, s: Scn, args=(), env=None):
    st.build()
    if s.prepare:
        s.prepare(st)
    command = s.command(st) if callable(s.command) else s.command
    payload = (s.doc or default_doc)(st, s, command)
    st.old_news()
    before = st.snapshot()
    run = st.run_hook(payload, args=args, env=env or s.env)
    return run, st.diff(before, st.snapshot())


BASIC = Scn("basic", prepare=_worker_ckpt(60))


def test_a_host_that_is_not_linux_takes_the_unchanged_hook_only(base, oracle):
    ref = oracle["a worker, fresh checkpoint"]
    run, fx = _run(make_stage(base), BASIC, env={"OSTYPE": "msys"})
    assert "S" not in run.launches and run.launches[-1] == "P", run.launches    # the unchanged path's own start-up runs a python of its own first on msys
    assert (run.rc, run.out) == (ref[0], ref[1])
    assert fx == ref[2]


def test_a_missing_fast_file_takes_the_unchanged_hook_only(base):
    st = make_stage(base, skip=(FAST,))
    run, fx = _run(st, BASIC)
    assert run.launches == ["P"] and updated_input(run.raw)["command"].startswith(expected_prefix(st, body=True, goal="g-12-34"))


@pytest.mark.parametrize("label,patch", [
    ("a fast file that does not compile", [("import os\nimport sys\n", "import os\nimport sys\ndef (:\n")]),
    ("a fast file that fails at import", [("import os\nimport sys\n", "import os\nimport sys\nimport no_such_module_u13\n")]),
    ("a fast file that fails inside the call", [("    doc = _loads(data.decode(\"utf-8\", \"replace\"))\n", "    raise MemoryError('x')\n    doc = None\n")]),
    ("a fast file that exits 7 after reading nothing", [("def main():\n    if _esc is None:", "def main():\n    sys.exit(7)\n    if _esc is None:")]),
])
def test_a_broken_fast_file_leaves_the_unchanged_answer(base, oracle, label, patch):
    st = make_stage(base, patch={FAST: patch})
    run, fx = _run(st, BASIC)
    ref = oracle["a worker, fresh checkpoint"]
    assert (run.rc, run.out) == (ref[0], ref[1]) and fx == ref[2], label
    # a failure before stdin is read leaves it for the unchanged hook; one inside the call is handed over WITH the payload
    assert run.launches[-1] == "P", run.launches


def test_a_fast_file_without_its_c_modules_exits_3_before_reading_stdin(base):
    st = make_stage(base, patch={FAST: [("    from _json import encode_basestring_ascii as _esc\n", "    raise ImportError('x')\n")]})
    p = subprocess.run([sys.executable, "-S", str(st.root / "core" / "scripts" / FAST)], input=b"x", capture_output=True, timeout=30)
    assert p.returncode == 3 and p.stdout == b""


def test_a_large_payload_is_handed_over_whole(base):
    """Over the pipe's 64 KiB the hand-over writes from a forked child; the unchanged hook must still see every byte (a F4 command, so it is handed over)."""
    s = Scn("big f4", command="mkdir -p alpha/session/" + "y" * 300_000)
    run, fx = _run(make_stage(base), s)
    assert run.launches == ["S", "P"] and "Bash cruft gate (F4)" in run.out and run.rc == 0


# ---- bounded ----

def _held_open(st: Stage, args, payload: bytes, env: dict):
    st.build()
    st.old_news()
    st.launch_log.write_text("")
    out = st.base / "held.out"
    target = (st.root / "core" / "scripts" / HOOK).as_posix()
    with open(out, "wb") as o:
        p = subprocess.Popen([BASH, target, *args], stdin=subprocess.PIPE, stdout=o, stderr=subprocess.DEVNULL, env=st.env(env), cwd=str(st.root))
        t0 = time.monotonic()
        try:
            p.stdin.write(payload)
            p.stdin.flush()
            rc = p.wait(timeout=HOLD + 25)
        finally:
            elapsed = time.monotonic() - t0
            try:
                p.stdin.close()
            except Exception:
                pass
            if p.poll() is None:
                p.kill()
    return rc, elapsed, out.read_bytes(), st.norm_file("core/logs/hook-stdin-timeouts.jsonl", (st.root / "core/logs/hook-stdin-timeouts.jsonl").read_bytes()) \
        if (st.root / "core/logs/hook-stdin-timeouts.jsonl").exists() else None


@pytest.mark.parametrize("label,payload", [
    ("a whole document, stdin held open", lambda: compact(envelope(SID_A, "echo hi"))),
    ("a document cut off after its first keys", lambda: ('{"session_id":"%s","tool_input":{"command":"ls"' % SID_A).encode()),
    ("nothing at all", lambda: b""),
])
def test_a_stdin_that_never_reaches_eof_ends_at_the_bound_with_the_unchanged_hooks_log_line(base, label, payload):
    st = make_stage(base)
    env = {"HOOK_STDIN_TIMEOUT_S": str(HOLD)}
    new = _held_open(st, (), payload(), env)
    full = _held_open(st, ("--full",), payload(), env)
    assert new[0] == 0 and new[2] == b"" and HOLD - 0.2 <= new[1] < HOLD + 6, (label, new)
    assert full[0] == 0 and full[2] == b"", (label, full)
    assert new[3] is not None and new[3] == full[3], (label, new[3], full[3])
    assert '"reason": "stdin_no_eof_within_bound"' in new[3] and '"timeout_s": 1.0' in new[3]


def test_a_named_log_takes_the_trip_line_on_both_paths(base):
    """HOOK_STDIN_TIMEOUT_LOG names the trip log for every writer, as in _hook_stdin.sh, so a test can keep it out of the checkout ()."""
    st = make_stage(base)
    named = st.base / "named-hook-stdin-timeouts.jsonl"
    env = {"HOOK_STDIN_TIMEOUT_S": str(HOLD), "HOOK_STDIN_TIMEOUT_LOG": named.as_posix()}
    for args in ((), ("--full",)):
        if named.exists():
            named.unlink()
        rc, _elapsed, out, default_log = _held_open(st, args, b"", env)
        assert rc == 0 and out == b"" and default_log is None, (args, default_log)
        lines = named.read_text(encoding="utf-8").splitlines() if named.exists() else []
        assert len(lines) == 1 and '"reason": "stdin_no_eof_within_bound"' in lines[0], (args, lines)


def test_a_bound_the_hook_cannot_parse_falls_back_to_eight_seconds(base):
    st = make_stage(base)
    for bad in ("abc", ""):
        run, _ = _run(st, BASIC, env={"HOOK_STDIN_TIMEOUT_S": bad})
        assert run.rc == 0 and run.out.startswith('{"hookSpecificOutput"') and run.launches == ["S"], bad


# =============================================================================================================================
# helpers agree with what they stand in for
# =============================================================================================================================

def test_the_mirrored_constants_equal_their_sources():
    assert fast._AGENTS_PARENT_DIR == sb._AGENTS_PARENT_DIR and fast._SESSIONS_DIRNAME == sb._SESSIONS_DIRNAME
    assert fast._SESSION_DIRNAME == "session"
    assert fast.GOAL_ID_MAX_AGE_SEC == old.GOAL_ID_MAX_AGE_SEC
    assert fast.SHARED_HEARTBEAT_INTERVAL_S == stick.SHARED_HEARTBEAT_INTERVAL_S
    assert fast.INFLIGHT_DIRNAME == bif.DIRNAME and fast.INFLIGHT_SLACK_S == bif.SLACK_S
    assert fast._RESERVED_AGENTS == frozenset(sb._RESERVED_AGENT_NAMES)
    assert fast.ARGV_MAX_COMMAND == old.ARGV_CAP_BYTES - old.ARGV_WRAPPER_BYTES - old.ARGV_SAFETY_MARGIN
    reader = (CORE_SCRIPTS / "session-binding-read.sh").read_text(encoding="utf-8")
    assert f'"$_lines" -gt {fast._FLAT_MAX_LINES} ]' in reader      # the bound session-binding-read.sh puts on a binding.yaml it reads in bash


JSON_CORPUS = [
    '{"a": 1}', ' \t\r\n{"a":[1,2.5,-3e2,true,false,null,"x\\u00e9\\ud83d\\ude00\\ud800"]}\n', "[]", "{}", '"s"', "1", "-0", "1.5e400", "NaN", "Infinity",
    "-Infinity", '{"a":NaN}', "", " ", "nul", "[1,]", '{"a":1,}', "{'a':1}", '{"a":1} x', '{"a":1}{"b":2}', "\ufeff{}", '{"a":1,"a":2}',
    '"\x01"', '"a\nb"', '["\\q"]', "[" * 3000 + "]" * 3000, "[" * 100_000, "0123", "1.", ".5", "+1", '{"a":' + "9" * 5000 + "}", "\u00a0{}", "\x0c{}",
    '{"a":"\\ud83d"}', '{"k":"\\udc00x"}', "tru", "[1 2]", '{"a" 1}', "/* c */{}",
]


@pytest.mark.parametrize("text", JSON_CORPUS, ids=[f"json-{i}" for i in range(len(JSON_CORPUS))])
def test_loads_is_json_loads(text):
    def run(f):
        try:
            return ("ok", repr(f(text)))
        except RecursionError:
            return ("recursion", None)
        except ValueError:
            return ("error", None)
    assert run(fast._loads) == run(json.loads), text[:40]


def test_esc_and_dump_value_are_json_dumps():
    rng = random.Random(7)
    pool = ['a', '"', '\\', '\n', '\t', '\x00', '\x1f', '\x7f', 'é', '€', '\U0001F600', '\ud800', '\udfff', '/', '\u2028', ' ']
    for _ in range(400):
        s = "".join(rng.choice(pool) for _ in range(rng.randint(0, 12)))
        assert fast._esc(s) == json.dumps(s), repr(s)
    for v in ("x", "", True, False, None, 0, -1, 10 ** 30, 2.5, 1e22, -0.0, float("inf"), float("-inf"), float("nan"), 1e-7):
        assert fast._dump_value(v) == json.dumps(v), repr(v)
    for v in ([1], {"a": 1}, (1,)):
        with pytest.raises(fast._Fall):
            fast._dump_value(v)


@pytest.mark.parametrize("tz", ["UTC", "Asia/Kolkata", "America/New_York", "Pacific/Chatham", "Australia/Lord_Howe"])
def test_age_is_the_datetime_difference(tz, monkeypatch):
    monkeypatch.setenv("TZ", tz)
    time.tzset()
    try:
        now = time.time()
        stamps = [time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(now - d)) for d in (-90000, -1, 0, 1, 59, 3600, 21599, 21600, 21601, 90000, 86400 * 400)]
        stamps += ["2026-03-08T01:59:59", "2026-03-08T03:00:00", "2026-11-01T00:30:00", "2026-11-01T01:30:00", "2026-11-01T02:30:00", "2024-02-29T12:00:00",
                   "1970-01-01T00:00:00", "2000-12-31T23:59:59", "0001-01-01T00:00:00", "9999-12-31T23:59:59"]
        for sel in stamps:
            then = datetime.strptime(sel, "%Y-%m-%dT%H:%M:%S")
            low = (datetime.now() - then).total_seconds()
            age = fast._age_s(sel)
            high = (datetime.now() - then).total_seconds()  # between two readings of the clock, however far apart a busy box puts them
            assert low - 0.001 <= age <= high + 0.001, (tz, sel, low, age, high)
    finally:
        monkeypatch.undo()
        time.tzset()


@pytest.mark.parametrize("sel", ["2026-1-5T3:4:5", "2026-02-30T00:00:00", "2026-10-19T24:00:00", "2026-10-19T12:60:00", "2026-10-19T12:00:60", "2026-13-01T00:00:00",
                                 "0000-01-01T00:00:00", "2026-10-19 12:00:00", "2026-10-19T12:00:00Z", "2026-10-19T12:00:00.5", "\uff12026-10-19T12:00:0",
                                 "٢٠٢٦-10-19T12:00:00", "2026-10-19T12:00", "", "x" * 19, "2026-10-19T12:00:0٣", "2023-02-29T00:00:00"])
def test_age_hands_over_the_shapes_strptime_reads_differently(sel):
    with pytest.raises(fast._Fall):
        fast._age_s(sel)


NAMES = ["alpha", "a b", "a.b", ".x", "x/y", "a\\b", "a\tb", "a\nb", "a\rb", "world", "meta", "core", "node_modules", "scripts", "", "_x-1", "Odd", "é"]


def test_valid_agent_name_is_the_resolvers():
    for n in NAMES:
        assert fast._valid_agent_name(n) == sb._valid_agent_name(n), repr(n)


def test_landed_mode_is_the_resolvers(tmp_path):
    lines = ["mode: reader", "mode: assistant", "mode: autonomous", "mode:", "mode: 'reader'", 'mode: "assistant"', "mode: 'reader x'", "mode: reader x",
             "mode:reader", "mode : reader", "modes: reader", " mode: reader", "mode: Reader", "mode: ''", "mode: ' reader'", "mode: \"'reader'\""]
    for i, first in enumerate(lines):
        for rest in ("", "mode: assistant\n", "x: y\nmode: reader\n"):
            d = tmp_path / f"s{i}{len(rest)}"
            d.mkdir()
            (d / "working-memory.yaml").write_text("x: 1\n")
            text = f"session_id: s\n{first}\n{rest}"
            (d / "binding.yaml").write_text(text)
            assert (fast._landed_mode(text) is not None) == (sb.landed_mode_in(d) is not None), text


def test_the_flat_binding_reader_is_sound_against_yaml():
    """Whatever the reader accepts, PyYAML (what the resolver uses) reads the same: session_id, agent and mode."""
    import yaml
    rng = random.Random(11)
    values = ["autonomous", "reader", "assistant", "'reader'", "''", "", "claude-code", "'2026-10-19T10:00:00'", "2026-10-19", "2026-13-45", "2026-10-19T10:00:00", "yes", "null",
              "true", "12", "1.5", "0x1F", "a b", "'a b'", "'it''s'", '"q"', "~", "a:b", "a: b", "[x]", "{x: 1}", "&a b", "*a", "!t x", "# c", "x # c", "e5", "inf", ".inf",
              "'\u00e9'", "'a\tb'", "|", ">", "-", "- x", "?", "%x", "@x", "`x", "y", "n", "Reader", "reader ", "'reader '", "a_b-c.d/e@f+g"]
    others = ["mode", "started_at", "started_by", "extra", "yes", "null", "on", "k2", "Mode"]
    sids = [SID_A] * 8 + [f"'{SID_A}'", SID_B, "x", ""]
    agents = [AGENT] * 8 + [f"'{AGENT}'", "bravo", "yes", ""]

    def line(k, v):
        return f"{k}: {v}" if v != "" else f"{k}:"
    accepted = 0
    for _ in range(4000):
        lines = [line("session_id", rng.choice(sids)), line("agent", rng.choice(agents))]
        for k in rng.sample(others, rng.randint(0, 3)):
            lines.append(line(k, rng.choice(values)))
        rng.shuffle(lines)
        if rng.random() < 0.15:
            lines.insert(rng.randint(0, len(lines)), rng.choice(["", "# c", "  "]))
        text = "\n".join(lines) + ("\n" if rng.random() < 0.9 else "")
        try:
            mode = fast._flat_binding(text, SID_A, AGENT)
        except fast._Fall:
            continue
        accepted += 1
        data = yaml.safe_load(text)
        assert isinstance(data, dict), text
        assert all(v is None or isinstance(v, str) for v in data.values()), (data, text)    # no date, number, boolean or null where the text said a word
        assert str(data.get("session_id", "")).strip() == SID_A and str(data.get("agent", "")).strip() == AGENT, text
        assert mode == sb._coerce_str_field(data.get("mode")), (mode, text)
    assert accepted > 300, f"the generator must reach the accepting branch often enough to mean something ({accepted} of 4000)"


def test_cruft_possible_covers_the_gate(tmp_path):
    """Whatever the F4 gate refuses, _cruft_possible flags: the gate strips quoted text first, which can only remove text."""
    root = tmp_path / "root"
    names = ["alpha", "bravo", "shared", "_idle-1", "echo"]
    for n in names:
        (root / "agents" / n).mkdir(parents=True)
    rng = random.Random(5)
    frag = ["mkdir ", "mkdir -p ", "echo x > ", ">> ", ">", " ", "alpha/session/x", "bravo/session", "agents/alpha/session", "alpha/sessions/x", "'", '"', "`",
            "shared/session\n", "_idle-1/session/", "echo/session", "xalpha/session", "./alpha/session", "-alpha/session", "$A/session", "cat ", ";", "&&", "(", "é", "alpha /session"]
    fired = flagged = 0
    for _ in range(6000):
        cmd = "".join(rng.choice(frag) for _ in range(rng.randint(1, 9)))
        gate = old._detect_agent_dir_cruft(cmd, root)
        flag = fast._cruft_possible(cmd, names)
        fired += gate is not None
        flagged += flag
        assert flag or gate is None, (cmd, gate)
    assert fired > 150 and flagged < 6000, (fired, flagged)
    for cmd in ("mkdir -p alpha/session/x", "echo x > bravo/session/y", "echo x >>alpha/session"):
        assert old._detect_agent_dir_cruft(cmd, root) and fast._cruft_possible(cmd, names), cmd
    for cmd in ("ls agents/alpha/session/x", "cat agents/alpha/sessions/abc/binding.yaml", "echo hi"):
        assert not fast._cruft_possible(cmd, names), cmd


def test_window_functions_are_bash_inflights(tmp_path):
    def seed(d: Path):
        w = d / bif.DIRNAME
        w.mkdir(parents=True)
        now = time.time()
        (w / ("a" * 20)).write_text(json.dumps({"start": now - 900, "expires": now - 300}))     # expired: dropped
        (w / ("b" * 20)).write_text(json.dumps({"start": now - 5, "expires": now + 600}))       # live: kept
        (w / ("c" * 20)).write_text("{half")                                                    # corrupt, fresh: kept
        (w / ("d" * 20)).write_text("{half")
        os.utime(w / ("d" * 20), (now - 5000, now - 5000))                                      # corrupt, old: dropped
        (w / ("e" * 20)).write_text(json.dumps({"start": "x", "expires": 1}))                   # wrong types: read as corrupt
        (w / ("f" * 20)).write_bytes(b"\xff\xfe")                                               # not utf-8: read as corrupt
        os.utime(w / ("f" * 20), (now - 5000, now - 5000))
    for command, timeout in (("echo a", None), ("echo b\n", 5000), ("é", "x"), ("x", 10 ** 400), ("y", True), ("z", float("nan"))):
        a, b = tmp_path / "a" / str(hash((command, str(timeout)))), tmp_path / "b" / str(hash((command, str(timeout))))
        seed(a)
        seed(b)
        bif.open_window(a, bif.command_key(command), timeout)
        fast._open_window(str(b), command, timeout)
        assert sorted(p.name for p in (a / bif.DIRNAME).iterdir()) == sorted(p.name for p in (b / bif.DIRNAME).iterdir()), (command, timeout)
        key = bif.command_key(command)
        if (a / bif.DIRNAME / key).exists():
            wa, wb = (json.loads((x / bif.DIRNAME / key).read_text()) for x in (a, b))
            assert abs((wa["expires"] - wa["start"]) - (wb["expires"] - wb["start"])) < 1e-3 or (wa["expires"] != wa["expires"] and wb["expires"] != wb["expires"]), (wa, wb)
    for name in ("a", "b", "c", "d", "e", "f", "g"):
        p = tmp_path / "r" / (name * 20)
        p.parent.mkdir(parents=True, exist_ok=True)
        if name != "g":
            p.write_text(json.dumps({"start": 1.5, "expires": 9.5}) if name == "a" else "{half" if name in "bc" else json.dumps({"start": "x"}))
        assert fast._read_window(str(p)) == bif._read(p), name
    sub = tmp_path / "r" / "sub"
    sub.mkdir()
    assert fast._read_window(str(sub)) == bif._read(sub)
    assert fast._timeout_s(None) == bif._timeout_s(None) and fast._timeout_s("x") == bif._timeout_s("x") and fast._timeout_s(1e12) == bif._timeout_s(1e12)


# =============================================================================================================================
# mutants: each load-bearing line broken in a copy; the scenarios named for it must go red
# =============================================================================================================================

MUTANTS = [
    ("the memo is not written", {FAST: [("        _write_memo(root, sid, agent)\n", "")]}, ["a memo from an earlier call is rewritten", "a bound session, nothing else"]),
    ("the window is not opened", {FAST: [("        _open_window(sdir, new_command, tool_input.get(\"timeout\"), env)\n", "")]}, ["a bound session, nothing else"]),
    ("the window is keyed by the original command", {FAST: [("_open_window(sdir, new_command,", "_open_window(sdir, command,")]},
     ["a bound session, nothing else", "a command that names a session path"]),
    ("the checkpoint may be a day old", {FAST: [("GOAL_ID_MAX_AGE_SEC = 6 * 3600 ", "GOAL_ID_MAX_AGE_SEC = 30 * 3600 ")]}, ["a reducer, checkpoint 6 h 10 min old"]),
    ("the whose-anchor gate is dropped", {FAST: [("own = own_sid is None or _text_of(ck.get(\"session_id\")) == own_sid", "own = True")]},
     ["a reducer, checkpoint stamped by a sibling session"]),
    ("an unstamped checkpoint is taken as this session's", {FAST: [("_text_of(ck.get(\"session_id\")) == own_sid", "_text_of(ck.get(\"session_id\")) in (\"\", own_sid)")]},
     ["a reducer, checkpoint with no session stamp", "a reducer, checkpoint whose session stamp is empty"]),
    ("the agent-wide read is not given the session", {FAST: [("_goal_clause(agent_dir + \"/\" + _SESSION_DIRNAME, sid)", "_goal_clause(agent_dir + \"/\" + _SESSION_DIRNAME)")]},
     ["a reducer, checkpoint stamped by a sibling session"]),
    ("a worker's own checkpoint is gated on a stamp", {FAST: [("_goal_clause(sdir) if worker", "_goal_clause(sdir, sid) if worker")]},
     ["a worker, fresh checkpoint", "a worker, its own checkpoint stamped by a sibling session"]),
    ("the checkpoint age ignores the zone", {FAST: [("lt = time.localtime(t)", "lt = time.gmtime(t)")]},
     ["a worker, checkpoint stamp written in a zone 5 h 30 min ahead", "a worker, checkpoint stamp 7 h old in a zone 5 h 30 min ahead"]),
    ("a tick is never due", {FAST: [("        return True, since\n", "        return False, since\n")]},
     ["a worker whose tick is due (no stamp)", "a reducer whose tick is due"]),
    ("a landed worker still ticks", {FAST: [("if not _isreg(state + \"/body-heartbeat-\" + sid + \".json\") or landed:", "if not _isreg(state + \"/body-heartbeat-\" + sid + \".json\"):")]},
     ["a landed worker never ticks"]),
    ("the tick ignores the pytest guard", {FAST: [("        if env.get(\"PYTEST_CURRENT_TEST\") and not env.get(\"MIND_DIARY_SHARED_TICK_TEST\"):\n            return False, None\n", "")]},
     ["a tick under pytest is suppressed"]),
    ("a pending stop is never announced", {FAST: [("        return _isreg(agent_dir + \"/\" + _SESSION_DIRNAME + \"/stop-requested\")", "        return False")]},
     ["a stop is pending for a reducer"]),
    ("a worker's pending stop is announced", {FAST: [("        if worker or (mode or \"\").strip() in (\"reader\", \"assistant\"):", "        if (mode or \"\").strip() in (\"reader\", \"assistant\"):")]},
     ["a stop is pending for a worker"]),
    ("the cruft gate is never consulted", {FAST: [("    if _cruft_possible(command, names):\n        raise _Fall\n", "")]},
     ["F4 gate: mkdir -p alpha/session/x", "F4 gate: echo x > alpha/session/y"]),
    ("a duplicated key is accepted", {FAST: [(" or key in seen:", ":")]}, ["binding: a duplicated mode", "binding: a duplicated agent"]),
    ("a plain date or number is accepted", {FAST: [("(v[0] not in _ALPHA or v.lower() in _YAML_WORDS)", "(v.lower() in _YAML_WORDS)")]},
     ["binding: a date that is not one", "binding: a number as a plain value"]),
    ("a boolean or null word is accepted as a plain value", {FAST: [(" or v.lower() in _YAML_WORDS)", ")")]},
     ["binding: a boolean word as a plain mode", "binding: a null word as a plain value"]),
    ("a second binding is ignored", {FAST: [("                if found is not None:\n                    raise _Fall", "                if False:\n                    raise _Fall")]},
     ["two agents hold a binding for the session"]),
    ("a missing local-paths.conf is ignored", {FAST: [("    if not _isreg(agents + \"/\" + agent + \"/local-paths.conf\"):\n        raise _Fall\n", "")]},
     ["a binding whose agent dir has no local-paths.conf"]),
    ("a yaml boolean is a name", {FAST: [(" or agent in _YAML_WORDS:", ":")]}, ["an agent named like a yaml boolean"]),
    ("any session id is served", {FAST: [("or not _is_uuid(sid):", ":")]}, ["a session id that is not a uuid", "a session with no id"]),
    ("a landed worker is a worker", {FAST: [("    landed = forked and _isreg(wm) and _landed_mode(text) is not None\n", "    landed = False\n")]},
     ["a landed worker (reader)", "a landed worker (assistant)"]),
    ("a worker is not a worker", {FAST: [("    worker = forked and not landed\n", "    worker = False\n")]}, ["a worker, fresh checkpoint"]),
    ("the body role is dropped", {FAST: [(" export BODY_ROLE=worker; ", " ")]}, ["a worker, fresh checkpoint"]),
    ("the command is not rewritten when it already has the prefix", {FAST: [("    if command.startswith(prefix):\n", "    if False:\n")]}, ["a command already carrying the prefix"]),
    ("the original description is dropped", {FAST: [("for key in (\"description\", \"timeout\", \"run_in_background\"):", "for key in (\"timeout\", \"run_in_background\"):")]},
     ["a bound session, nothing else"]),
    ("a boolean is written as 1 or 0", {FAST: [("        return \"true\" if v else \"false\"\n", "        return \"1\" if v else \"0\"\n")]},
     ["description, timeout and run_in_background"]),
    ("trailing text after the document is accepted", {FAST: [("    if end != n:\n        raise ValueError(\"extra data\")\n", "")]}, ["a payload with trailing text"]),
    ("a word character after /session no longer clears the F4 flag",
     {FAST: [("        if j >= n or not (command[j].isalnum() or command[j] == \"_\"):", "        if True:")]},
     ["a redirect into sessions/ of a bare agent name", "a command that names a session path"]),
    ("an expired window is kept", {FAST: [("            if w is not None and w[1] < now:", "            if False:")]},
     ["an expired window of another command is dropped, a live one kept"]),
    ("a call that fails is not handed over", {FAST: [("    except Exception:\n        _hand_over(data)\n", "    except Exception:\n        pass\n")]},
     ["a payload nested 100000 deep", "a payload that is not json"]),
]


@pytest.mark.parametrize("label,patch,names", MUTANTS, ids=[m[0] for m in MUTANTS])
def test_mutant_is_caught(base, oracle, label, patch, names):
    byname = {s.name: s for s in SCENARIOS}
    missing = [n for n in names if n not in byname]
    assert not missing, missing
    refs = {n: oracle[n] for n in names}          # before the mutated Stage exists: they share one path
    st = make_stage(base, patch=patch)
    for fname in patch:                           # a mutant that does not compile is caught by every scenario for the wrong reason
        compile((st.root / "core" / "scripts" / fname).read_text(encoding="utf-8"), fname, "exec")
    problems = []
    for n in names:
        problems.extend(problems_of(st, byname[n], refs[n]))
    assert problems, f"mutant '{label}' survived: {names} all passed"


# =============================================================================================================================
# the module's layout constants are a registered sync site
# =============================================================================================================================

CHECKER = CORE_SCRIPTS / "check-agents-parent-dir-sync.py"
SITE = "core/scripts/_bash_inject_fast.py"


def _checker_sites():
    spec = importlib.util.spec_from_file_location("check_agents_parent_dir_sync_u13", CHECKER)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.CANON_PATH, mod.SITES


def _staged_checker_tree(tmp_path: Path) -> Path:
    """The checker plus every file it reads, copied under a scratch root, so a site can be mutated without touching the real one."""
    canon, sites = _checker_sites()
    real_root = CORE_SCRIPTS.parent.parent
    root = tmp_path / "sync-root"
    for rel in [canon, "core/scripts/check-agents-parent-dir-sync.py", *[path for path, _ in sites]]:
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(real_root / rel, root / rel)
    return root


def _run_checker(root: Path) -> tuple:
    p = subprocess.run([sys.executable, str(root / "core/scripts/check-agents-parent-dir-sync.py")], capture_output=True, text=True, timeout=60)
    return p.stdout, p.returncode


def test_the_module_is_a_registered_sync_site_for_all_three_constants():
    _, sites = _checker_sites()
    entry = dict(sites).get(SITE)
    assert entry is not None, f"{SITE} mirrors the layout constants by hand and must be in check-agents-parent-dir-sync.py SITES"
    assert {key for _, key in entry} == {"AGENTS_PARENT_DIR", "SESSIONS_DIRNAME", "SESSION_DIRNAME"}


def test_the_checker_passes_on_a_staged_copy_of_the_real_tree(tmp_path):
    # the control for the mutants below: a drift reported there is the mutation's, not another site's
    out, rc = _run_checker(_staged_checker_tree(tmp_path))
    assert rc == 0 and out.startswith("PASS: all "), out


@pytest.mark.parametrize("pattern,replacement,expect", [
    (r'^_AGENTS_PARENT_DIR = "[^"]*"', '_AGENTS_PARENT_DIR = "agentz"', 'AGENTS_PARENT_DIR="agentz" drifted'),
    (r'^_SESSIONS_DIRNAME = "[^"]*"', '_SESSIONS_DIRNAME = "runs"', 'SESSIONS_DIRNAME="runs" drifted'),
    (r'^_SESSION_DIRNAME = "[^"]*"', '_SESSION_DIRNAME = "state"', 'SESSION_DIRNAME="state" drifted'),
    (r'^_SESSION_DIRNAME = "[^"]*"\n', "", "pattern not found for SESSION_DIRNAME"),
], ids=["apd-drifted", "sessions-drifted", "session-drifted", "session-deleted"])
def test_the_checker_catches_a_drifted_or_missing_constant_in_the_module(tmp_path, pattern, replacement, expect):
    root = _staged_checker_tree(tmp_path)
    target = root / SITE
    text = target.read_text(encoding="utf-8")
    mutated = re.sub(pattern, replacement, text, flags=re.MULTILINE)
    assert mutated != text, "control: the mutation must change the module"
    target.write_text(mutated, encoding="utf-8")
    out, rc = _run_checker(root)
    assert rc == 1 and SITE in out and expect in out, out
