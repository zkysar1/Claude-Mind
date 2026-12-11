"""stranded-claim-sweep: a LIVE holder keeps a claim past the grace only with
evidence it is on THIS goal (claim take-back change 1, 2026-11-17).

Liveness (a fresh body carrier, or the holder's transcript) is read per SESSION.
Past the 120-minute foreign-session grace it used to keep every claim the session
held, worked or not. Now the claim stays only when (a) this agent's team-state row
for that session names the goal, or (b) a coordination post in the last
--progress-window-hours TAGS it, or names it in its text next to a pull-request
reference (claim and release posts do not count). A shard or board that cannot be
read keeps (guard-980). Each behaviour has a positive and a negative control.
Rationale: core/config/rationale/claim-hold-evidence.md.
"""
from __future__ import annotations

import datetime as dt
import json
import sys
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
if str(TESTS) not in sys.path:
    sys.path.insert(0, str(TESTS))

from test_stranded_claim_sweep import (  # noqa: E402,F401  (the harness is shared)
    tmp_agent, _import_and_patch_rt, _patch_agent_dir, _patch_no_bg, _run_main,
    _stub_subprocess, _past_grace_foreign, _write_carrier, _board_posts, _row_names,
    _claimed_goal_fixture,
)

GOAL = "g-test-evidence"
PEER = "2222-peer-session"
DRY = ["--stale-minutes", "5", "--foreign-sid-grace-minutes", "120",
       "--carrier-fresh-minutes", "15"]
APPLY = ["--apply", *DRY]


def _setup(monkeypatch, tmp_agent, *, carrier_age=2.0, goal=GOAL):
    agent_name, agent_dir, diary = tmp_agent
    mod, fake = _import_and_patch_rt(monkeypatch)
    _patch_agent_dir(monkeypatch, mod, agent_dir)
    _patch_no_bg(monkeypatch, mod)
    _stub_subprocess(monkeypatch, mod)
    _past_grace_foreign(mod, fake, monkeypatch, goal)
    if carrier_age is not None:
        _write_carrier(agent_dir, PEER, age_minutes=carrier_age)
    return mod, fake


def _post(tags, *, type_="status", hours_ago=1.0, text="progress note",
          pid="msg-test-0001", author="peer-agent"):
    ts = (dt.datetime.now() - dt.timedelta(hours=hours_ago)).replace(microsecond=0)
    return {"id": pid, "author": author, "session_id": PEER,
            "timestamp": ts.isoformat(), "channel": "coordination", "type": type_,
            "text": text, "reply_to": None, "tags": list(tags)}


def _noise():
    """A post tagging some OTHER goal, so the board read returned real records."""
    return _post(["g-other-1"], pid="msg-test-noise")


def _no_row(fake):
    """An authoritative shard whose row for the holder names another goal."""
    fake.set_holder_shard({"in_flight_bodies": {PEER: {"goal_id": "g-other-1"}}})


def _releases(fake):
    return [c for c in fake.calls if c["path"] == "/v1/aspirations/release"]


def _board_reads(fake):
    return [c for c in fake.calls if c["path"] == "/v1/board/read"]


# --- (a) the holder's team-state row ---------------------------------------------


def test_live_holder_whose_row_names_the_goal_is_kept(tmp_agent, monkeypatch, capsys):
    mod, fake = _setup(monkeypatch, tmp_agent)
    _row_names(fake, PEER, GOAL)
    fake.board_posts = [_noise()]

    summary = _run_main(mod, APPLY, capsys)

    assert summary["released"] == 0 and _releases(fake) == []
    assert (summary["goal_evidence_checks"], summary["kept_goal_row"]) == (1, 1)
    rec = summary["stranded"][0]
    assert rec["verdict"] == "kept" and rec["goal_evidence"]["kind"] == "row"
    assert f"in_flight_bodies row for sid={PEER[:8]} names {GOAL}" in rec["reason"]
    assert _board_reads(fake) == [], "the row is enough; the board read is lazy"


def test_live_holder_whose_row_names_another_goal_is_released(
        tmp_agent, monkeypatch, capsys):
    """NEGATIVE CONTROL for (a), and for the fail-safe below: both stores read,
    neither shows the session on this goal, so the claim goes back."""
    mod, fake = _setup(monkeypatch, tmp_agent)
    _no_row(fake)
    fake.board_posts = [_noise()]

    summary = _run_main(mod, APPLY, capsys)

    assert summary["released"] == 1 and len(_releases(fake)) == 1
    assert summary["live_not_on_goal"] == 1 and summary["kept_live_carrier"] == 0
    rec = summary["stranded"][0]
    assert rec["holder_alive_not_on_goal"] is True and rec["verdict"] == "released"
    assert "ALIVE BUT NOT ON THIS GOAL" in rec["reason"]
    assert "its in_flight_bodies row names g-other-1" in rec["reason"]
    body = _board_posts(fake)[0]["body"]
    assert "That session was ALIVE but showed no sign of working THIS goal" in body
    assert "it can re-claim it" in body and "re-claim before resuming" in body
    assert "alive no longer keeps a claim on its own" in body


def test_a_raw_line_separator_in_a_post_does_not_blind_the_board_read(
        tmp_agent, monkeypatch, capsys):
    """guard-7881: the board reply is ensure_ascii=False, so a post's text can carry a
    raw U+2028, U+2029 or U+0085. Split on LF only: str.splitlines() cuts that post
    into undecodable pieces, the window reads as unverified, and the claim is kept
    when it should go back (the 30-day board holds 3 raw U+2028 and 2 raw U+2029)."""
    mod, fake = _setup(monkeypatch, tmp_agent)
    _no_row(fake)
    odd = _post(["g-other-1"], text="one\u2028two\u2029three\u0085four", pid="msg-test-sep")
    fake.responses["board_read_raw"] = json.dumps(odd, ensure_ascii=False) + "\n"

    summary = _run_main(mod, APPLY, capsys)

    assert summary["evidence_reads"]["board"] == {"posts": 1, "unverified": None}
    assert summary["released"] == 1 and summary["kept_evidence_unreadable"] == 0


# --- (b) a coordination post whose TAGS name the goal --------------------------


@pytest.mark.parametrize("tag", [GOAL, f"target:{GOAL}", f"goal:{GOAL}"])
def test_live_holder_with_a_tagged_progress_post_is_kept(
        tmp_agent, monkeypatch, capsys, tag):
    """Dry run, because the coordinator reads the dry-run reason for every board
    keep: it must name the post that kept the claim."""
    mod, fake = _setup(monkeypatch, tmp_agent)
    _no_row(fake)
    fake.board_posts = [_noise(), _post([tag], pid="msg-test-0002",
                                        author="seat-agent", type_="status")]

    summary = _run_main(mod, DRY, capsys)

    assert summary["kept"] == 1 and summary["kept_goal_board"] == 1
    rec = summary["stranded"][0]
    assert rec["goal_evidence"]["kind"] == "board"
    assert rec["goal_evidence"]["posts"][0]["id"] == "msg-test-0002"
    assert "newest msg-test-0002 by seat-agent (status" in rec["reason"]
    assert f"tag {tag})" in rec["reason"]
    assert _board_posts(fake) == []


def test_live_holder_whose_only_post_is_its_claim_is_released(
        tmp_agent, monkeypatch, capsys):
    """NEGATIVE CONTROL for (b): claim and release posts say who holds the goal,
    not that anyone is working it."""
    mod, fake = _setup(monkeypatch, tmp_agent)
    _no_row(fake)
    fake.board_posts = [_noise(),
                        _post([GOAL, "peer-agent"], type_="claim", pid="msg-claim"),
                        _post([GOAL], type_="release", pid="msg-release")]

    summary = _run_main(mod, APPLY, capsys)

    assert summary["released"] == 1 and summary["kept_goal_board"] == 0
    assert summary["stranded"][0]["holder_alive_not_on_goal"] is True


@pytest.mark.parametrize("post", [
    # names the goal in its TEXT with no pull-request reference beside it: the
    # false-fire class (rb-101598)
    _post(["g-other-2"], text=f"TURN for {GOAL} started", pid="msg-text-only"),
    # a tag that only CONTAINS the id
    _post([f"requires_action_by:{GOAL}-holder"], pid="msg-contains"),
    # a tag with no word before the colon
    _post([f":{GOAL}"], pid="msg-bare-colon"),
    # tagged, but older than the 24h default window
    _post([GOAL], hours_ago=30.0, pid="msg-too-old"),
], ids=["text-only", "tag-contains-id", "bare-colon", "outside-window"])
def test_posts_that_do_not_tag_the_goal_inside_the_window_do_not_keep(
        tmp_agent, monkeypatch, capsys, post):
    mod, fake = _setup(monkeypatch, tmp_agent)
    _no_row(fake)
    fake.board_posts = [_noise(), post]

    summary = _run_main(mod, APPLY, capsys)

    assert summary["released"] == 1 and summary["kept_goal_board"] == 0


# --- (b) text next to a pull-request reference -------------------------------------


@pytest.mark.parametrize("text,ref", [
    (f"PR 413 ({GOAL}) is open with three files", "PR 413"),
    (f"then #983 ({GOAL}) on this plane", "#983"),
    (f"the {GOAL} a-step.sh PR (#983) queue after it", "PR #983"),
    (f"{GOAL}, pull request 9, waits for its turn", "pull request 9"),
], ids=["pr-before", "bare-hash", "dot-in-a-name", "pr-after"])
def test_a_post_naming_the_goal_next_to_a_pr_reference_is_kept(
        tmp_agent, monkeypatch, capsys, text, ref):
    """The one text shape that counts: the goal named beside a PR, which is how
    the merge line names a goal whose PR it is moving. Dry run, so the reason
    must name the post and the reference it matched."""
    mod, fake = _setup(monkeypatch, tmp_agent)
    _no_row(fake)
    fake.board_posts = [_noise(), _post(["merge-line"], pid="msg-test-pr",
                                        author="seat-agent", type_="turn", text=text)]

    summary = _run_main(mod, DRY, capsys)

    assert summary["kept"] == 1 and summary["kept_goal_board"] == 1
    rec = summary["stranded"][0]
    hit = rec["goal_evidence"]["posts"][0]
    assert (hit["id"], hit["tag"], hit["pr_ref"]) == ("msg-test-pr", None, ref)
    assert "newest msg-test-pr by seat-agent (turn," in rec["reason"]
    assert f"named in its text next to {ref})." in rec["reason"]


@pytest.mark.parametrize("post", [
    # a full stop between the reference and the goal
    _post(["merge-line"], text=f"PR 413 is green. {GOAL} still waits", pid="msg-pr-stop"),
    # a semicolon between them
    _post(["merge-line"], text=f"PR 413 merged; {GOAL} next", pid="msg-pr-semicolon"),
    # 26 characters between them, one past the limit
    _post(["merge-line"], text="PR 413" + " " * 26 + GOAL, pid="msg-pr-far"),
    # the id is only the start of a longer token
    _post(["merge-line"], text=f"PR 413 ({GOAL}-holder)", pid="msg-pr-longer-id"),
    # a one-digit bare hash is not a pull-request reference
    _post(["merge-line"], text=f"#7 ({GOAL})", pid="msg-pr-one-digit"),
    # nor is a date
    _post(["merge-line"], text=f"Apr 12 ({GOAL})", pid="msg-pr-date"),
    # claim and release posts never count, a PR beside the goal or not
    _post(["merge-line"], type_="claim", text=f"PR 413 ({GOAL})", pid="msg-pr-claim"),
    _post(["merge-line"], type_="release", text=f"PR 413 ({GOAL})", pid="msg-pr-release"),
], ids=["full-stop", "semicolon", "26-chars", "longer-token", "one-digit-hash", "date",
        "claim", "release"])
def test_text_that_does_not_put_the_goal_next_to_a_pr_does_not_keep(
        tmp_agent, monkeypatch, capsys, post):
    """NEGATIVE CONTROLS for the text rule; each has a positive twin in
    test_pr_reference_matching_table that differs only in what it tests."""
    mod, fake = _setup(monkeypatch, tmp_agent)
    _no_row(fake)
    fake.board_posts = [_noise(), post]

    summary = _run_main(mod, APPLY, capsys)

    assert summary["released"] == 1 and summary["kept_goal_board"] == 0


@pytest.mark.parametrize("window,kept", [(24.0, True), (6.0, False)])
def test_the_progress_window_flag_sets_how_far_back_a_post_counts(
        tmp_agent, monkeypatch, capsys, window, kept):
    mod, fake = _setup(monkeypatch, tmp_agent)
    _no_row(fake)
    fake.board_posts = [_noise(), _post([GOAL], hours_ago=10.0, pid="msg-10h")]

    summary = _run_main(mod, [*APPLY, "--progress-window-hours", str(window)], capsys)

    assert summary["progress_window_hours"] == window
    assert (summary["kept_goal_board"], summary["released"]) == ((1, 0) if kept else (0, 1))
    assert _board_reads(fake)[0]["query"]["since"] == f"{int(window * 60)}m"


# --- fail safe: an unreadable shard or board keeps -------------------------------


@pytest.mark.parametrize("board", ["fail", "empty", "plain-text", "bad-line"])
def test_an_unreadable_board_keeps(tmp_agent, monkeypatch, capsys, board):
    """The negative control is test_live_holder_whose_row_names_another_goal_is_released:
    the same shard with a readable board releases."""
    mod, fake = _setup(monkeypatch, tmp_agent)
    _no_row(fake)
    if board == "fail":
        fake.responses["board_read_fail"] = True
    elif board == "plain-text":
        fake.responses["board_read_raw"] = "Channel 'coordination' is empty or does not exist."
    elif board == "bad-line":
        fake.responses["board_read_raw"] = '{"id": "msg-ok", "type": "status", "tags": []}\n{not json\n'
    # "empty": no posts at all

    summary = _run_main(mod, APPLY, capsys)

    assert summary["released"] == 0 and _releases(fake) == []
    assert summary["kept_evidence_unreadable"] == 1
    rec = summary["stranded"][0]
    assert rec["goal_evidence"]["kind"] == "unreadable"
    assert "unreadable store cannot authorize a release" in rec["reason"]
    assert summary["evidence_reads"]["board"]["unverified"]


@pytest.mark.parametrize("shard", [(None, "none"), ("other-goal", "local-mirror"),
                                   (None, "error: OSError: boom")])
def test_an_unreadable_shard_keeps(tmp_agent, monkeypatch, capsys, shard):
    """A row read from the mirror, or no row at all, proves nothing about the
    goal. Negative control: the authoritative read of the same row releases."""
    mod, fake = _setup(monkeypatch, tmp_agent)
    row, prov = shard
    fake.set_holder_shard({"in_flight_bodies": {PEER: {"goal_id": "g-other-1"}}}
                          if row else None, prov)
    fake.board_posts = [_noise()]

    summary = _run_main(mod, APPLY, capsys)

    assert summary["released"] == 0 and summary["kept_evidence_unreadable"] == 1
    assert summary["evidence_reads"]["shard"] == {"provenance": prov}


def test_a_mirror_row_that_names_the_goal_still_keeps(tmp_agent, monkeypatch, capsys):
    """Keeping is the safe direction, so a mirror row that names the goal counts."""
    mod, fake = _setup(monkeypatch, tmp_agent)
    _row_names(fake, PEER, GOAL, provenance="local-mirror")

    summary = _run_main(mod, APPLY, capsys)

    assert summary["kept_goal_row"] == 1 and summary["released"] == 0


# --- the reducer row ---------------------------------------------------------------


@pytest.mark.parametrize("stamp_offset_min,kept", [(1, True), (-60, False), (40, False)])
def test_the_reducer_row_counts_only_when_this_claim_stamped_it(
        tmp_agent, monkeypatch, capsys, stamp_offset_min, kept):
    """The reducer in_flight row has no sid (guard-6256); its stamp beside the
    goal's claimed_at is the only tie to the claiming session."""
    mod, fake = _setup(monkeypatch, tmp_agent)
    claimed_at = (dt.datetime.now() - dt.timedelta(minutes=200)).replace(microsecond=0)
    _claimed_goal_fixture(fake, GOAL, claimed_at, sid=PEER)
    stamp = claimed_at + dt.timedelta(minutes=stamp_offset_min)
    fake.set_holder_shard({"in_flight": {"goal_id": GOAL, "claimed_at": stamp.isoformat()},
                           "in_flight_bodies": {}})
    fake.board_posts = [_noise()]

    summary = _run_main(mod, APPLY, capsys)

    assert (summary["kept_goal_row"], summary["released"]) == ((1, 0) if kept else (0, 1))
    ev = summary["stranded"][0]["goal_evidence"]
    assert ev["reducer_gap_minutes"] == float(stamp_offset_min)
    assert ev["kind"] == ("reducer-row" if kept else "none")


# --- one read of each store per run ------------------------------------------------


def test_the_shard_and_the_board_are_read_once_per_run(tmp_agent, monkeypatch, capsys):
    agent_name, agent_dir, diary = tmp_agent
    mod, fake = _setup(monkeypatch, tmp_agent)
    claimed_at = (dt.datetime.now() - dt.timedelta(minutes=200)).replace(microsecond=0)
    fake.set_query_response([
        {"goal_id": g, "asp_id": "asp-test", "source": "world", "title": "T",
         "status": "in-progress"} for g in ("g-ev-1", "g-ev-2", "g-ev-3")])
    fake.set_active_aspirations([{"id": "asp-test", "goals": [
        {"id": g, "claimed_at": claimed_at.isoformat(), "claimed_by_sid": PEER}
        for g in ("g-ev-1", "g-ev-2", "g-ev-3")]}])
    _no_row(fake)
    fake.board_posts = [_noise(), _post(["g-ev-1"], pid="m1"), _post(["g-ev-2"], pid="m2")]

    summary = _run_main(mod, APPLY, capsys)

    assert summary["goal_evidence_checks"] == 3
    assert (fake.shard_reads, len(_board_reads(fake))) == (1, 1)
    assert (summary["kept_goal_board"], summary["released"]) == (2, 1)
    assert summary["evidence_reads"]["board"] == {"posts": 3, "unverified": None}


# --- what change 1 leaves alone ----------------------------------------------------


def test_a_dead_holder_is_released_without_consulting_either_store_for_evidence(
        tmp_agent, monkeypatch, capsys):
    """The release DECISION reads neither store: the shard and the board are the
    evidence a LIVE holder needs, and a dead one goes back without them. Leg 1 of
    g-353-13660 adds ONE board read after the release has landed, the 24 h window
    its repeat-release count needs; it decides nothing about the release, and the
    evidence pass reads no store of its own here."""
    mod, fake = _setup(monkeypatch, tmp_agent, carrier_age=90.0)   # stale vs 15m
    _row_names(fake, PEER, GOAL)   # would keep, if the dead path consulted it

    summary = _run_main(mod, APPLY, capsys)

    assert summary["released"] == 1 and summary["goal_evidence_checks"] == 0
    assert not any(summary["evidence_reads"].values()), "the evidence pass read nothing"
    assert fake.shard_reads == 0
    assert len(_board_reads(fake)) == 1, "the repeat-release count is the only board read"
    paths = [c["path"] for c in fake.calls]
    assert paths.index("/v1/board/read") > paths.index("/v1/aspirations/release"), (
        "the board read must come after the release it cannot hold up")
    assert "holder_alive_not_on_goal" not in summary["stranded"][0]


def test_inside_the_grace_no_evidence_is_read(tmp_agent, monkeypatch, capsys):
    agent_name, agent_dir, diary = tmp_agent
    mod, fake = _import_and_patch_rt(monkeypatch)
    _patch_agent_dir(monkeypatch, mod, agent_dir)
    _patch_no_bg(monkeypatch, mod)
    monkeypatch.setenv("MIND_SID", "1111-this-session")
    claimed_at = (dt.datetime.now() - dt.timedelta(minutes=30)).replace(microsecond=0)
    _claimed_goal_fixture(fake, GOAL, claimed_at, sid=PEER)
    _write_carrier(agent_dir, PEER, age_minutes=1)

    summary = _run_main(mod, APPLY, capsys)

    assert summary["kept"] == 1 and summary["goal_evidence_checks"] == 0
    assert (fake.shard_reads, _board_reads(fake)) == (0, [])


@pytest.mark.parametrize("row,kept", [(True, True), (False, False)])
def test_a_transcript_alive_holder_needs_the_same_evidence(
        tmp_agent, monkeypatch, capsys, row, kept):
    mod, fake = _setup(monkeypatch, tmp_agent, carrier_age=None)   # no carrier
    monkeypatch.setattr(mod, "_holder_transcript_verdict", lambda sid, fm, now, **k: {
        "verdict": "alive", "sid": sid[:8], "source": "claude-code", "age_minutes": 3.0})
    if row:
        _row_names(fake, PEER, GOAL)
    else:
        _no_row(fake)
    fake.board_posts = [_noise()]

    summary = _run_main(mod, APPLY, capsys)

    assert (summary["kept_live_holder"], summary["released"]) == ((1, 0) if kept else (0, 1))
    if not kept:
        assert "(its transcript)" in summary["stranded"][0]["reason"]


# --- units ---------------------------------------------------------------------------


def test_tag_matching_table(monkeypatch):
    mod, _fake = _import_and_patch_rt(monkeypatch)
    f = mod._tag_names_goal
    assert f(GOAL, GOAL) == "exact"
    assert f(f" {GOAL} ", GOAL) == "exact"
    assert f(f"target:{GOAL}", GOAL) == "target:"
    assert f(f"plane-2:{GOAL}", GOAL) == "plane-2:"
    for no in (f"{GOAL}-holder", f"requires_action_by:{GOAL}-holder", f":{GOAL}",
               f"9x:{GOAL}", f"a:b:{GOAL}", "g-test", "", None):
        assert f(no, GOAL) is None, no


def test_pr_reference_matching_table(monkeypatch):
    """Each negative has a positive twin that differs only in what the negative
    tests, so no negative can pass for a reason it does not name (guard-1901)."""
    mod, _fake = _import_and_patch_rt(monkeypatch)
    f = mod._pr_ref_next_to_goal
    yes = {
        f"PR 413 ({GOAL})": "PR 413",
        f"PR (#983) {GOAL}": "PR #983",
        f"pr 413 ({GOAL})": "pr 413",
        f"PRs 12 and 13 for {GOAL}": "PRs 12",
        f"{GOAL} via pull request 9": "pull request 9",
        f"#12 ({GOAL})": "#12",
        f"PR 413 is green, {GOAL} next": "PR 413",
        f"PR 413 touches a-file.sh for {GOAL}": "PR 413",
        "PR 413" + " " * 25 + GOAL: "PR 413",
        f"old {GOAL}. Then PR 7 ({GOAL})": "PR 7",
    }
    for text, ref in yes.items():
        assert f(text, GOAL) == ref, text
    for no in (f"PR 413. {GOAL}", f"PR 413; {GOAL}", f"PR 413\n{GOAL}",
               "PR 413" + " " * 26 + GOAL, f"PR 413 ({GOAL}-holder)",
               f"PR 413 (sub-{GOAL})", f"#7 ({GOAL})", f"a#983 ({GOAL})",
               f"Apr 12 ({GOAL})", f"{GOAL} is waiting", "PR 413 (g-other-9)", "", None):
        assert f(no, GOAL) is None, no
    assert f(f"PR 413 ({GOAL})", "") is None


def test_the_real_shard_reader_asks_the_store_of_record(monkeypatch):
    mod, fake = _import_and_patch_rt(monkeypatch)
    import _team_state

    seen = []

    def _read(world_dir, agent):
        seen.append(agent)
        return {"in_flight_bodies": {}}, "authoritative"

    monkeypatch.setattr(_team_state, "read_shard_authoritative_with_provenance", _read)
    assert fake.real_read_holder_shard("agent-x") == ({"in_flight_bodies": {}}, "authoritative")
    assert seen == ["agent-x"]

    def _boom(world_dir, agent):
        raise OSError("store down")

    monkeypatch.setattr(_team_state, "read_shard_authoritative_with_provenance", _boom)
    row, prov = fake.real_read_holder_shard("agent-x")
    assert row is None and prov.startswith("error: OSError")


# --- the own-session branch applies the same body hold () -------------
# A run whose MIND_SID is unset (the injecting hook fails open on a timeout) cannot
# tell another session from its own, so every claim takes the own-session branch,
# whose in_flight test reads reducer rows only. A worker Body writes in_flight_bodies,
# so a Body mid-unit read as abandoned there (2026-12-01 01:52: a 271-minute claim
# released with no liveness check). The same holds when the holder sid equals the
# run's (a delegate runs on its parent's sid, rb-102393).


def test_unset_local_sid_keeps_a_live_body_whose_row_names_the_goal(
        tmp_agent, monkeypatch, capsys):
    mod, fake = _setup(monkeypatch, tmp_agent)
    monkeypatch.delenv("MIND_SID", raising=False)
    _row_names(fake, PEER, GOAL)
    fake.board_posts = [_noise()]

    summary = _run_main(mod, APPLY, capsys)

    assert summary["released"] == 0 and _releases(fake) == []
    assert (summary["own_body_hold_checks"], summary["kept_own_body_hold"]) == (1, 1)
    assert summary["goal_evidence_checks"] == 0, "the foreign-branch split stays exact"
    rec = summary["stranded"][0]
    assert rec["verdict"] == "kept" and rec["body_carrier"]["verdict"] == "fresh-correct"
    assert rec["goal_evidence"]["kind"] == "row"
    assert "own-branch body hold" in rec["reason"] and "its own sid is unset" in rec["reason"]
    assert f"in_flight_bodies row for sid={PEER[:8]} names {GOAL}" in rec["reason"]


def test_holder_sid_equal_to_this_runs_keeps_a_live_body_whose_row_names_the_goal(
        tmp_agent, monkeypatch, capsys):
    """A delegate (or the Body itself) sweeping with the holder's own sid."""
    mod, fake = _setup(monkeypatch, tmp_agent)
    monkeypatch.setenv("MIND_SID", PEER)
    _row_names(fake, PEER, GOAL)
    fake.board_posts = [_noise()]

    summary = _run_main(mod, APPLY, capsys)

    assert summary["released"] == 0 and summary["kept_own_body_hold"] == 1
    assert f"its own sid is {PEER[:8]}" in summary["stranded"][0]["reason"]


def test_unset_local_sid_releases_a_body_whose_carrier_is_stale(
        tmp_agent, monkeypatch, capsys):
    """NEGATIVE CONTROL: a dead Body's carrier goes stale, so its claim goes back
    even though its row still names the goal (the keep cannot freeze a claim)."""
    mod, fake = _setup(monkeypatch, tmp_agent, carrier_age=60.0)
    monkeypatch.delenv("MIND_SID", raising=False)
    _row_names(fake, PEER, GOAL)
    fake.board_posts = [_noise()]

    summary = _run_main(mod, APPLY, capsys)

    assert summary["released"] == 1 and len(_releases(fake)) == 1
    assert (summary["own_body_hold_checks"], summary["kept_own_body_hold"]) == (1, 0)
    assert summary["stranded"][0]["body_carrier"]["verdict"] == "stale"
    body = _board_posts(fake)[0]["body"]
    assert "Liveness checks that did not keep it: body carrier stale" in body


def test_unset_local_sid_releases_a_live_body_whose_row_names_another_goal(
        tmp_agent, monkeypatch, capsys):
    """NEGATIVE CONTROL: alive is a fact about the session; without its row naming
    THIS goal the own branch releases as before."""
    mod, fake = _setup(monkeypatch, tmp_agent)
    monkeypatch.delenv("MIND_SID", raising=False)
    _no_row(fake)
    fake.board_posts = [_noise()]

    summary = _run_main(mod, APPLY, capsys)

    assert summary["released"] == 1 and summary["kept_own_body_hold"] == 0
    assert summary["own_body_hold_checks"] == 1
