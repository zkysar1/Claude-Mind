"""test_confidentiality_owner_terms.py --  (unit 8): the deployment's own sentinels are an
OPTIONAL TERM SOURCE of the confidentiality scan, not a second gate beside it.

Why (fleet-manager decision, board msg-20261022-035623-bravo-077): the scan derives its protected names from
the registry and the fleet manifest, so it cannot see the owner's literals (name, handle, workspace
directory). Those live in the world overlay (<world>/config/seed-local-scrub.yaml, `sentinels:`). The scan
reads that ONE list at run time; both plant steps already call the scan and already refuse with nothing
staged, so the list needs no gate of its own.

What is pinned:
  1. a listed term in a file or a path is a finding named by RULE, FILE and LINE, never the term; matching is
     literal, ASCII case-insensitive and NOT whole-word; LICENSE is exempt by exact name, at any depth
  2. counts per source, with a DECLARED zero: an absent overlay, an overlay that lists none and a source whose
     manifest names no overlay each say, in so many words, that nothing was checked
  3. a PRESENT overlay that cannot be read is COULD-NOT-RUN (4; 13 through --gate), never a clean tree
  4. built-in canaries: the rule plants a known term (glued, upper-case, in a path) and must report it, and
     every listed term is planted in three real shapes at run time; a later word boundary, a lost case fold
     or a lost LICENSE exemption turns the self-test red (guard-6233)
  5. the PR-body section states the source and carries no value

Every term below is a synthetic fixture. No real owner literal appears in this file.
"""
from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
sys.path.insert(0, str(CORE_SCRIPTS))

from _runtime_bash import bash_cmd  # noqa: E402  (guard-580: never a bare "bash")

SCAN_PY = CORE_SCRIPTS / "confidentiality-scan.py"
SCAN_SH = CORE_SCRIPTS / "confidentiality-scan.sh"

TERM_A = "Example-Owner"
TERM_B = "exampleworkspace1"
OVERLAY = f"rules: []\nsentinels:\n  - {TERM_A}\n  - {TERM_B}\n"
SEED_MANIFEST = "transformations:\n  - id: LOCAL\n    type: local_overlay\n    overlay: seed-local-scrub\n"


def _load():
    spec = importlib.util.spec_from_file_location("confidentiality_scan_owner_terms", SCAN_PY)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["confidentiality_scan_owner_terms"] = mod
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def cs():
    return _load()


@pytest.fixture(autouse=True)
def _fresh_world_cache():
    import _world_config
    _world_config.clear_cache()
    yield
    _world_config.clear_cache()


@pytest.fixture
def world(tmp_path):
    w = tmp_path / "world"
    (w / "config").mkdir(parents=True)
    (w / "config" / "seed-local-scrub.yaml").write_text(OVERLAY, encoding="utf-8")
    return w


@pytest.fixture
def source(tmp_path):
    s = tmp_path / "source"
    (s / "core" / "config" / "environments").mkdir(parents=True)
    (s / "core" / "config" / "environments" / "local.yaml").write_text(
        "environment_id: local\nbackend: local\n", encoding="utf-8")
    (s / "core" / "config" / "seed-manifest.yaml").write_text(SEED_MANIFEST, encoding="utf-8")
    return s


@pytest.fixture
def tree(tmp_path):
    t = tmp_path / "planted"
    (t / "core").mkdir(parents=True)
    (t / "core" / "a.txt").write_text("nothing private here\n", encoding="utf-8")
    (t / "README.md").write_text("a neutral readme\n", encoding="utf-8")
    return t


def _scan(tree, source, world, *extra, gate=False):
    env = dict(os.environ, MIND_WORLD=str(world))
    if gate:
        cmd = bash_cmd(SCAN_SH.as_posix(), "--gate", tree.as_posix(), "--source", source.as_posix(), *extra)
    else:
        cmd = [sys.executable, SCAN_PY.as_posix(), tree.as_posix(), "--source", source.as_posix(), *extra]
    return subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=300)


def _empty_world(tmp_path, name="w-empty"):
    w = tmp_path / name
    (w / "config").mkdir(parents=True)
    return w


# ---------------------------------------------------------------- 1. findings
def test_clean_tree_reports_the_overlay_as_a_source(tree, source, world):
    r = _scan(tree, source, world)
    assert r.returncode == 0, r.stderr
    assert "terms by source:" in r.stdout
    assert "overlay 2 sentinel(s), values withheld" in r.stdout


def test_a_hit_names_rule_file_and_line_never_the_term(tree, source, world, tmp_path):
    (tree / "core" / "b.txt").write_text(f"first line\nwritten by {TERM_A} on a box\n", encoding="utf-8")
    verdict, pr = tmp_path / "v.json", tmp_path / "pr.md"
    r = _scan(tree, source, world, "--verdict-out", str(verdict), "--pr-body-out", str(pr))
    assert r.returncode == 3, r.stdout + r.stderr
    assert re.search(r"core/b\.txt:2  named-entity/owner-term  fp=[0-9a-f]{8}", r.stdout), r.stdout
    blobs = (r.stdout + r.stderr + verdict.read_text(encoding="utf-8") + pr.read_text(encoding="utf-8")).lower()
    assert TERM_A.lower() not in blobs and TERM_B.lower() not in blobs, "the verdict must not carry the term"
    v = json.loads(verdict.read_text(encoding="utf-8"))
    assert v["rules"]["named-entity/owner-term"] == 1 and v["files_flagged"] == 1


@pytest.mark.parametrize("text", [TERM_A.lower(), TERM_A.upper(), f"xx{TERM_A}xx", f"user_{TERM_A.upper()}_x",
                                  f"{TERM_B}1"])
def test_matching_is_case_insensitive_and_not_whole_word(tree, source, world, text):
    (tree / "core" / "c.txt").write_text(f"value: {text}\n", encoding="utf-8")
    assert _scan(tree, source, world).returncode == 3


def test_two_terms_in_one_file_are_two_findings_in_one_file(tree, source, world, tmp_path):
    (tree / "core" / "d.txt").write_text(f"{TERM_A}\n{TERM_B}\n", encoding="utf-8")
    verdict = tmp_path / "v.json"
    r = _scan(tree, source, world, "--verdict-out", str(verdict))
    v = json.loads(verdict.read_text(encoding="utf-8"))
    assert r.returncode == 3
    assert v["rules"]["named-entity/owner-term"] == 2 and v["files_flagged"] == 1


def test_license_is_exempt_by_exact_name_at_any_depth(tree, source, world):
    (tree / "LICENSE").write_text(f"Copyright {TERM_A}\n", encoding="utf-8")
    (tree / "vendor").mkdir()
    (tree / "vendor" / "LICENSE").write_text(f"Copyright {TERM_B}\n", encoding="utf-8")
    assert _scan(tree, source, world).returncode == 0
    (tree / "vendor" / "LICENSE.md").write_text(f"Copyright {TERM_B}\n", encoding="utf-8")
    assert _scan(tree, source, world).returncode == 3, "only the exact name LICENSE is exempt"


def test_a_term_in_a_path_is_a_finding_at_line_zero(tree, source, world):
    (tree / "docs").mkdir()
    (tree / "docs" / f"{TERM_A.lower()}-notes.md").write_text("neutral\n", encoding="utf-8")
    r = _scan(tree, source, world)
    assert r.returncode == 3
    assert re.search(r"docs/\S+-notes\.md  named-entity/owner-term-path  fp=[0-9a-f]{8}", r.stdout), r.stdout


def test_binary_and_utf16_files_are_read_too(tree, source, world):
    (tree / "blob.bin").write_bytes(b"\x00\x01" + TERM_A.encode() + b"\x00\x02")
    assert _scan(tree, source, world).returncode == 3
    (tree / "blob.bin").unlink()
    (tree / "wide.txt").write_bytes(("see " + TERM_B).encode("utf-16-le"))
    assert _scan(tree, source, world).returncode == 3


def test_a_non_ascii_term_matches_itself(tree, source, tmp_path):
    w = _empty_world(tmp_path, "w-wide")
    (w / "config" / "seed-local-scrub.yaml").write_text("sentinels:\n  - Ünal-Owner\n", encoding="utf-8")
    assert _scan(tree, source, w).returncode == 0, "the run-time canary must pass for a non-ASCII term"
    (tree / "core" / "e.txt").write_text("by Ünal-Owner here\n", encoding="utf-8")
    assert _scan(tree, source, w).returncode == 3


def test_gate_mode_maps_a_hit_to_12(tree, source, world):
    (tree / "core" / "b.txt").write_text(f"{TERM_A}\n", encoding="utf-8")
    assert _scan(tree, source, world, gate=True).returncode == 12


# ---------------------------------------------------------------- 2. counts per source, declared zero
@pytest.mark.parametrize("variant,state,why", [
    ("absent", "absent", "the overlay file is absent"),
    ("empty-list", "overlay", "the overlay lists none"),
])
def test_zero_terms_is_declared_not_silent(tree, source, tmp_path, variant, state, why):
    w = _empty_world(tmp_path)
    if variant == "empty-list":
        (w / "config" / "seed-local-scrub.yaml").write_text("rules: []\nsentinels: []\n", encoding="utf-8")
    verdict = tmp_path / "v.json"
    r = _scan(tree, source, w, "--verdict-out", str(verdict))
    assert r.returncode == 0, r.stdout + r.stderr
    assert why in r.stdout and "nothing was checked for deployment-local sentinels" in r.stdout
    d = json.loads(verdict.read_text(encoding="utf-8"))["derivation"]
    assert d["owner_terms"] == 0 and d["owner_terms_source"] == state


@pytest.mark.parametrize("manifest", ["transformations: []\n", None])
def test_a_source_that_names_no_overlay_is_declared_too(tree, source, world, tmp_path, manifest):
    path = source / "core" / "config" / "seed-manifest.yaml"
    if manifest is None:
        path.unlink()
    else:
        path.write_text(manifest, encoding="utf-8")
    verdict = tmp_path / "v.json"
    r = _scan(tree, source, world, "--verdict-out", str(verdict))
    assert r.returncode == 0, r.stdout + r.stderr
    assert "names no overlay" in r.stdout and "nothing was checked for deployment-local sentinels" in r.stdout
    assert json.loads(verdict.read_text(encoding="utf-8"))["derivation"]["owner_terms_source"] == "not-declared"


# ---------------------------------------------------------------- 3. a present list that cannot be read
@pytest.mark.parametrize("body", ["", "rules: [unclosed\n", "- just\n- a list\n", "sentinels:\n  - ''\n"])
def test_a_present_but_unreadable_overlay_could_not_run(tree, source, world, body):
    (world / "config" / "seed-local-scrub.yaml").write_text(body, encoding="utf-8")
    r = _scan(tree, source, world)
    assert r.returncode == 4, r.stdout + r.stderr
    assert "COULD-NOT-RUN" in r.stderr and "sentinel list is unreadable" in r.stderr
    assert _scan(tree, source, world, gate=True).returncode == 13, "--gate maps could-not-run to 13, never a pass"


# ---------------------------------------------------------------- 4. the canaries
def test_self_test_passes_with_the_owner_term_canaries(cs):
    assert cs.self_test() == []


def test_self_test_goes_red_when_the_owner_matcher_is_dead(cs, monkeypatch):
    real = cs.Derivation.finalize

    def blind(self):
        real(self)
        self._owner_rx = None
        return self

    monkeypatch.setattr(cs.Derivation, "finalize", blind)
    failures = cs.self_test()
    assert any(x.startswith("owner-term:") for x in failures), failures
    assert any("owner-term finding" in x for x in failures), failures


def test_self_test_goes_red_when_a_word_boundary_is_added(cs, monkeypatch):
    """guard-6233: a boundary added for precision makes glued terms dead while plain-text canaries stay green."""
    real = cs.Derivation.finalize

    def bounded(self):
        real(self)
        if self.owner_terms:
            alt = b"|".join(re.escape(t.encode("utf-8")) for t in self.owner_terms)
            self._owner_rx = re.compile(rb"(?<![a-z0-9])(?:" + alt + rb")(?![a-z0-9])")
        return self

    monkeypatch.setattr(cs.Derivation, "finalize", bounded)
    assert any("glued" in x for x in cs.self_test())


def test_self_test_goes_red_when_the_license_exemption_is_lost(cs, monkeypatch):
    monkeypatch.setattr(cs, "OWNER_TERM_EXEMPT_NAMES", frozenset())
    assert any("LICENSE" in x for x in cs.self_test())


def test_the_run_time_canary_plants_each_listed_term_in_three_shapes(cs, source, world, monkeypatch):
    monkeypatch.setenv("MIND_WORLD", str(world))
    deriv = cs.derive(source)
    assert deriv.owner_source == "overlay" and len(deriv.owner_terms) == 2
    assert cs.owner_term_canary(deriv) == []


def test_the_run_time_canary_names_the_ordinal_never_the_term(cs, source, world, monkeypatch):
    monkeypatch.setenv("MIND_WORLD", str(world))
    deriv = cs.derive(source)
    real = cs.Derivation.finalize

    def blind(self):
        real(self)
        self._owner_rx = None
        return self

    monkeypatch.setattr(cs.Derivation, "finalize", blind)
    failures = cs.owner_term_canary(deriv)
    assert len(failures) == 2
    assert all(re.fullmatch(r"owner term #\d+: planted in 3 shapes, reported in 0", f) for f in failures), failures


def test_a_failed_run_time_canary_is_could_not_run(cs, tree, source, world, monkeypatch, capsys):
    """main() must honour the canary: a listed term the matcher cannot find reads as a clean tree otherwise."""
    monkeypatch.setenv("MIND_WORLD", str(world))
    monkeypatch.setattr(cs, "owner_term_canary", lambda deriv: ["owner term #1: planted in 3 shapes, reported in 0"])
    assert cs.main([str(tree), "--source", str(source)]) == 4
    err = capsys.readouterr().err
    assert "COULD-NOT-RUN" in err and "failed its own canary" in err and "owner term #1" in err


# ---------------------------------------------------------------- 5. the PR-body section
def test_pr_section_states_the_source_and_carries_no_value(tree, source, world, tmp_path):
    pr = tmp_path / "pr.md"
    assert _scan(tree, source, world, "--pr-body-out", str(pr)).returncode == 0
    text = pr.read_text(encoding="utf-8")
    assert "Optional owner-term source: overlay 2 sentinel(s), values withheld" in text
    assert TERM_A.lower() not in text.lower() and TERM_B.lower() not in text.lower()


def test_pr_section_declares_a_zero_in_so_many_words(tree, source, tmp_path):
    pr = tmp_path / "pr.md"
    assert _scan(tree, source, _empty_world(tmp_path), "--pr-body-out", str(pr)).returncode == 0
    assert "nothing was checked for deployment-local sentinels" in pr.read_text(encoding="utf-8")
