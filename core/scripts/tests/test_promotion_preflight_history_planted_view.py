""" -- the history check must not flag a line the PLANT writes.

The seed plant rewrites some lines in transit: goal ids in comments (seed
manifest rule G13). A target holding a line in that rewritten form -- after a
plant, or after a hand edit made to match one, as the redaction of a staging tip
is -- has a line its own history added and the source's RAW text lacks. The
g-115-10758 history check read it as authored prod-ahead, and the preflight
exited 2 on nothing a mirror would delete (3 of the 6 files flagged at the
redaction tip 86ea78c05e).

The fix also compares against the plant's view of the source file, but only for
lines the raw comparison already flagged, so it can drop a flag and never add
one. Each test below pins one half of that sentence.

Subprocess-based, with the helpers of test_promotion_preflight_history_prod_ahead.py:
the observable is the exit code and the history_prod_ahead map.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import yaml

from test_promotion_preflight_history_prod_ahead import (  # noqa: E402
    CODE, SCRIPT, SOURCE_EDIT, _commit, _pair,
)

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import _seed_transforms as xform  # noqa: E402

MANIFEST = "core/config/seed-manifest.yaml"
G13 = """transformations:
  - id: G13
    type: global_regex
    pattern: 'g-\\d{3}-\\d+'
    replacement: ''
    applies_to: ["core/**/*.sh"]
    when_in_context: "comment"
"""
RAW_COMMENT = "# widened the retry (g-115-13016)"


def _run(src: Path, tgt: Path) -> tuple[int, dict, str]:
    r = subprocess.run(
        [sys.executable, str(SCRIPT), "--source", str(src), "--target", str(tgt), "--json"],
        capture_output=True, text=True,
    )
    return r.returncode, json.loads(r.stdout), r.stderr


def _planted(body: str, scratch: Path) -> str:
    """`body` as the plant writes it, by the engine itself: the target below holds exactly this."""
    rules = yaml.safe_load(G13)["transformations"]
    out = xform.transform_file(CODE, body, rules, scratch)[0]
    assert out != body, "the rule rewrote nothing, so the fixture proves nothing"
    return out


def _scenario(tmp_path: Path, manifest: str | None, plant_body: str, source_body: str,
              target_tail: str = "") -> tuple[Path, Path]:
    """Target: the previous plant, then a hand edit that leaves every id-carrying
    comment in the plant's rewritten form. Source: the next release, ids intact."""
    target_body = _planted(plant_body, tmp_path) + target_tail
    src, tgt = _pair(tmp_path, CODE, plant_body, target_body, source_body)
    if manifest is not None:
        _commit(src, {MANIFEST: manifest}, SOURCE_EDIT, "add the seed manifest")
    return src, tgt


ONE = (f"echo a\n{RAW_COMMENT}\necho c\n",
       f"echo a\n{RAW_COMMENT}\necho b_upstream\necho c\n")


def _stripped(tmp_path: Path) -> str:
    return _planted(RAW_COMMENT + "\n", tmp_path).strip()


def test_a_line_the_plant_rewrites_is_not_prod_ahead(tmp_path):
    """The fix. Pre-fix this pair exits 2: the stripped comment is in the target's
    history, live at the target, and absent from the source's raw text."""
    src, tgt = _scenario(tmp_path, G13, *ONE)
    rc, d, err = _run(src, tgt)
    assert CODE in d["source_ahead_core"], d["source_ahead_core"]
    assert d["orphan_risk_core"] == [] and d["target_ahead_core"] == []
    assert d["history_prod_ahead"] == {}
    assert d["line_level_prod_ahead"] == {}
    assert "planted view unavailable" not in err
    assert rc == 0


def test_a_genuinely_added_line_still_blocks_when_the_rules_load(tmp_path):
    """Negative control, and the cap: six rewritten comments precede the one
    authored line. Capping before the view is applied would report five
    comments and lose the authored line."""
    comments = "".join(f"# retry knob {i} (g-115-1300{i})\n" for i in range(6))
    src, tgt = _scenario(
        tmp_path, G13,
        plant_body=f"echo a\n{comments}echo c\n",
        source_body=f"echo a\n{comments}echo b_upstream\necho c\n",
        target_tail="echo DOWNSTREAM_ONLY\n")
    rc, d, _ = _run(src, tgt)
    assert d["history_prod_ahead"] == {CODE: ["echo DOWNSTREAM_ONLY"]}
    assert rc == 2


def test_a_rule_that_does_not_cover_the_file_excuses_nothing(tmp_path):
    """The view is the plant's, not 'any line with an id removed': under a rule
    for another file type the plant would not write the stripped line, so the
    target's copy is authored."""
    src, tgt = _scenario(tmp_path, G13.replace("core/**/*.sh", "core/**/*.py"), *ONE)
    rc, d, _ = _run(src, tgt)
    assert d["history_prod_ahead"] == {CODE: [_stripped(tmp_path)]}
    assert rc == 2


def test_a_source_with_no_manifest_keeps_the_raw_comparison(tmp_path):
    """No manifest means no plant rules: the old behaviour, and no stderr noise."""
    src, tgt = _scenario(tmp_path, None, *ONE)
    rc, d, err = _run(src, tgt)
    assert d["history_prod_ahead"] == {CODE: [_stripped(tmp_path)]}
    assert "planted view unavailable" not in err
    assert rc == 2


def test_an_unreadable_manifest_warns_and_keeps_the_raw_comparison(tmp_path):
    """A loader that fails must say so, and must not excuse a line."""
    src, tgt = _scenario(tmp_path, "transformations: [unclosed\n", *ONE)
    rc, d, err = _run(src, tgt)
    assert d["history_prod_ahead"] == {CODE: [_stripped(tmp_path)]}
    assert "planted view unavailable" in err
    assert rc == 2
