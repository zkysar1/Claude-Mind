"""_platform.sh converts the usual drive paths in the shell and hands every other path to cygpath.

Each cygpath call starts a process, and _platform.sh is sourced by every hook and wrapper. The shell conversion has to
give exactly what cygpath -m gives, so a table of shapes is run through both. Windows only: elsewhere the block is skipped.
"""
import os
import subprocess
import sys
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
SCRIPTS = TESTS.parent
sys.path.insert(0, str(SCRIPTS))

from _runtime_bash import BASH  # noqa: E402

pytestmark = pytest.mark.skipif(os.name != "nt", reason="the conversion runs only under MSYS (Git Bash on Windows)")
PLATFORM = Path(os.environ.get("PLATFORM_SH_UNDER_TEST") or SCRIPTS / "_platform.sh")
NAMES = ("REPO_ROOT", "PROJECT_ROOT", "CORE_ROOT", "CONFIG_DIR", "META_DIR", "WORLD_DIR", "AGENT_DIR")
HEAD = "MSYSTEM=${MSYSTEM:-MINGW64}\ncommand -v cygpath >/dev/null || { echo NO-CYGPATH; exit 0; }\n"


def _msys(path):
    text = Path(path).as_posix()
    return "/" + text[0].lower() + text[2:]


def _quote(text):
    assert "'" not in text
    return "'" + text + "'"


def _run(tmp_path, body):
    """stdout lines of a bash script. The script is a file: Git Bash rewrites backslashes in a -c argument."""
    script = tmp_path / "run.sh"
    script.write_bytes((HEAD + body).encode())
    done = subprocess.run([BASH, str(script)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=300)
    lines = done.stdout.decode("utf-8", "replace").splitlines()
    if lines[:1] == ["NO-CYGPATH"]:
        pytest.skip("no cygpath on PATH")
    return lines


def _source_once(values):
    """Bash that sets the seven variables, sources the file and prints each value on a GOT line."""
    lines = [name + "=" + _quote(value) for name, value in zip(NAMES, values)]
    lines += ["PYTHONPYCACHEPREFIX=", "source " + _quote(PLATFORM.as_posix()) + " 2>/dev/null"]
    lines += ["printf 'GOT\\t%s\\n' \"$" + name + "\"" for name in NAMES]
    return "\n".join(lines) + "\n"


def _got(lines):
    return [line[4:] for line in lines if line.startswith("GOT\t")]


def test_the_shell_conversion_gives_what_cygpath_gives(tmp_path):
    (tmp_path / "plain" / "core" / "config").mkdir(parents=True)
    (tmp_path / "real dir" / "sub").mkdir(parents=True)
    subprocess.run(["cmd", "/c", "mklink", "/J", str(tmp_path / "link"), str(tmp_path / "plain")],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base, drive = _msys(tmp_path), tmp_path.as_posix()
    shapes = [
        base + "/plain", base + "/plain/core/config", base + "/plain/", drive + "/plain/core", drive[0].lower() + drive[1:] + "/plain",
        base + "/real dir/sub", base + "/missing/x", base + "/link/core", drive + "/link/core", base + "/plain/.hidden/x",
        "/c", "/c/", "C:/", "/c/a//b", "/c/a/./b", "/c/a./b", "/c/a /b", "/c/a/b.", "/c/a/b ", "/c/a(b)/c", "/c/a\\b", "/c/a/../b",
        "/q/x", "/tmp", "/usr/bin", "relative/x", "C:\\a\\b", "//server/share/x", "c:/Nope/x y/z", "/c/a+b/c", "/c/a~1/c",
    ]
    while len(shapes) % len(NAMES):
        shapes.append("/c/")
    body = "".join(_source_once(shapes[i:i + len(NAMES)]) for i in range(0, len(shapes), len(NAMES)))
    body += "".join("printf 'WANT\\t%s\\n' \"$(cygpath -m " + _quote(shape) + " 2>/dev/null)\"\n" for shape in shapes)
    lines = _run(tmp_path, body)
    got, want = _got(lines), [line[5:] for line in lines if line.startswith("WANT\t")]
    assert len(got) == len(want) == len(shapes)
    assert [(shape, g, w) for shape, g, w in zip(shapes, got, want) if g != w] == []
    assert got[0] == drive + "/plain" and got[5] == drive + "/real dir/sub"  # the control: values came back, in the mixed form


def test_plain_drive_paths_start_no_cygpath(tmp_path):
    (tmp_path / "plain" / "core" / "config").mkdir(parents=True)
    tools, log = tmp_path / "bin", tmp_path / "cygpath.log"
    tools.mkdir()
    (tools / "cygpath").write_bytes(b'#!/usr/bin/env bash\necho call >> "$CYGPATH_LOG"\nexec /usr/bin/cygpath "$@"\n')
    base, drive = _msys(tmp_path) + "/plain", tmp_path.as_posix() + "/plain"
    plain = [base, base, base + "/core", base + "/core/config", drive + "/meta", drive + "/world", base + "/agents/a"]
    head = "export CYGPATH_LOG=" + _quote(log.as_posix()) + "\nPATH=" + _quote(_msys(tools)) + ":$PATH\n"
    assert _got(_run(tmp_path, head + _source_once(plain))) == [
        drive, drive, drive + "/core", drive + "/core/config", drive + "/meta", drive + "/world", drive + "/agents/a"]
    assert not log.exists()
    # The control: a path that needs a lookup starts cygpath once, so a start above would have been written to the log.
    _run(tmp_path, head + _source_once(["/usr/bin"] + plain[1:]))
    assert log.read_text(encoding="utf-8").count("call") == 1
