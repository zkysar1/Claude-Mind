""": pull-signal-set.sh's git pathspec and worker-ref-consume.sh's FW_PATH_RE are
the two readers of ONE framework-path predicate (g-115-11718). They must count the same paths.
Both are read from the scripts' own source, so editing either one alone fails this test."""
from __future__ import annotations

import re
import shlex
import subprocess
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent
PROBES = [
    "core/a.py", ".claude/rules/x.md", "CLAUDE.md", "mind_api/src/endpoints/wm_write.py",
    "mind_api/tests/test_x.py", "mind_api/other/y.py", "mind_api/srcx/z.py", "docs/readme.md",
    "agents/alpha/self.md",
]


def _pathspec() -> list[str]:
    src = (SCRIPTS / "pull-signal-set.sh").read_text(encoding="utf-8")
    m = re.search(r"origin/main\.\.HEAD \\\n\s*-- ([^\n|]*?) 2>/dev/null", src)
    assert m, "pathspec line not found in pull-signal-set.sh"
    return shlex.split(m.group(1))


def _fw_re() -> str:
    src = (SCRIPTS / "worker-ref-consume.sh").read_text(encoding="utf-8")
    m = re.search(r"^FW_PATH_RE='([^']+)'", src, re.M)
    assert m, "FW_PATH_RE not found in worker-ref-consume.sh"
    return m.group(1)


def _git(repo, *a):
    return subprocess.run(["git", "-C", str(repo), *a], check=True, capture_output=True, text=True).stdout


def test_framework_pathspec_parity(tmp_path):
    repo = tmp_path / "r"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "t")
    for p in PROBES:
        f = repo / p
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("x")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "probe")
    by_spec = set(_git(repo, "log", "--no-merges", "--name-only", "--format=", "--", *_pathspec()).split())
    rx = re.compile(_fw_re())
    by_re = {p for p in PROBES if rx.search(p)}
    assert by_re, "positive control: the predicate matched nothing"
    assert by_spec == by_re
