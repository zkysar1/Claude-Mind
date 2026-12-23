"""Tests for velocity-window.py: the newest improvement-velocity entries,
summarised for aspirations-evolve Step 0.7 and /boot.

Pins:
  1. the window is the store's last N entries in store order (the order
     meta-impk compute and the stored rolling_averages use), oldest first
  2. the window mean, and the stored rolling_averages passed through
  3. means split by active_meta_changes, plus entries under none
  4. a non-numeric learning_value is shown, left out of every mean, counted
  5. dates that go backwards inside the window are counted
  6. an absent store is status "absent" (exit 0); NUL bytes, bad YAML or a
     wrong shape exit 2 with the window UNMEASURED
  7. --last bounds the window; --last 0 keeps nothing; negative is refused
  8. the wrapper, and the evolve and boot steps call it instead of reading the store

Loaded by file path because the module name carries hyphens.
"""
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

_SCRIPTS = Path(__file__).resolve().parents[1]
_SCRIPT = _SCRIPTS / "velocity-window.py"
_spec = importlib.util.spec_from_file_location("velocity_window", _SCRIPT)
vw = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(vw)

_SKILLS = _SCRIPTS.parents[1] / ".claude" / "skills"


def _entry(i, lv=0.5, mcs=None, date=None):
    e = {"goal_id": "g-1-%02d" % i, "date": date or "2026-12-10T10:%02d:00" % i,
         "learning_value": lv}
    if mcs:
        e["active_meta_changes"] = mcs
    return e


def _store(tmp_path, entries, ra=None):
    p = tmp_path / "improvement-velocity.yaml"
    data = {"entries": entries}
    if ra is not None:
        data["rolling_averages"] = ra
    p.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return p


def _run(*args):
    env = {**os.environ, "MIND_AGENT": "t", "MIND_AGENT": "t"}
    return subprocess.run([sys.executable, str(_SCRIPT), *args],
                          capture_output=True, text=True, env=env)


# --- 1. store order ----------------------------------------------------------

def test_window_is_the_last_n_in_store_order(tmp_path):
    p = _store(tmp_path, [_entry(i) for i in range(1, 8)])
    rep = vw.build(p, 3)
    assert [e["goal_id"] for e in rep["entries"]] == ["g-1-05", "g-1-06", "g-1-07"]
    assert rep["total_entries"] == 7 and rep["in_window"] == 3
    assert (rep["window_start"], rep["window_end"]) == ("2026-12-10T10:05:00",
                                                        "2026-12-10T10:07:00")


# --- 2. means ----------------------------------------------------------------

def test_window_mean_and_stored_rolling_averages(tmp_path):
    p = _store(tmp_path, [_entry(1, 0.9), _entry(2, 0.2), _entry(3, 0.4), _entry(4, 0.6)],
               ra={"window_5": 0.0, "window_10": 0.31})
    rep = vw.build(p, 3)
    assert rep["window_mean"] == pytest.approx(0.4)
    assert rep["stored_rolling_averages"] == {"window_5": 0.0, "window_10": 0.31}


# --- 3. segments by meta change ----------------------------------------------

def test_means_split_by_active_meta_change(tmp_path):
    p = _store(tmp_path, [
        _entry(1, 0.2),
        _entry(2, 0.8, ["mc-7"]),
        _entry(3, 0.6, ["mc-7", "mc-9"]),
        _entry(4, 0.4, ["mc-9", "mc-9"]),
    ])
    rep = vw.build(p, 4)
    assert rep["by_meta_change"] == {"mc-7": {"count": 2, "mean": 0.7},
                                     "mc-9": {"count": 2, "mean": 0.5}}
    assert rep["without_meta_change"] == {"count": 1, "mean": 0.2}


# --- 4. non-numeric values ---------------------------------------------------

def test_non_numeric_value_is_shown_not_averaged(tmp_path):
    p = _store(tmp_path, [_entry(1, 0.4), _entry(2, "high"), _entry(3, True),
                          _entry(4, 0.6)])
    rep = vw.build(p, 4)
    assert rep["in_window"] == 4 and rep["non_numeric"] == 2
    assert rep["window_mean"] == pytest.approx(0.5)
    assert "2 non-numeric learning_value" in vw.render(rep)


def test_entry_that_is_not_a_mapping_is_counted(tmp_path):
    p = _store(tmp_path, [_entry(1, 0.4), "garbage"])
    rep = vw.build(p, 2)
    assert rep["not_mapping"] == 1 and rep["in_window"] == 1


# --- 5. dates out of order ---------------------------------------------------

def test_backwards_dates_are_counted(tmp_path):
    p = _store(tmp_path, [_entry(1, date="2026-12-10T10:00:00"),
                          _entry(2, date="2026-12-09T10:00:00"),
                          _entry(3, date="2026-12-11T10:00:00")])
    rep = vw.build(p, 3)
    assert rep["dates_backwards"] == 1
    assert "1 dates go backwards" in vw.render(rep)


# --- 6. absent and unreadable stores ------------------------------------------

def test_absent_store_is_status_absent_exit_0(tmp_path):
    r = _run("--path", str(tmp_path / "nope.yaml"), "--json")
    assert r.returncode == 0
    rep = json.loads(r.stdout)
    assert rep["status"] == "absent" and rep["in_window"] == 0 and rep["window_mean"] is None


@pytest.mark.parametrize("text", [
    "entries:\n  - goal_id: g\x00\x00\n",
    "entries: [unclosed\n",
    "- just\n- a list\n",
    "entries: notalist\n",
])
def test_unreadable_store_exits_2_unmeasured(tmp_path, text):
    p = tmp_path / "improvement-velocity.yaml"
    p.write_text(text, encoding="utf-8")
    r = _run("--path", str(p))
    assert r.returncode == 2
    assert "window UNMEASURED" in r.stderr and r.stdout == ""


def test_unconfigured_meta_root_exits_2(monkeypatch, capsys):
    fake = type(sys)("_paths")
    fake.META_DIR = None
    monkeypatch.setitem(sys.modules, "_paths", fake)
    assert vw.main([]) == 2
    assert "no meta path configured" in capsys.readouterr().err


# --- 7. --last bounds ----------------------------------------------------------

def test_last_zero_keeps_nothing_and_negative_is_refused(tmp_path):
    p = _store(tmp_path, [_entry(1), _entry(2)])
    assert vw.build(p, 0)["in_window"] == 0
    r = _run("--path", str(p), "--last", "-1")
    assert r.returncode != 0 and "--last" in r.stderr


def test_text_render_lists_the_window(tmp_path):
    p = _store(tmp_path, [_entry(1, 0.2), _entry(2, 0.8, ["mc-7"])])
    r = _run("--path", str(p), "--last", "2")
    assert r.returncode == 0
    out = r.stdout
    assert out.startswith("velocity window: last 2 of 2 entries")
    assert "under mc-7: 1, mean 0.8000" in out
    assert "under no meta change: 1, mean 0.2000" in out
    assert "g-1-02 0.8 [mc-7]" in out


# --- 8. wiring -------------------------------------------------------------------

def test_wrapper_and_skill_calls():
    sh = _SCRIPTS / "velocity-window.sh"
    assert os.access(sh, os.X_OK)
    assert 'exec python3 "$CORE_ROOT/scripts/velocity-window.py"' in sh.read_text()
    evolve = (_SKILLS / "aspirations-evolve" / "SKILL.md").read_text(encoding="utf-8")
    boot = (_SKILLS / "boot" / "SKILL.md").read_text(encoding="utf-8")
    assert "velocity-window.sh --last 20 --json" in evolve
    assert "velocity-window.sh --last 5" in boot
    for text in (evolve, boot):
        assert "meta-read.sh improvement-velocity.yaml" not in text
