"""A Body's own cue wakes its park ().

A supply-gap park answers `park-due` from the clock alone, so a background watcher
that found what the Body waits for opened a turn that could not act until the next
full re-poll. The watcher now records its cue (`cue-fired`) and park-due answers
DUE once for it. Controls: a park with no cue stays time-only, a cue is spent by
the re-poll it opens, and an unreadable signal leaves the schedule standing.
"""
from __future__ import annotations

import datetime as dt
import importlib.util
import json
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))

SID = "worker-sid-0001"
AGENT = "alpha"
FMT = "%Y-%m-%dT%H:%M:%S"


def _load():
    spec = importlib.util.spec_from_file_location("body_manifest", SCRIPTS / "body-manifest.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


bm = _load()


def _worker(tmp_path: Path) -> Path:
    adir = tmp_path / "agents" / AGENT
    (adir / "session").mkdir(parents=True)
    (adir / "session" / "running-session-id").write_text("reducer-sid-9\n", encoding="utf-8")
    (adir / "session" / "working-memory.yaml").write_bytes(b"slot: x\n")
    bm.write_manifest(SID, AGENT, project_root=tmp_path, role="worker")
    return tmp_path


def _park(pr: Path) -> str:
    """Phase 1's park: no cause, so a supply-gap park (the meta tier reads ready)."""
    return bm.park_body(SID, AGENT, project_root=pr)


def _session(pr: Path) -> Path:
    return bm._agent_paths(AGENT, SID, pr)[1]


def _stamp(delta_s: float = 0) -> str:
    return (dt.datetime.now() + dt.timedelta(seconds=delta_s)).strftime(FMT)


def _write_cue(pr: Path, body: str) -> None:
    (_session(pr) / bm.CUE_SIGNAL_FILENAME).write_text(body, encoding="utf-8")


def _due(pr: Path):
    return bm.park_due(SID, AGENT, project_root=pr)


@pytest.fixture(autouse=True)
def _meta_ready(monkeypatch):
    # A supply-gap park records no cause only while the meta tier is ready.
    monkeypatch.setattr(bm, "_meta_tier_ready", lambda: True)


def test_a_supply_gap_park_with_no_cue_stays_time_only(tmp_path):
    pr = _worker(tmp_path)
    assert _park(pr) == "parked"
    assert "park_cause" not in bm.read_manifest(SID, AGENT, project_root=pr)
    due, remaining = _due(pr)
    assert due is False and remaining > 0


def test_a_cue_makes_a_supply_gap_park_due(tmp_path):
    pr = _worker(tmp_path)
    _park(pr)
    assert bm.cue_fired(SID, AGENT, "a post named this goal", project_root=pr) == "signalled"
    assert _due(pr) == (True, 0)
    signal = json.loads((_session(pr) / bm.CUE_SIGNAL_FILENAME).read_text(encoding="utf-8"))
    assert signal["what"] == "a post named this goal" and signal["pid"]


def test_a_cue_fired_before_the_park_still_counts(tmp_path):
    """The window between the walk that found nothing and the park."""
    pr = _worker(tmp_path)
    _write_cue(pr, json.dumps({"at": _stamp(-60)}))
    _park(pr)
    assert _due(pr) == (True, 0)


def test_the_re_poll_it_opens_spends_the_cue(tmp_path):
    pr = _worker(tmp_path)
    _park(pr)
    bm.cue_fired(SID, AGENT, project_root=pr)
    assert bm.open_repoll(SID, AGENT, project_root=pr) is True
    assert _park(pr) == "already-parked"
    assert _due(pr)[0] is False


def test_a_later_cue_counts_after_an_earlier_one_was_spent(tmp_path):
    pr = _worker(tmp_path)
    _park(pr)
    bm.open_repoll(SID, AGENT, project_root=pr)
    _park(pr)
    _write_cue(pr, json.dumps({"at": _stamp(5)}))
    assert _due(pr) == (True, 0)


def test_a_resume_deletes_the_cue(tmp_path):
    pr = _worker(tmp_path)
    _park(pr)
    bm.cue_fired(SID, AGENT, project_root=pr)
    assert bm.resume_body(SID, AGENT, project_root=pr) == "resumed"
    assert not (_session(pr) / bm.CUE_SIGNAL_FILENAME).exists()


@pytest.mark.parametrize("body", ["", "not json", "[1, 2]", '{"at": "yesterday"}',
                                  '{"at": null}', "{}"])
def test_an_unreadable_cue_falls_back_to_the_schedule(tmp_path, body):
    pr = _worker(tmp_path)
    _park(pr)
    _write_cue(pr, body)
    assert _due(pr)[0] is False


def test_cli_cue_fired_opens_the_park_due_it_names(tmp_path, monkeypatch, capsys):
    pr = _worker(tmp_path)
    _park(pr)
    monkeypatch.setattr(bm, "_project_root", lambda: pr)
    assert bm.main(["park-due", "--sid", SID, "--agent", AGENT]) == 1
    capsys.readouterr()
    assert bm.main(["cue-fired", "--sid", SID, "--agent", AGENT, "--what", "x"]) == 0
    assert capsys.readouterr().out.strip() == "signalled: park-due now answers due"
    assert bm.main(["park-due", "--sid", SID, "--agent", AGENT]) == 0
    assert "due" in capsys.readouterr().out.split()


def test_cli_cue_fired_on_a_body_with_no_forked_wm_writes_nothing(tmp_path, monkeypatch, capsys):
    pr = _worker(tmp_path)
    (_session(pr) / "working-memory.yaml").unlink()
    monkeypatch.setattr(bm, "_project_root", lambda: pr)
    assert bm.main(["cue-fired", "--sid", SID, "--agent", AGENT]) == 1
    assert "nothing written" in capsys.readouterr().out
    assert not (_session(pr) / bm.CUE_SIGNAL_FILENAME).exists()
