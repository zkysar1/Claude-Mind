""": a bare-basename search must not walk agents/<name>/sessions, core/logs or
mind_api/state, and must still search a same-named directory anywhere else.

Measured 2026-11-25: those three trees were 56,393 of the 57,293 directories one search
visited, and a filing naming four files from another repository walked them four times
(179 s of a 183 s duplication gate)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import _target_state as ts

PRUNED = [
    ("agents", "a1", "sessions", "sid-1", "scratch"),
    ("core", "logs", "run-1"),
    ("mind_api", "state", "owncloud-merge-base"),
]
# Same leaf names, other places: each must still be searched.
KEPT = [
    ("pkg", "agents", "a1", "sessions"),   # agents/ not at the search root
    ("sessions",),                          # sessions/ not under agents/<name>/
    ("agents", "a1", "notes", "sessions"),  # sessions/ deeper under an agent
    ("pkg", "core", "logs"),                # core/logs not at the root
    ("lib", "logs"),                        # logs/ not under core/
    ("pkg", "mind_api", "state"),           # mind_api/state not at the root
    ("core", "scripts"),                    # a sibling of core/logs
]


def _name(parts):
    return "only-in-" + "-".join(parts) + ".sh"


def _tree(tmp_path):
    for parts in PRUNED + KEPT:
        d = tmp_path.joinpath(*parts)
        d.mkdir(parents=True, exist_ok=True)
        (d / _name(parts)).write_text("x")
    return tmp_path


def test_runtime_trees_are_not_searched(tmp_path):
    root = _tree(tmp_path)
    for parts in PRUNED:
        assert ts._resolve_target_paths(root, _name(parts)) == [], parts


def test_same_named_dirs_elsewhere_are_still_searched(tmp_path):
    root = _tree(tmp_path)
    for parts in KEPT:
        found = ts._resolve_target_paths(root, _name(parts))
        assert [p.parent for p in found] == [root.joinpath(*parts)], parts


def test_agent_temp_rule_still_holds(tmp_path):
    (tmp_path / "agents" / "a1" / "temp").mkdir(parents=True)
    (tmp_path / "agents" / "a1" / "temp" / "t.sh").write_text("x")
    assert ts._resolve_target_paths(tmp_path, "t.sh") == []


def test_prune_reads_parts_relative_to_the_root_only(tmp_path):
    root = tmp_path / "repo"
    kids = ["logs", "state", "sessions", "temp", "src"]
    assert ts._prune_search_dirs(root, str(root / "core"), kids) == ["state", "sessions", "temp", "src"]
    assert ts._prune_search_dirs(root, str(root / "agents" / "a1"), kids) == ["logs", "state", "src"]
    # A sibling whose name extends the root's is outside it, as is any other path.
    assert ts._prune_search_dirs(root, str(tmp_path / "repo2" / "core"), kids) == kids
    assert ts._prune_search_dirs(root, str(tmp_path / "elsewhere" / "core"), kids) == kids
    assert ts._prune_search_dirs(root, root, [".git", "node_modules", "core"]) == ["core"]


def test_class_inference_walk_skips_runtime_trees(tmp_path):
    body = "class Uses { AlphaWidget a; BetaGadget b; }\n"
    for parts in PRUNED:
        d = tmp_path.joinpath(*parts)
        d.mkdir(parents=True, exist_ok=True)
        (d / "Pruned.java").write_text(body)
    assert ts._infer_targets_from_identifiers([tmp_path], ["AlphaWidget", "BetaGadget"]) == []
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "Kept.java").write_text(body)
    hits = ts._infer_targets_from_identifiers([tmp_path], ["AlphaWidget", "BetaGadget"])
    assert [Path(p).name for p, _n in hits] == ["Kept.java"]
