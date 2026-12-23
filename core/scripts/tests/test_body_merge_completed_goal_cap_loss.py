#!/usr/bin/env python3
"""Pins WHICH exp_capture entries survive the generalize-down cap ().

THE QUESTION THIS FILE ANSWERS. g-115-12905 gave the APPEND path a protection:
an unflagged entry of a goal the Body COMPLETED is not the eviction victim while
the lane is under EVICTION_ARCHIVE_CEILING x its cap (wm.py, `_protect`). But
the entries a closing Body actually DELIVERS reach the reducer through
``body-merge.py::merge_wm``, and that path calls
``wm.enforce_slot_limit(val, lim, may_evict=_hook)`` with NO ``protect``
argument — deliberately: enforce_slot_limit's own docstring says "The merge
path (body-merge.py) passes nothing — every entry there is a peer, so the plain
oldest-first policy is right." So at merge time a Body that closes holding more
completed-goal capture entries than the lane cap delivers only the cap, and
WHICH cap entries survive is decided by (flag, _item_ts) alone: the goal's
completion status is invisible to the merge path.

That is a MEASURED LOSS, and this goal's outcome 1 explicitly allows documenting
it instead of fixing the policy ("delivers them to the reducer lane, OR the loss
is measured and documented, pinned by a test merging a Body WM that holds more
unflagged completed-goal entries than the cap"). The tests below pin the loss so
that (a) it is stated in one place a future reader can find, and (b) a future
fix that wires ``protect`` into merge_wm has to consciously rewrite these
assertions instead of silently changing delivery semantics.

MEASURED CONTEXT (relays on g-115-13886, not re-measured here): one Body wrote
90 exp_capture entries, 66 archive-only; 17 of the 24 completed-goal entries
were among the 66 evicted — the entries the reducer would read were evicted to
make room for entries it never reads. The Body-side ceiling keeps that Body's
lane under 2x cap; the merge cut below it is where the completed-goal preference
is not carried.

The archive half: merge_wm's ``archive_victim`` is opt-in (g-115-9876). With an
emitter, every popped victim is archived first — as a RECORD nothing replays,
not a delivery (g-115-13886 outcome 2 corrected the two diagnostics that still
promised otherwise). With no emitter the pop is silent. Both halves are pinned
here because "which entries survive" is only half the delivery question; the
other half is "where did the rest go".
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))

import wm  # noqa: E402


def _load_body_merge():
    spec = importlib.util.spec_from_file_location(
        "body_merge_completed_goal_cap_loss_uut", SCRIPTS / "body-merge.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    return mod


@pytest.fixture(scope="module")
def bmg():
    return _load_body_merge()


@pytest.fixture(scope="module")
def limits():
    """The REAL configured caps, read the way the code reads them."""
    lim = wm.get_pruning_config(wm.read_config()).get("array_limits", {}) or {}
    assert lim, "CONTROL FAILED: array_limits is empty — config did not load"
    return lim


def entry(i: int, goal_id: str, load_bearing: bool = False) -> dict:
    """One capture entry; _item_ts strictly ordered by i so survival is decidable."""
    d = {
        "goal_id": goal_id,
        "_item_ts": f"2026-12-{i // 24 + 1:02d}T{i % 24:02d}:00:00",
    }
    if load_bearing:
        d["load_bearing"] = True
    return d


COMPLETED_GOALS = {f"g-{i:04d}" for i in range(100, 110)}


# ── the loss, pinned ─────────────────────────────────────────────────────────

def test_completed_goal_entries_are_not_preferred_survivors_at_merge(
        bmg, limits):
    """A Body closes holding 2x cap UNFLAGGED entries, every one for a goal it
    COMPLETED. After merge_wm the lane is at cap and the survivors are the
    NEWEST cap entries by _item_ts — the merge path does not consult completion
    status, so the OLDEST completed-goal entries are the ones lost. This is the
    measured loss g-115-13886 outcome 1 allows documenting; if a fix ever wires
    `protect` into merge_wm, this assertion must change consciously."""
    cap = limits["exp_capture"]
    n = 2 * cap
    body_lane = [entry(i, sorted(COMPLETED_GOALS)[i % len(COMPLETED_GOALS)])
                 for i in range(n)]
    reducer = {"slots": {"exp_capture": []}}
    body = {"slots": {"exp_capture": body_lane}}

    out = bmg.merge_wm(reducer, body)

    merged = out["slots"]["exp_capture"]
    assert len(merged) == cap, (
        f"merge left exp_capture at {len(merged)} against cap {cap}")
    survivor_ids = {e["goal_id"] for e in merged}
    survivor_ts = sorted(e["_item_ts"] for e in merged)
    # Newest-cap survivors: the last `cap` entries by _item_ts.
    newest = sorted(e["_item_ts"] for e in body_lane)[-cap:]
    assert survivor_ts == newest, (
        "survivors are not the newest-cap entries; the merge-side eviction "
        "policy changed and this pin (and the loss it documents) is stale")
    # And the completed-goal preference is ABSENT: some completed-goal entries
    # were popped even though the Body completed them (all of them here).
    popped = [e for e in body_lane if e not in merged]
    assert popped, "CONTROL FAILED: nothing was popped — lane was under cap"
    assert all(e["goal_id"] in COMPLETED_GOALS for e in popped), (
        "CONTROL FAILED: a popped entry was not for a completed goal")


def test_merge_path_passes_no_protect_so_the_documented_loss_holds(bmg):
    """Structural pin: the merge path must keep calling enforce_slot_limit
    WITHOUT `protect`. A future fix that adds protection to merge_wm has to
    rewrite this test too, which is the point: delivery semantics should not
    change silently (guard-742 twin-copy discipline, merge-side)."""
    src = (SCRIPTS / "body-merge.py").read_text(encoding="utf-8")
    body_fn = src.split("def merge_wm", 1)[1].split("\ndef ", 1)[0]
    assert "enforce_slot_limit" in body_fn, (
        "merge_wm no longer delegates cap enforcement to wm.py — "
        "test_body_merge_array_limits.py and this file are both stale")
    assert "protect=" not in body_fn, (
        "merge_wm now passes protect= to enforce_slot_limit; the completed-goal "
        "delivery preference is now a policy the merge enforces — rewrite the "
        "loss documentation in this file's docstring and the two tests below "
        "to pin the NEW behaviour instead (g-115-13886)")


# ── the archive half: victims are a record, not a delivery ───────────────────

def test_archive_emitter_records_every_victim_as_a_record_not_a_delivery(
        bmg, limits):
    """With archive_victim wired (), every popped completed-goal
    entry is archived BEFORE deletion — but the archive is a WAL nothing
    replays, so archiving changes where the loss is WRITTEN, not whether it
    happened. The lane still ends at cap with the same newest survivors."""
    cap = limits["exp_capture"]
    n = 2 * cap
    body_lane = [entry(i, sorted(COMPLETED_GOALS)[i % len(COMPLETED_GOALS)])
                 for i in range(n)]
    reducer = {"slots": {"exp_capture": []}}
    body = {"slots": {"exp_capture": body_lane}}
    archived: list[tuple[str, dict]] = []

    def _emit(slot, victim):
        archived.append((slot, victim))
        return True

    out = bmg.merge_wm(reducer, body, archive_victim=_emit)

    merged = out["slots"]["exp_capture"]
    assert len(merged) == cap
    assert len(archived) == cap, (
        f"{cap} entries popped, {len(archived)} archived — the archive-before-"
        "delete contract (g-115-9876) has a hole on this path")
    archived_ids = {id(v) for _, v in archived}
    merged_ids = {id(e) for e in merged}
    assert not (archived_ids & merged_ids), (
        "an entry was both archived as a victim and kept in the lane")
    # The eviction tally names the lane, so a reader can see the loss happened.
    ev = out.get("capture_evictions") or {}
    assert ev.get("exp_capture") == cap, (
        f"capture_evictions missing or wrong: {ev}")