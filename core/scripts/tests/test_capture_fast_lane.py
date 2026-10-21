"""Tests for the load-bearing capture priority-merge lane ().

Every test builds a hermetic tmp project root. The lane writes the AGENT-WIDE
working memory, so it must never be exercised against the live tree.

A tmp project root stopped being SUFFICIENT for that in g-306-420: the capture
carrier moved from `agents/<agent>/session/pending-body-merges/` (derived from
the project root, hermetic for free) to `world/body-carriers/<agent>/`, and
`world` is an EXTERNAL path that the project root does not determine. So the
`_hermetic_world` fixture below is now load-bearing, not tidiness -- without it
these tests write real carriers into the LIVE world and then read them back
(measured: `bodies_scanned: 6` against a one-body fixture, 15 failures).

The load-bearing assertions, and why each one is here rather than being obvious:

  * ACTIVE Bodies contribute. This is the whole point of the lane —
    body-merge._enumerate_pending filters to closed-pending-merge, so an active
    Body's captures are invisible to generalize_down no matter how often
    consolidation runs. A version of this lane that inherited that filter would
    pass every other test in this file and be useless in production.
  * Entries merge VERBATIM. Dedup is by content hash, so stamping anything onto
    a merged entry would make the later full generalize_down append a second
    copy. The duplicate would appear hours later, in a different process, from
    a mutation that looked harmless here.
  * Unflagged entries are NOT merged. Without this the "lane" is just an early
    full merge, which is the thing the goal explicitly rules out.
"""
from __future__ import annotations

import importlib.util
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path

import pytest
import yaml

SCRIPT_DIR = Path(__file__).resolve().parents[1]
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))


def _load(mod_name: str, filename: str):
    cached = sys.modules.get(mod_name)
    if cached is not None:
        return cached
    spec = importlib.util.spec_from_file_location(mod_name, SCRIPT_DIR / filename)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    return mod


import capture_fast_lane as cfl  # noqa: E402
import wm as wm_mod  # noqa: E402

bmg = _load("body_merge", "body-merge.py")


# --------------------------------------------------------------------------
# fixture helpers
# --------------------------------------------------------------------------

def _mk_root(tmp_path: Path, agent: str = "testagent") -> Path:
    (tmp_path / "agents" / agent / "session").mkdir(parents=True)
    (tmp_path / "agents" / agent / "sessions").mkdir(parents=True)
    return tmp_path


@pytest.fixture(autouse=True)
def _hermetic_world(tmp_path, monkeypatch):
    """Point the capture carrier's world root at tmp_path ().

    AUTOUSE because the escape is silent: a test that forgot it would still
    pass in isolation and only corrupt the run once a sibling test had left a
    carrier in the live world.
    """
    import _paths
    w = tmp_path / "world"
    w.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(_paths, "WORLD_DIR", w, raising=False)
    return w


def _write_reducer_wm(root: Path, agent: str, slots: dict | None = None) -> Path:
    p = root / "agents" / agent / "session" / "working-memory.yaml"
    p.write_text(yaml.safe_dump({"slots": slots or {}}), encoding="utf-8")
    return p


def _write_body(root: Path, agent: str, unit_key: str, slots: dict,
                body_state: str = "active") -> Path:
    d = root / "agents" / agent / "sessions" / unit_key
    d.mkdir(parents=True, exist_ok=True)
    (d / "working-memory.yaml").write_text(
        yaml.safe_dump({"slots": slots}), encoding="utf-8")
    (d / "body-manifest.yaml").write_text(
        yaml.safe_dump({"body_state": body_state, "unit_key": unit_key}),
        encoding="utf-8")
    return d


def _entry(gid: str, *, load_bearing: bool = False, ts: str = "2026-08-15T10:00:00",
           fact: str = "a fact") -> dict:
    e = {"goal_id": gid, "fact": fact, "_item_ts": ts}
    if load_bearing:
        e["load_bearing"] = True
    return e


def _reducer_slots(root: Path, agent: str = "testagent") -> dict:
    p = root / "agents" / agent / "session" / "working-memory.yaml"
    return (yaml.safe_load(p.read_text(encoding="utf-8")) or {}).get("slots") or {}


# --------------------------------------------------------------------------
# the Gate A bypass — the lane's reason to exist
# --------------------------------------------------------------------------

def test_active_body_contributes(tmp_path):
    """An ACTIVE Body's flagged capture merges. generalize_down cannot do this:
    _enumerate_pending filters on body_state == closed-pending-merge."""
    root = _mk_root(tmp_path)
    _write_reducer_wm(root, "testagent")
    _write_body(root, "testagent", "unit-active",
                {"encoding_capture": [_entry("g-1", load_bearing=True)]},
                body_state="active")

    s = cfl.fast_lane("testagent", project_root=root)

    assert s["merged"] == 1, s
    assert s["bodies_contributing"] == 1
    got = _reducer_slots(root)["encoding_capture"]
    assert [e["goal_id"] for e in got] == ["g-1"]


def test_generalize_down_would_not_see_the_active_body(tmp_path):
    """Positive control for the test above: prove the claim about the OTHER
    code path rather than asserting it in a comment. Without this, 'the lane
    bypasses Gate A' rests on a reading of body-merge rather than a measurement."""
    root = _mk_root(tmp_path)
    _write_body(root, "testagent", "unit-active", {"encoding_capture": []},
                body_state="active")
    sessions_root = root / "agents" / "testagent" / "sessions"

    pending = bmg._enumerate_pending(sessions_root, set(), None)
    assert pending == [], "an ACTIVE body must be invisible to generalize_down"

    # ...while this lane sees it.
    seen = cfl._enumerate_all_bodies(sessions_root, None)
    assert [uk for uk, _ in seen] == ["unit-active"]


def test_closed_pending_merge_body_also_contributes(tmp_path):
    """The lane must not FLIP the filter — it widens it. A closed-pending-merge
    Body is still eligible (it is simply also eligible for the full merge)."""
    root = _mk_root(tmp_path)
    _write_reducer_wm(root, "testagent")
    _write_body(root, "testagent", "unit-closed",
                {"spark_capture": [_entry("g-2", load_bearing=True)]},
                body_state="closed-pending-merge")

    s = cfl.fast_lane("testagent", project_root=root)
    assert s["merged"] == 1
    assert _reducer_slots(root)["spark_capture"][0]["goal_id"] == "g-2"


# --------------------------------------------------------------------------
# selectivity
# --------------------------------------------------------------------------

def test_unflagged_entries_are_not_merged(tmp_path):
    """A lane that carried everything would be an early full merge, which the
    goal explicitly rules out (consolidation batching is deliberate)."""
    root = _mk_root(tmp_path)
    _write_reducer_wm(root, "testagent")
    _write_body(root, "testagent", "u1", {
        "spark_capture": [_entry("keep", load_bearing=True),
                          _entry("drop-me"),
                          _entry("drop-me-too")],
    })

    s = cfl.fast_lane("testagent", project_root=root)

    assert s["merged"] == 1
    assert [e["goal_id"] for e in _reducer_slots(root)["spark_capture"]] == ["keep"]


def test_all_four_capture_lanes_are_covered(tmp_path):
    """A lane list that silently omitted one slot would look healthy forever.
    Drives off wm.CAPTURE_SLOTS so a fifth lane joins by being registered."""
    root = _mk_root(tmp_path)
    _write_reducer_wm(root, "testagent")
    _write_body(root, "testagent", "u1", {
        slot: [_entry(f"g-{slot}", load_bearing=True)]
        for slot in wm_mod.CAPTURE_SLOTS
    })

    s = cfl.fast_lane("testagent", project_root=root)

    assert s["merged"] == len(wm_mod.CAPTURE_SLOTS)
    assert set(s["by_slot"]) == set(wm_mod.CAPTURE_SLOTS)


# --------------------------------------------------------------------------
# idempotence + hash stability
# --------------------------------------------------------------------------

def test_second_run_merges_nothing(tmp_path):
    root = _mk_root(tmp_path)
    _write_reducer_wm(root, "testagent")
    _write_body(root, "testagent", "u1",
                {"hyp_capture": [_entry("g-3", load_bearing=True)]})

    first = cfl.fast_lane("testagent", project_root=root)
    second = cfl.fast_lane("testagent", project_root=root)

    assert first["merged"] == 1
    assert second["merged"] == 0
    assert second["already_present"] == 1
    assert len(_reducer_slots(root)["hyp_capture"]) == 1


def test_entry_is_copied_verbatim_so_the_full_merge_dedups_it(tmp_path):
    """The trap this pins: any stamp added to a merged entry changes its content
    hash, and generalize_down would then append a SECOND copy hours later, in a
    different process. Assert byte-equality AND that _dedup_append agrees."""
    root = _mk_root(tmp_path)
    _write_reducer_wm(root, "testagent")
    original = _entry("g-4", load_bearing=True, fact="do not mutate me")
    _write_body(root, "testagent", "u1", {"exp_capture": [dict(original)]})

    cfl.fast_lane("testagent", project_root=root)
    merged = _reducer_slots(root)["exp_capture"][0]

    assert merged == original, "entry must merge verbatim"
    assert bmg._content_hash(merged) == bmg._content_hash(original)
    # The real consequence: a subsequent full merge adds nothing.
    assert bmg._dedup_append([merged], [original]) == [merged]


# --------------------------------------------------------------------------
# role gate
# --------------------------------------------------------------------------

def test_worker_body_is_refused(tmp_path, monkeypatch):
    """A worker running this would write the agent-wide WM (forbidden) and act
    as a second reducer. Refusal must be the DEFAULT, not an opt-in."""
    root = _mk_root(tmp_path)
    _write_reducer_wm(root, "testagent")
    _write_body(root, "testagent", "my-sid",
                {"spark_capture": [_entry("g-5", load_bearing=True)]})
    monkeypatch.setenv("MIND_SID", "my-sid")

    s = cfl.fast_lane("testagent", project_root=root)

    assert s["role_refused"] is True
    assert s["merged"] == 0
    assert _reducer_slots(root) == {}, "a refused run must write nothing"


def test_reducer_without_a_fork_is_allowed(tmp_path, monkeypatch):
    """Negative control for the gate: the refusal must key on THIS session
    having a fork, not merely on some Body existing."""
    root = _mk_root(tmp_path)
    _write_reducer_wm(root, "testagent")
    _write_body(root, "testagent", "someone-elses-sid",
                {"spark_capture": [_entry("g-6", load_bearing=True)]})
    monkeypatch.setenv("MIND_SID", "reducer-sid-with-no-fork")

    s = cfl.fast_lane("testagent", project_root=root)

    assert s["role_refused"] is False
    assert s["merged"] == 1


# --------------------------------------------------------------------------
# telemetry
# --------------------------------------------------------------------------

def test_latency_is_measured_only_for_newly_merged_entries(tmp_path):
    """Re-measuring already-present entries on every pass would inflate the
    median forever — a metric that only ever gets worse teaches nothing."""
    root = _mk_root(tmp_path)
    _write_reducer_wm(root, "testagent")
    _write_body(root, "testagent", "u1",
                {"spark_capture": [_entry("g-7", load_bearing=True,
                                          ts="2026-08-15T10:00:00")]})

    first = cfl.fast_lane("testagent", project_root=root)
    second = cfl.fast_lane("testagent", project_root=root)

    assert first["latency_minutes_median"] is not None
    assert second["latency_minutes_median"] is None, \
        "no NEW entries -> no latency sample, not a re-measurement"


def test_unparseable_timestamp_is_counted_not_folded_in_as_zero(tmp_path):
    """guard-3440: an instrument must not express a value it cannot measure.
    A missing stamp is UNKNOWN latency, not zero latency."""
    root = _mk_root(tmp_path)
    _write_reducer_wm(root, "testagent")
    bad = {"goal_id": "g-8", "fact": "no stamp", "load_bearing": True}
    _write_body(root, "testagent", "u1", {"spark_capture": [bad]})

    s = cfl.fast_lane("testagent", project_root=root)

    assert s["merged"] == 1
    assert s["latency_unmeasurable"] == 1
    assert s["latency_minutes_median"] is None


def test_telemetry_row_is_written_on_a_merge(tmp_path):
    root = _mk_root(tmp_path)
    _write_reducer_wm(root, "testagent")
    _write_body(root, "testagent", "u1",
                {"spark_capture": [_entry("g-9", load_bearing=True)]})

    cfl.fast_lane("testagent", project_root=root)

    p = root / "agents" / "testagent" / "session" / cfl.TELEMETRY_FILENAME
    assert p.is_file()
    rows = [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()]
    assert len(rows) == 1 and rows[0]["merged"] == 1


def test_dry_run_writes_nothing(tmp_path):
    root = _mk_root(tmp_path)
    _write_reducer_wm(root, "testagent")
    _write_body(root, "testagent", "u1",
                {"spark_capture": [_entry("g-10", load_bearing=True)]})

    s = cfl.fast_lane("testagent", project_root=root, dry_run=True)

    assert s["merged"] == 1, "dry-run still REPORTS what would merge"
    assert _reducer_slots(root) == {}, "dry-run must not write the WM"
    assert not (root / "agents" / "testagent" / "session" / cfl.TELEMETRY_FILENAME).exists()


# --------------------------------------------------------------------------
# robustness — one bad Body must not sink the pass
# --------------------------------------------------------------------------

@pytest.mark.parametrize("payload", ["{{{ not yaml", "- a\n- b\n", ""])
def test_unreadable_body_is_skipped_not_fatal(tmp_path, payload):
    root = _mk_root(tmp_path)
    _write_reducer_wm(root, "testagent")
    bad = root / "agents" / "testagent" / "sessions" / "bad"
    bad.mkdir(parents=True)
    (bad / "working-memory.yaml").write_text(payload, encoding="utf-8")
    (bad / "body-manifest.yaml").write_text(
        yaml.safe_dump({"body_state": "active"}), encoding="utf-8")
    _write_body(root, "testagent", "good",
                {"spark_capture": [_entry("g-11", load_bearing=True)]})

    s = cfl.fast_lane("testagent", project_root=root)

    assert s["merged"] == 1, "the healthy Body must still contribute"


def test_no_bodies_is_a_clean_noop(tmp_path):
    root = _mk_root(tmp_path)
    _write_reducer_wm(root, "testagent")
    s = cfl.fast_lane("testagent", project_root=root)
    assert s["merged"] == 0 and s["bodies_scanned"] == 0
    assert "0 load-bearing captures" in cfl.format_line(s)


# --------------------------------------------------------------------------
# eviction exemption (wm.py / wm_write.py) — the precondition for the lane
# --------------------------------------------------------------------------

def test_eviction_prefers_unflagged_entries():
    k = wm_mod._eviction_sort_key
    arr = [_entry("old-unflagged", ts="2026-01-01T00:00:00"),
           _entry("old-flagged", load_bearing=True, ts="2026-01-02T00:00:00"),
           _entry("new-unflagged", ts="2026-08-15T00:00:00")]
    arr.sort(key=k)
    while len(arr) > 1:
        arr.pop(0)
    assert arr[0]["goal_id"] == "old-flagged", \
        "the OLDEST entry survived because it was flagged — FIFO alone would drop it"


def test_cap_still_holds_when_everything_is_flagged():
    """A cap defeatable by a field the writer controls is not a cap."""
    k = wm_mod._eviction_sort_key
    arr = [_entry(f"g{i}", load_bearing=True, ts=f"2026-08-{i + 1:02d}T00:00:00")
           for i in range(5)]
    arr.sort(key=k)
    while len(arr) > 2:
        arr.pop(0)
    assert len(arr) == 2
    assert [e["goal_id"] for e in arr] == ["g3", "g4"], "oldest flagged go first"


def test_non_dict_entries_do_not_crash_the_sort_key():
    k = wm_mod._eviction_sort_key
    arr = ["a string", 42, None, _entry("real", load_bearing=True)]
    arr.sort(key=k)
    assert arr[-1]["goal_id"] == "real"


def _daemon_src() -> str:
    # SCRIPT_DIR is core/scripts, so the project root is two levels up —
    # mind_api/ is a sibling of core/, not of scripts/.
    return (SCRIPT_DIR.parent.parent / "mind_api" / "src" / "endpoints"
            / "wm_write.py").read_text(encoding="utf-8")


def test_daemon_eviction_key_is_defined_and_actually_called():
    """The daemon copy is the LIVE path (wrappers are daemon-only), so the
    wm.py edit alone is inert at runtime — the g-115-1992 bug class.

    Two assertions, and the SECOND is the one that matters: a mirrored helper
    that is defined but never CALLED passes every definition check while
    changing nothing, which is precisely how that bug class re-enters. The
    daemon module cannot be imported standalone (package-relative imports), so
    this AST-parses instead — the same approach test_wm_reset_cadence.py uses.
    """
    import ast

    src = _daemon_src()
    tree = ast.parse(src)

    defined = {n.name for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)}
    assert "_eviction_sort_key" in defined, \
        "daemon wm_write.py lost its _eviction_sort_key mirror (g-306-293)"

    # USE-SITE: it must be the sort key inside append_slot, not merely defined.
    body = src.split("def append_slot(", 1)[1].split("\ndef ", 1)[0]
    assert "key=_eviction_sort_key" in body, (
        "daemon append_slot no longer sorts with _eviction_sort_key — "
        "load-bearing captures would be FIFO-evicted at runtime while every "
        "CLI-side test stayed green (g-306-293 / g-115-1992)"
    )
    # And the OLD inline lambda must be gone, or the mirror is dead code.
    assert 'key=lambda x: x.get("_item_ts"' not in body, \
        "daemon append_slot still carries the pre-g-306-293 inline sort lambda"


def test_daemon_capture_slots_mirror_matches():
    """Behavioural equality of the constant, AST-extracted (see above for why
    the module cannot simply be imported)."""
    import ast

    for node in ast.walk(ast.parse(_daemon_src())):
        if (isinstance(node, ast.Assign)
                and any(getattr(t, "id", None) == "CAPTURE_SLOTS" for t in node.targets)):
            assert tuple(ast.literal_eval(node.value)) == tuple(wm_mod.CAPTURE_SLOTS)
            return
    pytest.fail("daemon wm_write.py has no CAPTURE_SLOTS mirror (g-306-293)")


# --------------------------------------------------------------------------
#  — the flagged:total ratio (the DENOMINATOR)
#
# `flagged_seen` alone cannot distinguish a healthy lane from one where the
# flag has stopped discriminating, and both of the flag's powers (eviction
# exemption, fast-lane priority) decay as the share rises. Every test below
# drives the REAL fast_lane rather than asserting on a hand-built summary —
# a ratio computed in the test is not evidence the production path emits one.
# --------------------------------------------------------------------------

def test_ratio_reports_flagged_and_total_not_a_bare_count(tmp_path):
    """1 flagged of 4 must report BOTH numbers (guard-4054: a rate is
    uninterpretable without the arrival count beside it)."""
    root = _mk_root(tmp_path)
    _write_reducer_wm(root, "testagent")
    _write_body(root, "testagent", "unit-a", {"spark_capture": [
        _entry("g-1", load_bearing=True),
        _entry("g-2"), _entry("g-3"), _entry("g-4"),
    ]})

    s = cfl.fast_lane("testagent", project_root=root)

    assert s["by_slot_ratio"]["spark_capture"] == {"flagged": 1, "total": 4}, s
    assert s["entries_seen"] == 4 and s["flagged_measurable"] == 1, s
    line = cfl.format_line(s)
    assert "spark_capture 1/4=25%" in line, line


def test_ratio_absent_when_no_capture_entries_exist(tmp_path):
    """NEGATIVE CONTROL (guard-3221). Without this the assertion above passes
    against any non-empty string — it must be shown that the fragment is
    absent when the upstream value is absent, not merely present when it is."""
    root = _mk_root(tmp_path)
    _write_reducer_wm(root, "testagent")
    _write_body(root, "testagent", "unit-empty", {})

    s = cfl.fast_lane("testagent", project_root=root)

    assert s["entries_seen"] == 0, s
    assert s["by_slot_ratio"] == {}, s
    assert "load-bearing share" not in cfl.format_line(s)


def test_denominator_counts_a_body_with_zero_flagged(tmp_path):
    """A Body holding entries but flagging NONE is a healthy lane and belongs
    in the denominator. Counting only Bodies that already have a flagged entry
    would restrict the population to those passing the very test being
    measured — the selection effect this ratio exists to expose."""
    root = _mk_root(tmp_path)
    _write_reducer_wm(root, "testagent")
    _write_body(root, "testagent", "unit-flagged",
                {"spark_capture": [_entry("g-1", load_bearing=True)]})
    _write_body(root, "testagent", "unit-clean",
                {"spark_capture": [_entry("g-2"), _entry("g-3"), _entry("g-4")]})

    s = cfl.fast_lane("testagent", project_root=root)

    # 1 of 4 across both Bodies. Dropping the all-clean Body would read 1/1=100%
    # — a maximally-degraded lane — from data that is 25%.
    assert s["by_slot_ratio"]["spark_capture"] == {"flagged": 1, "total": 4}, s
    assert "spark_capture 1/4=25%" in cfl.format_line(s)


def test_ratio_prints_on_the_zero_merged_branch(tmp_path):
    """The state most worth reporting — a degraded share with nothing NEW to
    merge — takes format_line's early return. A ratio gated on `merged` would
    be silent exactly when it matters (guard-3221)."""
    root = _mk_root(tmp_path)
    flagged = _entry("g-1", load_bearing=True)
    # Already in the reducer WM, so this run merges nothing.
    _write_reducer_wm(root, "testagent", {"spark_capture": [flagged]})
    _write_body(root, "testagent", "unit-a",
                {"spark_capture": [flagged, _entry("g-2")]})

    s = cfl.fast_lane("testagent", project_root=root)

    assert s["merged"] == 0, s
    line = cfl.format_line(s)
    assert "0 load-bearing captures to merge" in line, line
    assert "spark_capture 1/2=50%" in line, line


# --------------------------------------------------------------------------
#  — a DRAINED entry must not come back while a Body still offers it
# --------------------------------------------------------------------------

def _drain(root: Path, slot: str, goal_ids: set, agent: str = "testagent") -> None:
    """What POST /v1/wm/drain-goals does to the reducer WM: subtract by goal_id."""
    p = root / "agents" / agent / "session" / "working-memory.yaml"
    wm = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    wm["slots"][slot] = [e for e in wm["slots"].get(slot) or []
                         if e.get("goal_id") not in goal_ids]
    p.write_text(yaml.safe_dump(wm), encoding="utf-8")


def _filler(n: int) -> list:
    """n ring hashes no Body offers, standing for earlier merges."""
    return [f"{i:040x}" for i in range(n)]


def _merged_ids(root: Path, before: list, slot: str = "spark_capture") -> list:
    return [e["goal_id"] for e in _reducer_slots(root)[slot][len(before):]]


def test_drained_entry_is_not_remerged_when_its_hash_was_the_ring_oldest(tmp_path):
    """The measured mechanism: the ring was FULL at CAP, so every new merge
    evicted the OLDEST hash. That hash belonged to an entry the Body still
    offered, so once the replay drained it, the next pass merged it again.

    Positive control (guard-4166): an entry no pass has ever seen must still
    merge. Under the pre-fix FIFO that control stays green while the drained
    entry comes back, and that difference is the evidence."""
    root = _mk_root(tmp_path)
    x = _entry("g-drained", load_bearing=True, fact="consumed once")
    new = [_entry(f"g-new-{i}", load_bearing=True, fact=f"new {i}") for i in range(3)]
    ring = [bmg._content_hash(x)] + _filler(cfl.CONSUMED_HASHES_CAP - 1)
    _write_reducer_wm(root, "testagent", {
        "spark_capture": [x],
        cfl.CONSUMED_HASHES_SLOT: {"spark_capture": ring}})
    _write_body(root, "testagent", "u1", {"spark_capture": [x] + new})

    first = cfl.fast_lane("testagent", project_root=root)
    assert first["merged"] == 3, first
    _drain(root, "spark_capture", {"g-drained"})
    y = _entry("g-control", load_bearing=True, fact="never seen before")
    _write_body(root, "testagent", "u1", {"spark_capture": [x] + new + [y]})
    before = _reducer_slots(root)["spark_capture"]

    second = cfl.fast_lane("testagent", project_root=root)

    assert _merged_ids(root, before) == ["g-control"], second
    assert bmg._content_hash(x) in _reducer_slots(root)[cfl.CONSUMED_HASHES_SLOT]["spark_capture"]


def test_drained_entry_delivered_by_another_path_is_recorded_while_live(tmp_path):
    """The second way in: an entry that reached the slot through generalize_down
    (merge_wm) never had a ring hash, so the drain left nothing to stop its
    carrier re-offering it. A pass that sees it LIVE and offered records it."""
    root = _mk_root(tmp_path)
    x = _entry("g-via-merge-wm", load_bearing=True, fact="arrived by merge_wm")
    _write_reducer_wm(root, "testagent", {
        "spark_capture": [x],
        cfl.CONSUMED_HASHES_SLOT: {"spark_capture": _filler(cfl.CONSUMED_HASHES_CAP)}})
    _write_body(root, "testagent", "u1", {"spark_capture": [x]})

    first = cfl.fast_lane("testagent", project_root=root)
    assert first["merged"] == 0, first
    assert first["consumed_ring"]["spark_capture"]["held_recorded"] == 1, first
    _drain(root, "spark_capture", {"g-via-merge-wm"})
    before = _reducer_slots(root)["spark_capture"]

    second = cfl.fast_lane("testagent", project_root=root)

    assert _merged_ids(root, before) == [], second


def test_hashes_no_source_offers_are_trimmed_to_cap(tmp_path):
    """CAP still bounds the insurance half: a hash nothing offers cannot come
    back, so the oldest of those are the ones dropped."""
    root = _mk_root(tmp_path)
    x = _entry("g-offered", load_bearing=True)
    ring = _filler(cfl.CONSUMED_HASHES_CAP + 5) + [bmg._content_hash(x)]
    _write_reducer_wm(root, "testagent", {
        "spark_capture": [x], cfl.CONSUMED_HASHES_SLOT: {"spark_capture": ring}})
    _write_body(root, "testagent", "u1", {"spark_capture": [x]})

    s = cfl.fast_lane("testagent", project_root=root)

    got = _reducer_slots(root)[cfl.CONSUMED_HASHES_SLOT]["spark_capture"]
    assert s["consumed_ring"]["spark_capture"]["trimmed"] == 5, s
    assert got == _filler(cfl.CONSUMED_HASHES_CAP + 5)[5:] + [bmg._content_hash(x)]


def test_an_unreadable_carrier_blocks_the_trim(tmp_path, monkeypatch):
    """An unread carrier and an empty one return the same dict. Trimming on the
    unread one would forget hashes it still offers, and it would re-deliver
    them next pass, so nothing below the ceiling is evicted."""
    root = _mk_root(tmp_path)
    ring = _filler(cfl.CONSUMED_HASHES_CAP + 5)
    _write_reducer_wm(root, "testagent", {
        cfl.CONSUMED_HASHES_SLOT: {"spark_capture": list(ring)}})

    def _unreadable(state_dir, backend, world_dir=None, skipped=None):
        skipped.append("u9-fastlane.jsonl")
        return {}
    monkeypatch.setattr(cfl.bcc, "read_carriers", _unreadable)

    s = cfl.fast_lane("testagent", project_root=root)

    assert s["sources_unreadable"] == 1, s
    assert s["consumed_ring"]["spark_capture"]["trimmed"] == 0, s
    assert _reducer_slots(root)[cfl.CONSUMED_HASHES_SLOT]["spark_capture"] == ring


def test_ceiling_overflow_is_reported_not_silent(tmp_path, monkeypatch):
    """Past the ceiling offered hashes ARE evicted and re-delivery resumes, so
    the close line has to say so on the 0-merged branch too."""
    monkeypatch.setattr(cfl, "CONSUMED_HASHES_CEILING", 2)
    root = _mk_root(tmp_path)
    entries = [_entry(f"g-{i}", load_bearing=True, fact=str(i)) for i in range(3)]
    _write_reducer_wm(root, "testagent", {"spark_capture": list(entries)})
    _write_body(root, "testagent", "u1", {"spark_capture": list(entries)})

    s = cfl.fast_lane("testagent", project_root=root)

    assert s["merged"] == 0, s
    assert s["consumed_ring"]["spark_capture"]["overflow"] == 1, s
    assert "consumed-ring OVERFLOW" in cfl.format_line(s)


# --------------------------------------------------------------------------
# READ-ONLY census (, gap-222)
# --------------------------------------------------------------------------

def _census_fixture(root: Path) -> dict:
    """Small enough to count by hand. Ring holds A (drained), B (drained, no
    longer offered) and C (live). Live holds C, D (offered, unrecorded) and E
    (not offered). F is offered but neither live nor recorded."""
    e = {k: _entry(f"g-{k}", load_bearing=True, fact=k) for k in "ABCDEF"}
    h = {k: bmg._content_hash(v) for k, v in e.items()}
    _write_reducer_wm(root, "testagent", {
        "spark_capture": [e["C"], e["D"], e["E"]],
        cfl.CONSUMED_HASHES_SLOT: {"spark_capture": [h["A"], h["B"], h["C"]]}})
    _write_body(root, "testagent", "u1",
                {"spark_capture": [e["A"], e["C"], e["D"], e["F"]]})
    return h


def test_census_reproduces_the_hand_computed_split(tmp_path):
    root = _mk_root(tmp_path)
    _census_fixture(root)

    r = cfl.census("testagent", project_root=root)["lanes"]["spark_capture"]

    assert (r["live"], r["ring"], r["offered"]) == (3, 3, 4), r
    assert r["offered_in_ring"] == 2            # A, C
    assert r["offered_missing_live"] == 1       # D: the next pass records it
    assert r["offered_missing_absent"] == 1     # F: the next pass merges it
    assert r["ring_not_offered"] == 1           # B
    assert (r["live_consumed"], r["live_never_consumed"]) == (1, 2)  # C | D, E
    assert r["never_consumed_upper_bound"] is False
    assert r["positive_control"]["goal_id"] == "g-C"
    assert r["positive_control"]["ring_position"] == 2


def test_census_writes_nothing(tmp_path):
    """guard-3342: the census is its own path, not the writer's --dry-run. The
    fixture is one a real pass WOULD change, so an unchanged file is evidence."""
    root = _mk_root(tmp_path)
    _census_fixture(root)
    wm = root / "agents" / "testagent" / "session" / "working-memory.yaml"
    before = wm.read_bytes()

    cfl.census("testagent", project_root=root)

    assert wm.read_bytes() == before
    assert not (wm.parent / cfl.TELEMETRY_FILENAME).exists()
    # positive control: the writer would merge F from this same fixture
    assert cfl.fast_lane("testagent", project_root=root, dry_run=True)["merged"] == 1


def test_census_names_a_ring_at_cap_saturated_and_bounds_the_split(tmp_path, monkeypatch):
    """guard-6824's shape (a ring of exactly CAP hashes nothing offers) is the
    insurance tail at CAP post-fix. It FIFO-trims, so a consumed hash can be
    forgotten and never-consumed is an UPPER BOUND."""
    monkeypatch.setattr(cfl, "CONSUMED_HASHES_CAP", 3)
    root = _mk_root(tmp_path)
    _write_reducer_wm(root, "testagent", {
        "spark_capture": [_entry("g-live", load_bearing=True)],
        cfl.CONSUMED_HASHES_SLOT: {"spark_capture": _filler(3)}})

    rep = cfl.census("testagent", project_root=root)
    r = rep["lanes"]["spark_capture"]

    assert (r["tail_at_cap"], r["saturated"]) == (True, False), r
    assert r["never_consumed_upper_bound"] is True
    text = cfl.format_census(rep)
    assert "SATURATED tail" in text and "at most 1 (UPPER BOUND" in text
    assert "positive control: NONE" in text   # live and ring share no hash


def test_census_names_the_pre_fix_fifo_shape_saturated(tmp_path, monkeypatch):
    """guard-6824's own rule, which guard-7413 keeps: a ring of EXACTLY CAP is
    SATURATED even when every hash in it is still offered. That is the pre-fix
    FIFO, measured live on a box whose WM predates g-115-10776 (spark ring
    2000 = CAP, 1598 offered hashes missing, tail 0)."""
    monkeypatch.setattr(cfl, "CONSUMED_HASHES_CAP", 2)
    root = _mk_root(tmp_path)
    e = [_entry(f"g-{i}", load_bearing=True, fact=str(i)) for i in range(3)]
    _write_reducer_wm(root, "testagent", {
        "spark_capture": [e[2]],
        cfl.CONSUMED_HASHES_SLOT: {"spark_capture": [
            bmg._content_hash(e[0]), bmg._content_hash(e[1])]}})
    _write_body(root, "testagent", "u1", {"spark_capture": list(e)})

    rep = cfl.census("testagent", project_root=root)
    r = rep["lanes"]["spark_capture"]

    assert (r["at_cap"], r["tail_at_cap"], r["ring_not_offered"]) == (True, False, 0), r
    assert r["never_consumed_upper_bound"] is True
    text = cfl.format_census(rep)
    assert "SATURATED at CAP 2" in text and "at most 1 (UPPER BOUND" in text


def test_census_names_a_ring_at_the_ceiling_saturated(tmp_path, monkeypatch):
    monkeypatch.setattr(cfl, "CONSUMED_HASHES_CEILING", 2)
    root = _mk_root(tmp_path)
    entries = [_entry(f"g-{i}", load_bearing=True, fact=str(i)) for i in range(2)]
    _write_reducer_wm(root, "testagent", {cfl.CONSUMED_HASHES_SLOT: {
        "spark_capture": [bmg._content_hash(e) for e in entries]}})
    _write_body(root, "testagent", "u1", {"spark_capture": list(entries)})

    rep = cfl.census("testagent", project_root=root)

    assert rep["lanes"]["spark_capture"]["saturated"] is True, rep
    assert "SATURATED at ceiling 2" in cfl.format_census(rep)


def test_census_counts_unreadable_sources_like_the_fast_lane(tmp_path, monkeypatch):
    root = _mk_root(tmp_path)
    _write_reducer_wm(root, "testagent")
    bad = root / "agents" / "testagent" / "sessions" / "u-bad"
    bad.mkdir(parents=True)
    (bad / "working-memory.yaml").write_text("slots: [unclosed", encoding="utf-8")

    def _unreadable(state_dir, backend, world_dir=None, skipped=None):
        skipped.append("u9-fastlane.jsonl")
        return {}
    monkeypatch.setattr(cfl.bcc, "read_carriers", _unreadable)

    rep = cfl.census("testagent", project_root=root)

    assert rep["sources_unreadable"] == 2, rep   # the YAML error + the carrier
    lane = cfl.fast_lane("testagent", project_root=root, dry_run=True)
    assert lane["sources_unreadable"] == 2


def test_census_offers_a_remote_bodys_carrier(tmp_path):
    """A Body on another box is visible only through its carrier ()."""
    import shutil
    root = _mk_root(tmp_path)
    x = _entry("g-remote", load_bearing=True)
    _write_reducer_wm(root, "testagent", {cfl.CONSUMED_HASHES_SLOT: {
        "spark_capture": [bmg._content_hash(x)]}})
    remote = _write_body(root, "testagent", "remote-sid", {"spark_capture": [x]})
    assert cfl.bcc.record_local(remote / "working-memory.yaml", "spark_capture", x)
    shutil.rmtree(remote)   # the WM stays on its own box; only the carrier syncs

    rep = cfl.census("testagent", project_root=root)

    assert rep["carrier_only_bodies"] == 1, rep
    assert rep["lanes"]["spark_capture"]["offered_in_ring"] == 1


def test_census_locates_named_goal_ids(tmp_path):
    root = _mk_root(tmp_path)
    _census_fixture(root)

    rep = cfl.census("testagent", project_root=root,
                     goal_ids=["g-C", "g-F", "g-nowhere"])

    got = rep["goal_ids"]
    assert got["g-C"]["spark_capture"]["live_ring_positions"] == [2], got
    assert got["g-F"]["spark_capture"] == {
        "live": 0, "live_ring_positions": [], "offered": 1, "offered_in_ring": 0}
    assert got["g-nowhere"] == {}
    assert "goal g-nowhere: not live and not offered" in cfl.format_census(rep)


def test_census_relay_join_flags_entries_that_predate_their_relay(tmp_path):
    """gap-222's 5th encounter: ring membership means delivered ONCE. The join
    that shows re-delivery is live source goal ids against the goals a spark
    replay filed from them: an entry older than its source's relay was drained
    with that batch and is back; a newer one is a fresh capture."""
    root = _mk_root(tmp_path)
    _write_reducer_wm(root, "testagent", {"spark_capture": [
        _entry("g-115-1", ts="2026-09-20T10:00:00", fact="old"),
        _entry("g-115-1", ts="2026-09-26T10:00:00", fact="new"),
        _entry("g-115-2", ts="2026-09-20T10:00:00")]})
    wm = root / "agents" / "testagent" / "session" / "working-memory.yaml"
    as_of = time.mktime(datetime(2026, 9, 25).timetuple())
    os.utime(wm, (as_of, as_of))
    relays = [
        {"id": "g-900-1", "created_at": "2026-09-24T00:00:00",
         "description": "relayed by alpha worker Body (spark_capture from "
                        "g-115-1), filed at reducer spark replay"},
        {"id": "g-900-2", "description": "no marker here"},
        # filed AFTER the WM was written: it drained nothing in this copy
        {"id": "g-900-3", "created_at": "2026-09-26T00:00:00",
         "description": "relayed by alpha worker Body (spark_capture from "
                        "g-115-2), filed at reducer spark replay"},
    ]

    rep = cfl.census("testagent", project_root=root, relay_goals=relays)
    rj = rep["relay"]

    assert (rj["relay_goals_read"], rj["relay_marked"]) == (3, 2), rj
    assert rj["relays_after_wm"] == 1
    assert (rj["live_sources"], rj["sources_with_relay"]) == (2, 1)
    assert rj["live_entries_predating_relay"] == 1
    assert rj["rows"][0]["relay_goals"] == ["g-900-1"]
    text = cfl.format_census(rep)
    assert "written 2026-09-25T00:00:00" in text
    assert "1 filed after the WM was written set aside" in text


def test_census_runs_on_a_worker_body_and_says_so(tmp_path, monkeypatch):
    """The fast lane's refusal protects a WRITE. The census writes nothing, so
    it runs, and labels the WM it read as this box's copy."""
    root = _mk_root(tmp_path)
    _census_fixture(root)
    _write_body(root, "testagent", "my-sid", {})
    monkeypatch.setenv("MIND_SID", "my-sid")

    rep = cfl.census("testagent", project_root=root)

    assert rep["worker_body"] is True and rep["lanes"], rep
    assert "worker Body" in cfl.format_census(rep)
    assert cfl.fast_lane("testagent", project_root=root)["role_refused"] is True


class _StoreAhead:
    """Own-cloud read-through state off the reducer's box: the store holds a
    newer agent-wide WM than the local mirror. `broken` makes every store read
    a transport error instead."""

    def __init__(self, store: dict, written: float, broken: bool = False):
        self.store = {str(p.resolve()): b for p, b in store.items()}
        self.written, self.broken = written, broken

    def read_authoritative_bytes(self, path):
        if self.broken:
            raise ConnectionError("store unreachable")
        try:
            return self.store[str(path)]
        except KeyError:
            raise FileNotFoundError(path) from None

    def head_last_modified(self, path):
        return self.written if str(path) in self.store else None

    def list_dir(self, path):
        return []


def test_census_reads_the_store_copy_not_the_local_mirror(tmp_path, monkeypatch):
    """guard-980 / guard-5930: off the reducer's box the local WM is a stale
    mirror, and a census over it is a claim about the cache. Measured on
    cc-09: the local copy was written 3.9 days before the store copy."""
    root = _mk_root(tmp_path)
    wm = _write_reducer_wm(root, "testagent",
                           {"spark_capture": [_entry("g-115-1")]})
    newer = yaml.safe_dump({"slots": {"spark_capture": [
        _entry("g-115-1"), _entry("g-115-2", fact="b"),
        _entry("g-115-3", fact="c")]}}).encode()
    written = time.mktime(datetime(2026, 9, 27, 12).timetuple())
    monkeypatch.setattr(cfl.bmg, "_get_backend",
                        lambda: _StoreAhead({wm: newer}, written))

    rep = cfl.census("testagent", project_root=root)

    assert rep["wm_source"] == "store", rep
    assert rep["wm_as_of"] == "2026-09-27T12:00:00"
    assert rep["lanes"]["spark_capture"]["live"] == 3
    assert "read from store, written 2026-09-27T12:00:00" in cfl.format_census(rep)

    monkeypatch.setattr(cfl.bmg, "_get_backend",
                        lambda: _StoreAhead({wm: newer}, written, broken=True))
    rep = cfl.census("testagent", project_root=root)

    assert rep["wm_source"] == "local mirror (store unreadable)", rep
    assert rep["lanes"]["spark_capture"]["live"] == 1
    assert "(guard-980)" in cfl.format_census(rep)


def test_census_reads_the_newest_fast_lane_row(tmp_path):
    root = _mk_root(tmp_path)
    _write_reducer_wm(root, "testagent")
    tel = root / "agents" / "testagent" / "session" / cfl.TELEMETRY_FILENAME
    tel.write_text(
        json.dumps({"ts": "2026-09-27T01:00:00", "merged": 4}) + "\n"
        + json.dumps({"ts": "2026-09-27T02:00:00", "merged": 1,
                      "sources_unreadable": 0, "consumed_ring": {
                          "spark_capture": {"size": 9, "overflow": 0}}})
        + "\n\n", encoding="utf-8")

    lp = cfl.census("testagent", project_root=root)["last_pass"]

    assert (lp["ts"], lp["merged"]) == ("2026-09-27T02:00:00", 1), lp
    assert lp["consumed_ring"]["spark_capture"]["size"] == 9


def test_census_cli_exit_codes(tmp_path, monkeypatch, capsys):
    root = _mk_root(tmp_path)
    monkeypatch.setattr(cfl.bmg, "_project_root", lambda: root)

    assert cfl.main(["--agent", "testagent", "--census"]) == 3  # no agent-wide WM
    assert "UNMEASURABLE" in capsys.readouterr().out

    _census_fixture(root)
    bad = tmp_path / "relays.json"
    bad.write_text("{not json", encoding="utf-8")
    assert cfl.main(["--agent", "testagent", "--census",
                     "--relay-goals-file", str(bad)]) == 2
    capsys.readouterr()
    assert cfl.main(["--agent", "testagent", "--census", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["lanes"]["spark_capture"]["ring"] == 3


# --------------------------------------------------------------------------
#  — the fast lane's UNREADABLE blind spots (fresh-eyes F1-F3 on
# ). Before this fix: a failed carrier LISTING was swallowed (F1),
# so the trim could forget the hashes a hidden carrier still offers; a pass
# with an unreadable source that changed nothing printed NOTHING (F2); and at
# the ceiling the overflow evicted oldest-FIRST, offered or not (F3).
# --------------------------------------------------------------------------

class _RaisingListDirBackend:
    """A backend whose list_dir ALWAYS raises — the 'store listing is unreadable'
    blind spot. Local iterdir is unaffected (it uses os), so the LOCAL leg still
    returns names and only the STORE leg reports failure."""

    def list_dir(self, path):
        raise ConnectionError("store unreachable")

    def read_authoritative_bytes(self, path):
        raise FileNotFoundError(path)


def test_raising_store_listing_blocks_the_trim(tmp_path, monkeypatch):
    """F1 + the F2/F1 interaction: a store listing that raises is UNSEEN, so the
    hashes a hidden carrier would offer must not be treated as un-offered and
    trimmed. The positive control (same fixture, a working listing) trims — the
    difference is the evidence (guard-4166)."""
    root = _mk_root(tmp_path)
    ring = _filler(cfl.CONSUMED_HASHES_CAP + 5)
    _write_reducer_wm(root, "testagent", {
        cfl.CONSUMED_HASHES_SLOT: {"spark_capture": list(ring)}})

    skips: list = []
    got = cfl.bcc.read_carriers(root / "agents" / "testagent" / "session",
                                _RaisingListDirBackend(), skipped=skips)
    assert got == {}, got
    assert len(skips) == 2, skips   # world dir + legacy dir, both store legs raise
    assert all(s.startswith("listing-failed:store:") for s in skips), skips

    # the REAL read_carriers just produced these markers; feed them back through
    # fast_lane's own call site (its only seam) and prove the consequence.
    monkeypatch.setattr(
        cfl.bcc, "read_carriers",
        lambda sd, be, world_dir=None, skipped=None:
        skipped.extend(list(skips)) or {})

    s = cfl.fast_lane("testagent", project_root=root)
    assert s["sources_unreadable"] == 2, s
    # the trim is BLOCKED: an unread source's hashes may still be offered
    assert s["consumed_ring"]["spark_capture"]["trimmed"] == 0, s
    assert _reducer_slots(root)[cfl.CONSUMED_HASHES_SLOT]["spark_capture"] == ring

    # POSITIVE CONTROL (guard-4166): same fixture, a WORKING listing (nothing
    # skipped) — every ring hash is then genuinely un-offered, and the 5 above
    # CAP are trimmed. Same 2005 hashes, two different verdicts: the BLOCKED
    # verdict above is the listing failure, not the fixture.
    monkeypatch.setattr(
        cfl.bcc, "read_carriers",
        lambda sd, be, world_dir=None, skipped=None: {})
    s2 = cfl.fast_lane("testagent", project_root=root)
    assert s2["sources_unreadable"] == 0, s2
    assert s2["consumed_ring"]["spark_capture"]["trimmed"] == 5, s2
    left = _reducer_slots(root)[cfl.CONSUMED_HASHES_SLOT]["spark_capture"]
    assert left == list(ring[-cfl.CONSUMED_HASHES_CAP:]), left


def test_a_failing_listing_is_not_confused_with_an_absent_dir(tmp_path):
    """The false-positive half of F1: an ABSENT carrier dir is a healthy empty
    listing (backend contract: []), NOT a failure. Only a raise marks it
    unreadable, so a fresh box never reports a phantom unreadable source."""
    import storage_backend
    be = storage_backend.get_backend()   # LocalBackend: list_dir([]) on absent
    root = _mk_root(tmp_path)
    skips: list = []
    got = cfl.bcc.read_carriers(root / "agents" / "testagent" / "session", be,
                                skipped=skips)
    assert got == {}, got
    assert skips == [], skips


def test_local_iterdir_failure_and_early_returns_report_markers(tmp_path, monkeypatch):
    """F1, the remaining legs: a local iterdir that raises, and the two
    early-return paths (unresolvable carrier dirs, no merge module) each leave
    a `listing-failed:*` marker, which fast_lane then counts in
    `sources_unreadable` (the counting line is already proven by the
    raising-store-listing test)."""
    import storage_backend
    be = storage_backend.get_backend()   # healthy store leg: [] on absent dirs
    root = _mk_root(tmp_path)
    state_dir = root / "agents" / "testagent" / "session"

    # LOCAL leg: iterdir raises. Both carrier dirs must EXIST for is_dir() to
    # admit the iterdir call; the store leg stays healthy ([] on those same
    # dirs), so every marker below is a local one.
    for cdir in (cfl.bcc._world_carrier_dir("testagent"),
                 cfl.bcc._legacy_carrier_dir(state_dir)):
        cdir.mkdir(parents=True, exist_ok=True)

    def _raise_iterdir(self):
        raise PermissionError("perm")
    monkeypatch.setattr(cfl.bcc.Path, "iterdir", _raise_iterdir)
    skips: list = []
    got = cfl.bcc.read_carriers(state_dir, be, skipped=skips)
    assert got == {} and len(skips) == 2, (got, skips)
    assert all(s.startswith("listing-failed:local:") for s in skips), skips

    # early-return 1: resolving the carrier DIRS themselves raises -> the whole
    # carrier source is unseen, one marker (both dirs share the resolution).
    monkeypatch.setattr(cfl.bcc, "_world_carrier_dir",
                        lambda name, world_dir=None: (_ for _ in ()).throw(
                            RuntimeError("no world")))
    skips: list = []
    got = cfl.bcc.read_carriers(state_dir, be, skipped=skips)
    assert got == {} and len(skips) == 1, (got, skips)
    assert skips[0].startswith("listing-failed:dirs:"), skips

    # early-return 2: the merge module cannot be imported -> the per-file read
    # cannot run, so the whole source is unreadable, one marker. The carrier-dir
    # resolvers are patched BACK to healthy first (monkeypatch accumulates):
    # with them broken this path would report `listing-failed:dirs` instead.
    monkeypatch.setattr(cfl.bcc, "_world_carrier_dir",
                        lambda name, world_dir=None: state_dir / "staged")
    monkeypatch.setattr(cfl.bcc, "_legacy_carrier_dir",
                        lambda sd: state_dir / "pending-body-merges")
    monkeypatch.setattr(cfl.bcc, "_body_merge",
                        lambda: (_ for _ in ()).throw(RuntimeError("no mod")))
    skips: list = []
    got = cfl.bcc.read_carriers(state_dir, be, skipped=skips)
    assert got == {} and len(skips) == 1, (got, skips)
    assert skips[0].startswith("listing-failed:merge-mod:"), skips


def test_quiet_unreadable_pass_prints_on_the_close_line(tmp_path, monkeypatch):
    """F2: a pass with an unreadable source that changes NOTHING writes no
    telemetry row (`if changed`) and, before this fix, printed nothing — so a
    persistently unreadable source disabled the trim invisibly. The close line
    must now name it, on the 0-merged branch."""
    root = _mk_root(tmp_path)
    _write_reducer_wm(root, "testagent")

    def _unreadable(state_dir, backend, world_dir=None, skipped=None):
        skipped.append("u9-fastlane.jsonl")
        return {}
    monkeypatch.setattr(cfl.bcc, "read_carriers", _unreadable)

    s = cfl.fast_lane("testagent", project_root=root)
    assert s["sources_unreadable"] == 1 and not s["merged"], s
    line = cfl.format_line(s)
    assert "sources_unreadable=1" in line, line
    assert "trim BLOCKED" in line, line


def test_unreadable_prints_on_the_merged_branch_too(tmp_path, monkeypatch):
    """F2, the OTHER branch: the fragment must appear on the merged>0 line as
    well, not just the 0-merged one."""
    root = _mk_root(tmp_path)
    x = _entry("g-merged", load_bearing=True)
    _write_reducer_wm(root, "testagent", {"spark_capture": []})
    _write_body(root, "testagent", "u1", {"spark_capture": [x]})

    def _unreadable(state_dir, backend, world_dir=None, skipped=None):
        skipped.append("u9-fastlane.jsonl")
        return {}
    monkeypatch.setattr(cfl.bcc, "read_carriers", _unreadable)

    s = cfl.fast_lane("testagent", project_root=root)
    assert s["merged"] == 1 and s["sources_unreadable"] == 1, s
    line = cfl.format_line(s)
    assert "merged 1 load-bearing" in line, line
    assert "sources_unreadable=1" in line, line


def test_ceiling_overflow_evicts_spare_before_offered(tmp_path, monkeypatch):
    """F3 (): at the ceiling the overflow drops SPARE (non-offered) hashes first,
    so an offered hash that happens to sit OLDEST survives. With CAP=2,
    CEILING=5, four offered + three spares (ring len 7): the CAP bound trims
    the oldest spare (s1), the ceiling then needs one more gone — the old
    `kept[overflow:]` would have evicted the oldest KEPT, the offered o1; the
    fix evicts a spare (s2) instead. The next test pins the other side (offered
    IS evicted, once spares are exhausted), so together they prove the ORDER."""
    monkeypatch.setattr(cfl, "CONSUMED_HASHES_CAP", 2)
    monkeypatch.setattr(cfl, "CONSUMED_HASHES_CEILING", 5)
    root = _mk_root(tmp_path)

    o1 = _entry("g-o1", load_bearing=True, fact="o1")
    o2 = _entry("g-o2", load_bearing=True, fact="o2")
    o3 = _entry("g-o3", load_bearing=True, fact="o3")
    o4 = _entry("g-o4", load_bearing=True, fact="o4")
    s1, s2, s3 = _filler(3)
    # ring order (oldest first): the OFFERED o1 sits at the head (oldest).
    ring = [bmg._content_hash(o1), s1, bmg._content_hash(o2), s2,
            bmg._content_hash(o3), s3, bmg._content_hash(o4)]  # len 7
    _write_reducer_wm(root, "testagent", {
        "spark_capture": [o1, o2, o3, o4],
        cfl.CONSUMED_HASHES_SLOT: {"spark_capture": ring}})
    _write_body(root, "testagent", "u1",
                {"spark_capture": [o1, o2, o3, o4]})

    s = cfl.fast_lane("testagent", project_root=root)
    got = _reducer_slots(root)[cfl.CONSUMED_HASHES_SLOT]["spark_capture"]
    for e in (o1, o2, o3, o4):  # every OFFERED hash survives
        assert bmg._content_hash(e) in got, (got, s)
    assert s1 not in got and s2 not in got, got   # two spares dropped
    assert got == [bmg._content_hash(o1), bmg._content_hash(o2),
                   bmg._content_hash(o3), s3, bmg._content_hash(o4)], got
    assert s["consumed_ring"]["spark_capture"] == {
        "size": 5, "held_recorded": 0, "trimmed": 1, "overflow": 1}, s


def test_ceiling_overflow_drops_offered_only_when_spare_exhausted(tmp_path, monkeypatch):
    """F3 edge: the ceiling is a HARD bound — when there are fewer spare hashes
    than the overflow needs, the remainder is evicted from OFFERED, oldest
    first. CAP=2, CEILING=3, ring [o1, o2, o3, s1, o4] (len 5 -> overflow 2,
    but only ONE spare): the spare goes first, then the oldest offered (o1);
    the newer offered o2/o3/o4 survive. Together with the previous test this
    pins both sides of the ordering."""
    monkeypatch.setattr(cfl, "CONSUMED_HASHES_CAP", 2)
    monkeypatch.setattr(cfl, "CONSUMED_HASHES_CEILING", 3)
    root = _mk_root(tmp_path)
    o1 = _entry("g-o1", load_bearing=True, fact="o1")
    o2 = _entry("g-o2", load_bearing=True, fact="o2")
    o3 = _entry("g-o3", load_bearing=True, fact="o3")
    o4 = _entry("g-o4", load_bearing=True, fact="o4")
    s1 = _filler(1)[0]
    ring = [bmg._content_hash(o1), bmg._content_hash(o2), bmg._content_hash(o3),
            s1, bmg._content_hash(o4)]  # len 5
    _write_reducer_wm(root, "testagent", {
        "spark_capture": [o1, o2, o3, o4],
        cfl.CONSUMED_HASHES_SLOT: {"spark_capture": ring}})
    _write_body(root, "testagent", "u1", {"spark_capture": [o1, o2, o3, o4]})

    s = cfl.fast_lane("testagent", project_root=root)
    got = _reducer_slots(root)[cfl.CONSUMED_HASHES_SLOT]["spark_capture"]
    assert got == [bmg._content_hash(o2), bmg._content_hash(o3),
                   bmg._content_hash(o4)], got
    assert s["consumed_ring"]["spark_capture"] == {
        "size": 3, "held_recorded": 0, "trimmed": 0, "overflow": 2}, s
