""": _paths.sh must EXPORT AGENT_WRITE_PATH to child processes.

local-paths.conf assigns AGENT_WRITE_PATH as a PLAIN shell var when
_paths.sh sources it (the MIND_AGENT_DIR override seam, _paths.sh:280-282).
Before the fix nothing exported it, so a python child spawned by a
_paths.sh-sourcing script (goal-selector.sh -> _runner_capabilities.py) saw
os.environ.get("AGENT_WRITE_PATH") == None and never derived
product-runtime — silently hiding every requires_capability goal from
reducer seats that DO hold the product repo (presented as not_my_lane,
g-374-16989). Same class as g-328-16 (WORLD/META export).

Mutation proof: commenting out the export line in _paths.sh turns BOTH
tests RED ("var not exported to python child" / no product-runtime);
restoring it turns them GREEN.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
PROJECT_ROOT = CORE_SCRIPTS.parent.parent
sys.path.insert(0, str(CORE_SCRIPTS))

from _bash_helpers import BASH  # noqa: E402

_PATHS_SH = CORE_SCRIPTS / "_paths.sh"

# The child prints exactly what the python process can see, one line each.
_PROBE = (
    "import os;"
    "print('AWP=' + repr(os.environ.get('AGENT_WRITE_PATH')));"
)


def _run_paths_probe(tmp_path: Path, *, write_path: str | None) -> str:
    """Source _paths.sh under a hermetic MIND_AGENT_DIR and print the child's view.

    write_path=None writes a conf WITHOUT AGENT_WRITE_PATH (the unconfigured
    box); a value writes a conf that names a real directory (the product box).
    """
    agent_dir = tmp_path / "agent"
    agent_dir.mkdir()
    conf_lines = [
        'WORLD_PATH="%s"' % (tmp_path / "world"),
        'META_PATH="%s"' % (tmp_path / "meta"),
    ]
    if write_path is not None:
        conf_lines.append('AGENT_WRITE_PATH="%s"' % write_path)
    (agent_dir / "local-paths.conf").write_text("\n".join(conf_lines) + "\n")

    env = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": os.environ.get("HOME", str(tmp_path)),
        "MIND_AGENT_DIR": str(agent_dir),
        # Deliberately NOT inherited: the whole point is what _paths.sh
        # exports, so a value already in the environment must not mask it.
        "STORAGE_BACKEND": "local",
    }
    script = f'source "{_PATHS_SH}" >/dev/null 2>&1; python3 -c "{_PROBE}"'
    proc = subprocess.run(
        [BASH, "-c", script],
        capture_output=True, text=True, timeout=60, env=env, cwd=str(PROJECT_ROOT),
    )
    assert proc.returncode == 0, f"probe failed rc={proc.returncode}: {proc.stderr[-500:]}"
    return proc.stdout


def test_agent_write_path_exported_to_python_child(tmp_path):
    """A conf that names a product root must reach the python child exported."""
    product_root = tmp_path / "product-repo"
    product_root.mkdir()
    out = _run_paths_probe(tmp_path, write_path=str(product_root))
    assert f"AWP='{str(product_root)}'" in out, (
        "AGENT_WRITE_PATH not exported to python child: _paths.sh sourced "
        "local-paths.conf but the var never reached os.environ "
        f"(probe saw: {out.strip()!r})"
    )


def test_unconfigured_box_exports_nothing(tmp_path):
    """The export is guarded non-empty: no conf value -> child sees None."""
    out = _run_paths_probe(tmp_path, write_path=None)
    assert "AWP=None" in out, (
        "unconfigured box exported something for AGENT_WRITE_PATH "
        f"(probe saw: {out.strip()!r})"
    )