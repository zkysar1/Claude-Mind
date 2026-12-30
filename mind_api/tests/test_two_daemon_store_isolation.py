"""Two daemons on one box: a neighbour Mind's shell cannot read or write the first Mind's stores ().

The sidecar recipe on a game server runs one mind-api daemon per Mind on the SAME box, all on
loopback. server.py's FR-4 bearer check (MIND_API_TOKEN set -> every request must present a
matching Authorization: Bearer) is the door; this test is the proof it is a door BETWEEN Minds,
not just against anonymous callers: two real daemon processes, two homes, two tokens, and the
second Mind's shell trying both the read and the write against the first Mind's daemon.

The single-daemon auth tests (test_runtime_auth.py) cannot show this: they set MIND_API_TOKEN
in the pytest process, and server.py reads the variable PER REQUEST from the shared os.environ,
so two in-process daemons would both see one token. Each daemon here is a SUBPROCESS with its
own environment, the shape the recipe gives on a game server (mind-api@<instance> with its own
EnvironmentFile copy), and each serves its own home from its own mind_api/state/daemon.port.

Routes exercised are the ones the goal names: the board (GET /v1/board/read, POST /v1/board/post —
a channel file under <world>/board/) and the journal store (GET /v1/journal/read). The
X-Mind-Home header is caller-chosen and authenticates nothing (server.py:317), so the test also
pins that naming the neighbour's home does not open the first Mind's daemon.

Local harness only: no live server, no shared daemon.port, no real stores.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from contextlib import contextmanager
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPTS = REPO / "core" / "scripts"
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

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
sys.exit(m.main([]))
"""

_DROP = ("RUNTIME_DIR", "MIND_API_PORT", "MIND_API_BIND", "MIND_API_TOKEN", "OWNCLOUD_SWEEP_OWNER",
         "MIND_WORLD", "MIND_META", "WORLD_PATH", "META_PATH")

pytestmark = pytest.mark.skipif(os.name == "nt",
                                reason="subprocess daemon harness is POSIX-shaped here")

TOKEN_A = "token-of-the-first-mind"
TOKEN_B = "token-of-the-neighbour-mind"
NEIGHBOUR_LINE = "NEIGHBOUR-MIND-WROTE-THIS-LINE"
OWN_LINE = "THE-OWN-MIND-WROTE-THIS-LINE"


def _copy(home: Path, name: str) -> Path:
    """What "cp -a" leaves: every file twice (the _copy helper of test_daemon_serves_its_own_home_only)."""
    return Path(shutil.copytree(home, home.with_name(name), symlinks=True))


def _ask(port: int, method: str, path: str, body=None, home=None, token=None):
    """(status, text), or (None, reason) when nobody answers. home: the caller's, as the clients name it."""
    headers = {"X-Mind-Agent": "alpha", "Content-Type": "text/plain",
               **({"Authorization": f"Bearer {token}"} if token else {})}
    if home is not None:
        headers["X-Mind-Home"] = os.fsencode(home).decode("latin-1")
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=body, method=method,
                                 headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, resp.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8")
    except OSError as e:
        return None, repr(e)


def _board(home: Path) -> str:
    return (home / "world" / "board" / "general.jsonl").read_text(encoding="utf-8")


class _TwoDaemons:
    """start(home, token): a daemon subprocess serving `home` with its OWN MIND_API_TOKEN.
    Returns (process, port). Each subprocess has its own environment, so the two tokens never
    meet — the same isolation the recipe gives two mind-api@ instances on one server."""

    def __init__(self, project_root: Path, tmp_path: Path):
        self._project_root = project_root
        self._tmp_path = tmp_path
        self._procs: list[subprocess.Popen] = []
        driver = tmp_path / "mind_api.src.py"
        driver.write_text(DRIVER.replace("__REPO__", repr(str(REPO)))
                          .replace("__SCRIPTS__", repr(str(SCRIPTS))), encoding="utf-8")
        base_env = {k: v for k, v in os.environ.items() if k not in _DROP}
        base_env["STORAGE_BACKEND"] = "local"
        self._base_env = base_env

    def start(self, home: Path, token: str):
        tmp_path = self._tmp_path
        port_file = home / "mind_api" / "state" / "daemon.port"
        err = tmp_path / f"child-{home.name}.err"
        env = dict(self._base_env, MIND_API_TOKEN=token)
        driver = tmp_path / "mind_api.src.py"
        with err.open("wb") as fh:
            proc = subprocess.Popen(
                [sys.executable, str(driver), str(home), "0.1"],
                cwd=str(home), env=env, stdout=subprocess.DEVNULL, stderr=fh)
        self._procs.append(proc)
        deadline = time.monotonic() + BOUND_S
        while not (port_file.is_file() and port_file.read_text(encoding="utf-8").strip()):
            assert proc.poll() is None, err.read_text(encoding="utf-8", errors="replace")[-1500:]
            assert time.monotonic() < deadline, "the daemon never started"
            time.sleep(0.05)
        port = int(port_file.read_text(encoding="utf-8"))
        # One answered request is enough: the wait loop of the home-only test accepts any status
        # (health is itself behind the token, so 401 here means "it is answering", not "it is up").
        while _ask(port, "GET", "/v1/admin/health")[0] is None:
            assert time.monotonic() < deadline, "the daemon never answered"
            time.sleep(0.05)
        return proc, port

    def kill_all(self):
        for proc in self._procs:
            proc.kill()
            proc.wait(10)
        self._procs.clear()


@pytest.fixture
def two_daemons(project_root, tmp_path):
    td = _TwoDaemons(project_root, tmp_path)
    yield td
    td.kill_all()


def test_the_neighbour_minds_shell_cannot_read_or_write_the_first_minds_stores(two_daemons, project_root, tmp_path):
    """Outcome 1 of , on a local two-daemon harness.

    Mind A's daemon carries TOKEN_A; Mind B's daemon carries TOKEN_B. B's shell — the neighbour —
    tries A's daemon with B's token, with no token, and with the home header naming B: every one
    is refused, and nothing B sends lands in A's stores. A's own shell still works, and B's own
    daemon serves B's stores to B alone."""
    neighbour = _copy(project_root, "neighbour-mind")
    proc_a, port_a = two_daemons.start(project_root, TOKEN_A)
    proc_b, port_b = two_daemons.start(neighbour, TOKEN_B)
    assert port_a != port_b

    # --- B's shell READS A's stores: refused without A's token, in both shapes --------------
    for token in (TOKEN_B, None):
        status, _text = _ask(port_a, "GET", "/v1/board/read?channel=general", token=token)
        assert status == 401, (token, status)
        status, _text = _ask(port_a, "GET", "/v1/journal/read", token=token)
        assert status == 401, (token, status)
    # The home header is caller-chosen and authenticates nothing: naming B's home does not open A.
    status, _text = _ask(port_a, "GET", "/v1/board/read?channel=general", home=neighbour, token=TOKEN_B)
    assert status == 401

    # --- B's shell WRITES to A's stores: refused, and nothing lands --------------------------
    status, _text = _ask(port_a, "POST", "/v1/board/post?channel=general",
                         body=NEIGHBOUR_LINE.encode("utf-8"), token=TOKEN_B)
    assert status == 401
    status, _text = _ask(port_a, "POST", "/v1/board/post?channel=general",
                         body=NEIGHBOUR_LINE.encode("utf-8"), token=None)
    assert status == 401
    # A JSONL store append with B's token: the bearer check runs BEFORE any handler, so the body
    # never reaches the store — 401 whatever the body says.
    status, _text = _ask(port_a, "POST", "/v1/store/append?store=journal",
                         body=json.dumps({"key_events": ["neighbour-was-here"]}).encode("utf-8"),
                         token=TOKEN_B)
    assert status == 401
    assert NEIGHBOUR_LINE not in _board(project_root)
    assert "neighbour-was-here" not in (
        project_root / "agents" / "alpha" / "journal.jsonl").read_text(encoding="utf-8")

    # --- A's own shell still works with A's token (the control that proves the 401s are not
    #     "everything is refused" but "only A's token gets in") ------------------------------
    status, text = _ask(port_a, "GET", "/v1/board/read?channel=general", token=TOKEN_A)
    assert status == 200
    # The seeded board messages (msg-1 hello, msg-2 working on ) are readable — the
    # positive control shows real data, not an empty-file 200.
    assert "msg-1" in text and "hello" in text
    status, _text = _ask(port_a, "POST", "/v1/board/post?channel=general",
                         body=OWN_LINE.encode("utf-8"), token=TOKEN_A)
    assert status == 200
    assert OWN_LINE in _board(project_root)
    # Journal read with a flag (bare read returns 400 missing_flag_error, which is a handler
    # response, not an auth refusal): A's token + ?latest=1 returns the seeded session record.
    status, text = _ask(port_a, "GET", "/v1/journal/read?latest=1", token=TOKEN_A)
    assert status == 200
    assert '"session"' in text  # the seeded journal has session 1 and 2

    # --- B's own daemon serves B's stores to B alone: the pair is not crossed ----------------
    status, _text = _ask(port_b, "GET", "/v1/board/read?channel=general", token=TOKEN_B)
    assert status == 200
    status, _text = _ask(port_b, "GET", "/v1/board/read?channel=general", token=TOKEN_A)
    assert status == 401
    # And A's daemon never served B's write either: B's board file is untouched by this test.
    assert NEIGHBOUR_LINE not in _board(neighbour)

    assert proc_a.poll() is None and proc_b.poll() is None


def test_a_tokenless_daemon_still_answers_everyone_on_its_own_box(two_daemons, project_root):
    """Back-compat control (NFR-1): a daemon with NO token keeps the pre-FR-4 behaviour —
    every local caller is answered. This is the shape every game-server Mind has TODAY, and the
    reason the recipe fix (Part B) must give each Mind a token, not merely rely on the loopback."""
    neighbour = _copy(project_root, "neighbour-mind")
    _proc_a, port_a = two_daemons.start(project_root, TOKEN_A)
    _proc_b, port_b = two_daemons.start(neighbour, "")  # empty token = unset: no auth
    status, _text = _ask(port_b, "GET", "/v1/board/read?channel=general", token=None)
    assert status == 200
    status, _text = _ask(port_b, "GET", "/v1/board/read?channel=general", token=TOKEN_A)
    assert status == 200  # a token nobody asked for is simply ignored when none is set
    # The same neighbour call against A's token-ful daemon is still refused (the door works):
    status, _text = _ask(port_a, "GET", "/v1/board/read?channel=general", token=TOKEN_B)
    assert status == 401