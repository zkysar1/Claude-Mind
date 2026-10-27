"""test_seed_local_overlay.py -- scrub rules that name the deployment's owner live in a world overlay,
not in the shipped seed manifest (g-115-13016, unit 5).

Background (2026-10-22, g-115-13016):
  seed-manifest.yaml ships to every destination. Nine of its rules (G5..G8b) had patterns that NAME the
  owner, the workspace directory and the mail domain. A rule that names what it removes ships what it
  removes, so the staging repo carried the very literals the plant scrubbed from every other file. The
  rules moved, verbatim, to <world>/config/seed-local-scrub.yaml, which no plant carries. The manifest
  keeps one `local_overlay` placeholder where they ran (between G4 and G9) and
  _seed_local_overlay.expand_local_overlays() puts them back, in place, wherever the manifest is read.

What is pinned:
  1. expansion is in place and ordered; expanded rules transform a file; the domain-leak marker
     semantics (skipped unless `apply_even_if_exempt`) survive the move; the cached overlay is not aliased
  2. failure posture: an ABSENT overlay applies nothing and says so once; a PRESENT overlay that is
     unreadable, empty, or invalid raises (a half-applied scrub is worse than a refused plant)
  3. validation: only global_regex, unique string ids, compilable patterns, no collision with the manifest
  4. sentinels, the print-sentinels CLI, and seed-path-self-reference-scan.sh, which consumes them
  5. the shipped manifest: one placeholder between G4 and G9, none of the moved ids, and none of this
     deployment's own sentinel tokens (real-data guard, skipped where the overlay is absent)

Every token below is a synthetic fixture. No real owner literal appears in this file.
"""

from __future__ import annotations

import importlib.util
import os
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest
import yaml

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
REPO_ROOT = CORE_SCRIPTS.parent.parent
SEED_MANIFEST = REPO_ROOT / "core" / "config" / "seed-manifest.yaml"
INIT_WORLD = CORE_SCRIPTS / "init-world.sh"
SCAN = CORE_SCRIPTS / "seed-path-self-reference-scan.sh"
OVERLAY_SCRIPT = CORE_SCRIPTS / "_seed_local_overlay.py"
BASH = shutil.which("bash")

sys.path.insert(0, str(CORE_SCRIPTS))
import _seed_local_overlay as ov  # noqa: E402
import _seed_transforms as xform  # noqa: E402

_spec = importlib.util.spec_from_file_location("_seed_engine", CORE_SCRIPTS / "_seed_engine.py")
eng = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(eng)

PLACEHOLDER = {"id": "LOCAL", "type": "local_overlay", "overlay": "seed-local-scrub"}
EXEMPT = "# domain-leak-exempt: fixture\n"
BEFORE = {"id": "A1", "type": "global_regex", "pattern": "alpha-token", "replacement": "a", "applies_to": ["**/*"]}
AFTER = {"id": "B1", "type": "global_regex", "pattern": "beta-token", "replacement": "b", "applies_to": ["**/*"]}

TWO_RULES = """
    rules:
      - {id: L1, type: global_regex, pattern: Example-Owner, replacement: user, applies_to: ["**/*"]}
      - {id: L2, type: global_regex, pattern: ExampleWorkspace, replacement: workspace,
         applies_to: ["**/*"], apply_even_if_exempt: true}
    sentinels:
      - Example-Owner
      - ExampleWorkspace
"""


@pytest.fixture
def world(tmp_path, monkeypatch):
    """A scratch world directory the overlay helper resolves through MIND_WORLD."""
    w = tmp_path / "world"
    (w / "config").mkdir(parents=True)
    monkeypatch.setenv("MIND_WORLD", str(w))
    ov._warned.clear()
    return w


def _write_overlay(world: Path, body: str) -> None:
    (world / "config" / "seed-local-scrub.yaml").write_text(textwrap.dedent(body), encoding="utf-8")


def _manifest_rules() -> list:
    return yaml.safe_load(SEED_MANIFEST.read_text(encoding="utf-8"))["transformations"]


def _ids(rules: list) -> list:
    return [r["id"] for r in rules]


# --- 1. expansion ----------------------------------------------------------------------------------


def test_expansion_replaces_the_placeholder_in_place_and_in_order(world):
    _write_overlay(world, TWO_RULES)
    out = ov.expand_local_overlays([BEFORE, PLACEHOLDER, AFTER])
    assert _ids(out) == ["A1", "L1", "L2", "B1"]
    assert all(r.get("type") != ov.OVERLAY_TYPE for r in out), "the placeholder must not survive expansion"


def test_expanded_rules_transform_a_file(world):
    _write_overlay(world, TWO_RULES)
    rules = ov.expand_local_overlays([BEFORE, PLACEHOLDER, AFTER])
    out, applied, _skipped = xform.transform_file(
        "docs/notes.md", "owner Example-Owner in ExampleWorkspace\n", rules, REPO_ROOT
    )
    assert out == "owner user in workspace\n"
    assert "L1" in applied and "L2" in applied


def test_overlay_rules_keep_the_exempt_marker_semantics(world):
    """The move must not change who the rules reach: L1 is skipped for a marker-exempt file,
    L2 (`apply_even_if_exempt`) pierces it. This is the contract the manifest rules had."""
    _write_overlay(world, TWO_RULES)
    rules = ov.expand_local_overlays([PLACEHOLDER])
    out, applied, _skipped = xform.transform_file(
        "core/scripts/x.py", EXEMPT + "Example-Owner ExampleWorkspace\n", rules, REPO_ROOT
    )
    assert "Example-Owner" in out, "a rule without apply_even_if_exempt must leave an exempt file alone"
    assert "ExampleWorkspace" not in out and "workspace" in out
    assert "L2" in applied and "L1" not in applied


def test_expansion_does_not_alias_the_cached_overlay(world):
    """load_world_config caches the parsed overlay; expansion must hand out copies."""
    _write_overlay(world, TWO_RULES)
    first = ov.expand_local_overlays([PLACEHOLDER])
    first[0]["replacement"] = "MUTATED"
    assert ov.expand_local_overlays([PLACEHOLDER])[0]["replacement"] == "user"


def test_a_list_without_a_placeholder_is_returned_unchanged(world):
    assert ov.expand_local_overlays([BEFORE, AFTER]) == [BEFORE, AFTER]
    assert ov.expand_local_overlays(None) == []


def test_load_manifest_expands_the_placeholder(world, tmp_path):
    _write_overlay(world, TWO_RULES)
    manifest = tmp_path / "manifest.yaml"
    manifest.write_text(
        yaml.safe_dump({"version": 1, "transformations": [BEFORE, PLACEHOLDER, AFTER]}), encoding="utf-8"
    )
    loaded = eng.load_manifest(manifest)
    assert _ids(loaded["transformations"]) == ["A1", "L1", "L2", "B1"]
    assert loaded["version"] == 1, "a non-transformation key must come through untouched"


# --- 2. failure posture ----------------------------------------------------------------------------


def test_absent_overlay_applies_nothing_and_says_so_once(world, capsys):
    out = ov.expand_local_overlays([BEFORE, PLACEHOLDER, AFTER])
    assert _ids(out) == ["A1", "B1"]
    err = capsys.readouterr().err
    assert "seed-local-scrub" in err and "NOT applied" in err
    ov.expand_local_overlays([PLACEHOLDER])
    assert capsys.readouterr().err == "", "the notice is once per process, not once per call"


def test_malformed_overlay_is_refused_not_treated_as_absent(world):
    _write_overlay(world, "rules: [unclosed\n")
    with pytest.raises(ov.OverlayError, match="not a readable YAML mapping"):
        ov.expand_local_overlays([PLACEHOLDER])


@pytest.mark.parametrize("body", ["", "# only a comment\n", "- a\n- list\n"])
def test_empty_or_non_mapping_overlay_is_refused_not_treated_as_absent(world, body):
    """An emptied file would otherwise read as 'no rules' on the origin deployment, which
    passes the owner's literals through unscrubbed. Loud is the safe direction here."""
    _write_overlay(world, body)
    with pytest.raises(ov.OverlayError, match="not a readable YAML mapping"):
        ov.expand_local_overlays([PLACEHOLDER])


def test_init_world_stub_is_valid_and_inert(world, capsys):
    lines = INIT_WORLD.read_text(encoding="utf-8").splitlines()
    start = next(
        i for i, ln in enumerate(lines) if ln.startswith("if seed_needed") and "seed-local-scrub.yaml" in ln
    )
    body = []
    for ln in lines[start + 1 :]:
        if ln == "EOF":
            break
        body.append(ln)
    else:
        raise AssertionError("the seed-local-scrub heredoc in init-world.sh has no EOF terminator")
    _write_overlay(world, "\n".join(body) + "\n")
    assert ov.expand_local_overlays([BEFORE, PLACEHOLDER, AFTER]) == [BEFORE, AFTER]
    assert ov.sentinels([PLACEHOLDER]) == []
    assert capsys.readouterr().err == "", "a present stub is not an absent overlay: no notice"


# --- 3. validation ---------------------------------------------------------------------------------

_RULE = "{id: L1, type: global_regex, pattern: x, replacement: y}"


@pytest.mark.parametrize(
    "body, needle",
    [
        ("rules: not-a-list\n", "must be a list"),
        ("rules:\n  - just-a-string\n", "not a mapping"),
        ("rules:\n  - {type: global_regex, pattern: x, replacement: y}\n", "no string `id`"),
        ("rules:\n  - {id: L1, type: inline_edit, pattern: x, replacement: y}\n", "only global_regex"),
        ("rules:\n  - {id: L1, type: global_regex, replacement: y}\n", "no `pattern`"),
        ("rules:\n  - {id: L1, type: global_regex, pattern: '(', replacement: y}\n", "does not compile"),
        (f"rules:\n  - {_RULE}\n  - {_RULE}\n", "already used"),
    ],
)
def test_invalid_overlay_rules_are_refused(world, body, needle):
    _write_overlay(world, body)
    with pytest.raises(ov.OverlayError, match=needle):
        ov.expand_local_overlays([PLACEHOLDER])


def test_overlay_id_may_not_reuse_a_manifest_id(world):
    _write_overlay(world, f"rules:\n  - {_RULE}\n")
    clash = {"id": "L1", "type": "global_regex", "pattern": "q", "replacement": "r"}
    with pytest.raises(ov.OverlayError, match="already used"):
        ov.expand_local_overlays([clash, PLACEHOLDER])


def test_a_placeholder_without_an_overlay_name_is_refused():
    with pytest.raises(ov.OverlayError, match="needs an `overlay:` name"):
        ov.expand_local_overlays([{"id": "LOCAL", "type": "local_overlay"}])


# --- 4. sentinels, the CLI, and the scan script that consumes them ----------------------------------


def test_sentinels_come_from_the_overlay(world):
    _write_overlay(world, TWO_RULES)
    assert ov.sentinels([BEFORE, PLACEHOLDER]) == ["Example-Owner", "ExampleWorkspace"]


def test_sentinels_of_an_absent_overlay_are_empty(world):
    assert ov.sentinels([PLACEHOLDER]) == []


@pytest.mark.parametrize("bad", ["[1]", "['']", "[null]"])
def test_non_string_or_blank_sentinels_are_refused(world, bad):
    _write_overlay(world, f"rules: []\nsentinels: {bad}\n")
    with pytest.raises(ov.OverlayError, match="sentinels"):
        ov.sentinels([PLACEHOLDER])


def _run(cmd: list, world: Path, **kw) -> subprocess.CompletedProcess:
    env = dict(os.environ, MIND_WORLD=str(world))
    return subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=120, **kw)


def _manifest_file(tmp_path: Path) -> Path:
    m = tmp_path / "manifest.yaml"
    m.write_text(yaml.safe_dump({"transformations": [BEFORE, PLACEHOLDER]}), encoding="utf-8")
    return m


def test_print_sentinels_cli_prints_one_token_per_line(world, tmp_path):
    _write_overlay(world, TWO_RULES)
    r = _run([sys.executable, str(OVERLAY_SCRIPT), "print-sentinels", "--manifest", str(_manifest_file(tmp_path))], world)
    assert r.returncode == 0, r.stderr
    assert r.stdout.splitlines() == ["Example-Owner", "ExampleWorkspace"]


def test_print_sentinels_cli_exits_2_on_an_unusable_overlay(world, tmp_path):
    _write_overlay(world, "rules: [unclosed\n")
    r = _run([sys.executable, str(OVERLAY_SCRIPT), "print-sentinels", "--manifest", str(_manifest_file(tmp_path))], world)
    assert r.returncode == 2
    assert r.stderr.count("ERROR:") == 1 and r.stdout == ""


@pytest.fixture
def planted_tree(tmp_path):
    tree = tmp_path / "dest"
    (tree / "docs").mkdir(parents=True)
    (tree / "docs" / "hit.md").write_text("mentions Example-Owner here\n", encoding="utf-8")
    (tree / "docs" / "exempt.py").write_text(EXEMPT + "Example-Owner\n", encoding="utf-8")
    (tree / "docs" / "clean.md").write_text("nothing to see\n", encoding="utf-8")
    return tree


needs_bash = pytest.mark.skipif(BASH is None, reason="bash not available")


@needs_bash
def test_scan_finds_a_token_the_overlay_declares_and_honors_the_exempt_marker(world, planted_tree):
    _write_overlay(world, TWO_RULES)
    r = _run([BASH, str(SCAN), str(planted_tree)], world)
    assert r.returncode == 1, (r.stdout, r.stderr)
    assert "hit.md" in r.stdout
    assert "exempt.py" not in r.stdout and "clean.md" not in r.stdout


@needs_bash
def test_scan_does_not_know_a_token_the_overlay_does_not_declare(world, planted_tree):
    """Positive control for the test above: the token is not in the shipped list, so with an
    empty overlay the same tree scans clean. Whatever finds it is the overlay, not the script."""
    _write_overlay(world, "rules: []\nsentinels: []\n")
    r = _run([BASH, str(SCAN), str(planted_tree)], world)
    assert r.returncode == 0, (r.stdout, r.stderr)


@needs_bash
def test_scan_with_no_overlay_runs_on_the_framework_tokens_and_says_so(world, planted_tree):
    r = _run([BASH, str(SCAN), str(planted_tree)], world)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert "NOT applied" in r.stderr


@needs_bash
def test_scan_refuses_to_run_over_an_unreadable_overlay(world, planted_tree):
    """An unreadable overlay must not read as a clean scan over an unscanned list."""
    _write_overlay(world, "rules: [unclosed\n")
    r = _run([BASH, str(SCAN), str(planted_tree)], world)
    assert r.returncode == 2, (r.stdout, r.stderr)
    assert "Refusing to scan" in r.stderr


# --- 5. the shipped manifest -----------------------------------------------------------------------


def test_shipped_manifest_holds_one_overlay_placeholder_between_g4_and_g9():
    rules = _manifest_rules()
    placeholders = [r for r in rules if r.get("type") == ov.OVERLAY_TYPE]
    assert [p["overlay"] for p in placeholders] == ["seed-local-scrub"]
    ids = _ids(rules)
    assert ids.index("G4") < ids.index(placeholders[0]["id"]) < ids.index("G9"), (
        "the moved rules ran between G4 and G9; their position is part of what they do"
    )


def test_shipped_manifest_no_longer_holds_the_moved_rules():
    moved = {"G5", "G5b", "G5c", "G6", "G6b", "G6c", "G7", "G8", "G8b"}
    assert not (moved & set(_ids(_manifest_rules()))), "a moved rule id is back in the shipped manifest"


def test_shipped_manifest_names_none_of_this_deployments_sentinels():
    """Real-data guard. Runs against the world this box actually has (conftest unsets MIND_WORLD),
    so it is meaningful only where the overlay exists; at a destination there is nothing to compare."""
    tokens = ov.sentinels([PLACEHOLDER])
    if not tokens:
        pytest.skip("no deployment-local overlay on this box: nothing to compare the manifest against")
    text = SEED_MANIFEST.read_text(encoding="utf-8")
    leaked = [t for t in tokens if t in text]
    assert not leaked, (
        f"{len(leaked)} of {len(tokens)} deployment sentinel token(s) appear in the shipped manifest; "
        "move the rule that names them into <world>/config/seed-local-scrub.yaml"
    )
