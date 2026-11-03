"""notification_outreach.py -- the fleet-wide "already told the user?" ledger + gate.

User directive 2026-08-16: agents must scan whether anyone (any agent, any
world) already reached out about a topic before sending, and ask whether the
send is needed at all. rb-7986 measured the send site wrote no record; this
module is that record plus the gate. Fixtures use example.com addresses only.
"""
from __future__ import annotations

import json
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))

import notification_outreach as no  # noqa: E402

NOW = datetime(2026, 8, 16, 12, 0, 0)


@pytest.fixture
def world(tmp_path):
    (tmp_path / "board").mkdir()
    return tmp_path


def _rec(world, **kw):
    kw.setdefault("agent", "alpha")
    kw.setdefault("category", "decision-needed")
    kw.setdefault("body", "")
    kw.setdefault("now", NOW)
    r = no.build_record(**kw)
    no._append(no.ledger_path(world), r)
    return r


# ---------------------------------------------------------------- normalisation

def test_strip_agent_prefix_and_normalize():
    assert no.strip_agent_prefix("[Alpha] [Bravo] Hello") == "Hello"
    a = no.normalize_subject("[Alpha] Decision needed: retire PK? 2026-08-16T11:00")
    b = no.normalize_subject("[Bravo] Decision needed: retire PK? 2026-08-15T09:30")
    assert a == b  # timestamps and sender tag do not make a new topic


def test_entity_ids_extracted_case_insensitively():
    assert no.entity_ids("Re G-115-6222 and guard-4061", "see pq-alpha-x rb-7986") == {
        "g-115-6222", "guard-4061", "pq-alpha-x", "rb-7986"}


def test_shape_email_is_shape_only():
    assert no.shape_email("operator@example.com") == "o***@e***.com"
    assert no.shape_email("x@mail.example.co.uk") == "x***@m***.uk"
    assert no.shape_email("") == ""
    assert no.shape_email("garbage") == "***"


# ---------------------------------------------------------------- matching

def test_no_prior_means_send(world):
    assert no.find_prior("Anything at all", "", "info", world=world, now=NOW) == []


def test_same_topic_from_another_agent_is_duplicate(world):
    _rec(world, subject="[Alpha] Should we retire the legacy PK? (g-115-6222)")
    hits = no.find_prior("[Bravo] Your call: retiring the legacy identity PK", "reads on g-115-6222", "decision-needed", world=world, now=NOW + timedelta(hours=1))
    assert hits and hits[0]["agent"] == "alpha"
    assert "g-115-6222" in hits[0]["why"] or "overlap" in hits[0]["why"]


def test_unrelated_subject_is_not_duplicate(world):
    _rec(world, subject="[Alpha] Should we retire the legacy PK? (g-115-6222)")
    assert no.find_prior("[Echo] ARC-AGI leaderboard submission ready", "totally different", "info", world=world, now=NOW + timedelta(hours=1)) == []


def test_body_fingerprint_catches_reworded_subject(world):
    body = "The Roblox bridge has been unreachable since 03:00 UTC and three restarts failed; the game session cannot start."
    _rec(world, subject="[Alpha] Bridge outage", body=body, category="blocker")
    hits = no.find_prior("[Zeta] Heads-up: game sessions cannot start", body, "blocker", world=world, now=NOW + timedelta(hours=2))
    assert hits and hits[0]["why"].startswith("body overlap")


def test_windows_blocker_24h_default_7d(world):
    """Per-category windows: a listed one uses its own, an UNLISTED one takes `_default`.

    This used `decision-needed` as the unlisted stand-in until 2026-09-17, when that
    category got an explicit 6h entry (g-115-10056 — it is a liveness ALARM, and
    inheriting the 7-day question window made nine real stall pages unreachable). The
    default arm now uses a category that is genuinely absent from the table, so this test
    keeps pinning what it was always about — the FALLBACK — instead of silently becoming a
    test of one category's configured value.
    """
    _rec(world, subject="[Alpha] Bridge outage g-999-01", category="blocker")
    _rec(world, subject="[Alpha] Question about asp-777 scope", category="planning")
    late = NOW + timedelta(hours=30)
    assert no.find_prior("[Bravo] Bridge outage g-999-01", "", "blocker", world=world, now=late) == []
    assert no.find_prior("[Bravo] Question about asp-777 scope", "", "planning", world=world, now=late)
    assert no.find_prior("[Bravo] Question about asp-777 scope", "", "planning", world=world, now=NOW + timedelta(days=8)) == []
    # POSITIVE CONTROL on the premise: `planning` really is unlisted, so the arms above
    # exercise `_default` and not a second configured value.
    assert "planning" not in no.WINDOW_HOURS


def test_suppressed_rows_do_not_count_as_prior(world):
    _rec(world, subject="[Bravo] Retire the PK? g-115-6222", suppressed_duplicate_of="ntf-x")
    assert no.find_prior("[Echo] Retire the PK? g-115-6222", "", "decision-needed", world=world, now=NOW + timedelta(hours=1)) == []


def test_peer_world_board_mirror_is_seen(world):
    msg = {"id": "msg-peer-1", "author": "omni@zds-mind", "timestamp": (NOW - timedelta(hours=3)).isoformat(),
           "channel": "coordination", "type": "status", "tags": ["user-outreach", "blocker"],
           "text": "USER-OUTREACH env: zds-mind agent: omni category: blocker subject: Roblox bridge down since 03:00\nids: -"}
    (world / "board" / "coordination.jsonl").write_text(json.dumps(msg) + "\n")
    hits = no.find_prior("[Alpha] Blocker: Roblox bridge is down", "since 03:00", "blocker", world=world, now=NOW)
    assert hits and hits[0]["env"] == "zds-mind" and hits[0]["agent"] == "omni"
    assert hits[0]["source"] == "board:coordination.jsonl"


# ---------------------------------------------------------------- record

def test_record_stores_recipient_in_shape_only_and_ids(world):
    r = _rec(world, subject="[Alpha] About g-115-6222", body="x", to="operator@example.com", transport="aws-cli", rc=0)
    raw = no.ledger_path(world).read_text()
    assert "operator@example.com" not in raw
    assert r["to"] == "o***@e***.com"
    assert r["entity_ids"] == ["g-115-6222"]
    assert r["subject"] == "About g-115-6222"  # sender tag stripped


# ---------------------------------------------------------------- CLI

def _cli(*args, world):
    return subprocess.run([sys.executable, str(SCRIPTS / "notification_outreach.py"), *args, "--world", str(world)],
                          capture_output=True, text=True, timeout=60)


def test_cli_check_record_roundtrip(world):
    p = _cli("check", "--category", "info", "--subject", "[Alpha] Hello g-1-1", world=world)
    assert p.returncode == 0, p.stdout + p.stderr
    p = _cli("record", "--agent", "alpha", "--category", "info", "--subject", "[Alpha] Hello g-1-1", "--to", "operator@example.com", world=world)
    assert p.returncode == 0, p.stdout + p.stderr
    p = _cli("check", "--category", "info", "--subject", "[Bravo] Hello again g-1-1", world=world)
    assert p.returncode == 1
    assert "DUPLICATE" in p.stdout and "alpha" in p.stdout
    p = _cli("check", "--category", "info", "--subject", "[Bravo] Hello again g-1-1", "--json", world=world)
    assert json.loads(p.stdout)["duplicate"] is True
    p = _cli("list", world=world)
    assert p.returncode == 0 and "Hello g-1-1" in p.stdout


def test_wrapper_script_exists_and_is_wired_into_notify_user_skill():
    root = SCRIPTS.parent.parent
    assert (SCRIPTS / "notification-outreach-gate.sh").exists()
    skill_path = root / ".claude" / "skills" / "notify-user" / "SKILL.md"
    if not skill_path.exists():
        pytest.skip("notify-user is a forged domain skill; a seed plant does not ship it")
    skill = skill_path.read_text(encoding="utf-8")
    # the skill delegates to the framework dispatcher, which runs this gate
    assert "core/scripts/notify-user.sh" in skill
    assert "notification-outreach-gate.sh list" in skill
    assert "--allow-duplicate" in skill


# ---------------------------------------------------------------- digests

def test_digest_dedups_fleet_wide_by_category_inside_20h(world):
    _rec(world, subject="[Alpha] Fleet digest — 2026-08-16 (from alpha)", category="user-digest",
         body="Needs you: g-1-1 g-2-2 guard-9; Blocked: g-3-3")
    late = NOW + timedelta(hours=6)
    hits = no.find_prior("[Bravo] Fleet digest — 2026-08-16 (from bravo)", "Needs you: g-1-1", "user-digest", world=world, now=late)
    assert hits and hits[0]["agent"] == "alpha" and "digest" in hits[0]["why"]
    # a wholly different subject is still the same digest lane
    assert no.find_prior("[Zeta] Daily status", "", "user-digest", world=world, now=late)
    # after the window, the next digest goes
    assert no.find_prior("[Bravo] Fleet digest — 2026-08-17 (from bravo)", "", "user-digest", world=world, now=NOW + timedelta(hours=21)) == []


def test_digest_and_specific_asks_never_suppress_each_other(world):
    _rec(world, subject="[Alpha] Fleet digest — 2026-08-16 (from alpha)", category="user-digest",
         body="Needs you: g-1-1 g-2-2 guard-9; Blocked: g-3-3 -- see the goals below")
    # a specific decision about an id the digest listed is NOT a duplicate of the digest
    assert no.find_prior("[Bravo] Your call on g-2-2", "Decision needed on g-2-2: keep or retire?", "decision-needed", world=world, now=NOW + timedelta(hours=1)) == []
    _rec(world, subject="[Bravo] Your call on g-2-2", category="decision-needed", body="Decision needed on g-2-2")
    # and that ask does not block tomorrow's digest
    assert no.find_prior("[Echo] Fleet digest — 2026-08-17 (from echo)", "Needs you: g-2-2", "user-digest", world=world, now=NOW + timedelta(hours=22)) == []


# ------------------------------------------------- peer-stall alarm window ()


def _stall(agent: str, since_iso: str) -> str:
    """The watchdog's literal subject shape (agent-watchdog.py PeerLivenessProbe)."""
    return (f"Fleet: {agent} looks STALLED since {since_iso} UTC "
            f"(no heartbeat, diary, board or goal activity)")


def test_peer_stall_subject_normalises_across_episodes(world):
    """The premise the window has to survive: two DIFFERENT stall episodes are ONE topic.

    normalize_subject strips the timestamp, so the only thing separating episode 2 from
    episode 1 is elapsed time against the window. If this ever stops holding, the two
    tests below are testing nothing, so it is asserted rather than assumed.
    """
    assert (no.normalize_subject(_stall("zeta", "2026-09-09T14:03"))
            == no.normalize_subject(_stall("zeta", "2026-09-16T01:26")))


def test_second_stall_episode_past_the_window_reaches_the_owner(world):
    """ outcome 2: a later episode must not be refused as a duplicate.

    MEASURED 2026-09-16 (zeta, cc-02) before the fix: nine stall notifications for one
    agent, all nine rc=4 / transport=none, every one suppressed against a single send
    6.94 DAYS earlier, raised independently by three agents. The producer
    (PeerLivenessProbe.REALERT_DEFAULT_SECONDS) re-pages every 6h, so 27 of every 28
    pages were unreachable.
    """
    _rec(world, subject=_stall("zeta", "2026-09-09T14:03"))
    later = NOW + timedelta(hours=7)          # one producer re-alert cycle, plus slack
    assert no.find_prior(_stall("zeta", "2026-09-09T21:10"), "", "decision-needed",
                         world=world, now=later) == [], (
        "a stall episode past the alarm window must reach the owner — this is the exact "
        "shape that was refused nine times, and a liveness alarm nobody can receive is "
        "indistinguishable from no alarm at all")


def test_stall_repage_inside_the_window_is_still_suppressed(world):
    """CONTROL. Without it the test above would pass on a window of ZERO, which would
    re-page the owner on every watchdog tick — the opposite defect, and the reason the
    dedup exists at all."""
    _rec(world, subject=_stall("zeta", "2026-09-09T14:03"))
    soon = NOW + timedelta(hours=5)           # inside one producer re-alert cycle
    assert no.find_prior(_stall("zeta", "2026-09-09T19:00"), "", "decision-needed",
                         world=world, now=soon) != [], (
        "a re-page inside the window must still be deduped")


def test_the_alarm_window_is_not_the_default(world):
    """The defect was INHERITANCE, not a wrong number: `decision-needed` carried no entry
    and silently took `_default`. Pin that it is explicitly configured and strictly
    shorter, so deleting the entry fails here instead of going quiet again.

    Deliberately NOT asserted: that every ALWAYS_SEND category is short. `user-digest` is
    in notification_routing_gate.ALWAYS_SEND_CATEGORIES and carries a deliberate 20h
    window HERE — the two gates answer different questions, and collapsing them would
    delete a rule that exists on purpose.
    """
    assert "decision-needed" in no.WINDOW_HOURS
    assert no.window_for("decision-needed") < no.window_for("_no_such_category_")
    # reply is ALSO ALWAYS_SEND and carries no entry — measured, not fixed here: it is a
    # different category with a different argument, and widening this change to cover it
    # would be scope the goal did not ask for.
    assert no.window_for("reply") == no.window_for("_no_such_category_")


# ------------------------------------------- authoritative read ()
#
# The predicate was never the defect. Measured on the live ledger 2026-09-21:
# two stall episodes reached the owner 8 and 9 times with byte-identical
# `subject_norm`, every row rc=0, tightest cross-agent gap 16 SECONDS -- while
# `find_prior` re-run that day matched all four priors correctly and every test
# in this file was green. The gap is that the ledger leg read the LOCAL file,
# and under own-cloud that is a read-through cache (guard-980) whose daemon
# path is TTL-warm by default (guard-6364). A peer box's row seconds old is
# invisible, so the gate cleared a population it could not see.
#
# A one-world fixture CANNOT reproduce that race -- both writes land in the
# same file -- which is exactly why the suite stayed green through 17 duplicate
# owner emails. So these tests pin the two properties that DO survive into a
# fixture: the refresh is attempted before the decision, and an unreadable
# store fails CLOSED instead of clearing the send.


def test_find_prior_refreshes_the_ledger_before_deciding(world, monkeypatch):
    """The decision read must be preceded by a store pull, every time."""
    calls = []
    monkeypatch.setattr(no, "refresh_ledger", lambda w=None: calls.append(w) or "fetched")
    no.find_prior("Anything at all", "", "decision-needed", world=world, now=NOW)
    assert len(calls) == 1, "find_prior decided without pulling the store copy"


def test_find_prior_does_not_refresh_twice_when_the_caller_already_did(world, monkeypatch):
    """The CLI refreshes once and passes the basis down; one decision, one fetch.

    Pinned because the obvious way to write the fix -- refresh unconditionally
    inside find_prior AND in the caller -- doubles a remote round trip on every
    outreach without changing any verdict.
    """
    calls = []
    monkeypatch.setattr(no, "refresh_ledger", lambda w=None: calls.append(w) or "fetched")
    no.find_prior("Anything at all", "", "decision-needed", world=world, now=NOW,
                  freshness="fetched")
    assert calls == []


def test_refresh_ledger_reports_fetched_without_sniffing_the_backend(world):
    """Basis vocabulary is contract, not prose -- FRESH_BASES is read by the gate.

    "fetched" on the local backend is CORRECT, not a white lie: refresh() there is
    a documented no-op reading nothing, because the local file IS the store. The
    point of asserting it is that this function must never branch on the backend's
    CLASS NAME -- an unrecognised REMOTE backend would then report a fresh basis
    having pulled nothing, which is guard-6364's fail-dangerous direction exactly.
    """
    basis = no.refresh_ledger(world)
    assert basis == "fetched"
    assert basis in no.FRESH_BASES


def test_check_fails_closed_when_the_ledger_cannot_be_read_authoritatively(world, monkeypatch, capsys):
    """An UNKNOWN population must not authorise mail (guard-6364).

    The ledger here is EMPTY, so there is no prior to find: the refusal comes
    from the freshness basis alone. That is the whole point -- before this, an
    unreadable store and a genuinely-quiet topic were the same verdict.
    """
    monkeypatch.setattr(no, "refresh_ledger", lambda w=None: "failed: boom")
    rc = no.main(["check", "--category", "decision-needed", "--subject",
                  "Fleet: echo looks STALLED since 2026-09-19T05:17 UTC",
                  "--world", str(world)])
    out = capsys.readouterr().out
    assert rc == 1, "a gate that cannot see the fleet ledger must not clear a send"
    assert "REFUSING" in out
    assert "EMAIL_SEND_ALLOW_DUPLICATE" in out, "a refusal must name its escape hatch"


def test_check_still_permits_a_genuinely_new_topic_on_a_fresh_basis(world, monkeypatch, capsys):
    """POSITIVE CONTROL for the test above -- same empty ledger, same subject.

    Without this, fail-closed could be implemented as refuse-everything and the
    previous test would still pass. The ONLY difference here is the basis.
    """
    monkeypatch.setattr(no, "refresh_ledger", lambda w=None: "fetched")
    rc = no.main(["check", "--category", "decision-needed", "--subject",
                  "Fleet: echo looks STALLED since 2026-09-19T05:17 UTC",
                  "--world", str(world)])
    out = capsys.readouterr().out
    assert rc == 0, "a fresh read of a quiet topic must still send"
    assert "ok to send" in out


def test_json_verdict_carries_its_freshness_basis(world, monkeypatch, capsys):
    """guard-6364: a CLEAR with no basis is an ABSENCE, not a clean bill of health."""
    monkeypatch.setattr(no, "refresh_ledger", lambda w=None: "skipped-would-clobber")
    rc = no.main(["check", "--category", "decision-needed", "--subject",
                  "Some entirely new question", "--world", str(world), "--json"])
    payload = json.loads(capsys.readouterr().out)
    assert payload["freshness"] == "skipped-would-clobber"
    assert payload["duplicate"] is True and rc == 1, "a non-fresh basis is not a clear"
    assert payload["prior"] == [], "the refusal is from the basis, not from a prior"


# --------------------------------------------------------------------------- #
# The peer-board mirror is WITHHELD under pytest ()
# --------------------------------------------------------------------------- #
# peer-board-post.sh posts through the SHARED daemon, which resolves its OWN
# world, so no env a test sets can move a fixture USER-OUTREACH line off a
# live PEER board -- and a line there feeds that world's prior-outreach dedup
# (find_prior), which can suppress a REAL operator notification there as a
# 'duplicate' of a test subject. The refusal has to live in the emitter
# (guard-1041). Both tests call the real function, set PYTEST_CURRENT_TEST
# explicitly instead of trusting the ambient value (guard-4425), and stub
# subprocess.run so neither can post even if the refusal regresses (guard-1006).

def _peer_runs(monkeypatch, peers):
    """Stub the post AND the peer registry, recording every call.

    The registry stub is what makes the withheld test discriminating: with the
    refusal gone, the real loop would otherwise return [] on a box with no
    reachable peer and the 'no calls' assert would pass for the wrong reason.
    """
    calls = []

    class _Done:
        returncode, stdout, stderr = 3, "", ""

    def fake_run(argv, *a, **k):
        calls.append((list(argv), k.get("input") or ""))
        return _Done()
    monkeypatch.setattr(no.subprocess, "run", fake_run)
    monkeypatch.setattr(no, "_peer_ids", lambda: list(peers))
    return calls


def test_peer_mirror_is_withheld_under_pytest_and_says_so(monkeypatch, capsys):
    """Outcome 1: no peer-board-post call when PYTEST_CURRENT_TEST is set, and
    it says so on stderr (a withheld side effect that stays silent reads as a
    silent drop)."""
    monkeypatch.setenv("PYTEST_CURRENT_TEST", "core/scripts/tests/test_x.py::test_y (call)")
    calls = _peer_runs(monkeypatch, peers=["claude-mind", "zds-mind"])
    rec = no.build_record(agent="alpha", category="info", subject="[Alpha] About g-115-10655", body="")
    assert no.mirror_to_peers(rec) == []
    assert calls == [], "peer-board-post.sh ran under pytest -- those lines land on LIVE peer boards"
    assert "WITHHELD" in capsys.readouterr().err, "a withheld side effect must say so, or it reads as a silent drop"


def test_peer_mirror_still_posts_outside_pytest(monkeypatch):
    """POSITIVE CONTROL (the guard-6701 half): without the refusal the test
    above would pass even if the mirror were deleted outright."""
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    calls = _peer_runs(monkeypatch, peers=["claude-mind"])
    rec = no.build_record(agent="alpha", category="info", subject="[Alpha] About g-115-10655", body="")
    res = no.mirror_to_peers(rec)
    assert len(calls) == 1 and len(res) == 1
    argv, text = calls[0]
    assert any(a.endswith("peer-board-post.sh") for a in argv), argv
    assert argv[argv.index("--peer") + 1] == "claude-mind"
    assert text.startswith("USER-OUTREACH env:")
    assert res[0]["rc"] == 3, "unreachable peer: the post is skipped, the send is unaffected"


# --------------------------------------------------------------------------- #
# A producer states the identity of its own notice ()
# --------------------------------------------------------------------------- #
# Measured 2026-10-30 on a daily instrument's alerts: the second alert of the day named a
# DIFFERENT set of tripped checks and was refused as a copy of the first, 160 s inside the
# 24 h blocker window. The text matcher could not tell them apart: the subjects differ only
# by a one-digit count its tokeniser drops, and the body opens with the same fixed paragraph.
# These tests use the same shape with placeholder names.

OPENING = ("The widget-service reported a change nothing explains. This is not a rate error. "
           "Read the items named below before touching any setting.")
SUBJECT_ONE = "Widget-service: 1 CHECK(S) tripped -- unexplained change"
SUBJECT_TWO = "Widget-service: 2 CHECK(S) tripped -- unexplained change"


def test_without_a_stated_identity_the_pair_is_refused_as_a_copy(world):
    """POSITIVE CONTROL for every test below: the text alone cannot tell this pair apart."""
    _rec(world, category="blocker", subject=SUBJECT_ONE, body=OPENING)
    hits = no.find_prior(SUBJECT_TWO, OPENING, "blocker", world=world, now=NOW + timedelta(hours=1))
    assert hits and hits[0]["why"].startswith("subject overlap")


def test_a_different_key_is_a_different_notice_whatever_the_text_says(world):
    _rec(world, category="blocker", subject=SUBJECT_ONE, body=OPENING, match_key=no.key_digest("widget|item-a"))
    later = NOW + timedelta(hours=1)
    assert no.find_prior(SUBJECT_TWO, OPENING, "blocker", world=world, now=later,
                         match_key=no.key_digest("widget|item-a,item-b")) == []
    # even byte-identical text: the producer says these are two notices
    assert no.find_prior(SUBJECT_ONE, OPENING, "blocker", world=world, now=later,
                         match_key=no.key_digest("widget|item-b")) == []


def test_the_same_key_is_the_same_notice_whatever_the_text_says(world):
    prior = _rec(world, category="blocker", subject=SUBJECT_ONE, body=OPENING, match_key=no.key_digest("widget|item-a"))
    hits = no.find_prior("[Bravo] Something worded nothing like it", "and a body that shares no words", "blocker",
                         world=world, now=NOW + timedelta(hours=1), match_key=no.key_digest("widget|item-a"))
    assert [h["why"] for h in hits] == ["same match key"] and hits[0]["id"] == prior["id"]


def test_a_row_without_a_key_keeps_its_old_meaning_in_both_directions(world):
    """A key binds only when BOTH sides carry one, so every row already on the ledger keeps its meaning."""
    _rec(world, category="blocker", subject=SUBJECT_ONE, body=OPENING)                      # written before the field existed
    later = NOW + timedelta(hours=1)
    assert no.find_prior(SUBJECT_TWO, OPENING, "blocker", world=world, now=later, match_key=no.key_digest("k"))
    other = world / "other"
    (other / "board").mkdir(parents=True)
    _rec(other, category="blocker", subject=SUBJECT_ONE, body=OPENING, match_key=no.key_digest("k"))
    assert no.find_prior(SUBJECT_TWO, OPENING, "blocker", world=other, now=later)           # a keyless send


def test_an_unrelated_notice_is_not_matched_by_a_key_either_way(world):
    """NEGATIVE CONTROL: neither a key nor its absence manufactures a match."""
    _rec(world, category="blocker", subject=SUBJECT_ONE, body=OPENING, match_key=no.key_digest("widget|item-a"))
    later = NOW + timedelta(hours=1)
    unrelated = ("[Echo] Leaderboard submission is ready", "Nothing to do with the widget-service.")
    assert no.find_prior(*unrelated, "blocker", world=world, now=later) == []
    assert no.find_prior(*unrelated, "blocker", world=world, now=later, match_key=no.key_digest("other")) == []


def test_key_digest_is_stable_fixed_length_and_blank_for_nothing():
    assert no.key_digest(None) == "" and no.key_digest("") == "" and no.key_digest("   ") == ""
    k = no.key_digest("widget|item-a,item-b")
    assert k == no.key_digest("  widget|item-a,item-b  ") and len(k) == no.KEY_DIGEST_CHARS
    assert k != no.key_digest("widget|item-a,item-c")


def test_the_ledger_row_carries_the_digest_never_the_producers_key(world):
    raw_key = "widget|account-4f2a9c"
    r = _rec(world, category="blocker", subject=SUBJECT_ONE, body=OPENING, match_key=no.key_digest(raw_key))
    assert r["match_key"] == no.key_digest(raw_key)
    assert raw_key not in no.ledger_path(world).read_text()
    assert "match_key" not in _rec(world, category="blocker", subject="[Alpha] Plain note g-1-1", body="x"), \
        "a send that states no identity must leave a row shaped exactly as before"


def test_a_declared_window_can_only_shorten_the_category_window():
    day = timedelta(hours=24)
    assert no.window_for("blocker") == day
    assert no.window_for("blocker", 20) == timedelta(hours=20)
    assert no.window_for("blocker", 48) == day, "a producer may not lengthen its own window"
    assert no.window_for("blocker", 0) == timedelta(hours=no.MIN_DECLARED_WINDOW_HOURS), "a window of 0 would switch the gate off"
    assert no.window_for("planning", 20) == timedelta(hours=20) and "planning" not in no.WINDOW_HOURS


def test_the_measured_gap_is_inside_the_category_window_and_outside_the_declared_one(world):
    """The two alerts of 2026-10-30 were 86,240 s apart: 160 s inside the 24 h window."""
    key = no.key_digest("widget|item-a")
    prior = _rec(world, category="blocker", subject=SUBJECT_ONE, body=OPENING, match_key=key,
                 now=NOW - timedelta(seconds=86240))
    assert no.find_prior(SUBJECT_ONE, OPENING, "blocker", world=world, now=NOW, match_key=key), \
        "control: with only the category window the repeat is refused"
    assert no.find_prior(SUBJECT_ONE, OPENING, "blocker", world=world, now=NOW, match_key=key, window_hours=20) == []
    # ...and a true repeat INSIDE the declared window is still refused
    assert [h["id"] for h in no.find_prior(SUBJECT_ONE, OPENING, "blocker", world=world,
                                           now=NOW - timedelta(seconds=86240) + timedelta(hours=19),
                                           match_key=key, window_hours=20)] == [prior["id"]]
