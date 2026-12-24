"""seed-preflight.sh refuses a template in which a Python file does not compile.

The export renames one env prefix into another. dict(env, OLD_X=v, NEW_X=v) is right in the source and names NEW_X twice in
the seed: a SyntaxError no test of the source tree can see. Three scripts reached a test seed that way. The prefixes below
are made up, so the export leaves this file alone and the tests mean the same in a planted tree.
"""
from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

CORE_SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(CORE_SCRIPTS))

from _runtime_bash import bash_cmd  # noqa: E402

MANIFEST = """\
version: 1
include:
  - {path: shipped/, type: directory}
transformations:
  - {id: T1, type: global_regex, pattern: 'OLDENV_', replacement: 'NEWENV_', applies_to: ["**/*"]}
"""


def _preflight(tmp_path: Path, name: str, text: str) -> str:
    """The real seed-preflight.sh over a source tree that ships one file; its output."""
    scripts = tmp_path / "core" / "scripts"
    scripts.mkdir(parents=True)
    for f in [CORE_SCRIPTS / "seed-preflight.sh", *CORE_SCRIPTS.glob("_*.sh"), *CORE_SCRIPTS.glob("_*.py")]:
        shutil.copy2(f, scripts / f.name)
    (tmp_path / "core" / "config").mkdir()
    (tmp_path / "core" / "config" / "seed-manifest.yaml").write_text(MANIFEST, encoding="utf-8")
    (tmp_path / "shipped").mkdir()
    (tmp_path / "shipped" / name).write_text(text, encoding="utf-8")
    r = subprocess.run(bash_cmd(scripts / "seed-preflight.sh"), capture_output=True, text=True, timeout=120)
    # The other checks' scripts are not in this tree, so the exit code says nothing about this one.
    return r.stdout + r.stderr


def test_a_keyword_doubled_by_the_rename_is_refused(tmp_path):
    out = _preflight(tmp_path, "tool.py", 'env = dict({}, OLDENV_AGENT="a", NEWENV_AGENT="a")\n')
    assert "[FAIL] python-compiles" in out, out
    assert "shipped/tool.py: keyword argument repeated" in out, out


def test_a_dict_literal_with_both_names_passes(tmp_path):
    out = _preflight(tmp_path, "tool.py", 'env = {**{}, "OLDENV_AGENT": "a", "NEWENV_AGENT": "a"}\n')
    assert "[PASS] python-compiles" in out, out


def test_a_template_without_python_is_not_a_pass(tmp_path):
    out = _preflight(tmp_path, "notes.md", "OLDENV_AGENT\n")
    assert "[FAIL] python-compiles" in out and '"checked": 0' in out, out
