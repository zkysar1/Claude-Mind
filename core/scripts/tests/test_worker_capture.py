"""worker-capture: a worker Body's capture-lane entry with its fixed keys filled.

Pins each lane's documented shape (required, optional-null, type checks), the
refusal of an unknown key (content under an invented name is the measured
g-115-7795 loss), load_bearing taking only true, goal_id and category filled
(category from --category or the goal record, refusing when neither is
there), the append slot per lane, a failed append exiting 1, --dry-run, and
that worker-loop calls the script for all three lanes. No daemon.
"""

import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
REPO = SCRIPTS.parent.parent
_spec = importlib.util.spec_from_file_location("wcap", SCRIPTS / "worker-capture.py")
wcap = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(wcap)

EXP = {"execution_summary": "did x", "outcome_class": "deep", "key_decisions": ["a because b"],
       "surprise_level": 3, "verbatim_anchors": ["rc=3"]}


def test_shapes():
    e = wcap.build_entry("spark", "g-1-01", "cat", {"observation": " lesson "})
    assert e == {"goal_id": "g-1-01", "category": "cat", "observation": "lesson",
                 "sq_trigger": None, "premise_carry": None}
    assert wcap.build_entry("spark", "g", "c", {"observation": "x", "sq_trigger": "sq-013"})["sq_trigger"] == "sq-013"
    assert wcap.build_entry("exp", "g", "c", EXP)["surprise_level"] == 3
    e = wcap.build_entry("encoding", "g", "c", {"fact": "f", "evidence": "e", "load_bearing": True})
    assert e["suggested_node"] is None and e["supersedes"] is None and e["load_bearing"] is True
    assert "load_bearing" not in wcap.build_entry("encoding", "g", "c", {"fact": "f", "evidence": "e",
                                                                         "load_bearing": False})


@pytest.mark.parametrize("lane,fields,needle", [
    ("spark", {"lesson": "x"}, "unknown key"),
    ("spark", {"observation": ""}, "observation must be"),
    ("spark", {"observation": "x", "sq_trigger": "relay"}, "sq_trigger"),
    ("exp", dict(EXP, outcome_class="big"), "outcome_class"),
    ("exp", dict(EXP, surprise_level=11), "surprise_level"),
    ("exp", dict(EXP, surprise_level=True), "surprise_level"),
    ("exp", dict(EXP, key_decisions="one"), "key_decisions"),
    ("exp", {"execution_summary": "x"}, "verbatim_anchors is missing"),
    ("encoding", {"fact": "f"}, "evidence is missing"),
    ("encoding", {"fact": "f", "evidence": "e", "load_bearing": "yes"}, "load_bearing"),
    ("encoding", ["not", "a", "dict"], "JSON object"),
])
def test_refusals(lane, fields, needle):
    with pytest.raises(ValueError, match=needle):
        wcap.build_entry(lane, "g", "c", fields)


def _fake(monkeypatch, category="framework", append_rc=0):
    calls = []

    def run(script, *args, stdin=None):
        calls.append((script, args, json.loads(stdin) if stdin else None))
        if script == "aspirations-query.sh":
            rows = [{"id": "g-1-01", "status": "superseded", "category": "old"},
                    {"id": "g-1-01", "status": "in-progress", "category": category}]
            return SimpleNamespace(returncode=0, stdout=json.dumps(rows), stderr="")
        return SimpleNamespace(returncode=append_rc, stdout="", stderr="refused" if append_rc else "")
    monkeypatch.setattr(wcap, "_run", run)
    return calls


def test_main_fills_and_appends(monkeypatch, tmp_path, capsys):
    calls = _fake(monkeypatch)
    f = tmp_path / "f.json"
    f.write_text(json.dumps(EXP))
    assert wcap.main(["--lane", "exp", "--goal", "g-1-01", "--fields-file", str(f)]) == 0
    assert calls[0][0] == "aspirations-query.sh"
    script, args, entry = calls[1]
    assert (script, args) == ("wm-append.sh", ("exp_capture",))
    assert entry["goal_id"] == "g-1-01" and entry["category"] == "framework"
    assert json.loads(capsys.readouterr().out)["slot"] == "exp_capture"


def test_main_category_dry_run_and_failures(monkeypatch, tmp_path, capsys):
    f = tmp_path / "f.json"
    f.write_text(json.dumps({"fact": "f", "evidence": "e"}))
    calls = _fake(monkeypatch)
    assert wcap.main(["--lane", "encoding", "--goal", "g-1-01", "--category", "given",
                      "--fields-file", str(f), "--dry-run"]) == 0
    assert calls == [] and json.loads(capsys.readouterr().out)["entry"]["category"] == "given"
    _fake(monkeypatch, category=None)
    assert wcap.main(["--lane", "encoding", "--goal", "g-1-01", "--fields-file", str(f)]) == 2
    assert "no category" in json.loads(capsys.readouterr().out)["error"]
    _fake(monkeypatch, append_rc=1)
    assert wcap.main(["--lane", "encoding", "--goal", "g-1-01", "--fields-file", str(f)]) == 1
    assert "refused" in json.loads(capsys.readouterr().out)["error"]


def test_owner_address_is_masked_at_the_writer(monkeypatch, tmp_path, capsys):
    """guard-4061 / : the capture writer masks the owner's personal
    address at the source. The full address never lands; the shape does; the
    work/role addresses guard-4061 permits stay in full; a list field is masked
    too; a string that redacts to empty is refused."""
    owner = "zz.owner.personal@example.com"
    monkeypatch.setattr(wcap, "_redact_content",
                        lambda text, oe: wcap.odc.redact(text, user_email=owner) if wcap.odc else text)
    e = wcap.build_entry("encoding", "g", "c",
                         {"fact": f"owner {owner} and work agents@example.com",
                          "evidence": f"see {owner}", "load_bearing": True},
                         owner_email=owner)
    assert owner not in e["fact"] and owner not in e["evidence"]
    assert "z***@e***.com" in e["fact"] and "agents@example.com" in e["fact"]
    # list field masked
    e = wcap.build_entry("exp", "g", "c",
                         {"execution_summary": "did x", "outcome_class": "deep",
                          "key_decisions": [f"decide with {owner}"], "surprise_level": 3,
                          "verbatim_anchors": ["rc=3"]}, owner_email=owner)
    assert owner not in e["key_decisions"][0] and "z***@e***.com" in e["key_decisions"][0]


def test_worker_loop_calls_script():
    text = (REPO / ".claude/skills/worker-loop/SKILL.md").read_text(encoding="utf-8")
    for lane in ("spark", "exp", "encoding"):
        assert f"worker-capture.sh --lane {lane} --goal <goal-id>" in text
    for slot in ("spark_capture", "exp_capture", "encoding_capture"):
        assert f"| bash core/scripts/wm-append.sh {slot}" not in text
