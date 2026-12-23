"""feedback-scores.py: create-aspiration Step 1.5's execution-feedback averages."""
import importlib.util
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("feedback_scores", HERE.parent / "feedback-scores.py")
fs = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fs)


def _msg(**p):
    return json.dumps({"id": "m", "timestamp": "2026-12-18T00:00:00",
                       "type": "execution-feedback", "text": json.dumps(p)})


def _runner(out, rc=0, err=""):
    calls = []

    def run(cmd):
        calls.append(cmd)
        return rc, out, err
    run.calls = calls
    return run


def test_averages_flags_and_notes():
    out = "\n".join([
        _msg(goal_id="g-1-01", executed_by="a", clarity=2, scope_accuracy=4,
             verification_quality=3, friction="high", notes="missing dep"),
        _msg(goal_id="g-1-02", executed_by="b", clarity=3, scope_accuracy=2,
             verification_quality=5, friction="low", notes=""),
    ])
    r = fs.collect(run=_runner(out))
    assert r["status"] == "ok" and r["messages"] == 2
    assert r["scores"]["clarity"] == {"n": 2, "mean": 2.5}
    assert r["scores"]["scope_accuracy"]["mean"] == 3.0
    assert [b["field"] for b in r["below"]] == ["clarity"]
    assert r["below"][0]["line"] == "▸ FEEDBACK: Goal clarity averaging 2.5/5 — improving descriptions"
    assert r["high_friction"] == 1
    assert r["notes"] == [{"goal_id": "g-1-01", "executed_by": "a", "notes": "missing dep"}]


def test_exactly_three_is_not_below():
    r = fs.collect(run=_runner(_msg(clarity=3, scope_accuracy=3, verification_quality=3)))
    assert r["below"] == []


def test_reads_the_feedback_channel_with_the_skill_filters():
    run = _runner("")
    fs.collect(since="7d", run=run)
    joined = " ".join(str(c) for c in run.calls[0])
    for part in ("board-read.sh", "--channel feedback", "--type execution-feedback",
                 "--since 7d", "--json"):
        assert part in joined


def test_bad_values_are_counted_not_averaged():
    out = "\n".join([
        _msg(clarity="4", scope_accuracy=9, verification_quality=True),
        json.dumps({"id": "x", "text": "not json"}),
        "{broken",
        _msg(clarity=4),
    ])
    r = fs.collect(run=_runner(out))
    assert r["scores"]["clarity"] == {"n": 1, "mean": 4.0}
    assert r["scores"]["scope_accuracy"]["n"] == 0
    assert r["scores"]["scope_accuracy"]["mean"] is None
    # three bad scores, one non-JSON text, one broken line
    assert r["bad"] == 5


def test_absent_channel():
    r = fs.collect(run=_runner("Channel 'feedback' is empty or does not exist.\n"))
    assert r["status"] == "absent"
    assert "no execution feedback" in fs.render(r)


def test_unreadable_exits_2(capsys):
    rc = fs.main(["--json"], run=_runner("", rc=3, err="daemon down"))
    assert rc == 2
    r = json.loads(capsys.readouterr().out)
    assert r["status"] == "unreadable" and "daemon down" in r["error"]


def test_text_render_prints_the_feedback_lines(capsys):
    out = _msg(goal_id="g-2-01", executed_by="c", clarity=4, scope_accuracy=1,
               verification_quality=2, friction="medium", notes="too big")
    assert fs.main([], run=_runner(out)) == 0
    text = capsys.readouterr().out
    assert "▸ FEEDBACK: Scope accuracy averaging 1.0/5 — calibrating estimates" in text
    assert "▸ FEEDBACK: Verification quality averaging 2.0/5 — improving checks" in text
    assert "Goal clarity" not in text
    assert "note (g-2-01, by c): too big" in text
