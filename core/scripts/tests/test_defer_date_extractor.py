"""test_defer_date_extractor.py — extractor unit tests + cmd_update_goal wiring.

Covers LifingPolls plan item 5 (2026-05-08): when a defer_reason narrative
contains a date phrase and deferred_until is null, cmd_update_goal must
auto-set deferred_until via defer-date-extractor.py.

Lanes:
  1. Pure extractor — 6 phrasings + the no-match case
  2. Wiring — cmd_update_goal sets both fields atomically when only
     defer_reason is supplied
  3. Wiring — caller-supplied deferred_until is preserved (extractor skipped)
  4. Wiring — clearing defer_reason does NOT clear an unrelated deferred_until
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
EXTRACTOR = CORE_SCRIPTS / "defer-date-extractor.py"


def run_extractor(text: str, now: str = "2026-05-08T12:00:00") -> dict:
    proc = subprocess.run(
        [sys.executable, str(EXTRACTOR), text, "--now", now],
        capture_output=True, text=True, timeout=10,
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout.strip())


# ---- Lane 1: extractor patterns -------------------------------------------


def test_iso_date():
    r = run_extractor("Not before 2026-07-14")
    assert r["matched"]
    assert r["deferred_until"] == "2026-07-14T00:00:00"
    assert r["pattern"] == "iso_date"


def test_month_day_year():
    r = run_extractor("after July 14, 2026")
    assert r["matched"]
    assert r["deferred_until"] == "2026-07-14T00:00:00"
    assert r["pattern"] == "month_day_year"


def test_day_month_year():
    r = run_extractor("Defer until 14 March 2027 for reasons",
                      now="2026-05-08T12:00:00")
    assert r["matched"]
    assert r["deferred_until"] == "2027-03-14T00:00:00"
    assert r["pattern"] == "day_month_year"


def test_relative_in_n():
    r = run_extractor("in 7 days")
    assert r["matched"]
    assert r["deferred_until"] == "2026-05-15T12:00:00"
    assert r["pattern"] == "relative_in_n"


def test_relative_tomorrow():
    r = run_extractor("tomorrow we restart")
    assert r["matched"]
    assert r["deferred_until"] == "2026-05-09T12:00:00"
    assert r["pattern"] == "relative_tomorrow"


def test_no_match():
    r = run_extractor("waiting on partner sign-off")
    assert not r["matched"]
    assert r["deferred_until"] is None


def test_past_date_skipped():
    """A date in the past is NOT a future defer; skip it."""
    r = run_extractor("Last reviewed 2020-01-01", now="2026-05-08T12:00:00")
    assert not r["matched"]


def test_earliest_future_wins():
    """Multiple future dates → earliest wins (most conservative defer)."""
    r = run_extractor("between 2026-09-01 and 2026-06-15")
    assert r["matched"]
    assert r["deferred_until"] == "2026-06-15T00:00:00"


# ---- Lane 1b: due-date disambiguation () ------------------------
# A "by <date> deadline" is a DUE date (work happens BEFORE it), NOT a
# start-after date. It must NOT become deferred_until — that would freeze the
# goal until its own deadline. Near-miss:  ARC final-submission.
# Only absolute dates are guarded; start-after phrasings still match.


def test_due_by_iso_not_matched():
    """'by the <iso-date> deadline' is a due date — not a deferred_until."""
    r = run_extractor(
        "submit best-available progress-proxy by the 2026-11-02 deadline")
    assert not r["matched"]
    assert r["deferred_until"] is None


def test_due_by_iso_no_deadline_word_not_matched():
    """Bare 'by <iso-date>' (no trailing 'deadline') is still a due date."""
    r = run_extractor("due by 2026-12-01")
    assert not r["matched"]


def test_deadline_after_date_not_matched():
    """'<iso-date> deadline' (marker follows the date) is a due date."""
    r = run_extractor("2026-11-02 deadline for the final submission")
    assert not r["matched"]


def test_due_by_month_name_not_matched():
    """Due-by guard also covers month-name dates, not just ISO."""
    r = run_extractor("ship by December 1, 2026")
    assert not r["matched"]


def test_no_later_than_not_matched():
    """'no later than <date>' is a due-by phrasing → not a deferred_until."""
    r = run_extractor("complete no later than 2026-09-01")
    assert not r["matched"]


def test_until_still_matches_despite_due_guard():
    """Start-after 'until <date>' must STILL match after the due-date guard."""
    r = run_extractor("waiting until 2026-08-01 for the flagger to accrue 30d")
    assert r["matched"]
    assert r["deferred_until"] == "2026-08-01T00:00:00"
    assert r["pattern"] == "iso_date"


def test_not_before_still_matches_despite_due_guard():
    """'not before <date>' (start-after) is unaffected by the due-date guard."""
    r = run_extractor("Not before 2026-07-14")
    assert r["matched"]
    assert r["deferred_until"] == "2026-07-14T00:00:00"


# ---- Lane 2-4: wiring through cmd_update_goal ------------------------------
# Direct-import the module + use a temp WORLD_DIR so we don't touch live state.


def _make_test_aspirations(tmp: Path):
    """Seed a minimal world/aspirations.jsonl with one goal."""
    world = tmp / "world"
    world.mkdir()
    asp = {
        "id": "asp-100",
        "title": "Test asp",
        "motivation": "Test motivation",
        "scope": "project",
        "priority": "MEDIUM",
        "status": "active",
        "created": "2026-05-08T12:00:00",
        "goals": [{
            "id": "g-100-01",
            "title": "Test goal",
            "description": "Test goal for defer-date wiring",
            "status": "pending",
            "priority": "MEDIUM",
            "deferred_until": None,
            "defer_reason": None,
            "blocked_by": [],
            "verification": {"outcomes": ["x"], "checks": [], "preconditions": []},
            "origin_signal": "user_directive",
            "achievedCount": 0,
            "participants": ["agent"],
        }],
    }
    (world / "aspirations.jsonl").write_text(
        json.dumps(asp, ensure_ascii=False) + "\n", encoding="utf-8")
    (world / "aspirations-archive.jsonl").write_text("", encoding="utf-8")
    return world


def _run_update(world: Path, goal_id: str, field: str, value: str,
                extra_args: list | None = None) -> tuple[int, str, str]:
    """Run aspirations.py update-goal as subprocess against tmp world."""
    import os
    env = os.environ.copy()
    env["MIND_WORLD"] = str(world)
    env["MIND_META"] = str(world.parent / "meta")
    env["MIND_AGENT"] = env.get("MIND_AGENT", "alpha")
    args = [sys.executable, str(CORE_SCRIPTS / "aspirations.py"),
            "update-goal", goal_id, field, value]
    if extra_args:
        args.extend(extra_args)
    proc = subprocess.run(args, capture_output=True, text=True,
                          timeout=15, env=env)
    return proc.returncode, proc.stdout, proc.stderr


def _read_goal(world: Path, goal_id: str) -> dict:
    text = (world / "aspirations.jsonl").read_text(encoding="utf-8")
    for line in text.splitlines():
        if not line.strip():
            continue
        asp = json.loads(line)
        for g in asp.get("goals", []):
            if g.get("id") == goal_id:
                return g
    raise KeyError(goal_id)


def test_wiring_auto_sets_deferred_until():
    """Setting defer_reason with embedded date auto-sets deferred_until."""
    with tempfile.TemporaryDirectory() as tmpd:
        tmp = Path(tmpd)
        world = _make_test_aspirations(tmp)
        # Bypass capability-gate via blocker_ref + force-unstructured-defer
        # is not needed because "Not before <date>" doesn't name a capability.
        # The blocker_ref check WILL fire — we pass --blocker-ref to satisfy it.
        rc, out, err = _run_update(
            world, "g-100-01", "defer_reason", "Not before 2027-01-15",
            ["--blocker-ref",
             '{"type":"external-service","external_id":"upstream-api"}']
        )
        assert rc == 0, f"rc={rc}\nstdout={out}\nstderr={err}"
        g = _read_goal(world, "g-100-01")
        assert g["defer_reason"] == "Not before 2027-01-15"
        assert g["deferred_until"] == "2027-01-15T00:00:00"


def test_wiring_no_date_no_change():
    """defer_reason without a date phrase leaves deferred_until null."""
    with tempfile.TemporaryDirectory() as tmpd:
        tmp = Path(tmpd)
        world = _make_test_aspirations(tmp)
        rc, out, err = _run_update(
            world, "g-100-01", "defer_reason",
            "partner agent has not responded",
            ["--blocker-ref",
             '{"type":"partner-response","external_id":"bravo"}']
        )
        assert rc == 0, f"rc={rc}\nstdout={out}\nstderr={err}"
        g = _read_goal(world, "g-100-01")
        assert g["defer_reason"] == "partner agent has not responded"
        assert g["deferred_until"] is None


def test_wiring_clear_defer_reason():
    """Clearing defer_reason does not clobber deferred_until."""
    with tempfile.TemporaryDirectory() as tmpd:
        tmp = Path(tmpd)
        world = _make_test_aspirations(tmp)
        # Set both via the auto-extract path
        rc, _, err = _run_update(
            world, "g-100-01", "defer_reason", "Not before 2027-06-15",
            ["--blocker-ref",
             '{"type":"external-service","external_id":"upstream-svc-z"}']
        )
        assert rc == 0, err
        # Clear defer_reason
        rc, _, err = _run_update(world, "g-100-01", "defer_reason", "null")
        assert rc == 0, err
        g = _read_goal(world, "g-100-01")
        assert g["defer_reason"] is None
        # deferred_until is preserved — clearing reason only drops blocker_ref
        # and defer_reason_set_at, not the time gate. The selector will still
        # filter the goal until the time passes.
        assert g["deferred_until"] == "2027-06-15T00:00:00"


if __name__ == "__main__":
    import pytest
    sys.exit(pytest.main([__file__, "-v"]))


# ---- : an ISO timestamp with a time of day --------------------

def _iso(text: str, now: str = "2026-09-27T00:00:00") -> dict:
    return run_extractor(text, now)


def test_iso_timestamp_with_z_keeps_its_time_of_day():
    r = _iso("Not before 2026-09-28T11:22:47Z.")
    assert r["matched"] is True and r["deferred_until"] == "2026-09-28T11:22:47", r


def test_iso_timestamp_without_seconds_keeps_its_time_of_day():
    r = _iso("Not before 2026-09-28T11:22.")
    assert r["matched"] is True and r["deferred_until"] == "2026-09-28T11:22:00", r


def test_a_plain_iso_date_still_matches_at_midnight():
    r = _iso("Not before 2026-09-28.")
    assert r["matched"] is True and r["deferred_until"] == "2026-09-28T00:00:00", r


# ---- : `resolves_by <date>` is a due date, not a start-after date ----

def test_underscore_due_field_names_are_due_dates():
    for wording in ("resolves_by 2026-12-11", "resolves_by: 2026-12-11",
                    "expires_by 2026-12-11", "due_by 2026-12-11"):
        r = run_extractor(f"precondition_unmet: x ({wording})")
        assert r["matched"] is False, (wording, r)


def test_start_after_wordings_still_match_beside_the_underscore_fix():
    for wording in ("Not before 2026-12-11", "until 2026-12-11", "after 2026-12-11",
                    "resolves_no_earlier_than 2026-12-11"):
        r = run_extractor(f"precondition_unmet: x ({wording})")
        assert r["matched"] is True and r["deferred_until"] == "2026-12-11T00:00:00", (wording, r)

# ---- : a defer_reason rewrite over a LAPSED deferred_until ----------

def _seed_gate(world: Path, value):
    p = world / "aspirations.jsonl"
    asp = json.loads(p.read_text(encoding="utf-8").splitlines()[0])
    asp["goals"][0]["deferred_until"] = value
    p.write_text(json.dumps(asp, ensure_ascii=False) + "\n", encoding="utf-8")


_REF = ["--blocker-ref", '{"type":"partner-response","external_id":"bravo"}']


def test_regate_unit_decisions():
    from datetime import datetime
    sys.path.insert(0, str(CORE_SCRIPTS))
    from gates.defer_date import regate
    now = datetime(2026, 11, 24, 12, 0, 0)
    assert regate(None, "no date here", now)["action"] == "none"
    assert regate(None, "Not before 2027-01-15", now)["action"] == "set"
    # a gate still in the future wins over the new prose (caller-supplied wins)
    r = regate("2027-03-01T00:00:00", "Not before 2027-01-15", now)
    assert (r["action"], r["deferred_until"]) == ("keep", "2027-03-01T00:00:00")
    # a lapsed gate is replaced by a future date in the new text, else cleared
    r = regate("2026-11-01T00:00:00", "Not before 2027-01-15", now)
    assert (r["action"], r["deferred_until"]) == ("replace", "2027-01-15T00:00:00")
    r = regate("2026-11-01T00:00:00", "re-derived: partner still silent", now)
    assert (r["action"], r["deferred_until"]) == ("clear", None)
    # an unparseable gate is not touched
    assert regate("soon", "Not before 2027-01-15", now)["action"] == "keep"


def test_regate_decides_an_offset_bearing_gate_instead_of_raising():
    """: a stored gate carrying a Z or a numeric offset is decided like a naive one.

    regate used to parse str(existing).replace("Z", ""), which leaves +00:00 and -05:00 AWARE, and
    `aware <= naive now` raised TypeError out of both defer_reason writers (guard-1398, guard-4372).
    Every gate below sits a day or more from `now`, so the verdict does not depend on the box's
    local zone: parse_naive_iso converts an aware value to local naive time.
    """
    from datetime import datetime
    sys.path.insert(0, str(CORE_SCRIPTS))
    from gates.defer_date import regate
    now = datetime(2026, 11, 24, 12, 0, 0)
    for lapsed in ("2026-11-01T00:00:00+00:00", "2026-11-01T00:00:00-05:00",
                   "2026-11-01T00:00:00Z", "2026-11-01T00:00:00"):
        r = regate(lapsed, "re-derived: partner still silent", now)
        assert (r["action"], r["deferred_until"]) == ("clear", None), lapsed
        r = regate(lapsed, "Not before 2027-01-15", now)
        assert (r["action"], r["deferred_until"]) == ("replace", "2027-01-15T00:00:00"), lapsed
    for future in ("2027-03-01T00:00:00+00:00", "2027-03-01T00:00:00-05:00",
                   "2027-03-01T00:00:00Z"):
        r = regate(future, "Not before 2027-01-15", now)
        assert (r["action"], r["deferred_until"]) == ("keep", future), future
    # the measured repro, an hour before now: whichever side the local zone puts it, it returns
    r = regate("2026-11-24T20:00:00+00:00", "no date here", datetime(2026, 11, 24, 21, 0, 0))
    assert r["action"] in ("clear", "keep")


def test_regate_leaves_an_unparseable_gate_alone():
    from datetime import datetime
    sys.path.insert(0, str(CORE_SCRIPTS))
    from gates.defer_date import regate
    now = datetime(2026, 11, 24, 12, 0, 0)
    for junk in ("soon", "2026-13-45T00:00:00", "null"):
        r = regate(junk, "Not before 2027-01-15", now)
        assert (r["action"], r["deferred_until"]) == ("keep", junk), junk


def test_wiring_lapsed_offset_gate_is_cleared_when_the_new_reason_has_no_date():
    # : the lapsed-gate rewrite below, over a gate stored with a numeric offset.
    # Before the fix regate raised TypeError and the write failed.
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_test_aspirations(Path(tmpd))
        _seed_gate(world, "2026-01-01T00:00:00+00:00")
        rc, out, err = _run_update(world, "g-100-01", "defer_reason",
                                   "re-derived today: partner still silent", _REF)
        assert rc == 0, f"rc={rc}\nstdout={out}\nstderr={err}"
        g = _read_goal(world, "g-100-01")
        assert g["defer_reason"] == "re-derived today: partner still silent"
        assert g["deferred_until"] is None


def test_wiring_lapsed_gate_is_cleared_when_the_new_reason_has_no_date():
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_test_aspirations(Path(tmpd))
        _seed_gate(world, "2026-01-01T00:00:00")
        rc, out, err = _run_update(world, "g-100-01", "defer_reason",
                                   "re-derived today: partner still silent", _REF)
        assert rc == 0, f"rc={rc}\nstdout={out}\nstderr={err}"
        g = _read_goal(world, "g-100-01")
        assert g["defer_reason"] == "re-derived today: partner still silent"
        assert g["deferred_until"] is None


def test_wiring_lapsed_gate_is_replaced_by_a_future_date_in_the_new_reason():
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_test_aspirations(Path(tmpd))
        _seed_gate(world, "2026-01-01T00:00:00")
        rc, out, err = _run_update(world, "g-100-01", "defer_reason",
                                   "Not before 2037-02-03", _REF)
        assert rc == 0, f"rc={rc}\nstdout={out}\nstderr={err}"
        assert _read_goal(world, "g-100-01")["deferred_until"] == "2037-02-03T00:00:00"


def test_wiring_future_gate_is_kept_when_the_reason_is_rewritten():
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_test_aspirations(Path(tmpd))
        _seed_gate(world, "2037-06-01T00:00:00")
        rc, out, err = _run_update(world, "g-100-01", "defer_reason",
                                   "re-derived today: partner still silent", _REF)
        assert rc == 0, f"rc={rc}\nstdout={out}\nstderr={err}"
        assert _read_goal(world, "g-100-01")["deferred_until"] == "2037-06-01T00:00:00"


# ---- : a date the reason names as its safety NET is not a not-before ----
# A net is the latest moment a wait may last, and the stored wait enforces it itself.
# Copied into deferred_until it became a not-before: goal-selector and
# precondition-defer-recheck skipped the goal until then, so a wait that passed early could
# not wake it. Measured 2026-12-14: 11 pending world goals carried deferred_until == their net.

_NOW_NET = "2026-12-01T12:00:00"


def test_a_net_date_is_not_a_not_before():
    for text in ("precondition_unmet: waits on the PR 123 merge; net 2026-12-20T17:40Z",
                 "precondition_unmet: stored wait pc-1, safety net 2026-12-22T12:00:00",
                 "precondition_unmet: fix commit on origin/main (net 2026-12-16)",
                 "precondition_unmet: wait re-keyed to a 2026-12-18 net",
                 "precondition_unmet: waits on the reply; Net: 2026-12-20",
                 "precondition_unmet: waits on the reply; safety net Dec 20, 2026"):
        r = run_extractor(text, now=_NOW_NET)
        assert r["matched"] is False, (text, r)


def test_a_real_not_before_still_pairs_beside_a_net():
    r = run_extractor("precondition_unmet: re-census at/after 2026-12-15T06:00Z; "
                      "net 2026-12-20T17:40Z", now=_NOW_NET)
    assert (r["matched"], r["deferred_until"]) == (True, "2026-12-15T06:00:00"), r
    # a parenthesised net after a date leaves that date alone
    r = run_extractor("re-probe at 2026-12-15T06:00Z (net 2026-12-16)", now=_NOW_NET)
    assert (r["matched"], r["deferred_until"]) == (True, "2026-12-15T06:00:00"), r


def test_net_must_be_the_whole_word():
    for text in ("network cutover after 2026-12-20", "subnet 2026-12-20 opens",
                 "2026-12-20 network window"):
        r = run_extractor(text, now=_NOW_NET)
        assert (r["matched"], r["deferred_until"]) == (True, "2026-12-20T00:00:00"), (text, r)


def test_regate_derives_no_gate_from_a_net():
    from datetime import datetime
    sys.path.insert(0, str(CORE_SCRIPTS))
    from gates.defer_date import regate
    now = datetime(2026, 12, 1, 12, 0, 0)
    text = "precondition_unmet: waits on the PR 123 merge; net 2026-12-20T17:40Z"
    assert regate(None, text, now)["action"] == "none"
    # a lapsed gate under a net-only reason is cleared, never replaced by the net
    r = regate("2026-11-20T00:00:00", text, now)
    assert (r["action"], r["deferred_until"]) == ("clear", None)


def test_wiring_a_net_in_a_precondition_defer_sets_no_gate():
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_test_aspirations(Path(tmpd))
        reason = "precondition_unmet: partner agent has not responded; net 2037-03-01T17:40Z"
        rc, out, err = _run_update(world, "g-100-01", "defer_reason", reason, _REF)
        assert rc == 0, f"rc={rc}\nstdout={out}\nstderr={err}"
        g = _read_goal(world, "g-100-01")
        assert g["defer_reason"] == reason
        assert g["deferred_until"] is None
