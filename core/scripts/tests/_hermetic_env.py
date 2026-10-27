"""Shared test helpers: a secret-free child environment and a self-cleaning scratch dir.

The env-scrub and env-overlay tests (test_runtime_spawn_env_scrub.py,
test_daemon_start_env_scrub.py, test_daemon_env_settings_overlay.py) run real
shell code in a child process and write down what that child sees:
`env > captured.env`, `json.dump(dict(os.environ), ...)`. Handing the child the
runner's own environment puts every variable the runner's shell exports,
credentials included, into that file. The tests also never removed their scratch
directories, so one run left 21 such copies in the temp dir and one box held 84
(g-115-12877).

One module carries both fixes because every call site needs both:

  hermetic_env()
      An ALLOW-LIST copy of os.environ: only the exact names in SAFE_NAMES
      survive. A credential is excluded by default, including one the runner's
      shell starts exporting next year. A deny-list (drop *KEY*, *TOKEN*) fails
      the other way round: the first credential with an unlucky name leaks and
      nothing says so. A name missing from the allow-list fails the one test that
      needs it, loudly, which is the safe direction. Each case adds what it wants
      on top of the returned dict.

  scratch_dir(prefix)
      tempfile.mkdtemp, removed on exit even when an assert fails. pytest's
      tmp_path is NOT a substitute: pytest keeps the last three base directories
      after the run, so an env dump written there would outlive the test.

Usage (the importing test puts core/scripts/tests on sys.path first, as it does
for _bash_helpers):

    from _hermetic_env import hermetic_env, scratch_dir
"""
from __future__ import annotations

import contextlib
import os
import shutil
import tempfile
from pathlib import Path

# Exact names, compared upper-cased (Windows folds environment names to upper
# case). None of them can hold a secret. test_hermetic_env.py fails if a
# credential-shaped name is ever added. The Windows/MSYS block is the platform's
# documented minimum for Git-Bash and Python to start; it was NOT exercised on a
# Windows box when this was written, so a name missing there shows up as the
# harness failing to start bash.
SAFE_NAMES = frozenset({
    # POSIX
    "PATH", "HOME", "USER", "LOGNAME", "LANG", "LC_ALL", "LC_CTYPE",
    "TMPDIR", "TEMP", "TMP",
    # Python text encoding
    "PYTHONIOENCODING", "PYTHONUTF8",
    # Windows
    "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "PATHEXT", "OS",
    "USERPROFILE", "USERNAME", "USERDOMAIN", "COMPUTERNAME", "HOMEDRIVE",
    "HOMEPATH", "APPDATA", "LOCALAPPDATA", "PROGRAMDATA", "PROGRAMFILES",
    "PROGRAMFILES(X86)", "PROGRAMW6432", "COMMONPROGRAMFILES", "ALLUSERSPROFILE",
    "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE",
    # MSYS / Git-Bash
    "MSYSTEM", "MSYS", "MSYS2_PATH_TYPE", "CHERE_INVOKING",
    "ORIGINAL_PATH", "ORIGINAL_TEMP", "ORIGINAL_TMP",
})


def hermetic_env() -> dict:
    """os.environ restricted to SAFE_NAMES. Test markers, storage pins and every
    credential the runner exports are absent; the caller adds what the case needs."""
    return {k: v for k, v in os.environ.items() if k.upper() in SAFE_NAMES}


@contextlib.contextmanager
def scratch_dir(prefix: str):
    """A fresh temp directory (Path), removed on exit, assert failures included."""
    path = Path(tempfile.mkdtemp(prefix=prefix))
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)
