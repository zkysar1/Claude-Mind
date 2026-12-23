"""Tests for blocker-escalation-due.py (aspirations-precheck Phase 0.5b.1)."""
from __future__ import annotations

import datetime as dt
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "blocker-escalation-due.py"
WRAPPER = SCRIPT.with_suffix(".sh")
spec = importlib.util.spec_from_file_location("blocker_escalation_due", SCRIPT)
bed = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bed)

NOW = dt.datetime(2026, 12, 18, 12, 0, 0)


def ago(hours):
    return (NOW - dt.timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%S")


def run(blockers, log=(), age=2, re=24):
    return bed.due_escalations(list(blockers), list(log), age, re, NOW)


def test_canonical_shape_due():
    res = run([{"blocker_id": "b1", "detected_at": ago(5), "reason": "svc down",
                "type": "infra", "affected_goals": ["g-1"], "unblocking_goal": "g-2"}])
    assert [d["blocker_id"] for d in res["due"]] == ["b1"]
    d = res["due"][0]
    assert d["subject"] == "Blocker persisting 5h: svc down"
    assert "Blocker b1 has been active for 5 hours." in d["message"]
    assert "Unblocking goal: g-2" in d["message"]
    assert d["message"].endswith("The one thing that would unblock this:\n")


def test_legacy_shape_normalized():
    res = run([{"id": "legacy-1", "created_at": ago(3), "failure_reason": "no creds"}])
    assert res["due"][0]["blocker_id"] == "legacy-1"
    assert res["due"][0]["subject"].endswith("no creds")


def test_canonical_wins_over_legacy():
    res = run([{"blocker_id": "canon", "id": "legacy", "detected_at": ago(1),
                "created_at": ago(50)}])
    assert res["young"] == ["canon"] and res["due"] == []


def test_resolved_skipped():
    res = run([{"blocker_id": "b1", "detected_at": ago(9), "resolution": "fixed"}])
    assert res == {"due": [], "cooling": [], "young": [], "unaged": []}


def test_young_and_unaged():
    res = run([{"blocker_id": "y", "detected_at": ago(1)},
               {"blocker_id": "u", "detected_at": "not a stamp"},
               {"blocker_id": "n"}])
    assert res["young"] == ["y"] and res["unaged"] == ["u", "n"]


def test_cooling_uses_newest_entry():
    log = [{"blocker_id": "b1", "sent_at": ago(40)},
           {"blocker_id": "b1", "sent_at": ago(3)},
           {"blocker_id": "other", "sent_at": ago(1)}]
    res = run([{"blocker_id": "b1", "detected_at": ago(60)}], log)
    assert res["cooling"] == ["b1"] and res["due"] == []


def test_due_again_after_re_escalation_hours():
    log = [{"blocker_id": "b1", "sent_at": ago(25)}]
    res = run([{"blocker_id": "b1", "detected_at": ago(60)}], log)
    assert res["due"][0]["last_escalation"] == ago(25)


def test_first_fire_threshold_is_not_the_cooldown():
    # : a 2h first-fire age must not mean a 2h re-send.
    log = [{"blocker_id": "b1", "sent_at": ago(3)}]
    res = run([{"blocker_id": "b1", "detected_at": ago(60)}], log, age=2, re=24)
    assert res["cooling"] == ["b1"]


def test_lane_off_when_age_unset():
    res = bed.due_escalations([{"blocker_id": "b1", "detected_at": ago(99)}], [], None, 24, NOW)
    assert res["due"] == []
    assert "lane off" in bed.render(res, None)


def test_aware_stamps_converted():
    res = run([{"blocker_id": "b1", "detected_at": "2026-12-18T09:00:00Z"}])
    assert res["due"][0]["age_hours"] == 3.0


def test_record_payload(monkeypatch):
    seen = {}

    def fake_run(cmd, input=None, **kw):
        seen["cmd"], seen["input"] = cmd, input
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(bed.subprocess, "run", fake_run)
    ok, payload, _ = bed.record("b1", NOW)
    assert ok
    assert json.loads(seen["input"]) == {"blocker_id": "b1", "sent_at": "2026-12-18T12:00:00"}
    assert seen["cmd"][-2].endswith("wm-append.sh") and seen["cmd"][-1] == "proactive_escalation_log"


def test_unreadable_slot_exits_1(monkeypatch, capsys):
    def boom(slot):
        raise bed.SlotError(f"{slot} could not be read: daemon down")

    monkeypatch.setattr(bed, "read_slot", boom)
    assert bed.main(["--age-hours", "2", "--now", "2026-12-18T12:00:00"]) == 1
    assert "could not be read" in capsys.readouterr().err


def test_cli_json_from_files(tmp_path):
    bf = tmp_path / "b.json"
    lf = tmp_path / "l.json"
    bf.write_text(json.dumps([{"blocker_id": "b1", "detected_at": "2026-12-18T06:00:00"}]))
    lf.write_text("[]")
    p = subprocess.run([sys.executable, str(SCRIPT), "--json", "--blockers-json", str(bf),
                        "--log-json", str(lf), "--age-hours", "2", "--re-hours", "24",
                        "--now", "2026-12-18T12:00:00"], capture_output=True, text=True)
    assert p.returncode == 0, p.stderr
    out = json.loads(p.stdout)
    assert out["due"][0]["blocker_id"] == "b1" and out["re_escalation_hours"] == 24


def test_wrapper_execs_script():
    text = WRAPPER.read_text(encoding="utf-8")
    assert "_paths.sh" in text and 'exec python3 "$CORE_ROOT/scripts/blocker-escalation-due.py"' in text
