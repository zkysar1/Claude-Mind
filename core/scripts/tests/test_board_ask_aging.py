"""Tests for the board-ask clock, lane, takeover and ack tag (-d).

Four verification outcomes, each pinned where the production caller reaches it:

  1. An ask unhandled for 4 h appears in the loop's checks: the lane's payload is
     read by the REAL consumer (precheck-always-run-battery._findings_for with the
     REAL registered lane entry), not by a re-typed key list (guard-6374).
  2. At 8 h a second agent takes the ask through unit_claim and announces it on
     the thread, the addressee's triage then skips it, and an ack naming the doer
     stops the clock: test_second_agent_takes_the_aged_ask_and_the_addressee_steps_down.
     `board-post.sh` is emulated at the process boundary, so unit_claim._post and
     board_triage._real_post_reply run for real up to it and the emulator refuses an
     argv the real wrapper would refuse.
  3. Registration in the battery and the tier table: test_precheck_always_run_battery
     and test_iteration_open pin the registries; here only the lane entry is read.
  4. The post_reply roundtrip the goal owes: the REAL board-post.sh over the
     in-process daemon (tmp world, STORAGE_BACKEND=local), reading the posted
     record back from the store.

The posts carry timestamps relative to the real clock with an hour of margin on
every threshold, so no test freezes time.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
sys.path.insert(0, str(CORE_SCRIPTS))
sys.path.insert(0, str(SCRIPT_DIR))

import board_ask_aging as aging  # noqa: E402
import board_triage  # noqa: E402
import unit_claim  # noqa: E402


def _load(name, filename):
    spec = importlib.util.spec_from_file_location(name, CORE_SCRIPTS / filename)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


lane = _load("board_ask_age_check", "board-ask-age-check.py")
battery = _load("precheck_always_run_battery", "precheck-always-run-battery.py")
LANE_ENTRY = next(e for e in battery.LANES if e["name"] == "board-ask-age-check")

ROSTER = ["alpha", "bravo", "echo", "zeta"]


@pytest.fixture(autouse=True)
def _pin(monkeypatch):
    monkeypatch.setenv("STORAGE_BACKEND", "local")
    monkeypatch.setattr(board_triage, "_get_local_roster", lambda: set(ROSTER))
    monkeypatch.setattr(board_triage, "_get_environment_id", lambda: "local-env")


@pytest.fixture(autouse=True)
def no_live_agent_state(tmp_path, monkeypatch):
    """No test here writes a real agent's session dir (). _spool_path and
    _budget_path resolve under agent_state_dir(agent), the checkout's own
    agents/<agent>/session/, and every write there books a row in that agent's
    tracked changelog. MIND_AGENT_DIR would not help: agent_state_dir(name) never
    reads it (guard-2985). The fake board
    still receives the flush, since mark-read runs through subprocess.run."""
    def under_tmp(name):
        def path(agent):
            d = tmp_path / "agent-state" / agent
            d.mkdir(parents=True, exist_ok=True)
            return d / name
        return path
    monkeypatch.setattr(board_triage, "_spool_path",
                        under_tmp("board-triage-handled-spool.jsonl"))
    monkeypatch.setattr(board_triage, "_budget_path",
                        under_tmp("board-triage-budget.json"))


# ---------------------------------------------------------------------------
# builders
# ---------------------------------------------------------------------------

def _iso(hours_ago):
    return (datetime.now() - timedelta(hours=hours_ago)).strftime(
        "%Y-%m-%dT%H:%M:%S")


def _ask(msg_id, to="zeta", hours=5, author="echo", ptype="request", tags=None):
    return {"id": msg_id, "author": author, "type": ptype, "text": "please do it",
            "timestamp": _iso(hours), "channel": "coordination",
            "tags": ["requires_action_by:" + to] + list(tags or [])}


def _reply(msg_id, to_id, author, hours, tags=None, text="ok"):
    return {"id": msg_id, "author": author, "type": "status", "text": text,
            "timestamp": _iso(hours), "channel": "coordination",
            "reply_to": to_id, "tags": list(tags or [])}


def _claim(msg_id, hours, sid="alpha-sid", author="alpha", verb="CLAIM"):
    return {"id": "msg-%s-%s-%s" % (verb.lower(), msg_id[-3:], sid),
            "author": author, "session_id": sid, "timestamp": _iso(hours),
            "type": "claim" if verb == "CLAIM" else "release",
            "tags": ["unit-claim", aging.UNIT_GOAL],
            "text": "UNIT-%s goal=%s unit=%s" % (verb, aging.UNIT_GOAL, msg_id)}


def _inputs(posts, handled=None, claims=None, failed=None):
    return {"posts": posts, "roster": ROSTER,
            "handled": {a: set((handled or {}).get(a, ())) for a in ROSTER},
            "claims": claims or [], "lease_hours": 4.0,
            "failed": failed or []}


def _run(posts, handled=None, claims=None, apply=False, post=None, me="zeta",
         failed=None):
    args = argparse.Namespace(apply=apply, agent=me)
    return lane.run(args, now=datetime.now(),
                    inputs=_inputs(posts, handled, claims, failed), post=post)


def _findings(payload):
    return battery._findings_for(LANE_ENTRY, payload)


# ---------------------------------------------------------------------------
# outcome 1: the ladder, read by the real consumer
# ---------------------------------------------------------------------------

class TestLadder:
    def test_an_ask_unhandled_for_4h_is_a_finding_and_3h_is_not(self):
        old = _run([_ask("msg-a1", to="zeta", hours=5)])
        assert old["own_aging_count"] == 1
        assert _findings(old) == ["own_aging_count=1"]
        young = _run([_ask("msg-a2", to="zeta", hours=3)])
        assert young["own_aging_count"] == 0
        assert _findings(young) == []

    def test_another_agents_ask_is_takeable_at_8h_and_only_observed_at_7h(self):
        at9 = _run([_ask("msg-b1", to="alpha", hours=9)])
        assert at9["takeover_eligible_count"] == 1
        assert at9["takeover_eligible"][0]["addressees"] == ["alpha"]
        assert _findings(at9) == ["takeover_eligible_count=1"]
        at7 = _run([_ask("msg-b2", to="alpha", hours=7)])
        assert at7["takeover_eligible_count"] == 0
        assert at7["fleet_aging_count"] == 1       # seen, not offered
        assert _findings(at7) == []

    def test_an_ask_past_the_window_is_counted_and_never_a_finding(self):
        # The standing backlog: 267 of 452 measured unhandled pairs sat here. A
        # finding that never clears is a line every reader learns to skip.
        out = _run([_ask("msg-c1", to="zeta", hours=100),
                    _ask("msg-c2", to="alpha", hours=100)])
        assert out["beyond_reach_count"] == 2
        assert out["own_aging_count"] == 0 and out["takeover_eligible_count"] == 0
        assert _findings(out) == []
        assert {r["id"] for r in out["beyond_reach_oldest"]} == {"msg-c1",
                                                                "msg-c2"}

    def test_a_plain_status_post_that_tags_an_agent_owes_nothing(self):
        post = {"id": "msg-d1", "author": "echo", "type": "status", "text": "fyi",
                "timestamp": _iso(30), "tags": ["zeta"]}
        out = _run([post])
        assert out["asks_assessed"] == 0 and _findings(out) == []

    def test_an_unreadable_board_is_a_failed_finding_not_a_clean_one(self):
        out = _run([], failed=["board-read: boom"])
        assert out["failed"] == ["board-read: boom"]
        assert _findings(out) == ["failed=1"]

    def test_the_lane_entry_reads_exactly_the_keys_the_payload_carries(self):
        # guard-3531/6374: a key in `finds` that the payload never carries is a
        # lane that has a name and never reports.
        out = _run([_ask("msg-e1", to="zeta", hours=5)])
        for key in LANE_ENTRY["finds"]["counts"]:
            assert key in out and isinstance(out[key], int)
        assert LANE_ENTRY["phase"] == "0.5b.2c" and LANE_ENTRY["apply_flag"]


class TestAnswered:
    def test_a_reply_from_the_addressee_means_nothing_is_owed(self):
        posts = [_ask("msg-f1", to="zeta", hours=10),
                 _reply("msg-f1r", "msg-f1", "zeta", 9)]
        out = _run(posts)
        assert out["own_aging_count"] == 0 and out["answered_count"] == 1

    def test_the_requesters_own_follow_up_is_not_an_answer(self):
        # The live shape: echo-304's only handled receipt and only reply were
        # echo's own. The addressee never answered.
        posts = [_ask("msg-g1", to="alpha", hours=10, author="echo"),
                 _reply("msg-g1r", "msg-g1", "echo", 9)]
        out = _run(posts)
        assert out["takeover_eligible_count"] == 1

    def test_a_handled_receipt_clears_that_addressee_and_blocks_a_takeover(self):
        posts = [_ask("msg-h1", to="alpha", hours=10,
                      tags=["requires_action_by:bravo"])]
        both_open = _run(posts)
        assert both_open["takeover_eligible_count"] == 1
        one_handled = _run(posts, handled={"alpha": {"msg-h1"}})
        assert one_handled["takeover_eligible_count"] == 0


class TestTheAck:
    def test_a_doer_ack_stops_the_clock_and_the_ask_resurfaces_after_a_lease(self):
        ask = _ask("msg-i1", to="zeta", hours=9)
        fresh = _run([ask, _reply("msg-i1a", "msg-i1", "alpha", 1,
                                  tags=["doer:alpha"])])
        assert fresh["own_aging_count"] == 0           # stopped
        resumed = _run([ask, _reply("msg-i1a", "msg-i1", "alpha", 5,
                                    tags=["doer:alpha"])])
        assert resumed["own_aging_count"] == 1          # ages again from the ack
        row = resumed["own_aging"][0]
        assert 4 < row["age_hours"] < 6 and row["state"] == "aging"
        assert row["doer_ack"]["doer"] == "alpha"

    def test_prose_naming_a_doer_does_not_stop_the_clock(self):
        ask = _ask("msg-j1", to="zeta", hours=9)
        out = _run([ask, _reply("msg-j1a", "msg-j1", "alpha", 1,
                                text="alpha is on it")])
        assert out["own_aging_count"] == 1

    def test_the_ack_tag_is_machine_readable_and_normalised(self):
        assert aging.doer_of({"tags": ["x", "doer:Alpha@env-1"]}) == "alpha"
        assert aging.doer_of({"tags": ["doer:"]}) is None
        assert aging.doer_of({"tags": ["adoer:alpha"]}) is None
        assert aging.doer_tags("Zeta") == "doer:zeta"
        assert aging.doer_tags("zeta", takeover=True) == "doer:zeta,takeover"


class TestLeases:
    def test_a_live_lease_marks_the_ask_taken_and_expiry_reopens_it(self):
        ask = _ask("msg-k1", to="bravo", hours=9)
        live = _run([ask], claims=[_claim("msg-k1", 1)])
        assert live["takeover_eligible_count"] == 0 and live["taken_count"] == 1
        expired = _run([ask], claims=[_claim("msg-k1", 5)])
        assert expired["takeover_eligible_count"] == 1
        released = _run([ask], claims=[_claim("msg-k1", 2),
                                       _claim("msg-k1", 1, verb="RELEASE")])
        assert released["takeover_eligible_count"] == 1

    def test_my_own_asks_and_asks_addressed_to_me_are_never_offered_to_me(self):
        mine = _ask("msg-l1", to="alpha", hours=9, author="zeta")
        to_me = _ask("msg-l2", to="zeta", hours=9, tags=["requires_action_by:alpha"])
        out = _run([mine, to_me])
        assert out["takeover_eligible_count"] == 0
        assert out["own_aging_count"] == 1             # l2 is in my own backlog


class TestDigest:
    def _posts(self):
        return [_ask("msg-m1", to="alpha", hours=9)]

    def test_apply_posts_one_digest_and_a_recent_one_stops_a_second(self):
        sent = []

        def fake_post(text):
            sent.append(text)
            return True, "posted"
        first = _run(self._posts(), apply=True, post=fake_post)
        assert first["digest"]["posted"] is True and len(sent) == 1
        assert sent[0].splitlines()[0].startswith("1 board ask(s) unhandled")
        assert "msg-m1" in sent[0] and "board-triage.sh take" in sent[0]
        digest = {"id": "msg-dg", "author": "bravo", "type": "status",
                  "timestamp": _iso(1), "tags": [aging.DIGEST_TAG], "text": "x"}
        second = _run(self._posts() + [digest], apply=True, post=fake_post)
        assert second["digest"]["reason"] == "cooldown" and len(sent) == 1
        digest["timestamp"] = _iso(5)
        third = _run(self._posts() + [digest], apply=True, post=fake_post)
        assert third["digest"]["posted"] is True and len(sent) == 2

    def test_dry_run_and_nothing_aged_post_nothing(self):
        def boom(text):
            raise AssertionError("must not post")
        assert _run(self._posts(), post=boom)["digest"]["reason"] == "dry_run"
        quiet = _run([_ask("msg-m2", to="alpha", hours=1)], apply=True, post=boom)
        assert quiet["digest"]["reason"] == "nothing aged"

    def test_a_failed_digest_post_is_a_failed_finding(self):
        out = _run(self._posts(), apply=True,
                   post=lambda text: (False, "board-post.sh rc=1"))
        assert out["failed"] == ["digest: board-post.sh rc=1"]
        assert "failed=1" in _findings(out)

    def test_a_partial_read_posts_no_digest_and_still_reports_the_failure(self):
        # Receipts that could not be read make every ask read unhandled; the rows a
        # digest would carry are that guess, and the board it lands on is shared.
        sent = []

        def fake_post(text):
            sent.append(text)
            return True, "posted"
        failed = ["handled receipts: none for any roster agent"]
        out = _run(self._posts(), apply=True, failed=failed, post=fake_post)
        assert sent == []
        assert out["digest"] == {"posted": False, "reason": "inputs_failed"}
        assert out["failed"] == failed and "failed=1" in _findings(out)
        clean = _run(self._posts(), apply=True, post=fake_post)  # the control
        assert clean["digest"]["posted"] is True and len(sent) == 1

    def test_the_digest_never_reads_as_addressed_to_an_agent(self):
        rep = aging.build_report(
            self._posts(), ROSTER, {}, [], datetime.now(), aging.load_config(),
            "zeta", board_triage.scan, board_triage.is_ask, 4.0)
        text = aging.digest_text(rep, aging.load_config())
        digest = {"id": "msg-dg2", "author": "zeta", "type": "status",
                  "text": text, "tags": [aging.DIGEST_TAG]}
        for agent in ROSTER:
            assert board_triage.scan([digest], agent, set()) == []


class TestTimestamps:
    """A stamp with a zone must neither crash the lane nor shift an age. The parse
    path can be vacuous while the decision path is fully covered (guard-4372), so
    these fixtures carry a Z and a numeric offset, on an ask and on an ack."""

    @staticmethod
    def _stamp(hours_ago, shape):
        utc = datetime.now(timezone.utc) - timedelta(hours=hours_ago)
        if shape == "z":
            return utc.strftime("%Y-%m-%dT%H:%M:%SZ")
        if shape == "plus2":
            return utc.astimezone(timezone(timedelta(hours=2))).isoformat(
                timespec="seconds")
        return utc.isoformat(timespec="seconds")          # "+00:00"

    def test_parse_ts_is_always_naive(self):
        for raw in ("2026-10-20T10:00:00", "2026-10-20T10:00:00Z",
                    "2026-10-20T12:00:00+02:00"):
            assert aging.parse_ts(raw).tzinfo is None
        assert aging.parse_ts("") is None and aging.parse_ts("garbage") is None

    @pytest.mark.parametrize("shape", ["z", "utc", "plus2"])
    def test_an_ask_stamped_with_a_zone_ages_by_its_real_age(self, shape):
        ask = _ask("msg-t1", to="alpha", hours=9)
        ask["timestamp"] = self._stamp(9, shape)
        # +02:00 with the offset merely dropped would read 7 h and miss the 8 h step.
        assert _run([ask])["takeover_eligible_count"] == 1

    def test_an_ack_stamped_with_a_zone_still_stops_the_clock(self):
        ask = _ask("msg-t2", to="alpha", hours=9)
        ack = _reply("msg-t3", "msg-t2", "alpha", 1, tags=["doer:alpha"])
        ack["timestamp"] = self._stamp(1, "plus2")
        out = _run([ask, ack])
        assert out["takeover_eligible_count"] == 0 and out["fleet_aging_count"] == 0


class TestConfig:
    def _root(self, tmp_path, body):
        cfg = tmp_path / "core" / "config"
        cfg.mkdir(parents=True)
        (cfg / "aspirations.yaml").write_text(body, encoding="utf-8")
        return tmp_path

    def test_the_shipped_block_matches_the_coded_defaults(self):
        assert aging.load_config() == aging.DEFAULT_CONFIG

    def test_an_override_is_honoured(self, tmp_path):
        root = self._root(tmp_path, "board_ask_aging:\n  aging_hours: 2\n")
        assert aging.load_config(root)["aging_hours"] == 2.0

    def test_an_unordered_ladder_is_refused_loudly_as_a_whole(
            self, tmp_path, capsys):
        root = self._root(tmp_path, "board_ask_aging:\n  aging_hours: 9\n")
        assert aging.load_config(root) == aging.DEFAULT_CONFIG
        assert "ladder not ordered" in capsys.readouterr().err

    def test_gather_inputs_names_an_empty_receipt_set_instead_of_trusting_it(
            self, monkeypatch):
        # Zero handled receipts for every agent would read every ask as unhandled.
        import board as board_mod
        posts = [_ask("msg-n1", to="zeta", hours=30)]
        monkeypatch.setattr(board_triage, "_board_read",
                            lambda channel, since: posts)
        monkeypatch.setattr(board_mod, "_load_read_msg_ids",
                            lambda channel, agent, kind=None: set())
        monkeypatch.setattr(unit_claim, "_read_board",
                            lambda since, fresh=True: [])
        got = aging.gather_inputs("coordination", aging.load_config())
        assert any(f.startswith("handled receipts") for f in got["failed"])

    def test_gather_inputs_names_a_refused_lease_read(self, monkeypatch):
        import board as board_mod
        monkeypatch.setattr(board_triage, "_board_read", lambda c, s: [])
        monkeypatch.setattr(board_mod, "_load_read_msg_ids",
                            lambda channel, agent, kind=None: {"x"})

        def refuse(since, fresh=True):
            raise SystemExit(2)
        monkeypatch.setattr(unit_claim, "_read_board", refuse)
        got = aging.gather_inputs("coordination", aging.load_config())
        assert any("unit-claim read refused" in f for f in got["failed"])


# ---------------------------------------------------------------------------
# outcome 2: take, announce, step down. A board emulated at the process boundary.
# ---------------------------------------------------------------------------

class FakeBoard:
    """Emulates board-post.sh, board.py mark-read and the reads the code makes."""

    def __init__(self):
        self.posts = []
        self.handled = {}
        self.diary = []
        self.fail_reply = False
        self.n = 0

    def run(self, cmd, input=None, **kw):
        import os
        cmd = [str(c) for c in cmd]
        if any(c.endswith("board-post.sh") for c in cmd):
            i = next(k for k, c in enumerate(cmd) if c.endswith("board-post.sh"))
            flags, args = {}, cmd[i + 1:]
            while args:
                flag = args.pop(0)
                assert flag in ("--channel", "--type", "--reply-to", "--tags",
                                "--author"), "board-post.sh refuses " + flag
                flags[flag] = args.pop(0)
            if self.fail_reply and "--reply-to" in flags:
                raise subprocess.CalledProcessError(1, cmd, stderr="boom")
            self.n += 1
            author = os.environ["MIND_AGENT"]
            post = {"id": "msg-fake-%03d" % self.n, "author": author,
                    "session_id": os.environ.get("MIND_SID", ""),
                    "timestamp": _iso(0), "channel": flags["--channel"],
                    "type": flags.get("--type", "status"), "text": input,
                    "tags": [t for t in flags.get("--tags", "").split(",") if t]}
            if "--reply-to" in flags:
                post["reply_to"] = flags["--reply-to"]
                self.handled.setdefault(author, set()).add(flags["--reply-to"])
            self.posts.append(post)
            return subprocess.CompletedProcess(cmd, 0, post["id"], "")
        if any(c.endswith("board.py") for c in cmd) and "mark-read" in cmd:
            reader = cmd[cmd.index("--reader") + 1]
            self.handled.setdefault(reader, set()).add(cmd[cmd.index("--ids") + 1])
            return subprocess.CompletedProcess(cmd, 0, "", "")
        raise AssertionError("unexpected subprocess " + " ".join(cmd))

    def unit_records(self):
        return [p for p in self.posts if "unit-claim" in p.get("tags", [])
                and p["type"] in ("claim", "release")]

    def read(self, channel, since, unhandled_only=False):
        import os
        if not unhandled_only:
            return list(self.posts)
        seen = self.handled.get(os.environ["MIND_AGENT"], set())
        return [p for p in self.posts if p["id"] not in seen]


@pytest.fixture
def board(monkeypatch):
    fb = FakeBoard()
    monkeypatch.setattr(subprocess, "run", fb.run)
    monkeypatch.setattr(board_triage, "_board_read", fb.read)
    monkeypatch.setattr(board_triage, "_takeover_records",
                        lambda: (fb.unit_records(), 4.0))
    monkeypatch.setattr(unit_claim, "_read_board",
                        lambda since, fresh=True: fb.unit_records())
    monkeypatch.setattr(board_triage, "_append_diary",
                        lambda *a, **k: fb.diary.append(a) or True)
    monkeypatch.setattr(
        aging, "gather_inputs",
        lambda channel, cfg: {
            "posts": list(fb.posts), "roster": ROSTER,
            "handled": {a: set(fb.handled.get(a, ())) for a in ROSTER},
            "claims": fb.unit_records(), "lease_hours": 4.0, "failed": []})
    return fb


def _as(monkeypatch, agent, sid):
    monkeypatch.setenv("MIND_AGENT", agent)
    monkeypatch.setenv("MIND_SID", sid)


def _take(fb, monkeypatch, agent, sid, msg_id):
    _as(monkeypatch, agent, sid)
    args = board_triage._build_parser().parse_args(["take", "--msg-id", msg_id])
    try:
        board_triage._cmd_take(args, agent)
    except SystemExit as exc:
        return exc.code
    return 0


def _scan_ids(monkeypatch, capsys, agent, sid):
    _as(monkeypatch, agent, sid)
    capsys.readouterr()          # drop what an earlier take/dispose printed
    args = board_triage._build_parser().parse_args(["scan", "--json"])
    board_triage._cmd_scan(args, agent)
    out = capsys.readouterr()
    return [p["id"] for p in json.loads(out.out)], out.err


def _dispose(monkeypatch, agent, sid, msg_id, flags):
    _as(monkeypatch, agent, sid)
    args = board_triage._build_parser().parse_args(
        ["dispose", "--msg-id", msg_id] + flags)
    try:
        board_triage._cmd_dispose(args, agent)
    except SystemExit as exc:
        return exc.code
    return 0


class TestTakeover:
    def test_second_agent_takes_the_aged_ask_and_the_addressee_steps_down(
            self, board, monkeypatch, capsys):
        board.posts.append(_ask("msg-ask-001", to="alpha", hours=9, author="echo"))
        # Before the takeover alpha's triage lists the ask, and zeta is offered it.
        ids, _ = _scan_ids(monkeypatch, capsys, "alpha", "alpha-sid")
        assert ids == ["msg-ask-001"]
        offered = _run(board.posts)
        assert [r["id"] for r in offered["takeover_eligible"]] == ["msg-ask-001"]

        # zeta takes it: a UNIT-CLAIM on unit=<msg id> and an announcement reply.
        assert _take(board, monkeypatch, "zeta", "zeta-sid", "msg-ask-001") == 0
        claim = board.unit_records()[0]
        assert unit_claim.parse_marker(claim["text"]) == (
            "CLAIM", aging.UNIT_GOAL, "msg-ask-001")
        assert claim["session_id"] == "zeta-sid"
        announce = [p for p in board.posts if p.get("reply_to") == "msg-ask-001"]
        assert len(announce) == 1
        assert announce[0]["tags"] == ["doer:zeta", "takeover"]
        assert announce[0]["author"] == "zeta" and "4 h unit lease" in announce[0]["text"]
        assert board.diary and board.diary[0][1] == "TAKEOVER"

        # alpha's triage now skips it, says why, and dispose refuses it (exit 4).
        ids, err = _scan_ids(monkeypatch, capsys, "alpha", "alpha-sid")
        assert ids == []
        assert "msg-ask-001 skipped: live takeover by zeta" in err
        assert _dispose(monkeypatch, "alpha", "alpha-sid", "msg-ask-001",
                        ["--disposition", "NOTED_NOT_FILING",
                         "--reason", "not mine"]) == 4
        assert "alpha" not in board.handled or \
            "msg-ask-001" not in board.handled["alpha"]

        # The announcement is an ack naming the doer: the lane stops offering it.
        after = _run(board.posts, claims=board.unit_records())
        assert after["takeover_eligible_count"] == 0

        # The taker may dispose it, and the lease is released when that lands.
        assert _dispose(monkeypatch, "zeta", "zeta-sid", "msg-ask-001",
                        ["--disposition", "NOTED_NOT_FILING",
                         "--reason", "taken and decided"]) == 0
        last = board.unit_records()[-1]
        assert unit_claim.parse_marker(last["text"])[0] == "RELEASE"
        assert aging.live_takeovers(board.unit_records(), datetime.now(), 4.0) == {}

    def test_after_the_lease_expires_the_addressee_sees_the_ask_again(
            self, board, monkeypatch, capsys):
        board.posts.append(_ask("msg-ask-002", to="alpha", hours=20))
        board.posts.append(_claim("msg-ask-002", 5, sid="zeta-sid", author="zeta"))
        ids, err = _scan_ids(monkeypatch, capsys, "alpha", "alpha-sid")
        assert ids == ["msg-ask-002"] and "skipped" not in err

    def test_a_younger_ask_never_reads_the_leases(self, board, monkeypatch, capsys):
        board.posts.append(_ask("msg-ask-003", to="alpha", hours=2))

        def boom():
            raise AssertionError("no aged ask is listed, so no lease read")
        monkeypatch.setattr(board_triage, "_takeover_records", boom)
        ids, _ = _scan_ids(monkeypatch, capsys, "alpha", "alpha-sid")
        assert ids == ["msg-ask-003"]

    def test_unreadable_leases_list_everything_but_refuse_to_dispose(
            self, board, monkeypatch, capsys):
        board.posts.append(_ask("msg-ask-004", to="alpha", hours=20))
        board.posts.append(_claim("msg-ask-004", 1, sid="zeta-sid", author="zeta"))
        monkeypatch.setattr(board_triage, "_takeover_records",
                            lambda: (None, 4.0))
        ids, err = _scan_ids(monkeypatch, capsys, "alpha", "alpha-sid")
        assert ids == ["msg-ask-004"] and "could not be read" in err
        assert _dispose(monkeypatch, "alpha", "alpha-sid", "msg-ask-004",
                        ["--disposition", "FYI"]) == 1

    @pytest.mark.parametrize("hours,agent,sid,why", [
        (5, "zeta", "zeta-sid", "only 'takeover'"),        # not old enough
        (9, "alpha", "alpha-sid", "addressed to you"),     # the addressee
        (9, "echo", "echo-sid", "you posted it"),          # the requester
    ])
    def test_an_ask_that_may_not_be_taken_is_refused_with_its_reason(
            self, board, monkeypatch, capsys, hours, agent, sid, why):
        board.posts.append(_ask("msg-ask-005", to="alpha", hours=hours,
                                author="echo"))
        assert _take(board, monkeypatch, agent, sid, "msg-ask-005") == 2
        assert why in capsys.readouterr().err
        assert board.unit_records() == []

    def test_a_second_take_is_refused_while_the_first_lease_lives(
            self, board, monkeypatch, capsys):
        board.posts.append(_ask("msg-ask-006", to="alpha", hours=9))
        assert _take(board, monkeypatch, "zeta", "zeta-sid", "msg-ask-006") == 0
        assert _take(board, monkeypatch, "bravo", "bravo-sid", "msg-ask-006") == 2
        assert len(board.unit_records()) == 1
        # The holder re-running it (a compaction resume) is idempotent.
        assert _take(board, monkeypatch, "zeta", "zeta-sid", "msg-ask-006") == 0
        assert len(board.unit_records()) == 1

    def test_a_failed_announcement_releases_the_lease_it_just_took(
            self, board, monkeypatch, capsys):
        board.posts.append(_ask("msg-ask-007", to="alpha", hours=9))
        board.fail_reply = True
        assert _take(board, monkeypatch, "zeta", "zeta-sid", "msg-ask-007") == 1
        verbs = [unit_claim.parse_marker(r["text"])[0]
                 for r in board.unit_records()]
        assert verbs == ["CLAIM", "RELEASE"]
        assert aging.live_takeovers(board.unit_records(), datetime.now(), 4.0) == {}

    def test_a_peer_qualified_message_id_survives_the_lease_round_trip(
            self, board, monkeypatch, capsys):
        # 48 of the 82,602 live coordination ids carry an @env (a peer deployment's
        # post). The id is the UNIT-CLAIM unit token, and unit_claim._UNIT_RE, the
        # CLI's charset, rejects the @ that the marker grammar (\S+) accepts. The
        # lease must still be parsed back, or the taker holds one nobody can see.
        peer_id = "msg-20261011-134036-omni@zds-mind-7881"
        board.posts.append(_ask(peer_id, to="alpha", hours=9, author="omni@zds-mind"))
        assert not unit_claim._UNIT_RE.match(peer_id)
        assert _take(board, monkeypatch, "zeta", "zeta-sid", peer_id) == 0
        assert unit_claim.parse_marker(board.unit_records()[0]["text"]) == (
            "CLAIM", aging.UNIT_GOAL, peer_id)
        ids, err = _scan_ids(monkeypatch, capsys, "alpha", "alpha-sid")
        assert ids == [] and peer_id + " skipped: live takeover by zeta" in err

    def test_take_refuses_to_act_on_a_board_it_could_not_fully_read(
            self, board, monkeypatch, capsys):
        board.posts.append(_ask("msg-ask-008", to="alpha", hours=9))
        monkeypatch.setattr(
            aging, "gather_inputs",
            lambda channel, cfg: {**_inputs(board.posts),
                                  "failed": ["board-read: boom"]})
        assert _take(board, monkeypatch, "zeta", "zeta-sid", "msg-ask-008") == 1
        assert board.unit_records() == []


# ---------------------------------------------------------------------------
# the ack tag on the triage engine's own replies
# ---------------------------------------------------------------------------

class TestAckTag:
    def test_every_reply_the_engine_posts_names_its_agent_the_doer(self, board,
                                                                    monkeypatch):
        _as(monkeypatch, "zeta", "zeta-sid")
        board_triage._real_io("zeta")["post_reply"]("coordination", "msg-p1", "hi")
        board_triage._real_io()["post_reply"]("coordination", "msg-p2", "hi")
        tagged, bare = board.posts
        assert tagged["reply_to"] == "msg-p1" and tagged["tags"] == ["doer:zeta"]
        assert bare["reply_to"] == "msg-p2" and bare["tags"] == []

    def test_a_cli_dispose_hands_the_engine_an_io_that_names_the_caller_doer(
            self, board, monkeypatch):
        # The tag is what stops the clock, and the CLI is where it gets applied:
        # it builds the io dict. Pin that call site, which no _real_io test reaches.
        board.posts.append(_ask("msg-dg1", to="zeta", hours=1))

        def replying_dispose(post, decision, io, **kw):
            io["post_reply"](kw["channel"], post["id"], "done")
            return {"disposition": decision["disposition"], "actions": []}
        monkeypatch.setattr(board_triage, "dispose", replying_dispose)
        assert _dispose(monkeypatch, "zeta", "zeta-sid", "msg-dg1",
                        ["--disposition", "FYI"]) == 0
        replies = [p for p in board.posts if p.get("reply_to") == "msg-dg1"]
        assert len(replies) == 1 and replies[0]["tags"] == ["doer:zeta"]


def test_post_reply_roundtrip_through_the_real_wrapper(tmp_path):
    """The roundtrip -c left owed: no test ran the real board-post.sh
    behind post_reply, so a flag the wrapper does not accept would only have shown
    up at the first live dispose. Tmp world, STORAGE_BACKEND=local, the real
    wrapper over an in-process daemon, the record read back from the store."""
    from _daemon_fixture import DaemonFixture

    world = tmp_path / "world"
    (world / "board").mkdir(parents=True)
    with DaemonFixture(world, agent="zeta"):
        board_triage._real_post_reply("coordination", "msg-parent-1", "answer",
                                      doer="zeta")
        board_triage._real_post_reply("coordination", "msg-parent-2", "taking",
                                      doer="zeta", takeover=True)
        board_triage._real_post_reply("coordination", "msg-parent-3", "plain")
    rows = []
    for f in sorted((world / "board").glob("coordination*.jsonl")):
        if f.name.endswith("-reads.jsonl"):
            continue
        rows += [json.loads(ln) for ln in f.read_text().splitlines() if ln.strip()]
    by_parent = {r.get("reply_to"): r for r in rows}
    assert set(by_parent) == {"msg-parent-1", "msg-parent-2", "msg-parent-3"}
    assert by_parent["msg-parent-1"]["tags"] == ["doer:zeta"]
    assert by_parent["msg-parent-1"]["text"] == "answer"
    assert by_parent["msg-parent-1"]["type"] == "status"
    assert by_parent["msg-parent-2"]["tags"] == ["doer:zeta", "takeover"]
    assert by_parent["msg-parent-3"].get("tags") in (None, [])
    # The clock reads the stored record the same way it reads a planted one.
    assert aging.doer_of(by_parent["msg-parent-1"]) == "zeta"


def test_apply_digest_roundtrip_through_the_real_wrapper(tmp_path):
    """The digest is the lane's one write, and every test above hands run() a
    stand-in poster, so lane._post_digest -- the argv it builds for the real
    board-post.sh -- never ran (guard-6702: the harness stubs the callee). Tmp world,
    STORAGE_BACKEND=local, the real wrapper over an in-process daemon, asserted at
    the sink: a quiet board posts nothing, an aged ask posts ONE tagged digest, and
    the cooldown scan reads the record the wrapper stored, not one a test planted."""
    from _daemon_fixture import DaemonFixture

    world = tmp_path / "world"
    (world / "board").mkdir(parents=True)
    aged = [_ask("msg-m2", to="alpha", hours=9)]
    with DaemonFixture(world, agent="zeta"):
        quiet = _run([_ask("msg-q1", to="alpha", hours=1)], apply=True)
        first = _run(aged, apply=True)
    rows = []
    for f in sorted((world / "board").glob("coordination*.jsonl")):
        if f.name.endswith("-reads.jsonl"):
            continue
        rows += [json.loads(ln) for ln in f.read_text().splitlines() if ln.strip()]
    digests = [r for r in rows if aging.DIGEST_TAG in (r.get("tags") or [])]
    assert quiet["digest"]["reason"] == "nothing aged"
    assert first["digest"]["posted"] is True and first["failed"] == []
    assert len(digests) == 1 and digests[0]["type"] == "status"
    assert digests[0]["text"].startswith("1 board ask(s) unhandled past 4 h")
    assert "msg-m2" in digests[0]["text"]

    def boom(text):
        raise AssertionError("the cooldown did not see the digest the wrapper stored")

    second = _run(aged + digests, apply=True, post=boom)
    assert second["digest"]["reason"] == "cooldown"


def test_no_test_here_reaches_a_real_agent_session_dir(tmp_path):
    """: the autouse no_live_agent_state fixture keeps this file's tests
    out of the checkout's agents/<agent>/session/; this pins it."""
    from _paths import agent_state_dir
    for agent in ("alpha", "zeta"):
        for path in (board_triage._spool_path(agent), board_triage._budget_path(agent)):
            assert tmp_path in path.parents
            assert Path(agent_state_dir(agent)) not in path.parents
