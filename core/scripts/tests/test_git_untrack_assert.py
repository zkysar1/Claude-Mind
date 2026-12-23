"""The post-merge ignored-tracked assert logs one tracked path per line ().

The assert read `check-ignore -z` through a command substitution, which drops the
NULs: every hit logged as one run-together line (observed live in a worker claim's
pull output, 2026-12-22). This sources the shipped library and calls the function
against a throwaway repo that tracks two paths its ignore rules cover.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from _bash_helpers import BASH  # noqa: E402  (guard-580: never a bare "bash" argv[0])

LIB = SCRIPT_DIR.parent / "_git_untrack.sh"


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, timeout=60)


def test_each_covered_path_is_logged_on_its_own_line(tmp_path):
    repo = tmp_path / "repo"
    (repo / "agents" / "alpha" / "temp").mkdir(parents=True)
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "T")
    paths = ["agents/alpha/temp/one.md", "agents/alpha/temp/two words.md"]
    for p in paths:
        (repo / p).write_text("x\n", encoding="utf-8")
    _git(repo, "add", "-f", ".")
    (repo / ".gitignore").write_text("agents/*/temp/\n", encoding="utf-8")
    _git(repo, "add", ".gitignore")
    _git(repo, "commit", "-m", "tracked and ignored")
    script = ('log() { printf "LOG %s\\n" "$*"; }\n'
              'REPO="$2"; source "$1"; _ip_assert_no_agents_ignored_tracked "$2"; echo "rc=$?"\n')
    proc = subprocess.run([BASH, "-c", script, "_", str(LIB), str(repo)],
                          capture_output=True, text=True, timeout=60)
    assert "rc=1" in proc.stdout, proc.stdout + proc.stderr  # positive control: the assert fired
    hits = [ln.split("|", 1)[1].strip() for ln in proc.stdout.splitlines() if "|" in ln]
    assert sorted(hits) == sorted(paths), proc.stdout
