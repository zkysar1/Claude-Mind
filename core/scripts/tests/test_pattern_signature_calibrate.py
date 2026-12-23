"""pattern-signature-calibrate.py: aspirations-evolve's calibration rules in one call.

Pins the three rules, the last_matched gate on tighten and stale, the strict
`> 10` session threshold, the unmeasurable-age path, and that an unreadable
store exits 2 with nothing on stdout (a read failure must never print as zero
flags).
"""
from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

CORE_SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(CORE_SCRIPTS))

_spec = importlib.util.spec_from_file_location(
    "pattern_signature_calibrate", CORE_SCRIPTS / "pattern-signature-calibrate.py")
psc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(psc)


def sig(sid, confirmed, total, accuracy, *, last_matched="2026-08-01", status="active",
        validation_status="calibrating", created_session=None):
    rec = {"id": sid, "name": f"name {sid}", "status": status,
           "validation_status": validation_status, "last_matched": last_matched,
           "outcome_stats": {"confirmed": confirmed, "total": total, "accuracy": accuracy}}
    if created_session is not None:
        rec["created_session"] = created_session
    return rec


def ids(rows):
    return [r["id"] for r in rows]


def test_tighten_needs_low_accuracy_enough_samples_and_a_match():
    res = psc.calibrate([
        sig("sig-1", 1, 3, 0.33),
        sig("sig-2", 1, 2, 0.5),                     # too few samples
        sig("sig-3", 4, 5, 0.80),                    # boundary: 0.80 is not < 0.80
        sig("sig-4", 1, 4, 0.25, last_matched=None),  # never measured
    ], 50)
    assert ids(res["tighten"]) == ["sig-1"]
    assert res["skipped_unmatched"] == 1


def test_stale_uses_created_session_with_a_strict_threshold():
    res = psc.calibrate([
        sig("sig-1", 0, 0, 0.0, created_session=39),   # 11 sessions: stale
        sig("sig-2", 0, 0, 0.0, created_session=40),   # exactly 10: not stale
        sig("sig-3", 0, 0, 0.0),                       # no created_session
        sig("sig-4", 0, 0, 0.0, created_session=1, last_matched=None),
    ], 50)
    assert ids(res["stale"]) == ["sig-1"]
    assert res["stale"][0]["sessions_since_creation"] == 11
    assert res["stale_unmeasured"] == ["sig-3"]
    assert res["skipped_unmatched"] == 1


def test_stale_is_unmeasured_when_session_count_is_unreadable():
    res = psc.calibrate([sig("sig-1", 0, 0, 0.0, created_session=1)], None)
    assert res["stale"] == [] and res["stale_unmeasured"] == ["sig-1"]


def test_graduate_skips_already_validated_and_ignores_last_matched():
    res = psc.calibrate([
        sig("sig-1", 5, 5, 1.0, last_matched=None),
        sig("sig-2", 9, 10, 0.9, validation_status="validated"),
        sig("sig-3", 4, 4, 1.0),
        sig("sig-4", 9, 10, 0.89),
    ], 50)
    assert ids(res["graduate"]) == ["sig-1"]


def test_inactive_and_incomplete_records():
    res = psc.calibrate([
        sig("sig-1", 1, 3, 0.33, status="retired"),
        {"id": "sig-2", "status": "active", "outcome_stats": {"total": 3}},
        {"id": "sig-3", "status": "active", "outcome_stats": {"confirmed": True, "total": 3, "accuracy": 0.1}},
        "not a record",
    ], 50)
    assert res["active"] == 2
    assert res["schema_missing"] == ["sig-2", "sig-3"]
    assert res["tighten"] == []


def test_render_names_each_group_and_the_history_check():
    res = psc.calibrate([sig("sig-1", 1, 3, 0.33), sig("sig-2", 0, 0, 0.0)], 7)
    text = psc.render(res)
    assert "TIGHTEN" in text and "sig-1" in text
    assert "age unmeasurable" in text and "sig-2" in text
    assert "guard-4715" in text


def test_render_with_nothing_flagged_has_no_history_line():
    text = psc.render(psc.calibrate([sig("sig-1", 2, 2, 1.0)], 7))
    assert "TIGHTEN (accuracy < 0.80, total >= 3): 0" in text
    assert "guard-4715" not in text


def _cli(*args):
    return subprocess.run([sys.executable, str(CORE_SCRIPTS / "pattern-signature-calibrate.py"), *args],
                          capture_output=True, text=True)


def test_cli_json_from_an_input_file(tmp_path):
    f = tmp_path / "sigs.json"
    f.write_text(json.dumps([sig("sig-1", 1, 3, 0.33), sig("sig-2", 6, 6, 1.0)]))
    cp = _cli("--input", str(f), "--session-count", "20", "--json")
    assert cp.returncode == 0, cp.stderr
    out = json.loads(cp.stdout)
    assert ids(out["tighten"]) == ["sig-1"] and ids(out["graduate"]) == ["sig-2"]
    assert out["session_count"] == 20


def test_cli_unreadable_input_exits_2_with_empty_stdout(tmp_path):
    cp = _cli("--input", str(tmp_path / "missing.json"), "--session-count", "1")
    assert cp.returncode == 2 and cp.stdout == ""
    assert "cannot read signatures" in cp.stderr


def test_cli_non_list_input_exits_2(tmp_path):
    f = tmp_path / "sigs.json"
    f.write_text(json.dumps({"id": "sig-1"}))
    cp = _cli("--input", str(f), "--session-count", "1")
    assert cp.returncode == 2 and cp.stdout == ""


def test_live_read_failure_exits_2(monkeypatch, capsys):
    def boom(name, *argv):
        raise psc.ReadError(f"{name} rc=1: daemon down")
    monkeypatch.setattr(psc, "_run_wrapper", boom)
    assert psc.main(["--session-count", "3"]) == 2
    captured = capsys.readouterr()
    assert captured.out == "" and "daemon down" in captured.err


def test_live_path_reads_both_wrappers(monkeypatch, capsys):
    calls = []

    def fake(name, *argv):
        calls.append((name, argv))
        if name == "pattern-signatures-read.sh":
            return json.dumps([sig("sig-1", 0, 0, 0.0, created_session=1)])
        return json.dumps({"session_count": 30})
    monkeypatch.setattr(psc, "_run_wrapper", fake)
    assert psc.main(["--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert ids(out["stale"]) == ["sig-1"]
    assert calls == [("pattern-signatures-read.sh", ("--active",)), ("aspirations-read.sh", ("--meta",))]
