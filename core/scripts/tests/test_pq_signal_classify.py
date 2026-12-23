"""Pins for pq-signal-classify.py — the bash baseline under fresh-eyes Phase 2.3.

Phase 2.3 had the model read the pending questions and 30 days of the decisions
board whole and apply a date window, a terminal-status test and a type/self.md
test by hand (guard-5433: a misread type test gave 23 false P=0 readings). The
script applies those tests; the model gives a verdict only on `judge`. Sources
come through an injected runner, so nothing here reads a live store.
"""
import importlib.util
import json
import sys
from datetime import datetime
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
REPO = SCRIPTS.parents[1]
sys.path.insert(0, str(SCRIPTS))

_spec = importlib.util.spec_from_file_location(
    "pq_signal_classify", SCRIPTS / "pq-signal-classify.py")
psc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(psc)

NOW = datetime(2026, 12, 20, 12, 0, 0)


def _q(qid, created="2026-12-10T09:00:00", status="pending", **kw):
    row = {"id": qid, "question": "q " + qid, "status": status, "created": created}
    row.update(kw)
    return row


def _post(pid, ts="2026-12-15T08:00:00", text="I decided X because Y", **kw):
    row = {"id": pid, "author": "alpha", "timestamp": ts, "type": "decision",
           "channel": "decisions", "tags": [], "text": text}
    row.update(kw)
    return row


def _runner(pq_rows, posts, pq_rc=0, pq_err="", board_rc=0, board_out=None,
            calls=None):
    def run(argv, env):
        if calls is not None:
            calls.append((argv, env.get("MIND_AGENT")))
        script = Path(argv[1]).name if len(argv) > 1 else ""
        if script == "pending-questions-read.sh":
            return pq_rc, json.dumps(pq_rows), pq_err
        if script == "board-read.sh":
            out = board_out if board_out is not None else \
                "".join(json.dumps(p) + "\n" for p in posts)
            return board_rc, out, ""
        raise AssertionError("unexpected call %r" % (argv,))
    return run


def _main(capsys, pq_rows, posts, **kw):
    rc = psc.main(["--agent", "alpha"], runner=_runner(pq_rows, posts, **kw),
                  now=NOW)
    cap = capsys.readouterr()
    return rc, (json.loads(cap.out) if cap.out.strip() else None), cap.err


def _ids(bucket):
    return [e["id"] for e in bucket]


def test_31_day_old_record_is_out_of_window(capsys):
    rc, res, _ = _main(capsys, [_q("pq-old", created="2026-11-19T11:00:00",
                                   type="scope-decision")],
                       [_post("msg-old", ts="2026-11-19T11:00:00")])
    assert rc == 0
    assert {(r["id"], r["reason"]) for r in res["rejected"]} == {
        ("pq-old", "out_of_window"), ("msg-old", "out_of_window")}
    assert res["pq_signals"] == [] and res["judge"] == []
    assert res["pq_signals_upper_bound"] == 0


def test_terminal_status_is_rejected_with_its_status(capsys):
    rc, res, _ = _main(capsys, [
        _q("pq-ans", status="answered", type="scope-decision"),
        _q("pq-res", status="Resolved"),
        _q("pq-ret", status="retired"),
    ], [])
    assert rc == 0
    assert {(r["id"], r["reason"]) for r in res["rejected"]} == {
        ("pq-ans", "terminal:answered"), ("pq-res", "terminal:resolved"),
        ("pq-ret", "terminal:retired")}
    assert res["pq_signals"] == []


def test_scope_decision_counts_even_when_a_product_repo_occasioned_it(capsys):
    """guard-5433: the type field decides before any subject-matter reading."""
    rc, res, _ = _main(capsys, [_q(
        "pq-scope", type="scope-decision",
        question="Should the product repo's API PR stay in my lane?")], [])
    assert rc == 0
    assert res["pq_signals"] == [{"id": "pq-scope", "source": "pending_questions",
                                  "why": "type:scope-decision"}]


def test_text_naming_this_agents_self_md_counts_on_both_sources(capsys):
    rc, res, _ = _main(
        capsys,
        [_q("pq-self", default_action="edit agents/alpha/self.md to drop the lane")],
        [_post("msg-self", text="I decided to narrow alpha/self.md's purpose"),
         _post("msg-other", text="I decided to edit agents/bravo/self.md")])
    assert rc == 0
    assert {(s["id"], s["why"]) for s in res["pq_signals"]} == {
        ("pq-self", "names_self_md"), ("msg-self", "names_self_md")}
    assert _ids(res["judge"]) == ["msg-other"]


def test_applied_self_change_post_is_consumed_not_a_signal(capsys):
    """A self-change post records a revision already applied, so it is not
    change-pressure, even though it names this agent's self.md."""
    rc, res, _ = _main(capsys, [], [
        _post("msg-applied", type="self-change",
              text="self-change: agents/alpha/self.md, change_class material"),
        _post("msg-decision", text="I decided to narrow agents/alpha/self.md")])
    assert rc == 0
    assert [(r["id"], r["reason"]) for r in res["rejected"]] == [
        ("msg-applied", "consumed:self-change")]
    assert [(s["id"], s["why"]) for s in res["pq_signals"]] == [
        ("msg-decision", "names_self_md")]


def test_null_type_goes_to_judge_with_its_text(capsys):
    rc, res, _ = _main(capsys, [_q("pq-null", type=None,
                                   context="raised while fixing the deploy")], [])
    assert rc == 0
    assert res["pq_signals"] == []
    [entry] = res["judge"]
    assert entry["id"] == "pq-null" and entry["type"] is None
    assert "raised while fixing the deploy" in entry["text"]
    assert res["pq_signals_upper_bound"] == 1


def test_undated_record_is_kept_and_flagged(capsys):
    rc, res, _ = _main(capsys, [_q("pq-nodate", created=None)], [])
    assert rc == 0
    assert res["judge"][0]["date_unreadable"] is True


def test_fields_seen_counts_nulls(capsys):
    rc, res, _ = _main(capsys, [_q("a", type="scope-decision"), _q("b", type=None),
                                _q("c", created=None)],
                       [_post("m1"), _post("m2", type=None)])
    assert rc == 0
    assert res["fields_seen"]["pending_questions"] == {
        "type": "1/3", "status": "3/3", "created": "2/3"}
    assert res["fields_seen"]["decisions_board"] == {
        "type": "1/2", "status": "0/2", "timestamp": "2/2"}


def test_reads_both_sources_as_the_named_agent(capsys):
    calls = []
    psc.main(["--agent", "alpha", "--since", "14d"],
             runner=_runner([], [], calls=calls), now=NOW)
    capsys.readouterr()
    assert [Path(a[1]).name for a, _ in calls] == [
        "pending-questions-read.sh", "board-read.sh"]
    assert calls[1][0][2:] == ["--channel", "decisions", "--since", "14d", "--json"]
    assert {agent for _, agent in calls} == {"alpha"}


def test_unreadable_source_exits_2_and_prints_no_count(capsys):
    cases = [
        dict(pq_rc=2),
        dict(pq_err="[pending-questions-read] goal store unreadable (x) — "
                    "question goals are NOT in this result\n"),
        dict(board_rc=1),
        dict(board_out='{"id": "m1"}\nnot json\n'),
    ]
    for kw in cases:
        rc, res, err = _main(capsys, [_q("pq-1")], [], **kw)
        assert rc == 2, kw
        assert res is None, kw
        assert "unreadable" in err, kw


def test_missing_agent_and_bad_since_exit_2(capsys, monkeypatch):
    monkeypatch.delenv("MIND_AGENT", raising=False)
    assert psc.main([], runner=_runner([], []), now=NOW) == 2
    assert psc.main(["--agent", "alpha", "--since", "2026-11-20"],
                    runner=_runner([], []), now=NOW) == 2
    capsys.readouterr()


def test_wrapper_follows_the_repo_pattern():
    sh = SCRIPTS / "pq-signal-classify.sh"
    text = sh.read_text(encoding="utf-8")
    assert text.startswith("#!/usr/bin/env bash\n")
    assert 'exec python3 "$CORE_ROOT/scripts/pq-signal-classify.py" "$@"' in text
    assert sh.stat().st_mode & 0o111


def test_skill_phase_2_3_calls_the_script():
    skill = (REPO / ".claude" / "skills" / "fresh-eyes-review" / "SKILL.md"
             ).read_text(encoding="utf-8")
    start = skill.index("# 2.3 Self-evolution signals in pending-questions")
    block = skill[start:skill.index("# 2.3b ", start)]
    assert "pq-signal-classify.sh --agent" in block
    assert "call these pq_signals" in block
    assert "`rejected`" in block and "`judge`" in block
