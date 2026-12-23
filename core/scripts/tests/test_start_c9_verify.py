"""Tests for start-c9-verify.py (/start Phase C post-init check). Injected reader, temp audit file."""
import importlib.util
import json
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("c9", HERE.parent / "start-c9-verify.py")
c9 = importlib.util.module_from_spec(spec)
spec.loader.exec_module(c9)


def reader(ids=(), rc=0, wrap=False):
    rows = [{"id": i} for i in ids]
    return lambda agent: (rc, json.dumps({"aspirations": rows} if wrap else rows), "boom")


def test_skip_detected_warns_and_writes_one_row(tmp_path):
    audit = tmp_path / "audit-reports" / "start-c9-skip-detections.jsonl"
    res = c9.verify("alpha", True, "autonomous", run=reader(["asp-001", "asp-003"]), audit=audit,
                    now=datetime(2026, 12, 19, 9, 0, 0))
    assert res["verdict"] == "skip_detected" and res["nonboot"] == 0 and res["audit_row_written"]
    assert res["line"].endswith("NOW before the C9.9 runner claim.")
    assert json.loads(audit.read_text()) == {"agent": "alpha", "detected_at": "2026-12-19T09:00:00",
                                             "c3_extracted": True, "nonboot_count": 0,
                                             "reason": "rb-797 silent-skip", "mode": "autonomous"}


def test_assistant_mode_names_c11(tmp_path):
    res = c9.verify("alpha", True, "assistant", run=reader([]), audit=tmp_path / "a.jsonl")
    assert res["line"].endswith("NOW before C11.")


def test_ok_and_not_needed_write_nothing(tmp_path):
    audit = tmp_path / "a.jsonl"
    ok = c9.verify("alpha", True, "assistant", run=reader(["asp-001", "asp-007"], wrap=True), audit=audit)
    assert ok["verdict"] == "ok" and ok["nonboot"] == 1
    assert ok["line"].startswith("Post-init verification: 1 non-bootstrap aspiration(s) present")
    nn = c9.verify("alpha", False, "assistant", run=reader([]), audit=audit)
    assert nn["verdict"] == "not_needed" and not audit.exists()


def test_failed_read_is_never_a_zero(tmp_path):
    audit = tmp_path / "a.jsonl"
    res = c9.verify("alpha", True, "assistant", run=reader(rc=1), audit=audit)
    assert res["verdict"] == "read_failed" and res["nonboot"] is None and not audit.exists()
    assert "not 0" in res["line"]


def test_main_exit_codes(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(c9, "_run", reader([]))
    monkeypatch.setattr(c9, "audit_path", lambda: tmp_path / "a.jsonl")
    assert c9.main(["--agent", "a", "--c3-extracted", "yes", "--mode", "assistant"]) == 3
    assert c9.main(["--agent", "a", "--c3-extracted", "no", "--mode", "assistant"]) == 0
    monkeypatch.setattr(c9, "_run", reader(rc=1))
    assert c9.main(["--agent", "a", "--c3-extracted", "yes", "--mode", "autonomous", "--json"]) == 2
    assert json.loads(capsys.readouterr().out.split("\n", 2)[-1])["verdict"] == "read_failed"
