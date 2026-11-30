"""permissions-add.py writes external-path allows in the form Claude Code matches ().

POSIX: Claude Code anchors a single-leading-slash rule at the settings source, not the
filesystem root (code.claude.com/docs/en/permissions: "Use //Users/alice/file for absolute
paths"), so Edit(/home/x/world/**) matches <project>/home/x/world/** and never the world
dir. Windows: Claude Code turns a drive path into /c/... before matching, so the rule is
//c/...; a //C:/... rule matches nothing (https://code.claude.com/docs/en/permissions;
measured on win32, Claude Code 2.1.330, 2026-11-27, g-115-11333). audit-paths.sh builds its
rules with the same function.
"""

import importlib.util
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
from _bash_helpers import BASH

REPO = Path(__file__).resolve().parents[3]
SCRIPT = REPO / "core" / "scripts" / "permissions-add.py"
WORLD = "/home/example/world"
META = "/home/example/meta"


def _module():
    spec = importlib.util.spec_from_file_location("permissions_add", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _allow(root: Path, world: str = WORLD, meta: str = META) -> list:
    r = subprocess.run([sys.executable, str(SCRIPT), world, meta, str(root)],
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    path = root / ".claude" / "settings.local.json"
    return json.loads(path.read_text(encoding="utf-8"))["permissions"]["allow"]


def test_posix_absolute_paths_are_written_double_slash_anchored(tmp_path):
    allow = _allow(tmp_path)
    assert "Edit(//home/example/world/**)" in allow, allow
    assert "Edit(//home/example/meta/**)" in allow, allow


def test_no_single_slash_posix_allow_is_written(tmp_path):
    bad = [a for a in _allow(tmp_path) if a.startswith(("Edit(/home/", "Read(/home/"))]
    assert bad == [], bad


def test_windows_drive_paths_are_written_in_the_lowercase_drive_form(tmp_path):
    allow = _allow(tmp_path, "C:/example/world", "D:\\example\\meta")
    assert "Edit(//c/example/world/**)" in allow, allow
    assert "Edit(//d/example/meta/**)" in allow, allow
    with_colon = [a for a in allow if re.match(r"^\w+\(//[A-Za-z]:", a)]
    assert with_colon == [], with_colon


@pytest.mark.parametrize("path, expected", [
    ("C:/example/world", "//c/example/world"),
    ("c:/example/world", "//c/example/world"),
    ("//C:/example/world", "//c/example/world"),  # the form written before; matched nothing
    ("/c/example/world", "//c/example/world"),    # git-bash spelling
    ("/home/example/world", "//home/example/world"),
    ("//server/share/world", "//server/share/world"),
    ("example/world", "example/world"),
], ids=["drive", "drive-lowercase", "old-colon-form", "git-bash", "posix", "double-slash", "relative"])
def test_path_match_form(path, expected):
    assert _module().path_match_form(path) == expected


def test_audit_paths_builds_only_matchable_path_rules():
    """audit-paths.sh --apply rewrites permissions.allow to its canonical set, so a
    form Claude Code never matches would replace working rules with dead ones.
    Read-only: --json exits before anything is written."""
    if not (REPO / ".claude" / "settings.local.json").exists():
        pytest.skip("no .claude/settings.local.json in this checkout")
    r = subprocess.run(
        [BASH, (REPO / "core" / "scripts" / "audit-paths.sh").as_posix(), "--json"],
        capture_output=True, text=True, encoding="utf-8",
        env={**os.environ, "PYTHONIOENCODING": "utf-8"}, timeout=120,
    )
    assert r.returncode == 0, r.stderr
    canonical = json.loads(r.stdout)["canonical"]
    globs = [m.group(1) for m in (re.match(r"^Edit\((.*)/\*\*\)$", c) for c in canonical) if m]
    assert globs, canonical  # positive control: the project root always yields one
    # Checked without path_match_form, so a wrong function cannot vouch for itself:
    # no drive-colon form, and no single leading slash.
    unmatchable = [g for g in globs if re.match(r"^(//)?[A-Za-z]:|^/(?!/)", g)]
    assert unmatchable == [], unmatchable
