"""test_seed_license_copyright_kept.py -- the plant must not rewrite the LICENSE copyright line ().

Background (2026-10-21, g-115-13016):
  seed-manifest.yaml marks the LICENSE entry "leave as-is": the copyright holder is the
  owner, by design. G6c (the owner's first name -> `user`, applies_to `**/*`) rewrote it
  anyway, so every planted LICENSE read "Copyright (c) 2026 user ..." -- a wrong legal
  notice in the staging repo. The entry's comment was a statement of intent with no mechanism behind it.
  Fix: G6c carries `excludes_paths: ["LICENSE"]`.

These tests load the REAL manifest and run the REAL LICENSE through the REAL transform engine,
so dropping the exclusion (or widening another rule onto LICENSE) fails the suite. The control
runs the same copyright line through an ordinary path, which keeps the assertion from passing
vacuously if the line ever stopped containing a rewritable token.

Since g-115-13016 unit 5, G6c is not in the manifest: a rule whose pattern names the owner lives in
the deployment-local overlay (<world>/config/seed-local-scrub.yaml, see _seed_local_overlay.py), which
the plant expands in place. The real-data tests below expand it the same way and SKIP where the
overlay is absent (a destination, CI), because there is no G6c to test. The synthetic test at the
bottom runs everywhere and pins the engine behavior G6c relies on.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest
import yaml

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
REPO_ROOT = CORE_SCRIPTS.parent.parent
SEED_MANIFEST = REPO_ROOT / "core" / "config" / "seed-manifest.yaml"
LICENSE = REPO_ROOT / "LICENSE"

_spec = importlib.util.spec_from_file_location(
    "_seed_transforms", CORE_SCRIPTS / "_seed_transforms.py"
)
_st = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_st)

sys.path.insert(0, str(CORE_SCRIPTS))
import _seed_local_overlay as _ov  # noqa: E402


def _rules() -> list:
    """The manifest's transformations with the deployment-local overlay expanded, as a plant sees them."""
    manifest = yaml.safe_load(SEED_MANIFEST.read_text(encoding="utf-8"))
    return _ov.expand_local_overlays(manifest.get("transformations", []))


def _real_rules() -> list:
    rules = _rules()
    if not any(r.get("id") == "G6c" for r in rules):
        pytest.skip("no deployment-local seed-scrub overlay on this box: the copyright rule G6c lives there")
    return rules


def _copyright_line() -> str:
    for line in LICENSE.read_text(encoding="utf-8").splitlines():
        if line.startswith("Copyright (c)"):
            return line
    raise AssertionError("LICENSE has no 'Copyright (c)' line; this guard has nothing to protect")


def test_license_is_untouched_by_the_plant_transforms():
    content = LICENSE.read_text(encoding="utf-8")
    out, _applied, _skipped = _st.transform_file("LICENSE", content, _real_rules(), REPO_ROOT)
    assert out == content, "a transform rewrote the LICENSE; the copyright line must plant as-is"


def test_copyright_line_survives_verbatim():
    line = _copyright_line()
    out, _applied, _skipped = _st.transform_file("LICENSE", line + "\n", _real_rules(), REPO_ROOT)
    assert out == line + "\n"


def test_control_same_line_in_an_ordinary_file_is_still_rewritten():
    """Positive control: the exclusion is scoped to LICENSE, not a disabled rule."""
    line = _copyright_line() + "\n"
    out, applied, _skipped = _st.transform_file("docs/example-notes.md", line, _real_rules(), REPO_ROOT)
    assert out != line, (
        "the control line was not rewritten anywhere, so the LICENSE assertions above prove nothing; "
        "if the copyright holder token changed, point this control at a token a global rule still rewrites"
    )
    assert "G6c" in applied


def test_the_exclusion_is_declared_on_g6c_and_names_only_license():
    g6c = next(r for r in _real_rules() if r.get("id") == "G6c")
    assert g6c.get("excludes_paths") == ["LICENSE"]


def test_excludes_paths_keeps_a_rule_off_the_license_and_on_every_other_file():
    """Runs everywhere (synthetic rule, no overlay needed): the engine behavior G6c depends on."""
    rule = {
        "id": "S1",
        "type": "global_regex",
        "pattern": "Example-Owner",
        "replacement": "user",
        "applies_to": ["**/*"],
        "excludes_paths": ["LICENSE"],
    }
    line = "Copyright (c) 2026 Example-Owner\n"
    out, applied, _skipped = _st.transform_file("LICENSE", line, [rule], REPO_ROOT)
    assert out == line and "S1" not in applied
    out, applied, _skipped = _st.transform_file("docs/example-notes.md", line, [rule], REPO_ROOT)
    assert out == "Copyright (c) 2026 user\n" and "S1" in applied
