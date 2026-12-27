"""Tests for defer-drift-check.py (; apply path ).

The guard flags goals whose deferred_until has gone PAST while a structured-
defer marker persists (deferred_readiness selector pollution — canonical
g-304-11). These tests pin the eligibility ladder, the pure helpers, and the
per-member open-audit dedup + --apply filing path (the old any-open-audit
suppression was the 55-day latch behind g-115-5132).

Pattern: same importlib + sys.path shape as test_unblock_parent_status_sweep.py
(the script name has hyphens, so it cannot be a plain `import`).
"""

from __future__ import annotations

import datetime as dt
import importlib.util
import json
import sys
import types
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "defer-drift-check.py"

# Fixed reference time so hours_past is deterministic across machines.
NOW = dt.datetime(2026, 6, 12, 7, 0, 0)


def _import():
    spec = importlib.util.spec_from_file_location("defer_drift_check", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["defer_drift_check"] = mod
    spec.loader.exec_module(mod)
    return mod


def _goal(**kw):
    """Canonical drifted (-shaped) goal; override fields via kwargs."""
    g = {
        "id": "g-304-11",
        "status": "pending",
        "defer_reason": "precondition_unmet: 30-day window completes ~2026-07-11",
        "deferred_until": "2026-05-26T00:00:00",   # 17d+ in the past vs NOW
        "_source": "world",
        "_aspiration_id": "asp-304",
        "title": "Build skill-usage-report.py dashboard (Layer 5)",
        "verification": {"preconditions": None},
    }
    g.update(kw)
    return g


# ── _parse_iso (guard-420 datetime tolerance) ──────────────────────────────

def test_parse_iso_valid():
    mod = _import()
    assert mod._parse_iso("2026-05-26T00:00:00") == dt.datetime(2026, 5, 26, 0, 0, 0)


def test_parse_iso_strips_trailing_z():
    mod = _import()
    assert mod._parse_iso("2026-05-26T00:00:00Z") == dt.datetime(2026, 5, 26, 0, 0, 0)


def test_parse_iso_empty_and_none_return_none():
    mod = _import()
    assert mod._parse_iso("") is None
    assert mod._parse_iso(None) is None


def test_parse_iso_malformed_returns_none_not_raises():
    mod = _import()
    assert mod._parse_iso("not-a-date") is None
    assert mod._parse_iso("2026-13-99") is None


# ── _defer_prefix (the three STRUCTURED_DEFER_PREFIXES) ─────────────────────

def test_defer_prefix_matches_all_three_structured():
    mod = _import()
    assert mod._defer_prefix("precondition_unmet: x") == "precondition_unmet:"
    assert mod._defer_prefix("blocked_on_dependency: g-2 incomplete") == "blocked_on_dependency"
    assert mod._defer_prefix("Circuit breaker: 3 consecutive failures") == "Circuit breaker:"


def test_defer_prefix_rejects_free_form_narrative():
    mod = _import()
    assert mod._defer_prefix("waiting on the user to decide") is None
    assert mod._defer_prefix("") is None
    assert mod._defer_prefix("blocked on user-initiated session") is None


# ── _classify_drift (the eligibility ladder) ───────────────────────────────

def test_canonical_g_304_11_shape_is_drift():
    """The exact incident shape: precondition_unmet + past deferred_until +
    pending + prose preconditions → flagged, prose status, large hours_past."""
    mod = _import()
    entry = mod._classify_drift(_goal(), NOW)
    assert entry is not None
    assert entry["goal_id"] == "g-304-11"
    assert entry["defer_prefix"] == "precondition_unmet:"
    assert entry["precondition_status"] == "prose"
    assert entry["hours_past"] > 400  # 2026-05-26 -> 2026-06-12 07:00 ≈ 415h


def test_future_deferred_until_not_drift():
    """Gate still in the future = working as intended (deferred_readiness
    correctly filters). This is the post-fix state of g-304-11."""
    mod = _import()
    assert mod._classify_drift(_goal(deferred_until="2026-07-11T00:00:00"), NOW) is None


def test_terminal_status_not_drift():
    mod = _import()
    for st in ("completed", "archived", "skipped", "expired", "resolved"):
        assert mod._classify_drift(_goal(status=st), NOW) is None


def test_free_form_defer_not_drift():
    """A non-structured (prose-only, no prefix) defer is not this guard's
    concern — it never trips deferred_readiness in the structured way."""
    mod = _import()
    assert mod._classify_drift(_goal(defer_reason="waiting on user input"), NOW) is None


def test_no_deferred_until_not_drift():
    """No time gate → precondition-defer-recheck's domain, not ours."""
    mod = _import()
    assert mod._classify_drift(_goal(deferred_until=None), NOW) is None


def test_unparseable_deferred_until_not_drift():
    mod = _import()
    assert mod._classify_drift(_goal(deferred_until="soon"), NOW) is None


def test_min_hours_past_suppresses_just_elapsed_gate():
    """A gate only 1h past should be suppressed at min_hours_past=2 (a later
    sweep would legitimately re-evaluate it), but flagged at the default 0."""
    mod = _import()
    one_hour_ago = (NOW - dt.timedelta(hours=1)).isoformat(timespec="seconds")
    g = _goal(deferred_until=one_hour_ago)
    assert mod._classify_drift(g, NOW, min_hours_past=2.0) is None
    assert mod._classify_drift(g, NOW, min_hours_past=0.0) is not None


def test_blocked_on_dependency_prefix_is_drift():
    mod = _import()
    entry = mod._classify_drift(
        _goal(defer_reason="blocked_on_dependency: g-304-19 not complete"), NOW)
    assert entry is not None
    assert entry["defer_prefix"] == "blocked_on_dependency"


def test_circuit_breaker_prefix_is_drift():
    mod = _import()
    entry = mod._classify_drift(
        _goal(defer_reason="Circuit breaker: 3 consecutive failures"), NOW)
    assert entry is not None
    assert entry["defer_prefix"] == "Circuit breaker:"


# ── _precondition_status ───────────────────────────────────────────────────

def test_precondition_status_prose_when_no_structured_pcs():
    mod = _import()
    assert mod._precondition_status(_goal()) == "prose"
    # empty list and missing verification both read as prose
    assert mod._precondition_status(_goal(verification={"preconditions": []})) == "prose"
    assert mod._precondition_status(_goal(verification=None)) == "prose"


def test_precondition_status_uncheckable_when_evaluator_absent(monkeypatch):
    """A goal with structured preconditions but no evaluate_all available
    must report 'uncheckable', never crash."""
    mod = _import()
    monkeypatch.setattr(mod, "evaluate_all", None)
    g = _goal(verification={"preconditions": [{"type": "file_exists_after", "path": "/x"}]})
    assert mod._precondition_status(g) == "uncheckable"


# ── _precondition_status: heavy probes stay unrun () ────────────
#
# A `selector_skip` probe is too heavy for this lane's shared 100 s budget, so it
# is not run here. The probes below are after_time, which evaluate_all settles
# with no I/O: anchor 2020 passes, anchor 2999 fails. A failing probe that reads
# skipped_heavy proves it was left unrun.

def _pc(passes, **extra):
    anchor = "2020-01-01T00:00:00" if passes else "2999-01-01T00:00:00"
    return {"type": "after_time", "anchor": anchor, "delay_seconds": 0, **extra}


def _goal_with(*pcs):
    return _goal(verification={"preconditions": list(pcs)})


def test_precondition_status_ready_when_every_pc_runs_and_passes():
    mod = _import()
    assert mod._precondition_status(_goal_with(_pc(True), _pc(True))) == "ready"


def test_precondition_status_still_unmet_when_a_pc_that_ran_fails():
    mod = _import()
    assert mod._precondition_status(_goal_with(_pc(True), _pc(False))) == "still_unmet"


def test_precondition_status_unrun_heavy_probe_is_skipped_heavy_not_ready():
    """The heavy probe would FAIL if it ran, and the other pc passes."""
    mod = _import()
    g = _goal_with(_pc(True), _pc(False, selector_skip=True))
    assert mod._precondition_status(g) == "skipped_heavy"


def test_precondition_status_all_heavy_runs_nothing_and_is_not_ready():
    """evaluate_all returns [] and all([]) is True: that vacuous pass must not
    read ready. The probe passes if it ran, so only a skip gives this status."""
    mod = _import()
    g = _goal_with(_pc(True, selector_skip=True))
    assert mod._precondition_status(g) == "skipped_heavy"


def test_precondition_status_a_failure_that_ran_outranks_a_skipped_probe():
    mod = _import()
    g = _goal_with(_pc(False), _pc(True, selector_skip=True))
    assert mod._precondition_status(g) == "still_unmet"


# ── _precondition_status: box_local split () ────────────────────
#
# A predicate declaring `box_local: true` has a verdict that depends on WHICH
# box evaluates it. This lane runs on one box, so it must set those aside before
# evaluation (precondition-defer-recheck.py _split_box_local, the SSOT): a goal
# ready except for a pin to another box reads "ready", not "still_unmet"
# (genuine drift), and a goal whose preconditions are ALL box-local reads
# "box_pinned" — this box judged nothing, so neither drift nor ready.

def test_precondition_status_box_local_pin_set_aside_reads_ready():
    """THE outcome case: a genuine pc passes, the only failing pc is a box_local
    pin to another box -> set aside, so the goal reads ready (merely stale)."""
    mod = _import()
    g = _goal_with(_pc(True), _pc(False, box_local=True))
    assert mod._precondition_status(g) == "ready"


def test_precondition_status_all_box_local_is_box_pinned_not_ready():
    """Every structured pc is box_local: this box judges nothing. evaluate_all
    over an empty list would return [] and all([]) is True — a vacuous "ready"
    this guard must never produce."""
    mod = _import()
    g = _goal_with(_pc(False, box_local=True))
    assert mod._precondition_status(g) == "box_pinned"


def test_precondition_status_genuine_failure_outranks_a_box_local_pin():
    """A genuine (non-box_local) failure is still genuine drift even when a
    box_local pin is also set aside."""
    mod = _import()
    g = _goal_with(_pc(False), _pc(False, box_local=True))
    assert mod._precondition_status(g) == "still_unmet"


def test_precondition_status_loose_box_local_marker_stays_ordinary():
    """Only a JSON `true` marks a predicate box_local (the sibling's rule,
    g-115-11190): "true"/1/"yes" leave an ordinary predicate, so its failure is
    still_unmet, not set aside."""
    mod = _import()
    g = _goal_with(_pc(False, box_local="true"))
    assert mod._precondition_status(g) == "still_unmet"


def test_classify_drift_carries_box_pinned_status():
    """The classification ladder carries the new status through to the drift
    entry, so the audit listing shows pc=box_pinned for an all-box_local goal."""
    mod = _import()
    g = _goal_with(_pc(False, box_local=True))
    entry = mod._classify_drift(g, NOW)
    assert entry is not None
    assert entry["classification"] == "drift"
    assert entry["precondition_status"] == "box_pinned"


def test_investigate_text_names_an_action_for_each_pc_status_it_can_carry():
    mod = _import()
    desc = mod._build_investigate([mod._classify_drift(_goal(), NOW)])["description"]
    for status in ("prose", "ready", "still_unmet", "skipped_heavy", "box_pinned"):
        assert f"pc={status} ->" in desc


def test_investigate_text_cites_guard_3208_and_resolves_by_branch():
    """The RE-GATE remedy text must name the resolves_by branch and cite
    guard-3208: a goal re-gated from this audit must know never to set
    deferred_until from resolves_by (the inverted-window trap, guard-3208).
    Pin: both the guard id and the resolves_by mention appear in the
    description the audit Investigate carries."""
    mod = _import()
    desc = mod._build_investigate([mod._classify_drift(_goal(), NOW)])["description"]
    assert "guard-3208" in desc
    assert "resolves_by" in desc


def test_investigate_title_counts_the_dates_and_quotes_the_most_overdue_goal():
    """Goal-title standard rule 3 (2026-12-11): no goal id in the title. It
    counts the defer dates that passed and quotes the most overdue goal's title,
    cut before any reference that title carries. Every id stays in the
    description's member listing, the surface the per-member dedup reads."""
    mod = _import()
    a = mod._classify_drift(_goal(
        title="Retire the widget cache before the export reload for g-115-149"), NOW)
    b = mod._classify_drift(_drifted_b(), NOW)
    one = mod._build_investigate([a])
    assert one["title"] == \
        "Investigate: defer date passed — Retire the widget cache before the export"
    two = mod._build_investigate([a, b])
    assert two["title"] == \
        "Investigate: 2 defer dates passed — Retire the widget cache before the export"
    for rec in (one, two):
        assert "g-" not in rec["title"]
        assert "  - g-304-11 [asp-304]" in rec["description"]
    assert "  - g-304-15 [asp-304]" in two["description"]
    # A title that is all reference leaves the count alone.
    bare = mod._build_investigate([mod._classify_drift(_goal(), NOW)])
    assert bare["title"] == "Investigate: defer date passed"


# ── on-schedule-expiry discrimination () ─────────────────────────

def test_on_schedule_expiry_classified_and_suppressed():
    """A defer whose prose maturity date == deferred_until expired on schedule —
    classified on_schedule_expiry (NOT drift) so main() keeps it OUT of
    drifted[] (drift_count excludes it, precheck files no Investigate).
    Canonical g-115-1541 FP (asp-304 Layer-5: prose '~2026-06-18' ==
    deferred_until 2026-06-18, flagged at only fractions of an hour past)."""
    mod = _import()
    g = _goal(
        defer_reason="precondition_unmet: 7-day cross-agent window completes ~2026-06-12",
        deferred_until="2026-06-12T00:00:00",  # 7h before NOW; same day as prose
    )
    entry = mod._classify_drift(g, NOW)
    assert entry is not None
    assert entry["classification"] == "on_schedule_expiry"
    assert entry["prose_date"] == "2026-06-12"
    assert entry["hours_past"] == 7.0


def test_genuine_drift_keeps_drift_classification():
    """The canonical  shape (prose ~46d AFTER a stale deferred_until)
    stays classification=drift and carries no prose_date field — the
    on-schedule fix must NOT swallow real drift."""
    mod = _import()
    entry = mod._classify_drift(_goal(), NOW)  # prose 2026-07-11 vs du 2026-05-26
    assert entry is not None
    assert entry["classification"] == "drift"
    assert "prose_date" not in entry


def test_on_schedule_window_boundary():
    """<= window_days (default 1) is on-schedule; > window_days is drift."""
    mod = _import()
    # prose exactly 1 day after deferred_until -> on-schedule (<= 1)
    g1 = _goal(defer_reason="precondition_unmet: completes ~2026-06-11",
               deferred_until="2026-06-10T00:00:00")
    assert mod._classify_drift(g1, NOW)["classification"] == "on_schedule_expiry"
    # prose 2 days after deferred_until -> drift (> 1)
    g2 = _goal(defer_reason="precondition_unmet: completes ~2026-06-12",
               deferred_until="2026-06-10T00:00:00")
    assert mod._classify_drift(g2, NOW)["classification"] == "drift"


def test_no_prose_date_is_drift_not_on_schedule():
    """A structured defer with NO calendar date in the prose cannot be
    on-schedule (no maturity date to compare) — stays drift."""
    mod = _import()
    g = _goal(defer_reason="precondition_unmet: 30-day telemetry window not yet met",
              deferred_until="2026-05-26T00:00:00")
    entry = mod._classify_drift(g, NOW)
    assert entry is not None
    assert entry["classification"] == "drift"


def test_a_date_on_or_before_the_defer_day_is_evidence_not_a_maturity_date():
    """: deferred_until 2026-11-08T09:00 was written at 09:11 that day, and its only
    nearby prose dates were the probe's evidence (a data range ending 2026-11-08). Read as a
    maturity date, they classed a 500 h lapse on_schedule_expiry and kept it out of drifted[].
    A date after the defer day still counts (the second goal)."""
    mod = _import()
    now = dt.datetime(2026, 11, 29, 6, 22, 9)
    g = _goal(defer_reason="precondition_unmet: money rows; probed: 0 rows across 43 daily "
                           "partitions (2026-09-27 to 2026-11-08)",
              deferred_until="2026-11-08T09:00:00", defer_reason_set_at="2026-11-08T09:11:17")
    assert mod._classify_drift(g, now)["classification"] == "drift"
    later = _goal(defer_reason="precondition_unmet: re-probe on 2026-11-09",
                  deferred_until="2026-11-09T09:00:00", defer_reason_set_at="2026-11-08T09:11:17")
    assert mod._classify_drift(later, now)["classification"] == "on_schedule_expiry"


# ── _extract_prose_dates ───────────────────────────────────────────────────

def test_extract_prose_dates_pulls_iso_tokens():
    mod = _import()
    dates = mod._extract_prose_dates("window completes ~2026-07-11 (started 2026-06-11)")
    assert dt.date(2026, 7, 11) in dates
    assert dt.date(2026, 6, 11) in dates


def test_extract_prose_dates_skips_malformed_and_empty():
    mod = _import()
    assert mod._extract_prose_dates("month 2026-13-45 is not a real date") == []
    assert mod._extract_prose_dates("") == []
    assert mod._extract_prose_dates(None) == []


# ── _is_on_schedule_expiry ─────────────────────────────────────────────────

def test_is_on_schedule_expiry_true_when_prose_near_deferred_until():
    mod = _import()
    du = dt.datetime(2026, 6, 12, 13, 0, 0)
    ok, pdate = mod._is_on_schedule_expiry("completes ~2026-06-12", du)
    assert ok is True
    assert pdate == dt.date(2026, 6, 12)


def test_is_on_schedule_expiry_false_when_prose_far_from_deferred_until():
    mod = _import()
    du = dt.datetime(2026, 5, 26, 0, 0, 0)
    ok, pdate = mod._is_on_schedule_expiry("completes ~2026-07-11", du)
    assert ok is False
    assert pdate is None


def test_is_on_schedule_expiry_false_when_no_prose_date_or_no_du():
    mod = _import()
    assert mod._is_on_schedule_expiry("no date here", dt.datetime(2026, 6, 12)) == (False, None)
    assert mod._is_on_schedule_expiry("completes ~2026-06-12", None) == (False, None)


# ── main() per-member dedup + --apply () ─────────────────────────
#
# The old LLM-side dedup (any open class-keyed audit suppresses every filing)
# was the 55-day latch behind . The new rule, in-script: an open
# audit covers a drifted id IFF it NAMES it (title/description, word-
# boundaried); uncovered ids get ONE fresh filing per run. main() is tested
# with _read_goals and _rt.aspirations_add_goal monkeypatched (no daemon),
# --metrics-log "" disables the metrics append (no I/O).

def _audit(goal_id, title=None, description=None, status="pending"):
    mod = _import()
    g = {"id": goal_id, "status": status,
         "origin_signal": mod.AUDIT_ORIGIN_SIGNAL}
    if title is not None:
        g["title"] = title
    if description is not None:
        g["description"] = description
    return g


def _drifted_b():
    """A second canonical drifted goal (sibling of _goal's )."""
    return _goal(id="g-304-15", deferred_until="2026-06-11T00:00:00")


def _patch_main(monkeypatch, mod, world_goals):
    # mod is the TEST-LOCAL import: each _import() re-execs a fresh module
    # object, so the patch must land on the SAME object whose main() runs.
    monkeypatch.setattr(mod, "_read_goals",
                        lambda source: world_goals if source == "world" else [])


def _patch_add(monkeypatch, mod, calls):
    def fake_add(asp_id, record, source="world", overrides=None):
        calls.append({"asp_id": asp_id, "record": record, "source": source,
                      "overrides": overrides})
        return {"goal_id": "g-115-audit-new"}
    monkeypatch.setattr(mod._rt, "aspirations_add_goal", fake_add)


def _run_main(monkeypatch, mod, argv, capsys):
    """main() here takes NO argv (argparse reads sys.argv) — patch it.
    The reason-less sibling's main() takes argv directly; this shape
    difference is the script's, not a test defect."""
    monkeypatch.setattr(sys, "argv", ["defer-drift-check.py"] + argv)
    rc = mod.main()
    return rc, json.loads(capsys.readouterr().out)


def test_main_dry_run_reports_uncovered_but_files_nothing(monkeypatch, capsys):
    mod = _import()
    _patch_main(monkeypatch, mod, [_goal(), _drifted_b()])
    calls = []
    _patch_add(monkeypatch, mod, calls)
    rc, res = _run_main(monkeypatch, mod, ["--metrics-log", ""], capsys)
    assert rc == 0
    assert res["drift_count"] == 2
    assert res["actions_taken"] == "dry-run"
    assert res["uncovered_ids"] == ["g-304-11", "g-304-15"]
    assert res["investigate_filed"] is None
    assert calls == []  # dry-run never files


def test_main_apply_outcome2_open_audit_names_A_new_drift_B(monkeypatch, capsys):
    """THE outcome-2 scenario: an open re-gate audit names goal A; the NEW
    drift is goal B. B is uncovered and gets filed; A is not re-filed, and
    the filed audit names B and not A."""
    mod = _import()
    goals = [
        _goal(),                          #  = A (covered by the audit)
        _drifted_b(),                     #  = B (new drift, uncovered)
        _audit("g-115-5132",
               title="Investigate: re-gate 1 drifted defer(s) g-304-11",
               description="Drifted goals (most-overdue first):\n"
                           "  - g-304-11 [asp-304] (world)"),
    ]
    _patch_main(monkeypatch, mod, goals)
    calls = []
    _patch_add(monkeypatch, mod, calls)
    rc, res = _run_main(monkeypatch, mod, ["--apply", "--metrics-log", ""], capsys)
    assert rc == 0
    assert res["uncovered_ids"] == ["g-304-15"]
    assert res["open_audit_goal_ids"] == ["g-115-5132"]
    assert res["investigate_filed"] == "g-115-audit-new"
    assert len(calls) == 1  # exactly ONE new audit
    rec = calls[0]["record"]
    # B is named in the description listing; since 2026-12-11 the title names
    # no goal id at all (goal-title standard rule 3).
    assert "g-304-15" in rec["description"]
    assert "g-304-15" not in rec["title"]
    # A (covered by the older audit) is NOT re-named in the fresh filing:
    assert "g-304-11" not in rec["title"]
    assert "g-304-11" not in rec["description"]


def test_main_apply_stale_audit_names_none_does_not_suppress(monkeypatch, capsys):
    """An open audit naming NONE of the current drifted ids is stale — it
    must NOT suppress a fresh filing (the class-keyed latch, g-115-5132)."""
    mod = _import()
    goals = [
        _goal(),
        _drifted_b(),
        _audit("g-115-5132",
               title="Investigate: re-gate 1 drifted defer(s) g-999-999",
               description="Drifted goals (most-overdue first):\n"
                           "  - g-999-999 [asp-999] (world)"),
    ]
    _patch_main(monkeypatch, mod, goals)
    calls = []
    _patch_add(monkeypatch, mod, calls)
    rc, res = _run_main(monkeypatch, mod, ["--apply", "--metrics-log", ""], capsys)
    assert rc == 0
    assert res["uncovered_ids"] == ["g-304-11", "g-304-15"]
    assert res["investigate_filed"] == "g-115-audit-new"
    assert len(calls) == 1
    rec = calls[0]["record"]
    assert "g-304-11" in rec["description"]
    assert "g-304-15" in rec["description"]


def test_main_apply_all_covered_files_nothing(monkeypatch, capsys):
    """Every drifted id named by an open audit -> no filing (the idempotent
    skip the old dedup existed for is preserved)."""
    mod = _import()
    goals = [
        _goal(),
        _drifted_b(),
        _audit("g-115-audit",
               title="Investigate: re-gate 2 drifted defer(s) g-304-11 g-304-15"),
    ]
    _patch_main(monkeypatch, mod, goals)
    calls = []
    _patch_add(monkeypatch, mod, calls)
    rc, res = _run_main(monkeypatch, mod, ["--apply", "--metrics-log", ""], capsys)
    assert rc == 0
    assert res["actions_taken"] == "apply"
    assert res["uncovered_ids"] == []
    assert res["investigate_filed"] is None
    assert calls == []


def test_main_apply_unreadable_audit_surface_fail_closed(monkeypatch, capsys):
    """An open audit whose title AND description are empty has an unreadable
    naming surface -> treated as covering (suppress the filing). A
    cross-box duplicate never self-heals, so skip-on-uncertainty stays
    correct (guard-487)."""
    mod = _import()
    goals = [_goal(), _audit("g-115-audit")]  # no title, no description
    _patch_main(monkeypatch, mod, goals)
    calls = []
    _patch_add(monkeypatch, mod, calls)
    rc, res = _run_main(monkeypatch, mod, ["--apply", "--metrics-log", ""], capsys)
    assert rc == 0
    assert res["actions_taken"] == "apply"
    assert res["open_audit_exists"] is True
    assert res["uncovered_ids"] == []
    assert res["investigate_filed"] is None
    assert calls == []


def test_main_apply_terminal_audit_does_not_cover(monkeypatch, capsys):
    """A COMPLETED audit's naming surface is not live coverage — the drift
    may have recurred with (the same) goals; file again."""
    mod = _import()
    goals = [
        _goal(),
        _audit("g-115-audit", status="completed",
               title="Investigate: re-gate 1 drifted defer(s) g-304-11"),
    ]
    _patch_main(monkeypatch, mod, goals)
    calls = []
    _patch_add(monkeypatch, mod, calls)
    rc, res = _run_main(monkeypatch, mod, ["--apply", "--metrics-log", ""], capsys)
    assert rc == 0
    assert res["uncovered_ids"] == ["g-304-11"]
    assert res["investigate_filed"] == "g-115-audit-new"
    assert len(calls) == 1


def test_main_apply_candidate_audit_covers_and_files_nothing(monkeypatch, capsys):
    """The lane's own earlier filing sits in the candidate tier until it is
    groomed, and it must hold the dedup. Counting only pending/in-progress made
    every run file an identical audit next to the last one (measured
    2026-10-06: 13 candidate audits for 3 drift events, 0 pending)."""
    mod = _import()
    goals = [
        _goal(),
        _audit("g-115-audit", status="candidate",
               title="Investigate: re-gate 1 drifted defer(s) g-304-11"),
    ]
    _patch_main(monkeypatch, mod, goals)
    calls = []
    _patch_add(monkeypatch, mod, calls)
    rc, res = _run_main(monkeypatch, mod, ["--apply", "--metrics-log", ""], capsys)
    assert rc == 0
    assert res["open_audit_goal_ids"] == ["g-115-audit"]
    assert res["uncovered_ids"] == []
    assert res["investigate_filed"] is None
    assert calls == []


def test_main_apply_dup_retry_with_override(monkeypatch, capsys):
    """ (mirrors 's sibling retry): a
    goal_duplication_blocked refusal on the first attempt triggers ONE
    justified X-Mind-Override-Duplication retry (the dup-gate can only
    match COMPLETED prior recurring audits here — the per-member dedup
    already proved no OPEN audit covers the filed ids)."""
    mod = _import()
    _patch_main(monkeypatch, mod, [_goal()])
    calls = []

    def fake_add(asp_id, record, source="world", overrides=None):
        calls.append({"overrides": overrides})
        if overrides is None:
            raise mod._rt.RtError(
                "blocked", status=409,
                body='{"error": "goal_duplication_blocked", '
                     '"gate": "goal-duplication-gate"}')
        return {"goal_id": "g-115-audit-override"}

    monkeypatch.setattr(mod._rt, "aspirations_add_goal", fake_add)
    rc, res = _run_main(monkeypatch, mod, ["--apply", "--metrics-log", ""], capsys)
    assert rc == 0
    assert res["investigate_filed"] == "g-115-audit-override"
    assert len(calls) == 2
    assert calls[0]["overrides"] is None
    assert "Duplication" in (calls[1]["overrides"] or {})


def test_main_apply_non_dup_error_surfaces_without_retry(monkeypatch, capsys):
    mod = _import()
    _patch_main(monkeypatch, mod, [_goal()])
    calls = []

    def fake_add(asp_id, record, source="world", overrides=None):
        calls.append({"overrides": overrides})
        raise mod._rt.RtError("daemon 500", status=500, body="internal error")

    monkeypatch.setattr(mod._rt, "aspirations_add_goal", fake_add)
    rc, res = _run_main(monkeypatch, mod, ["--apply", "--metrics-log", ""], capsys)
    assert rc == 0
    assert res["investigate_filed"] is None
    assert "investigate_error" in res
    assert len(calls) == 1  # no override retry on a non-duplication error


# ── moot-audit retirement () ────────────────────────────────────
#
# --apply closes an audit once none of the goals it lists is flagged. main()
# reads the clock itself, so these ledgers are dated from the real now.

QUIET_ROWS = [(30, []), (12, []), (1, [])]
# A literal, so building a fixture does not re-import the script (about 1 s).
AUDIT_SIGNAL = "investigate:defer-drift-audit"


def _listing_audit(goal_id, members, created_at="2026-10-01T00:00:00",
                   prose="", **kw):
    """An audit in the shape _build_investigate writes: since 2026-12-11 no
    goal id in the title, so its members are only the listing lines."""
    title = ("Investigate: defer date passed" if len(members) == 1
             else f"Investigate: {len(members)} defer dates passed")
    desc = ("Drifted goals (most-overdue first):\n"
            + "".join(f"  - {m} [asp-304] (world): deferred_until=x\n"
                      for m in members) + prose)
    g = {"id": goal_id, "status": "candidate", "title": title,
         "description": desc, "origin_signal": AUDIT_SIGNAL,
         "created_at": created_at}
    g.update(kw)
    return g


def _regated(goal_id):
    return _goal(id=goal_id, deferred_until="2099-01-01T00:00:00")


def _write_ledger(path, rows):
    """rows: (hours_ago, drifted_ids[, extra record keys])."""
    now = dt.datetime.now()
    lines = []
    for row in rows:
        ts = (now - dt.timedelta(hours=row[0])).isoformat(timespec="seconds")
        rec = {"ts": ts, "min_hours_past": 0.0,
               "drifted": [{"goal_id": i} for i in row[1]]}
        if len(row) > 2:
            rec.update(row[2])
        lines.append(json.dumps(rec))
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _queue():
    """One drifted goal, two re-gated ones, and four audits over them."""
    return [
        _goal(),
        _regated("g-304-20"),
        _regated("g-304-30"),
        _listing_audit("g-115-late", ["g-304-20"],
                       created_at="2026-11-02T00:00:00"),
        _listing_audit("g-115-busy", ["g-304-11"]),
        _listing_audit("g-115-flap", ["g-304-30"]),
        _listing_audit("g-115-early", ["g-304-20"],
                       created_at="2026-11-01T00:00:00",
                       outcome_note="found by hand"),
    ]


def _patch_store(monkeypatch, mod, world_goals, updates, fail_on=None):
    """A fake store behind both the scan and the pre-write re-read."""
    def read(source):
        goals = world_goals if source == "world" else []
        return [{"id": "asp-304", "goals": [dict(g) for g in goals]}]

    def update(goal_id, field, value, source="world"):
        if fail_on == (goal_id, field):
            raise mod._rt.RtError("daemon 400", status=400, body="gate refused")
        updates.append((goal_id, field, value, source))
        return {"goal": {"id": goal_id, "status": value["value"],
                         "outcome_note": value["outcome_note"]}}

    monkeypatch.setattr(mod, "_read_aspirations", read)
    monkeypatch.setattr(mod, "_is_owncloud_backend", lambda: False)
    monkeypatch.setattr(mod._rt, "aspirations_update_goal", update)
    _patch_add(monkeypatch, mod, [])   # never the real daemon


def _retire_run(monkeypatch, mod, capsys, ledger, *argv, **store):
    goals, updates = _queue(), []
    _patch_store(monkeypatch, mod, goals, updates, **store)
    rc, res = _run_main(monkeypatch, mod,
                        ["--metrics-log", str(ledger), *argv], capsys)
    assert rc == 0
    return res, updates


def test_audit_members_are_title_and_listing_ids_not_prose():
    mod = _import()
    assert mod.AUDIT_ORIGIN_SIGNAL == AUDIT_SIGNAL
    a = _listing_audit("g-115-1", ["g-304-11", "g-304-12-a"],
                       prose="Filed by the lane of g-115-11720, near g-9-9.\n")
    a["title"] += " g-304-13"                 # a title-only member
    a["description"] += "  - g-115-1 [asp-115] (world): its own id\n"
    assert mod._audit_members(a) == {"g-304-11", "g-304-12-a", "g-304-13"}


def test_keep_reason_names_each_thing_that_holds_an_audit_open():
    mod = _import()

    def base(**kw):
        return _listing_audit("g-115-1", ["g-304-20"], **kw)

    assert mod._keep_reason(base(), set(), set()) is None
    assert mod._keep_reason(base(status="pending"), set(), set()) is None
    assert mod._keep_reason(base(blocked_by=[]), set(), set()) is None
    for kw, why in (
            ({"status": "in-progress"}, "status"),
            ({"claimed_by_sid": "s"}, "claimed"),
            ({"claimed_by": "a"}, "claimed"),
            ({"defer_reason": "precondition_unmet: x"}, "held"),
            ({"deferred_until": "2099-01-01T00:00:00"}, "held"),
            ({"blocked_by": ["g-1-1"]}, "held")):
        assert mod._keep_reason(base(**kw), set(), set()) == why, kw
    unlisted = _audit("g-115-2", title="Investigate: re-gate", status="candidate")
    assert mod._keep_reason(unlisted, set(), set()) == "names-no-member"
    assert mod._keep_reason(base(), {"g-304-20"}, set()) == "member-flagged-now"
    assert (mod._keep_reason(base(), set(), {"g-304-20"})
            == "member-drifted-in-window")


def test_ledger_window_needs_two_runs_inside_and_one_older(tmp_path):
    mod = _import()
    now = dt.datetime.now()
    p = tmp_path / "ledger.jsonl"
    assert mod._ledger_window(None, now, 24) == (set(), 0, False)
    assert mod._ledger_window(p, now, 24) == (set(), 0, False)   # no file
    _write_ledger(p, [(30, []), (1, [])])
    assert mod._ledger_window(p, now, 24)[1:] == (1, False)
    _write_ledger(p, [(12, []), (1, [])])
    assert mod._ledger_window(p, now, 24)[1:] == (2, False)      # none older
    _write_ledger(p, [(30, ["g-304-40"]), (12, ["g-304-15"]), (1, [])])
    p.write_text("not json\n" + p.read_text(encoding="utf-8"), encoding="utf-8")
    assert mod._ledger_window(p, now, 24) == ({"g-304-15"}, 2, True)


def test_ledger_window_ignores_runs_made_with_a_filter(tmp_path):
    mod = _import()
    p = _write_ledger(tmp_path / "ledger.jsonl", [
        (30, []), (12, []), (1, ["g-304-15"], {"min_hours_past": 5.0})])
    assert mod._ledger_window(p, dt.datetime.now(), 24) == (set(), 1, False)


def test_ledger_window_pulls_the_shared_ledger_before_reading(tmp_path, monkeypatch):
    mod = _import()
    p = tmp_path / "ledger.jsonl"

    class Pull:
        def refresh(self, path):
            _write_ledger(Path(path), QUIET_ROWS)

    monkeypatch.setattr(mod, "get_backend", Pull)
    assert mod._ledger_window(p, dt.datetime.now(), 24) == (set(), 2, True)


def test_ledger_window_unpullable_ledger_certifies_nothing(tmp_path, monkeypatch):
    mod = _import()
    p = _write_ledger(tmp_path / "ledger.jsonl", QUIET_ROWS)

    class Down:
        def refresh(self, path):
            raise OSError("store unreachable")

    monkeypatch.setattr(mod, "get_backend", Down)
    assert mod._ledger_window(p, dt.datetime.now(), 24) == (set(), 0, False)


def test_retire_note_states_its_evidence_and_keeps_a_prior_note():
    mod = _import()
    note = mod._retire_note(["g-1-1"], NOW, 24, 3, "found by hand")
    assert note.startswith(mod.RETIRE_PREFIX) and "g-1-1" in note
    assert "3 lane runs" in note and "last 24 h" in note
    assert note.endswith("PRESERVED prior outcome_note:\nfound by hand")
    assert "PRESERVED" not in mod._retire_note(["g-1-1"], NOW, 24, 3, "  ")


def test_main_apply_retires_moot_audits_oldest_first(tmp_path, monkeypatch, capsys):
    mod = _import()
    ledger = _write_ledger(tmp_path / "ledger.jsonl",
                           [(30, []), (12, ["g-304-30"]), (1, [])])
    res, updates = _retire_run(monkeypatch, mod, capsys, ledger,
                               "--apply", "--retire-limit", "1")
    assert res["audits_moot"] == ["g-115-early", "g-115-late"]
    assert res["audits_kept"] == {"member-flagged-now": 1,
                                  "member-drifted-in-window": 1}
    assert res["audits_retired"] == [
        {"goal_id": "g-115-early", "members": ["g-304-20"]}]
    # One write carries both, so no audit closes without its evidence.
    assert [(u[0], u[1], u[3]) for u in updates] == [
        ("g-115-early", "status", "world")]
    sent = updates[0][2]
    assert sent["value"] == "skipped"
    assert sent["outcome_note"].startswith(mod.RETIRE_PREFIX)
    assert "found by hand" in sent["outcome_note"]
    last = json.loads(ledger.read_text(encoding="utf-8").splitlines()[-1])
    assert last["audits_retired"] == ["g-115-early"]


def test_main_dry_run_lists_moot_audits_and_writes_nothing(tmp_path, monkeypatch, capsys):
    mod = _import()
    ledger = _write_ledger(tmp_path / "ledger.jsonl", QUIET_ROWS)
    res, updates = _retire_run(monkeypatch, mod, capsys, ledger)
    assert res["audits_moot"] == ["g-115-flap", "g-115-early", "g-115-late"]
    assert res["retire_skipped"] is None
    assert res["audits_retired"] == [] and updates == []


def test_main_apply_retires_nothing_when_it_cannot_judge(tmp_path, monkeypatch, capsys):
    mod = _import()
    full = _write_ledger(tmp_path / "ledger.jsonl", QUIET_ROWS)
    thin = _write_ledger(tmp_path / "thin.jsonl", [(1, [])])
    for ledger, extra, why in (
            ("", (), "does not cover"),
            (thin, (), "does not cover"),
            (full, ("--retire-limit", "0"), "disabled"),
            (full, ("--min-hours-past", "1"), "min-hours-past")):
        res, updates = _retire_run(monkeypatch, mod, capsys, ledger,
                                   "--apply", *extra)
        assert why in res["retire_skipped"], (ledger, extra)
        assert res["audits_moot"] == [] and updates == [], (ledger, extra)


def _patch_changed_since_scan(monkeypatch, mod, changes):
    """The re-read shows each goal in `changes` with those fields added."""
    real = mod._reread_goal_authoritative

    def reread(source, goal_id):
        goal, provenance = real(source, goal_id)
        return dict(goal, **changes.get(goal_id, {})), provenance

    monkeypatch.setattr(mod, "_reread_goal_authoritative", reread)


def test_main_apply_refusal_does_not_spend_the_limit(tmp_path, monkeypatch, capsys):
    mod = _import()
    ledger = _write_ledger(tmp_path / "ledger.jsonl", QUIET_ROWS)
    _patch_changed_since_scan(monkeypatch, mod, {
        "g-115-flap": {"claimed_by_sid": "another-session"}})
    res, updates = _retire_run(monkeypatch, mod, capsys, ledger,
                               "--apply", "--retire-limit", "2")
    assert [r["goal_id"] for r in res["audit_retire_refused"]] == ["g-115-flap"]
    assert "claim in flight" in res["audit_retire_refused"][0]["reason"]
    assert [r["goal_id"] for r in res["audits_retired"]] == [
        "g-115-early", "g-115-late"]
    assert {u[0] for u in updates} == {"g-115-early", "g-115-late"}


def test_main_apply_refusals_reaching_the_limit_end_the_run(tmp_path, monkeypatch, capsys):
    mod = _import()
    ledger = _write_ledger(tmp_path / "ledger.jsonl", QUIET_ROWS)
    _patch_changed_since_scan(monkeypatch, mod, {
        "g-115-flap": {"status": "in-progress"},
        "g-115-early": {"defer_reason": "precondition_unmet: new hold"}})
    res, updates = _retire_run(monkeypatch, mod, capsys, ledger,
                               "--apply", "--retire-limit", "2")
    refused = {r["goal_id"]: r["reason"] for r in res["audit_retire_refused"]}
    assert "status changed" in refused["g-115-flap"]
    assert refused["g-115-early"] == "held"
    assert res["audits_retired"] == [] and updates == []


def test_main_apply_failed_write_is_reported_not_counted(tmp_path, monkeypatch, capsys):
    mod = _import()
    ledger = _write_ledger(tmp_path / "ledger.jsonl", QUIET_ROWS)
    res, updates = _retire_run(monkeypatch, mod, capsys, ledger,
                               "--apply", "--retire-limit", "1",
                               fail_on=("g-115-flap", "status"))
    assert res["audits_retired"] == [] and updates == []
    reason = res["audit_retire_refused"][0]["reason"]
    assert reason.startswith("write failed") and "gate refused" in reason


def test_main_apply_unconfirmed_write_is_refused(tmp_path, monkeypatch, capsys):
    """A daemon that stores the status but drops the note is not a retirement."""
    mod = _import()
    ledger = _write_ledger(tmp_path / "ledger.jsonl", QUIET_ROWS)
    goals = _queue()
    _patch_store(monkeypatch, mod, goals, [])
    monkeypatch.setattr(mod._rt, "aspirations_update_goal",
                        lambda *a, **k: {"goal": {"status": "skipped"}})
    rc, res = _run_main(monkeypatch, mod,
                        ["--apply", "--retire-limit", "1",
                         "--metrics-log", str(ledger)], capsys)
    assert res["audits_retired"] == []
    assert res["audit_retire_refused"][0]["reason"].startswith(
        "write not confirmed")


def test_main_apply_stops_starting_writes_after_the_time_budget(tmp_path, monkeypatch, capsys):
    mod = _import()
    ledger = _write_ledger(tmp_path / "ledger.jsonl", QUIET_ROWS)
    clock = [0.0]
    monkeypatch.setattr(mod, "time",
                        types.SimpleNamespace(monotonic=lambda: clock[0]))
    for budget, retired in (("20", 1), ("60", 3)):
        goals, updates = _queue(), []
        _patch_store(monkeypatch, mod, goals, updates)
        slow = mod._rt.aspirations_update_goal

        def write(*a, _slow=slow, **k):
            clock[0] += 25.0                   # a loaded box
            return _slow(*a, **k)

        monkeypatch.setattr(mod._rt, "aspirations_update_goal", write)
        rc, res = _run_main(monkeypatch, mod,
                            ["--apply", "--retire-budget-seconds", budget,
                             "--metrics-log", str(ledger)], capsys)
        assert len(res["audits_retired"]) == retired, budget
