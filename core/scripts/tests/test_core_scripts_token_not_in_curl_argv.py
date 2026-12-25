"""The daemon bearer token reaches curl on STDIN as a config, never in curl's argv ().

WHY THIS FILE EXISTS. A header argument (-H "Authorization: Bearer $tok") is part of the child curl's command
line, which every local process can read from /proc/<pid>/cmdline for the life of the call. Two framework
scripts did exactly that with MIND_API_TOKEN: owncloud-push-on-write.sh (the PostToolUse hook that runs after
every governed Edit, plus the re-push recipe it prints for the model to run) and owncloud-endpoint-flip.sh
(its authenticated health retry). Each now hands the token to curl as a config on stdin (-K -).

A third site is core/scripts/_runtime.sh, sourced by every daemon wrapper: rt_curl (one bearer per call, and
the call may carry a request body on stdin) and five health probes. Where stdin is already the body, the token
reaches curl as a config on a private fd (-K /dev/fd/3, fed by a here-string: no process, no argv). The one
place that keeps the header argument is a Windows-class OSTYPE, where a native curl may not be able to open
/dev/fd (untestable here); the test for that branch pins the residual on purpose, so lifting it is a decision
and not an accident.

HOW IT IS PINNED. The shipped scripts run unmodified against a loopback fake daemon with the REAL curl. A
recorder placed first on PATH logs every curl invocation's argv and then execs the real curl, so stdin passes
through untouched. Two properties are asserted together, because either alone is cheap to satisfy:
  delivery   the fake daemon received `Authorization: Bearer <token>` (a header lost on the way would read 401)
  hygiene    no recorded argv token holds the token, and the config is read from stdin (`-K -`)
The predicate is itself pinned (test_the_predicate_has_teeth): the old call shape must register as a
token-in-argv, or a zero from every other case would mean nothing.
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR.parent))
sys.path.insert(0, str(SCRIPT_DIR))

from _bash_helpers import BASH  # noqa: E402
# Imported rather than copied, so a change to either harness reaches this file too.
from test_owncloud_endpoint_flip import TOOL as FLIP_TOOL, _fake_root  # noqa: E402
from test_owncloud_push_on_write import _model_context, _run_shim  # noqa: E402

# POSIX-only by construction: the recorder is a bash script named `curl`, resolved through PATH.
REAL_CURL = shutil.which("curl") if os.name == "posix" else None
pytestmark = pytest.mark.skipif(REAL_CURL is None, reason="POSIX curl required")

TOKEN = "TOKSENTINEL0a1b2c3d4e5f60718293a4b5c6d7e8f9"

RECORDER = """#!/usr/bin/env bash
{ printf 'CALL\\n'; printf 'ARG\\t%s\\n' "$@"; } >> "$CURL_ARGV_LOG"
exec "$REAL_CURL" "$@"
"""


def _recorder(tmp_path):
    """(env additions, log path): a curl on PATH that records its argv, then runs the real curl."""
    bin_dir = tmp_path / "recorder-bin"
    bin_dir.mkdir()
    curl = bin_dir / "curl"
    curl.write_text(RECORDER)
    curl.chmod(curl.stat().st_mode | stat.S_IXUSR)
    log = tmp_path / "curl-argv.log"
    env = {"PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "CURL_ARGV_LOG": str(log), "REAL_CURL": REAL_CURL}
    return env, log


def _calls(log):
    """One argv list (without the program name) per recorded curl invocation."""
    calls = []
    if not log.exists():
        return calls
    for line in log.read_text().splitlines():
        if line == "CALL":
            calls.append([])
        elif line.startswith("ARG\t"):
            calls[-1].append(line[4:])
    return calls


def _token_in_argv(argv):
    return any(TOKEN in arg for arg in argv)


def _config_on_stdin(argv):
    return "-K" in argv and argv[argv.index("-K") + 1] == "-"


@contextlib.contextmanager
def _daemon(responder):
    """A loopback fake daemon. responder(method, path, authorization) -> (status, body dict)."""
    seen = []

    class _Handler(BaseHTTPRequestHandler):
        def _answer(self):
            auth = self.headers.get("Authorization")
            seen.append((self.command, self.path, auth))
            status, body = responder(self.command, self.path, auth)
            data = json.dumps(body).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        do_GET = do_POST = _answer

        def log_message(self, *args):
            pass

    srv = HTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        yield srv.server_address[1], seen
    finally:
        srv.shutdown()
        srv.server_close()


def test_the_predicate_has_teeth(tmp_path):
    """The pre-fix call shape must register as a token-in-argv, and the recorder must stay transparent."""
    env, log = _recorder(tmp_path)
    with _daemon(lambda *a: (200, {})) as (port, seen):
        subprocess.run(["curl", "-s", "-H", f"Authorization: Bearer {TOKEN}", f"http://127.0.0.1:{port}/x"],
                       env={**os.environ, **env}, check=True, stdin=subprocess.DEVNULL, timeout=30)
    (old,) = _calls(log)
    assert _token_in_argv(old) and not _config_on_stdin(old)
    assert seen == [("GET", "/x", f"Bearer {TOKEN}")], "the recorder must pass the real curl's header through"


# ── owncloud-push-on-write.sh ────────────────────────────────────────────────────────────────────────────

def _hook(tmp_path, port, rec_env, *, token_env="", token_file=""):
    """Run the shipped hook against the fake daemon. The token comes from the env var or from .env.local."""
    world = tmp_path / "world"
    (world / "conventions").mkdir(parents=True)
    target = world / "conventions" / "x.md"
    target.write_text("x\n", encoding="utf-8")
    port_file = tmp_path / "daemon.port"
    port_file.write_text(str(port), encoding="utf-8")
    env_local = tmp_path / "token-env.local"
    env_local.write_text("STORAGE_BACKEND=own-cloud\n" + (f"MIND_API_TOKEN={token_file}\n" if token_file else ""),
                         encoding="utf-8")
    extra = dict(rec_env)
    # An empty value overrides any MIND_API_TOKEN inherited from the box running this suite.
    extra.update(MIND_API_TOKEN=token_env, OWNCLOUD_PUSH_HOOK_PORT_FILE=str(port_file),
                 OWNCLOUD_PUSH_HOOK_ENV_LOCAL=str(env_local))
    return _run_shim(tmp_path, backend="own-cloud", file_path=str(target), world=world, dryrun=False,
                     extra_env=extra)


@pytest.mark.parametrize("source", ["env", "env-file"])
def test_hook_sends_the_token_on_stdin_never_in_argv(tmp_path, source):
    env, log = _recorder(tmp_path)
    ok = (200, {"ok": True, "pushed": 1})
    with _daemon(lambda *a: ok) as (port, seen):
        r = _hook(tmp_path, port, env, token_env=TOKEN if source == "env" else "",
                  token_file=TOKEN if source == "env-file" else "")
    assert r.returncode == 0, r.stderr[-400:]
    # delivery: the daemon authenticated the call, so the header survived the move off argv
    assert [(m, a) for m, _, a in seen] == [("POST", f"Bearer {TOKEN}")], (seen, r.stdout, r.stderr[-400:])
    (call,) = _calls(log)
    assert not _token_in_argv(call), "the token is in curl's argv"
    assert _config_on_stdin(call), f"the config is not read from stdin: {call}"
    assert any(arg.startswith("http://127.0.0.1:") and "/v1/admin/owncloud-sync-file?path=" in arg for arg in call)
    assert TOKEN not in r.stdout + r.stderr, "the token reached the hook's output"


def test_hook_without_a_token_sends_no_header_and_no_config(tmp_path):
    """The token-less regime (a daemon that skips its auth gate) is byte-identical to before."""
    env, log = _recorder(tmp_path)
    with _daemon(lambda *a: (200, {"ok": True, "pushed": 1})) as (port, seen):
        r = _hook(tmp_path, port, env)
    assert r.returncode == 0, r.stderr[-400:]
    assert [(m, a) for m, _, a in seen] == [("POST", None)], seen
    (call,) = _calls(log)
    assert "-K" not in call and not _token_in_argv(call)


def _recipe_from(context):
    """The re-push command the hook hands the model: everything after the guard citation that introduces it."""
    marker = "guard-5478): "
    assert marker in context, context
    return context.split(marker, 1)[1]


@pytest.mark.parametrize("status, body, tail", [
    (500, {"ok": False, "error": "sync failed: boom"}, "HTTP 500"),
    (404, {"error": "not found"}, "no daemon answered"),
], ids=["daemon-push-failed", "no-route-cli-fallback-failed"])
def test_printed_repush_recipe_keeps_the_token_out_of_argv(tmp_path, status, body, tail):
    """The recipe is run by the model or an operator, so a header argument in it recreates the exposure there."""
    env, log = _recorder(tmp_path)
    with _daemon(lambda *a: (status, body)) as (port, seen):
        r = _hook(tmp_path, port, env, token_env=TOKEN)
        context = _model_context(r)
        assert context and tail in context, (r.stdout, r.stderr[-400:])
        assert TOKEN not in context, "the token is printed in the recipe"
        recipe = _recipe_from(context)
        before = len(seen)
        ran = subprocess.run([BASH, "-c", recipe], capture_output=True, text=True, timeout=60,
                             stdin=subprocess.DEVNULL, env={**os.environ, **env, "MIND_API_TOKEN": TOKEN})
    assert ran.returncode == 0, (ran.stdout, ran.stderr[-400:])
    # delivery: the recipe authenticated, and the daemon answered it
    assert [a for _, _, a in seen[before:]] == [f"Bearer {TOKEN}"], seen
    assert f"HTTP {status}" in ran.stdout
    recipe_call = _calls(log)[-1]
    assert not _token_in_argv(recipe_call), "the recipe puts the token in curl's argv"
    assert _config_on_stdin(recipe_call), recipe_call
    assert TOKEN not in ran.stdout + ran.stderr


# ── owncloud-endpoint-flip.sh ────────────────────────────────────────────────────────────────────────────

def test_flip_status_authenticates_with_the_token_on_stdin(tmp_path):
    """daemon_health asks unauthenticated first and retries with the token only when that answer is not ok."""
    root = _fake_root(tmp_path, f"STORAGE_BACKEND=own-cloud\nMIND_API_TOKEN={TOKEN}\n")
    state = root / "mind_api" / "state"
    state.mkdir(parents=True)
    ok = {"ok": True, "pid": 4242, "storage_backend": "OwnCloudBackend", "storage_endpoint": "http://store.invalid:9000"}

    def responder(method, path, auth):
        return (200, ok) if auth == f"Bearer {TOKEN}" else (401, {"error": "unauthorized"})

    env, log = _recorder(tmp_path)
    run_env = {k: v for k, v in os.environ.items() if k != "STORAGE_S3_ENDPOINT_URL"}
    run_env.update(env, REPO_ROOT=str(root))
    with _daemon(responder) as (port, seen):
        (state / "daemon.port").write_text(str(port))
        r = subprocess.run([BASH, FLIP_TOOL.as_posix(), "--status"], cwd=str(root), env=run_env,
                           capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
    assert r.returncode == 0, (r.stdout, r.stderr[-400:])
    out = json.loads(r.stdout.strip().splitlines()[-1])
    # delivery: only the authenticated retry can produce these fields
    assert (out["daemon_pid"], out["daemon_storage_backend"]) == ("4242", "OwnCloudBackend"), out
    assert [a for _, _, a in seen] == [None, f"Bearer {TOKEN}"], seen
    first, retry = _calls(log)
    assert "-K" not in first and not _token_in_argv(first)
    assert _config_on_stdin(retry) and not _token_in_argv(retry), retry
    assert TOKEN not in r.stdout + r.stderr


# ── _runtime.sh: rt_curl and the five health probes ─────────────────────────────────────────────────────────

REPO = SCRIPT_DIR.parents[2]
RUNTIME = SCRIPT_DIR.parent / "_runtime.sh"
SHA = "0123456789abcdef0123456789abcdef01234567"
# The census pattern for a header argument that names a credential: case-insensitive, and tolerant of the
# backslash-escaped quote a printed recipe uses.
HEADER_ARG = re.compile(
    r"(-H|--header)[\s=]+[\"']?(\\|\"|')*(Authorization|[A-Za-z-]*api-?key|X-Auth[A-Za-z-]*)", re.I)


@contextlib.contextmanager
def _fr4_daemon(required=TOKEN):
    """A loopback daemon that behaves like FR-4: 401 unless the request carries `Bearer <required>` (None
    answers every request). It decodes a chunked body, which is how curl sends a body read from stdin, and
    records every request as a dict: method, path, auth (None when absent) and the body bytes."""
    seen = []

    class _Handler(BaseHTTPRequestHandler):
        def _answer(self):
            if self.headers.get("Transfer-Encoding", "").lower() == "chunked":
                body = b""
                while True:
                    size = int(self.rfile.readline().strip() or b"0", 16)
                    if size == 0:
                        self.rfile.readline()
                        break
                    body += self.rfile.read(size)
                    self.rfile.readline()
            else:
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            auth = self.headers.get("Authorization")
            seen.append({"method": self.command, "path": self.path, "auth": auth, "body": body})
            ok = required is None or auth == f"Bearer {required}"
            data = json.dumps({"ok": True, "git_head_sha": SHA} if ok else {"error": "unauthorized"}).encode("utf-8")
            self.send_response(200 if ok else 401)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        do_GET = do_POST = _answer

        def log_message(self, *args):
            pass

    srv = HTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        yield srv.server_address[1], seen
    finally:
        srv.shutdown()
        srv.server_close()


def _rt(tmp_path, port, rec_env, snippet, *, token=TOKEN, ostype=None, extra_env=None):
    """Source the REAL _runtime.sh and run `snippet` against the fake daemon (guard-920: the production shape,
    never a re-implementation). Every RT_* path is pinned into tmp_path BEFORE the source, so nothing here can
    reach the live daemon's pid or port file."""
    state = tmp_path / "mind_api" / "state"
    state.mkdir(parents=True, exist_ok=True)
    (state / "daemon.port").write_text(str(port), encoding="utf-8")
    (tmp_path / ".git").mkdir(exist_ok=True)
    (tmp_path / ".git" / "HEAD").write_text(SHA + "\n", encoding="utf-8")
    scripts = tmp_path / "core" / "scripts"
    scripts.mkdir(parents=True, exist_ok=True)
    shutil.copy(RUNTIME.parent / "_daemon_host_hold.sh", scripts / "_daemon_host_hold.sh")
    # PROJECT_ROOT is set AFTER the source, as test_health_probe_bearer.py does: the file resolves it itself
    # when sourced, and the token and git-HEAD reads below use it at CALL time.
    script = (f'source "{RUNTIME.as_posix()}" >/dev/null 2>&1 || true\n'
              f'PROJECT_ROOT="{tmp_path.as_posix()}"\n{snippet}\n')
    env = {**os.environ, **rec_env, "RT_DIR": str(state), "MIND_API_TOKEN": token, "RT_NO_AUTOSPAWN": "1"}
    # The staleness flags are per-shell once-markers that a parent wrapper exports. One in the ambient env makes
    # rt_check_staleness return before it ever runs curl (measured: RT_STALENESS_WARNED=1 -> "curl never ran").
    for name in ("RT_PORT_FILE", "RT_PID_FILE", "RT_PARENT_PID_FILE", "RT_SPAWN_LOG",
                 "RT_STALENESS_WARNED", "RT_STALENESS_RESTART_PENDING", "RT_STALENESS_RESTARTED"):
        env.pop(name, None)
    if ostype:
        env["OSTYPE"] = ostype
    env.update(extra_env or {})
    return subprocess.run([BASH, "-c", script], capture_output=True, text=True, env=env, cwd=str(REPO),
                          timeout=120, stdin=subprocess.DEVNULL)


def _assert_delivered_off_argv(calls, seen, *, token=TOKEN):
    """Delivery AND hygiene in one place, because either alone is cheap to satisfy."""
    assert calls, "curl never ran"
    assert [s["auth"] for s in seen] == [f"Bearer {token}"] * len(calls), seen
    for call in calls:
        assert not _token_in_argv(call), f"the token is in curl's argv: {call}"


def test_the_runtime_header_pattern_has_teeth():
    """The census pattern must flag both pre-fix shapes, or a clean scan of _runtime.sh would mean nothing."""
    for line in ('    [ -n "$_rt_htok" ] && _RT_HEALTH_AUTH=( -H "Authorization: Bearer ${_rt_htok}" )',
                 '    [ -n "$_rt_tok" ] && headers+=( -H "Authorization: Bearer ${_rt_tok}" )',
                 'curl -s -H \\"authorization: Bearer $T\\" "$URL"'):
        assert HEADER_ARG.search(line), line
    assert not HEADER_ARG.search('curl -K /dev/fd/3 "$@" 3<<<"header = \\"Authorization: Bearer ${_rt_b}\\""')


def test_runtime_sh_keeps_one_live_header_argument_and_it_is_in_the_windows_branch():
    lines = RUNTIME.read_text(encoding="utf-8").splitlines()
    live = [i for i, line in enumerate(lines) if HEADER_ARG.search(line) and not line.lstrip().startswith("#")]
    assert len(live) == 1, [lines[i] for i in live]
    arm = [i for i, line in enumerate(lines) if "msys*|cygwin*|win32*)" in line]
    assert len(arm) == 1 and 0 < live[0] - arm[0] <= 3, (arm, live)


def test_rt_curl_without_a_body_authenticates_and_keeps_the_token_out_of_argv(tmp_path):
    env, log = _recorder(tmp_path)
    with _fr4_daemon() as (port, seen):
        r = _rt(tmp_path, port, env, 'rt_curl GET /v1/ping; echo "rc=$?"')
    assert r.stdout.endswith("rc=0\n"), (r.stdout, r.stderr[-400:])
    _assert_delivered_off_argv(_calls(log), seen)
    assert len(_calls(log)) == 1
    assert TOKEN not in r.stdout + r.stderr


BODIES = {
    "plain-json": '{"title": "plain", "n": 1}',
    "awkward-bytes": '@alpha - "quoted" \\ back\nline2\r\n\ttab é \U0001d518 $(echo hi) `bt` ${X}\n',
    "large-128k": "0123456789abcdef" * 8192,
}


@pytest.mark.parametrize("name", sorted(BODIES))
def test_rt_curl_with_a_body_keeps_the_body_on_stdin_and_the_token_off_argv(tmp_path, name):
    """The body already owns stdin (), so the config cannot: it rides a private fd, and the body must
    still arrive byte-exact, a leading @ included."""
    body = BODIES[name]
    body_file = tmp_path / "body.bin"
    body_file.write_bytes(body.encode("utf-8"))
    env, log = _recorder(tmp_path)
    snippet = ('body="$(cat "$BODY_FILE"; printf x)"; body="${body%x}"\n'  # sentinel idiom: trailing newlines survive
               'rt_curl POST /v1/echo --body-string "$body"; echo "rc=$?"')
    with _fr4_daemon() as (port, seen):
        r = _rt(tmp_path, port, env, snippet, extra_env={"BODY_FILE": str(body_file)})
    assert r.stdout.endswith("rc=0\n"), (r.stdout[-300:], r.stderr[-400:])
    calls = _calls(log)
    assert len(calls) == 1, calls
    _assert_delivered_off_argv(calls, seen)
    assert [s["body"] for s in seen] == [body.encode("utf-8")], "the body did not arrive byte-exact"
    assert "--data-binary" in calls[0] and "@-" in calls[0], calls[0]


@pytest.mark.parametrize("probe", ["rt_is_up", "rt_curl_silent_health", "rt_daemon_is_fresh",
                                   "rt_check_staleness", "rt_daemon_kill"])
def test_each_health_probe_authenticates_and_keeps_the_token_out_of_argv(tmp_path, probe):
    env, log = _recorder(tmp_path)
    dummy = None
    try:
        if probe == "rt_daemon_kill":
            # A throwaway child stands in for the daemon, is named as one and works in this home; the guard below refuses to
            # run unless RT_PID_FILE resolves inside tmp_path, so this can never signal the live daemon.
            dummy = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", "mind_api.src"], cwd=tmp_path)
            pid_file = tmp_path / "mind_api" / "state" / "daemon.pid"
            pid_file.parent.mkdir(parents=True, exist_ok=True)
            pid_file.write_text(str(dummy.pid), encoding="utf-8")
        snippet = (f'case "$RT_PID_FILE" in "{tmp_path.as_posix()}"/*) ;; *) echo "UNSAFE:$RT_PID_FILE"; exit 9;; esac\n'
                   f'{probe}; echo "rc=$?"')
        with _fr4_daemon() as (port, seen):
            r = _rt(tmp_path, port, env, snippet)
    finally:
        if dummy is not None:
            dummy.kill()
            dummy.wait()
    assert "UNSAFE" not in r.stdout, r.stdout
    _assert_delivered_off_argv(_calls(log), seen)
    if probe in ("rt_is_up", "rt_curl_silent_health", "rt_daemon_is_fresh"):
        assert r.stdout.strip().endswith("rc=0"), (probe, r.stdout, r.stderr[-400:])


@pytest.mark.parametrize("what", ["no-body", "body", "probe"])
def test_token_less_box_sends_no_header_and_no_config(tmp_path, what):
    """The token-less regime is byte-identical to before: no -K, no Authorization, nothing on the wire."""
    snippet = {"no-body": "rt_curl GET /v1/ping", "body": 'rt_curl POST /v1/echo --body-string "{}"',
               "probe": "rt_is_up"}[what]
    env, log = _recorder(tmp_path)
    with _fr4_daemon(required=None) as (port, seen):
        r = _rt(tmp_path, port, env, snippet + '; echo "rc=$?"', token="")
    assert r.stdout.strip().endswith("rc=0"), (r.stdout, r.stderr[-400:])
    (call,) = _calls(log)
    assert "-K" not in call and not any("Authorization" in arg for arg in call), call
    assert [s["auth"] for s in seen] == [None]


def test_a_token_holding_config_metacharacters_arrives_intact(tmp_path):
    """The token is written into a quoted config string, so a quote or backslash in it must be escaped."""
    weird = 'w"q\\b' + TOKEN
    env, log = _recorder(tmp_path)
    with _fr4_daemon(required=weird) as (port, seen):
        r = _rt(tmp_path, port, env, 'rt_curl GET /v1/ping; echo "rc=$?"', token=weird)
    assert r.stdout.endswith("rc=0\n"), (r.stdout, r.stderr[-400:])
    assert [s["auth"] for s in seen] == [f"Bearer {weird}"], seen
    (call,) = _calls(log)
    assert not _token_in_argv(call), call


def _injection_token(target):
    """A token that adds an `output=` directive if its newline survives into the config. Two shapes defeat it, both
    measured with the newline escape removed: a QUOTED directive (the helper escapes every quote, so curl gets a
    literal backslash-quote file name and writes nothing), and a trailing newline (rt_curl reads the token with
    $(...), which strips it, so the template's closing quote lands on the file name: `injected.txt"`). Hence an
    unquoted directive and a comment line as the tail."""
    return f"x\noutput={target.as_posix()}\n#end"


def test_the_injection_predicate_has_teeth(tmp_path):
    """curl really does read a newline inside a quoted config string as a new directive. Without this, the absent
    file in the next test could mean the mechanism does not exist, and that test would pass whatever the helper does."""
    target = tmp_path / "injected.txt"
    config = f'header = "Authorization: Bearer {_injection_token(target)}"'
    with _fr4_daemon(required=None) as (port, _seen):
        subprocess.run([BASH, "-c", 'curl -s -K /dev/fd/3 "$URL" 3<<<"$CONFIG"'], capture_output=True, timeout=30,
                       stdin=subprocess.DEVNULL, env={**os.environ, "URL": f"http://127.0.0.1:{port}/x", "CONFIG": config})
    assert target.exists(), "an unescaped newline no longer starts a config directive: the next test is vacuous"


def test_a_token_cannot_inject_a_config_directive(tmp_path):
    """A newline in the token must not start a new config line: `output=...` would make curl write a file."""
    target = tmp_path / "injected.txt"
    env, log = _recorder(tmp_path)
    with _fr4_daemon(required=None) as (port, seen):
        _rt(tmp_path, port, env, 'rt_curl GET /v1/ping; echo "rc=$?"', token=_injection_token(target))
    assert _calls(log), "curl never ran, so the absence below proves nothing"
    assert not list(tmp_path.glob("injected.txt*")), "a newline in the token became a config directive"


def test_windows_class_ostype_keeps_the_header_argument(tmp_path):
    """DOCUMENTED RESIDUAL, pinned on purpose. A native Windows curl may not be able to open /dev/fd/N, and that
    cannot be tested from here. A config curl cannot read is a hard failure (curl 8.5.0 exits 26 and sends
    nothing), so every daemon call on such a box would fail. So a Windows-class OSTYPE keeps -H. Lifting that is
    a decision and must change this test."""
    env, log = _recorder(tmp_path)
    with _fr4_daemon() as (port, seen):
        r = _rt(tmp_path, port, env, 'rt_curl GET /v1/ping; echo "rc=$?"', ostype="msys")
    assert r.stdout.endswith("rc=0\n"), (r.stdout, r.stderr[-400:])
    assert [s["auth"] for s in seen] == [f"Bearer {TOKEN}"], seen
    (call,) = _calls(log)
    assert _token_in_argv(call) and "-K" not in call, call


@pytest.mark.parametrize("token, ostype", [("", None), (TOKEN, None), (TOKEN, "msys")],
                         ids=["token-less", "posix-token", "windows-token"])
def test_curls_failure_status_reaches_the_caller(tmp_path, token, ostype):
    """rt_is_up answers "is the daemon up" from curl's exit status alone, so every branch of the helper must hand
    that status back. One that swallowed it would read a dead daemon as live, and nothing would ever respawn it."""
    env, log = _recorder(tmp_path)
    with _fr4_daemon() as (port, _seen):
        pass  # the server is closed on exit, so this port now refuses connections
    r = _rt(tmp_path, port, env, 'rt_is_up; echo "rc=$?"', token=token, ostype=ostype)
    assert _calls(log), "curl never ran, so its status proves nothing"
    assert re.search(r"rc=[1-9]\d*$", r.stdout.strip()), (r.stdout, r.stderr[-400:])
