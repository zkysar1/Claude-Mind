#!/usr/bin/env python3
"""A background process on Windows gets a hidden console, never no console.

DETACHED_PROCESS starts a process that has no console. Windows then gives every console
program that process starts (python, git, powershell) a console of its own: a window that
opens on the signed-in person's screen and takes the keyboard while they type. Eleven
background spawns were written that way, and their `--run` children start such programs
every few minutes (g-115-17775).

CREATE_NO_WINDOW gives the process a console that has no window, and what it starts shares
that console. Measured on Windows 10, 2026-12-26, over three kinds of spawner: the child of
a background python had a console window in 12 of 12 runs with DETACHED_PROCESS and in 0 of
12 with CREATE_NO_WINDOW, and the background python outlived its spawner in all 24.

THE SCAN REFUSES THE FLAG, not only the flag alone: Windows ignores CREATE_NO_WINDOW when
DETACHED_PROCESS is passed with it, so adding one to the other changes nothing. It reads the
name DETACHED_PROCESS in code, and any number with that bit (0x8) in a `creationflags`
value. Comments and docstrings may name the flag. Tests may use it: a test that needs a
process with no console has no other way to make one.
"""
from __future__ import annotations

import ast
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import pytest

from _framework_files import framework_files  # noqa: E402

# Reads every script and every Python file of the framework, so no name reference
# leads the scoped runner here.
pytestmark = pytest.mark.tree_scanner

SCRIPTS = Path(__file__).resolve().parent.parent
REPO = SCRIPTS.parent.parent
DETACHED = 0x00000008
FIX = ("creationflags = CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP (0x08000000 | 0x00000200); why: "
       "core/config/conventions/python-invocation.md, rule 3")

_NUMBER = re.compile(r"\b(?:0[xX][0-9a-fA-F]+|[0-9]+)\b")


def _names_detached(node: ast.AST) -> bool:
    return getattr(node, "attr", None) == "DETACHED_PROCESS" or getattr(node, "id", None) == "DETACHED_PROCESS"


def _flag_values(tree: ast.AST):
    """The value of every `creationflags`: a keyword, a dict entry, or an assignment to that key or name."""
    for node in ast.walk(tree):
        if isinstance(node, ast.keyword) and node.arg == "creationflags":
            yield node.value
        elif isinstance(node, ast.Dict):
            yield from (v for k, v in zip(node.keys, node.values)
                        if isinstance(k, ast.Constant) and k.value == "creationflags")
        elif isinstance(node, (ast.Assign, ast.AugAssign)):
            for target in node.targets if isinstance(node, ast.Assign) else [node.target]:
                key = target.slice if isinstance(target, ast.Subscript) else target
                if getattr(key, "value", None) == "creationflags" or getattr(key, "id", None) == "creationflags":
                    yield node.value


def detached_in_python(source: str) -> list[int]:
    """Line numbers where code asks for a process with no console."""
    if "creationflags" not in source and "DETACHED_PROCESS" not in source:  # the parse is the slow part
        return []
    tree = ast.parse(source)
    lines = {n.lineno for n in ast.walk(tree) if _names_detached(n)}
    lines |= {n.lineno for value in _flag_values(tree) for n in ast.walk(value)
              if isinstance(n, ast.Constant) and type(n.value) is int and n.value & DETACHED}
    return sorted(lines)


def detached_in_shell(text: str) -> list[int]:
    """The same for python written inside a shell script, read line by line."""
    out = []
    for n, line in enumerate(text.splitlines(), 1):
        if line.lstrip().startswith("#"):
            continue
        code = line.split(" #", 1)[0]
        numbers = _NUMBER.findall(code.split("creationflags", 1)[1]) if "creationflags" in code else []
        if "DETACHED_PROCESS" in code or any(int(x, 0 if x[:2].lower() == "0x" else 10) & DETACHED for x in numbers):
            out.append(n)
    return out


class DetectorControls(unittest.TestCase):
    def test_python_positive_control(self):
        for snippet in (
            'kwargs["creationflags"] = 0x00000008 | 0x00000200',
            'kwargs["creationflags"] = 0x208',
            'apart = {"creationflags": subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP}',
            "Popen(argv, creationflags=DETACHED_PROCESS)",
            "Popen(argv, creationflags=8)",
            "Popen(argv, creationflags=0x08000000 | 0x8)",
            "DETACHED_PROCESS = 0x00000008",
            "creationflags |= 0x8",
        ):
            with self.subTest(snippet=snippet):
                self.assertEqual(detached_in_python(snippet), [1], snippet)

    def test_python_negative_control(self):
        for snippet in (
            'kwargs["creationflags"] = 0x08000000 | 0x00000200   # not DETACHED_PROCESS',
            "Popen(argv, creationflags=subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP)",
            "Popen(argv, creationflags=0x00000004)",
            '"""DETACHED_PROCESS leaves the child with no console."""',
            "mask = 0x8  # creationflags has nothing to do with it",
        ):
            with self.subTest(snippet=snippet):
                self.assertEqual(detached_in_python(snippet), [], snippet)

    def test_shell_controls(self):
        for line, want in (
            ('    kw["creationflags"] = 0x00000008 | 0x00000200   # DETACHED | NEW_PROCESS_GROUP', [1]),
            ('    kw["creationflags"] = subprocess.DETACHED_PROCESS', [1]),
            ('    kw["creationflags"] = 0x08000000 | 0x00000200   # NO_WINDOW, not 0x8', []),
            ("# Popen: DETACHED_PROCESS|CREATE_NEW_PROCESS_GROUP on Windows", []),
        ):
            with self.subTest(line=line):
                self.assertEqual(detached_in_shell(line), want, line)


class NoProcessWithoutAConsole(unittest.TestCase):
    def test_no_framework_code_starts_one(self):
        problems, spawns = [], 0
        for suffix, detect in ((".py", detached_in_python), (".sh", detached_in_shell)):
            files = [p for p in framework_files(REPO, ("core", "mind_api/src"), suffix)
                     if "tests" not in p.relative_to(REPO).parts]
            self.assertGreater(len(files), 300, f"found too few {suffix} files")
            for path in files:
                text = path.read_text(encoding="utf-8", errors="replace")
                spawns += "creationflags" in text
                problems += [f"  {path.relative_to(REPO).as_posix()}:{n}" for n in detect(text)]
        self.assertGreater(spawns, 10, "the files that set creationflags were not read, so this scan saw nothing")
        self.assertFalse(problems, "a background process with no console: each program it starts opens a window "
                                   "on Windows\n" + "\n".join(problems) + f"\nUse {FIX}")


# Prints whether this process has a console with a window. The middle process stands for a background
# script, and what it starts for any program such a script runs.
_HAS_WINDOW = "bool(ctypes.windll.kernel32.GetConsoleWindow())"
_REPORT = f"import ctypes; print({_HAS_WINDOW})"
_BACKGROUND = ("import subprocess, sys; "
               f"print(subprocess.run([sys.executable, '-c', {_REPORT!r}], capture_output=True, text=True).stdout)")


@unittest.skipUnless(os.name == "nt", "a console is a Windows object")
class WhatABackgroundChildStarts(unittest.TestCase):
    def _child_has_a_window(self, flags: int) -> str:
        done = subprocess.run([sys.executable, "-c", _BACKGROUND], creationflags=flags, stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=120)
        return done.stdout.strip()

    def test_the_flags_of_a_real_spawn_give_its_children_no_window(self):
        if str(SCRIPTS) not in sys.path:
            sys.path.insert(0, str(SCRIPTS))
        import _shared_tick

        with mock.patch.object(subprocess, "Popen") as popen, mock.patch.object(_shared_tick, "_rotate"), \
                mock.patch("builtins.open", mock.mock_open()):
            _shared_tick.spawn_script(["x"], "agent-a", "sid-1", log_path=Path(os.devnull), cwd=REPO, label="t")
        self.assertEqual(self._child_has_a_window(popen.call_args.kwargs["creationflags"]), "False")

    def test_positive_control_a_process_with_no_console_does(self):
        self.assertEqual(self._child_has_a_window(DETACHED | 0x00000200), "True")


class RunHidden(unittest.TestCase):
    """run-hidden.py, which starts the command of a Windows scheduled task."""

    LAUNCHER = str(SCRIPTS / "run-hidden.py")

    def test_it_ends_with_the_exit_code_of_the_command(self):
        for code in (0, 7):
            with self.subTest(code=code):
                done = subprocess.run([sys.executable, self.LAUNCHER, sys.executable, "-c", f"raise SystemExit({code})"], timeout=120)
                self.assertEqual(done.returncode, code)

    def test_with_no_command_it_fails(self):
        self.assertEqual(subprocess.run([sys.executable, self.LAUNCHER], timeout=120).returncode, 2)

    @unittest.skipUnless(os.name == "nt", "a console is a Windows object")
    def test_under_pythonw_the_command_and_its_child_have_no_window(self):
        """pythonw.exe has no console, like the pyw.exe that a task names. The command must still be able to print."""
        command = (f"import ctypes, subprocess, sys; mine = {_HAS_WINDOW}; print('x' * 100000, flush=True); "
                   f"its = subprocess.run([sys.executable, '-c', {_REPORT!r}], capture_output=True, text=True).stdout.strip(); "
                   "open(sys.argv[1], 'w').write(f'{mine} {its}')")
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "windows.txt"
            done = subprocess.run([str(Path(sys.executable).with_name("pythonw.exe")), self.LAUNCHER, sys.executable, "-c", command, str(out)],
                                  timeout=120)
            self.assertEqual((done.returncode, out.read_text()), (0, "False False"))


if __name__ == "__main__":
    unittest.main()
