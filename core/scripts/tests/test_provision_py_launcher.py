#!/usr/bin/env python3
"""Pins for core/scripts/provision-py-launcher.sh ().

Clauses, each failing when removed:
  1. a PATH with no py reproduces rc 127 (positive control for the fix)
  2. provisioning into --target makes `py -3 -c` run, rc 0
  3. the launcher execs an ABSOLUTE interpreter path, never a bare name (guard-5772)
  4. arguments pass through unchanged after the -3 selector is dropped
  5. an existing different file at the target is never overwritten (rc 1)
  6. a second run is a no-op (rc 0)
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE))
from _bash_helpers import BASH  # noqa: E402

SCRIPT = _HERE.parent / "provision-py-launcher.sh"


@unittest.skipIf(sys.platform == "win32", "POSIX-only provisioning")
class ProvisionPyLauncher(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp())
        self.bin = self.d / "bin"
        self.bin.mkdir()
        # A PATH holding python3 and the bash essentials, but no py.
        for n in ("python3", "bash", "env", "timeout", "readlink", "mktemp", "cat", "dirname", "chmod", "mv", "rm", "sudo"):
            p = shutil.which(n)
            if p and n != "sudo":
                (self.bin / n).symlink_to(p)
        self.env = {"PATH": str(self.bin), "TMPDIR": str(self.d), "HOME": str(self.d)}

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def _run(self, *args, cmd=None):
        return subprocess.run(cmd or [BASH, str(SCRIPT), *args], env=self.env,
                              capture_output=True, text=True, timeout=60)

    def test_control_then_provision_then_args_then_idempotent(self):
        t = self.d / "bin" / "py"
        ctl = subprocess.run([BASH, "-c", "py -3 -c 1"], env=self.env, capture_output=True, text=True)
        self.assertEqual(ctl.returncode, 127)                              # clause 1
        r = self._run("--target", str(t))
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)             # clause 2
        out = subprocess.run([BASH, "-c", "py -3 -c 'import sys;print(sys.argv[1:])' a 'b c'"],
                             env=self.env, capture_output=True, text=True)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(out.stdout.strip(), "['a', 'b c']")               # clause 4
        body = t.read_text()
        exec_line = [l for l in body.splitlines() if l.startswith("exec ")][0]
        self.assertTrue(exec_line.split()[1].startswith("/"), exec_line)   # clause 3
        self.assertEqual(self._run("--target", str(t)).returncode, 0)      # clause 6

    def test_refuses_to_clobber(self):
        t = self.d / "bin" / "py"
        t.write_text("#!/bin/sh\necho other\n")
        r = self._run("--target", str(t))
        self.assertEqual(r.returncode, 1)                                  # clause 5
        self.assertEqual(t.read_text(), "#!/bin/sh\necho other\n")


if __name__ == "__main__":
    unittest.main()
