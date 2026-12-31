#!/usr/bin/env python3
"""Run one command with no window on the screen, and end with its exit code.

    pyw.exe -3 core/scripts/run-hidden.py <command> [argument ...]

For a Windows scheduled task that runs in the signed-in person's session. Task Scheduler gives a
.cmd file or python.exe a console with a window, which opens on their screen and takes the keyboard
while they type. pyw.exe has no console, and the command gets a hidden one that everything it starts
shares (core/config/conventions/python-invocation.md, rule 3). The task's Last Result stays the
command's own exit code. Its output is dropped: a command that needs a log writes the log itself
(g-115-17775).
"""
import subprocess
import sys

if len(sys.argv) < 2:
    sys.exit(2)
sys.exit(subprocess.run(
    sys.argv[1:],
    # All three, because pyw.exe has none to hand on: left out, the command writes to a closed pipe.
    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    creationflags=0x08000000 if sys.platform == "win32" else 0,  # CREATE_NO_WINDOW
).returncode)
