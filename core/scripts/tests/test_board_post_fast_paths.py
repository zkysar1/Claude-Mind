"""board-post.sh and the write guard launch fewer processes, with the same answers ().

Every guarded write runs subagent-write-guard.sh in a fresh bash, and every board post
started python four times. Three of those costs were not needed for the usual call:

  * the guard wrapper found its own directory with $(cd $(dirname $0) && pwd) and its
    script's native path with cygpath. Callers pass an absolute /-separated path, so the
    directory is ${0%/*} and /x/... is X:/...; any other spelling keeps the old route;
  * board-post.sh launched python to check for a JSON-object body on every post, but that
    check can refuse only a body that starts with { and ends with } once stripped;
  * _extract_id launched python to read the id out of the daemon's reply.

Pinned here against the real scripts, with logging stand-ins for dirname, cygpath, curl
and the python launcher on PATH (the curl stand-in is the daemon, so nothing reaches a
real one):

  * the guard wrapper exits as the guard script itself does, for marked, unmarked,
    researcher and non-harness callers, from an absolute, a relative and a native path, with
    and without MSYS_NO_PATHCONV=1; on the absolute route it reaches neither dirname nor
    cygpath (the relative route reaches dirname, so the stand-ins are seen when used; its
    cygpath call depends on where pwd lands, a drive path or a mount such as /tmp);
  * board-post.sh refuses the same bodies as the python check, and starts that check only
    for a body holding both braces;
  * board-post.sh prints the id python would print, and its warnings, for every reply shape,
    and starts python for the id only when the reply is not the plain shape.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))

from _runtime_bash import BASH  # noqa: E402  guard-580: never a bare "bash" argv[0]

WINDOWS = os.name == "nt"
LAUNCHER = "py" if WINDOWS else "python3"
MARKER = "\n\x1f__RT_STATUS__:"
# The line board-post.sh prints the id on is the one python's print wrote to a pipe:
# CRLF from Windows python (text-mode stdout), which is what a Windows shell launches.
EOL = "\r\n" if WINDOWS else "\n"

# The guard's own env names (subagent-write-guard.py; PYTEST_CURRENT_TEST exempts a
# test run from its layer 2), and everything else in the runner's environment that
# would change a verdict or reach a live daemon.
_SCRUB = ("PYTEST_CURRENT_TEST", "CLAUDECODE", "ZAKCODE_SESSION", "MIND_SID", "MIND_SUBAGENT_ROLE",
          "MIND_WRITE_OVERRIDE", "MSYS_NO_PATHCONV", "MIND_API_TOKEN", "RT_DIR",
          "RT_PORT_FILE", "RT_PID_FILE", "RT_STALENESS_WARNED", "RT_STALENESS_RESTART_PENDING",
          "RT_STALENESS_RESTARTED")

CALLERS = {
    "marked-parent": {"CLAUDECODE": "1", "MIND_SID": "sid-test"},
    "unmarked-harness": {"CLAUDECODE": "1"},
    "researcher": {"CLAUDECODE": "1", "MIND_SID": "sid-test", "MIND_SUBAGENT_ROLE": "researcher"},
    "non-harness": {},
}


def _bash_path(p) -> str:
    s = str(p).replace("\\", "/")
    if len(s) > 1 and s[1] == ":":
        s = "/" + s[0].lower() + s[2:]
    return s


def _real(cmd: str) -> str:
    """Where bash finds cmd on the runner's PATH, before any stand-in is added."""
    r = subprocess.run([BASH, "-c", f"type -P {cmd}"], capture_output=True, text=True)
    return r.stdout.strip()


def _stand_ins(tmp_path: Path) -> Path:
    """bin/ with dirname, cygpath and the python launcher that log, then run the real one,
    and a curl that answers as the daemon from STUB_REPLY / STUB_STATUS."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in ("dirname", "cygpath"):
        real = _real(name)
        if real:
            (bin_dir / name).write_text(
                "#!/usr/bin/env bash\n"
                f'echo "{name}" >> "$SHIM_LOG"\n'
                f'exec "{real}" "$@"\n', encoding="utf-8", newline="\n")
    real_py = _bash_path(shutil.which(LAUNCHER))
    (bin_dir / LAUNCHER).write_text(
        "#!/usr/bin/env bash\n"
        'case "$*" in\n'
        '    *"s = sys.stdin.read().strip()"*) tag=json-body-check ;;\n'
        '    *"resp = json.load(sys.stdin)"*) tag=extract-id ;;\n'
        '    *outbound_data_class*) tag=data-class-gate ;;\n'
        '    *subagent-write-guard*) tag=write-guard ;;\n'
        '    *) tag=other ;;\n'
        'esac\n'
        'echo "python $tag" >> "$SHIM_LOG"\n'
        f'exec "{real_py}" "$@"\n', encoding="utf-8", newline="\n")
    (bin_dir / "curl").write_text(
        "#!/usr/bin/env bash\n"
        'case "$*" in\n'
        '    */v1/admin/health*) printf \'{"status":"ok"}\'; exit 0 ;;\n'
        'esac\n'
        'echo "curl $*" >> "$SHIM_LOG"\n'
        'cat > /dev/null\n'
        'cat "$STUB_REPLY"\n'
        'printf \'\\n\\037__RT_STATUS__:%s\' "${STUB_STATUS:-200}"\n',
        encoding="utf-8", newline="\n")
    for f in bin_dir.iterdir():
        f.chmod(0o755)    # a POSIX shell skips a PATH entry without the exec bit; Windows ignores it
    return bin_dir


def _env(tmp_path: Path, bin_dir: Path, extra: dict) -> dict:
    env = {k: v for k, v in os.environ.items() if k not in _SCRUB}
    env["SHIM_DIR"] = _bash_path(bin_dir)
    env["SHIM_LOG"] = _bash_path(tmp_path / "shims.log")
    env.update(extra)
    return env


# Git for Windows' bash.exe puts /mingw64/bin and /usr/bin at the front of PATH as it
# starts, ahead of anything the caller set, so a stand-in named curl or dirname would
# never be found. Prepend the stand-ins inside that shell and run the script from there.
_TRAMPOLINE = 'export PATH="$SHIM_DIR:$PATH"; exec bash "$@"'


def _run_stood_in(argv, env, cwd, stdin=None):
    return subprocess.run([BASH, "-c", _TRAMPOLINE, "stand-ins", *argv], env=env, cwd=str(cwd),
                          input=stdin, capture_output=True, timeout=120)


def _log(tmp_path: Path) -> list:
    p = tmp_path / "shims.log"
    return p.read_text(encoding="utf-8").split() if p.exists() else []


# ── subagent-write-guard.sh ──────────────────────────────────────────────────

def _guard_tree(tmp_path: Path) -> Path:
    """A throwaway project holding the guard pair and the launcher helper, so the guard's
    audit lines land in the tmp tree, never the live one."""
    scripts = tmp_path / "proj" / "core" / "scripts"
    scripts.mkdir(parents=True)
    for f in ("subagent-write-guard.sh", "subagent-write-guard.py", "_python_launcher.sh"):
        shutil.copy2(SCRIPTS / f, scripts / f)
    return scripts


SPELLINGS = ["absolute", "relative"] + (["native"] if WINDOWS else [])


@pytest.mark.parametrize("caller", sorted(CALLERS))
@pytest.mark.parametrize("spelling", SPELLINGS)
@pytest.mark.parametrize("pathconv", ["default", "no-pathconv"])
def test_the_guard_wrapper_exits_as_the_guard_does(tmp_path, caller, spelling, pathconv):
    scripts = _guard_tree(tmp_path)
    proj = scripts.parent.parent
    env = {k: v for k, v in os.environ.items() if k not in _SCRUB}
    env.update(CALLERS[caller])
    direct = subprocess.run([sys.executable, str(scripts / "subagent-write-guard.py"), "board-post.sh"],
                            env=env, capture_output=True, text=True, timeout=60)
    sh = scripts / "subagent-write-guard.sh"
    path = {"absolute": _bash_path(sh), "relative": "core/scripts/subagent-write-guard.sh",
            "native": str(sh).replace("\\", "/")}[spelling]
    if pathconv == "no-pathconv":
        env["MSYS_NO_PATHCONV"] = "1"
    wrapped = subprocess.run([BASH, path, "board-post.sh"], env=env, cwd=str(proj),
                             capture_output=True, text=True, timeout=60)
    assert wrapped.returncode == direct.returncode, (wrapped.returncode, direct.returncode,
                                                     wrapped.stderr[:400])
    assert ("REFUSED" in wrapped.stderr) == ("REFUSED" in direct.stderr), wrapped.stderr[:400]
    assert direct.returncode == (3 if caller in ("unmarked-harness", "researcher") else 0)


@pytest.mark.parametrize("spelling,launched", [("absolute", False), ("relative", True)])
def test_the_absolute_route_reaches_neither_dirname_nor_cygpath(tmp_path, spelling, launched):
    scripts = _guard_tree(tmp_path)
    proj = scripts.parent.parent
    bin_dir = _stand_ins(tmp_path)
    path = _bash_path(scripts / "subagent-write-guard.sh") if spelling == "absolute" \
        else "core/scripts/subagent-write-guard.sh"
    r = _run_stood_in([path, "board-post.sh"], _env(tmp_path, bin_dir, {}), proj)
    assert r.returncode == 0, r.stderr[:400]
    log = _log(tmp_path)
    assert ("dirname" in log) == launched, log
    if spelling == "absolute":
        assert "cygpath" not in log, log      # a /x/... path is converted in bash
    assert "write-guard" in log, log          # the launcher stand-in ran the guard


# ── board-post.sh ────────────────────────────────────────────────────────────

def _post(tmp_path: Path, body: bytes, reply: str, extra_args=(), status="200"):
    bin_dir = tmp_path / "bin"
    if not bin_dir.exists():
        _stand_ins(tmp_path)
    rt = tmp_path / "rt"
    rt.mkdir(exist_ok=True)
    (rt / "daemon.port").write_text("9\n", encoding="utf-8")
    (tmp_path / "reply").write_bytes(reply.encode("utf-8"))
    (tmp_path / "shims.log").unlink(missing_ok=True)
    env = _env(tmp_path, bin_dir, {
        "RT_DIR": _bash_path(rt), "RT_NO_AUTOSPAWN": "1",
        "STUB_REPLY": _bash_path(tmp_path / "reply"), "STUB_STATUS": status})
    r = _run_stood_in([_bash_path(SCRIPTS / "board-post.sh"), "--channel", "general", *extra_args],
                      env, tmp_path, stdin=body)
    return r, _log(tmp_path)


def _reply(msg_id: str, **extra) -> str:
    resp = {"ok": True, "id": msg_id, "record": {"id": msg_id, "text": "hi", "tags": []}}
    resp.update(extra)
    return json.dumps(resp, ensure_ascii=False)


PLAIN_ID = "msg-20261029-060000-alpha-001"


def _refused_by_python(body: bytes) -> bool:
    """The JSON-body rule as board-post.sh's python states it."""
    s = body.decode("utf-8").strip()
    if not (s.startswith("{") and s.endswith("}")):
        return False
    try:
        obj = json.loads(s)
    except Exception:
        return False
    return isinstance(obj, dict) and bool(set(obj) & {"text", "subject", "body", "message"})


BODIES = [
    ("plain", "status update without braces".encode(), False),
    ("braces-inside", b"set {a} and {b}", True),
    ("open-brace-only", b'{"text": "unterminated', False),
    ("close-brace-only", b"done }", False),
    ("json-meta", b'{"text": "hello", "tags": ["a"]}', True),
    ("json-no-meta", b'{"note": 1}', True),
    ("json-escaped-key", b'{"\\u0074ext": "hi"}', True),
    ("json-padded", b'  {"subject": "s"}\n', True),
    ("json-nbsp-padded", '\u00a0{"message": "m"}\u00a0'.encode(), True),
    ("json-array", b'[{"text": "x"}]', True),
]


@pytest.mark.parametrize("desc,body,checked", BODIES, ids=[b[0] for b in BODIES])
def test_board_post_refuses_what_the_python_check_refuses(tmp_path, desc, body, checked):
    r, log = _post(tmp_path, body, _reply(PLAIN_ID))
    refused = _refused_by_python(body)
    assert ("json-body-check" in log) == checked, log
    if refused:
        assert r.returncode == 1 and b"REFUSING" in r.stderr, r.stderr[-400:]
        assert "curl" not in log, log
    else:
        assert r.returncode == 0, r.stderr[-400:]
        assert r.stdout == (PLAIN_ID + EOL).encode(), r.stdout


def test_allow_json_body_skips_the_check(tmp_path):
    r, log = _post(tmp_path, b'{"text": "x"}', _reply(PLAIN_ID), extra_args=("--allow-json-body",))
    assert r.returncode == 0 and r.stdout == (PLAIN_ID + EOL).encode(), r.stderr[-400:]
    assert "json-body-check" not in log, log


REPLIES = [
    ("plain", _reply(PLAIN_ID), False),
    ("warnings", _reply(PLAIN_ID, warnings=["reply_to 'msg-x' is not in this channel"]), True),
    ("warnings-word-in-record", json.dumps(
        {"ok": True, "id": PLAIN_ID, "record": {"tags": ["warnings"]}}), True),
    ("quote-in-author", _reply('msg-20261029-060000-a"b-001'), True),
    ("backslash-in-author", _reply("msg-20261029-060000-a\\b-001"), True),
    ("non-ascii-author", _reply("msg-20261029-060000-\u00e9-001"), True),
    ("compact-separators", json.dumps({"ok": True, "id": PLAIN_ID}, separators=(",", ":")), True),
    ("id-not-second", json.dumps({"id": PLAIN_ID, "ok": True}), True),
]


@pytest.mark.parametrize("desc,reply,parsed", REPLIES, ids=[r[0] for r in REPLIES])
def test_board_post_prints_the_id_python_reads(tmp_path, desc, reply, parsed):
    """Byte for byte what python's print wrote, on both paths."""
    resp = json.loads(reply)
    r, log = _post(tmp_path, b"plain status", reply)
    assert r.returncode == 0, r.stderr[-400:]
    assert r.stdout.decode("utf-8") == resp["id"] + EOL, r.stdout
    for w in resp.get("warnings") or []:
        assert f"[board-post] WARN: {w}".encode("utf-8") in r.stderr, r.stderr[-400:]
    assert ("extract-id" in log) == parsed, log
