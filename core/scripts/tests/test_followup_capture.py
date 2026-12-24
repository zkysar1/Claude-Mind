"""followup-capture: /create-aspiration's from-followup fast path, by script.

Pins the derived fields (word-boundary title and motivation cuts, the source-goal
line, category order, origin_signal order and its ALLOWED_PREFIXES check), the
aspiration JSON (no id, goals [], no category, supply_evidence only when passed)
and the fixed seed goal under the minted id, the three writes in order with the
minted id read back, a refusal stopping before the seed goal, a seed-goal
failure naming --asp-id, --asp-id filing the seed goal alone, overrides passed
through, --dry-run, and the skill wiring. No daemon.
"""

import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
REPO = SCRIPTS.parent.parent
_spec = importlib.util.spec_from_file_location("fuc", SCRIPTS / "followup-capture.py")
fuc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fuc)

TEXT = ("The retry counter resets on every reconnect, so backoff never grows past the first "
        "step. Seen on three boxes today.")


def test_derive():
    f = fuc.derive(TEXT)
    assert f["title"] == "Follow-up: The retry counter resets on every reconnect, so backoff"
    assert len(f["title"]) <= len("Follow-up: ") + 60
    assert f["motivation"] == ("The retry counter resets on every reconnect, so backoff never "
                               "grows past the first step.")
    assert f["description"] == TEXT and f["category"] == "uncategorized"
    assert f["origin_signal"] == "user_directive"
    g = fuc.derive(TEXT, "g-1-01", None, None, "framework")
    assert g["description"].startswith("Source goal: g-1-01\n\n") and g["category"] == "framework"
    assert g["origin_signal"] == "idea:g-1-01"
    h = fuc.derive(TEXT, "g-1-01", "chosen", "successor:asp-9", "framework")
    assert h["category"] == "chosen" and h["origin_signal"] == "successor:asp-9"
    assert fuc.cut_words("x" * 300, 200) == "x" * 200
    with pytest.raises(ValueError, match="ALLOWED_PREFIXES"):
        fuc.derive(TEXT, origin_signal="made_up:1")
    with pytest.raises(ValueError, match="empty"):
        fuc.derive("   ")


def test_json_shapes():
    f = fuc.derive(TEXT)
    asp = fuc.aspiration_json(f)
    assert "id" not in asp and asp["goals"] == [] and "category" not in asp
    assert asp["source"] == "followup-capture" and "supply_evidence" not in asp
    assert fuc.aspiration_json(f, {"k": 1})["supply_evidence"] == {"k": 1}
    seed = fuc.seed_goal_json("asp-7", "framework")
    assert seed["origin_signal"] == "parent_aspiration:asp-7" and "id" not in seed
    assert seed["category"] == "framework" and len(seed["verification"]["outcomes"]) == 2


# What the two add wrappers print: the record they filed. Without one in the daemon's answer, its ack.
RECORDS = {"aspirations-add.sh": {"title": "Follow-up: x", "goals": [], "id": "asp-42"},
           "aspirations-add-goal.sh": {"title": fuc.SEED_TITLE, "status": "pending", "id": "g-42-01"}}
ACKS = {"aspirations-add.sh": {"ok": True, "aspiration_id": "asp-42", "id_allocated": True},
        "aspirations-add-goal.sh": {"ok": True, "goal_id": "g-42-01"}}


def _fake(monkeypatch, fail=None, answers=RECORDS):
    calls = []

    def run(script, *args, stdin=None):
        calls.append((script, args, json.loads(stdin) if stdin else None))
        if script == fail:
            return SimpleNamespace(returncode=1, stdout="", stderr="duplicate title")
        out = {**answers, "aspirations-query.sh": [{"id": "g-1-01", "status": "pending", "category": "ops"}]}
        return SimpleNamespace(returncode=0, stdout=json.dumps(out.get(script, {})), stderr="")
    monkeypatch.setattr(fuc, "_run", run)
    return calls


@pytest.mark.parametrize("answers", [RECORDS, ACKS], ids=["record", "ack"])
def test_files_in_order(monkeypatch, capsys, answers):
    calls = _fake(monkeypatch, answers=answers)
    assert fuc.main(["--text", TEXT, "--source-goal", "g-1-01", "--override-duplication", "why"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert [c[0] for c in calls] == ["aspirations-query.sh", "aspirations-add.sh",
                                     "aspirations-add-goal.sh", "evolution-log-append.sh"]
    assert calls[1][1] == ("--override-duplication", "why")
    assert calls[2][1] == ("asp-42", "--source", "world", "--override-duplication", fuc.SEED_OVERRIDE)
    assert calls[2][2]["origin_signal"] == "parent_aspiration:asp-42" and calls[2][2]["category"] == "ops"
    assert calls[3][2]["details"].startswith("asp-42: Follow-up: ")
    assert out["aspiration_id"] == "asp-42" and out["goal_id"] == "g-42-01"
    assert out["notify_subject"].startswith("New follow-up: ") and "asp-42" in out["notify_message"]


def test_refusals_and_resume(monkeypatch, capsys):
    calls = _fake(monkeypatch, fail="aspirations-add.sh")
    assert fuc.main(["--text", TEXT, "--category", "c"]) == 1
    assert "duplicate title" in json.loads(capsys.readouterr().out)["error"]
    assert [c[0] for c in calls] == ["aspirations-add.sh"]
    _fake(monkeypatch, fail="aspirations-add-goal.sh")
    assert fuc.main(["--text", TEXT, "--category", "c"]) == 1
    assert "--asp-id asp-42" in json.loads(capsys.readouterr().out)["error"]
    calls = _fake(monkeypatch)
    assert fuc.main(["--text", TEXT, "--category", "c", "--asp-id", "asp-42"]) == 0
    assert [c[0] for c in calls] == ["aspirations-add-goal.sh", "evolution-log-append.sh"]
    capsys.readouterr()
    assert fuc.main(["--text", TEXT, "--source-goal", "not a goal"]) == 2


def test_dry_run_writes_nothing(monkeypatch, capsys):
    calls = _fake(monkeypatch)
    assert fuc.main(["--text", TEXT, "--category", "c", "--dry-run"]) == 0
    assert calls == [] and json.loads(capsys.readouterr().out)["aspiration"]["goals"] == []


def test_skill_calls_script():
    text = (REPO / ".claude/skills/create-aspiration/SKILL.md").read_text(encoding="utf-8")
    assert "followup-capture.sh --text-file" in text and "--asp-id" in text
    assert '"source": "followup-capture"' not in text
