"""strategic_scan_world: the world-scoped strategic-scan phases, computed once per
fleet window (g-115-10714).

Four groups: the detectors (each with the control the skill text asks for, and the
failure that control exists to catch), the freshness rule, the ensure/publish
lifecycle against a real tmp file through _fileops.locked_modify_json, and the
consumer pins (the wrapper and the skill must actually call the script -- a
producer with no caller is the failure rb-7741 records).
"""
from __future__ import annotations

import datetime as dt
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
REPO = CORE_SCRIPTS.parent.parent
sys.path.insert(0, str(CORE_SCRIPTS))
sys.path.insert(0, str(SCRIPT_DIR))

import strategic_scan_world as ssw  # noqa: E402
from _bash_helpers import BASH  # noqa: E402  (guard-580: never a bare "bash" argv[0])

NOW = dt.datetime(2026, 10, 27, 4, 0, 0)
CFG = {"hours_cadence": 4.0, "knowledge_staleness_days": 30.0, "concentration_threshold": 0.70,
       "subtree_staleness_days": 90.0}


# ------------------------------------------------------------------- fixtures

def _write_node(world_dir: Path, rel: str, front: str, newline: str = "\n") -> None:
    p = Path(world_dir) / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    text = "---\n" + front + "\n---\n\nbody\n"
    p.write_bytes(text.replace("\n", newline).encode("utf-8"))


def _node(key, depth, cap, children=(), updated="2026-01-01"):
    return {"capability_level": cap, "children": list(children), "depth": depth,
            "file": f"world/knowledge/tree/{key}.md", "last_updated": updated}


def good_tree(world_dir: Path) -> dict:
    """root(EXPLOIT,recent) -> a(EXPLORE,old) -> a1..a4 (EXPLORE,old leaves); root -> b -> b1.
    5 stale EXPLORE, 5 thin leaves, 5 unexplored L2 subtrees, every node reachable."""
    nodes = {
        "root": _node("root", 0, "EXPLOIT", ["a", "b"], "2026-10-20"),
        "a": _node("a", 1, "EXPLORE", ["a1", "a2", "a3", "a4"]),
        "a1": _node("a1", 2, "EXPLORE"), "a2": _node("a2", 2, "EXPLORE"),
        "a3": _node("a3", 2, "EXPLORE"), "a4": _node("a4", 2, "EXPLORE"),
        "b": _node("b", 1, "EXPLOIT", ["b1"], "2026-10-25"),
        "b1": _node("b1", 2, "EXPLORE", (), "2026-10-26"),
    }
    fronts = {
        "a": "last_update_trigger:\n  type: distill\n  source: x",
        "a1": "last_update_trigger:\n  source: y\n  type: backfill",           # type NOT first
        "a2": "last_update_trigger: \"g-335-594 (measured something)\"",         # flat free text
        "a3": "last_update_trigger:\n  type: re-verify\ncontent_verified: 2026-10-01",
        "a4": "title: no trigger field here",
    }
    for k, n in nodes.items():
        _write_node(world_dir, f"knowledge/tree/{k}.md", fronts.get(k, "last_update_trigger:\n  type: measurement"))
    return {"nodes": nodes, "total": len(nodes)}


def _g(i, status="pending", cat="framework-x"):
    return {"id": f"g-{i}", "status": status, "category": cat}


def good_compact() -> list:
    return [
        {"id": "asp-1", "status": "active", "priority": "HIGH",
         "goals": [_g(i) for i in range(8)] + [_g(99, "completed")]},
        {"id": "asp-2", "status": "active", "priority": "MEDIUM",
         "goals": [_g(101, "pending", "product-y"), _g(102, "in-progress", "ops-z")]},
        {"id": "asp-3", "status": "paused", "priority": "HIGH", "goals": [_g(201, "pending", "ignored")]},
    ]


S4B_OUT = {"scanned": 10, "mature": 8, "candidates": 3, "top": {"id": "rb-1", "v2": 0.0, "retrieval_count": 9}}


def snap_for(tmp_path, tree=None, compact=None, **kw):
    world = tmp_path / "world"
    tree = tree if tree is not None else good_tree(world)
    return ssw.build_snapshot(tree, compact if compact is not None else good_compact(), now=NOW, cfg=CFG,
                              world_dir=world, agent="zeta", machine_id="cc-02",
                              run_s4b=kw.get("run_s4b", lambda cat: S4B_OUT))


# ---------------------------------------------------------------------- S2a

def test_s2a_counts_members_and_buckets(tmp_path):
    snap = snap_for(tmp_path)
    a = snap["s2a"]
    assert (a["stale"], a["explore_total"], a["opened"]) == (5, 6, 5)
    # `a` (type first), `a1` (type NOT first: a regex-only parser reads it as None)
    assert a["structural_members"] == ["a", "a1"]
    assert a["structural"] == 2 and a["reverify"] == 1 and a["suspect"] == 4
    assert a["content_verified_present"] == 1
    assert a["trigger_buckets"] == {"None": 1, "backfill": 1, "distill": 1, "g-335-594": 1, "re-verify": 1}
    assert [r[0] for r in a["stale_nodes"]][:1] == ["a"]  # oldest first, ties by key
    assert snap["controls"]["s2a_opened_eq_stale"] and snap["controls"]["s2a_trigger_not_type_literal"]


def test_s2a_signal_fires_above_three_and_names_understated(tmp_path):
    sig = [s for s in snap_for(tmp_path)["signals"] if s["type"] == "stale_knowledge"]
    assert len(sig) == 1 and sig[0]["severity"] == "MEDIUM"
    assert sig[0]["understated_nodes"] == ["a", "a1"] and len(sig[0]["nodes"]) == 5


def test_s2a_unopened_file_fails_the_control_and_blocks_publication(tmp_path):
    """guard-1102: an unresolved path reads as a confident 0/N structural."""
    world = tmp_path / "world"
    tree = good_tree(world)
    (world / "knowledge/tree/a2.md").unlink()
    snap = snap_for(tmp_path, tree=tree)
    assert snap["s2a"]["opened"] == 4 and snap["s2a"]["stale"] == 5
    assert snap["controls"]["s2a_opened_eq_stale"] is False and snap["controls_pass"] is False


def test_parse_front_matter_regex_never_returns_the_literal_type():
    """YAML fails on the unclosed bracket, so the REGEX fallback runs. Nested form,
    LF and CRLF, must return the value and never the token 'type'."""
    for nl in ("\n", "\r\n"):
        txt = f"---{nl}last_update_trigger:{nl}  type: distill{nl}broken: [unclosed{nl}---{nl}body"
        assert ssw.parse_front_matter(txt)[0] == "distill", repr(nl)


def test_parse_front_matter_flat_nested_and_absent():
    assert ssw.parse_front_matter("---\nlast_update_trigger: \"g-1-2 (note)\"\n---\n")[0] == "g-1-2"
    assert ssw.parse_front_matter("---\nlast_update_trigger:\n  type: Node_Split\n---\n")[0] == "node_split"
    assert ssw.parse_front_matter("---\ntitle: x\n---\n") == (None, None)
    assert ssw.parse_front_matter("no front matter at all")[0] is None


def test_s2a_crlf_node_is_opened_and_parsed(tmp_path):
    world = tmp_path / "world"
    tree = good_tree(world)
    _write_node(world, "knowledge/tree/a2.md", "last_update_trigger:\n  type: merge", newline="\r\n")
    assert snap_for(tmp_path, tree=tree)["s2a"]["structural_members"] == ["a", "a1", "a2"]


def test_s2a_explore_zero_fails_the_control(tmp_path):
    """: the iteration-shape regression reads as 'no frontier signals'."""
    tree = good_tree(tmp_path / "world")
    for n in tree["nodes"].values():
        n["capability_level"] = "EXPLOIT"
    assert snap_for(tmp_path, tree=tree)["controls"]["explore_nonzero"] is False


# ---------------------------------------------------------------------- S2b

def test_s2b_thin_leaves_and_children_key_control(tmp_path):
    snap = snap_for(tmp_path)
    b = snap["s2b"]
    assert (b["thin"], b["explore"], b["thin_pct"]) == (5, 6, 83.3)
    sig = [s for s in snap["signals"] if s["type"] == "thin_knowledge"][0]
    assert sig["severity"] == "LOW" and sig["nodes"][0] == "a1"  # oldest first, then key
    tree = good_tree(tmp_path / "w2")
    for k in ("a1", "a2", "a3"):
        del tree["nodes"][k]["children"]
    assert ssw.analyze_s2b(tree["nodes"])[1]["s2b_children_key_present"] is False


def test_s2b_depth_below_two_is_not_thin():
    nodes = {k: {"capability_level": "EXPLORE", "children": [], "depth": 1, "last_updated": "2026-01-01"}
             for k in "wxyz"}
    assert ssw.analyze_s2b(nodes)[0]["thin"] == 0


# ---------------------------------------------------------------------- S4a

def test_s4a_unexplored_subtrees_and_reach_control(tmp_path):
    snap = snap_for(tmp_path)
    s = snap["s4a"]
    assert (s["unexplored"], s["l2_roots"], s["reached"], s["node_total"]) == (5, 8, 8, 8)
    assert s["unexplored_keys"][0] == "a"  # the subtree whose NEWEST member is oldest
    assert snap["controls"]["s4a_nodes_reached_eq_total"] is True
    assert [x for x in snap["signals"] if x["type"] == "unexplored_territory"]


def test_s4a_recent_descendant_keeps_a_subtree_explored(tmp_path):
    tree = good_tree(tmp_path / "world")
    tree["nodes"]["a2"]["last_updated"] = "2026-10-26"
    assert "a" not in ssw.analyze_s4a(tree["nodes"], now=NOW, cfg=CFG)[0]["unexplored_keys"]


def test_s4a_orphan_fails_the_reach_control(tmp_path):
    tree = good_tree(tmp_path / "world")
    tree["nodes"]["orphan"] = _node("orphan", 3, "EXPLORE")
    tree["total"] = len(tree["nodes"])
    assert snap_for(tmp_path, tree=tree)["controls"]["s4a_nodes_reached_eq_total"] is False


def test_s4a_deep_chain_does_not_overflow_the_stack():
    nodes = {"n0": {"depth": 0, "capability_level": "EXPLOIT", "children": ["n1"], "last_updated": "2026-10-26"}}
    for i in range(1, 3000):
        nodes[f"n{i}"] = {"depth": 3, "capability_level": "EXPLOIT", "last_updated": "2026-10-26",
                          "children": [f"n{i + 1}"] if i < 2999 else []}
    assert ssw.analyze_s4a(nodes, now=NOW, cfg=CFG)[0]["reached"] == 3000


# ----------------------------------------------------------------------- S3

def test_s3_axes_world_population_and_s3c(tmp_path):
    snap = snap_for(tmp_path)
    s = snap["s3"]
    assert (s["n"], s["active_aspirations"], s["labels"], s["population"]) == (10, 2, 3, "world")
    assert s["axis1"]["category"] == "framework-x" and s["axis1"]["pct"] == 80.0 and s["axis1"]["fires"]
    assert s["axis1b"]["prefix"] == "framework" and s["axis1b"]["labels"] == 1
    assert s["axis2"] == {"aspiration": "asp-1", "count": 8, "pct": 80.0, "fires": True}
    assert s["s3c"] == {"high": 1, "high_pct": 0.5, "completed_unarchived": 0, "triggered": False}
    types = [x["type"] for x in snap["signals"]]
    assert {"concentration", "concentration_lane", "concentration_aspiration"} <= set(types)
    assert [x for x in snap["signals"] if x["type"] == "concentration_aspiration"][0]["severity"] == "MEDIUM"


def test_s3_paused_aspiration_goals_are_not_counted():
    res = ssw.analyze_s3(good_compact(), cfg=CFG)[0]
    assert "ignored" not in dict(res["_categories"])


def test_s3_truncated_corpus_fails_the_control():
    """A summary with goals_omitted biases every axis toward 'healthy'."""
    compact = good_compact()
    compact[0]["goals_omitted"] = 40
    assert ssw.analyze_s3(compact, cfg=CFG)[1]["s3_corpus_full"] is False


def test_s3_empty_or_unkeyed_population_fails_controls():
    assert ssw.analyze_s3([], cfg=CFG)[1]["s3_active_nonzero"] is False
    assert ssw.analyze_s3([{"id": "asp-1", "status": "active", "goals": []}], cfg=CFG)[1]["s3_pending_nonzero"] is False
    nokey = [{"status": "active", "goals": [_g(1)]}]  # goals NESTED: a flat read buckets under None
    assert ssw.analyze_s3(nokey, cfg=CFG)[1]["s3_asp_ids_present"] is False


def test_s3_ties_resolve_to_the_smallest_key_so_every_box_agrees():
    compact = [{"id": "asp-9", "status": "active", "goals": [_g(1, "pending", "beta-x"), _g(2, "pending", "alpha-x")]},
               {"id": "asp-1", "status": "active", "goals": [_g(3, "pending", "beta-x"), _g(4, "pending", "alpha-x")]}]
    res = ssw.analyze_s3(compact, cfg=CFG)[0]
    assert res["axis1"]["category"] == "alpha-x" and res["axis2"]["aspiration"] == "asp-1"


def test_s3c_triggers_on_high_share_or_unarchived_completions():
    high = [{"id": f"asp-{i}", "status": "active", "priority": "HIGH", "goals": [_g(i)]} for i in range(4)]
    assert ssw.analyze_s3(high, cfg=CFG)[0]["s3c"]["triggered"] is True
    done = [{"id": f"asp-{i}", "status": "active", "priority": "LOW", "goals": [_g(i, "completed")]} for i in range(2)]
    res = ssw.analyze_s3(done + [{"id": "asp-x", "status": "active", "priority": "LOW", "goals": [_g(7)]}], cfg=CFG)[0]
    assert res["s3c"]["completed_unarchived"] == 2 and res["s3c"]["triggered"] is True


# ----------------------------------------------------------------------- S4b

def test_s4b_uses_the_largest_category_other_than_the_max():
    seen = []
    res, sig = ssw.analyze_s4b({"max": 9, "second": 3, "third": 1}, "max", lambda c: seen.append(c) or S4B_OUT)
    assert seen == ["second"] and res["top"]["id"] == "rb-1" and sig[0]["type"] == "cross_pollination"


def test_s4b_failure_is_recorded_not_fatal_and_not_a_control(tmp_path):
    def boom(_):
        raise RuntimeError("scan script missing")
    snap = snap_for(tmp_path, run_s4b=boom)
    assert snap["s4b"]["error"].startswith("scan script missing") and snap["controls_pass"] is True
    assert not [s for s in snap["signals"] if s["type"] == "cross_pollination"]


def test_s4b_no_other_category_is_skipped():
    assert "skipped" in ssw.analyze_s4b({"only": 5}, "only", lambda c: S4B_OUT)[0]


# ----------------------------------------------------------------- snapshot shape

def test_snapshot_carries_no_host_or_address_material(tmp_path):
    blob = json.dumps(snap_for(tmp_path))
    assert "cc-02" in blob
    for needle in ("http://", "https://", "localhost", "127.0.0.1"):
        assert needle not in blob


def test_snapshot_shape_and_id(tmp_path):
    snap = snap_for(tmp_path)
    assert snap["schema"] == 1 and snap["snapshot_id"] == "ssw-20261027T040000-zeta"
    assert snap["computed_at"] == "2026-10-27T04:00:00" and snap["expires_at"] == "2026-10-27T08:00:00"
    assert snap["controls_pass"] is True and all(snap["controls"].values())
    assert snap["config"] == ssw.meaning(CFG) and "hours_cadence" not in snap["config"]
    assert snap["inputs"] == {"tree_nodes": 8, "aspirations": 3, "goals": 12, "population": "world"}
    heading, bullet = snap["ledger_block"].split("\n")      # : a dated heading, then the one bullet
    assert heading == "### 2026-10-27T04:0x (zeta, world-scoped phases computed)"
    assert bullet.startswith("- World-scoped phases") and snap["snapshot_id"] in bullet


def test_ledger_heading_buckets_the_minute_to_ten_and_names_the_agent():
    """: the ten-minute bucket is the readings-ledger merge's own ordering key."""
    assert ssw.ledger_heading("2026-10-27T04:09:59", "zeta", "x") == "### 2026-10-27T04:0x (zeta, x)"
    assert ssw.ledger_heading("2026-10-27T23:50:00", "", "x") == "### 2026-10-27T23:5x (unknown, x)"


def test_build_snapshot_rejects_wrong_shapes(tmp_path):
    with pytest.raises(ValueError):
        ssw.build_snapshot([], good_compact(), now=NOW, cfg=CFG, world_dir=tmp_path, agent="z", machine_id=None)
    with pytest.raises(ValueError):
        ssw.build_snapshot({"nodes": {}}, {"not": "a list"}, now=NOW, cfg=CFG, world_dir=tmp_path, agent="z",
                           machine_id=None)


# ------------------------------------------------------------------ freshness rule

def _doc(minutes_ago, **over):
    d = {"schema": 1, "computed_at": ssw.iso(NOW - dt.timedelta(minutes=minutes_ago)), "controls_pass": True,
         "config": ssw.meaning(CFG)}
    d.update(over)
    return d


def test_snapshot_state_window_boundaries():
    assert ssw.snapshot_state(_doc(0), NOW, CFG)[0] == "VALID"
    assert ssw.snapshot_state(_doc(239), NOW, CFG)[0] == "VALID"
    assert ssw.snapshot_state(_doc(240), NOW, CFG)[0] == "EXPIRED"
    assert ssw.snapshot_state(_doc(10_000), NOW, CFG)[0] == "EXPIRED"


def test_snapshot_state_clock_skew_tolerance():
    assert ssw.snapshot_state(_doc(-3), NOW, CFG)[0] == "VALID"      # 3 min ahead: a peer's clock
    assert ssw.snapshot_state(_doc(-30), NOW, CFG)[0] == "INVALID"   # 30 min ahead: cannot be told from corrupt


def test_snapshot_state_invalid_reasons():
    assert ssw.snapshot_state(_doc(1, controls_pass=False), NOW, CFG)[0] == "INVALID"
    assert ssw.snapshot_state(_doc(1, schema=2), NOW, CFG)[0] == "INVALID"
    assert ssw.snapshot_state(_doc(1, computed_at="garbage"), NOW, CFG)[0] == "INVALID"
    assert ssw.snapshot_state(_doc(1, config={"knowledge_staleness_days": 45.0}), NOW, CFG)[0] == "INVALID"
    assert ssw.snapshot_state([], NOW, CFG)[0] == "INVALID"


def test_window_edit_changes_expiry_only_not_validity():
    """hours_cadence is not part of the snapshot's meaning: widening the window keeps a good result."""
    wider = dict(CFG, hours_cadence=6.0)
    assert ssw.snapshot_state(_doc(300), NOW, CFG)[0] == "EXPIRED"
    assert ssw.snapshot_state(_doc(300), NOW, wider)[0] == "VALID"


def test_no_goal_or_origin_signal_enters_the_decision():
    """The lease-without-release hazard: validity is a function of age and thresholds ONLY."""
    base = _doc(10)
    with_goal = dict(base, goal_id="g-1-1", origin_signal="idea:x", claimed_by="alpha")
    assert ssw.snapshot_state(base, NOW, CFG) == ssw.snapshot_state(with_goal, NOW, CFG)
    src = (CORE_SCRIPTS / "strategic_scan_world.py").read_text(encoding="utf-8")
    state_fn = src.split("def snapshot_state")[1].split("\n# ---")[0]
    for token in ("goal_id", "origin_signal", "claimed_by", "aspirations_read"):
        assert token not in state_fn, token


# ---------------------------------------------------------------- ensure lifecycle

class Spy:
    def __init__(self):
        self.tree = self.compact = self.s4b = 0


def make_deps(tmp_path, clock, spy=None, **over):
    world = tmp_path / "world"
    spy = spy or Spy()
    tree = good_tree(world)

    def fetch_tree():
        spy.tree += 1
        return tree

    def fetch_compact():
        spy.compact += 1
        return good_compact()

    def run_s4b(cat):
        spy.s4b += 1
        return S4B_OUT

    kw = dict(path=world / "readings" / "strategic-scan-world-snapshot.json", world_dir=world, agent="zeta",
              machine_id="cc-02", now=lambda: clock[0], fetch_tree=fetch_tree, fetch_compact=fetch_compact,
              run_s4b=run_s4b, publish=ssw.publish_snapshot)
    kw.update(over)
    return ssw.Deps(**kw), spy


def test_ensure_computes_once_then_reuses_within_the_window(tmp_path):
    clock = [NOW]
    deps, spy = make_deps(tmp_path, clock)
    first = ssw.ensure(deps, CFG)
    assert (first.outcome, first.published, first.ledger_owner, first.exit_code) == ("COMPUTED", True, True, 0)
    assert deps.path.exists() and json.loads(deps.path.read_text())["snapshot_id"] == first.doc["snapshot_id"]
    clock[0] = NOW + dt.timedelta(hours=3, minutes=59)
    second = ssw.ensure(deps, CFG)
    assert (second.outcome, second.ledger_owner, second.published) == ("REUSED", False, True)
    assert second.doc["snapshot_id"] == first.doc["snapshot_id"]
    assert (spy.tree, spy.compact, spy.s4b) == (1, 1, 1), "a REUSED call must not touch the inputs"
    assert 3.9 < second.age < 4.0


def test_ensure_recomputes_after_the_window_closes(tmp_path):
    clock = [NOW]
    deps, spy = make_deps(tmp_path, clock)
    ssw.ensure(deps, CFG)
    clock[0] = NOW + dt.timedelta(hours=4)
    again = ssw.ensure(deps, CFG)
    assert again.outcome == "COMPUTED" and again.ledger_owner is True and spy.tree == 2
    assert json.loads(deps.path.read_text())["computed_at"] == ssw.iso(clock[0])


def test_ensure_force_recomputes_a_valid_snapshot(tmp_path):
    clock = [NOW]
    deps, spy = make_deps(tmp_path, clock)
    ssw.ensure(deps, CFG)
    clock[0] = NOW + dt.timedelta(minutes=5)
    forced = ssw.ensure(deps, CFG, force=True)
    assert forced.outcome == "COMPUTED" and spy.tree == 2


def test_ensure_keeps_a_peer_snapshot_published_during_the_compute(tmp_path):
    """Two agents race. The peer's result is not older than ours, so it is KEPT and we
    are not the ledger owner: exactly one world-scoped row for the window."""
    clock = [NOW]
    peer = dict(_doc(0), snapshot_id="ssw-peer", computed_by="alpha", computed_at=ssw.iso(NOW + dt.timedelta(seconds=1)))

    def racing_fetch_tree_factory(deps_holder):
        def fetch():
            deps_holder[0].path.parent.mkdir(parents=True, exist_ok=True)
            deps_holder[0].path.write_text(json.dumps(peer), encoding="utf-8")
            return good_tree(deps_holder[0].world_dir)
        return fetch

    holder = [None]
    deps, _ = make_deps(tmp_path, clock, fetch_tree=lambda: racing_fetch_tree_factory(holder)())
    holder[0] = deps
    res = ssw.ensure(deps, CFG)
    assert (res.outcome, res.ledger_owner, res.exit_code) == ("REUSED-PEER", False, 0)
    assert res.doc["snapshot_id"] == "ssw-peer"
    assert json.loads(deps.path.read_text())["snapshot_id"] == "ssw-peer"


def test_ensure_replaces_an_older_valid_snapshot_when_forced(tmp_path):
    clock = [NOW]
    deps, _ = make_deps(tmp_path, clock)
    deps.path.parent.mkdir(parents=True, exist_ok=True)
    deps.path.write_text(json.dumps(dict(_doc(30), snapshot_id="ssw-old")), encoding="utf-8")
    res = ssw.ensure(deps, CFG, force=True)
    assert res.outcome == "COMPUTED" and json.loads(deps.path.read_text())["snapshot_id"] != "ssw-old"


def test_ensure_control_failure_publishes_nothing_and_exits_2(tmp_path):
    clock = [NOW]
    deps, _ = make_deps(tmp_path, clock)
    (deps.world_dir / "knowledge/tree/a2.md").unlink()
    res = ssw.ensure(deps, CFG)
    assert res.outcome == "NOT-PUBLISHED" and res.exit_code == 2
    assert res.failed_controls == ("s2a_opened_eq_stale",)
    assert not deps.path.exists()


def test_ensure_input_crash_is_an_error_not_a_zero(tmp_path):
    clock = [NOW]

    def boom():
        raise RuntimeError("tree-read.sh rc=1")
    deps, _ = make_deps(tmp_path, clock, fetch_tree=boom)
    res = ssw.ensure(deps, CFG)
    assert res.outcome == "ERROR" and res.exit_code == 2 and "tree-read.sh rc=1" in res.reason
    assert not deps.path.exists()


def test_ensure_publish_failure_still_returns_the_compute(tmp_path, capsys):
    def nope(*a, **k):
        raise OSError("store unreachable")
    clock = [NOW]
    deps, _ = make_deps(tmp_path, clock, publish=nope)
    res = ssw.ensure(deps, CFG)
    assert (res.outcome, res.published, res.ledger_owner, res.exit_code) == ("COMPUTED-UNPUBLISHED", False, True, 0)
    assert "publish failed" in capsys.readouterr().err


def test_ensure_unreadable_store_computes_loudly(tmp_path, capsys):
    def unreadable(_):
        raise OSError("store down")
    clock = [NOW]
    deps, spy = make_deps(tmp_path, clock, read_raw=unreadable)
    res = ssw.ensure(deps, CFG)
    assert res.outcome == "COMPUTED" and spy.tree == 1
    assert "snapshot unreadable" in capsys.readouterr().err


def test_ensure_torn_json_is_treated_as_absent_and_overwritten(tmp_path):
    clock = [NOW]
    deps, spy = make_deps(tmp_path, clock)
    deps.path.parent.mkdir(parents=True, exist_ok=True)
    deps.path.write_text('{"schema": 1, "computed_at": "2026-10-27T03:', encoding="utf-8")
    res = ssw.ensure(deps, CFG)
    assert res.outcome == "COMPUTED"
    assert json.loads(deps.path.read_text())["snapshot_id"] == res.doc["snapshot_id"]


def test_ensure_no_publish_writes_nothing(tmp_path):
    clock = [NOW]
    deps, _ = make_deps(tmp_path, clock)
    res = ssw.ensure(deps, CFG, publish=False)
    assert res.outcome == "COMPUTED-UNPUBLISHED" and res.ledger_owner is False and not deps.path.exists()


def test_ensure_recomputes_when_the_thresholds_changed(tmp_path):
    clock = [NOW]
    deps, spy = make_deps(tmp_path, clock)
    ssw.ensure(deps, CFG)
    changed = dict(CFG, knowledge_staleness_days=45.0, subtree_staleness_days=135.0)
    assert ssw.ensure(deps, changed).outcome == "COMPUTED" and spy.tree == 2


# ------------------------------------------------------------------------ rendering

def test_render_reused_names_the_snapshot_and_withholds_the_block(tmp_path):
    clock = [NOW]
    deps, _ = make_deps(tmp_path, clock)
    ssw.ensure(deps, CFG)
    res = ssw.ensure(deps, CFG)
    text = ssw.render_report(res.outcome, res.doc, age=res.age, ledger_owner=res.ledger_owner, published=True,
                             agent="echo", now=NOW + dt.timedelta(hours=1, minutes=12))
    assert "REUSED snapshot ssw-20261027T040000-zeta" in text and "LEDGER OWNER: no" in text
    assert "LEDGER LINE:" in text and "LEDGER BLOCK" not in text
    lines = text.split("\n")        # : the reusing agent's own heading, above the bullet
    at = lines.index("LEDGER LINE:")
    assert lines[at + 1] == "### 2026-10-27T05:1x (echo, world-scoped phases reused)"
    assert lines[at + 2].startswith("- World-scoped phases: reused snapshot ssw-20261027T040000-zeta")
    for phase in ("S2a ", "S2b ", "S3 ", "S3c ", "S4a ", "S4b "):
        assert phase in text, phase


def test_render_computed_carries_the_block_and_owner_flag(tmp_path):
    clock = [NOW]
    deps, _ = make_deps(tmp_path, clock)
    res = ssw.ensure(deps, CFG)
    text = ssw.render_report(res.outcome, res.doc, age=res.age, ledger_owner=res.ledger_owner, published=True)
    assert "LEDGER OWNER: yes" in text and "LEDGER BLOCK:" in text and "controls 10/10 PASS" in text
    assert "FIRES" in text  # axis 2 at 80%
    lines = text.split("\n")        # : the block opens at a dated heading, then the bullet
    at = lines.index("LEDGER BLOCK:")
    assert lines[at + 1] == "### 2026-10-27T04:0x (zeta, world-scoped phases computed)"
    assert lines[at + 2].startswith("- World-scoped phases (S2a/S2b/S3/S4a/S4b)")


# ---------------------------------------------------------------------------- CLI

def test_cli_status_and_ensure_exit_codes(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(ssw, "load_config", lambda: CFG)
    clock = [NOW]
    deps, _ = make_deps(tmp_path, clock)
    assert ssw.main(["status"], deps=deps) == 1                      # nothing published yet
    assert ssw.main(["ensure", "--json"], deps=deps) == 0
    out = capsys.readouterr().out
    doc = json.loads(out[out.index("{"):])
    assert doc["_outcome"] == "COMPUTED" and doc["_ledger_owner"] is True
    assert ssw.main(["status", "--json"], deps=deps) == 0            # VALID now
    assert ssw.main(["ensure"], deps=deps) == 0                      # REUSED: the line carries this agent and clock
    assert "\n### 2026-10-27T04:0x (zeta, world-scoped phases reused)\n- World-scoped phases: reused snapshot" in capsys.readouterr().out


def test_cli_config_unreadable_publishes_nothing(tmp_path, monkeypatch, capsys):
    def bad():
        raise RuntimeError("override file typo")
    monkeypatch.setattr(ssw, "load_config", bad)
    clock = [NOW]
    deps, _ = make_deps(tmp_path, clock)
    assert ssw.main(["ensure"], deps=deps) == 2 and not deps.path.exists()
    assert "cannot read strategic_scan config" in capsys.readouterr().err


def test_load_config_reads_the_real_section():
    cfg = ssw.load_config()
    assert cfg["hours_cadence"] > 0 and 0 < cfg["concentration_threshold"] <= 1
    assert cfg["subtree_staleness_days"] >= cfg["knowledge_staleness_days"]


# ------------------------------------------------------------------ consumer pins

def test_wrapper_execs_the_module_and_is_syntactically_valid():
    sh = CORE_SCRIPTS / "strategic-scan-world.sh"
    assert os.access(sh, os.X_OK)
    body = sh.read_text(encoding="utf-8")
    assert 'strategic_scan_world.py" "$@"' in body
    assert subprocess.run([BASH, "-n", sh.as_posix()], capture_output=True, timeout=30).returncode == 0


def test_skill_calls_the_script_and_keeps_the_per_agent_phases_per_agent():
    """rb-7741: a producer with no caller is not done. The skill step must call the
    script, name the exit-2 fallback, and say the per-agent phases and the cadence
    stamp are NOT satisfied by a snapshot (guard-2585)."""
    skill = (REPO / ".claude/skills/aspirations-strategic-scan/SKILL.md").read_text(encoding="utf-8")
    assert "strategic-scan-world.sh ensure" in skill
    head = skill.split("## Phase S1")[0]
    for must in ("S1", "S3b", "S4.6", "last_strategic_scan", "LEDGER", "REUSED", "COMPUTED", "rc"):
        assert must in head, must
    # : the refusal a bare-bullet block walks into is named where the block is appended
    assert "is refused by the readings-ledger merge handler when a peer appends concurrently" in " ".join(head.split())
