"""Tests for stalled-goal-ratchet — the class-agnostic non-executability clock.

The module exists because every OTHER clock in the fleet ages on a field that
re-blocking re-stamps, so a goal re-deferred every few days is permanently
young to every sweep. Two tests are load-bearing and the rest support them:

  * `test_rewriting_the_defer_reason_cannot_reset_the_clock` — the AGE cannot
    be laundered (MAX over clocks, not most-recent).
  * `test_relabelling_as_human_blocked_moves_debt_it_does_not_delete_it` — the
    BUCKET cannot be laundered either (second ratchet key).

If either ever passes trivially, this module has become another age check and
should be deleted rather than kept.

Fixtures use REAL shapes measured off the live corpus on 2026-09-04 (129
deferred goals; 20 status=blocked of which 4 carried a null `blocked_since`
with `blocked_by=[]`), not invented ones — the null-clock bucket in particular
was found by measurement and would not have been guessed.

NOTE ON THE SECOND ARGUMENT. It is `blocked_ids` — the set the SELECTOR calls
blocked — not the set it offered. The first draft of this module used the
complement of the scored set and was wrong by 66 goals; the test
`test_a_merely_unselected_healthy_goal_is_not_counted` pins that specific
error, because the naive predicate looks correct in every other test here.

The pure core takes `now` and `blocked_ids` as arguments, so every test here
pins time exactly and touches no store, no daemon and no baseline file.
"""

import datetime as dt
import importlib.util
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

_spec = importlib.util.spec_from_file_location(
    "_stalled_goal_ratchet", SCRIPTS / "stalled-goal-ratchet.py")
sgr = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sgr)

import _pending_question_goal as pqg  # noqa: E402  the one place that knows a question goal's shape

NOW = dt.datetime(2026, 9, 4, 13, 0, 0)


def _iso(days_ago):
    return (NOW - dt.timedelta(days=days_ago)).isoformat(timespec="seconds")


def _goal(gid, **kw):
    g = {"id": gid, "status": "pending", "title": "t", "_source": "world"}
    g.update(kw)
    return g


def _ids(*goals):
    """The blocked-id set for these goals — the common case in these tests."""
    return {g.get("id") or g.get("goal_id") for g in goals}


# ══════════════════════════ THE ANTI-LAUNDERING PROPERTIES ════════════════

def test_rewriting_the_defer_reason_cannot_reset_the_clock():
    """THE FIRST REASON THIS MODULE EXISTS.

    `cmd_update_goal` re-stamps `defer_reason_set_at` on every new
    defer_reason, so a goal re-deferred every few days reads as fresh to every
    existing sweep — with nobody lying, since each individual defer really is
    new. `blocked_since` is written once and not re-stamped.

    Taking the MAX over clocks means the durable one still wins, so the
    measured stall does not shorten when the reason is rewritten. If this test
    fails, re-defers buy unlimited time and the metric is worthless.
    """
    laundered = _goal("g-1",
                      blocked_since=_iso(30),        # durable, set once
                      defer_reason_set_at=_iso(1),   # re-stamped an hour ago
                      defer_reason="precondition_unmet: freshly reworded")
    age, basis = sgr.stall_age_days(laundered, NOW)
    assert round(age) == 30, f"clock was reset by the rewrite: {age}d via {basis}"
    assert basis == "blocked_since"
    assert sgr.classify(laundered, _ids(laundered), NOW) == "stalled"


def test_a_restatement_cannot_reset_a_sticky_first_defer_stamp():
    """ — THE THIRD REASON THIS MODULE EXISTS.

    The first property above needed a durable sibling (`blocked_since`) to win.
    12 of the 23 counted rows on 2026-11-08 had NO `blocked_since`: their only
    clock was `defer_reason_set_at`, and that field re-stamps on every defer
    write. A re-affirmation sweep or a guard-7853 reason rewrite therefore reset
    those rows to ~0 days and dropped them out of `drift_total` with the block
    unchanged.

    `defer_first_set_at` — stamped once by both writer doors, cleared only when
    the defer clears — is now consulted, so on a row whose `defer_reason_set_at`
    was just re-stamped the OLDER clock still wins. If this test fails, the
    restate hole is open again.
    """
    restated = _goal("g-1f",
                     defer_first_set_at=_iso(30),    # sticky, written once
                     defer_reason_set_at=_iso(1),   # re-stamped by a re-affirmation
                     defer_reason="precondition_unmet: re-affirmed today")
    age, basis = sgr.stall_age_days(restated, NOW)
    assert round(age) == 30, f"restatement reset the clock: {age}d via {basis}"
    assert basis == "defer_first_set_at"
    assert sgr.classify(restated, _ids(restated), NOW) == "stalled"
    # And the row stays counted: the census, not just the bucket.
    c = sgr.census([restated], _ids(restated), NOW)
    assert c["drift_total"] == 1
    assert c["rows"]["stalled"][0]["goal_id"] == "g-1f"


def test_relabelling_as_human_blocked_moves_debt_it_does_not_delete_it():
    """THE SECOND REASON THIS MODULE EXISTS.

    `human_blocked:` is excluded from `stalled_goals` for a good reason (no
    agent can clear it, so counting it would create an unratchetable floor).
    That exclusion is itself a laundering vector: rewrite the prefix and the
    goal leaves the drift count for free.

    The second baseline key closes it. Relabelling must MOVE the debt — one
    counter down, the other up — never reduce the total.
    """
    before = _goal("g-launder", blocked_since=_iso(30),
                   defer_reason="precondition_unmet: waiting on something")
    c1 = sgr.census([before], _ids(before), NOW)
    assert (c1["drift_total"], c1["human_blocked_total"]) == (1, 0)

    after = dict(before, defer_reason="human_blocked: owner will do it")
    c2 = sgr.census([after], _ids(after), NOW)
    assert (c2["drift_total"], c2["human_blocked_total"]) == (0, 1)

    def total(c):
        return c["drift_total"] + c["human_blocked_total"]

    assert total(c1) == total(c2) == 1, "relabelling erased debt"


def test_a_genuinely_new_block_is_young_even_with_an_old_sibling_field_absent():
    """The mirror case — the property must not make everything look stalled.
    A goal blocked for the first time yesterday is YOUNG, and stays young."""
    fresh = _goal("g-2", defer_reason_set_at=_iso(1),
                  defer_reason="precondition_unmet: waiting on a build")
    assert sgr.classify(fresh, _ids(fresh), NOW) == "young"


def test_max_not_most_recent_regardless_of_field_order():
    """Order-independence: the oldest clock wins whichever field carries it.
    A future edit that reorders STALL_CLOCK_FIELDS must not change the answer.
    """
    a = _goal("g-3", blocked_since=_iso(2), defer_reason_set_at=_iso(20))
    b = _goal("g-4", blocked_since=_iso(20), defer_reason_set_at=_iso(2))
    assert round(sgr.stall_age_days(a, NOW)[0]) == 20
    assert round(sgr.stall_age_days(b, NOW)[0]) == 20


# ═══════════════════════════ THE POPULATION ═══════════════════════════════

def test_a_merely_unselected_healthy_goal_is_not_counted():
    """PINS THE 66-GOAL ERROR. This module's first predicate was "non-terminal
    and absent from the scored set", which put 423 goals in the drift bucket —
    66 of them healthy recurring goals like "Check agent email inbox", simply
    not due yet. The scored set is ONE agent's vantage and legitimately omits
    claimed, cross-routed and not-yet-due work.

    The selector's own `blocked[]` is the population owner, so a goal it does
    NOT call blocked is executable no matter how old its stamps are. Without
    this test the naive predicate passes every other test in this file.
    """
    recurring = _goal("g-115-01", title="Check agent email inbox",
                      recurring=True,
                      blocked_since=_iso(60),        # ancient leftover stamp
                      defer_reason_set_at=_iso(60))
    assert sgr.classify(recurring, set(), NOW) == "executable"
    c = sgr.census([recurring], set(), NOW)
    assert c["drift_total"] == 0 and c["breakdown"]["executable"] == 1


def test_blocked_goals_are_counted_however_the_id_field_is_spelled():
    """Rows arrive keyed `id` from the store and `goal_id` from query
    projections. Missing the alias makes `gid` None, which is never in
    blocked_ids — so a genuinely stalled goal would silently read `executable`
    and UNDER-count. That is the dangerous direction for this metric.
    """
    g = {"goal_id": "g-11", "status": "pending", "blocked_since": _iso(30)}
    assert sgr.classify(g, {"g-11"}, NOW) == "stalled"


def test_terminal_wins_over_blocked_membership():
    """A closed goal is done, not stuck — even if the selector's blocked list
    still names it (the two lists are read at slightly different moments)."""
    for st in ("completed", "skipped", "expired", "archived", "superseded"):
        g = _goal("g-9", status=st, blocked_since=_iso(99))
        assert sgr.classify(g, {"g-9"}, NOW) == "terminal", st


# ═══════════════════════════════ no_clock ═════════════════════════════════

def test_status_blocked_with_null_clock_is_no_clock_at_any_age():
    """MEASURED SHAPE: 4 of 20 status=blocked goals carried blocked_since=None
    with blocked_by=[] (g-250-124, g-115-3578, g-306-406, g-350-10).

    No age-based escape anywhere can fire on these — goal-selector's own
    comment on the dependency path calls the null case "fail-closed".
    """
    g = _goal("g-250-124", status="blocked", blocked_since=None, blocked_by=[],
              defer_reason="precondition_unmet: something")
    assert sgr.classify(g, _ids(g), NOW) == "no_clock"


def test_no_clock_is_reported_but_not_counted():
    """357 of 499 blocked goals have no usable timestamp, because a goal
    blocked by an unmet `blocked_by` while `status` stays `pending` never
    receives `blocked_since`. Their stall duration is UNKNOWN, not long —
    folding them into a measured 22 would swamp the signal 16:1.

    So they ride in `breakdown` as a COVERAGE figure and are excluded from the
    ratchet. Visible, not counted.
    """
    g = _goal("g-5", status="blocked")
    c = sgr.census([g], _ids(g), NOW)
    assert c["breakdown"]["no_clock"] == 1, "the blind spot must stay visible"
    assert c["drift_total"] == 0, "an unmeasurable goal must not inflate drift"


# ═════════════ the unclocked remainder is named by the selector's reason ═════════════
#  / guard-6445. blocked[] answers "cannot run FOR THIS CALLER", so most
# unclocked goals were never blocked in the sense a clock measures.

def test_unclocked_runner_relative_goal_is_named_not_filed_as_a_coverage_gap():
    """Routed to a peer, lane-pinned elsewhere, or fresh-session-gated: a property of
    the CALLER. Measured 2026-10-02: 442 of the 578 no_clock goals were routed."""
    g = _goal("g-r", intended_agent="bravo")
    for reason in ("routed_to_agent", "not_my_lane", "fresh_session_only"):
        assert sgr.classify(g, {"g-r": reason}, NOW) == "runner_relative", reason


def test_unclocked_candidate_is_named_candidate():
    """A candidate is not an active goal yet (grooming promotes it): not a stall."""
    g = _goal("g-c", status="candidate")
    assert sgr.classify(g, {"g-c": "candidate_tier"}, NOW) == "candidate"


def test_intrinsic_reasons_without_a_clock_stay_no_clock():
    """The residue the name is FOR: blocked for a reason true for everyone, age unknown."""
    g = _goal("g-i")
    for reason in ("explicit_status", "infrastructure", "dependency", "deferred",
                   "precondition_unmet"):
        assert sgr.classify(g, {"g-i": reason}, NOW) == "no_clock", reason


# ═════════════ a wait with a KNOWN END is `scheduled`, not an unknown age ═════════════
# . A goal blocked only by a future-dated gate has no block event to stamp,
# and its end is already on the record. Measured 2026-10-03: 26 of the 54 unclocked.

def _later(days):
    return (NOW + dt.timedelta(days=days)).isoformat(timespec="seconds")


def test_an_unclocked_hypothesis_gate_goal_is_scheduled():
    """goal-selector.py emits hypothesis_gate only while now < resolves_no_earlier_than,
    so the reason alone proves the end is ahead. Measured 2026-10-03: 21 of 21 had it."""
    g = _goal("g-h", resolves_no_earlier_than=_later(9))
    assert sgr.classify(g, {"g-h": "hypothesis_gate"}, NOW) == "scheduled"


def test_a_deferred_goal_is_scheduled_only_while_its_own_date_is_ahead():
    """`deferred` has several doors (a defer_reason, a handoff, a never-expiring prefix,
    a dated deferred_until) and only the last is dated, so the goal's own field decides
    (guard-6861): a door that leaves no date must stay no_clock."""
    reasons = {"g-d": "deferred"}
    assert sgr.classify(_goal("g-d", deferred_until=_later(3)), reasons, NOW) == "scheduled"
    assert sgr.classify(_goal("g-d", deferred_until=_iso(3)), reasons, NOW) == "no_clock"   # passed
    assert sgr.classify(_goal("g-d"), reasons, NOW) == "no_clock"                           # no date
    assert sgr.classify(_goal("g-d", deferred_until="soon"), reasons, NOW) == "no_clock"    # unparseable
    assert sgr.classify(_goal("g-d", defer_reason="handoff: x"), reasons, NOW) == "no_clock"


def test_a_future_date_does_not_make_another_reason_scheduled():
    """The date is read for `deferred` alone: a goal blocked for another reason that happens
    to carry a future deferred_until is not scheduled by it."""
    g = _goal("g-p", deferred_until=_later(3))
    for reason in ("precondition_unmet", "explicit_status", "dependency", "infrastructure"):
        assert sgr.classify(g, {"g-p": reason}, NOW) == "no_clock", reason


def test_a_clocked_goal_is_aged_even_when_a_date_is_ahead():
    """ANTI-LAUNDERING again: the clock is tested first, so a future date cannot lift a
    stall out of stalled_goals."""
    dated = _goal("g-o", blocked_since=_iso(30), deferred_until=_later(3))
    assert sgr.classify(dated, {"g-o": "deferred"}, NOW) == "stalled"
    gated = _goal("g-o2", blocked_since=_iso(30))
    assert sgr.classify(gated, {"g-o2": "hypothesis_gate"}, NOW) == "stalled"


def test_scheduled_moves_no_baseline_key():
    """Differential on one corpus: a plain id set (the old call shape) and the reason
    mapping give the same drift_total, human_blocked_total and stalled rows. Only
    unclocked rows leave no_clock, and the buckets still partition the population."""
    goals = [
        _goal("s1", blocked_since=_iso(30)),                      # stalled
        _goal("h1", defer_reason="human_blocked: x"),             # human_blocked
        _goal("a1", resolves_no_earlier_than=_later(9)),          # scheduled (hypothesis)
        _goal("a2", deferred_until=_later(2)),                    # scheduled (deferred)
        _goal("n1"),                                              # no clock, a probe
        _goal("n2", deferred_until=_iso(1)),                      # no clock, the date has passed
    ]
    reasons = {"s1": "deferred", "h1": "deferred", "a1": "hypothesis_gate",
               "a2": "deferred", "n1": "precondition_unmet", "n2": "deferred"}
    old = sgr.census(goals, set(reasons), NOW)
    new = sgr.census(goals, reasons, NOW)
    assert new["drift_total"] == old["drift_total"] == 1
    assert new["human_blocked_total"] == old["human_blocked_total"] == 1
    assert new["rows"]["stalled"] == old["rows"]["stalled"]
    assert old["breakdown"]["no_clock"] == 4
    assert new["breakdown"] == dict(old["breakdown"], no_clock=2, scheduled=2)
    assert sum(new["breakdown"].values()) == new["scanned"] == len(goals)


def test_scheduled_reasons_are_pinned_and_match_what_the_selector_emits():
    """Stated literally so shrinking the constant fails here. Drift guard: the reason is
    matched by string and the date fields by name, so a rename in goal-selector.py would
    send every scheduled goal back into no_clock."""
    assert set(sgr.SCHEDULED_REASONS) == {"hypothesis_gate"}
    src = (SCRIPTS / "goal-selector.py").read_text(encoding="utf-8")
    assert 'entry["block_reason"] = "hypothesis_gate"' in src
    assert 'rne = goal.get("resolves_no_earlier_than")' in src
    assert 'deferred = goal.get("deferred_until")' in src


def test_an_unknown_or_absent_reason_falls_back_to_no_clock():
    """A selector that grows a new reason must not make an unclocked goal vanish: the
    fallback is the pre-existing reported-not-counted bucket."""
    g = _goal("g-u")
    assert sgr.classify(g, {"g-u": "a_reason_added_later"}, NOW) == "no_clock"
    assert sgr.classify(g, {"g-u": None}, NOW) == "no_clock"
    assert sgr.classify(g, _ids(g), NOW) == "no_clock"   # a plain id set carries no reasons


def test_a_clocked_goal_is_aged_whatever_its_reason():
    """ANTI-LAUNDERING: routing a stalled goal to a peer must not lift it out of
    stalled_goals. Only the UNMEASURED remainder is renamed."""
    old = _goal("g-old", blocked_since=_iso(30))
    new = _goal("g-new", blocked_since=_iso(2))
    for reason in ("routed_to_agent", "not_my_lane", "fresh_session_only", "candidate_tier"):
        assert sgr.classify(old, {"g-old": reason}, NOW) == "stalled", reason
        assert sgr.classify(new, {"g-new": reason}, NOW) == "young", reason


def test_the_split_moves_no_baseline_key():
    """Differential on one corpus: a plain id set (the old call shape) and the reason
    mapping give the same drift_total, human_blocked_total and stalled rows. Only
    unclocked rows leave no_clock, and the buckets still partition the population."""
    goals = [
        _goal("s1", blocked_since=_iso(30)),                           # stalled
        _goal("s2", blocked_since=_iso(30), intended_agent="bravo"),   # stalled AND routed
        _goal("y1", defer_reason_set_at=_iso(3)),                      # young
        _goal("h1", defer_reason="human_blocked: x"),                  # human_blocked
        _goal("n1"), _goal("n2"), _goal("n3"), _goal("n4"), _goal("n5"),   # no clock
        _goal("x1", status="completed"),                               # terminal
        _goal("e1"),                                                   # executable
    ]
    reasons = {"s1": "deferred", "s2": "routed_to_agent", "y1": "deferred",
               "h1": "deferred", "n1": "routed_to_agent", "n2": "not_my_lane",
               "n3": "candidate_tier", "n4": "precondition_unmet", "n5": "a_new_reason"}
    old = sgr.census(goals, set(reasons), NOW)
    new = sgr.census(goals, reasons, NOW)
    assert new["drift_total"] == old["drift_total"] == 2
    assert new["human_blocked_total"] == old["human_blocked_total"] == 1
    assert new["rows"]["stalled"] == old["rows"]["stalled"]
    assert old["breakdown"]["no_clock"] == 5
    assert new["breakdown"] == dict(old["breakdown"], no_clock=2, runner_relative=2,
                                    candidate=1)
    assert sum(new["breakdown"].values()) == new["scanned"] == len(goals)


def test_reason_sets_are_pinned_and_match_what_the_selector_emits():
    """The sets are guard-6445's, stated literally so shrinking the constant fails here
    and not silently in the loops above. Drift guard: the names are matched by string,
    so a rename in goal-selector.py would send every runner-relative goal back into
    no_clock."""
    assert set(sgr.RUNNER_RELATIVE_REASONS) == {"routed_to_agent", "not_my_lane",
                                                "fresh_session_only"}
    assert set(sgr.NOT_ACTIVE_REASONS) == {"candidate_tier"}
    src = (SCRIPTS / "goal-selector.py").read_text(encoding="utf-8")
    for name in sgr.RUNNER_RELATIVE_REASONS + sgr.NOT_ACTIVE_REASONS:
        assert 'entry["block_reason"] = "%s"' % name in src, name


class _Proc:
    def __init__(self, stdout):
        self.stdout = stdout


def test_blocked_ids_returns_each_rows_block_reason(monkeypatch):
    """The only place the reasons enter: the selector's rows, whichever id spelling."""
    payload = ('{"blocked_goals": [{"goal_id": "a", "block_reason": "routed_to_agent"},'
               ' {"id": "b"}, "junk"]}')
    monkeypatch.setattr(sgr.subprocess, "run", lambda *a, **k: _Proc(payload))
    assert sgr._blocked_ids() == {"a": "routed_to_agent", "b": None}


def test_blocked_ids_on_unparseable_output_is_empty(monkeypatch):
    """Empty is the probe-failure signal main() refuses to seed a baseline from."""
    monkeypatch.setattr(sgr.subprocess, "run", lambda *a, **k: _Proc("not json"))
    assert sgr._blocked_ids() == {}


def test_summary_names_the_split_and_keeps_it_out_of_the_denominator(monkeypatch, capsys):
    """The headline is what readers quote. guard-6445: runner-relative and candidate
    goals are not stuck work, so "of N blocked" must not count them, and the bracket
    must name them so the figure cannot be mistaken for the raw selector count."""
    def real(days_ago):                  # main() ages against the real clock
        return (dt.datetime.now() - dt.timedelta(days=days_ago)).isoformat(timespec="seconds")
    goals = [_goal("s1", blocked_since=real(30)), _goal("y1", blocked_since=real(2)),
             _goal("n1"), _goal("r1"), _goal("r2"), _goal("c1", status="candidate")]
    reasons = {"s1": "deferred", "y1": "deferred", "n1": "precondition_unmet",
               "r1": "routed_to_agent", "r2": "not_my_lane", "c1": "candidate_tier"}
    monkeypatch.setattr(sgr, "_load_population", lambda: goals)
    monkeypatch.setattr(sgr, "_blocked_ids", lambda: reasons)
    assert sgr.main(["--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "stalled_goals=1 (blocked >14d, of 3 blocked)" in out
    assert "[not counted: no_clock=1, young=1, runner_relative=2, candidate=1, scheduled=0]" in out
    assert "scanned=6" in out


def test_summary_names_scheduled_in_the_bracket_and_keeps_it_out_of_the_denominator(
        monkeypatch, capsys):
    """: a goal waiting on a known date is not stuck work either, so "of N
    blocked" must not count it, and the bracket must name it."""
    def real(days_ago):
        return (dt.datetime.now() - dt.timedelta(days=days_ago)).isoformat(timespec="seconds")
    ahead = (dt.datetime.now() + dt.timedelta(days=3)).isoformat(timespec="seconds")
    goals = [_goal("s1", blocked_since=real(30)), _goal("n1"), _goal("h1"),
             _goal("d1", deferred_until=ahead)]
    reasons = {"s1": "deferred", "n1": "precondition_unmet", "h1": "hypothesis_gate",
               "d1": "deferred"}
    monkeypatch.setattr(sgr, "_load_population", lambda: goals)
    monkeypatch.setattr(sgr, "_blocked_ids", lambda: reasons)
    assert sgr.main(["--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "stalled_goals=1 (blocked >14d, of 2 blocked)" in out
    assert "[not counted: no_clock=1, young=0, runner_relative=0, candidate=0, scheduled=2]" in out
    assert "scanned=4" in out


def test_unparseable_timestamp_is_no_clock_not_a_crash():
    """A corrupt stamp must degrade to the honest bucket, never raise — this
    runs over a live store where a hand-edited field is always possible."""
    for bad in ("not-a-date", "", None, 12345, "2026-13-45T99:99:99"):
        g = _goal("g-6", blocked_since=bad)
        assert sgr.classify(g, {"g-6"}, NOW) == "no_clock"


# ══════════════════════════ the human_blocked key ═════════════════════════

def test_human_blocked_is_split_out_not_swallowed():
    """It must leave `stalled_goals` (no agent can clear it, so counting it
    there creates a floor the fleet cannot ratchet down) AND land in its own
    counter (or the exclusion becomes the laundering vector)."""
    g = _goal("g-7", defer_reason="human_blocked: waiting on the owner",
              defer_reason_set_at=_iso(40))
    assert sgr.classify(g, _ids(g), NOW) == "human_blocked"
    c = sgr.census([g], _ids(g), NOW)
    assert c["drift_total"] == 0, "human_blocked must not inflate the ratchet"
    assert c["human_blocked_total"] == 1, "...but must ratchet on its own key"
    assert c["breakdown"]["human_blocked"] == 1


def test_human_blocked_prefix_is_case_and_whitespace_tolerant():
    """LLM-authored defers drift casing and leading space across rewrites —
    the same reason defer_classifier matches its prefixes case-insensitively."""
    for text in ("human_blocked: x", "HUMAN_BLOCKED: x", "  Human_Blocked: x"):
        g = _goal("g-8", defer_reason=text, blocked_since=_iso(40))
        assert sgr.classify(g, {"g-8"}, NOW) == "human_blocked", text


def test_human_blocked_only_applies_to_blocked_goals():
    """An executable goal carrying a stale human_blocked: string is not the
    operator's queue depth — it is a goal the selector is offering."""
    g = _goal("g-hb-live", defer_reason="human_blocked: stale text")
    assert sgr.classify(g, set(), NOW) == "executable"
    assert sgr.census([g], set(), NOW)["human_blocked_total"] == 0


# ═══════════ owner questions: counted apart, never dropped () ═══════════
#
# Written BEFORE the change, as the goal asked: the anti-laundering argument for the
# partition IS these tests, and each of the first three fails on a single-bucket module.
# The decision they pin: a question goal leaves the keyed `human_blocked` count and is
# reported as its own figure with NO baseline key, and every `human_blocked:` goal lands in
# exactly one of the two. Why no key: the module docstring, "OWNER QUESTIONS".

def _question(gid, **kw):
    """A goal as pending-questions-add.sh files it: the writer-stamped origin_signal AND
    description marker (pqg.is_question_goal wants both) and the human_blocked defer. It
    carries NO stall clock field at all (measured on the live corpus: created_at only)."""
    g = _goal(gid, title="Question: x",
              origin_signal=pqg.ORIGIN_PREFIX + gid,
              description="QUESTION: x\n\nCONTEXT: y\n\n(%s)" % pqg.DESCRIPTION_MARKER,
              defer_reason="human_blocked: waiting on the owner's answer",
              created_at=_iso(5))
    g.update(kw)
    return g


def test_a_question_goal_is_counted_apart_and_never_dropped():
    """CONSERVATION, the property that makes the exemption safe to grant.

    Every `human_blocked:` goal lands in exactly one visible figure. The pair sums to what
    the single pre-split key counted, so splitting questions out cannot lower the total.
    """
    plain = _goal("w1", defer_reason="human_blocked: waiting on counsel",
                  defer_reason_set_at=_iso(20))
    goals = [plain, _question("q1"), _question("q2")]
    c = sgr.census(goals, _ids(*goals), NOW)
    assert (c["human_blocked_total"], c["owner_questions_total"]) == (1, 2)
    assert c["breakdown"]["human_blocked"] == 1 and c["breakdown"]["owner_question"] == 2
    assert c["human_blocked_total"] + c["owner_questions_total"] == 3, "a question vanished"
    assert sum(c["breakdown"].values()) == c["scanned"] == 3
    assert c["drift_total"] == 0, "neither figure may inflate stalled_goals"
    assert {r["goal_id"] for r in c["rows"]["owner_question"]} == {"q1", "q2"}
    assert {r["goal_id"] for r in c["rows"]["human_blocked"]} == {"w1"}


def test_relabelling_a_stalled_goal_as_a_question_stays_on_the_keyed_figure():
    """THE RELABEL CHECK for the exemption. A question's identity is two registered goal
    fields (origin_signal, description) that an update can rewrite after filing, so identity
    alone must not earn the carve-out: the goal must also carry NO stall clock. A stalled
    goal keeps the clock it earned and a sanctioned defer write stamps a fresh one, so the
    relabel moves debt between two KEYED counters, exactly as before questions were goals.
    (An earlier draft let the forged goal land in the unkeyed question figure, which is a
    way out of every ratchet; this test is what pins the difference.)"""
    before = _goal("g-launder", blocked_since=_iso(30),
                   defer_reason="precondition_unmet: waiting on something")
    forged = dict(before, defer_reason="human_blocked: waiting on the owner's answer",
                  defer_reason_set_at=_iso(0),     # what cmd_update_goal stamps on any defer write
                  origin_signal=pqg.ORIGIN_PREFIX + "x",
                  description="d (%s)" % pqg.DESCRIPTION_MARKER)
    c1 = sgr.census([before], _ids(before), NOW)
    c2 = sgr.census([forged], _ids(forged), NOW)
    assert (c1["drift_total"], c1["human_blocked_total"]) == (1, 0)
    assert (c2["drift_total"], c2["human_blocked_total"], c2["owner_questions_total"]) == (0, 1, 0)

    # A goal with no earlier clock gets one from the defer UPDATE itself, so it lands on the
    # key too: no UPDATE sequence ends unclocked. A goal CREATED with the exempt shape stays
    # unclocked (the filer hands defer_reason to the create path, which stamps none): that is
    # the documented residual, visible as owner_questions_open.
    bare = _goal("g-bare", defer_reason="human_blocked: x", defer_reason_set_at=_iso(0),
                 origin_signal=pqg.ORIGIN_PREFIX + "y",
                 description="d (%s)" % pqg.DESCRIPTION_MARKER)
    assert sgr.classify(bare, _ids(bare), NOW) == "human_blocked"


def test_a_question_carrying_a_stall_clock_stays_on_the_keyed_figure():
    """The carve-out is for a question nobody has deferred or blocked since it was filed.
    Any one of the three clock fields disqualifies it, however recent. That is the safe
    direction, and it is loud: a filer that started stamping would move every question onto
    the key at once and `owner_questions_open` would read 0."""
    for field in sgr.STALL_CLOCK_FIELDS:
        q = _question("q-" + field, **{field: _iso(1)})
        assert sgr.classify(q, _ids(q), NOW) == "human_blocked", field
    clean = _question("q-clean")
    assert sgr.classify(clean, _ids(clean), NOW) == "owner_question"


def test_a_plain_human_blocked_goal_still_counts_on_the_keyed_figure():
    """The other half of the relabel check: the carve-out is for QUESTIONS, not for the
    prefix. A non-question `human_blocked:` goal, however it was reworded, still counts."""
    for text in ("human_blocked: waiting on counsel", "HUMAN_BLOCKED: x"):
        g = _goal("w", defer_reason=text, blocked_since=_iso(40))
        c = sgr.census([g], _ids(g), NOW)
        assert (c["human_blocked_total"], c["owner_questions_total"]) == (1, 0), text


def test_quoting_the_origin_without_the_writers_marker_is_not_a_question():
    """pqg.is_question_goal wants BOTH fields. A follow-up goal that shares a question's
    origin_signal (the all-blocked scan files one) is work parked behind a person, and a
    description that merely carries the marker has no origin: neither earns the carve-out."""
    follow_up = _goal("f1", origin_signal=pqg.ORIGIN_PREFIX + "x",
                      description="Investigate the stale question",
                      defer_reason="human_blocked: waiting on counsel")
    marker_only = _goal("m1", description="d (%s)" % pqg.DESCRIPTION_MARKER,
                        defer_reason="human_blocked: x")
    for g in (follow_up, marker_only):
        assert sgr.classify(g, _ids(g), NOW) == "human_blocked", g["id"]


def test_a_question_that_is_not_human_blocked_is_aged_like_any_goal():
    """Being a question buys nothing outside the prefix: the exemption belongs to the
    `human_blocked:` defer and the partition only splits it. Any other block ages."""
    q = _question("q-old", defer_reason="precondition_unmet: waiting on a dependency",
                  blocked_since=_iso(30))
    assert sgr.classify(q, _ids(q), NOW) == "stalled"


def test_an_unclocked_question_that_is_not_human_blocked_reads_its_block_reason():
    """The unclocked case of the sentence above: with no stall clock the block reason names the
    bucket, as it does for any goal. Widening the `human_blocked:` branch to take an unclocked
    question in would label it `owner_question` instead."""
    q = _question("q-bare", defer_reason="precondition_unmet: waiting on a dependency")
    assert sgr.classify(q, {"q-bare": "precondition_unmet"}, NOW) == "no_clock"
    assert sgr.classify(q, {"q-bare": "routed_to_agent"}, NOW) == "runner_relative"


def test_a_closed_or_unblocked_question_is_not_counted():
    assert sgr.classify(_question("q-done", status="completed"), {"q-done"}, NOW) == "terminal"
    assert sgr.classify(_question("q-live"), set(), NOW) == "executable"


def test_the_human_blocked_key_is_a_new_generation_and_the_old_name_is_not_reused():
    """Series break. The old key's stored floor (9) predates question goals and cannot be
    raised (the cross-box merge keeps the MIN), and both populations sit above it, so it
    was pinned REGRESSED, which also made a relabel's rise unreadable. The sanctioned
    exit is a NEW key (audit-baselines.md, Correcting a baseline). Reusing the old name
    would reattach the dead floor, so the name is pinned here."""
    assert sgr.HUMAN_METRIC_KEY == "human_blocked_work_goals"
    assert sgr.HUMAN_METRIC_KEY != "human_blocked_goals"
    assert not hasattr(sgr, "QUESTION_METRIC_KEY"), "questions are reported, never ratcheted"


def test_main_seeds_the_new_key_leaves_the_old_one_alone_and_reads_stable_second(
        tmp_path, monkeypatch, capsys):
    """The proof of repair is the SECOND run saying STABLE, not the first saying SEEDED
    (rb-7390). The old key is history: not read, not written. Questions get no key."""
    import yaml
    import _paths
    monkeypatch.setattr(_paths, "META_DIR", tmp_path)
    path = tmp_path / "audit-baselines.yaml"
    legacy = {"baseline": 9, "last_recorded": "2026-11-09T22:00:26",
              "last_verdict": "regressed",
              "history": [{"recorded_at": "2026-11-09T22:00:26", "drift_total": 26,
                           "verdict": "regressed", "hostname": "h"}]}
    path.write_text(yaml.safe_dump({"human_blocked_goals": legacy}), encoding="utf-8")
    goals = [_goal("w1", defer_reason="human_blocked: counsel", defer_reason_set_at=_iso(2)),
             _question("q1"), _question("q2")]
    monkeypatch.setattr(sgr, "_load_population", lambda: goals)
    monkeypatch.setattr(sgr, "_blocked_ids", lambda: {g["id"]: "deferred" for g in goals})

    assert sgr.main([]) == 0
    out = capsys.readouterr().out
    stored = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert stored["human_blocked_work_goals"]["baseline"] == 1
    assert stored["human_blocked_work_goals"]["last_verdict"] == "seeded"
    assert stored["human_blocked_goals"] == legacy, "the old key must be left as history"
    assert not [k for k in stored if "question" in k], "questions must not get a baseline key"
    assert "human_blocked_work_goals=1 owner_questions_open=2" in out

    assert sgr.main([]) == 0
    capsys.readouterr()
    stored = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert stored["human_blocked_work_goals"]["last_verdict"] == "stable"
    assert stored["human_blocked_goals"] == legacy


def test_summary_names_owner_questions_and_keeps_them_in_the_denominator(
        tmp_path, monkeypatch, capsys):
    """The headline is what readers quote. A question is a blocked goal like the rest, so
    "of N blocked" still counts it (the figure keeps its meaning across the split), and
    the line names the question figure so nobody has to re-split the keyed count by hand."""
    import _paths
    monkeypatch.setattr(_paths, "META_DIR", tmp_path)    # a dry run still READS the baseline file
    def real(days_ago):
        return (dt.datetime.now() - dt.timedelta(days=days_ago)).isoformat(timespec="seconds")
    goals = [_goal("s1", blocked_since=real(30)),
             _goal("w1", defer_reason="human_blocked: counsel"),
             _question("q1"), _question("q2")]
    reasons = {g["id"]: "deferred" for g in goals}
    monkeypatch.setattr(sgr, "_load_population", lambda: goals)
    monkeypatch.setattr(sgr, "_blocked_ids", lambda: reasons)
    assert sgr.main(["--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "stalled_goals=1 (blocked >14d, of 4 blocked)" in out
    assert "human_blocked_work_goals=1 owner_questions_open=2" in out
    assert "scanned=4" in out


# ══════════════════════════════ threshold ═════════════════════════════════

def test_threshold_boundary_is_strictly_greater_than():
    below = _goal("a", blocked_since=_iso(13.9))
    above = _goal("b", blocked_since=_iso(14.1))
    assert sgr.classify(below, {"a", "b"}, NOW, 14.0) == "young"
    assert sgr.classify(above, {"a", "b"}, NOW, 14.0) == "stalled"


def test_threshold_is_a_parameter_not_a_constant():
    g = _goal("c", blocked_since=_iso(10))
    assert sgr.classify(g, {"c"}, NOW, threshold_days=7.0) == "stalled"
    assert sgr.classify(g, {"c"}, NOW, threshold_days=30.0) == "young"


# ═════════════════ the audit-baselines admission property ═════════════════

def test_drift_total_monotonically_improves_when_a_goal_is_fixed():
    """`audit-baselines.md` admits a metric ONLY if it is a non-negative
    integer count that monotonically improves as items are fixed. This asserts
    that property directly, over the three ways a stall actually ends.
    """
    goals = [_goal("g-a", blocked_since=_iso(30)),
             _goal("g-b", blocked_since=_iso(30)),
             _goal("g-c", blocked_since=_iso(30))]
    blocked = {"g-a", "g-b", "g-c"}
    assert sgr.census(goals, blocked, NOW)["drift_total"] == 3

    # (1) unblocked -> the selector stops calling it blocked
    assert sgr.census(goals, blocked - {"g-a"}, NOW)["drift_total"] == 2
    # (2) closed
    goals[1]["status"] = "completed"
    assert sgr.census(goals, blocked - {"g-a"}, NOW)["drift_total"] == 1
    # (3) re-scoped, so the block is genuinely new
    goals[2]["blocked_since"] = _iso(1)
    assert sgr.census(goals, blocked - {"g-a"}, NOW)["drift_total"] == 0


def test_census_counts_are_a_partition_of_the_population():
    """Every goal lands in exactly one bucket — no double counting, no drops.
    A bucket that silently swallows rows would make drift_total unfalsifiable.
    """
    goals = [
        _goal("p1", blocked_since=_iso(30)),
        _goal("p2", status="completed"),
        _goal("p3", defer_reason="human_blocked: x"),
        _goal("p4", status="blocked"),
        _goal("p5", blocked_since=_iso(1)),
        _goal("p6", blocked_since=_iso(30)),
    ]
    c = sgr.census(goals, {"p1", "p2", "p3", "p4", "p5"}, NOW)
    assert sum(c["breakdown"].values()) == len(goals) == c["scanned"]


def test_non_dict_rows_are_skipped_without_crashing():
    c = sgr.census([_goal("ok", blocked_since=_iso(30)), None, "junk", 42],
                   {"ok"}, NOW)
    assert c["drift_total"] == 1 and c["scanned"] == 1


# ════════════════════════════ reporting shape ═════════════════════════════

def test_rows_are_ordered_worst_first():
    """A reader triages from the top; oldest must lead."""
    goals = [_goal("young-ish", blocked_since=_iso(15)),
             _goal("ancient", blocked_since=_iso(40)),
             _goal("middle", blocked_since=_iso(20))]
    rows = sgr.census(goals, _ids(*goals), NOW)["rows"]["stalled"]
    assert [r["goal_id"] for r in rows] == ["ancient", "middle", "young-ish"]


def test_basis_is_reported_so_a_reader_can_tell_the_clocks_apart():
    """`basis` is what lets a reader distinguish a re-stamped defer from a
    durable block without re-deriving the rule."""
    g = _goal("g-b1", blocked_since=_iso(30), defer_reason_set_at=_iso(2))
    row = sgr.census([g], _ids(g), NOW)["rows"]["stalled"][0]
    assert row["basis"] == "blocked_since" and row["age_days"] == 30.0


def test_real_corpus_mix_reproduces_the_measured_shape():
    """End-to-end over the shapes actually measured on 2026-09-04."""
    goals = [
        # the never-self-clearing classes, all past threshold
        _goal("g-335-934", blocked_since=_iso(15.9), handoff_to="foxtrot",
              defer_reason="precondition_unmet: native-windows-dep"),
        _goal("g-250-306", blocked_since=_iso(14.2), blocked_by=["g-350-108"]),
        _goal("g-315-446", blocked_since=_iso(21.3),
              defer_reason="precondition_unmet: re-run once the wall breaks"),
        # null-clock blocked goals
        _goal("g-250-124", status="blocked", blocked_by=[],
              defer_reason="precondition_unmet: x"),
        _goal("g-115-3578", status="blocked", blocked_by=[]),
        # operator-gated: its own key
        _goal("g-350-108", defer_reason="human_blocked: owner will do it later",
              defer_reason_set_at=_iso(19.9)),
        # healthy median goal, blocked but young
        _goal("g-fresh", defer_reason_set_at=_iso(3.6),
              defer_reason="precondition_unmet: accumulating samples"),
        # and one the selector still offers
        _goal("g-live", blocked_since=_iso(30)),
    ]
    blocked = _ids(*goals) - {"g-live"}
    c = sgr.census(goals, blocked, NOW)
    assert c["breakdown"] == {"terminal": 0, "executable": 1, "human_blocked": 1,
                              "owner_question": 0, "runner_relative": 0, "candidate": 0,
                              "scheduled": 0, "no_clock": 2, "stalled": 3, "young": 1}
    assert c["drift_total"] == 3            # stalled only
    assert c["human_blocked_total"] == 1    # its own ratchet


# ═══════════ THE TICK'S CADENCE GATE: --if-older-than-hours () ═══════════

def _hours_ago(hours):
    return (dt.datetime.now() - dt.timedelta(hours=hours)).isoformat(timespec="seconds")


def _stage_gate(tmp_path, monkeypatch, stored):
    """A baseline file holding `stored` (None: no file) and a census that records its calls."""
    import yaml
    import _paths
    monkeypatch.setattr(_paths, "META_DIR", tmp_path)
    path = tmp_path / "audit-baselines.yaml"
    if stored is not None:
        path.write_text(yaml.safe_dump(stored), encoding="utf-8")
    calls = []
    goals = [_goal("s1", blocked_since=_hours_ago(24 * 30))]
    monkeypatch.setattr(sgr, "_load_population", lambda: calls.append("population") or goals)
    monkeypatch.setattr(sgr, "_blocked_ids", lambda: {"s1": "deferred"})
    return path, calls


def _reading(stamp):
    return {"stalled_goals": {"baseline": 1, "last_recorded": stamp, "last_verdict": "stable",
                              "history": [{"recorded_at": stamp, "drift_total": 1,
                                           "verdict": "stable", "hostname": "h"}]}}


def test_a_fresh_reading_is_not_measured_and_nothing_is_written(tmp_path, monkeypatch, capsys):
    """The tick asks on every close of every box; a reading inside the window must cost one
    YAML read, never the selector call that makes up 92 to 96% of a run."""
    path, calls = _stage_gate(tmp_path, monkeypatch, _reading(_hours_ago(1.9)))
    before = path.read_text(encoding="utf-8")
    assert sgr.main(["--if-older-than-hours", "2"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("FRESH: the last stalled_goals reading is 1.9h old (< 2h)"), out
    assert calls == [] and path.read_text(encoding="utf-8") == before


def test_a_reading_past_the_window_is_measured_and_recorded(tmp_path, monkeypatch, capsys):
    import yaml
    path, calls = _stage_gate(tmp_path, monkeypatch, _reading(_hours_ago(2.1)))
    assert sgr.main(["--if-older-than-hours", "2"]) == 0
    out = capsys.readouterr().out
    assert calls == ["population"] and "FRESH" not in out and "stalled_goals=1" in out, out
    history = yaml.safe_load(path.read_text(encoding="utf-8"))["stalled_goals"]["history"]
    assert len(history) == 2, "the measured run must append its row"


def test_no_usable_reading_is_measured_never_skipped(tmp_path, monkeypatch, capsys):
    """Every way the last reading can be unreadable falls toward measuring: the gate may
    cost an extra run, never a missed one. A stamp in the future is such a case."""
    cases = {"no file": None, "no key": {"other": {"last_recorded": _hours_ago(0.1)}},
             "unparseable": _reading("not a time"), "empty": _reading(None),
             "future": _reading(_hours_ago(-1.0)), "not a mapping": ["x"]}
    for label, stored in cases.items():
        path, calls = _stage_gate(tmp_path, monkeypatch, stored)
        assert sgr.main(["--if-older-than-hours", "2", "--dry-run"]) == 0, label
        capsys.readouterr()
        assert calls == ["population"], label
        path.unlink(missing_ok=True)


def test_the_gate_is_opt_in_a_bare_run_measures_a_fresh_reading(tmp_path, monkeypatch, capsys):
    """The BLIND-lane fallback and every hand run keep their meaning: no flag, no gate."""
    path, calls = _stage_gate(tmp_path, monkeypatch, _reading(_hours_ago(0.01)))
    assert sgr.main([]) == 0
    assert calls == ["population"] and "FRESH" not in capsys.readouterr().out


def test_under_json_the_fresh_line_goes_to_stderr(tmp_path, monkeypatch, capsys):
    """stdout stays reserved for the JSON census, as for the summary line."""
    path, calls = _stage_gate(tmp_path, monkeypatch, _reading(_hours_ago(0.5)))
    assert sgr.main(["--json", "--if-older-than-hours", "2"]) == 0
    cap = capsys.readouterr()
    assert cap.out == "" and cap.err.startswith("FRESH:") and calls == []


# ── stored waits on no_clock goals () ─────────────────────────────

def _wait(pid, anchor="2999-01-01T00:00:00", **kw):
    """An after_time wait, unmet while its anchor is ahead, so the real evaluator decides."""
    return {"type": "after_time", "id": pid, "anchor": anchor, "delay_seconds": 0, **kw}


def _waiting(gid, *waits, **kw):
    return _goal(gid, verification={"preconditions": list(waits)}, **kw)


def _census_with_waits(goals, carried=None, evaluate=None):
    blocked = {g["id"]: "precondition_unmet" for g in goals}
    result = sgr.census(goals, blocked, NOW)
    return sgr.wait_census(goals, blocked, result, evaluate or sgr._evaluate_waits, NOW,
                           carried or {})


def test_only_a_no_clock_goal_that_an_unmet_wait_holds_is_counted():
    """The controls: a goal whose waits all pass, one with no stored wait, one whose only
    wait the selector skips, and one that carries a clock (it is aged as before)."""
    past = "2000-01-01T00:00:00"
    goals = [_waiting("held", _wait("pc-ahead")),
             _waiting("one-of-two", _wait("pc-past", past), _wait("pc-ahead2")),
             _goal("fire-when", fire_when=_wait("pc-fire")),
             _waiting("all-pass", _wait("pc-past2", past)),
             _goal("no-wait"),
             _waiting("skipped-only", _wait("pc-skip", selector_skip=True)),
             _waiting("clocked", _wait("pc-ahead3"), blocked_since=_iso(30))]
    waits = _census_with_waits(goals)
    assert sorted(r["goal_id"] for r in waits["rows"]) == ["fire-when", "held", "one-of-two"]
    assert (waits["passing"], waits["no_stored_wait"]) == (1, 2), waits
    assert waits["unreadable"] == [] and waits["regated"] == []
    (partial,) = [r for r in waits["rows"] if r["goal_id"] == "one-of-two"]
    assert partial["unmet_waits"] == ["pc-ahead2"] and partial["probe_could_not_run"] is False


def test_every_held_goal_carries_an_age_and_names_its_basis():
    goals = [_waiting("stamped", _wait("pc-a", held_since=_iso(20)),
                      _wait("pc-b", held_since=_iso(3)), created_at=_iso(90)),
             _waiting("unstamped", _wait("pc-c"), created_at=_iso(40)),
             _waiting("cadence", _wait("pc-d", held_since=_iso(50)), created_at=_iso(90),
                      recurring=True, lastAchievedAt=_iso(1))]
    rows = {r["goal_id"]: r for r in _census_with_waits(goals)["rows"]}
    assert (rows["stamped"]["age_days"], rows["stamped"]["basis"]) == (20.0, "wait_stamp")
    assert (rows["unstamped"]["age_days"], rows["unstamped"]["basis"]) == (40.0, "created_at")
    assert "upper bound" in rows["unstamped"]["basis_reason"]
    assert (rows["cadence"]["age_days"], rows["cadence"]["basis"]) == (1.0, "last_run")


def test_a_carried_stall_older_than_the_stamp_wins():
    goals = [_waiting("g", _wait("pc", held_since=_iso(2)), created_at=_iso(90))]
    (row,) = _census_with_waits(goals, carried={"g": _iso(21)})["rows"]
    assert (row["age_days"], row["basis"]) == (21.0, "carried_from_stalled")


def test_a_wait_the_evaluator_cannot_measure_is_counted_and_flagged():
    (row,) = _census_with_waits([_waiting("g", {"type": "no_such_type", "id": "pc-x"})])["rows"]
    assert row["probe_could_not_run"] is True


def test_a_goal_whose_waits_raise_is_unreadable_and_not_counted():
    def boom(waits):
        raise RuntimeError("evaluator down")
    waits = _census_with_waits([_waiting("g", _wait("pc"))], evaluate=boom)
    assert waits["rows"] == [] and waits["unreadable"] == ["g"]


def _readings(tmp_path, monkeypatch, capsys):
    """main() against a tmp baseline file: returns (stdout, stored yaml) per reading."""
    import yaml
    import _paths
    monkeypatch.setattr(_paths, "META_DIR", tmp_path)
    path = tmp_path / "audit-baselines.yaml"

    def reading(goals, reason, *argv):
        monkeypatch.setattr(sgr, "_load_population", lambda: goals)
        monkeypatch.setattr(sgr, "_blocked_ids", lambda: {g["id"]: reason for g in goals})
        assert sgr.main(list(argv)) == 0
        stored = yaml.safe_load(path.read_text(encoding="utf-8")) if path.exists() else {}
        return capsys.readouterr().out, stored
    return reading


def test_replay_a_regate_cannot_take_a_goal_out_of_stalled_unseen(tmp_path, monkeypatch, capsys):
    """, 2026-11-13: a stalled goal whose defer was replaced by a stored wait left
    stalled_goals with no clock and nothing said so. Replayed: every later reading names it
    with the age it had, until it stops being blocked that way."""
    def ago(days):
        return (dt.datetime.now() - dt.timedelta(days=days)).isoformat(timespec="seconds")
    reading = _readings(tmp_path, monkeypatch, capsys)
    stalled = _goal("g-374-297", defer_reason="precondition_unmet: the R1 sample",
                    defer_reason_set_at=ago(21), created_at=ago(60))
    regated = _waiting("g-374-297", _wait("pc-g374973-r1-read"), created_at=ago(60))

    out, stored = reading([stalled], "deferred")
    assert "stalled_goals=1" in out and list(stored["stalled_goals"]["stalled_since"]) == ["g-374-297"]

    moved = "re-gated out of stalled_goals onto an unmet wait: g-374-297 (held 21.0d)"
    out, stored = reading([regated], "precondition_unmet")
    assert "stalled_goals=0" in out and "no_clock_unmet_wait_goals=1" in out and moved in out, out
    assert list(stored["stalled_goals"]["stalled_since"]) == ["g-374-297"]

    out, _ = reading([regated], "precondition_unmet")
    assert moved in out, "named on every reading while it stays that way, not only the first"
    out, _ = reading([regated], "precondition_unmet", "--dry-run")
    assert moved in out

    out, stored = reading([dict(regated, status="completed")], "precondition_unmet")
    assert "re-gated" not in out and stored["stalled_goals"]["stalled_since"] == {}


def test_the_wait_key_seeds_on_its_own_and_its_rise_never_fails_the_hard_gate(
        tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("VERIFY_LEARNING_DRIFT_HARD_GATE", "1")
    reading = _readings(tmp_path, monkeypatch, capsys)
    one = [_waiting("a", _wait("pc-a"))]
    out, stored = reading(one, "precondition_unmet")
    assert stored["no_clock_unmet_wait_goals"]["last_verdict"] == "seeded", out
    out, stored = reading(one + [_waiting("b", _wait("pc-b"))], "precondition_unmet")
    entry = stored["no_clock_unmet_wait_goals"]
    assert entry["last_verdict"] == "regressed" and entry["baseline"] == 1
    assert entry["history"][-1]["breakdown"] == {"unmet": 2, "passing": 0, "no_stored_wait": 0}
    assert "REGRESSED: no_clock_unmet_wait_goals=2" in out


def test_an_unreadable_wait_records_no_reading_for_the_wait_key(tmp_path, monkeypatch, capsys):
    def boom(waits):
        raise RuntimeError("evaluator down")
    monkeypatch.setattr(sgr, "_evaluate_waits", boom)
    out, stored = _readings(tmp_path, monkeypatch, capsys)([_waiting("a", _wait("pc"))],
                                                          "precondition_unmet")
    assert "NOT RECORDED: no_clock_unmet_wait_goals=0" in out and "unreadable=1 (a)" in out, out
    assert "no_clock_unmet_wait_goals" not in stored and "stalled_goals" in stored
