"""Tests for displaced-id-ratchet.py (): metric, verdicts, cache behaviour."""
import importlib.util
import json
import os
import pathlib
import sys
import time

_SCRIPT = pathlib.Path(__file__).resolve().parents[1] / "displaced-id-ratchet.py"


def _load(tmp_path, monkeypatch):
    monkeypatch.setenv("DISPLACED_ID_CACHE_DIR", str(tmp_path))
    spec = importlib.util.spec_from_file_location("displaced_id_ratchet_t", _SCRIPT)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def _reading(unrelated, dangling_olds=(), control=7):
    ev = [{"cls": "DANGLING", "old": o} for o in dangling_olds]
    ev.append({"cls": "UNRELATED", "old": "guard-9"})
    return {"control_hits": control, "events": ev,
            "citations_by_cls": {"UNRELATED": unrelated, "DANGLING": len(dangling_olds)}}


def test_known_lost_dangling_is_not_drift(tmp_path, monkeypatch):
    m = _load(tmp_path, monkeypatch)
    cur = m.measure(_reading(100, ["guard-1674", "guard-1861", "guard-1861"]))
    assert cur["total"] == 100
    assert cur["breakdown"]["known_lost_dangling"] == 2
    assert cur["new_dangling_ids"] == []


def test_new_dangling_id_adds_to_drift(tmp_path, monkeypatch):
    m = _load(tmp_path, monkeypatch)
    cur = m.measure(_reading(100, ["guard-1674", "guard-4242"]))
    assert cur["total"] == 101
    assert cur["new_dangling_ids"] == ["guard-4242"]


def test_verdicts_never_raise_the_baseline(tmp_path, monkeypatch):
    m = _load(tmp_path, monkeypatch)
    assert m.verdict_for(None, 50) == ("seeded", 50)
    assert m.verdict_for(50, 51) == ("regressed", 50)
    assert m.verdict_for(50, 49) == ("ratcheted", 49)
    assert m.verdict_for(50, 50) == ("stable", 50)


def test_no_cache_reads_skipped_and_starts_one_refresh(tmp_path, monkeypatch, capsys):
    m = _load(tmp_path, monkeypatch)
    started = []
    monkeypatch.setattr(m, "start_refresh", lambda *a, **k: started.append(1) or True)
    monkeypatch.setattr(sys, "argv", ["x", "--dry-run"])
    assert m.main() == 0
    out = capsys.readouterr().out
    assert "SKIPPED" in out and started == [1]


def test_stale_cache_still_reports_and_refreshes(tmp_path, monkeypatch, capsys):
    m = _load(tmp_path, monkeypatch)
    m.CACHE.write_text(json.dumps(_reading(10)))
    old = time.time() - 30 * 3600
    os.utime(m.CACHE, (old, old))
    started = []
    monkeypatch.setattr(m, "start_refresh", lambda *a, **k: started.append(1) or True)
    monkeypatch.setattr(sys, "argv", ["x", "--dry-run"])
    assert m.main() == 0
    out = capsys.readouterr().out
    assert "drift 10" in out and "refresh started" in out and started == [1]


def test_fresh_cache_starts_no_refresh(tmp_path, monkeypatch, capsys):
    m = _load(tmp_path, monkeypatch)
    m.CACHE.write_text(json.dumps(_reading(10)))
    started = []
    monkeypatch.setattr(m, "start_refresh", lambda *a, **k: started.append(1) or True)
    monkeypatch.setattr(sys, "argv", ["x", "--dry-run"])
    assert m.main() == 0
    assert started == []


def test_zero_control_reading_is_an_error_not_a_clean(tmp_path, monkeypatch, capsys):
    m = _load(tmp_path, monkeypatch)
    m.CACHE.write_text(json.dumps(_reading(0, control=0)))
    monkeypatch.setattr(m, "start_refresh", lambda *a, **k: False)
    monkeypatch.setattr(sys, "argv", ["x", "--dry-run"])
    assert m.main() == 2
    assert "ERROR" in capsys.readouterr().out


def test_live_lock_blocks_a_second_refresh(tmp_path, monkeypatch):
    m = _load(tmp_path, monkeypatch)
    m.LOCK.write_text("1")
    assert m.start_refresh(m.CACHE, m.LOCK) is False
