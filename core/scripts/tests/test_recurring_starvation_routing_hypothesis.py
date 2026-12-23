"""The starvation Unblock names SINGLE-AGENT ROUTING first ().

WHAT WAS WRONG, and why a re-ordering is a real fix rather than cosmetics.
The description's LAST sentence used to read "If the goal is routed to a
specific agent, confirm that agent is live." Measured 2026-09-02, that check
answers YES in the case that actually occurs: g-353-04 stopped for 144h and
g-115-8602 for 9h while their owner (bravo) was alive and working the whole
time, both sitting at ranks 1097/1180 on its queue with recurring_urgency
already AT the urgency_max clamp — so no further waiting could ever raise
them — while every peer was excluded by block_reason=routed_to_agent. A reader
following the instruction confirmed liveness, ruled routing out, and went
looking for a defect that was not there. The detector then filed two HIGH
Unblock goals that no Body could act on either.

The liveness question is not merely low-yield, it is ANTI-correlated: a DORMANT
owner opens the selector's idle-reallocation escape, so some other Body picks
the goal up and it never reaches this detector. A recurring goal that is still
starving is therefore weak evidence its owner is AWAKE.

Both the promotion and the removal are pinned. Sweeping the old sentence in the
same change is the point (guard-1710) — leaving it in place would put a
retracted conclusion and its replacement in one paragraph.
"""

import importlib.util
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPT_DIR))

_spec = importlib.util.spec_from_file_location(
    "recurring_starvation_routing_hypothesis",
    str(SCRIPT_DIR / "recurring-starvation-check.py"),
)
rsc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rsc)


def _row(intended_agent="either", **over):
    """One starved row in the shape scan() emits (mirrors the dedup-key
    fixture, including `anchor` — guard-920: a fixture missing it exercises
    the None-anchor fallback while claiming production shape)."""
    row = {
        "goal_id": "g-353-04", "aspiration_id": "asp-001", "source": "world",
        "title": "Recurring: synthetic sweep", "age_hours": 150.0,
        "anchor_field": "lastAchievedAt", "anchor": "2026-08-01T00:00:00",
        "interval_hours": 24, "basis_hours": 30.0, "basis_reason": "interval",
        "ratio": 5.0, "declared_ratio": 6.25,
    }
    if intended_agent is not None:
        row["intended_agent"] = intended_agent
    row.update(over)
    return row


def _payload(monkeypatch, row):
    captured = {}
    monkeypatch.setattr(
        rsc._rt, "aspirations_add_goal",
        lambda asp_id, payload, source=None: (
            captured.update(payload) or {"id": "g-115-9001"}))
    rsc._file_unblock(row)
    return captured


def _pos(text, needle):
    i = text.find(needle)
    assert i >= 0, "missing %r in:\n%s" % (needle, text)
    return i


def test_routed_goal_names_routing_before_every_other_hypothesis(monkeypatch):
    body = _payload(monkeypatch, _row("bravo"))["description"]
    assert "intended_agent=bravo" in body
    assert "block_reason=routed_to_agent" in body
    # ORDERING IS THE FIX. Assert position, not presence: the retracted version
    # also "mentioned routing" — at the very end, after three other leads.
    routing = _pos(body, "SINGLE-AGENT ROUTING")
    for later in ("No blocker, no defer, no claim",
                  "Ask why it is not being selected"):
        assert routing < _pos(body, later), (
            "routing must precede %r; it is the most likely cause" % later)


def test_it_asks_about_the_owners_RANKING_not_the_owners_LIVENESS(monkeypatch):
    """The precise correction. "Is the owner alive?" returns YES in the case
    that actually happens, so it is worse than no instruction at all.
    """
    body = _payload(monkeypatch, _row("bravo"))["description"]
    assert "RANKING" in body and "NOT bravo's liveness" in body
    assert "confirm that agent is live" not in body, (
        "the retracted check must not survive anywhere in the artifact "
        "(guard-1710)")
    assert "1097/1180" in body, "the measurement that retracts it must travel"


def test_either_routed_goal_records_a_measured_negative(monkeypatch):
    """Not silence. A reader has to be able to tell "routing was checked and is
    not the cause" from "routing was never considered" — the two look identical
    when the paragraph is simply absent, and the second is what this whole
    change is about.
    """
    body = _payload(monkeypatch, _row("either"))["description"]
    assert "Routing is NOT the cause" in body
    assert "intended_agent=either" in body
    assert "SINGLE-AGENT ROUTING" not in body


def test_a_candidate_status_row_names_the_status_not_routing(monkeypatch):
    """: a goal at status=candidate is not selectable by ANYONE, so
    the either-branch's 'Routing is NOT the cause' is false. The detector must
    name status candidate as the cause instead. g-374-1102 sat at candidate for
    9 days and was read as merely unpicked."""
    body = _payload(monkeypatch, _row("either", status="candidate"))["description"]
    assert "STATUS CANDIDATE IS THE CAUSE" in body
    assert "no Body can select this goal" in body
    assert "status=candidate" in body
    # The false negative must NOT survive for a candidate row (guard-1710).
    # The affirmative routing-negative sentence is what must be absent; the
    # explanatory quote "filed 'Routing is NOT the cause'" is the measurement
    # narrative and is allowed to carry the phrase inside quotes.
    assert "Routing is NOT the cause: intended_agent=either" not in body
    assert "so every Body can select this goal" not in body
    # The remedy is promote-to-pending, not widen-routing.
    assert "promote the row to pending" in body
    # ORDERING: the status hypothesis precedes the 'no blocker' paragraph.
    status = _pos(body, "STATUS CANDIDATE IS THE CAUSE")
    for later in ("No blocker, no defer, no claim",
                  "Ask why it is not being selected"):
        assert status < _pos(body, later), (
            "the status hypothesis must precede %r" % later)


def test_a_non_candidate_either_row_still_records_the_routing_negative(monkeypatch):
    """The status check must not swallow the pre- negative for rows
    that are NOT candidates. A pending either-row keeps 'Routing is NOT the
    cause'."""
    for st in ("pending", "in-progress", None):
        body = _payload(monkeypatch, _row("either", status=st))["description"]
        assert "Routing is NOT the cause" in body, (
            "status=%r must keep the routing negative" % st)
        assert "STATUS CANDIDATE IS THE CAUSE" not in body


def test_absent_field_reports_a_gap_never_an_all_clear(monkeypatch):
    """Rows are hand-built by callers and tests, so the field can be missing.
    Degrading to "not routed" would manufacture a confident negative out of an
    absence — the exact class guard-2298 names.
    """
    body = _payload(monkeypatch, _row(intended_agent=None))["description"]
    assert "Routing was NOT measured" in body
    assert "Routing is NOT the cause" not in body
    assert "SINGLE-AGENT ROUTING" not in body


def test_lane_pinned_goal_routes_to_the_owner_and_forbids_widening(monkeypatch):
    """ (covers ; foxtrot's datum in , example
    g-353-179): a goal pinned `always-run:<agent>` must NOT get the widen
    remedy. Widening a per-agent copy that is pinned on purpose cannot help,
    and ten Unblocks filed that remedy for g-353-179 each ended in a
    claim-by-name handoff to the owner instead of examining the real stall
    (lane_pin_refused at the claim gate, or the owner's ranking).
    """
    body = _payload(monkeypatch, _row(
        "foxtrot", dispatch_lane="always-run:foxtrot"))["description"]
    assert "LANE-PINNED ROUTING" in body
    assert "dispatch_lane=always-run:foxtrot" in body
    assert "pinned to foxtrot" in body
    # The remedy the whole goal exists to retract must not survive anywhere
    # in the artifact for a pinned row (guard-1710 posture).
    assert "Remedy: widen to intended_agent=either" not in body
    # The real stall must be named, and the ranking-not-liveness check kept.
    assert "lane_pin_refused" in body
    assert "RANKING" in body and "NOT foxtrot's liveness" in body
    # ORDERING: the pin hypothesis is the first thing the reader meets.
    routing = _pos(body, "LANE-PINNED ROUTING")
    for later in ("No blocker, no defer, no claim",
                  "Ask why it is not being selected"):
        assert routing < _pos(body, later), (
            "lane-pinned routing must precede %r" % later)


def test_lane_pinned_branch_wins_even_when_intended_agent_is_either(monkeypatch):
    """The pin outranks the routing field: a pinned goal whose intended_agent
    happens to read 'either' is still pinned, and still gets the pin branch,
    never the 'routing is NOT the cause' negative.
    """
    body = _payload(monkeypatch, _row(
        "either", dispatch_lane="always-run:foxtrot"))["description"]
    assert "LANE-PINNED ROUTING" in body
    assert "Routing is NOT the cause" not in body


def test_unpinned_lane_values_fall_through_to_the_existing_branches(monkeypatch):
    """Bare "always-run" is lane-eligible for ANY agent, so it is not a pin:
    the row keeps the pre-g-115-15110 specific-agent remedy. A malformed or
    owner-less "always-run:" degrades the same way — never to a confident pin
    claim about a value nobody supplied (same discipline as basis_note).
    """
    for lane in ("always-run", "always-run:", None):
        body = _payload(monkeypatch, _row(
            "bravo", dispatch_lane=lane))["description"]
        assert "LANE-PINNED ROUTING" not in body
        assert "Remedy: widen to intended_agent=either" in body, (
            "dispatch_lane=%r must degrade to the specific-agent branch" % lane)


def test_lane_pinned_row_still_names_routing_first_and_keys_by_anchor(monkeypatch):
    """The two structural properties the existing suite pins for the
    specific-agent branch hold for the pin branch too: routing is the first
    hypothesis, and the dedup key is built from goal_id/source/anchor only —
    a new row field must not re-key anything (rb-3879).
    """
    row = _row("foxtrot", dispatch_lane="always-run:foxtrot")
    payload = _payload(monkeypatch, row)
    assert payload["origin_signal"] == rsc._origin_signal(
        row["goal_id"], row["source"], anchor=row.get("anchor"),
        cadence=rsc._cadence_token(row))


def test_dedup_key_is_unaffected_by_the_description_change(monkeypatch):
    """The key is built from goal_id/source/anchor (+ cadence digest,
    g-115-15745), never the body. Pinned because a description edit that
    silently re-keyed the Unblock would make the sweep re-file every run
    (rb-3879).
    """
    row = _row("bravo")
    payload = _payload(monkeypatch, row)
    assert payload["origin_signal"] == rsc._origin_signal(
        row["goal_id"], row["source"], anchor=row.get("anchor"),
        cadence=rsc._cadence_token(row))
