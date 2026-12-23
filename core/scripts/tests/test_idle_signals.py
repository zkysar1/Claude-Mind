"""idle-signals.py: aspirations-all-blocked Step B2.5's signal scan."""
import importlib.util
import json
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("idle_signals", HERE.parent / "idle-signals.py")
isg = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(isg)

NOW = datetime(2026, 12, 18, 12, 0, 0)


def _post(**p):
    base = {"id": "b-1", "author": "bravo", "channel": "coordination", "type": "note",
            "text": "hello", "tags": [], "reply_to": None, "timestamp": "2026-12-18T00:00:00"}
    base.update(p)
    return json.dumps(base)


def _runner(coord="", findings="", pipeline="[]", rc=None):
    rc = rc or {}
    calls = []

    def run(cmd):
        calls.append(cmd)
        joined = " ".join(cmd)
        if "pipeline-read.sh" in joined:
            return rc.get("pipeline", 0), pipeline, ""
        if "coordination" in cmd:
            return rc.get("coordination", 0), coord, ""
        return rc.get("findings", 0), findings, ""
    run.calls = calls
    return run


def test_coordination_post_addressed_by_tag_or_request():
    coord = "\n".join([
        _post(id="b-1", tags=["alpha"]),
        _post(id="b-2", tags=["requires_action_by:Alpha@box"], type="review-request"),
        _post(id="b-3", tags=["charlie"]),
        _post(id="b-4", author="alpha@box", tags=["alpha"]),
    ])
    r = isg.scan("alpha", now=NOW, run=_runner(coord=coord))
    ids = [s["id"] for s in r["signals"]]
    assert ids == ["b-1", "b-2"]
    assert r["signals"][1]["origin_signal"] == "review_request:b-2"
    assert r["signals"][0]["category"] == "coordination"
    assert r["chosen"]["id"] == "b-1" and r["complete"] is True


def test_findings_skip_claimed_replied_and_replies():
    findings = "\n".join([
        _post(id="f-1", tags=["actionable", "category:infra"], text="Disk filling\nmore"),
        _post(id="f-2", tags=["actionable", "g-12-03"]),
        _post(id="f-3", tags=["actionable"]),
        _post(id="f-4", author="alpha", reply_to="f-3", tags=["actionable"]),
        _post(id="f-5", tags=["insight_trigger", "requires_action_by:alpha"]),
        _post(id="f-6", tags=["insight_trigger", "requires_action_by:bravo"]),
    ])
    r = isg.scan("alpha", now=NOW, run=_runner(findings=findings))
    assert [s["id"] for s in r["signals"]] == ["f-1", "f-5"]
    assert r["signals"][0]["title"] == "Act on finding f-1: Disk filling"
    assert r["signals"][0]["category"] == "infra"
    assert r["signals"][1]["category"] == "investigation"


def test_unreflected_hypotheses_within_14_days_and_undated_counted():
    pipeline = json.dumps([
        {"id": "h-new", "resolved_at": "2026-12-10T00:00:00"},
        {"id": "h-old", "resolved_at": "2026-11-01T00:00:00"},
        {"id": "h-none"},
    ])
    r = isg.scan("alpha", now=NOW, run=_runner(pipeline=pipeline))
    assert [s["id"] for s in r["signals"]] == ["h-new"]
    assert r["signals"][0]["origin_signal"] == "resolved_hypothesis:h-new"
    assert r["sources"]["pipeline"]["undated"] == 1


def test_priority_order_and_blocked_category_filter():
    coord = _post(id="b-1", tags=["alpha"])
    pipeline = json.dumps([{"id": "h-1", "resolved_at": "2026-12-17T00:00:00"}])
    r = isg.scan("alpha", blocked=["coordination"], now=NOW,
                 run=_runner(coord=coord, pipeline=pipeline))
    assert [s["id"] for s in r["signals"]] == ["b-1", "h-1"]
    assert [s["id"] for s in r["viable"]] == ["h-1"]
    assert r["chosen"]["id"] == "h-1"


def test_unreadable_source_marks_incomplete():
    r = isg.scan("alpha", now=NOW, run=_runner(rc={"findings": 1}))
    assert r["sources"]["findings"]["status"] == "unreadable"
    assert r["complete"] is False and r["chosen"] is None
    assert "INCOMPLETE" in isg.render(r)


def test_absent_channel_and_bad_pipeline():
    r = isg.scan("alpha", now=NOW,
                 run=_runner(coord="board coordination is empty or does not exist", pipeline="{}"))
    assert r["sources"]["coordination"]["status"] == "absent"
    assert r["sources"]["pipeline"]["status"] == "unreadable"
    assert r["complete"] is False


def test_main_needs_agent_name(monkeypatch, capsys):
    monkeypatch.delenv("MIND_AGENT", raising=False)
    monkeypatch.delenv("MIND_AGENT", raising=False)
    assert isg.main([], run=_runner()) == 2
    monkeypatch.setenv("MIND_AGENT", "Alpha@box")
    assert isg.main(["--json", "--blocked-category", "knowledge"], run=_runner()) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["agent"] == "alpha" and out["chosen"] is None
