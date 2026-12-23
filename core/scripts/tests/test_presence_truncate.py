"""Tests for presence-truncate.py (aspirations-consolidate Step 5.5). Temp files only."""
import importlib.util
import json
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("pt", HERE.parent / "presence-truncate.py")
pt = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pt)


def write(path, n):
    path.write_text("".join(json.dumps({"i": i}) + "\n" for i in range(n)), encoding="utf-8")


def lines(path):
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]


def test_keeps_the_last_n_and_reports_counts(tmp_path):
    write(tmp_path / "alpha.jsonl", 12)
    write(tmp_path / "bravo.jsonl", 3)
    res = pt.truncate_all(tmp_path, keep=5)
    assert res["failed"] == [] and res["keep"] == 5
    a, b = res["files"]
    assert (a["before"], a["after"], a["truncated"]) == (12, 5, True)
    assert (b["before"], b["after"], b["truncated"]) == (3, 3, False)
    assert [r["i"] for r in lines(tmp_path / "alpha.jsonl")] == [7, 8, 9, 10, 11]
    assert len(lines(tmp_path / "bravo.jsonl")) == 3


def test_missing_or_empty_directory_does_nothing(tmp_path):
    assert pt.truncate_all(tmp_path / "nope")["files"] == []
    assert pt.truncate_all(tmp_path)["files"] == []


def test_a_failed_file_is_named_and_the_rest_still_run(tmp_path, capsys):
    write(tmp_path / "alpha.jsonl", 4)
    write(tmp_path / "bravo.jsonl", 4)

    def modify(path, fn):
        if path.name == "alpha.jsonl":
            raise OSError("lock held")
        recs = fn(lines(path))
        return recs

    res = pt.truncate_all(tmp_path, keep=2, modify=modify)
    assert [f["path"].endswith("alpha.jsonl") for f in res["failed"]] == [True]
    assert "OSError: lock held" in res["failed"][0]["error"]
    assert res["files"][0]["after"] == 2
    assert "presence truncation FAILED" in capsys.readouterr().err


def test_main_exit_codes(tmp_path, monkeypatch, capsys):
    write(tmp_path / "alpha.jsonl", 3)
    assert pt.main(["--dir", str(tmp_path), "--keep", "2"]) == 0
    assert json.loads(capsys.readouterr().out)["files"][0]["after"] == 2
    monkeypatch.setattr(pt, "truncate_all", lambda d, k: {"keep": k, "files": [], "failed": [{"path": "x", "error": "e"}]})
    assert pt.main(["--dir", str(tmp_path)]) == 1


def test_bad_keep_is_refused(tmp_path):
    with pytest.raises(ValueError):
        pt.truncate_all(tmp_path, keep=0)
    assert pt.main(["--dir", str(tmp_path), "--keep", "0"]) == 1
