""" — preflight's line-level verdict must not read a RELOCATION as prod-ahead.

difflib aligns the two files line by line, so a block the SOURCE moved, extracted
or reshaped shows up as an `insert` on the target side. Measured 2026-09-15 (g-115-10051): five
target-only groups were all false positives, and the remedy text told the reader
to back-port them (g-115-10051), which in one file would have undone a refactor that guards a
data push (g-115-10051).

Each shape below is a full-gate subprocess run (the observable is the exit code),
with a control that a REAL target-only addition still blocks, so a gate that
excuses everything cannot pass (guard-1220). Fixtures keep the two heads equal and
the moved block elsewhere in the source, which is what makes difflib emit the
insert.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "promotion-preflight.py"
OLD = "2025-01-01T00:00:00"
NEW = "2025-06-01T00:00:00"


def _commit(repo: Path, rel: str, content: str, when: str) -> None:
    env = {**os.environ, "GIT_COMMITTER_DATE": when, "GIT_AUTHOR_DATE": when}
    repo.mkdir(parents=True, exist_ok=True)
    if not (repo / ".git").exists():
        subprocess.run(["git", "init"], cwd=str(repo), capture_output=True, check=True)
        subprocess.run(["git", "config", "user.email", "t@t.com"], cwd=str(repo), capture_output=True, check=True)
        subprocess.run(["git", "config", "user.name", "T"], cwd=str(repo), capture_output=True, check=True)
    p = repo / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content)
    subprocess.run(["git", "add", rel], cwd=str(repo), capture_output=True, check=True)
    subprocess.run(["git", "commit", "-m", f"add {rel}"], cwd=str(repo), capture_output=True, check=True, env=env)


def _pair(tmp_path, rel, tgt_body, src_body):
    src, tgt = tmp_path / "src", tmp_path / "tgt"
    _commit(tgt, rel, tgt_body, OLD)
    _commit(src, rel, src_body, NEW)
    return src, tgt


def _run(src, tgt, *extra):
    return subprocess.run([sys.executable, str(SCRIPT), "--source", str(src), "--target", str(tgt), *extra],
                          capture_output=True, text=True)


def _json(src, tgt):
    return json.loads(_run(src, tgt, "--json").stdout)


def test_verbatim_move_into_a_block_is_not_prod_ahead(tmp_path):
    rel = "core/scripts/widget.py"
    tgt = "import os\nstate = load()\nwrite(state)\nprint('done')\n"
    src = "import os\nprint('done')\n\ndef run():\n    try:\n        state = load()\n    finally:\n        write(state)\n"
    s, t = _pair(tmp_path, rel, tgt, src)
    d = _json(s, t)
    assert d["line_level_prod_ahead"] == {}, d["line_level_prod_ahead"]
    assert _run(s, t).returncode == 0


def test_extract_to_function_with_a_rename_is_not_prod_ahead(tmp_path):
    rel = "core/scripts/widget.py"
    tgt = ("import importlib\n"
           "spec = importlib.util.spec_from_file_location(\"bm\", PATH)\n"
           "mod = importlib.util.module_from_spec(spec)\n"
           "spec.loader.exec_module(mod)\n"
           "print('go')\n")
    src = ("import importlib\n"
           "print('go')\n\n"
           "def _bm():\n"
           "    spec = importlib.util.spec_from_file_location(\"bm\", PATH)\n"
           "    module = importlib.util.module_from_spec(spec)\n"
           "    spec.loader.exec_module(module)\n"
           "    return module\n")
    s, t = _pair(tmp_path, rel, tgt, src)
    d = _json(s, t)
    assert d["line_level_prod_ahead"] == {}, d["line_level_prod_ahead"]
    assert _run(s, t).returncode == 0


def test_one_liner_grown_into_a_block_is_not_prod_ahead(tmp_path):
    rel = "core/scripts/widget.sh"
    tgt = 'echo head\n[ "$_STATE" = "merged" ] && return 0\necho tail\n'
    src = ('echo head\necho tail\n\nhelper() {\n  if [ "$_STATE" = "merged" ]; then\n'
           '    push_archive\n    return 0\n  fi\n}\n')
    s, t = _pair(tmp_path, rel, tgt, src)
    d = _json(s, t)
    assert d["line_level_prod_ahead"] == {}, d["line_level_prod_ahead"]
    assert _run(s, t).returncode == 0


def test_a_real_target_only_addition_still_blocks(tmp_path):
    """Control: the same fixture shape with a line the source has NO counterpart
    for. Without this the three tests above pass on a gate that excuses all."""
    rel = "core/scripts/widget.py"
    tgt = "import os\nos.remove(ARCHIVE_PATH)\nprint('done')\n"
    src = "import os\nprint('done')\n\ndef run():\n    return load()\n"
    s, t = _pair(tmp_path, rel, tgt, src)
    d = _json(s, t)
    assert rel in d["line_level_prod_ahead"], d["line_level_prod_ahead"]
    assert any("ARCHIVE_PATH" in ln for ln in d["line_level_prod_ahead"][rel])
    assert _run(s, t).returncode == 2


def test_remedy_no_longer_tells_the_reader_to_back_port_every_line(tmp_path):
    rel = "core/scripts/widget.py"
    tgt = "import os\nos.remove(ARCHIVE_PATH)\nprint('done')\n"
    src = "import os\nprint('done')\n\ndef run():\n    return load()\n"
    s, t = _pair(tmp_path, rel, tgt, src)
    out = _run(s, t).stdout
    assert "back-port those lines UP" not in out, out[-1500:]
    assert "moved or" in out and "reshaped copy" in out, out[-1500:]


if __name__ == "__main__":
    import pytest
    sys.exit(pytest.main([__file__, "-q"]))
