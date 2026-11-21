"""permissions-add.py writes `//`-anchored allows for POSIX absolute external paths ().

Claude Code anchors a single-leading-slash rule at the settings source, not the filesystem
root (code.claude.com/docs/en/permissions: "Use //Users/alice/file for absolute paths"), so
Edit(/home/x/world/**) matches <project>/home/x/world/** and never the world dir. The dead-verb
tests feed C:/ paths only, so the POSIX half was never pinned.
"""

import json
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
SCRIPT = REPO / "core" / "scripts" / "permissions-add.py"
WORLD = "/home/example/world"
META = "/home/example/meta"


def _allow(root: Path) -> list:
    r = subprocess.run([sys.executable, str(SCRIPT), WORLD, META, str(root)],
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
