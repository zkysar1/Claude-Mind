"""goal-title-check: the hand check and the false-alarm report (goal-titles.md).

The report is what decides when a rule may refuse, so it is tested against
firings written by the gate's own writer (gates.goal_title.evaluate ->
_gate_log), not against hand-built rows: a fixture shaped by the reader would
let writer and reader agree forever. Hand-built rows are used only for what the
writer cannot produce on demand: rows older than the window.

Run:
    STORAGE_BACKEND=local python -m pytest core/scripts/tests/test_goal_title_check_cli.py
"""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

from _bash_helpers import BASH  # noqa: E402  (never a bare "bash": guard-580)
from gates import goal_title as gt  # noqa: E402

WRAPPER = SCRIPTS_DIR / "goal-title-check.sh"


def _load():
    spec = importlib.util.spec_from_file_location(
        "goal_title_check_cli", SCRIPTS_DIR / "goal-title-check.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _run(*args, meta=None):
    env = dict(os.environ, STORAGE_BACKEND="local", GATE_LOG_ALLOW_PYTEST="1")
    if meta is not None:
        env["MIND_META"] = str(meta)
    return subprocess.run([BASH, str(WRAPPER), *args], capture_output=True,
                          text=True, env=env, timeout=60)


@pytest.fixture
def writer(monkeypatch):
    """The real firing writer, pointed at a tmp meta dir."""
    monkeypatch.setenv("GATE_LOG_ALLOW_PYTEST", "1")
    monkeypatch.setenv("STORAGE_BACKEND", "local")
    monkeypatch.delenv("GATE_FIRINGS_SEGMENTED", raising=False)

    def write(meta, title, site="add-goal", siblings=(), origin=None):
        return gt.evaluate(title, sibling_titles=siblings, site=site, source="world",
                           origin_signal=origin, goal_id="g-001-01", meta_dir=meta)
    return write


def _goal_title_rows(meta):
    import _gate_log
    rows = []
    for p in _gate_log.firings_paths(meta):
        for line in p.read_text(encoding="utf-8").splitlines():
            if line.strip():
                rec = json.loads(line)
                if rec.get("gate_id") == gt.GATE_ID:
                    rows.append(rec)
    return rows


# --- check ----------------------------------------------------------------------

def test_check_clean_title_exits_0():
    r = _run("check", "Add retries to the export upload")
    assert r.returncode == 0, r.stderr
    assert "clean" in r.stdout


def test_check_names_each_broken_rule_once_and_exits_1():
    r = _run("check", "Fix bug in a/export_runner.py where load_rows() drops the header...")
    assert r.returncode == 1, r.stderr
    lines = [ln for ln in r.stdout.splitlines() if ln.startswith("  - ")]
    assert [ln.split()[1] for ln in lines] == ["cut-off", "file-path", "code-name"]
    assert "carries a/export_runner.py;" in r.stdout  # the basename is not repeated
    assert "carries load_rows();" in r.stdout
    assert "Suggested start:" in r.stdout


def test_check_json_carries_the_fix_for_each_finding():
    r = _run("check", "Re: export job failed", "--json")
    assert r.returncode == 1
    doc = json.loads(r.stdout)
    assert [f["rule"] for f in doc["findings"]] == ["verb-first", "pasted-text"]
    assert all(f["fix"] and f["refuses"] is False for f in doc["findings"])


def test_check_logs_no_firing(tmp_path, writer):
    """A hand check is not a write: logging it would pollute the false-alarm count."""
    r = _run("check", "Re: export job failed", meta=tmp_path)
    assert r.returncode == 1
    assert _goal_title_rows(tmp_path) == []
    # Positive control: the same dir receives a firing from the real writer, so
    # the empty read above is a measurement, not a dir nobody can write.
    writer(tmp_path, "Re: export job failed")
    assert len(_goal_title_rows(tmp_path)) == 1


def test_fix_text_is_public_and_formats_the_limits():
    assert "80" in gt.fix("too-long")
    assert "40" in gt.fix("look-alike")
    assert "120" in gt.fix("too-long", {"max_chars": 120})


# --- report ---------------------------------------------------------------------

def test_report_with_no_store_exits_3_and_says_it_is_not_zero(tmp_path):
    r = _run("report", meta=tmp_path)
    assert r.returncode == 3
    assert "not a report of zero firings" in r.stderr


def _old(ts, rules, title):
    return json.dumps({"schema_version": 1, "ts": ts, "gate_id": gt.GATE_ID,
                       "decision": "pass" if rules else "noop",
                       "extra": {"rules": rules, "title": title, "site": "add-goal"}})


def test_report_counts_the_window_from_the_real_writer(tmp_path, writer):
    meta = tmp_path
    writer(meta, "Add retries to the export upload")                     # noop
    writer(meta, "Fix the retry for g-123-45", origin="board:msg-1")    # goal-id
    writer(meta, "Investigate: ALARM: queue depth high", site="update-goal",
           origin="alarm:queue")                                        # pasted-text
    writer(meta, "Fix the export retry bug in the widget importer",
           siblings=["Fix the export retry bug in the widget importer too"])  # look-alike

    now = datetime.now()
    old_day = (now - timedelta(days=30)).date().isoformat()
    # Rows the writer cannot produce: older than the window. One in an old date
    # segment (skipped without reading), one in the legacy file (read, excluded).
    (meta / f"gate-firings-{old_day}.jsonl").write_text(
        _old(f"{old_day}T00:00:00", ["too-long"], "old segment row") + "\n", encoding="utf-8")
    with open(meta / "gate-firings.jsonl", "a", encoding="utf-8") as f:
        f.write(_old((now - timedelta(days=10)).strftime("%Y-%m-%dT%H:%M:%S"),
                     ["too-long"], "old legacy row") + "\n")
        f.write('{"gate_id": "goal-title", "ts": broken\n')                # malformed
        f.write(json.dumps({"ts": now.strftime("%Y-%m-%dT%H:%M:%S"),
                            "gate_id": "another-gate", "decision": "block"}) + "\n")
    # A row still in this box's spool: counted apart, never in the totals.
    import _gate_log
    (meta / _gate_log._SPOOL_NAME).write_text(
        _old(now.strftime("%Y-%m-%dT%H:%M:%S"), ["too-long"], "spooled row") + "\n",
        encoding="utf-8")

    rep = _load().build_report(meta, days=7, samples=5)
    assert rep is not None
    assert rep["checked"] == 4 and rep["fired"] == 3 and rep["fired_pct"] == 75.0
    assert rep["decisions"] == {"noop": 1, "pass": 3}
    assert rep["rules"]["goal-id"]["fired"] == 1
    assert rep["rules"]["pasted-text"]["fired"] == 1
    assert rep["rules"]["look-alike"]["fired"] == 1
    assert rep["rules"]["too-long"]["fired"] == 0  # old and spooled rows excluded
    assert all(v["refuses"] is False for v in rep["rules"].values())  # shipped config
    assert rep["sites"]["update-goal"] == {"checked": 1, "fired": 1, "fired_pct": 100.0}
    assert rep["origins"] == {"board": 1, "alarm": 1, "(none)": 1}
    assert rep["old_segments_skipped"] == 1
    assert rep["malformed_lines"] == 1
    assert rep["spool_pending"] == 1
    assert rep["samples"]["goal-id"][0]["title"] == "Fix the retry for g-123-45"
    assert rep["bytes_read"] > 0 and rep["files_read"] == 1

    r = _run("report", "--days", "7", "--json", meta=meta)
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout)["checked"] == 4
    human = _run("report", meta=meta)
    assert human.returncode == 0
    assert "titles checked: 4   broke a rule: 3 (75.0%)" in human.stdout
    assert "1 more firing(s) wait in this box's spool" in human.stdout


def test_report_with_an_empty_window_says_so(tmp_path):
    with open(tmp_path / "gate-firings.jsonl", "a", encoding="utf-8") as f:
        f.write(_old("2020-01-01T00:00:00", ["too-long"], "ancient row") + "\n")
    r = _run("report", meta=tmp_path)
    assert r.returncode == 0, r.stderr
    assert "no goal-title firings in the window" in r.stdout
