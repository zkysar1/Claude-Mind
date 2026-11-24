# Tests for core/scripts/check-bare-store-ids.py and its wiring into
# promotion-preflight.sh (). A bare guard-NNN / rb-NNN in promoted rule or
# convention prose is refused; a qualified id, a filename and a field name are not.
from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _bash_helpers import BASH  # noqa: E402

SCRIPTS = Path(__file__).resolve().parents[1]
CHECK = SCRIPTS / "check-bare-store-ids.py"
WRAPPER = SCRIPTS / "promotion-preflight.sh"


def _tree(base: Path, rules: str, conv: str = "clean prose\n") -> Path:
    (base / ".claude/rules").mkdir(parents=True)
    (base / "core/config/conventions").mkdir(parents=True)
    (base / ".claude/rules/a.md").write_text(rules, encoding="utf-8")
    (base / "core/config/conventions/b.md").write_text(conv, encoding="utf-8")
    return base


def _check(root: Path) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(CHECK), "--root", str(root)],
                          capture_output=True, text=True)


def test_qualified_filename_and_field_forms_pass(tmp_path):
    root = _tree(tmp_path, "see guard-6621@ayoai-mind and rb-12@zds-mind\n"
                           "(`rb-349-prose-filter.md`) and `rb-334.preventive_guardrail`\n")
    r = _check(root)
    assert r.returncode == 0, r.stdout


def test_a_bare_id_is_refused_with_its_location(tmp_path):
    root = _tree(tmp_path, "fine\nthe guard-7749 rule\n", "also rb-5 here\n")
    r = _check(root)
    assert r.returncode == 1
    assert ".claude/rules/a.md:2:guard-7749" in r.stdout
    assert "core/config/conventions/b.md:1:rb-5" in r.stdout


def test_a_missing_scope_directory_is_not_a_pass(tmp_path):
    r = _check(tmp_path)
    assert r.returncode == 2


def test_the_live_repo_has_no_bare_id():
    r = _check(SCRIPTS.parents[1])
    assert r.returncode == 0, r.stdout[-400:]


def test_preflight_wrapper_refuses_a_source_with_a_bare_id(tmp_path):
    src = _tree(tmp_path / "src", "the guard-7749 rule\n")
    tgt = tmp_path / "tgt"
    tgt.mkdir()
    r = subprocess.run([BASH, WRAPPER.as_posix(), "--source", src.as_posix(), "--target", tgt.as_posix()],
                       capture_output=True, text=True)
    assert r.returncode == 2
    assert "REFUSED" in r.stderr and "guard-7749" in r.stderr


if __name__ == "__main__":
    sys.exit(subprocess.call([sys.executable, "-m", "pytest", "-q", __file__]))
