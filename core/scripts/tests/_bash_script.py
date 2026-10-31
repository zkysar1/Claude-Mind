"""Run a GENERATED bash script from a file, never as a `bash -c` argument ().

Some tests cut a span out of a production .sh file, wrap it in stubs, and run the
result. Passed as `[BASH, "-c", script]`, that string is one argument from a native
Windows parent, and the MSYS runtime cuts such an argument at 8,186 characters
(guard-6212; the length class in core/scripts/_runtime_bash.py). The cut is silent
when it falls between lines: bash exits 0 having run only the first part. Inside a
block it reads as `syntax error: unexpected end of file`. A file has no such limit.

Measured 2026-10-30 on desktop-host by logging every `-c` payload Python handed
to bash in the test trees: 11 test files built harnesses over the cap (the smallest
8,376 characters, the largest 18,500 bytes) and 3 more came within about 2 KB of it.
At HEAD 117 of the 118 tests behind those harnesses failed on Windows, and the one
that passed ran truncated.
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

_SCRIPTS = str(Path(__file__).resolve().parents[1])
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)
from _runtime_bash import bash_cmd  # noqa: E402


def run_bash_text(source: str, /, *args: str, **kwargs) -> subprocess.CompletedProcess:
    """Write `source` to a temp file, run it with `args` as $1.., then delete the file.

    The source is written as bytes, so the file holds it exactly. A text-mode write
    on Windows would add a CR to every line. Git Bash 5.2 ignores those in commands,
    heredocs and assignments (measured 2026-10-30), but a script that reads its own
    file would see them. `$0` is the file's path, not "bash". `kwargs` go to
    subprocess.run unchanged.
    """
    fd, path = tempfile.mkstemp(prefix="bash-text-", suffix=".sh")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(source.encode("utf-8"))
        return subprocess.run(bash_cmd(path, *args), **kwargs)
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass
