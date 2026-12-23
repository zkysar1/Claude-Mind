"""completion_digest.py -- the user-facing digest the completion report emails.

User direction 2026-08-17: "make them easier to read, be sure everything I need
to quickly understand how it has been going is in there". These pin the parts
that carry that: the asks come first and are NAMED, batch closes are labelled
rather than counted as throughput, and the digest is deterministic from the
stores. Hermetic: a tmp world, agents_root/pending-questions/pipeline/team-state
stubbed so nothing live is read.
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))

import completion_digest as cd  # noqa: E402

NOW = datetime(2026, 8, 17, 1, 0, 0)
SINCE = NOW - timedelta(hours=48)


def _goal(gid, status="completed", **kw):
    g = {"id": gid, "title": kw.pop("title", f"Goal {gid}"), "status": status, "priority": "MEDIUM",
         "created_at": (NOW - timedelta(days=kw.pop("age_d", 3))).isoformat()}
    g.update(kw)
    return g


class _Ran:
    """A subprocess result that SUCCEEDED and returned `out`."""

    def __init__(self, out: str = "", rc: int = 0):
        self.returncode = rc
        self.stdout = out
        self.stderr = ""


def _bash_ok_empty(script, *args, **kw):
    """Default stub: the pending-questions read RUNS CLEAN and finds nothing.

    It must be distinguishable from a FAILED read (g-001-04 / zeta F2): returning
    None for every call — as this fixture did until 2026-09-20 — meant every test
    in this file exercised the DEGRADED path while asserting the all-clear text,
    so the laundering the fix removes was the pinned behaviour. Pipeline and
    team-state stay dead (None); no test here asserts on them.
    """
    if str(script).endswith("pending-questions-read.sh"):
        return _Ran("[]")
    return None


@pytest.fixture
def world(tmp_path, monkeypatch):
    agents = tmp_path / "agents"
    (agents / "alpha").mkdir(parents=True)
    (agents / "alpha" / "aspirations.jsonl").write_text("")
    monkeypatch.setattr(cd, "agents_root", lambda: agents)
    monkeypatch.setattr(cd, "_bash", _bash_ok_empty)  # pqs clean-empty; pipeline/team-state dead
    w = tmp_path / "world"
    w.mkdir()
    return w


def _write(world, asps):
    (world / "aspirations.jsonl").write_text("\n".join(json.dumps(a) for a in asps) + "\n")


def test_asks_are_named_first_and_oldest_first(world):
    _write(world, [{
        "id": "asp-1", "title": "Ship it", "status": "active", "goals": [
            _goal("g-1-1", "pending", participants=["agent", "user"], user_leg_scope="credential", age_d=10),
            _goal("g-1-2", "pending", participants=["agent", "user"], age_d=2),
            _goal("g-1-3", "pending", defer_reason="human_blocked: needs your GUI click", age_d=5),
            _goal("g-1-4", "completed", completed_at=(NOW - timedelta(hours=3)).isoformat(), completed_by="alpha",
                  outcome_class="deep", completed_by_sid="aaaa1111"),
        ]}])
    data = cd.gather(world, "alpha", SINCE, NOW, 10)
    assert [n["id"] for n in data["needs"]] == ["g-1-1", "g-1-3", "g-1-2"]
    md = cd.render(data, agent="alpha", since=SINCE, now=NOW, notes="", max_items=10)
    assert md.index("## Needs you") < md.index("## Done this window")
    assert "1. **g-1-1**" in md and "NEEDS FROM YOU: credential" in md
    assert "human-gated" in md and "needs your GUI click" in md
    assert "our bug" in md  # g-1-2 has no scope recorded -- say so, do not hide it
    assert "- Done: **1** goals" in md and "alpha 1" in md


def test_batch_close_is_labelled_not_counted_as_throughput(world):
    goals = [_goal(f"g-2-{i}", "completed", completed_at=(NOW - timedelta(hours=5, minutes=i // 4)).isoformat(),
                   completed_by="alpha", completed_by_sid="bulk0001") for i in range(40)]
    goals += [_goal(f"g-2-9{i}", "completed", completed_at=(NOW - timedelta(hours=20 + i)).isoformat(),
                    completed_by="zeta", completed_by_sid=f"z{i}") for i in range(3)]
    _write(world, [{"id": "asp-2", "title": "Bulk", "status": "active", "goals": goals}])
    data = cd.gather(world, "alpha", SINCE, NOW, 10)
    assert len(data["batches"]) == 1 and data["batches"][0]["n"] == 40 and data["batches"][0]["by"] == "alpha"
    assert sum(1 for d in data["done"] if d["batch"]) == 40
    md = cd.render(data, agent="alpha", since=SINCE, now=NOW, notes="", max_items=10)
    assert "- Done: **3** goals" in md and "zeta 3" in md
    assert "Also **40** batch-closed" in md and "not today's throughput" in md
    assert "## Done this window (3 + 40 batch-closed)" in md


def test_blocked_shows_cause_and_what_it_holds_up(world):
    _write(world, [{"id": "asp-3", "title": "Deps", "status": "active", "goals": [
        _goal("g-3-1", "blocked", title="Root cause goal", defer_reason="precondition_unmet: vendor outage"),
        _goal("g-3-2", "pending", blocked_by=["g-3-1"]),
        _goal("g-3-3", "pending", blocked_by=["g-3-1"]),
    ]}])
    data = cd.gather(world, "alpha", SINCE, NOW, 10)
    md = cd.render(data, agent="alpha", since=SINCE, now=NOW, notes="", max_items=10)
    assert "## Blocked" in md and "g-3-1" in md and "holds up 2 goal(s)" in md and "vendor outage" in md


def test_notes_are_bounded_and_nothing_waiting_is_said_plainly(world):
    _write(world, [{"id": "asp-4", "title": "Quiet", "status": "active", "goals": [_goal("g-4-1", "pending")]}])
    data = cd.gather(world, "alpha", SINCE, NOW, 10)
    # 50 > _NOTES_MAX_LINES (40), so the bound is actually exercised. This pinned
    # 30-vs-12 until 2026-09-16:  RAISED the cap 12 -> 40 after a
    # production email truncated mid-word, and left this assertion behind — so the
    # test was red on HEAD and pinning a bound the code had deliberately retired.
    # Both halves are asserted now, because guard-3976/guard-3698 made the MARKER
    # the load-bearing half: an unannounced cut is the defect, not the cut itself.
    notes = "\n".join(f"note line {i}" for i in range(50))
    md = cd.render(data, agent="alpha", since=SINCE, now=NOW, notes=notes, max_items=10)
    assert "Nothing is waiting on you right now." in md
    assert "note line 39" in md and "note line 40" not in md  # <=40 lines
    assert "TRUNCATED" in md  # the cut is announced, never silent


def test_cli_writes_out_file_and_wrapper_exists(world, tmp_path):
    _write(world, [{"id": "asp-5", "title": "CLI", "status": "active", "goals": [
        _goal("g-5-1", "completed", completed_at=(NOW - timedelta(hours=1)).isoformat(), completed_by="echo")]}])
    out = tmp_path / "digest.md"
    rc = cd.main(["--agent", "echo", "--since", SINCE.isoformat(), "--world", str(world), "--out", str(out)])
    assert rc == 0 and out.exists()
    assert out.read_text().startswith("# Fleet digest — ")
    assert (SCRIPTS / "completion-digest.sh").exists()


def test_cli_printed_sizes_are_the_bytes_on_disk(world, tmp_path, capsys):
    # The "wrote ... (N bytes)" line is the number a reader sets beside `wc -c`. It
    # printed len() of the str, which counts CHARACTERS: 19,981 and 65,698 against
    # 20,272 and 65,944 bytes on disk ( alpha, 2026-12-19), and the gap was
    # first read as a rewrite of the files. The notes carry a multi-byte character so
    # the two quantities differ whatever the digest body holds.
    import re
    _write(world, [{"id": "asp-7", "title": "Bytes", "status": "active", "goals": [
        _goal("g-7-1", "completed", completed_at=(NOW - timedelta(hours=1)).isoformat(), completed_by="echo")]}])
    notes = tmp_path / "notes.md"
    notes.write_text("caf\u00e9 note", encoding="utf-8")
    md, html = tmp_path / "digest.md", tmp_path / "digest.html"
    rc = cd.main(["--agent", "echo", "--since", SINCE.isoformat(), "--world", str(world),
                  "--notes-file", str(notes), "--out", str(md), "--html-out", str(html)])
    assert rc == 0
    assert md.stat().st_size > len(md.read_text(encoding="utf-8"))  # control: bytes differ from characters here
    printed = {Path(p).name: int(n) for p, n in re.findall(r"wrote (\S+) \((\d+) bytes\)", capsys.readouterr().out)}
    assert printed == {"digest.md": md.stat().st_size, "digest.html": html.stat().st_size}


def test_skill_wiring_sends_user_digest_through_the_dispatcher():
    root = SCRIPTS.parent.parent
    skill = (root / ".claude" / "skills" / "agent-completion-report" / "SKILL.md").read_text(encoding="utf-8")
    assert "core/scripts/completion-digest.sh" in skill
    assert "core/scripts/notify-user.sh" in skill and "--category user-digest" in skill
    # the status-blurb category is the one the routing gate suppresses -- the
    # digest must NOT be sent under it
    assert "--category completion" not in skill


def test_html_twin_is_balanced_escaped_and_carries_the_same_asks(world):
    _write(world, [{
        "id": "asp-6", "title": "Html <b>bold</b>", "status": "active", "goals": [
            _goal("g-6-1", "pending", title="Fix <script>alert(1)</script> thing", participants=["agent", "user"],
                  user_leg_scope="credential", age_d=4),
            _goal("g-6-2", "completed", completed_at=(NOW - timedelta(hours=2)).isoformat(), completed_by="echo"),
        ]}])
    data = cd.gather(world, "alpha", SINCE, NOW, 10)
    html = cd.render_html(data, agent="alpha", since=SINCE, now=NOW, notes="one note", max_items=10)
    assert html.lstrip().startswith("<html>")
    assert "<script>" not in html and "&lt;script&gt;" in html  # store text is escaped, never rendered
    assert "g-6-1" in html and "Needs from you:" in html and "credential" in html
    assert "g-6-2" in html and "one note" in html
    from html.parser import HTMLParser

    class P(HTMLParser):
        def __init__(self):
            super().__init__()
            self.stack, self.bad = [], []

        def handle_starttag(self, t, a):
            if t not in ("br", "meta", "img", "hr"):
                self.stack.append(t)

        def handle_endtag(self, t):
            if self.stack and self.stack[-1] == t:
                self.stack.pop()
            else:
                self.bad.append(t)
    p = P()
    p.feed(html)
    assert not p.bad and not p.stack


def test_new_asks_are_marked_and_corrected_hypotheses_listed(world, monkeypatch):
    _write(world, [{"id": "asp-7", "title": "New", "status": "active", "goals": [
        _goal("g-7-1", "pending", participants=["agent", "user"], age_d=1),   # inside the 48h window -> NEW
        _goal("g-7-2", "pending", participants=["agent", "user"], age_d=9),
    ]}])
    import subprocess as sp

    def fake_bash(script, *args, timeout=60):
        if script.endswith("pipeline-read.sh") and "--stage" in args:
            return sp.CompletedProcess(args, 0, json.dumps([
                {"id": "h1", "title": "The cache is always warm", "outcome": "CORRECTED", "resolved_at": (NOW - timedelta(hours=5)).isoformat()},
                {"id": "h2", "title": "x", "outcome": "CONFIRMED", "resolved_at": (NOW - timedelta(hours=5)).isoformat()}]), "")
        return None
    monkeypatch.setattr(cd, "_bash", fake_bash)
    data = cd.gather(world, "alpha", SINCE, NOW, 10)
    assert [n["id"] for n in data["needs"] if n["new"]] == ["g-7-1"]
    assert data["hyp"]["corrected"][0]["title"] == "The cache is always warm"
    md = cd.render(data, agent="alpha", since=SINCE, now=NOW, notes="", max_items=10)
    assert "**g-7-1** NEW" in md and "New asks this window: **1**" in md
    assert "## What we got wrong" in md and "The cache is always warm" in md


# ---- the hypothesis window key () --------------------------------------------------------
# The window is resolved_at >= since, with no widening. outcome_date is date-only and caller-supplied, so it
# is only the fallback, and a date-only key is placed only when its whole day is on one side of `since`; a
# record the window cannot place is counted apart as unplaceable, never folded into either side
# (core/config/conventions/pipeline.md "Resolution Timestamps", guard-6828).
T = datetime(2026, 8, 16, 14, 30, 0)  # a window that opens mid-day
D = T.date().isoformat()
_SEC = timedelta(seconds=1)
_DAY = timedelta(days=1)


def _hyp_gather(world, monkeypatch, records, since=T):
    import subprocess as sp

    def fake_bash(script, *args, timeout=60):
        if script.endswith("pipeline-read.sh") and "--stage" in args:
            return sp.CompletedProcess(args, 0, json.dumps(records), "")
        return None
    monkeypatch.setattr(cd, "_bash", fake_bash)
    return cd.gather(world, "alpha", since, NOW, 10)


_WINDOW_CASES = [
    ("resolved_at a second before since, outcome_date on since's day",
     {"resolved_at": (T - _SEC).isoformat(), "outcome_date": D}, "out"),
    ("resolved_at a second after since",
     {"resolved_at": (T + _SEC).isoformat()}, "in"),
    ("resolved_at after since, outcome_date two days earlier",
     {"resolved_at": (T + _SEC).isoformat(), "outcome_date": (T - 2 * _DAY).date().isoformat()}, "in"),
    ("resolved_at exactly at since",
     {"resolved_at": T.isoformat(), "outcome_date": D}, "in"),
    ("no resolved_at, outcome_date is since's own day",
     {"outcome_date": D}, "unplaceable"),
    ("no resolved_at, outcome_date two days before since",
     {"outcome_date": (T - 2 * _DAY).date().isoformat()}, "out"),
    ("no resolved_at, outcome_date the day after since's day",
     {"outcome_date": (T + _DAY).date().isoformat()}, "in"),
    ("no resolved_at, FULL-timestamp outcome_date after since",
     {"outcome_date": (T + _SEC).isoformat()}, "in"),
    ("no resolved_at, FULL-timestamp outcome_date before since",
     {"outcome_date": (T - _SEC).isoformat()}, "out"),
    ("tz-aware resolved_at after since",
     {"resolved_at": (T + _SEC).isoformat() + "+00:00"}, "in"),
    ("tz-aware resolved_at before since",
     {"resolved_at": (T - _SEC).isoformat() + "+00:00"}, "out"),
    ("neither field", {}, "unplaceable"),
]


@pytest.mark.parametrize("label, fields, verdict", _WINDOW_CASES, ids=[c[0] for c in _WINDOW_CASES])
def test_hypothesis_window_keys_on_resolved_at_and_never_widens(world, monkeypatch, label, fields, verdict):
    hyp = _hyp_gather(world, monkeypatch, [{"id": "h", "title": "t", "outcome": "CONFIRMED", **fields}])["hyp"]
    got = (hyp["window_confirmed"], hyp["window_corrected"], hyp["window_unplaceable"])
    assert got == {"in": (1, 0, 0), "out": (0, 0, 0), "unplaceable": (0, 0, 1)}[verdict]


def test_a_window_opening_at_midnight_places_a_date_only_key_on_that_day(world, monkeypatch):
    # The whole day is at or after `since`, so nothing about it is ambiguous.
    midnight = datetime(2026, 8, 16, 0, 0, 0)
    rec = {"id": "h", "title": "t", "outcome": "CONFIRMED", "outcome_date": D}
    hyp = _hyp_gather(world, monkeypatch, [rec], since=midnight)["hyp"]
    assert (hyp["window_confirmed"], hyp["window_unplaceable"]) == (1, 0)


def test_what_we_got_wrong_uses_the_same_window_key_as_the_counts(world, monkeypatch):
    recs = [{"id": "old", "title": "resolved before the window", "outcome": "CORRECTED",
             "resolved_at": (T - _SEC).isoformat(), "outcome_date": D},
            {"id": "new", "title": "resolved inside the window", "outcome": "CORRECTED",
             "resolved_at": (T + _SEC).isoformat(), "outcome_date": D}]
    hyp = _hyp_gather(world, monkeypatch, recs)["hyp"]
    assert (hyp["window_corrected"], [c["id"] for c in hyp["corrected"]]) == (1, ["new"])
    assert hyp["corrected"][0]["at"] == D


def test_non_scoreable_outcomes_are_neither_counted_nor_called_unplaceable(world, monkeypatch):
    recs = [{"id": "u1", "title": "t", "outcome": "UNRESOLVABLE", "outcome_date": D},
            {"id": "u2", "title": "t", "outcome": "EXPIRED"}]
    hyp = _hyp_gather(world, monkeypatch, recs)["hyp"]
    assert (hyp["window_confirmed"], hyp["window_corrected"], hyp["window_unplaceable"]) == (0, 0, 0)


def test_without_a_window_every_scoreable_record_counts_and_none_is_unplaceable(world, monkeypatch):
    recs = [{"id": "a", "title": "t", "outcome": "CONFIRMED", "resolved_at": "2026-01-01T00:00:00"},
            {"id": "b", "title": "t", "outcome": "CORRECTED"}]  # no date at all
    hyp = _hyp_gather(world, monkeypatch, recs, since=None)["hyp"]
    assert (hyp["window_confirmed"], hyp["window_corrected"], hyp["window_unplaceable"]) == (1, 1, 0)


def test_unplaceable_is_printed_beside_the_window_count_in_both_twins(world, monkeypatch):
    recs = [{"id": "in", "title": "t", "outcome": "CONFIRMED", "resolved_at": (T + _SEC).isoformat()},
            {"id": "day", "title": "t", "outcome": "CONFIRMED", "outcome_date": D}]
    data = _hyp_gather(world, monkeypatch, recs)
    md = cd.render(data, agent="alpha", since=T, now=NOW, notes="", max_items=10)
    html = cd.render_html(data, agent="alpha", since=T, now=NOW, notes="", max_items=10)
    assert "1 hypotheses confirmed / 0 corrected this window (+1 unplaceable);" in md
    assert "+1 unplaceable" in html
    clean = _hyp_gather(world, monkeypatch, recs[:1])
    assert "unplaceable" not in cd.render(clean, agent="alpha", since=T, now=NOW, notes="", max_items=10)
    assert "unplaceable" not in cd.render_html(clean, agent="alpha", since=T, now=NOW, notes="", max_items=10)


def test_the_occurrence_131_window_prints_the_reports_count_not_the_previous_windows_tail(world, monkeypatch):
    #  reading 11: the window opened 2026-10-21T19:18:39. Thirteen records (9 CONFIRMED / 4 CORRECTED)
    # had been resolved earlier that day, each with the date-only outcome_date 2026-10-21; the digest printed
    # 15 / 6 where the report read 6 / 2 on resolved_at.
    since = datetime(2026, 10, 21, 19, 18, 39)
    tail = [{"id": f"t{i}", "title": "t", "outcome": "CORRECTED" if i < 4 else "CONFIRMED",
             "resolved_at": datetime(2026, 10, 21, 13, 45, i).isoformat(), "outcome_date": "2026-10-21"}
            for i in range(13)]
    inside = [{"id": f"w{i}", "title": "t", "outcome": "CORRECTED" if i < 2 else "CONFIRMED",
               "resolved_at": datetime(2026, 10, 22, 8, 0, i).isoformat(), "outcome_date": "2026-10-22"}
              for i in range(8)]
    hyp = _hyp_gather(world, monkeypatch, tail + inside, since=since)["hyp"]
    assert (hyp["window_confirmed"], hyp["window_corrected"], hyp["window_unplaceable"]) == (6, 2, 0)


def test_cost_hook_slot_feeds_the_spend_card_and_failures_omit_it(world):
    _write(world, [{"id": "asp-8", "title": "Cost", "status": "active", "goals": [_goal("g-8-1", "pending")]}])
    (world / "scripts").mkdir()
    slot = world / "scripts" / "digest-cost.sh"
    slot.write_text('#!/usr/bin/env bash\necho \'{"headline":"Cloud $6.83 yesterday","tiles":[{"label":"Cloud yesterday","value":"$6.83","sub":"2026-08-16"}],'
                    '"lines":["Inference APIs: not measured"],"note":"n","as_of":"2026-08-17 00:10 UTC","stale":false}\'\n')
    data = cd.gather(world, "alpha", SINCE, NOW, 10)
    assert data["cost"]["headline"].startswith("Cloud $6.83")
    md = cd.render(data, agent="alpha", since=SINCE, now=NOW, notes="", max_items=10)
    assert "## Spend — Cloud $6.83 yesterday" in md and "Cloud yesterday: **$6.83**" in md and "Inference APIs: not measured" in md
    html = cd.render_html(data, agent="alpha", since=SINCE, now=NOW, notes="", max_items=10)
    assert "Spend — Cloud $6.83 yesterday" in html and "$6.83" in html
    # a broken slot never breaks the digest: card omitted, everything else renders
    slot.write_text("#!/usr/bin/env bash\necho not-json; exit 1\n")
    data = cd.gather(world, "alpha", SINCE, NOW, 10)
    assert data["cost"] == {}
    md = cd.render(data, agent="alpha", since=SINCE, now=NOW, notes="", max_items=10)
    assert "## Spend" not in md and "## Needs you" in md
    # no slot at all: same
    slot.unlink()
    assert cd.gather(world, "alpha", SINCE, NOW, 10)["cost"] == {}


def test_window_clamp_is_visible_when_queue_retention_is_shorter_than_since(world):
    """The digest counts only the LIVE queue, which is retention-pruned (guard-4085).

    Pre-fix, the Window label and the /day denominator both used the REQUESTED
    window while the rows came from whatever the queue still retained, so a
    301h-labelled report over 76h of data understated every rate ~4x and a quiet
    agent whose closes had archived read as idle (g-115-9405). The clamp must be
    ANNOUNCED, not applied silently -- a silent clamp is worse than the original
    bug, because the number stops being wrong and starts being unfalsifiable
    (guard-2131: never present a window whose recency you have not measured).
    """
    oldest = NOW - timedelta(hours=6)
    _write(world, [{
        "id": "asp-1", "title": "Retention", "status": "active", "goals": [
            _goal("g-1-1", "completed", completed_at=oldest.isoformat(),
                  completed_by="alpha", outcome_class="deep", completed_by_sid="aaaa1111"),
            _goal("g-1-2", "completed", completed_at=(NOW - timedelta(hours=2)).isoformat(),
                  completed_by="bravo", outcome_class="deep", completed_by_sid="bbbb2222"),
        ]}])
    # SINCE is 48h back; the queue retains nothing older than 6h.
    data = cd.gather(world, "alpha", SINCE, NOW, 10)
    cov = data["coverage"]
    assert cov["clamped"] is True
    assert cov["queue_oldest_completed"] == oldest.isoformat()
    assert cov["covered_from"] == oldest.isoformat()
    # THE PIN: covered span must be the data's, not the request's.
    assert 5.9 < cov["covered_hours"] < 6.1, cov["covered_hours"]
    assert cov["covered_hours"] < cd._hours(SINCE, NOW)
    # The unread archive is stated at every call site, not left to be inferred.
    assert "archive" in cov["source"]

    md = cd.render(data, agent="alpha", since=SINCE, now=NOW, notes="", max_items=10)
    assert "DATA COVERS ONLY" in md, "clamp applied silently -- the number is now unfalsifiable"
    # 2 closes over ~6h is ~8/day; over the requested 48h it would read ~1/day.
    assert "/day" in md and "(~1.0/day)" not in md


def test_a_pointer_kept_row_does_not_set_the_coverage_floor(world):
    """: eviction keeps an old row whose note an open goal names, so it is no horizon."""
    floor = NOW - timedelta(hours=6)
    kept = NOW - timedelta(hours=40)
    _write(world, [{
        "id": "asp-1", "title": "Retention", "status": "active", "goals": [
            _goal("g-1-1", "completed", completed_at=kept.isoformat(),
                  completed_by="alpha", completed_by_sid="aaaa1111"),
            _goal("g-1-2", "completed", completed_at=floor.isoformat(),
                  completed_by="alpha", completed_by_sid="bbbb2222"),
            _goal("g-1-3", "completed", completed_at=(NOW - timedelta(hours=2)).isoformat(),
                  completed_by="bravo", completed_by_sid="cccc3333"),
            _goal("g-1-4", "pending", description="Read g-1-1's outcome_note for full context"),
        ]}])
    data = cd.gather(world, "alpha", SINCE, NOW, 10)
    cov = data["coverage"]
    assert cov["clamped"] is True
    assert cov["covered_from"] == floor.isoformat(), "a pointer-kept row was read as the retention floor"
    assert len(data["done"]) == 3, "the older row is still listed"

    md = cd.render(data, agent="alpha", since=SINCE, now=NOW, notes="", max_items=10)
    html = cd.render_html(data, agent="alpha", since=SINCE, now=NOW, notes="", max_items=10)
    assert "DATA COVERS ONLY" in md and "DATA COVERS ONLY" in html
    # 2 closes inside ~6h is 8.0/day; counting the kept row would read 12.0/day.
    assert "~8.0/day" in md and "~8.0/day" in html


def test_fully_covered_window_does_not_clamp(world):
    """Negative control: an unconditional clamp would pass the test above alone."""
    _write(world, [{
        "id": "asp-1", "title": "Covered", "status": "active", "goals": [
            _goal("g-1-1", "completed", completed_at=(NOW - timedelta(hours=3)).isoformat(),
                  completed_by="alpha", outcome_class="deep", completed_by_sid="aaaa1111"),
        ]}])
    # Ask for 2h of window; the only close is 3h old, so nothing is IN window and
    # the queue floor does not predate the request in the clamping direction.
    since = NOW - timedelta(hours=48)
    data = cd.gather(world, "alpha", since, NOW, 10)
    assert data["coverage"]["clamped"] is True  # floor (3h) is newer than since (48h)

    # Now a request the queue genuinely covers end-to-end.
    since_covered = NOW - timedelta(hours=1)
    data2 = cd.gather(world, "alpha", since_covered, NOW, 10)
    assert data2["coverage"]["clamped"] is False, "clamp fired on a fully-covered window"
    md = cd.render(data2, agent="alpha", since=since_covered, now=NOW, notes="", max_items=10)
    assert "DATA COVERS ONLY" not in md


def test_html_twin_takes_the_same_covered_rate_and_banner_as_markdown(world):
    """ defect A: the HTML email divided by the requested window and showed no banner.

    Same fixture as the markdown clamp test: 2 closes over ~6h of retained queue, 48h requested.
    The markdown reads ~8.0/day; the HTML read ~1.0/day with no notice, the original
    overstatement-in-reverse, silently. Both renderers now take one resolved window.
    """
    _write(world, [{
        "id": "asp-1", "title": "Retention", "status": "active", "goals": [
            _goal("g-1-1", "completed", completed_at=(NOW - timedelta(hours=6)).isoformat(),
                  completed_by="alpha", outcome_class="deep", completed_by_sid="aaaa1111"),
            _goal("g-1-2", "completed", completed_at=(NOW - timedelta(hours=2)).isoformat(),
                  completed_by="bravo", outcome_class="deep", completed_by_sid="bbbb2222"),
        ]}])
    data = cd.gather(world, "alpha", SINCE, NOW, 10)
    md = cd.render(data, agent="alpha", since=SINCE, now=NOW, notes="", max_items=10)
    html = cd.render_html(data, agent="alpha", since=SINCE, now=NOW, notes="", max_items=10)
    assert "DATA COVERS ONLY" in md and "DATA COVERS ONLY" in html, "one twin clamps silently"
    assert "(~8.0/day)" in md and "~8.0/day" in html, "the twins disagree on the rate"
    assert "~1.0/day" not in html, "the HTML twin divided by the requested window"
    # Negative control: a fully covered window carries no banner in either twin.
    since_covered = NOW - timedelta(hours=1)
    data2 = cd.gather(world, "alpha", since_covered, NOW, 10)
    assert "DATA COVERS ONLY" not in cd.render_html(
        data2, agent="alpha", since=since_covered, now=NOW, notes="", max_items=10)


def test_both_twins_read_the_product_signal_keys_the_live_store_carries(world):
    """ defect B: the HTML twin read computed_at, passed, runs and a `service` source.

    The fixture is the shape world/outcome-metrics.yaml actually has (updated_at; sources.ci
    runs_passed/runs_total/pass_rate; sources.operator reachable; sources.git), read on
    2026-11-21. Before the fix the HTML CI line printed '?/?', the as-of stamp was empty and
    the Service row was not emitted at all.
    """
    data = cd.gather(world, "alpha", SINCE, NOW, 10)
    data["outcome"] = {
        "updated_at": "2026-08-17T00:30:00",
        "sources": {
            "git": {"status": "ok", "prod_repo_present": True},
            "ci": {"status": "ok", "runs_total": 45, "runs_passed": 44, "pass_rate": 0.978},
            "operator": {"status": "responded", "reachable": True},
        },
    }
    md = cd.render(data, agent="alpha", since=SINCE, now=NOW, notes="", max_items=10)
    html = cd.render_html(data, agent="alpha", since=SINCE, now=NOW, notes="", max_items=10)
    for render, text in (("markdown", md), ("html", html)):
        assert "44/45 runs passed" in text, render
        assert "(pass rate 0.978)" in text, render
        assert "Service: reachable (responded)" in text, f"{render}: operator row missing"
        assert "as of 2026-08-17T00:30:00" in text, f"{render}: as-of stamp missing"
        assert "?/?" not in text, f"{render}: placeholder CI line"
    # Parity: every markdown signal row appears verbatim in the HTML twin.
    rows, _ = cd._signal_rows(data)
    assert len(rows) == 3
    for row in rows:
        assert row in html and f"- {row}" in md


def test_recurring_firings_count_the_world_queue_not_only_the_agent_queues(world):
    """The recurring-sweep count must cover BOTH stores.

    Regression pin for g-001-04 occ103 (2026-09-18): the counter iterated
    `agent_files` only, so every WORLD-level sensor was invisible. It passed the
    per-agent scope leg perfectly -- the agent-queue subtotal was exactly right --
    and still understated the live fleet by 72%, because 101 of 109 recurring
    sensors lived in the world queue. The digest published an agent-private count
    as a claim about the fleet, in the one number the user reads.

    Eleven tests passed while that was live and not one of them said the word
    `recurring`. So this asserts the SUM across both stores: an assertion scoped
    to the agent side alone is exactly what the defect already satisfied.
    """
    fired = (NOW - timedelta(hours=2)).isoformat()
    stale = (SINCE - timedelta(hours=5)).isoformat()  # before the window -- must not count

    agent_queue = cd.agents_root() / "alpha" / "aspirations.jsonl"
    agent_queue.write_text(json.dumps({
        "id": "asp-001", "title": "Agent upkeep", "status": "active", "goals": [
            _goal("g-001-04", "pending", recurring=True, lastAchievedAt=fired),
            _goal("g-001-09", "pending", recurring=True, lastAchievedAt=stale),
        ]}) + "\n")

    _write(world, [{
        "id": "asp-115", "title": "Recurring infrastructure monitoring", "status": "active", "goals": [
            _goal("g-115-817", "pending", recurring=True, lastAchievedAt=fired),
            _goal("g-115-105", "pending", recurring=True, lastAchievedAt=fired),
            _goal("g-115-999", "pending", recurring=True, lastAchievedAt=stale),
            _goal("g-115-000", "pending", recurring=False, lastAchievedAt=fired),
        ]}])

    data = cd.gather(world, "alpha", SINCE, NOW, 10)

    # 2 world + 1 agent. The pre-fix code returns 1 here.
    assert data["recurring"] == 3, (
        f"expected 3 firings (2 world + 1 agent), got {data['recurring']} -- "
        "a result of 1 means the world queue is not being scanned"
    )
    md = cd.render(data, agent="alpha", since=SINCE, now=NOW, notes="", max_items=10)
    assert "+3 recurring sweeps" in md


# ---------------------------------------------------------------------------
#  / zeta fresh-eyes F1+F2 (msg-20260920-040010, msg-20260920-040028):
# the owner-facing digest understated every lane by computing its lifetime
# fraction from the retention-pruned `goals` array, and rendered a FAILED
# pending-questions read as an affirmative "nothing is waiting on you".
# ---------------------------------------------------------------------------


def test_lifetime_fraction_reads_the_counter_not_the_pruned_goals_array(world):
    """The pruned array understates; the authoritative counter is the source.

    Measured on the live store 2026-09-20: asp-115 rendered 107/2607 (4%) from
    the array against 6727/10333 (65%) from its counter. The array is an
    ACTIVITY projection, not the population (guard-3410 / guard-4963 /
    guard-3833), so a fraction over it inverts the consolidate-before-expand
    signal on the surface the owner reads.
    """
    _write(world, [{
        "id": "asp-900", "title": "Pruned lane", "status": "active",
        # the live queue retains 2 of the lane's goals; 1 of them is completed
        "goals": [_goal("g-900-1", "completed",
                        completed_at=(NOW - timedelta(hours=2)).isoformat(), completed_by="echo"),
                  _goal("g-900-2", "pending")],
        # ...while the lane has actually filed 1000 and completed 650
        "progress": {"completed_goals": 650, "total_goals": 1000},
    }])
    data = cd.gather(world, "alpha", SINCE, NOW, 10)
    row = [a for a in data["active_asps"] if a["id"] == "asp-900"][0]
    assert (row["done"], row["total"], row["source"]) == (650, 1000, "counter")

    md = cd.render(data, agent="alpha", since=SINCE, now=NOW, notes="", max_items=10)
    assert "650/1000 (65%)" in md
    assert "1/2 (50%)" not in md, "the pruned-array fraction reached the owner's table"
    # the column says what it MEANS (guard-5368: terminal-not-complete goals are
    # in the denominator), so 65% is not misread as 'of the work left, 65% done'
    assert "over all goals ever filed in the lane" in md
    # a counter-sourced row carries no understatement label
    assert "UNDERSTATED" not in md


def test_zero_counter_lane_falls_back_to_the_array_and_says_so(world):
    """guard-3602: a 0/0 counter beside a real goals array must not blank the row.

    This is the case a naive `len(goals)` -> `progress.*` swap breaks, and it
    breaks it by DISAPPEARANCE rather than by a wrong number: render()'s
    `if a["total"]` filter drops any row whose total is 0, so the lane silently
    leaves the owner's table. Fall back to the array, and label the row -- an
    unlabelled fallback mixes two populations in one column invisibly.
    """
    _write(world, [{
        "id": "asp-901", "title": "Counter never populated", "status": "active",
        "goals": [_goal("g-901-1", "completed",
                        completed_at=(NOW - timedelta(hours=3)).isoformat(), completed_by="echo"),
                  _goal("g-901-2", "pending"),
                  _goal("g-901-3", "pending")],
        "progress": {"completed_goals": 0, "total_goals": 0},
    }])
    data = cd.gather(world, "alpha", SINCE, NOW, 10)
    row = [a for a in data["active_asps"] if a["id"] == "asp-901"][0]
    assert (row["done"], row["total"], row["source"]) == (1, 3, "array")

    md = cd.render(data, agent="alpha", since=SINCE, now=NOW, notes="", max_items=10)
    assert "asp-901" in md, "a 0/0-counter lane vanished from the owner's table"
    assert "1/3 (33%)" in md
    assert "UNDERSTATED" in md, "the array fallback was not labelled"
    html = cd.render_html(data, agent="alpha", since=SINCE, now=NOW, notes="", max_items=10)
    assert "live queue only" in html


def test_missing_progress_key_falls_back_without_raising(world):
    """An aspiration with no `progress` at all must degrade, not crash."""
    _write(world, [{"id": "asp-902", "title": "No counter key", "status": "active",
                    "goals": [_goal("g-902-1", "pending"), _goal("g-902-2", "pending")]}])
    data = cd.gather(world, "alpha", SINCE, NOW, 10)
    row = [a for a in data["active_asps"] if a["id"] == "asp-902"][0]
    assert (row["done"], row["total"], row["source"]) == (0, 2, "array")


@pytest.mark.parametrize("stub,why", [
    (lambda script, *a, **k: None, "subprocess never ran (import error / spawn failure / timeout)"),
    (lambda script, *a, **k: _Ran("", rc=1), "non-zero exit"),
    (lambda script, *a, **k: _Ran("not json at all"), "unparseable stdout"),
])
def test_failed_pending_questions_read_is_announced_not_rendered_as_zero(world, monkeypatch, stub, why):
    """A degraded read must never reach the owner as an affirmative all-clear.

    `pqs` falls to [] on three indistinguishable failures. The digest is EMAILED
    to the owner, so rendering "0 open question(s)" + "Nothing is waiting on you
    right now." tells a human that nothing needs them on the strength of a read
    that did not happen. verify-before-assuming.md rule 4: a try/except around a
    parse is ZERO signals, not one.
    """
    monkeypatch.setattr(cd, "_bash", stub)
    _write(world, [{"id": "asp-903", "title": "Quiet lane", "status": "active",
                    "goals": [_goal("g-903-1", "pending")]}])
    data = cd.gather(world, "alpha", SINCE, NOW, 10)
    assert data["pqs_read_ok"] is False, why

    md = cd.render(data, agent="alpha", since=SINCE, now=NOW, notes="", max_items=10)
    assert "Nothing is waiting on you right now." not in md, (
        "a failed read rendered as an affirmative all-clear (%s)" % why)
    assert "READ FAILED" in md and "UNKNOWN" in md
    assert "0 open question(s)" not in md

    html = cd.render_html(data, agent="alpha", since=SINCE, now=NOW, notes="", max_items=10)
    assert "Nothing is waiting on you right now." not in html
    assert "READ FAILED" in html


def test_clean_empty_pending_questions_read_still_says_nothing_is_waiting(world):
    """The positive control: a read that RAN and found nothing is still an all-clear.

    Without this, the fix above could be satisfied by never printing the
    reassurance at all -- which would be a different defect, not a fix.
    """
    _write(world, [{"id": "asp-904", "title": "Genuinely quiet", "status": "active",
                    "goals": [_goal("g-904-1", "pending")]}])
    data = cd.gather(world, "alpha", SINCE, NOW, 10)
    assert data["pqs_read_ok"] is True
    md = cd.render(data, agent="alpha", since=SINCE, now=NOW, notes="", max_items=10)
    assert "Nothing is waiting on you right now." in md
    assert "READ FAILED" not in md


def test_degraded_read_flags_are_surfaced_for_audit(world, monkeypatch):
    """pulse / hyp / outcome get the same auditability the predicate flag has."""
    monkeypatch.setattr(cd, "_bash", lambda script, *a, **k: None)
    _write(world, [{"id": "asp-905", "title": "All reads dead", "status": "active", "goals": []}])
    data = cd.gather(world, "alpha", SINCE, NOW, 10)
    for flag in ("pqs_read_ok", "pulse_read_ok", "hyp_read_ok"):
        assert data[flag] is False, f"{flag} did not report the dead read"
    # outcome-metrics.yaml is absent by DESIGN in this world, which is not a
    # degraded read -- the flag must distinguish the two.
    assert data["outcome_read_ok"] is True


# ---------------------------------------------------------------------------
#  -- the FILE read that 's four subprocess flags missed
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("break_it, why", [
    (lambda w: None,
     "store MISSING entirely -- _load_jsonl returned [] for a file that is not there"),
    (lambda w: (w / "aspirations.jsonl").write_text('{"id": "asp-906"\nnot json at all\n'),
     "store PRESENT but unparseable -- the old bare `except: continue` dropped both lines"),
])
def test_unreadable_aspirations_store_is_not_rendered_as_zero_blocked(world, break_it, why):
    """The aspirations read feeds the table, the blocked tally AND the needs-you list.

    Rendering its fail-to-[] as "Blocked: **0** goal(s)" and "Nothing is waiting on
    you right now." tells the owner nothing needs him on the strength of a read that
    did not happen -- the same defect g-001-04 fixed for the four reads that SHELL
    OUT, on the one that reads a FILE. Both twins must say so (guard-5392).
    """
    break_it(world)
    data = cd.gather(world, "alpha", SINCE, NOW, 10)
    assert data["asps_read_ok"] is False, why

    md = cd.render(data, agent="alpha", since=SINCE, now=NOW, notes="", max_items=10)
    assert "Blocked: **0** goal(s)" not in md, f"affirmative zero survived ({why})"
    assert "Nothing is waiting on you right now." not in md, f"affirmative all-clear survived ({why})"
    assert "Nothing blocked." not in md, f"affirmative all-clear survived ({why})"
    assert "aspirations store could not be read" in md

    html = cd.render_html(data, agent="alpha", since=SINCE, now=NOW, notes="", max_items=10)
    assert "Nothing is waiting on you right now." not in html, f"the EMAIL twin still said it ({why})"
    assert "Nothing blocked." not in html, f"the EMAIL twin still said it ({why})"
    assert "aspirations store could not be read" in html
    assert "READ FAILED" in html


def test_readable_but_empty_aspirations_store_still_says_nothing_is_waiting(world):
    """The positive control, twin of the pending-questions one above.

    A file that EXISTS and parses cleanly is `ok` even at zero rows, so a genuinely
    empty world still renders its all-clear -- the fix cannot be satisfied by never
    printing the reassurance.
    """
    (world / "aspirations.jsonl").write_text("")
    data = cd.gather(world, "alpha", SINCE, NOW, 10)
    assert data["asps_read_ok"] is True
    md = cd.render(data, agent="alpha", since=SINCE, now=NOW, notes="", max_items=10)
    assert "Nothing is waiting on you right now." in md
    assert "aspirations store could not be read" not in md


def test_a_true_zero_total_lane_is_absent_from_BOTH_twins(world):
    """guard-4392: a filter applied to one consumer reads as applied to both.

    The markdown filtered `if a["total"]`; the HTML did not, so a lane whose counter
    is 0/0 AND whose goals array is empty rendered in the owner's email as
    "0/0 (0%)" -- an affirmative "no progress" -- and nowhere in the markdown. No
    prior test built one: the nearest put a 0/0 counter beside a THREE-goal array.
    """
    _write(world, [
        {"id": "asp-907", "title": "Truly zero lane", "status": "active",
         "goals": [], "progress": {"total_goals": 0, "completed_goals": 0}},
        {"id": "asp-908", "title": "Real lane", "status": "active",
         "goals": [_goal("g-908-1", "completed"), _goal("g-908-2", "pending")]},
    ])
    data = cd.gather(world, "alpha", SINCE, NOW, 10)
    ids = [a["id"] for a in data["active_asps"]]
    assert "asp-907" not in ids, "the 0/0 lane reached the shared population"
    assert "asp-908" in ids, "positive control: the real lane must survive the filter"

    md = cd.render(data, agent="alpha", since=SINCE, now=NOW, notes="", max_items=10)
    html = cd.render_html(data, agent="alpha", since=SINCE, now=NOW, notes="", max_items=10)
    for surface, name in ((md, "markdown"), (html, "html")):
        assert "asp-907" not in surface, f"the 0/0 lane rendered in the {name} twin"
        assert "asp-908" in surface, f"positive control missing from the {name} twin"


# ---------------------------------------------------------------------------
#  -- the fresh-eyes pass over 's own commit.
# One test per FAILURE MODE (rb-11412), not one per fix.
# ---------------------------------------------------------------------------

def test_absent_read_flag_degrades_in_both_twins_like_its_sibling(world):
    """F-1 FAIL DIRECTION: an ABSENT `asps_read_ok` must read as NOT-ok.

    The flag's entire job is to suppress an all-clear the read cannot support, so a
    fail-OPEN default poisons every assertion of its own value (guard-1718). Its
    sibling `pqs_read_ok` -- same module, same two functions, written a day earlier
    for the identical purpose -- already defaults closed; this pins the pair
    together so they cannot drift apart again.

    gather() writes the key unconditionally (traced: assigned at the top of the
    function, returned in the one return dict), so no live path reaches the default.
    That is exactly why a test is the only thing that can hold the direction: the
    defect is invisible in production until someone hand-builds a `data`.
    """
    _write(world, [{"id": "asp-909", "title": "Real lane", "status": "active",
                    "goals": [_goal("g-909-1", "blocked")]}])
    data = cd.gather(world, "alpha", SINCE, NOW, 10)
    assert data.pop("asps_read_ok") is True, "positive control: the live read IS ok"
    assert "asps_read_ok" not in data

    for render, name in ((cd.render, "markdown"), (cd.render_html, "html")):
        surface = render(data, agent="alpha", since=SINCE, now=NOW, notes="", max_items=10)
        assert "Nothing is waiting on you right now." not in surface, \
            f"{name} twin gave the all-clear on an ABSENT read flag"
        assert "Nothing blocked." not in surface, \
            f"{name} twin gave the all-clear on an ABSENT read flag"
        assert "aspirations store could not be read" in surface, \
            f"{name} twin did not announce the degradation"
    # The sibling it must match: absent key -> degraded, same as this one.
    data.pop("pqs_read_ok", None)
    md = cd.render(data, agent="alpha", since=SINCE, now=NOW, notes="", max_items=10)
    assert "READ FAILED" in md, "the pqs_read_ok sibling changed direction"


def test_a_failed_line_count_degrades_the_flag_and_keeps_the_recovered_rows(world, monkeypatch):
    """F-2: a failed measurement is not a measurement (guard-1091).

    The count is a SECOND open() of a file on the synced mount. When it shared the
    recovery read's try, a count failure landed in the except-branch, DISCARDED rows
    that had already been read correctly, and re-parsed with the weaker fallback --
    which cannot reach a history snapshot, so it can return FEWER records and can
    even report ok over a store the recovery reader had flagged.

    The stub returns THREE rows for a ONE-line file, which is the history-snapshot
    recovery shape. That makes the discriminator sharp: if the fallback ran, only
    one row survives.
    """
    import _fileops

    path = world / "aspirations.jsonl"
    path.write_text('{"id": "asp-910"}\n')
    recovered = [{"id": "asp-910"}, {"id": "asp-911"}, {"id": "asp-912"}]
    monkeypatch.setattr(_fileops, "read_jsonl_with_recovery", lambda p: list(recovered))

    # Positive control FIRST: with open() working, the same stub reports ok.
    rows_ok, ok = cd._load_jsonl_checked(path)
    assert rows_ok == recovered and ok is True, "control: 3 recovered rows >= 1 line is ok"

    real_open = Path.open

    def _open_raises(self, *a, **kw):
        if self == path:
            raise OSError("transient synced-mount failure during the count")
        return real_open(self, *a, **kw)

    monkeypatch.setattr(Path, "open", _open_raises)
    rows, ok = cd._load_jsonl_checked(path)
    assert rows == recovered, "the already-recovered rows were discarded by a COUNT failure"
    assert ok is False, "an unverifiable count must degrade the flag"


def test_the_flag_free_wrapper_does_not_pay_for_a_count_it_discards(world, monkeypatch):
    """F-3: `_load_jsonl` throws the flag away, so it must not buy one.

    Measured 840,626 B of redundant reads per digest run across the five agent
    queues, and those files only grow. The contract when the count is skipped is
    ok=False meaning UNVERIFIED -- never a cheerful True nobody measured
    (guard-7131).
    """
    import _fileops

    path = world / "aspirations.jsonl"
    path.write_text('{"id": "asp-913"}\n')
    monkeypatch.setattr(_fileops, "read_jsonl_with_recovery", lambda p: [{"id": "asp-913"}])

    opens = []
    real_open = Path.open

    def _counting_open(self, *a, **kw):
        if self == path:
            opens.append(str(self))
        return real_open(self, *a, **kw)

    monkeypatch.setattr(Path, "open", _counting_open)

    assert cd._load_jsonl(path) == [{"id": "asp-913"}]
    assert opens == [], "the flag-free wrapper still paid for the count pass"

    opens.clear()
    rows, ok = cd._load_jsonl_checked(path)
    assert ok is True and len(opens) == 1, \
        "positive control: the checked caller must still take exactly one count pass"
    assert cd._load_jsonl_checked(path, count_lines=False)[1] is False, \
        "an unmeasured flag must read UNVERIFIED, not healthy"


def test_a_peer_append_between_the_count_and_the_read_does_not_flip_the_flag(world, monkeypatch):
    """: the two reads are unlocked, so their ORDER decides the lean.

    Five agents append to world/aspirations.jsonl continuously. Under
    read-then-count, one such append made `rows` the OLD short list and `n_lines`
    the NEW long count, so 100 >= 101 was False and the digest told the owner the
    aspirations store had failed to read -- about a store that read perfectly.

    guard-5074: a test that mocks a predicate production re-evaluates across a side
    effect cannot see an ordering bug, and it reads as clean. So the stub does not
    return a constant -- it delegates to the real recovery reader and performs the
    peer's append itself.

    THE APPEND MUST LAND *AFTER* THE READER HAS TAKEN ITS DATA, and that detail is
    the entire discriminating power of this test. A first draft appended BEFORE
    delegating, so under either order the reader saw the appended row and both
    counts agreed -- the test passed against the pre-fix code and pinned nothing
    (caught by the order-swap mutation, not by review; guard-3952: an assertion can
    prove the consumer SURVIVED the data rather than READ it). Appending after the
    read models the race truthfully:
      count-then-read (fixed): count 2, read 2  -> 2 >= 2 -> ok
      read-then-count (pre-fix): read 2, count 3 -> 2 >= 3 -> FALSE ALARM
    """
    import _fileops

    path = world / "aspirations.jsonl"
    path.write_text('{"id": "asp-920"}\n{"id": "asp-921"}\n')
    real_reader = _fileops.read_jsonl_with_recovery

    # Positive control FIRST: undisturbed, this file reads ok.
    assert cd._load_jsonl_checked(path)[1] is True, "control: an undisturbed read is ok"

    appended = []

    def _read_then_append(p):
        rows_seen = real_reader(p)
        # The peer's append lands HERE -- after we have our data, and therefore
        # before any count that is taken later.
        with Path(p).open("a", encoding="utf-8") as fh:
            fh.write('{"id": "asp-922"}\n')
        appended.append(str(p))
        return rows_seen

    monkeypatch.setattr(_fileops, "read_jsonl_with_recovery", _read_then_append)

    rows, ok = cd._load_jsonl_checked(path)
    assert appended, "the stub never ran -- this test proved nothing"
    assert len(rows) == 2, "the read saw the file as it was before the peer's append"
    assert path.read_text().count("asp-922") == 1, \
        "precondition: the peer's append must actually have landed on disk"
    assert ok is True, "a concurrent APPEND must not read as a failed store"


def test_a_shrink_between_the_count_and_the_read_still_alarms(world, monkeypatch):
    """The control that stops the fix trading a false positive for a false negative.

    Tolerating growth is only safe if LOSS still alarms, so this direction must be
    pinned separately. guard-5867: a clean reading is evidence about a mechanism
    only if its triggering precondition was actually met inside the sample -- so the
    file genuinely LOSES lines across the side effect here rather than the test
    asserting over an undisturbed read.

    This case also discriminates the order a second time, in the opposite direction:
    read-then-count saw the shrunken file BOTH times and reported ok, so the reorder
    closes a false PASS as well as the false alarm above.
    """
    import _fileops

    path = world / "aspirations.jsonl"
    path.write_text('{"id": "asp-930"}\n{"id": "asp-931"}\n{"id": "asp-932"}\n')
    real_reader = _fileops.read_jsonl_with_recovery

    assert cd._load_jsonl_checked(path)[1] is True, "control: the intact file reads ok"

    shrunk = []

    def _truncate_then_read(p):
        Path(p).write_text('{"id": "asp-930"}\n', encoding="utf-8")
        shrunk.append(str(p))
        return real_reader(p)

    monkeypatch.setattr(_fileops, "read_jsonl_with_recovery", _truncate_then_read)

    rows, ok = cd._load_jsonl_checked(path)
    assert shrunk, "the stub never ran -- this test proved nothing"
    assert len(rows) == 1, "the read must see the shrunken file"
    assert ok is False, "a store that LOST lines must still degrade the flag"


def test_a_second_path_failure_in_the_fallback_degrades_instead_of_raising(world, monkeypatch, capsys):
    """: the except-fallback re-reads the SAME path, so a PATH failure
    defeats it twice -- and before the fix the second failure RAISED.

    The fallback exists for a parse the recovery reader could not do; it re-reads
    the same file with a plain json.loads per line. That buys parser independence
    and NOT path independence (guard-6944). So the one exception class most likely
    to land in it -- an I/O error on the path -- is exactly the one it could not
    survive: `read_text` sat outside any try, the OSError escaped
    `_load_jsonl_checked`, and neither `gather()` nor `main()` guards the call, so
    a store that vanished or rotated mid-read killed the entire owner digest. The
    flag exists so a bad read still RENDERS, saying the store read FAILED; raising
    is strictly worse than the failure it was built to report.

    Both orders, traced before writing the stub (rb-11415 -- a test must be shown
    to discriminate, not assumed to):
      pre-fix:  reader raises -> read_text raises OSError -> ESCAPES (this call errors)
      fixed:    reader raises -> read_text raises OSError -> caught -> ([], False)
    So reaching the assertions at all is itself part of the discrimination.

    The stderr line is asserted too, not as decoration: `not path.exists()` returns
    this identical tuple for a different reason, and two causes behind one silent
    value make the step undiagnosable from its own output (guard-2586).
    """
    import _fileops

    path = world / "aspirations.jsonl"
    path.write_text('{"id": "asp-940"}\n{"id": "asp-941"}\n')

    assert cd._load_jsonl_checked(path)[1] is True, "control: the intact file reads ok"

    raised = []

    def _vanish_then_raise(p):
        # The realistic trigger, not a synthetic one: the reader fails BECAUSE the
        # path went away under it (the synced mount rb-2970 records as transiently
        # misbehaving). Deleting here is what makes the fallback's own read fail.
        Path(p).unlink()
        raised.append(str(p))
        raise OSError("simulated reader failure on the synced mount")

    monkeypatch.setattr(_fileops, "read_jsonl_with_recovery", _vanish_then_raise)

    rows, ok = cd._load_jsonl_checked(path)
    assert raised, "the stub never ran -- this test proved nothing"
    assert not path.exists(), "precondition: the path must really be gone for the fallback to fail"
    assert rows == [], "an unreadable store yields no rows"
    assert ok is False, "an unreadable store must degrade the FLAG, not raise"
    assert "fallback read" in capsys.readouterr().err, \
        "the failure must name itself on stderr, not return a silent tuple"


def test_a_corrupt_line_masked_by_a_concurrent_append_is_a_known_limit(world, monkeypatch):
    """ defect 1: count-then-read trades a false ALARM for a bounded false PASS.

    `rows = lines + appended - dropped`, so `rows >= n_lines` holds whenever the
    appended lines cover the dropped ones: ONE append between the count and the read
    masks ONE corrupt line. The comment in `_load_jsonl_checked` used to deny this
    ("it does not trade one error for another") and nothing pinned it, which is what
    let the claim stand. This test pins the limit instead of leaving it implied absent.

    IF THIS GOES RED THE GAP WAS CLOSED: delete the comment's THE TRADE paragraph and
    invert the masked assertion below. Do not "fix" the test to keep it green.

    The peer's append lands BEFORE the real reader runs (after the count, which the
    function takes first), so the reader sees it. That is the opposite landing to
    `test_a_peer_append_between_the_count_and_the_read_does_not_flip_the_flag`, whose
    append follows the read, and it is the landing that masks.
    """
    import _fileops

    real_reader = _fileops.read_jsonl_with_recovery
    path = world / "aspirations.jsonl"

    # Control A: an intact file, undisturbed, reads ok.
    path.write_text('{"id": "asp-950"}\n{"id": "asp-951"}\n{"id": "asp-952"}\n')
    assert cd._load_jsonl_checked(path)[1] is True, "control A: an intact store reads ok"

    # Control B: ONE corrupt line, undisturbed -> 3 lines, 2 rows -> the flag works.
    path.write_text('{"id": "asp-950"}\nNOT-JSON {{\n{"id": "asp-951"}\n')
    rows, ok = cd._load_jsonl_checked(path)
    assert len(rows) == 2 and ok is False, "control B: an undisturbed corrupt store must alarm"

    landed = []

    def _append_then_read(p):
        # The peer's append lands after the count and before the read.
        with Path(p).open("a", encoding="utf-8") as fh:
            fh.write('{"id": "asp-953"}\n')
        landed.append(str(p))
        return real_reader(p)

    monkeypatch.setattr(_fileops, "read_jsonl_with_recovery", _append_then_read)

    # The limit: one corrupt line + one append in the window -> 3 lines counted, 3 rows read.
    rows, ok = cd._load_jsonl_checked(path)
    assert landed, "the stub never ran -- this test proved nothing"
    assert len(rows) == 3, "precondition: the read saw the appended row (3 counted, 3 parsed)"
    assert ok is True, ("KNOWN LIMIT: one append masks one corrupt line -- if this is False the "
                        "gap was closed; see the docstring")

    # Its bound: ONE append cannot mask TWO corrupt lines (3 rows < 4 lines).
    path.write_text('{"id": "asp-950"}\nNOT-JSON {{\n{"id": "asp-951"}\nNOT-JSON {{\n')
    landed.clear()
    rows, ok = cd._load_jsonl_checked(path)
    assert landed and len(rows) == 3, "precondition: 2 parsed rows plus the appended one"
    assert ok is False, "an append must mask no more corrupt lines than it adds"


@pytest.mark.parametrize("exc_type", [OSError, RuntimeError])
def test_a_failed_line_count_names_itself_and_the_other_silent_causes_stay_silent(
        world, monkeypatch, capsys, exc_type):
    """ defect 2: the count's swallow collapsed three causes into one silent value.

    `_load_jsonl_checked` returns `(rows, False)` with an empty stderr for a MISSING
    store, for a caller that OPTED OUT of the count, and -- until this fix -- for a
    count whose open() RAISED on a healthy store. The third is the cause the flag
    exists for (the synced mount misbehaves transiently, rb-2970, so it is EXPECTED in
    production): the store was fine, the MEASUREMENT broke, and nothing recorded it.
    The sibling g-115-10405 gave the fallback read a stderr line and left this branch
    untouched.

    guard-4448: the two silent causes are evidence only because the loud one is
    measured under the SAME capture -- a stderr that was never captured would pass
    them all. guard-2586: the count's text must not be the fallback's. The swallow
    stays BROAD on purpose (F-2: a failed count degrades only the flag, never the
    data), so a non-OSError is parametrized too: it must still name its class.
    """
    import _fileops

    path = world / "aspirations.jsonl"
    path.write_text('{"id": "asp-960"}\n{"id": "asp-961"}\n')
    monkeypatch.setattr(_fileops, "read_jsonl_with_recovery",
                        lambda p: [{"id": "asp-960"}, {"id": "asp-961"}])
    capsys.readouterr()  # drop anything the fixture printed

    # Control: a healthy, undisturbed read is ok and silent.
    rows, ok = cd._load_jsonl_checked(path)
    assert ok is True and len(rows) == 2
    assert capsys.readouterr().err == "", "control: a clean read must say nothing"

    # Cause 1 -- MISSING store: unread, and silent here by design (the caller announces it).
    assert cd._load_jsonl_checked(world / "absent.jsonl") == ([], False)
    assert capsys.readouterr().err == "", "a missing store must stay silent in this function"

    # Cause 2 -- the caller OPTED OUT of the count on a healthy store: unverified, silent.
    rows, ok = cd._load_jsonl_checked(path, count_lines=False)
    assert len(rows) == 2 and ok is False
    assert capsys.readouterr().err == "", "an opted-out count must stay silent"

    # Cause 3 -- the count's open() RAISES on a healthy store: the rows survive, the flag
    # degrades, and the failure names itself.
    real_open = Path.open

    def _open_raises(self, *a, **kw):
        if self == path:
            raise exc_type("simulated failure during the count")
        return real_open(self, *a, **kw)

    monkeypatch.setattr(Path, "open", _open_raises)
    rows, ok = cd._load_jsonl_checked(path)
    err = capsys.readouterr().err
    assert len(rows) == 2, "a COUNT failure must not discard rows that were read correctly"
    assert ok is False, "an unverifiable count must degrade the flag"
    assert "line count of aspirations.jsonl failed" in err and exc_type.__name__ in err, \
        f"the count's failure must name itself and its class on stderr, got {err!r}"
    assert "fallback read" not in err, "the count's text must differ from the fallback's"


# ── A question filed as a goal is listed ONCE, as a question ( u3c) ──────────
# pending-questions-add.sh files a question as a user-participant goal parked human_blocked.
# The reader now returns it as an open question, so without a filter the digest listed it a
# second time under "Needs you" goals and a third time under Blocked.

def _question_goal(gid, qid, **kw):
    g = _goal(gid, "pending", participants=["agent", "user"], user_leg_scope="architecture-decision",
              origin_signal=cd.pqg.ORIGIN_PREFIX + qid, title="Question: should we ship it?", age_d=2,
              defer_reason="human_blocked: waiting on the owner's answer or override of pending "
                           "question %s; the default action stands meanwhile" % qid,
              description="Owner question (legacy id %s), %s.\n\nQUESTION: should we ship it?"
                          % (qid, cd.pqg.DESCRIPTION_MARKER))
    g.update(kw)
    return g


def _reader_returning(qid):
    rows = [{"id": qid, "agent": "alpha", "status": "pending", "question": "should we ship it?",
             "default_action": "ship it", "created": (NOW - timedelta(days=2)).isoformat()}]

    def fake(script, *args, **kw):
        if str(script).endswith("pending-questions-read.sh"):
            return _Ran(json.dumps(rows))
        return None

    return fake


def _question_world(world, monkeypatch, *extra):
    monkeypatch.setattr(cd, "_bash", _reader_returning("pq-x"))
    _write(world, [{"id": "asp-1", "title": "Ship it", "status": "active", "goals": [
        _goal("g-1-1", "pending", participants=["agent", "user"], user_leg_scope="credential", age_d=10),
        _goal("g-1-3", "pending", defer_reason="human_blocked: needs your GUI click", age_d=5),
        _question_goal("g-1-9", "pq-x"), *extra]}])
    return cd.gather(world, "alpha", SINCE, NOW, 10)


def test_a_question_goal_is_listed_once_as_a_question_and_not_as_a_goal(world, monkeypatch):
    data = _question_world(world, monkeypatch)
    assert [n["id"] for n in data["needs"]] == ["g-1-1", "g-1-3"]
    assert [q["id"] for q in data["pqs"]] == ["pq-x"]
    md = cd.render(data, agent="alpha", since=SINCE, now=NOW, notes="", max_items=10)
    assert "- Needs you: **2** goal(s) + **1** open question(s)" in md
    assert "g-1-9" not in md and md.count("should we ship it?") == 1


def test_a_question_goal_is_not_counted_as_blocked_work(world, monkeypatch):
    data = _question_world(world, monkeypatch)
    assert [b["id"] for b in data["blocked"]] == ["g-1-3"]


def test_the_html_twin_does_not_list_it_twice_either(world, monkeypatch):
    data = _question_world(world, monkeypatch)
    html = cd.render_html(data, agent="alpha", since=SINCE, now=NOW, notes="", max_items=10)
    assert "g-1-9" not in html and html.count("should we ship it?") == 1


def test_a_follow_up_that_shares_the_origin_is_still_a_goal_that_needs_you(world, monkeypatch):
    # The all-blocked scan files "Follow up on <question>" under the same origin_signal. It is
    # ordinary work parked on the owner, not the question, so it keeps its place in the lists.
    follow_up = _goal("g-1-8", "pending", origin_signal="pending_question:pq-x", age_d=1,
                      title="Follow up on pq-x: should we ship it?",
                      defer_reason="human_blocked: waiting on the answer to pq-x")
    data = _question_world(world, monkeypatch, follow_up)
    assert "g-1-8" in [n["id"] for n in data["needs"]]
    assert "g-1-8" in [b["id"] for b in data["blocked"]]


# ---------------------------------------------------------------------------
# Queue burn: the burn meter's rows in both twins (intake_pressure.py; owner
# directive 2026-10-28: "the queue report will count HIGH filings")
# ---------------------------------------------------------------------------

def _meter_row(t, queued, parked, **over):
    row = {"schema": 1, "date": t.strftime("%Y-%m-%d"), "computed_at": t.strftime("%Y-%m-%dT%H:%M:%S"),
           "computed_by": "alpha", "window_hours": 72.0, "queued": queued, "parked": parked,
           "executable": queued - 60, "filed_per_day": 111.33, "filed_high_per_day": 29.33,
           "filed_still_parked_per_day": 39.67, "completions_per_day": 45.67, "depth_days": 53.3,
           "state": "pressured", "worker_claimable": 2300}
    row.update(over)
    return row


def _meter(world, *lines):
    path = world / "readings" / "burn-meter.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join((ln if isinstance(ln, str) else json.dumps(ln)) + "\n" for ln in lines),
                    encoding="utf-8")


def _three_days(world):
    _meter(world, _meter_row(NOW - timedelta(days=2, hours=1), 2600, 800),
           _meter_row(NOW - timedelta(days=1, hours=1), 2550, 830),
           _meter_row(NOW - timedelta(hours=1), 2496, 856))


def _unbalanced(html):
    from html.parser import HTMLParser

    class P(HTMLParser):
        def __init__(self):
            super().__init__()
            self.stack, self.bad = [], []

        def handle_starttag(self, t, a):
            if t not in ("br", "meta", "img", "hr"):
                self.stack.append(t)

        def handle_endtag(self, t):
            if self.stack and self.stack[-1] == t:
                self.stack.pop()
            else:
                self.bad.append(t)
    p = P()
    p.feed(html)
    return p.bad + p.stack


def test_the_queue_burn_reaches_both_twins_with_the_same_numbers(world):
    import html as _h
    _write(world, [{"id": "asp-1", "title": "Q", "status": "active", "goals": [_goal("g-1-1", "pending")]}])
    _three_days(world)
    data = cd.gather(world, "alpha", SINCE, NOW, 10)
    assert data["burn_read_ok"] is True
    line = cd._burn_summary(data)
    # The meter rows carry worker_claimable now (); the summary names it.
    assert line == ("Queue (2026-08-17): 2,496 queued (2,436 ready), 856 parked, 2,300 claimable "
                    "by a worker; queued -52/day over 2 d, empty in ~48 d; parked +28/day; "
                    "filed 111/day (29.3 HIGH, 39.7 still parked) vs completed 45.7/day")
    md = cd.render(data, agent="alpha", since=SINCE, now=NOW, notes="", max_items=10)
    assert "- " + line in md
    assert "## Queue burn (last 3 day(s))" in md
    assert "| 2026-08-17 | 2,496 | 2,436 | 856 | 111 (29.3) | 45.7 | 53.3 | pressured |" in md
    assert md.index("## In progress") < md.index("## Queue burn") < md.index("## Product signals")
    html = cd.render_html(data, agent="alpha", since=SINCE, now=NOW, notes="", max_items=10)
    assert 'color:#555">' + _h.escape(line) + "</p>" in html, "the TL;DR line, in its quiet colour"
    assert "Queue burn (last 3 day(s))" in html
    assert html.count(">2,496</td>") == 1 and ">111 (29.3)</td>" in html
    assert html.index(">In progress<") < html.index(">Queue burn (last")
    assert _unbalanced(html) == []


def test_a_pre_column_row_renders_worker_claimable_unmeasured_not_zero(world):
    """A row from a reading that predates the column () has no key, and
    the summary must say unmeasured — never a false 0 (guard-3016 reading rule)."""
    _write(world, [{"id": "asp-1", "title": "Q", "status": "active", "goals": [_goal("g-1-1", "pending")]}])
    _meter(world, _meter_row(NOW - timedelta(hours=1), 2496, 856, worker_claimable=None))
    data = cd.gather(world, "alpha", SINCE, NOW, 10)
    assert data["burn_read_ok"] is True
    line = cd._burn_summary(data)
    assert "856 parked, worker-claimable unmeasured;" in line


def test_no_meter_rows_yet_is_said_and_is_not_an_empty_queue(world):
    _write(world, [{"id": "asp-1", "title": "Q", "status": "active", "goals": [_goal("g-1-1", "pending")]}])
    data = cd.gather(world, "alpha", SINCE, NOW, 10)
    assert data["burn_read_ok"] is True and data["burn"]["latest"] is None
    md = cd.render(data, agent="alpha", since=SINCE, now=NOW, notes="", max_items=10)
    assert "- Queue: no daily reading yet" in md and "## Queue burn (last 0 day(s))" in md
    assert " 0 queued" not in md
    html = cd.render_html(data, agent="alpha", since=SINCE, now=NOW, notes="", max_items=10)
    assert "Queue: no daily reading yet" in html and _unbalanced(html) == []


def test_an_unreadable_meter_is_unknown_in_both_twins_not_a_quiet_queue(world):
    _write(world, [{"id": "asp-1", "title": "Q", "status": "active", "goals": [_goal("g-1-1", "pending")]}])
    _meter(world, _meter_row(NOW - timedelta(hours=1), 2496, 856), "{torn")
    data = cd.gather(world, "alpha", SINCE, NOW, 10)
    assert data["burn_read_ok"] is False
    md = cd.render(data, agent="alpha", since=SINCE, now=NOW, notes="", max_items=10)
    assert ("- Queue: UNKNOWN — the burn-meter read FAILED (1 unusable line(s)). "
            "This is not an empty queue.") in md
    assert "⚠ The burn-meter read was incomplete (1 unusable line(s))" in md
    assert "| 2026-08-17 | 2,496 |" in md, "the readable row is still shown"
    html = cd.render_html(data, agent="alpha", since=SINCE, now=NOW, notes="", max_items=10)
    assert "the burn-meter read FAILED" in html and "burn-meter read was incomplete" in html
    assert _unbalanced(html) == []


def test_an_absent_burn_flag_reads_as_a_failed_read(world):
    """guard-1718: the flag that suppresses an unsupportable all-clear must fail CLOSED."""
    _write(world, [{"id": "asp-1", "title": "Q", "status": "active", "goals": [_goal("g-1-1", "pending")]}])
    _three_days(world)
    data = cd.gather(world, "alpha", SINCE, NOW, 10)
    assert data.pop("burn_read_ok") is True, "positive control: the live read IS ok"
    md = cd.render(data, agent="alpha", since=SINCE, now=NOW, notes="", max_items=10)
    assert "- Queue: UNKNOWN" in md and "2,496 queued" not in md
    assert "Queue: UNKNOWN" in cd.render_html(data, agent="alpha", since=SINCE, now=NOW, notes="",
                                              max_items=10)


def test_a_meter_read_that_raises_is_a_failed_read_not_a_dead_digest(world, monkeypatch):
    import intake_pressure

    def boom(w):
        raise RuntimeError("store unreachable")
    monkeypatch.setattr(intake_pressure, "read_burn", boom)
    _write(world, [{"id": "asp-1", "title": "Q", "status": "active", "goals": [_goal("g-1-1", "pending")]}])
    data = cd.gather(world, "alpha", SINCE, NOW, 10)
    assert (data["burn_read_ok"], data["burn"]) == (False, {"problem": "the read raised RuntimeError"})
    md = cd.render(data, agent="alpha", since=SINCE, now=NOW, notes="", max_items=10)
    assert "- Queue: UNKNOWN — the burn-meter read FAILED (the read raised RuntimeError)." in md


def test_a_stale_meter_says_how_old_its_newest_row_is(world):
    import html as _h
    _write(world, [{"id": "asp-1", "title": "Q", "status": "active", "goals": [_goal("g-1-1", "pending")]}])
    _meter(world, _meter_row(NOW - timedelta(hours=73), 2496, 856))
    data = cd.gather(world, "alpha", SINCE, NOW, 10)
    line = cd._burn_summary(data)
    assert line.startswith("Queue (2026-08-14, STALE: 73 h old): 2,496 queued")
    assert "the trend needs two days of rows" in line
    html = cd.render_html(data, agent="alpha", since=SINCE, now=NOW, notes="", max_items=10)
    assert 'color:#b26a00">' + _h.escape(line) + "</p>" in html, "a stale meter is not in the quiet colour"


# ---------------------------------------------------------------------------
# Grant uses: the standing-grant receipt ledger in both twins (grant_use.py,
#  landed the ledger and the on-disk report;  puts it in the
# email the owner reads)
# ---------------------------------------------------------------------------

SINCE_ISO = SINCE.strftime("%Y-%m-%dT%H:%M:%S")


def _grant_row(t, gid, action="merge a PR", target="PR 7", **over):
    row = {"ts": t.strftime("%Y-%m-%dT%H:%M:%S"), "grant_id": gid, "action": action, "target": target,
           "goal_id": None, "writer": "manual", "agent": "alpha", "session_id": None, "grant_resolved": True}
    row.update(over)
    return row


def _ledger(world, *rows):
    (world / "grant-use.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")


def _grant_table(world):
    conv = world / "conventions"
    conv.mkdir(parents=True, exist_ok=True)
    (conv / "capability-routing.md").write_text(
        "## Standing User Grants\n\n| id | scope | note |\n|---|---|---|\n"
        "| grant-001 | **Merge product PRs** | x |\n| grant-002 | **Run billed verification** | y |\n",
        encoding="utf-8")


def _one_lane(world):
    _write(world, [{"id": "asp-1", "title": "Q", "status": "active", "goals": [_goal("g-1-1", "pending")]}])


def _both(world, data=None, max_items=10):
    data = data if data is not None else cd.gather(world, "alpha", SINCE, NOW, max_items)
    return (cd.render(data, agent="alpha", since=SINCE, now=NOW, notes="", max_items=max_items),
            cd.render_html(data, agent="alpha", since=SINCE, now=NOW, notes="", max_items=max_items))


def test_grant_uses_reach_both_twins_grouped_by_grant_and_newest_first(world):
    import html as _h
    _one_lane(world)
    _grant_table(world)
    gone = _grant_row(NOW - timedelta(hours=5), "grant-001", target="PR 8")
    _ledger(world,
            _grant_row(NOW - timedelta(days=4), "grant-002", target="before the window"),
            _grant_row(NOW - timedelta(hours=30), "grant-001", target="PR 6", goal_id="g-9-9"),
            _grant_row(NOW - timedelta(hours=2), "grant-001", action="merge <PR> & deploy", target="PR 7"),
            gone,
            {"ts": NOW.strftime("%Y-%m-%dT%H:%M:%S"), "op": "retire", "retires_grant": "grant-001",
             "retires_ts": gone["ts"], "retired_rows": 1, "reason": "wrong row"},
            _grant_row(NOW - timedelta(hours=1), "grant-002", action="start a run", target="batch 3",
                       writer="audit-user-to-agent-drop", agent="bravo"))
    data = cd.gather(world, "alpha", SINCE, NOW, 10)
    assert data["grants_read_ok"] is True and len(data["grants"]["rows"]) == 3
    md, html = _both(world, data)
    assert "## Grant uses this window (3 use(s), 2 grant(s))" in md
    g1, g2 = md.index("**grant-001** — Merge product PRs (2)"), md.index("**grant-002** — Run billed verification (1)")
    assert g1 < g2, "groups are in grant-id order, like the on-disk report"
    assert md.index("merge <PR> & deploy → PR 7") < md.index("merge a PR → PR 6 [g-9-9]"), "newest first inside a group"
    assert "before the window" not in md and "PR 8" not in md, "outside the window and retired rows are not live"
    assert "(audit-user-to-agent-drop, bravo)" in md
    assert "_Recorded only by: grant-use.sh record" in md and "never a census._" in md
    assert md.index("## Done this window") < md.index("## Grant uses") < md.index("## In progress")
    assert ">Grant uses this window (3 use(s), 2 grant(s))<" in html
    assert _h.escape("merge <PR> & deploy") in html and "merge <PR>" not in html
    assert html.index(">Done this window") < html.index(">Grant uses this window") < html.index(">In progress<")
    assert "never a census." in html and _unbalanced(html) == []


def test_a_window_with_no_grant_use_says_none_recorded_in_the_reports_own_words(world):
    import grant_use
    _one_lane(world)
    data = cd.gather(world, "alpha", SINCE, NOW, 10)
    assert data["grants_read_ok"] is True and data["grants"]["rows"] == []
    sentence = f"none recorded (since {SINCE_ISO})."
    assert sentence in grant_use.format_report([], since=SINCE_ISO), "the pin: the report prints this exact sentence"
    md, html = _both(world, data)
    assert "## Grant uses this window (0)" in md and sentence in md
    assert "never a census._" in md, "an empty window still says the ledger is a floor"
    assert sentence in html and "Grant uses this window (0)" in html and _unbalanced(html) == []
    assert "UNKNOWN" not in md.split("## Grant uses")[1].split("## In progress")[0]


def test_an_unreadable_ledger_is_unknown_in_both_twins_not_none_recorded(world, monkeypatch):
    import grant_use

    def boom(world_dir=None, since=None):
        raise OSError("store unreachable")
    monkeypatch.setattr(grant_use, "read_uses", boom)
    _one_lane(world)
    data = cd.gather(world, "alpha", SINCE, NOW, 10)
    assert (data["grants_read_ok"], data["grants"]) == (False, {"problem": "the read raised OSError"})
    md, html = _both(world, data)
    assert "## Grant uses this window (?)" in md
    assert ('⚠ Unknown — the grant-use ledger read FAILED (the read raised OSError). '
            'This is NOT "no grant was used".') in md
    assert "none recorded" not in md
    assert "the grant-use ledger read FAILED" in html and "none recorded" not in html and _unbalanced(html) == []


def test_an_absent_grants_flag_reads_as_a_failed_read(world):
    """guard-1718: the flag that suppresses an unsupportable all-clear must fail CLOSED."""
    _one_lane(world)
    _ledger(world, _grant_row(NOW - timedelta(hours=2), "grant-001"))
    data = cd.gather(world, "alpha", SINCE, NOW, 10)
    assert data.pop("grants_read_ok") is True, "positive control: the live read IS ok"
    md, html = _both(world, data)
    assert "Unknown — the grant-use ledger read FAILED" in md and "grant-001" not in md.split("## Grant uses")[1].split("## In progress")[0]
    assert "the grant-use ledger read FAILED" in html


def test_the_grant_section_is_bounded_and_every_cut_is_announced_in_both_twins(world):
    _one_lane(world)
    _grant_table(world)
    rows = [_grant_row(NOW - timedelta(hours=h), "grant-001", target=f"PR {h}") for h in range(1, 6)]
    rows += [_grant_row(NOW - timedelta(hours=1, minutes=n), f"grant-1{n:02d}") for n in range(11)]
    _ledger(world, *rows)
    data = cd.gather(world, "alpha", SINCE, NOW, 10)
    md, html = _both(world, data)
    rest = f"grant-use.sh report --since {SINCE_ISO}"
    assert "## Grant uses this window (16 use(s), 12 grant(s))" in md
    assert "**grant-001** — Merge product PRs (5)" in md
    assert all(f"→ PR {h}" in md for h in (1, 2, 3)) and not any(f"→ PR {h}" in md for h in (4, 5)), "the 3 newest show"
    assert f"  - … +2 more ({rest})" in md, "the 2 rows past the per-grant cap are announced and located"
    assert f"… and 2 more grant(s) ({rest})" in md, "the 2 grants past max_items are announced and located"
    assert "**grant-108**" in md and "**grant-109**" not in md and "**grant-110**" not in md
    assert f"… +2 more ({rest})" in html and f"… and 2 more grant(s) ({rest})" in html
    assert ">grant-108<" in html and ">grant-109<" not in html
    assert _unbalanced(html) == []


def test_a_grant_off_the_table_is_labelled_and_an_unreadable_table_is_said(world):
    _one_lane(world)
    _ledger(world, _grant_row(NOW - timedelta(hours=2), "grant-099", target="PR 1"))
    # No capability-routing.md at all: the table could not be read, which is not "grant-099 is dangling".
    md, html = _both(world)
    assert "NOT IN THE STANDING-GRANT TABLE" not in md and "NOT IN THE STANDING-GRANT TABLE" not in html
    assert "The standing-grant table could not be read, so scope labels are omitted." in md
    assert "scope labels are omitted" in html
    _grant_table(world)
    md, html = _both(world)
    assert "**grant-099** — NOT IN THE STANDING-GRANT TABLE (1)" in md
    assert "NOT IN THE STANDING-GRANT TABLE</span>" in html and "scope labels are omitted" not in md


# ---- the window's population is the live+archive union (LLM-reduction item 67) -----------------------
# With a since, the digest asks pipeline-read.sh --resolved-since, so a hypothesis archived inside the window
# is counted. The live-only --stage resolved read is the fallback (a daemon not yet serving the selector) and
# the lifetime read (no since).

def _union_gather(world, monkeypatch, *, union=None, live=None, since=SINCE):
    import subprocess as sp
    calls = []

    def fake_bash(script, *args, timeout=60):
        calls.append(args)
        if script.endswith("pipeline-read.sh") and "--resolved-since" in args:
            if union is None:
                return sp.CompletedProcess(args, 1, "", "unknown selector")
            return sp.CompletedProcess(args, 0, json.dumps(union), "")
        if script.endswith("pipeline-read.sh") and "--stage" in args and live is not None:
            return sp.CompletedProcess(args, 0, json.dumps(live), "")
        return None
    monkeypatch.setattr(cd, "_bash", fake_bash)
    return cd.gather(world, "alpha", since, NOW, 10), calls


def _row(rid, outcome, stage="archived", hours_ago=5):
    at = (NOW - timedelta(hours=hours_ago)).isoformat()
    return {"id": rid, "stage": stage, "outcome": outcome, "resolved_at": at, "outcome_date": None,
            "placed_by": "resolved_at", "title": f"title {rid}"}


def test_window_counts_come_from_the_union_read_including_archived(world, monkeypatch):
    union = {"since": SINCE.isoformat(),
             "counts": {"unplaceable_by_outcome": {"CONFIRMED": 1, "CORRECTED": 1, "EXPIRED": 4}},
             "records": [_row("a1", "CONFIRMED"), _row("a2", "CORRECTED", hours_ago=2),
                         _row("l1", "CONFIRMED", stage="resolved"), _row("x1", "EXPIRED")]}
    data, calls = _union_gather(world, monkeypatch, union=union)
    hyp = data["hyp"]
    assert (hyp["window_confirmed"], hyp["window_corrected"], hyp["window_unplaceable"]) == (2, 1, 2)
    assert hyp["window_source"] == "resolved_since"
    assert [c["id"] for c in hyp["corrected"]] == ["a2"] and hyp["corrected"][0]["title"] == "title a2"
    assert ("--resolved-since", SINCE.isoformat()) in calls
    assert not any("--stage" in a for a in calls)  # the live-only read is not made when the union read answered


def test_window_falls_back_to_the_live_read_when_the_selector_fails(world, monkeypatch):
    live = [{"id": "h1", "outcome": "CONFIRMED", "resolved_at": (NOW - timedelta(hours=5)).isoformat()}]
    data, calls = _union_gather(world, monkeypatch, union=None, live=live)
    assert (data["hyp"]["window_confirmed"], data["hyp"]["window_source"]) == (1, "live_only")
    assert any("--stage" in a for a in calls)


def test_window_falls_back_when_the_union_read_is_malformed(world, monkeypatch):
    live = [{"id": "h1", "outcome": "CORRECTED", "resolved_at": (NOW - timedelta(hours=5)).isoformat()}]
    data, _ = _union_gather(world, monkeypatch, union={"unexpected": True}, live=live)
    assert (data["hyp"]["window_corrected"], data["hyp"]["window_source"]) == (1, "live_only")


def test_lifetime_digest_does_not_ask_for_a_window(world, monkeypatch):
    data, calls = _union_gather(world, monkeypatch, union={"counts": {}, "records": []}, live=[], since=None)
    assert not any("--resolved-since" in a for a in calls)
    assert data["hyp"]["window_source"] == "live_only"
