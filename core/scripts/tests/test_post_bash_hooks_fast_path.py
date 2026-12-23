"""stop-signal-relay.sh and iteration-close-reminder.sh leave in bash when they have nothing to say ( unit u11).

Both hooks are PostToolUse hooks on the Bash call (83.6% of this box's tool calls; the relay is matcher `*`, so it runs on every call).
Each used to source _paths.sh and start a python body to learn, almost always, that there was nothing to do: 36.9 and 39.1 ms on the
live tree (plan section 17). Now:

  * stop-signal-relay.sh tests one filesystem fact first: does ANY agents/*/session/stop-requested, or loop-stall-notice (the fence's
    pause warning, g-115-11090), exist? The body acts only on an unconsumed stop-requested or a pending notice of the agent the
    session is bound to, so with neither file anywhere it returns at once whichever agent or session is calling. It then reads
    nothing and exits 0 (stdin is drained so a large payload never meets a closed pipe). The body CONSUMES a notice it delivers or
    drops, so a notice scenario is re-armed between the body run (the oracle) and the hook run (Scn.rearm).
  * iteration-close-reminder.sh reads its payload and hands it to the body only when the text names iteration-close.sh or
    recurring-close.sh, or holds a JSON \\u escape (the only way a string can spell those names without writing them). The body's first
    gate is that the Bash command invokes one of those two scripts, so a payload without the names cannot pass it.

Six things are pinned, because any one alone proves little:

  * AGREEMENT. Over a hand-built corpus the new hook's rc and stdout equal what the hook's python BODY prints for the same payload and
    the same files (the body run directly, as the old wrapper ran it). stderr of the new hook is empty, as the old wrappers sent it to
    /dev/null.
  * POSITIVE CONTROLS. Named scenarios MUST emit. Without them a fast path that always said "nothing" would pass AGREEMENT on every
    quiet scenario.
  * MECHANISM. A python3 shim on PATH logs every launch: a quiet scenario starts no interpreter at all, a scenario the body has to
    judge starts at least one.
  * SUPERSET. Every scenario the new hook does not turn away is one where the body is allowed to say no: the corpus holds the hard
    cases (a stop pending for another agent, a close script named in a grep and in an output, an escaped name, a dot-named agent
    directory, a relative invocation, a dangling symlink).
  * BOUNDED. A hook reads stdin for at most as long as its body would (STOP_SIGNAL_RELAY_STDIN_TIMEOUT_S and
    ITERATION_CLOSE_REMINDER_STDIN_TIMEOUT_S, default 10 s; rb-1568, g-115-1382, g-115-1578). A stdin that is held open and never
    reaches EOF ends the hook with rc 0 at the bound, through `timeout N cat`. The bound is the body's variable, and a value `timeout`
    would read as "no bound" (0) or cannot parse falls back to 10. Where no bound can be had (an MSYS or Cygwin host, no `timeout` on
    PATH, a `timeout` that cannot run `cat`) the call takes the unchanged path with stdin intact. The hook dispatcher is the exception
    on MSYS and Cygwin: it closes each child's stdin after the payload and sets HOOK_DISPATCHER_STDIN_EOF=1, and that value, and no
    other, takes the fast path there (g-115-14502). The first version of this fast path
    drained and read with a bare `cat`: the body's bound sits BEHIND that read, and the existing orphaned-stdin test runs the .py
    body directly, so nothing in the suite could see the difference.
  * MUTANTS. Each load-bearing line is broken in a copy; the corpus must go red for every one.

Runs under the environment the harness gives a hook (no MIND_* variables, guard-1742). POSIX only: the shim is a shell script.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from _bash_helpers import BASH  # guard-580: never a bare "bash" argv

REAL_TIMEOUT = shutil.which("timeout")
pytestmark = [pytest.mark.skipif(os.name == "nt", reason="the python shim and the shell snippets are POSIX mechanisms"),
              pytest.mark.skipif(REAL_TIMEOUT is None, reason="the fast paths bound their stdin read with coreutils `timeout`")]

CORE_SCRIPTS = Path(__file__).resolve().parent.parent
if str(CORE_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(CORE_SCRIPTS))
import loop_stall_notice  # noqa: E402  (writes the notice the relay scenarios leave on disk)

RELAY = "stop-signal-relay.sh"
REMINDER = "iteration-close-reminder.sh"
BODY = {RELAY: "stop-signal-relay.py", REMINDER: "iteration-close-reminder.py"}
STAGED = ("_paths.sh", "_platform.sh", "_python_launcher.sh", "session-binding-read.sh", "_session_binding.py", "_paths.py",
          "_path_helpers.py", "_stdio.py", "stop-signal-relay.py", "loop_stall_notice.py", "iteration-close-reminder.py")
SID_A = "aaaaaaaa-1111-4111-8111-aaaaaaaaaaaa"
SID_B = "bbbbbbbb-2222-4222-8222-bbbbbbbbbbbb"
SID_DOT = "dddddddd-4444-4444-8444-dddddddddddd"

_SHIM = """#!/bin/sh
echo "LAUNCH $1" >> "$SHIM_LOG"
exec "$REAL_PYTHON" "$@"
"""
# A `timeout` that logs the bound it was given and then runs, and one that logs it and cannot run its command (reads nothing).
_TIMEOUT_LOGGING = """#!/bin/sh
echo "$1" >> "$TIMEOUT_LOG"
exec "$REAL_TIMEOUT" "$@"
"""
_TIMEOUT_FAILING = """#!/bin/sh
echo "$1" >> "$TIMEOUT_LOG"
exit 127
"""
CLOSE_OUT = "[iteration-close] ═══ ITERATION COMPLETE ═══\nnext: Skill(aspirations) loop\n"
DEEP_OUT = ("[recurring-close] OUTCOME=deep — NEXT ACTION REQUIRED: run the Phase 6 spark\n"
            "[recurring-close] ═══ ITERATION COMPLETE ═══\n")


def envelope(sid: str, tool: str = "Bash", command: str = "ls", stdout: str = "", event: str = "PostToolUse") -> dict:
    d = {"session_id": sid, "transcript_path": f"/root/.claude/projects/-opt-x/{sid}.jsonl", "cwd": "/opt/x",
         "permission_mode": "bypassPermissions", "effort": {"level": "max"}, "hook_event_name": event, "tool_name": tool,
         "tool_input": {"command": command, "description": "d"}}
    if event == "PostToolUse":
        d["tool_response"] = {"stdout": stdout, "stderr": "", "interrupted": False, "isImage": False}
    d["tool_use_id"] = "toolu_01ABCDEFGHIJKLMNOPQRSTUV"
    return d


def dump(d: dict, ascii_only: bool = False) -> bytes:
    return json.dumps(d, separators=(",", ":"), ensure_ascii=ascii_only).encode("utf-8")


@dataclass
class Run:
    rc: int
    out: str
    err: str
    launches: int


class Stage:
    """One scratch project root with the two hooks, their python bodies, and two bound agents."""

    def __init__(self, tmp: Path, label: str, patch: dict | None = None, baseline_ref: str | None = None):
        base = tmp / label
        self.base = base
        self.root = base / "root"
        scripts = self.root / "core" / "scripts"
        scripts.mkdir(parents=True)
        for name in STAGED:
            shutil.copy(CORE_SCRIPTS / name, scripts / name)
        for hook in (RELAY, REMINDER):
            if baseline_ref:
                data = subprocess.run(["git", "show", f"{baseline_ref}:core/scripts/{hook}"], cwd=CORE_SCRIPTS, check=True,
                                      capture_output=True).stdout.decode("utf-8")
            else:
                data = (CORE_SCRIPTS / hook).read_text(encoding="utf-8")
            for old, new in (patch or {}).get(hook, ()):
                assert old in data, f"mutant text not found in {hook}: {old!r}"
                data = data.replace(old, new, 1)
            (scripts / hook).write_text(data, encoding="utf-8")
        for agent, sid, mode in (("auto", SID_A, "autonomous"), ("assist", SID_B, "assistant")):
            a = self.root / "agents" / agent
            (a / "session").mkdir(parents=True)
            (a / "sessions" / sid).mkdir(parents=True)
            (a / "local-paths.conf").write_text(f"WORLD_PATH={self.root}/w\nMETA_PATH={self.root}/m\n")
            (a / "sessions" / sid / "binding.yaml").write_text(
                f"session_id: {sid}\nagent: {agent}\nmode: {mode}\nstarted_at: '2026-10-17T22:25:16'\nstarted_by: claude-code\n")
            (a / "session" / "agent-state").write_text("RUNNING")
            (a / "session" / "agent-mode").write_text(mode)
        (self.root / "agents" / "auto" / "session" / "running-session-id").write_text(SID_A)
        shim_dir = base / "shim"
        shim_dir.mkdir()
        shim = shim_dir / "python3"
        shim.write_text(_SHIM)
        shim.chmod(shim.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        self.shim_dir = shim_dir
        self.log = base / "shim.log"
        self.timeout_log = base / "timeout.log"
        self.tshim_dir = self._timeout_shim("tshim", _TIMEOUT_LOGGING)
        self.fshim_dir = self._timeout_shim("fshim", _TIMEOUT_FAILING)

    def _timeout_shim(self, name: str, text: str) -> Path:
        d = self.base / name
        d.mkdir()
        f = d / "timeout"
        f.write_text(text)
        f.chmod(f.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        return d

    def path_for(self, kind: str) -> str:
        """PATH for a scenario: 'logging' (a `timeout` that logs its bound and runs), 'failing' (one that cannot run its
        command), 'absent' (every tool of the host's PATH except `timeout`, as symlinks)."""
        host = os.environ["PATH"]
        if kind == "logging":
            return f"{self.tshim_dir}:{self.shim_dir}:{host}"
        if kind == "failing":
            return f"{self.fshim_dir}:{self.shim_dir}:{host}"
        assert kind == "absent", kind
        farm = self.base / "nobin"
        if not farm.exists():
            farm.mkdir()
            for d in host.split(":"):
                if not os.path.isdir(d):
                    continue
                for name in sorted(os.listdir(d)):
                    src = os.path.join(d, name)
                    if name != "timeout" and not (farm / name).exists() and os.path.isfile(src) and os.access(src, os.X_OK):
                        os.symlink(src, farm / name)
        return f"{self.shim_dir}:{farm}"

    # -- the state a scenario sets up (undone by reset) --
    def path(self, rel: str) -> Path:
        return self.root / rel

    def reset(self) -> None:
        for name in ("stop-requested", "stop-loop", "loop-stall-notice", "execution-diary.jsonl"):
            for p in self.root.glob(f"agents/*/session/{name}"):
                p.unlink(missing_ok=True)
        shutil.rmtree(self.root / "agents" / ".hid", ignore_errors=True)
        (self.root / "agents" / "auto" / "session" / "agent-state").write_text("RUNNING")
        (self.root / "agents" / "auto" / "session" / "running-session-id").write_text(SID_A)

    def env(self, extra=None) -> dict:
        e = {"PATH": f"{self.shim_dir}:{os.environ['PATH']}", "HOME": os.environ.get("HOME", "/"), "LANG": os.environ.get("LANG", "C.UTF-8"),
             "SHIM_LOG": str(self.log), "REAL_PYTHON": sys.executable, "TIMEOUT_LOG": str(self.timeout_log),
             "REAL_TIMEOUT": REAL_TIMEOUT or ""}
        e.update(extra or {})
        return e

    def norm(self, b: bytes) -> str:
        return b.decode("utf-8", "replace").replace(str(self.root), "<ROOT>")

    def run_hook(self, hook: str, payload: bytes, cwd=None, args=(), via=None, extra_env=None) -> Run:
        self.log.write_text("")
        self.timeout_log.write_text("")
        target = (self.root / "core" / "scripts" / hook).as_posix() if cwd is None else hook
        p = subprocess.run([BASH, target, *args], input=payload, env=self.env(extra_env), cwd=str(cwd or self.root), capture_output=True, timeout=120)
        lines = self.norm(self.log.read_bytes()).splitlines()
        return Run(p.returncode, self.norm(p.stdout), self.norm(p.stderr), sum(1 for ln in lines if ln.startswith("LAUNCH ")))

    def run_body(self, hook: str, payload: bytes) -> Run:
        """What the old wrapper ran: the python body, with the environment _paths.sh gave it."""
        extra = {"STORAGE_BACKEND": "local"} if hook == RELAY else {"PROJECT_ROOT": str(self.root)}
        body = (self.root / "core" / "scripts" / BODY[hook]).as_posix()
        p = subprocess.run([sys.executable, body], input=payload, env=self.env(extra), cwd=str(self.root), capture_output=True, timeout=120)
        return Run(p.returncode, self.norm(p.stdout), self.norm(p.stderr), 0)


@dataclass
class Scn:
    name: str
    hook: str
    payload: object                     # callable(stage) -> bytes
    setup: object = None                # callable(stage) -> None
    must_emit: bool = False             # the body prints something here: a positive control
    quiet: bool = False                 # the new hook must start no interpreter
    must_launch: bool = False           # the body has to be the one to judge this one
    cwd_relative: bool = False          # run as `bash <hook>` from core/scripts
    rearm: bool = False                 # the body consumes or drops the state it judges: set it up again before the hook run
    extra: dict = field(default_factory=dict)


def _stop(agent="auto"):
    def go(st: Stage) -> None:
        st.path(f"agents/{agent}/session/stop-requested").write_text("1")
    return go


def _dot(st: Stage) -> None:
    a = st.path("agents/.hid")
    (a / "session").mkdir(parents=True)
    (a / "sessions" / SID_DOT).mkdir(parents=True)
    (a / "local-paths.conf").write_text(f"WORLD_PATH={st.root}/w\nMETA_PATH={st.root}/m\n")
    (a / "sessions" / SID_DOT / "binding.yaml").write_text(f"session_id: {SID_DOT}\nagent: .hid\nmode: autonomous\nstarted_at: 'x'\nstarted_by: c\n")
    (a / "session" / "agent-state").write_text("RUNNING")
    (a / "session" / "agent-mode").write_text("autonomous")
    (a / "session" / "stop-requested").write_text("1")


def _compose(*fs):
    def go(st: Stage) -> None:
        for f in fs:
            f(st)
    return go


def _write(rel, text):
    def go(st: Stage) -> None:
        st.path(rel).write_text(text)
    return go


def _dangling(st: Stage) -> None:
    link = st.path("agents/auto/session/stop-requested")
    link.symlink_to(st.root / "nowhere")


def _dangling_notice(st: Stage) -> None:
    st.path("agents/auto/session/loop-stall-notice").symlink_to(st.root / "nowhere")


_PAUSE = {"verdict": "pause", "streak": 4, "stalled_seconds": 2400.0, "pause_threshold": 4, "stop_threshold": 10,
          "budget_zone": "normal"}


def _notice(sid=SID_A, agent="auto", age=0.0, diary=None):
    """A pending loop-stall notice for `sid`, written `age` seconds ago. `diary` is the age in seconds of the agent's execution
    diary (None: there is no diary). Written by the module's own writer, so the scenarios cannot drift from its schema."""
    def go(st: Stage) -> None:
        sess = st.path(f"agents/{agent}/session")
        now = time.time()
        loop_stall_notice.write(sess, sid, _PAUSE, "CTX: raw 25% | zone normal", now=now - age)
        if diary is not None:
            d = sess / "execution-diary.jsonl"
            d.write_text("{}\n")
            os.utime(d, (now - diary, now - diary))
    return go


P = lambda **kw: (lambda st: dump(envelope(**kw)))
RAW = lambda b: (lambda st: b)

SCENARIOS = [
    # ---- stop-signal-relay ----
    Scn("relay quiet, bound session", RELAY, P(sid=SID_A, command="ls -la"), quiet=True),
    Scn("relay quiet, unbound session", RELAY, P(sid="cccccccc-3333-4333-8333-cccccccccccc"), quiet=True),
    Scn("relay quiet, empty stdin", RELAY, RAW(b""), quiet=True),
    Scn("relay quiet, not json", RELAY, RAW(b"not json at all"), quiet=True),
    Scn("relay pending for the caller emits", RELAY, P(sid=SID_A), _stop(), must_emit=True, must_launch=True),
    Scn("relay pending, caller is the other agent", RELAY, P(sid=SID_B), _stop(), must_launch=True),
    Scn("relay pending, stop-loop set", RELAY, P(sid=SID_A), _compose(_stop(), _write("agents/auto/session/stop-loop", "1")), must_launch=True),
    Scn("relay pending, agent IDLE", RELAY, P(sid=SID_A), _compose(_stop(), _write("agents/auto/session/agent-state", "IDLE")), must_launch=True),
    Scn("relay pending, another session is the runner", RELAY, P(sid=SID_A),
        _compose(_stop(), _write("agents/auto/session/running-session-id", SID_B)), must_launch=True),
    Scn("relay pending with an empty signal file emits", RELAY, P(sid=SID_A), _write("agents/auto/session/stop-requested", ""),
        must_emit=True, must_launch=True),
    Scn("relay pending, runner file absent still emits", RELAY, P(sid=SID_A),
        _compose(_stop(), lambda st: st.path("agents/auto/session/running-session-id").unlink()), must_emit=True, must_launch=True),
    Scn("relay pending, empty stdin", RELAY, RAW(b""), _stop(), must_launch=True),
    Scn("relay pending, json array", RELAY, RAW(b"[1,2]"), _stop(), must_launch=True),
    Scn("relay pending under a dot-named agent dir emits", RELAY, P(sid=SID_DOT), _dot, must_emit=True, must_launch=True),
    Scn("relay pending, run by relative path emits", RELAY, P(sid=SID_A), _stop(), must_emit=True, must_launch=True, cwd_relative=True),
    Scn("relay quiet, run by relative path", RELAY, P(sid=SID_A), quiet=True, cwd_relative=True),
    Scn("relay dangling symlink is no stop", RELAY, P(sid=SID_A), _dangling, quiet=True),
    Scn("relay quiet, 300 KB payload", RELAY, P(sid=SID_A, command="x" * 300_000), quiet=True),
    # ---- the fence's pause notice (): the body consumes or drops it, so each scenario is re-armed for the hook ----
    Scn("relay notice for the caller emits", RELAY, P(sid=SID_A), _notice(), must_emit=True, must_launch=True, rearm=True),
    Scn("relay notice, run by relative path emits", RELAY, P(sid=SID_A), _notice(), must_emit=True, must_launch=True,
        cwd_relative=True, rearm=True),
    Scn("relay notice owned by another session", RELAY, P(sid=SID_A), _notice(sid=SID_B), must_launch=True, rearm=True),
    Scn("relay notice, caller is the other agent", RELAY, P(sid=SID_B), _notice(), must_launch=True, rearm=True),
    Scn("relay notice, agent IDLE", RELAY, P(sid=SID_A), _compose(_notice(), _write("agents/auto/session/agent-state", "IDLE")),
        must_launch=True, rearm=True),
    Scn("relay notice, stop-loop set", RELAY, P(sid=SID_A), _compose(_notice(), _write("agents/auto/session/stop-loop", "1")),
        must_launch=True, rearm=True),
    Scn("relay notice, too old", RELAY, P(sid=SID_A), _notice(age=loop_stall_notice.MAX_AGE_S + 60), must_launch=True, rearm=True),
    Scn("relay notice, the diary advanced after it", RELAY, P(sid=SID_A), _notice(age=100, diary=50), must_launch=True, rearm=True),
    Scn("relay notice, unreadable", RELAY, P(sid=SID_A), _write("agents/auto/session/loop-stall-notice", "{not json"),
        must_launch=True, rearm=True),
    Scn("relay notice, empty stdin", RELAY, RAW(b""), _notice(), must_launch=True, rearm=True),
    Scn("relay stop pending outranks the notice", RELAY, P(sid=SID_A), _compose(_stop(), _notice()), must_emit=True,
        must_launch=True, rearm=True),
    Scn("relay dangling symlink is no notice", RELAY, P(sid=SID_A), _dangling_notice, quiet=True),
    # ---- iteration-close-reminder ----
    Scn("reminder quiet, plain command", REMINDER, P(sid=SID_A, command="ls -la", stdout="total 0\n"), quiet=True),
    Scn("reminder quiet, empty stdin", REMINDER, RAW(b""), quiet=True),
    Scn("reminder quiet, not json", REMINDER, RAW(b"not json at all"), quiet=True),
    Scn("reminder quiet, non-ASCII command", REMINDER, P(sid=SID_A, command="echo café ══", stdout="café\n"), quiet=True),
    Scn("reminder iteration-close completed emits", REMINDER,
        P(sid=SID_A, command="bash core/scripts/iteration-close.sh --phase productivity-check", stdout=CLOSE_OUT),
        must_emit=True, must_launch=True),
    Scn("reminder recurring-close deep emits", REMINDER,
        P(sid=SID_A, command="bash core/scripts/recurring-close.sh g-001-01 deep --source world", stdout=DEEP_OUT),
        must_emit=True, must_launch=True),
    Scn("reminder recurring-close routine emits", REMINDER,
        P(sid=SID_A, command="bash core/scripts/recurring-close.sh g-001-01 routine --source world", stdout=CLOSE_OUT),
        must_emit=True, must_launch=True),
    Scn("reminder close script invoked but not completed", REMINDER,
        P(sid=SID_A, command="bash core/scripts/iteration-close.sh --phase productivity-check", stdout="usage: iteration-close.sh\n"), must_launch=True),
    Scn("reminder close completed, caller is an observer", REMINDER,
        P(sid=SID_B, command="bash core/scripts/iteration-close.sh --phase productivity-check", stdout=CLOSE_OUT), must_launch=True),
    Scn("reminder name only in a grep command", REMINDER, P(sid=SID_A, command="grep -n iteration-close.sh core/scripts/x.sh", stdout="1:x\n"),
        must_launch=True),
    Scn("reminder name only in the output", REMINDER, P(sid=SID_A, command="cat core/scripts/x.sh", stdout="iteration-close.sh --phase productivity-check\n"),
        must_launch=True),
    Scn("reminder recurring name only in the output", REMINDER, P(sid=SID_A, command="cat x", stdout="calls recurring-close.sh\n"), must_launch=True),
    Scn("reminder invocation spelled with a unicode escape emits", REMINDER,
        lambda st: dump(envelope(sid=SID_A, command="bash core/scripts/iteration-close.sh --phase productivity-check", stdout=CLOSE_OUT),
                        ascii_only=True).replace(b"iteration-close", b"\\u0069teration-close"),
        must_emit=True, must_launch=True),
    Scn("reminder names in a non-Bash tool", REMINDER, P(sid=SID_A, tool="Read", command="iteration-close.sh"), must_launch=True),
    Scn("reminder payload with trailing newlines", REMINDER,
        lambda st: dump(envelope(sid=SID_A, command="bash core/scripts/iteration-close.sh --phase productivity-check", stdout=CLOSE_OUT)) + b"\n\n",
        must_emit=True, must_launch=True),
    Scn("reminder quiet, 300 KB payload", REMINDER, P(sid=SID_A, command="echo", stdout="y" * 300_000), quiet=True),
    Scn("reminder close completed in a 300 KB payload emits", REMINDER,
        P(sid=SID_A, command="bash core/scripts/iteration-close.sh --phase productivity-check", stdout=CLOSE_OUT + "z" * 300_000),
        must_emit=True, must_launch=True),
]
IDS = [s.name for s in SCENARIOS]


_STOP_AGE = re.compile(r"has been set for (\d+)s")


def _same_but_age(a: str, b: str) -> bool:
    """The relay prints the stop file's age in whole seconds, read at each run. The body and the hook run one after the
    other, so under load they land either side of a second boundary: equal text with ages less than 60 s apart is equal."""
    if _STOP_AGE.sub("has been set for Ns", a) != _STOP_AGE.sub("has been set for Ns", b):
        return False
    ages = [int(n) for n in _STOP_AGE.findall(a) + _STOP_AGE.findall(b)]
    return not ages or max(ages) - min(ages) < 60


def test_the_age_alone_may_differ_between_the_two_runs():
    base = '{"x": "STOP REQUESTED: has been set for %ds.\\nrest"}'
    assert _same_but_age(base % 5, base % 6)
    assert not _same_but_age(base % 5, base % 400), "an age a minute or more apart is a different reading"
    assert not _same_but_age(base % 5, (base % 5).replace("rest", "other")), "text outside the age still compares"


def check(st: Stage, s: Scn) -> list:
    """The ways the new hook disagrees with its body or with the mechanism pinned for this scenario (empty = green)."""
    st.reset()
    if s.setup:
        s.setup(st)
    payload = s.payload(st)
    problems = []
    oracle = st.run_body(s.hook, payload)
    if s.rearm:
        st.reset()
        s.setup(st)
    if s.cwd_relative:
        got = st.run_hook(s.hook, payload, cwd=st.root / "core" / "scripts")
    else:
        got = st.run_hook(s.hook, payload)
    if got.rc != 0:
        problems.append(f"rc {got.rc}")
    if not _same_but_age(got.out, oracle.out):
        problems.append(f"stdout differs: hook {got.out[:120]!r} body {oracle.out[:120]!r}")
    if got.err != "":
        problems.append(f"stderr not empty: {got.err[:120]!r}")
    if s.must_emit and not oracle.out:
        problems.append("positive control: the body printed nothing, so this scenario proves nothing")
    if s.must_emit and not got.out:
        problems.append("positive control: the hook printed nothing")
    if s.quiet and got.launches != 0:
        problems.append(f"quiet scenario started {got.launches} interpreter(s)")
    if s.must_launch and got.launches < 1:
        problems.append("the body was not allowed to judge this scenario (no interpreter started)")
    return problems


@pytest.fixture(scope="module")
def stage(tmp_path_factory):
    return Stage(tmp_path_factory.mktemp("u11"), "new")


@pytest.mark.parametrize("s", SCENARIOS, ids=IDS)
def test_scenario(stage, s):
    problems = check(stage, s)
    assert not problems, problems


def drain_problems(st: Stage) -> list:
    """A quiet hook drains stdin, so the host writing a payload larger than a pipe buffer never gets EPIPE/SIGPIPE.
    subprocess.run(input=...) hides a broken pipe, so the writer here is a `cat` whose own exit status is read (141 = SIGPIPE)."""
    st.reset()
    big = st.base / "big.json"
    big.write_bytes(dump(envelope(sid=SID_A, command="x" * 300_000)))
    problems = []
    for hook in (RELAY, REMINDER):
        script = (st.root / "core" / "scripts" / hook).as_posix()
        p = subprocess.run([BASH, "-c", f'cat "$1" | "$2" "$3"; echo "${{PIPESTATUS[0]}} ${{PIPESTATUS[1]}}"', "_", big.as_posix(), BASH, script],
                           env=st.env(), cwd=str(st.root), capture_output=True, timeout=60)
        if p.stdout.decode().split()[-2:] != ["0", "0"]:
            problems.append(f"{hook}: writer/hook exit statuses {p.stdout.decode().split()[-2:]}")
    return problems


def test_drain_a_closed_pipe_never_reaches_the_writer(stage):
    assert not drain_problems(stage)


def test_the_relay_reads_no_stdin_when_nothing_is_pending(stage):
    """The relay's quiet path does not parse the payload at all: a payload the body could not parse costs the same."""
    stage.reset()
    a = stage.run_hook(RELAY, dump(envelope(sid=SID_A)))
    b = stage.run_hook(RELAY, b"\xff\xfe not utf-8 \x00\x01")
    assert (a.rc, a.out, a.launches) == (b.rc, b.out, b.launches) == (0, "", 0)


# =============================================================================================================================
# BOUNDED: a stdin that never reaches EOF must not hold a hook for longer than its body would (rb-1568, , ).
# =============================================================================================================================

VARS = {RELAY: "STOP_SIGNAL_RELAY_STDIN_TIMEOUT_S", REMINDER: "ITERATION_CLOSE_REMINDER_STDIN_TIMEOUT_S"}
HOLD_BOUND = 2       # seconds, handed to the hook through its body's own variable
HOLD_LATEST = 3.2    # a hook that honours the bound is done by now; one that waits for it twice (its own, then the body's) is not
HOLD_GIVE_UP = 6     # a hook still running here is hung
HOLD_CASES = [
    ("relay, nothing pending", RELAY, None),
    ("relay, a stop pending (the unchanged path)", RELAY, _stop()),
    ("reminder", REMINDER, None),
]
BOUND_CASES = [("3", "3"), ("0", "10"), ("abc", "10"), ("1.5", "10"), ("-4", "10"), ("", "10"), (None, "10")]
BY_NAME = {s.name: s for s in SCENARIOS}
FALLBACK_SCENARIOS = ["relay quiet, bound session", "relay pending for the caller emits", "reminder quiet, plain command",
                      "reminder iteration-close completed emits", "reminder name only in a grep command"]


def hold_open(st: Stage, hook: str):
    """Run the hook on a stdin that is held open and never written or closed: (rc, seconds), rc None if it hung."""
    script = (st.root / "core" / "scripts" / hook).as_posix()
    p = subprocess.Popen([BASH, script], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         env=st.env({VARS[hook]: str(HOLD_BOUND)}), cwd=str(st.root), start_new_session=True)
    t0 = time.monotonic()
    try:
        rc = p.wait(timeout=HOLD_GIVE_UP)
    except subprocess.TimeoutExpired:
        rc = None
        os.killpg(p.pid, signal.SIGKILL)
        p.wait()
    took = time.monotonic() - t0
    for f in (p.stdin, p.stdout, p.stderr):
        f.close()
    return rc, took


def hold_case_problems(st: Stage, case) -> list:
    name, hook, setup = case
    st.reset()
    if setup:
        setup(st)
    rc, took = hold_open(st, hook)
    if rc is None:
        return [f"{name}: still running after {HOLD_GIVE_UP} s on a stdin that never closes"]
    if rc != 0:
        return [f"{name}: rc {rc}"]
    if took > HOLD_LATEST:
        return [f"{name}: took {took:.1f} s for a {HOLD_BOUND} s bound"]
    return []


def hold_problems(st: Stage, hooks=None) -> list:
    return [p for c in HOLD_CASES if hooks is None or c[1] in hooks for p in hold_case_problems(st, c)]


def bound_problems(st: Stage, hooks=None) -> list:
    """The bound handed to `timeout` is the body's variable, ten when it is unset, and never a value `timeout` reads as no bound."""
    problems = []
    for hook, var in VARS.items():
        if hooks is not None and hook not in hooks:
            continue
        for value, want in BOUND_CASES:
            st.reset()
            extra = {"PATH": st.path_for("logging")}
            if value is not None:
                extra[var] = value
            st.run_hook(hook, dump(envelope(sid=SID_A, command="ls")), extra_env=extra)
            got = st.timeout_log.read_text().split()
            if got != [want]:
                problems.append(f"{hook} {var}={value!r}: timeout was given {got}, wanted [{want!r}]")
    return problems


def fallback_problems(st: Stage, hooks=None) -> list:
    """Where no bound can be had the call takes the unchanged path: nothing was read first, so the body sees the whole payload."""
    problems = []
    for sname in FALLBACK_SCENARIOS:
        s = BY_NAME[sname]
        if hooks is not None and s.hook not in hooks:
            continue
        for label, extra in (("no timeout on PATH", {"PATH": st.path_for("absent")}),
                             ("a timeout that cannot run cat", {"PATH": st.path_for("failing")}),
                             ("an MSYS host", {"PATH": st.path_for("logging"), "OSTYPE": "msys", "MIND_SKIP_PY_SHIM": "1"}),
                             ("a Cygwin host", {"PATH": st.path_for("logging"), "OSTYPE": "cygwin", "MIND_SKIP_PY_SHIM": "1"})):
            st.reset()
            if s.setup:
                s.setup(st)
            payload = s.payload(st)
            oracle = st.run_body(s.hook, payload)
            got = st.run_hook(s.hook, payload, extra_env=extra)
            tag = f"{s.name} / {label}"
            if got.rc != 0:
                problems.append(f"{tag}: rc {got.rc}")
            if label.endswith("host"):
                called = st.timeout_log.read_text().split()
                if called:
                    problems.append(f"{tag}: timeout was called with {called}, a Windows pipe read cannot be bounded by it")
                continue
            if not _same_but_age(got.out, oracle.out):
                problems.append(f"{tag}: stdout differs: hook {got.out[:80]!r} body {oracle.out[:80]!r}")
            if s.must_emit and not got.out:
                problems.append(f"{tag}: positive control: the hook printed nothing")
            relay_with_nothing_to_say = s.hook == RELAY and label.startswith("a timeout that") and s.quiet
            if not relay_with_nothing_to_say and got.launches < 1:
                problems.append(f"{tag}: the unchanged path did not run (no interpreter started)")
    return problems


def marker_problems(st: Stage, hooks=None) -> list:
    """Under the hook dispatcher a child's stdin always reaches EOF, and HOOK_DISPATCHER_STDIN_EOF=1 says so (): on an
    MSYS or Cygwin host that value, and no other, takes the fast path, so a quiet call starts no interpreter there either."""
    problems = []
    for sname in FALLBACK_SCENARIOS:
        s = BY_NAME[sname]
        if hooks is not None and s.hook not in hooks:
            continue
        for host in ("msys", "cygwin"):
            for marker, lifted in (("1", True), ("0", False), ("yes", False)):
                st.reset()
                if s.setup:
                    s.setup(st)
                extra = {"PATH": st.path_for("logging"), "OSTYPE": host, "MIND_SKIP_PY_SHIM": "1", "HOOK_DISPATCHER_STDIN_EOF": marker}
                got = st.run_hook(s.hook, s.payload(st), extra_env=extra)
                tag = f"{s.name} / {host} host, marker {marker!r}"
                if got.rc != 0:
                    problems.append(f"{tag}: rc {got.rc}")
                want = ["10"] if lifted and (s.hook == REMINDER or s.quiet) else []
                called = st.timeout_log.read_text().split()
                if called != want:
                    problems.append(f"{tag}: timeout was given {called}, wanted {want}")
                if lifted and s.quiet and got.launches:
                    problems.append(f"{tag}: a quiet call started {got.launches} interpreter(s)")
    return problems


@pytest.mark.parametrize("case", HOLD_CASES, ids=[c[0] for c in HOLD_CASES])
def test_a_stdin_that_never_closes_ends_the_hook_at_the_bound(stage, case):
    assert not hold_case_problems(stage, case)


def test_the_bound_is_the_bodys_variable_with_ten_as_the_default(stage):
    assert not bound_problems(stage)


def test_where_no_bound_can_be_had_the_unchanged_path_runs(stage):
    assert not fallback_problems(stage)


def test_under_the_dispatcher_an_msys_host_takes_the_fast_path(stage):
    assert not marker_problems(stage)


# =============================================================================================================================
# MUTANTS: each load-bearing line, broken in a copy. The corpus must go red for every one.
# =============================================================================================================================

RELAY_TEXT = (CORE_SCRIPTS / RELAY).read_text(encoding="utf-8")
REMINDER_TEXT = (CORE_SCRIPTS / REMINDER).read_text(encoding="utf-8")

MUTANTS = {
    "relay looks in sessions/ instead of session/": {RELAY: [("/*/session/stop-requested", "/*/sessions/stop-requested")]},
    "relay looks beside the hook instead of two levels up": {RELAY: [("_ssr_base=$_ssr_dir/../..", "_ssr_base=$_ssr_dir/..")]},
    "relay's agents parent drifts": {RELAY: [('_APD="agents"', '_APD="agentz"')]},
    "relay ignores its agents parent": {RELAY: [('[ -n "$_APD" ] && _ssr_base=$_ssr_base/$_APD', ":")]},
    "relay forgets dotglob": {RELAY: [("shopt -s dotglob", "shopt -u dotglob")]},
    "relay trusts a slash-less $0": {RELAY: [("*) _ssr_dir=. ;;", "*) _ssr_dir=${_ssr_dir} ;;")]},
    "relay never drains stdin": {RELAY: [('timeout "$_ssr_tmo" cat >/dev/null', ":")]},
    "relay always quiet": {RELAY: [("_ssr_pending=1", "_ssr_pending=0")]},
    "relay tests -f instead of -e": {RELAY: [('[ -e "$_ssr_f" ]', '[ -f "$_ssr_f" ] && [ -s "$_ssr_f" ]')]},
    # the second file the fast path must see (): without it a pending notice is never judged, so never delivered
    "relay's fast path ignores the loop-stall notice": {RELAY: [(' "$_ssr_base"/*/session/loop-stall-notice', "")]},
    "relay looks for the notice in sessions/": {RELAY: [("/*/session/loop-stall-notice", "/*/sessions/loop-stall-notice")]},
    "reminder drops the iteration-close name": {REMINDER: [("*iteration-close.sh*|", "")]},
    "reminder drops the recurring-close name": {REMINDER: [("*recurring-close.sh*|", "")]},
    "reminder drops the escape branch": {REMINDER: [("*'\\u'*", "*'\\uXXXXXXXX'*")]},
    "reminder never puts the payload back": {REMINDER: [("exec 0< <(printf '%s' \"$_icr_payload\")", ":")]},
    "reminder puts back a stripped payload": {REMINDER: [("printf '%s' \"$_icr_payload\"", "printf '%s' \"${_icr_payload:0:20}\"")]},
    # the bound on the stdin read (rb-1568)
    "relay drains without a bound": {RELAY: [('timeout "$_ssr_tmo" cat >/dev/null', "cat >/dev/null")]},
    "reminder reads without a bound": {REMINDER: [('$(timeout "$_icr_tmo" cat;', "$(cat;")]},
    "relay's bound is not the body's variable": {RELAY: [("${STOP_SIGNAL_RELAY_STDIN_TIMEOUT_S:-10}", "${STOP_SIGNAL_RELAY_STDIN_TIMEOUT_X:-10}")]},
    "reminder's bound is not the body's variable": {
        REMINDER: [("${ITERATION_CLOSE_REMINDER_STDIN_TIMEOUT_S:-10}", "${ITERATION_CLOSE_REMINDER_STDIN_TIMEOUT_X:-10}")]},
    "relay's default bound is not ten": {RELAY: [("_TIMEOUT_S:-10}", "_TIMEOUT_S:-99}")]},
    "reminder's default bound is not ten": {REMINDER: [("_TIMEOUT_S:-10}", "_TIMEOUT_S:-99}")]},
    "relay takes a zero bound": {RELAY: [("[[ $_ssr_tmo =~ ^[1-9][0-9]*$ ]] || _ssr_tmo=10", ":")]},
    "reminder takes a zero bound": {REMINDER: [("[[ $_icr_tmo =~ ^[1-9][0-9]*$ ]] || _icr_tmo=10", ":")]},
    "relay ignores MSYS": {RELAY: [("msys*|cygwin*) ;;", "nomatch*) ;;")]},
    "reminder ignores MSYS": {REMINDER: [("msys*|cygwin*) ;;", "nomatch*) ;;")]},
    "relay takes the fast path with no timeout": {RELAY: [("if command -v timeout >/dev/null; then", "if true; then")]},
    "reminder gives up when timeout cannot run": {REMINDER: [("            000)", "            *)")]},
    "reminder carries on after the bound fires": {REMINDER: [("124) exit 0 ;;", "124) ;;")]},
    # the dispatcher's marker (): its exact value, and nothing else, lifts the MSYS exclusion
    "relay ignores the dispatcher's marker": {RELAY: [('[ "${HOOK_DISPATCHER_STDIN_EOF:-}" = 1 ] && _ssr_os=dispatched', ":")]},
    "relay takes any marker value": {RELAY: [('"${HOOK_DISPATCHER_STDIN_EOF:-}" = 1 ]', '-n "${HOOK_DISPATCHER_STDIN_EOF:-}" ]')]},
    "reminder ignores the dispatcher's marker": {REMINDER: [('[ "${HOOK_DISPATCHER_STDIN_EOF:-}" = 1 ] && _icr_os=dispatched', ":")]},
    "reminder takes any marker value": {REMINDER: [('"${HOOK_DISPATCHER_STDIN_EOF:-}" = 1 ]', '-n "${HOOK_DISPATCHER_STDIN_EOF:-}" ]')]},
}


@pytest.mark.parametrize("name", list(MUTANTS))
def test_mutant_is_caught(tmp_path, name):
    patch = MUTANTS[name]
    st = Stage(tmp_path, "mutant", patch=patch)
    hooks = set(patch)
    red = [s.name for s in SCENARIOS if s.hook in hooks and check(st, s)]
    # cheapest evidence first: the held-open runs take seconds each and only the mutants of the bound need them
    for probe in (lambda: drain_problems(st), lambda: bound_problems(st, hooks), lambda: fallback_problems(st, hooks),
                  lambda: marker_problems(st, hooks), lambda: hold_problems(st, hooks)):
        if red:
            break
        red = probe()
    assert red, f"mutant survived: {name}"


def test_no_other_difference_from_the_baseline_commit(tmp_path):
    """HOOK_BASELINE_REF=<ref>: the old wrappers, from git, must print what the new ones print on the whole corpus."""
    ref = os.environ.get("HOOK_BASELINE_REF")
    if not ref:
        pytest.skip("set HOOK_BASELINE_REF=<commit before u11> to compare against the old wrappers")
    old = Stage(tmp_path, "old", baseline_ref=ref)
    new = Stage(tmp_path, "new")
    for s in SCENARIOS:
        for st in (old, new):
            st.reset()
            if s.setup:
                s.setup(st)
        payload = s.payload(new)
        kw = {"cwd": new.root / "core" / "scripts"} if s.cwd_relative else {}
        a = old.run_hook(s.hook, payload, **({"cwd": old.root / "core" / "scripts"} if s.cwd_relative else {}))
        b = new.run_hook(s.hook, payload, **kw)
        assert (a.rc, a.out, a.err) == (b.rc, b.out, b.err), s.name


# =============================================================================================================================
# The relay's `_APD` is a by-hand copy of AGENTS_PARENT_DIR, so it is a registered sync site (agent-dir-resolution.md).
# =============================================================================================================================

CHECKER = CORE_SCRIPTS / "check-agents-parent-dir-sync.py"
SITE = "core/scripts/stop-signal-relay.sh"


def _checker_sites():
    import importlib.util
    spec = importlib.util.spec_from_file_location("check_agents_parent_dir_sync", CHECKER)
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


def test_the_relay_is_a_registered_sync_site_for_the_agents_parent():
    _, sites = _checker_sites()
    entry = dict(sites).get(SITE)
    assert entry is not None, f"{SITE} inlines _APD by hand and must be in check-agents-parent-dir-sync.py SITES"
    assert {key for _, key in entry} == {"AGENTS_PARENT_DIR"}


def test_the_checker_passes_on_a_staged_copy_of_the_real_tree(tmp_path):
    # the control for the mutants below: a drift reported there is the mutation's, not another site's
    out, rc = _run_checker(_staged_checker_tree(tmp_path))
    assert rc == 0 and out.startswith("PASS: all "), out


@pytest.mark.parametrize("pattern,replacement,expect", [
    (r'^_APD="[^"]*"', '_APD="agentz"', 'AGENTS_PARENT_DIR="agentz" drifted'),
    (r'^_APD="[^"]*"\n', "", "pattern not found for AGENTS_PARENT_DIR"),
], ids=["apd-drifted", "apd-deleted"])
def test_the_checker_catches_a_drifted_or_missing_constant_in_the_relay(tmp_path, pattern, replacement, expect):
    import re
    root = _staged_checker_tree(tmp_path)
    target = root / SITE
    text = target.read_text(encoding="utf-8")
    mutated = re.sub(pattern, replacement, text, flags=re.MULTILINE)
    assert mutated != text, "control: the mutation must change the script"
    target.write_text(mutated, encoding="utf-8")
    out, rc = _run_checker(root)
    assert rc == 1 and SITE in out and expect in out, out
