"""aspirations-evict-completed.py --apply refuses an age below aspirations_eviction.age_days.

Pure unit test: the write is stubbed. No S3, no daemon."""
import importlib.util
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]  # core/scripts
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import _fileops  # noqa: E402

_spec = importlib.util.spec_from_file_location("evict_age_floor", str(SCRIPTS / "aspirations-evict-completed.py"))
_evict = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_evict)

FLOOR = _evict._age_floor()


@pytest.fixture
def run(tmp_path, monkeypatch):
    """run(*argv) -> (exit code, writes so far)"""
    closed = (datetime.now() - timedelta(days=100)).strftime("%Y-%m-%dT%H:%M:%S")
    asp = {"id": "asp-1", "status": "active",
           "goals": [{"id": "g-1-1", "status": "completed", "completed_at": closed}]}
    (tmp_path / "aspirations.jsonl").write_text(json.dumps(asp) + "\n", encoding="utf-8")
    writes = []
    monkeypatch.setattr(_evict, "WORLD_DIR", tmp_path)
    monkeypatch.setattr(_fileops, "locked_modify_jsonl", lambda path, fn: writes.append(path))

    def go(*argv):
        monkeypatch.setattr(sys, "argv", ["aspirations-evict-completed.py", *argv])
        return _evict.main(), len(writes)
    return go


@pytest.mark.parametrize("age", [0, FLOOR - 1])
def test_apply_below_the_configured_age_is_refused(run, capsys, age):
    assert run("--age-days", str(age), "--apply") == (2, 0)
    assert "REFUSED" in capsys.readouterr().err


@pytest.mark.parametrize("argv", [("--age-days", str(FLOOR)), ()])
def test_apply_at_the_configured_age_or_the_default_writes(run, argv):
    assert run(*argv, "--apply") == (0, 1)


def test_a_dry_run_takes_any_age(run, capsys):
    assert run("--age-days", "0") == (0, 0)
    assert "eligible: 1 goals" in capsys.readouterr().out


def test_a_config_that_cannot_be_read_writes_nothing(run, monkeypatch):
    def broken():
        raise KeyError("aspirations_eviction")
    monkeypatch.setattr(_evict, "_age_floor", broken)
    with pytest.raises(KeyError):
        run("--apply")
