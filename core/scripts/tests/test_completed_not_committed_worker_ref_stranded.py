"""test_completed_not_committed_worker_ref_stranded.py — .

THE BLINDNESS THIS PINS. A commit delivered on refs/workers/** satisfies every
question tiers 1-2 ask ("pushed somewhere?", "on a remote branch?") while never
having reached the repo's landing ref — and the sweep's own docstring once let
"flagged 0" read as "every completed goal's work landed in git/origin".
Measured 2026-12-09 14:58Z (bravo, cc-13): five goal commits sat on
refs/workers/** off origin/main while a fleet-wide run read "flagged 0 of
2128". The owner's goal requires a detector that names each such commit once a
drain has passed it or a stated ceiling has passed, a consumer that routes the
finding to the carrier-drain goal, and NO new refusal anywhere at the close
step (guard-4638 — a worker Body may close before its commit lands).

REAL REPOS, following the convention proven in
test_completed_not_committed_worker_ref_probe.py: the thing under test is what
real git does with a real refs/workers/** ref and a real rev-list range, so
nothing is injected below the API. The classifier half is ALSO pinned pure,
because its composition rule (rb-13031/rb-10749) and ceiling rule are decision
logic, not git behavior.

ANTI-VACUITY. `test_route_fires_only_when_there_is_something_to_route` proves
the routing consumer DISCRIMINATES — without it every "route fired" assertion
below would pass against a function that always calls the producer, which is
precisely the mutation this file must not survive (guard-1793).

EXCLUDED, named rather than implied:
  * the reducer's drain itself (worker_ref_drain family) — out of scope; this
    file pins the DETECTOR and the ROUTE that makes the drain due, not what the
    drain does once claimed.
  * pull_signal_producer.decide() — covered by its own suite; the route half
    here is monkeypatched at subprocess.run, which is the seam where this
    module's wiring lives.
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

CORE_SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(CORE_SCRIPTS))

_spec = importlib.util.spec_from_file_location(
    "cnc_worker_ref_stranded", CORE_SCRIPTS / "completed-not-committed-sweep.py")
cnc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cnc)

REF = "refs/workers/fixture-agent/sid-0001"


def _run(cwd, *args):
    p = subprocess.run(["git", "-C", str(cwd), *args],
                       capture_output=True, text=True, timeout=60)
    assert p.returncode == 0, f"git {' '.join(args)} failed: {p.stderr}"
    return p.stdout.strip()


def _commit(repo, name, message, date):
    (Path(repo) / name).write_text(name)
    _run(repo, "add", name)
    env = {"GIT_AUTHOR_DATE": date, "GIT_COMMITTER_DATE": date}
    p = subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", message],
                       capture_output=True, text=True, timeout=60, env={
                           "PATH": "/usr/bin:/bin", **env})
    assert p.returncode == 0, f"git commit failed: {p.stderr}"
    return _run(repo, "rev-parse", "HEAD")


def _build(tmp):
    """Work repo + bare origin carrying the three delivery shapes tier 3 must
    tell apart: landed (ancestor of origin/main), worker-only (on the carrier
    ref, off main), content-free sync (on the carrier ref, names no goal)."""
    origin = Path(tmp) / "origin.git"
    work = Path(tmp) / "work"
    subprocess.run(["git", "init", "-q", "--bare", str(origin)], check=True)
    subprocess.run(["git", "init", "-q", "-b", "main", str(work)], check=True)
    _run(work, "config", "user.email", "fixture@example.invalid")
    _run(work, "config", "user.name", "fixture")
    _run(work, "remote", "add", "origin", str(origin))

    shas = {}
    shas["landed"] = _commit(work, "base.txt", "chore: base",
                             "2026-12-08T00:00:00Z")
    _run(work, "push", "-q", "origin", "main")

    # Worker-only goal commit on the carrier ref, 30h old — past the ceiling.
    _run(work, "checkout", "-q", "-b", "wk", shas["landed"])
    shas["worker_goal"] = _commit(
        work, "worker-only.txt", "fix(g-391-49): stranded deliverable",
        "2026-12-08T00:00:00Z")
    _run(work, "push", "-q", "origin",
         "wk:refs/workers/fixture-agent/sid-0001")

    # Content-free sync commit, also on the carrier ref, also 30h old — must be
    # counted in content_free_skipped, never reported as stranded work.
    shas["sync"] = _commit(work, "sync-marker.txt",
                           "chore: sync worker ref to origin/main",
                           "2026-12-08T00:00:00Z")
    _run(work, "push", "-q", "origin",
         "wk:refs/workers/fixture-agent/sid-0001")

    # Fresh worker-only commit, 1h old — inside the ceiling, must stay quiet.
    _run(work, "checkout", "-q", "-b", "wk2", shas["landed"])
    shas["fresh"] = _commit(work, "fresh.txt",
                            "fix(g-391-46): still in flight",
                            "2026-12-09T14:00:00Z")
    _run(work, "push", "-q", "origin",
         "wk2:refs/workers/fixture-agent/sid-0002")

    _run(work, "checkout", "-q", "main")
    cnc._fetch_origin([work])
    return work, shas


@pytest.fixture(scope="module")
def repo():
    tmp = tempfile.mkdtemp(prefix="cnc-wrs-")
    work, shas = _build(tmp)
    return work, shas


GOALS = [
    {"id": "g-391-49", "_source": "world", "title": "first unit",
     "status": "completed"},
    {"id": "g-391-46", "_source": "world", "title": "pending unit",
     "status": "pending"},
]


def test_pure_classifier_composition_and_ceiling():
    """The composition filter (rb-13031/rb-10749) and the ceiling rule, pinned
    without git: a subject naming no goal id is content-free, never stranded; a
    commit inside the ceiling stays quiet; an unresolvable goal id still gets a
    row (the id is evidence in its own right); and BOTH subject shapes name a
    goal — the parenthesized scope marker AND the bare "<goal-id>:" prefix that
    2 of bravo's 5 measured stranded commits used (g-391-55)."""
    import datetime as dt
    now = dt.datetime(2026, 12, 9, 15, 0, 0)
    # 1796814000 = 2026-12-09T11:00Z (~4h old — inside a 24h ceiling)
    # 1796731200 = 2026-12-08T12:00Z (~27h old — past the ceiling)
    commits = [
        {"sha": "a" * 40, "epoch": "1796814000",
         "subject": "chore: sync worker ref to origin/main", "ref": REF},
        {"sha": "b" * 40, "epoch": "1796731200",
         "subject": "fix(g-391-49): stranded deliverable", "ref": REF},
        {"sha": "c" * 40, "epoch": "1796814000",
         "subject": "fix(g-391-46): still in flight", "ref": REF},
        {"sha": "d" * 40, "epoch": "1796731200",
         "subject": "fix(g-999-1): goal not in any queue", "ref": REF},
        # BARE-prefix shape, the exact form of the two commits the
        # parenthesized-only needle used to file as content_free ().
        {"sha": "e" * 40, "epoch": "1796731200",
         "subject": "g-391-49: defer clear inside a not-due release's window",
         "ref": REF},
    ]
    rows, content_free, quiet = cnc.classify_worker_ref_commits(
        commits, GOALS, "fixture-agent", now, 24.0, None)
    assert content_free == 1  # the chore sync is counted, not dropped silently
    ids = {r["goal_id"] for r in rows}
    assert ids == {"g-391-49", "g-999-1"}  # fresh + content-free excluded
    # the bare-prefix commit produced its own row for the SAME goal id
    assert sum(1 for r in rows if r["goal_id"] == "g-391-49") == 2
    bare = next(r for r in rows
                if r["goal_id"] == "g-391-49" and r["sha"] == "e" * 40)
    assert bare["goal_record_found"] is True
    by_id = {r["goal_id"]: r for r in rows}
    assert by_id["g-391-49"]["goal_record_found"] is True
    assert by_id["g-391-49"]["last_drain_disposition"].startswith("unmeasured")
    assert by_id["g-999-1"]["goal_record_found"] is False
    # receipts present -> the row names the disposition, not "unmeasured"
    rows2, _, _ = cnc.classify_worker_ref_commits(
        commits, GOALS, "fixture-agent", now, 24.0, {"b" * 12: {"outcome": "STOP"}})
    assert any(r["goal_id"] == "g-391-49"
               and r["last_drain_disposition"] == "retire-receipt: STOP"
               for r in rows2)
    # : every named row carries named_by / named_why; the quiet list
    # states WHY the fresh commit stays quiet (drain unmeasured + inside ceiling)
    assert all(r["named_by"] in ("drain", "age", "drain+age") for r in rows)
    assert all(r["named_why"] for r in rows)
    assert any(q["goal_id"] == "g-391-46" and "drain-unmeasured" in q["reason"]
               for q in quiet), f"fresh commit quiet reason missing: {quiet}"


def test_detector_names_worker_ref_commits_off_landing(repo):
    """POSITIVE CONTROL — the replay shape. The five commits bravo measured at
    14:58Z were goal commits on refs/workers/** off origin/main; the fixture
    reproduces that shape with real refs, and the detector must name them."""
    work, shas = repo
    entries, content_free, unreadable, _quiet, _drain, _carry = (
        cnc.build_worker_ref_stranded(
            [work], {str(work): "origin/main"}, GOALS,
            cnc.dt.datetime(2026, 12, 9, 15, 0, 0), 24.0))
    assert unreadable == []
    assert content_free == 1  # the sync commit is counted, never stranded
    named = {e["goal_id"]: e for e in entries}
    assert "g-391-49" in named, f"stranded goal commit not named: {entries}"
    assert named["g-391-49"]["sha"] == shas["worker_goal"]
    assert named["g-391-49"]["sha12"] == shas["worker_goal"][:12]
    assert named["g-391-49"]["ref"] == REF


def test_landed_commit_stays_quiet(repo):
    """NEGATIVE CONTROL. A commit that IS an ancestor of origin/main never
    appears in the landing..<ref> range, so it cannot be reported — a landed
    commit stays quiet."""
    work, shas = repo
    entries, _, _, _, _, _ = cnc.build_worker_ref_stranded(
        [work], {str(work): "origin/main"}, GOALS,
        cnc.dt.datetime(2026, 12, 9, 15, 0, 0), 24.0)
    assert all(e["sha"] != shas["landed"] for e in entries)


def test_fresh_commit_inside_ceiling_stays_quiet(repo):
    """The age ceiling, pinned: a 1h-old worker-only commit ( in the
    fixture) is inside the 24h ceiling — a drain may still be due — so it is
    not named. Lowering the ceiling below the commit's age names it: the
    ceiling is STATED, not implicit (outcome 1)."""
    work, shas = repo
    quiet, _, _, _, _, _ = cnc.build_worker_ref_stranded(
        [work], {str(work): "origin/main"}, GOALS,
        cnc.dt.datetime(2026, 12, 9, 15, 0, 0), 24.0)
    assert all(e["goal_id"] != "g-391-46" for e in quiet)
    loud, _, _, _, _, _ = cnc.build_worker_ref_stranded(
        [work], {str(work): "origin/main"}, GOALS,
        cnc.dt.datetime(2026, 12, 9, 15, 0, 0), 0.5)
    assert any(e["goal_id"] == "g-391-46" for e in loud)


def test_route_fires_only_when_there_is_something_to_route(repo, monkeypatch):
    """ANTI-VACUITY + mutation test (outcome 2). With entries present the
    producer MUST be invoked (the route fires); with zero entries it MUST NOT
    be. A route that always fires would pass the first half and fail here."""
    work, _ = repo
    calls = []

    def fake_run(args, **kwargs):
        calls.append(args)

        class R:
            stdout = "SET worker-ref-stranded signal\n"
            stderr = ""
            returncode = 0
        return R()

    monkeypatch.setattr(cnc.subprocess, "run", fake_run)
    entries = [{"goal_id": "g-391-49", "sha12": "aaaaaaaaaaaa",
                "age_hours": 30.0, "repo": str(work)}]
    verdict = cnc.route_worker_ref_stranded(entries, [work],
                                            {str(work): "origin/main"})
    assert verdict == "SET"
    # exactly ONE producer invocation for the batch (not one per entry, and not
    # the two repo git reads the --base record makes through the same seam)
    assert sum(1 for a in calls if "pull-signal-set.sh" in str(a)) == 1

    calls.clear()
    assert cnc.route_worker_ref_stranded([], [work], {}) is None
    assert calls == []  # nothing to route: the producer is NOT invoked


def test_route_failure_never_breaks_the_sweep(monkeypatch):
    """FAIL-SOFT contract: a producer that raises (missing daemon, dead
    network) yields a verdict string, never an exception — a visibility
    instrument must not break the sweep that carries it."""
    def boom(args, **kwargs):
        raise OSError("producer unreachable")

    monkeypatch.setattr(cnc.subprocess, "run", boom)
    entries = [{"goal_id": "g-391-49", "sha12": "aaaaaaaaaaaa",
                "age_hours": 30.0, "repo": None}]
    assert cnc.route_worker_ref_stranded(entries, [], {}) == "route-failed"


# ── : the drain arm ────────────────────────────────────────────────
# The replay of the 2026-12-09 14:58Z state (bravo, cc-13): five goal commits
# sat on refs/workers/** off origin/main, ages 0.3-7.5h — ALL inside the
# 24h ceiling, so the age-only detector named none of them. The drain arm must
# name every one once a carrier drain has run after it, with the DEFAULT
# settings (ceiling 24h, consumer ), and the report must state why
# everything else stays quiet.

DRAIN_GOALS = GOALS + [
    {"id": "g-306-284", "_source": "world",
     "title": "recurring carrier drain", "status": "in-progress",
     "lastAchievedAt": "2026-12-09T15:00:00"},  # drain ran 1 min ago
]

REPLAY_COMMITS = [
    # sha, epoch (2026-12-09), subject — the five measured goal commits
    {"sha": "f" * 40, "epoch": "1796823600",  # 13:40Z — 1.3h old
     "subject": "fix(g-391-49): close the first unit", "ref": REF},
    {"sha": "0" * 40, "epoch": "1796825400",  # 14:10Z — 0.8h old
     "subject": "fix(g-391-46): pending unit deliverable", "ref": REF},
    {"sha": "1" * 40, "epoch": "1796825820",  # 14:17Z — 0.7h old
     "subject": "fix(g-378-17874): another goal", "ref": REF},
    {"sha": "2" * 40, "epoch": "1796826180",  # 14:23Z — 0.6h old
     "subject": "fix(g-306-687): third goal", "ref": REF},
    {"sha": "3" * 40, "epoch": "1796826480",  # 14:28Z — 0.5h old
     "subject": "fix(g-374-3030): fourth goal", "ref": REF},
    # the other two shapes: a content-free sync (counted, never stranded) and
    # a goal commit the drain has NOT run after (quiet, reason stated).
    {"sha": "4" * 40, "epoch": "1796826780",  # 14:33Z
     "subject": "chore: sync worker ref to origin/main", "ref": REF},
    {"sha": "5" * 40, "epoch": "1796828700",  # 15:05Z — AFTER the 15:00Z drain
     "subject": "fix(g-999-9): landed after the drain", "ref": REF},
]


def test_drain_arm_names_fresh_commits_inside_ceiling():
    """OUTCOME 2 (pure half). With a measurable drain time, every measured
    commit is named by the drain arm even though ALL are inside the 24h
    ceiling — the ceiling is no longer the only thing that can name a commit.
    Each row says WHICH arm named it; the content-free sync is counted; the
    commit the drain ran BEFORE is quiet with its reason stated."""
    import datetime as dt
    now = dt.datetime(2026, 12, 9, 15, 0, 0)
    drain_at = dt.datetime(2026, 12, 9, 15, 0, 0)  # == now
    rows, content_free, quiet = cnc.classify_worker_ref_commits(
        REPLAY_COMMITS, DRAIN_GOALS, "fixture-agent", now, 24.0, None,
        drain_at=drain_at, consumer_goal_id="g-306-284")
    assert content_free == 1
    named_ids = {r["goal_id"] for r in rows}
    assert named_ids == {"g-391-49", "g-391-46", "g-378-17874",
                         "g-306-687", "g-374-3030"}, f"rows: {rows}"
    # every measured commit is named BY THE DRAIN ARM alone (all < 24h old)
    assert all(r["named_by"] == "drain" for r in rows), f"rows: {rows}"
    assert all(r["named_why"].startswith("drain-at") for r in rows)
    assert all(r["drain_at"] == drain_at.isoformat(timespec="seconds")
               for r in rows)
    # the commit the drain ran BEFORE: quiet, and the report says WHY
    assert not any(r["goal_id"] == "g-999-9" for r in rows)
    assert any(q["goal_id"] == "g-999-9" and "no-drain-since" in q["reason"]
               for q in quiet), f"quiet reasons missing: {quiet}"


def test_drain_arm_and_age_arm_both_fire_names_drain_plus_age():
    """The arms compose: a commit that is BOTH drained-after AND past the
    ceiling is named by both, and says so (named_by == "drain+age")."""
    import datetime as dt
    now = dt.datetime(2026, 12, 9, 15, 0, 0)
    drain_at = dt.datetime(2026, 12, 9, 14, 30, 0)
    commits = [
        # 31h old (past a 24h ceiling) AND after the 14:30Z drain
        {"sha": "6" * 40, "epoch": "1796716800",  # 2026-12-08T08:00Z
         "subject": "fix(g-391-49): old and drained-after", "ref": REF},
    ]
    rows, content_free, quiet = cnc.classify_worker_ref_commits(
        commits, DRAIN_GOALS, "fixture-agent", now, 24.0, None,
        drain_at=drain_at, consumer_goal_id="g-306-284")
    assert content_free == 0 and quiet == []
    assert len(rows) == 1
    assert rows[0]["named_by"] == "drain+age"
    assert rows[0]["named_why"].startswith("drain-at")


def test_unmeasured_drain_time_is_never_read_as_no_drain():
    """OUTCOME 3. drain_at None (no consumer lastAchievedAt, no receipt) is
    UNMEASURED: a fresh commit stays quiet but its quiet reason says
    'drain-unmeasured' — never 'no drain has run'. A drain that DID run after
    a commit is named via the retire receipt alone (receipts readable)."""
    import datetime as dt
    now = dt.datetime(2026, 12, 9, 15, 0, 0)
    # (a) UNMEASURED: fresh commit quiet, reason states unmeasured
    rows, content_free, quiet = cnc.classify_worker_ref_commits(
        REPLAY_COMMITS, DRAIN_GOALS, "fixture-agent", now, 24.0, None,
        drain_at=None, consumer_goal_id="g-306-284")
    assert rows == []
    assert content_free == 1
    assert any(q["goal_id"] == "g-391-49" and "drain-unmeasured" in q["reason"]
               for q in quiet), f"quiet reasons missing: {quiet}"
    # (b) receipt for the sha: the drain reached it — named, no store time needed
    rows2, _, _ = cnc.classify_worker_ref_commits(
        [c for c in REPLAY_COMMITS if c["sha"] == "f" * 40], DRAIN_GOALS,
        "fixture-agent", now, 24.0,
        {"f" * 12: {"outcome": "RETIRE", "retired_at": "2026-12-09T14:55:00"}},
        drain_at=None, consumer_goal_id="g-306-284")
    assert len(rows2) == 1 and rows2[0]["named_by"] == "drain"
    assert rows2[0]["named_why"].startswith("retire-receipt")


def test_drain_time_resolution_prefers_receipt_and_store():
    """_resolve_drain_time: store lastAchievedAt and a newer receipt combine to
    max(); a receipt-only box (store time absent) resolves from the receipt;
    neither resolves to None (UNMEASURED)."""
    import datetime as dt
    goals = [{"id": "g-306-284", "lastAchievedAt": "2026-12-09T15:00:00"}]
    # store newer than receipt -> store wins
    d1 = cnc._resolve_drain_time(
        "g-306-284", goals, {"aaaa12": {"retired_at": "2026-12-09T14:00:00"}})
    assert d1 == dt.datetime(2026, 12, 9, 15, 0, 0)
    # receipt newer than store -> receipt wins
    d2 = cnc._resolve_drain_time(
        "g-306-284", goals, {"aaaa12": {"retired_at": "2026-12-09T15:30:00"}})
    assert d2 == dt.datetime(2026, 12, 9, 15, 30, 0)
    # no store record -> receipt alone
    d3 = cnc._resolve_drain_time(
        "g-306-284", [], {"aaaa12": {"retired_at": "2026-12-09T15:30:00"}})
    assert d3 == dt.datetime(2026, 12, 9, 15, 30, 0)
    # neither -> UNMEASURED
    assert cnc._resolve_drain_time("g-306-284", [], None) is None
    assert cnc._resolve_drain_time("g-306-284", [], {}) is None


def test_detector_replays_1458_state_with_default_settings(tmp_path):
    """OUTCOME 2 (impure half). The five measured commits, real git refs,
    DEFAULT ceiling (24h): with a measurable drain time all five are named by
    the drain arm; the content-free sync is counted; the commit the drain ran
    before is quiet with its reason stated. No --worker-ref-ceiling-hours 0.25
    trick — the DEFAULT settings name what the 14:58Z state measured."""
    origin = tmp_path / "origin.git"
    work = tmp_path / "work"
    subprocess.run(["git", "init", "-q", "--bare", str(origin)], check=True)
    subprocess.run(["git", "init", "-q", "-b", "main", str(work)], check=True)
    _run(work, "config", "user.email", "fixture@example.invalid")
    _run(work, "config", "user.name", "fixture")
    _run(work, "remote", "add", "origin", str(origin))
    base = _commit(work, "base.txt", "chore: base", "2026-12-08T00:00:00Z")
    _run(work, "push", "-q", "origin", "main")
    # Six commits at 14:30Z (BEFORE the monkeypatched 14:45Z drain) and one
    # post-drain commit at 14:50Z. The six pre-drain commits are all named by
    # the drain arm; the 14:50Z commit the drain ran BEFORE stays quiet with
    # its reason stated. (The age arm stays off: the ceiling is 24h.)
    _run(work, "checkout", "-q", "-b", "wk", base)
    for name, msg in [
        ("w1.txt", "fix(g-391-49): close the first unit"),
        ("w2.txt", "fix(g-391-46): pending unit deliverable"),
        ("w3.txt", "fix(g-378-17874): another goal"),
        ("w4.txt", "fix(g-306-687): third goal"),
        ("w5.txt", "fix(g-374-3030): fourth goal"),
        ("sync.txt", "chore: sync worker ref to origin/main"),
    ]:
        _commit(work, name, msg, "2026-12-09T14:30:00Z")
        _run(work, "push", "-q", "origin",
             "wk:refs/workers/fixture-agent/sid-0001")
    _commit(work, "late.txt", "fix(g-999-9): landed after the drain",
            "2026-12-09T14:50:00Z")
    _run(work, "push", "-q", "origin",
         "wk:refs/workers/fixture-agent/sid-0001")
    _run(work, "checkout", "-q", "main")
    cnc._fetch_origin([work])
    # build_worker_ref_stranded resolves drain time from the store + config;
    # monkeypatch the two impure seams so the replay is hermetic (the PURE
    # logic is already pinned above — this pins the wiring).
    now = cnc.dt.datetime(2026, 12, 9, 15, 0, 0)
    monkey_drain = cnc.dt.datetime(2026, 12, 9, 14, 45, 0)
    orig_resolve = cnc._resolve_drain_time
    orig_consumer = cnc._read_carrier_consumer_goal
    cnc._resolve_drain_time = lambda gid, ga, rec: monkey_drain
    cnc._read_carrier_consumer_goal = lambda: "g-306-284"
    try:
        entries, content_free, unreadable, quiet, drain_at, _carry = (
            cnc.build_worker_ref_stranded(
                [work], {str(work): "origin/main"}, DRAIN_GOALS, now, 24.0))
    finally:
        cnc._resolve_drain_time = orig_resolve
        cnc._read_carrier_consumer_goal = orig_consumer
    assert unreadable == []
    assert drain_at == monkey_drain
    assert content_free == 1
    named = {e["goal_id"]: e for e in entries}
    assert set(named) == {"g-391-49", "g-391-46", "g-378-17874",
                          "g-306-687", "g-374-3030"}, f"entries: {entries}"
    assert all(e["named_by"] == "drain" for e in entries), f"entries: {entries}"
    assert any(q["goal_id"] == "g-999-9" for q in quiet)


def test_mutation_arm_removed_rows_disappear_and_return():
    """OUTCOME 3 (mutation test). The drain arm is what names the fresh
    commits: remove the arm (pass drain_at=None AND receipts=None, and a
    ceiling that stays above every commit's age) and the rows DISAPPEAR; the
    arm present again and they RETURN. The unreadable drain time is stated as
    UNMEASURED, never read as 'no drain has run'."""
    import datetime as dt
    now = dt.datetime(2026, 12, 9, 15, 0, 0)
    drain_at = dt.datetime(2026, 12, 9, 15, 0, 0)
    measured = [c for c in REPLAY_COMMITS
                if not c["subject"].startswith("chore:")
                and "g-999-9" not in c["subject"]]
    # ARM PRESENT: every measured commit is named (drain arm).
    rows_on, _, _ = cnc.classify_worker_ref_commits(
        measured, DRAIN_GOALS, "fixture-agent", now, 24.0, None,
        drain_at=drain_at, consumer_goal_id="g-306-284")
    assert len(rows_on) == 5, f"arm present: {rows_on}"
    # ARM REMOVED (unmeasured + 24h ceiling above every age): rows disappear.
    rows_off, _, quiet_off = cnc.classify_worker_ref_commits(
        measured, DRAIN_GOALS, "fixture-agent", now, 24.0, None,
        drain_at=None, consumer_goal_id="g-306-284")
    assert rows_off == [], f"arm removed: {rows_off}"
    assert len(quiet_off) == 5
    # the removal reason says UNMEASURED, never "no drain"
    assert all("drain-unmeasured" in q["reason"] for q in quiet_off), \
        f"quiet reasons: {quiet_off}"
    assert all("no drain" not in q["reason"] for q in quiet_off), \
        f"quiet reasons read unmeasured as no-drain: {quiet_off}"


# ── : the CARRY arm ───────────────────────────────────────────────
# The two readers that disagreed: worker-ref-consume.sh --check excludes a
# tip under a live CARRY hold (worker_ref_carries.py, state=held), while the
# sweep's tier-3 lane named the same commits anyway and stamped the drain's
# pull_signal. A held tip is a DELIBERATE placement decision — the sweep must
# not name it, and the report must say WHY the lane stayed quiet for it.
# Every state except `held` is NOT held and falls through to the detector.

def _carry_ledger(tmp_path):
    path = tmp_path / "worker-ref-carries.jsonl"
    return str(path)


def _hold_records(tip_sha, ref=REF, disposition="carry",
                  expires_at="2026-12-09T23:00:00", owner_goal="g-306-722"):
    return [{
        "ts": "2026-12-09T14:00:00", "disposition": disposition, "ref": ref,
        "tip_sha": tip_sha, "owner_goal": owner_goal,
        "reason": "placement hold awaiting external gate",
        "expires_at": expires_at, "recorded_by": "fixture", "sid": "sid-0001",
    }]


def test_carried_tip_is_not_named_and_report_states_why(tmp_path, monkeypatch):
    """OUTCOME 1 (held). A live hold on the ref's exact current tip: the
    detector names NOTHING for that ref, and carry_quiet carries the hold's
    owner/reason/expiry so the report says why the lane stayed quiet."""
    origin = tmp_path / "origin.git"
    work = tmp_path / "work"
    subprocess.run(["git", "init", "-q", "--bare", str(origin)], check=True)
    subprocess.run(["git", "init", "-q", "-b", "main", str(work)], check=True)
    _run(work, "config", "user.email", "fixture@example.invalid")
    _run(work, "config", "user.name", "fixture")
    _run(work, "remote", "add", "origin", str(origin))
    base = _commit(work, "base.txt", "chore: base", "2026-12-08T00:00:00Z")
    _run(work, "push", "-q", "origin", "main")
    _run(work, "checkout", "-q", "-b", "wk", base)
    shas = {"worker_goal": _commit(
        work, "held.txt", "fix(g-391-49): deliberately held tip",
        "2026-12-08T00:00:00Z")}
    _run(work, "push", "-q", "origin",
         "wk:refs/workers/fixture-agent/sid-0001")
    _run(work, "checkout", "-q", "main")
    cnc._fetch_origin([work])
    ledger = _carry_ledger(tmp_path)
    monkeypatch.setenv("WORKER_REF_CARRY_LEDGER", ledger)
    with open(ledger, "w") as f:
        for rec in _hold_records(shas["worker_goal"]):
            f.write(json.dumps(rec) + "\n")
    now = cnc.dt.datetime(2026, 12, 9, 15, 0, 0)
    entries, _cf, unreadable, _quiet, _drain, carry_quiet = (
        cnc.build_worker_ref_stranded(
            [work], {str(work): "origin/main"}, GOALS, now, 24.0))
    assert unreadable == []
    assert entries == [], f"held tip was named anyway: {entries}"
    assert len(carry_quiet) == 1
    cq = carry_quiet[0]
    assert cq["ref"] == REF
    assert cq["tip"] == shas["worker_goal"]
    assert cq["owner_goal"] == "g-306-722"
    assert cq["expires_at"] == "2026-12-09T23:00:00"
    assert "placement hold" in cq["reason"]


def test_carried_state_matrix_voided_lapsed_released_none(tmp_path,
                                                           monkeypatch):
    """OUTCOME 2 (the state matrix). Only `held` suppresses. voided (the ref
    moved — the hold is on a different tip), lapsed (TTL passed), released
    (an explicit release is the latest record) and none (no record) all fall
    through: the detector names the commit as before."""
    origin = tmp_path / "origin.git"
    work = tmp_path / "work"
    subprocess.run(["git", "init", "-q", "--bare", str(origin)], check=True)
    subprocess.run(["git", "init", "-q", "-b", "main", str(work)], check=True)
    _run(work, "config", "user.email", "fixture@example.invalid")
    _run(work, "config", "user.name", "fixture")
    _run(work, "remote", "add", "origin", str(origin))
    base = _commit(work, "base.txt", "chore: base", "2026-12-08T00:00:00Z")
    _run(work, "push", "-q", "origin", "main")
    _run(work, "checkout", "-q", "-b", "wk", base)
    tip = _commit(work, "held.txt", "fix(g-391-49): matrix tip",
                  "2026-12-08T00:00:00Z")
    _run(work, "push", "-q", "origin",
         "wk:refs/workers/fixture-agent/sid-0001")
    _run(work, "checkout", "-q", "main")
    cnc._fetch_origin([work])
    ledger = _carry_ledger(tmp_path)
    monkeypatch.setenv("WORKER_REF_CARRY_LEDGER", ledger)
    now = cnc.dt.datetime(2026, 12, 9, 15, 0, 0)

    def run_with(records):
        with open(ledger, "w") as f:
            for rec in records:
                f.write(json.dumps(rec) + "\n")
        entries, _cf, unreadable, _quiet, _drain, carry_quiet = (
            cnc.build_worker_ref_stranded(
                [work], {str(work): "origin/main"}, GOALS, now, 24.0))
        return entries, carry_quiet

    # held: suppressed (the control — proves the matrix discriminates)
    entries, carry_quiet = run_with(_hold_records(tip))
    assert entries == [] and len(carry_quiet) == 1
    # voided: the hold is on a DIFFERENT tip (the ref moved) — not held
    entries, carry_quiet = run_with(_hold_records("b" * 40))
    assert any(e["goal_id"] == "g-391-49" for e in entries), \
        f"voided hold suppressed the ref: {entries}"
    assert carry_quiet == []
    # lapsed: TTL passed before `now` — not held
    entries, carry_quiet = run_with(
        _hold_records(tip, expires_at="2026-12-09T14:30:00"))
    assert any(e["goal_id"] == "g-391-49" for e in entries), \
        f"lapsed hold suppressed the ref: {entries}"
    assert carry_quiet == []
    # released: an explicit release is the latest record — not held
    entries, carry_quiet = run_with(
        _hold_records(tip) + [{
            "ts": "2026-12-09T14:40:00", "disposition": "release",
            "ref": REF, "reason": "placement finished",
            "recorded_by": "fixture", "sid": "sid-0001"}])
    assert any(e["goal_id"] == "g-391-49" for e in entries), \
        f"release did not clear the hold: {entries}"
    assert carry_quiet == []
    # none: no record at all — not held
    entries, carry_quiet = run_with([])
    assert any(e["goal_id"] == "g-391-49" for e in entries)
    assert carry_quiet == []


def test_unreadable_carries_ledger_fails_open_toward_detector(tmp_path,
                                                               monkeypatch):
    """OUTCOME 3 (fail-open). A ledger that exists but cannot be read is NOT
    an empty ledger: nothing is treated as held (every ref falls through to
    the detector) and the blindness is stated on stderr, never silent."""
    origin = tmp_path / "origin.git"
    work = tmp_path / "work"
    subprocess.run(["git", "init", "-q", "--bare", str(origin)], check=True)
    subprocess.run(["git", "init", "-q", "-b", "main", str(work)], check=True)
    _run(work, "config", "user.email", "fixture@example.invalid")
    _run(work, "config", "user.name", "fixture")
    _run(work, "remote", "add", "origin", str(origin))
    base = _commit(work, "base.txt", "chore: base", "2026-12-08T00:00:00Z")
    _run(work, "push", "-q", "origin", "main")
    _run(work, "checkout", "-q", "-b", "wk", base)
    tip = _commit(work, "held.txt", "fix(g-391-49): fail-open tip",
                  "2026-12-08T00:00:00Z")
    _run(work, "push", "-q", "origin",
         "wk:refs/workers/fixture-agent/sid-0001")
    _run(work, "checkout", "-q", "main")
    cnc._fetch_origin([work])
    # A DIRECTORY where the ledger file should be: read_text raises OSError.
    ledger_dir = tmp_path / "worker-ref-carries.jsonl"
    ledger_dir.mkdir()
    monkeypatch.setenv("WORKER_REF_CARRY_LEDGER", str(ledger_dir))
    now = cnc.dt.datetime(2026, 12, 9, 15, 0, 0)
    entries, _cf, unreadable, _quiet, _drain, carry_quiet = (
        cnc.build_worker_ref_stranded(
            [work], {str(work): "origin/main"}, GOALS, now, 24.0))
    assert unreadable == []
    assert carry_quiet == [], "unreadable ledger must hold NOTHING"
    assert any(e["goal_id"] == "g-391-49" and e["sha"] == tip
               for e in entries), f"fail-open lost the finding: {entries}"


def test_carries_ledger_reader_missing_is_empty_readably(tmp_path,
                                                          monkeypatch):
    """The missing-ledger state: a box that never recorded a hold has no
    ledger file. That reads as ([], True) — empty, not unreadable — so the
    detector behaves exactly as before the ledger existed."""
    monkeypatch.setenv("WORKER_REF_CARRY_LEDGER",
                       str(tmp_path / "no-such-ledger.jsonl"))
    records, readable = cnc._read_carries_ledger()
    assert readable is True
    assert records == []


def test_mixed_fixture_held_ref_beside_uncarried_one(
        tmp_path, monkeypatch):
    """: ONE run with a held ref beside an uncarried one. The lane
    must hold the held ref quiet AND still name the uncarried ref's commits —
    the two dispositions in the same report, so a reader joining a row to the
    ledger sees evaluate()'s own word.

    ANTI-MUTANT (the criteria gap the close review named): muting the WHOLE
    lane — every carrier ref treated as held, every carry_quiet row stamped
    held — passes every g-306-722 fixture above (each holds ONE ref), but it
    fails HERE: the uncarried ref must still be named and its row must NOT
    carry a carry_state. The held row's carry_state is the discriminating
    field: evaluate() returned held for it and nothing else."""
    origin = tmp_path / "origin.git"
    work = tmp_path / "work"
    subprocess.run(["git", "init", "-q", "--bare", str(origin)], check=True)
    subprocess.run(["git", "init", "-q", "-b", "main", str(work)], check=True)
    _run(work, "config", "user.email", "fixture@example.invalid")
    _run(work, "config", "user.name", "fixture")
    _run(work, "remote", "add", "origin", str(origin))
    base = _commit(work, "base.txt", "chore: base", "2026-12-08T00:00:00Z")
    _run(work, "push", "-q", "origin", "main")
    # Ref A: a goal commit the ledger holds on its exact tip (quiet).
    _run(work, "checkout", "-q", "-b", "wkA", base)
    tip_a = _commit(work, "held.txt", "fix(g-391-49): held deliverable",
                    "2026-12-08T00:00:00Z")
    _run(work, "push", "-q", "origin",
         "wkA:refs/workers/fixture-agent/sid-hold")
    # Ref B: a goal commit with NO carry record (named).
    _run(work, "checkout", "-q", "-b", "wkB", base)
    tip_b = _commit(work, "uncarried.txt", "fix(g-391-46): uncarried deliverable",
                    "2026-12-08T00:00:00Z")
    _run(work, "push", "-q", "origin",
         "wkB:refs/workers/fixture-agent/sid-open")
    _run(work, "checkout", "-q", "main")
    cnc._fetch_origin([work])
    ledger = _carry_ledger(tmp_path)
    monkeypatch.setenv("WORKER_REF_CARRY_LEDGER", ledger)
    with open(ledger, "w") as f:
        for rec in _hold_records(tip_a,
                                 ref="refs/workers/fixture-agent/sid-hold"):
            f.write(json.dumps(rec) + "\n")
    now = cnc.dt.datetime(2026, 12, 9, 15, 0, 0)
    entries, _cf, unreadable, _quiet, _drain, carry_quiet = (
        cnc.build_worker_ref_stranded(
            [work], {str(work): "origin/main"}, GOALS, now, 24.0))
    assert unreadable == []
    # The held ref stays quiet and its row says WHY, with the ledger's own word.
    assert len(carry_quiet) == 1, f"held ref not quiet: {carry_quiet}"
    cq = carry_quiet[0]
    assert cq["ref"] == "refs/workers/fixture-agent/sid-hold"
    assert cq["carry_state"] == "held"
    assert cq["tip"] == tip_a
    assert cq["owner_goal"] == "g-306-722"
    assert "placement hold" in cq["reason"]
    # The uncarried ref is STILL named: the lane did not mute itself.
    assert any(e["goal_id"] == "g-391-46" and e["sha"] == tip_b
               for e in entries), f"uncarried ref was swallowed: {entries}"
    assert not any(e["ref"] == "refs/workers/fixture-agent/sid-hold"
                   for e in entries), \
        f"held ref's commit was named anyway: {entries}"
    # No named row carries a carry_state (the field belongs to carry_quiet
    # only) — a mutant that stamps held on everything fails on the row above.
    assert all("carry_state" not in e for e in entries), \
        f"named rows carry carry_state: {entries}"