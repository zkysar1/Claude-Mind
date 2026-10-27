"""test_confidentiality_fleet_manifest.py -- : the fleet manifest is read at BOTH of its locations.

Why: g-115-13016 moved the fleet manifest out of the shipped tier (core/config/) into the deployment's world
(<world>/config/). The scan still read only the old path, so on the live source its derived-address rule saw
0 nodes and printed CLEAN while the world held the whole fleet: the instrument reported nothing wrong because
it read nothing. The suite stayed green because its fixtures write the manifest to the old path.

What is pinned:
  1. a node count read from the world location equals fleet_config_parity's own read of the same file; an
     address and a qualified host taken from a SYNTHETIC world manifest are flagged derived-address, and the
     same plant scanned without that manifest is not (positive and negative control)
  2. both locations are read and counted on their own; the summary, the verdict's derivation block and the
     PR-body section state each; a source with no manifest at either is a DECLARED zero, never a silent one
  3. a present manifest that cannot be read is COULD-NOT-RUN at either location (4; 13 through --gate)
  4. the self-test carries a canary for the world read and goes red when either read is disabled
  5. the scanner's world-relative path equals the one fleet_config_parity reads, so the two cannot drift apart

Every test fixes the world dir (MIND_WORLD, or derive(world_dir=...)); none reads the real one.

FIXTURE HYGIENE: this file ships in the seed and is scanned by the gate it tests. Every address-shaped literal is
assembled from fragments with _j(), and every node below is synthetic.
"""
from __future__ import annotations

import ast
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
sys.path.insert(0, str(CORE_SCRIPTS))

from _runtime_bash import bash_cmd  # noqa: E402  (guard-580: never a bare "bash")

SCAN_PY = CORE_SCRIPTS / "confidentiality-scan.py"
SCAN_SH = CORE_SCRIPTS / "confidentiality-scan.sh"
PARITY_PY = CORE_SCRIPTS / "fleet_config_parity.py"


def _j(*parts: str) -> str:
    return "".join(parts)


# A world node whose address sits in the redaction-placeholder net: the SHAPE rule lets it through, so only
# the derived rule can catch it. The hosts are qualified names no shape rule knows.
WORLD_ADDR = _j("100", ".64.0.9")
WORLD_HOST = _j("zz-world-node", ".internal.invalid")
LEGACY_HOST = _j("zz-legacy-node", ".internal.invalid")
BARE_LABEL = "zz-bare-label"
WORLD_NODES = [{"host": BARE_LABEL, "addr": WORLD_ADDR, "user": "root"}, {"host": WORLD_HOST}]
LEGACY_NODES = [{"host": LEGACY_HOST}]


def _load():
    spec = importlib.util.spec_from_file_location("confidentiality_scan_fleet_manifest", SCAN_PY)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["confidentiality_scan_fleet_manifest"] = mod
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def cs():
    return _load()


@pytest.fixture(scope="module")
def fcp():
    import fleet_config_parity
    return fleet_config_parity


@pytest.fixture(autouse=True)
def _pinned_world(tmp_path, monkeypatch):
    """A test that forgets to pin still never reaches the real world: derive() resolves it from MIND_WORLD."""
    w = tmp_path / "pinned-world"
    w.mkdir()
    monkeypatch.setenv("MIND_WORLD", str(w))


def _source(tmp_path: Path, legacy_nodes=None, legacy_raw: str | None = None) -> Path:
    s = tmp_path / "source"
    (s / "core" / "config" / "environments").mkdir(parents=True)
    (s / "core" / "config" / "environments" / "local.yaml").write_text(
        "environment_id: local\nbackend: local\n", encoding="utf-8")
    if legacy_nodes is not None:
        legacy_raw = yaml.safe_dump({"nodes": legacy_nodes})
    if legacy_raw is not None:
        (s / "core" / "config" / "fleet-manifest.yaml").write_text(legacy_raw, encoding="utf-8")
    return s


def _world(tmp_path: Path, name: str = "world", nodes=None, raw: str | None = None) -> Path:
    w = tmp_path / name
    (w / "config").mkdir(parents=True)
    if nodes is not None:
        raw = yaml.safe_dump({"nodes": nodes})
    if raw is not None:
        (w / "config" / "fleet-manifest.yaml").write_text(raw, encoding="utf-8")
    return w


def _tree(tmp_path: Path, files: dict | None = None) -> Path:
    t = tmp_path / "planted"
    (t / "docs").mkdir(parents=True)
    (t / "README.md").write_text("a framework seed with nothing private\n", encoding="utf-8")
    for rel, text in (files or {}).items():
        p = t / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    return t


def _run(tree, source, world, *extra, gate=False):
    env = dict(os.environ, MIND_WORLD=str(world))
    if gate:
        cmd = bash_cmd(SCAN_SH.as_posix(), "--gate", tree.as_posix(), "--source", source.as_posix(), *extra)
    else:
        cmd = [sys.executable, SCAN_PY.as_posix(), tree.as_posix(), "--source", source.as_posix(), *extra]
    return subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=300)


# ---------------------------------------------------------------- 1. the world location, both directions
def test_world_nodes_equal_the_parity_modules_own_read_of_the_same_file(cs, fcp, tmp_path):
    world = _world(tmp_path, nodes=WORLD_NODES)
    manifest, err = fcp._load_manifest(world / "config" / "fleet-manifest.yaml")
    assert err is None
    d = cs.derive(_source(tmp_path), world_dir=world)
    assert d.fleet_nodes == d.fleet_nodes_world == len(manifest["nodes"]) == len(WORLD_NODES)
    assert (d.fleet_nodes_source, d.fleet_source_state, d.fleet_world_state) == (0, "absent", "read")


def test_a_world_manifest_address_is_flagged_and_the_same_plant_without_it_is_not(cs, tmp_path):
    src = _source(tmp_path)
    tree = _tree(tmp_path, {"cfg/nodes.yaml": f"- addr: {WORLD_ADDR}\n- host: {WORLD_HOST}\n"})
    with_world = cs.scan_tree(tree, cs.derive(src, world_dir=_world(tmp_path, nodes=WORLD_NODES)))
    without = cs.scan_tree(tree, cs.derive(src, world_dir=_world(tmp_path, "empty-world")))
    assert with_world["verdict"] == "BLOCKED"
    assert with_world["rules"] == {"network-cloud-id/derived-address": 2}, with_world["rules"]
    assert without["verdict"] == "CLEAN", without["findings"]
    blobs = [json.dumps(with_world), cs.render_summary(with_world), cs.render_pr_section(with_world)]
    for blob in blobs:
        for leaked in (WORLD_ADDR, WORLD_HOST):
            assert leaked not in blob, "the verdict must not carry the matched text"


def test_a_bare_host_label_in_the_world_manifest_is_not_a_term(cs, tmp_path):
    d = cs.derive(_source(tmp_path), world_dir=_world(tmp_path, nodes=WORLD_NODES))
    assert not d.matches(f"measured on {BARE_LABEL} today")
    assert d.matches(WORLD_ADDR) and d.matches(WORLD_HOST)


# ---------------------------------------------------------------- 2. both locations, counted on their own
def test_both_locations_are_read_and_counted_separately(cs, tmp_path):
    d = cs.derive(_source(tmp_path, legacy_nodes=LEGACY_NODES), world_dir=_world(tmp_path, nodes=WORLD_NODES))
    assert (d.fleet_nodes_source, d.fleet_nodes_world, d.fleet_nodes) == (1, 2, 3)
    assert d.matches(LEGACY_HOST) and d.matches(WORLD_HOST) and d.matches(WORLD_ADDR)
    tree = _tree(tmp_path)
    v = cs.scan_tree(tree, d)
    want = "source tree: 1 node(s), world: 2 node(s) -> 3 address(es)"
    assert want in cs.render_summary(v) and want in cs.render_pr_section(v)
    assert {k: v["derivation"][k] for k in ("fleet_nodes_source", "fleet_nodes_world", "fleet_nodes")} == {
        "fleet_nodes_source": 1, "fleet_nodes_world": 2, "fleet_nodes": 3}
    assert "declared zero" not in cs.render_summary(v) + cs.render_pr_section(v)


def test_the_source_trees_own_manifest_is_still_read_when_the_world_has_none(cs, tmp_path):
    d = cs.derive(_source(tmp_path, legacy_nodes=LEGACY_NODES), world_dir=_world(tmp_path, "empty-world"))
    assert (d.fleet_nodes_source, d.fleet_nodes_world, d.fleet_source_state, d.fleet_world_state) == (
        1, 0, "read", "absent")
    v = cs.scan_tree(_tree(tmp_path, {"cfg/n.yaml": f"host: {LEGACY_HOST}\n"}), d)
    assert v["verdict"] == "BLOCKED" and v["rules"] == {"network-cloud-id/derived-address": 1}


@pytest.mark.parametrize("variant,world_part", [
    ("no-file-at-either", "world: no file"),
    ("world-lists-none", "world: 0 node(s)"),
    ("world-unresolved", "world: directory unresolved"),
])
def test_zero_nodes_is_declared_in_the_summary_and_the_pr_section(cs, tmp_path, monkeypatch, variant, world_part):
    src = _source(tmp_path)
    if variant == "world-unresolved":
        import _world_config
        monkeypatch.setattr(_world_config, "_resolve_world_dir", lambda: None)
        d = cs.derive(src)
    else:
        d = cs.derive(src, world_dir=_world(tmp_path, nodes=[] if variant == "world-lists-none" else None))
    assert d.fleet_nodes == 0
    v = cs.scan_tree(_tree(tmp_path), d)
    for text in (cs.render_summary(v), cs.render_pr_section(v)):
        assert "declared zero" in text and "nothing was checked for fleet addresses or qualified host names" in text
        assert f"source tree: no file, {world_part} -> 0 address(es)" in text, text


def test_cli_verdict_carries_the_per_location_counts_and_the_declared_zero(tmp_path):
    src, tree = _source(tmp_path), _tree(tmp_path)
    verdict, pr = tmp_path / "v.json", tmp_path / "pr.md"
    r = _run(tree, src, _world(tmp_path, nodes=WORLD_NODES), "--verdict-out", str(verdict), "--pr-body-out", str(pr))
    assert r.returncode == 0, r.stdout + r.stderr
    d = json.loads(verdict.read_text(encoding="utf-8"))["derivation"]
    assert (d["fleet_nodes_source"], d["fleet_source_state"], d["fleet_nodes_world"], d["fleet_world_state"]) == (
        0, "absent", 2, "read")
    assert "source tree: no file, world: 2 node(s) -> 2 address(es)" in r.stdout
    assert "Fleet manifest, by location: source tree: no file, world: 2 node(s)" in pr.read_text(encoding="utf-8")
    r = _run(tree, src, _world(tmp_path, "empty-world"), "--verdict-out", str(verdict))
    assert r.returncode == 0, r.stdout + r.stderr
    assert "declared zero" in r.stdout
    assert json.loads(verdict.read_text(encoding="utf-8"))["derivation"]["fleet_world_state"] == "absent"


def test_cli_blocks_a_world_manifest_address_and_the_gate_maps_it_to_12(tmp_path):
    src = _source(tmp_path)
    tree = _tree(tmp_path, {"cfg/nodes.yaml": f"- addr: {WORLD_ADDR}\n"})
    world = _world(tmp_path, nodes=WORLD_NODES)
    r = _run(tree, src, world)
    assert r.returncode == 3 and "network-cloud-id/derived-address" in r.stdout, r.stdout + r.stderr
    assert WORLD_ADDR not in r.stdout + r.stderr
    assert _run(tree, src, world, gate=True).returncode == 12
    assert _run(tree, src, _world(tmp_path, "empty-world")).returncode == 0, "the same plant, no manifest: not flagged"


# ---------------------------------------------------------------- 3. a present manifest that cannot be read
@pytest.mark.parametrize("where", ["source tree", "world"])
@pytest.mark.parametrize("body", ["nodes: [unclosed\n", "nodes: {a: 1}\n"], ids=["unparseable", "nodes-not-a-list"])
def test_a_present_but_unreadable_manifest_is_could_not_run_at_either_location(cs, tmp_path, where, body):
    src = _source(tmp_path, legacy_raw=body if where == "source tree" else None)
    world = _world(tmp_path, raw=body if where == "world" else None)
    with pytest.raises(cs.DerivationError, match=f"{where} fleet manifest"):
        cs.derive(src, world_dir=world)
    tree = _tree(tmp_path)
    r = _run(tree, src, world)
    assert r.returncode == 4, r.stdout + r.stderr
    assert "COULD-NOT-RUN" in r.stderr and f"{where} fleet manifest" in r.stderr
    assert _run(tree, src, world, gate=True).returncode == 13, "--gate maps could-not-run to 13, never a pass"


# ---------------------------------------------------------------- how the world dir is chosen
def test_an_explicit_world_never_consults_the_resolver(cs, tmp_path, monkeypatch):
    import _world_config

    def boom():
        raise AssertionError("the resolver was consulted although a world was passed")

    monkeypatch.setattr(_world_config, "_resolve_world_dir", boom)
    d = cs.derive(_source(tmp_path), world_dir=_world(tmp_path, nodes=WORLD_NODES))
    assert d.fleet_nodes_world == 2


def test_without_an_explicit_world_the_environment_pins_it(cs, tmp_path, monkeypatch):
    monkeypatch.setenv("MIND_WORLD", str(_world(tmp_path, nodes=WORLD_NODES)))
    d = cs.derive(_source(tmp_path))
    assert (d.fleet_nodes_world, d.fleet_world_state) == (2, "read")


def test_the_world_relative_path_is_the_one_the_parity_module_reads():
    """Two literals name the file (one per module); this is what keeps them one. Read from the parity module's
    source, so it holds on a box whose world did not resolve when that module was imported."""
    cs = _load()
    tree = ast.parse(PARITY_PY.read_text(encoding="utf-8"))
    assigned = [n for n in ast.walk(tree) if isinstance(n, ast.Assign)
                and any(isinstance(t, ast.Name) and t.id == "MANIFEST" for t in n.targets)]
    assert len(assigned) == 1, "expected exactly one MANIFEST assignment in the parity module"
    consts = [c for c in ast.walk(assigned[0].value) if isinstance(c, ast.Constant) and isinstance(c.value, str)]
    parts = [c.value for c in sorted(consts, key=lambda c: (c.lineno, c.col_offset))]   # ast.walk is not source order
    assert "/".join(parts) == cs.WORLD_FLEET_MANIFEST_REL, parts


# ---------------------------------------------------------------- 4. the canary
def test_self_test_passes_with_the_fleet_manifest_canary(cs):
    assert cs.self_test() == []


def test_self_test_ignores_the_ambient_world(cs, tmp_path, monkeypatch):
    """The canary passes its own world; whatever world the environment names cannot change its verdict."""
    monkeypatch.setenv("MIND_WORLD", str(_world(tmp_path, "other", nodes=[{"host": _j("zz-other", ".internal.invalid")}])))
    assert cs.self_test() == []


@pytest.mark.parametrize("const,label", [("WORLD_FLEET_MANIFEST_REL", "world"), ("FLEET_MANIFEST_REL", "source tree")])
def test_self_test_goes_red_when_a_location_read_is_disabled(cs, monkeypatch, const, label):
    """A canary that cannot fail proves nothing: point the read at a path nothing holds."""
    monkeypatch.setattr(cs, const, "no-such-dir/no-such-manifest.yaml")
    failures = cs.self_test()
    assert any(f"the {label} read gave 0 node(s), expected 1" in x for x in failures), failures
    assert any(x.startswith("fleet manifest: a three-file canary tree") for x in failures), failures


def test_self_test_goes_red_when_a_zero_is_no_longer_declared(cs, monkeypatch):
    monkeypatch.setattr(cs, "_fleet_clause", lambda d: "fleet manifest: nothing to see")
    assert any("not declared as a zero" in x for x in cs.self_test())


def test_main_refuses_to_scan_when_the_world_read_is_dead(cs, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cs, "WORLD_FLEET_MANIFEST_REL", "no-such-dir/no-such-manifest.yaml")
    assert cs.main([str(_tree(tmp_path)), "--source", str(_source(tmp_path))]) == 4
    assert "the world read gave 0 node(s), expected 1" in capsys.readouterr().err
    assert cs.main(["--self-test"]) == 4
