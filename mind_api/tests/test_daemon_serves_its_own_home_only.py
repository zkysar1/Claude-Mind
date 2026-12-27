"""A daemon serves its own home only: not one that was renamed, and not a copy of it.

Found 2026-12-24 on synthetic homes, with the daemon running all the while:
  * after "mv mind my-mind" every command in my-mind reached the old daemon through
    mind_api/state/daemon.port. Its stores are absolute paths, so it found none: 20 lessons, 12
    guardrails and 7 aspirations read as 0, each with rc 0, and a new lesson went into a folder that
    the daemon made at the old path;
  * after "cp -a mind trial" the copy's commands reached the original's daemon the same way, so a
    lesson written in the copy landed in the original, and only there.

Pinned on a real process running main(), and on the clients (_runtime.sh, _rt.py, _daemon_host_hold.sh):
  * renamed: every request is refused, health too, nothing appears at the old path, and it exits 0;
  * another directory at the path: the same, and nothing is written there;
  * a copy: refused, and nothing lands in the original, which goes on being served;
  * the shell client reads the refusal as "replace the daemon and send it again", and the launchers'
    check says of a copy's pid file that its pid is not to be signalled;
  * with MIND_API_TOKEN set all of this holds for whoever brings the token, the start command included,
    and nobody else is told anything: no path that a stranger names is looked at;
  * the controls: the home itself is served, also through a symlink, and so are a git worktree that was
    given the port file, a path that means nothing here, and a request that names no home.
"""
from __future__ import annotations

import http.server
import os
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time
import types
import urllib.error
import urllib.request
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPTS = REPO / "core" / "scripts"
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from mind_api.src import lifecycle  # noqa: E402

BOUND_S = 60  # a few seconds on a quiet box: imports and the route table

DRIVER = """
import pathlib, sys, time
sys.path.insert(0, __REPO__)
sys.path.insert(0, __SCRIPTS__)
from mind_api.src import __main__ as m

root = pathlib.Path(sys.argv[1])
m._project_root = lambda: root
for _name in ("_load_env_local", "_apply_environment_registry", "_ensure_owncloud_roots"):
    setattr(m, _name, lambda *a, **k: None)
m._SUPERSEDE_CHECK_SECONDS = float(sys.argv[2])
m._start_owncloud_sync_thread = lambda *a, **k: None

if len(sys.argv) > 3:  # the serving loop holds still in its first heartbeat until the test removes this file
    _beat, held = m.lifecycle.touch_host_marker, pathlib.Path(sys.argv[3])
    def _first_beat(project_root):
        m.lifecycle.touch_host_marker = _beat
        held.touch()
        while held.exists():
            time.sleep(0.01)
        _beat(project_root)
    m.lifecycle.touch_host_marker = _first_beat
sys.exit(m.main([]))
"""

_DROP = ("RUNTIME_DIR", "MIND_API_PORT", "MIND_API_BIND", "MIND_API_TOKEN", "OWNCLOUD_SWEEP_OWNER",
         "MIND_WORLD", "MIND_META", "WORLD_PATH", "META_PATH")

pytestmark = pytest.mark.skipif(
    os.name == "nt", reason="Windows does not rename the directory of a running process")


@pytest.fixture
def start(project_root, tmp_path):
    """start(): a daemon serving project_root. Its loop stands still after the first look around, until the test
    removes tmp_path/"held", so each request has to notice by itself what has happened to the home.
    start(check) looks around every `check` seconds. With a token it wants that of every caller.
    Returns (process, port, stderr file)."""
    driver, err = tmp_path / "mind_api.src.py", tmp_path / "child.err"  # its command line names it, as a daemon's does
    driver.write_text(DRIVER.replace("__REPO__", repr(str(REPO))).replace("__SCRIPTS__", repr(str(SCRIPTS))),
                      encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if k not in _DROP}
    env["STORAGE_BACKEND"] = "local"
    port_file = project_root / "mind_api" / "state" / "daemon.port"
    lock = port_file.with_name("daemon.spawn.lock")  # held until the start is through: a copy made before that loses it midway
    procs = []

    def go(check=None, token=None):
        held = [] if check else [tmp_path / "held"]
        env.update({"MIND_API_TOKEN": token} if token else {})
        with err.open("wb") as fh:
            proc = subprocess.Popen([sys.executable, str(driver), str(project_root), str(check or 0.1), *map(str, held)],
                                    cwd=str(project_root), env=env, stdout=subprocess.DEVNULL, stderr=fh)
        procs.append(proc)
        deadline = time.monotonic() + BOUND_S
        while not (port_file.is_file() and port_file.read_text(encoding="utf-8").strip()):
            assert proc.poll() is None, err.read_text(encoding="utf-8", errors="replace")[-1500:]
            assert time.monotonic() < deadline, "the daemon never started"
            time.sleep(0.05)
        port = int(port_file.read_text(encoding="utf-8"))
        while _ask(port, "GET", "/v1/admin/health")[0] is None or lock.exists() or held and not held[0].exists():
            assert time.monotonic() < deadline, "the daemon never answered"
            time.sleep(0.05)
        return proc, port, err

    yield go
    for proc in procs:
        proc.kill()
        proc.wait(10)


TOKEN = 'a "token" of its own'


def _ask(port, method, path, body=None, home=None, token=None):
    """(status, text), or (None, reason) when nobody answers. home: the caller's, as the clients name it."""
    headers = {"X-Mind-Agent": "alpha", "Content-Type": "text/plain", **({"Authorization": f"Bearer {token}"} if token else {})}
    if home is not None:
        headers["X-Mind-Home"] = os.fsencode(home).decode("latin-1")
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=body, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, resp.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8")
    except OSError as e:
        return None, repr(e)


LINE = "a line that must not get lost"
REQUESTS = [("GET", "/v1/admin/health", None), ("GET", "/v1/board/read?channel=general", None),
            ("POST", "/v1/board/post?channel=general", LINE.encode("utf-8"))]


def _board(home):
    return (home / "world" / "board" / "general.jsonl").read_text(encoding="utf-8")


@pytest.mark.parametrize("replaced", [False, True], ids=["renamed", "another directory at the path"])
def test_every_request_is_refused_and_nothing_appears_at_the_old_path(start, project_root, replaced):
    proc, port, err = start()
    project_root.rename(project_root.with_name("my-mind"))
    if replaced:
        project_root.mkdir()
    for method, path, body in REQUESTS:
        status, text = _ask(port, method, path, body)
        assert (status, "home_moved" in text) == (421, True), (method, path, status, text)
    assert not replaced and not project_root.exists() or replaced and not list(project_root.iterdir())
    assert LINE not in _board(project_root.with_name("my-mind"))
    assert proc.poll() is None


def test_it_stops_by_itself_and_the_old_path_stays_free(start, project_root, tmp_path):
    proc, _port, err = start()
    project_root.rename(project_root.with_name("my-mind"))
    (tmp_path / "held").unlink()  # it goes on with a heartbeat that it had begun before the rename
    try:
        rc = proc.wait(timeout=BOUND_S)
    except subprocess.TimeoutExpired:
        rc = None
    text = err.read_text(encoding="utf-8", errors="replace")
    assert rc == 0, f"rc={rc} (None = still serving a home that was renamed)\n{text[-1500:]}"
    assert "is no longer at its path; shutting down" in text, text[-1500:]
    assert not project_root.exists(), sorted(str(p) for p in project_root.rglob("*"))


def _copy(home, name):
    """What "cp -a" leaves: every file is there twice, the daemon's pointer files too."""
    return Path(shutil.copytree(home, home.with_name(name), symlinks=True))


def test_a_copy_is_refused_and_the_original_is_served_on(start, project_root):
    proc, port, _err = start(0.1)
    (project_root / ".git").mkdir()  # a clone, and so is its copy
    copy = _copy(project_root, "Kopie für Zoë ☃")
    for method, path, body in REQUESTS:
        status, text = _ask(port, method, path, body, home=copy)
        assert (status, "home_copied" in text) == (421, True), (method, path, status, text)
    assert LINE not in _board(project_root) + _board(copy)
    for method, path, body in REQUESTS:
        assert _ask(port, method, path, body, home=project_root)[0] == 200, (method, path)
    assert LINE in _board(project_root) and LINE not in _board(copy)
    other = _copy(project_root, "other")
    (other / "mind_api" / "state" / "daemon.port").write_text(str(port + 1), encoding="utf-8")
    assert _ask(port, "GET", "/v1/admin/health", home=other)[0] == 200  # a daemon of its own: no proof of a copy
    assert proc.poll() is None


@pytest.mark.parametrize("then", ["its daemon is starting", "its daemon is there"])
def test_a_command_of_a_copy_that_had_read_the_old_port_is_refused_too(start, project_root, then):
    """The copy's first command is refused and starts a daemon there, which replaces the copied port file. A
    second command had read the old port before that, and arrives after it."""
    proc, port, _err = start(0.1)
    copy = _copy(project_root, "trial")
    theirs = copy / "mind_api" / "state" / "daemon.port"
    assert _ask(port, "GET", "/v1/admin/health", home=copy)[0] == 421
    if then == "its daemon is starting":
        theirs.unlink()
    else:
        theirs.write_text(str(port + 1), encoding="utf-8")
    for method, path, body in REQUESTS:
        status, text = _ask(port, method, path, body, home=copy)
        assert (status, "home_copied" in text) == (421, True), (method, path, status, text)
    assert LINE not in _board(project_root)
    theirs.unlink(missing_ok=True)
    theirs.symlink_to(project_root / "mind_api" / "state" / "daemon.port")
    assert _ask(port, "GET", "/v1/admin/health", home=copy)[0] == 200  # somebody wants it to use this daemon now
    assert _ask(port, "GET", "/v1/admin/health", home=project_root)[0] == 200 and proc.poll() is None


@pytest.mark.parametrize("what", ["renamed", "copied"])
def test_who_brings_no_token_is_told_nothing_and_no_path_that_they_name_is_looked_at(start, project_root, what):
    _proc, port, _err = start(token=TOKEN)
    home = _copy(project_root, "trial") if what == "copied" else project_root.rename(project_root.with_name("my-mind"))
    for method, path, body in REQUESTS:
        for token in (None, "another"):
            status, text = _ask(port, method, path, body, home=home, token=token)
            assert status == 401 and "home" not in text, (method, path, token, status, text)
        status, text = _ask(port, method, path, body, home=home, token=TOKEN)
        assert status == 421 and "home_" in text, (method, path, status, text)


def test_the_controls_are_served(start, project_root, tmp_path):
    proc, port, _err = start(0.1)
    link = tmp_path / "link"
    link.symlink_to(project_root)
    worktree = tmp_path / "worktree"
    (worktree / "mind_api" / "state").mkdir(parents=True)
    (worktree / "mind_api" / "state" / "daemon.port").symlink_to(project_root / "mind_api" / "state" / "daemon.port")
    by_hand = _copy(project_root, "by-hand")  # a git worktree that was given a copy of the port file
    (by_hand / ".git").write_text(f"gitdir: {project_root}/.git/worktrees/by-hand\n", encoding="utf-8")
    for home in (None, "", project_root, link, worktree, by_hand, tmp_path / "no-such-home", "relative/home", "C:\\Users\\me\\mind"):
        for method, path, body in REQUESTS:
            assert _ask(port, method, path, body, home=home)[0] == 200, (home, method, path)
    time.sleep(1.0)  # about ten looks of its own
    assert proc.poll() is None


def _in_shell(home, script, **extra):
    """The last line that `script` prints, run with home's state files, as a wrapper of that home runs."""
    state = home / "mind_api" / "state"
    env = {k: v for k, v in os.environ.items() if k not in _DROP}
    env.update(WHERE=str(home), RT_DIR=str(state), RT_PORT_FILE=str(state / "daemon.port"),
               RT_NO_AUTOSPAWN="1", MIND_AGENT="alpha", **extra)
    out = subprocess.run(["bash", "-c", script], cwd=str(home), env=env, capture_output=True, text=True, timeout=120)
    return (out.stdout.strip().splitlines() or [out.stderr[-1500:]])[-1]


ASK = f"""
source {shlex.quote(str(SCRIPTS / "_runtime.sh"))}
PROJECT_ROOT="$WHERE"  # sourced from here, it names this repo; in a home it names the home
rc=0; _rt_curl_capture "$HOW" /v1/board/read --query channel=general || rc=$?
_rt_resend_safe "$HOW" && safe=yes || safe=no
rt_is_up && up=yes || up=no
echo "rc=$rc safe=$safe up=$up"
"""
WHOSE = f"""
source {shlex.quote(str(SCRIPTS / "_daemon_host_hold.sh"))}
daemon_host_hold "$RT_DIR/daemon.pid"; echo "$_dhh_state"
"""


def _token(how, home):
    """The daemon has a token: none, one in the caller's environment, or one in the .env.local of `home`."""
    if how == ".env.local":
        (home / ".env.local").write_text(f"MIND_API_TOKEN={TOKEN}\n", encoding="utf-8")
    return ({"token": TOKEN} if how else {}), ({"MIND_API_TOKEN": TOKEN} if how == "environment" else {})


tokens = pytest.mark.parametrize("token", [None, "environment", ".env.local"], ids=["no token", "token in the environment", "token in .env.local"])


@tokens
@pytest.mark.parametrize("method", ["GET", "POST"])
@pytest.mark.parametrize("what", ["renamed", "copied"])
def test_the_shell_client_replaces_the_daemon_and_sends_it_again(start, project_root, method, what, token):
    daemons, callers = _token(token, project_root)
    start(**daemons)
    if what == "renamed":
        home = project_root.rename(project_root.with_name("my-mind"))
    else:
        home = _copy(project_root, "my trial")
        assert _in_shell(project_root, ASK, HOW="GET", **callers) == "rc=0 safe=yes up=yes"  # the original's own client
    assert _in_shell(home, ASK, HOW=method, **callers) == "rc=3 safe=yes up=no"


@tokens
def test_a_launcher_in_a_copy_does_not_signal_the_original_daemon(start, project_root, token):
    daemons, callers = _token(token, project_root)
    start(**daemons)
    copy = _copy(project_root, "my trial")
    assert _in_shell(copy, WHOSE, **callers) == "stale"  # its files may go, its pid is not signalled
    assert _in_shell(project_root, WHOSE, **callers) == "local"
    renamed = project_root.rename(project_root.with_name("my-mind"))
    assert _in_shell(renamed, WHOSE, **callers) == "local"  # its own daemon still: the launcher replaces it


def test_the_python_client_names_its_home_whatever_the_folder_is_called(start, project_root):
    _proc, port, _err = start()
    copy = _copy(project_root, "Kopie für Zoë ☃")
    for home, want in ((project_root, "200"), (copy, "421")):
        client = home / "core" / "scripts" / "_rt.py"
        client.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(SCRIPTS / "_rt.py", client)
        env = {k: v for k, v in os.environ.items() if k not in _DROP and not k.startswith("RT_")}
        out = subprocess.run([sys.executable, "-c", "import sys; sys.path.insert(0, sys.argv[1]); import _rt\n"
                              "try: _rt.rt_call('GET', '/v1/admin/health'); print(200)\n"
                              "except _rt.RtError as e: print(e.status)", str(client.parent)],
                             env=env, capture_output=True, text=True, timeout=120)
        assert out.stdout.strip() == want, (home, out.stdout, out.stderr[-1500:])


@tokens
def test_the_start_command_takes_no_other_homes_daemon_for_its_own(start, project_root, token):
    daemons, callers = _token(token, project_root)
    _proc, port, _err = start(**daemons)
    script = (SCRIPTS / "mind-api-start.sh").read_text(encoding="utf-8")
    check = re.search(r"^_healthy_and_writable\(\) \{\n.*?^\}\n", script, re.M | re.S).group(0)
    ask = (f'source {shlex.quote(str(SCRIPTS / "_daemon_host_hold.sh"))}\n_log() {{ :; }}\nPROJECT_ROOT="$WHERE"\n{check}\n'
           f'_healthy_and_writable {port} && echo running || echo start one')
    assert _in_shell(project_root, ask, **callers) == "running"
    assert _in_shell(_copy(project_root, "trial"), ask, **callers) == "start one"
    if token == "environment":  # without it nobody knows whose daemon answers: one that answers is running, as ever
        assert _in_shell(_copy(project_root, "no token"), ask) == "running"
    assert _in_shell(project_root.rename(project_root.with_name("my-mind")), ask, **callers) == "start one"


def test_a_hook_names_the_home_it_runs_in(project_root):
    named = []

    class Listener(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            named.append(self.headers.get("X-Mind-Home", ""))
            self.send_response(409)
            self.end_headers()

        def log_message(self, *args):
            pass

    home = _copy(project_root, "Kopie für Zoë ☃")
    for folder in ("core/scripts", "mind_api/state"):
        (home / folder).mkdir(parents=True, exist_ok=True)
    shutil.copy(SCRIPTS / "_hook_eval.sh", home / "core" / "scripts")
    server = http.server.HTTPServer(("127.0.0.1", 0), Listener)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        (home / "mind_api" / "state" / "daemon.port").write_text(str(server.server_port))
        payload = '{"session_id":"s1","hook_event_name":"PostToolUse","tool_name":"Bash"}'
        _in_shell(home, f'source "$WHERE/core/scripts/_hook_eval.sh"\nhook_eval_try some-hook PostToolUse <<< {shlex.quote(payload)}')
    finally:
        server.shutdown()
        server.server_close()
    assert [Path(os.fsdecode(name.encode("latin-1"))).samefile(home) for name in named] == [True]


def test_only_a_moved_home_reads_as_moved(monkeypatch, tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(lifecycle, "_home", None)
    assert lifecycle.home_moved() is False  # nothing was remembered, as in a test's own server
    lifecycle.hold_home(home)
    fd = lifecycle._home[0]
    try:
        assert lifecycle.home_moved() is False

        def refuse(_path):
            raise PermissionError(13, "Permission denied")
        with monkeypatch.context() as m:
            m.setattr(lifecycle.os, "stat", refuse)
            assert lifecycle.home_moved() is False  # an unreadable answer stops nothing
        home.rename(tmp_path / "elsewhere")
        assert lifecycle.home_moved() is True
        (tmp_path / "elsewhere").rename(home)
        assert lifecycle.home_moved() is False
    finally:
        os.close(fd)


def test_the_home_that_git_bash_names_is_read_as_windows_says_it():
    for named, native in (("/c/Users/Zoë/my mind", "c:/Users/Zoë/my mind"), ("/D/mind", "D:/mind"), ("C:/Users/me", None),
                          ("C:\\Users\\me", None), ("/home/me/mind", None), ("//server/share/mind", None), ("/c", None), ("", None)):
        assert lifecycle._from_git_bash(named) == (named if native is None else native)


def test_on_windows_a_home_is_looked_up_under_the_name_that_windows_knows(monkeypatch, tmp_path):
    """The case itself runs on Windows only (test_lifecycle_ownership.py). Here only the name that is looked up counts."""
    home = tmp_path / "mind"
    (home / "mind_api" / "state").mkdir(parents=True)
    (home / "mind_api" / "state" / "daemon.port").write_text("8700")
    copy, asked = _copy(home, "trial"), []
    monkeypatch.setattr(lifecycle, "_from_git_bash", lambda named: asked.append(named) or str(copy))
    assert not lifecycle.home_copied("/c/trial", home) and asked == []
    monkeypatch.setattr(lifecycle, "os", types.SimpleNamespace(**{**vars(os), "name": "nt"}))
    assert lifecycle.home_copied("/c/trial", home) and asked == ["/c/trial"]


def test_a_home_is_no_copy_of_itself_wherever_its_port_file_lies(monkeypatch, tmp_path):
    """With RUNTIME_DIR set, the home still has an older port file, and a pinned port makes both read the same."""
    home, runtime = tmp_path / "mind", tmp_path / "runtime"
    for folder in (home / "mind_api" / "state", runtime):
        folder.mkdir(parents=True)
        (folder / "daemon.port").write_text("8700")
    (tmp_path / "link").symlink_to(home)
    monkeypatch.setenv("RUNTIME_DIR", str(runtime))
    assert lifecycle.home_copied(str(_copy(home, "trial")), home)
    assert not lifecycle.home_copied(str(home), home)
    assert not lifecycle.home_copied(str(tmp_path / "link"), home)
