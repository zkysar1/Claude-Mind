"""Trailing-window cap for evolution-cadence-check.py ().

WHY: the per-session cap (loop_state.evolutions >= max_evolutions_per_session)
is tested BEFORE the cadence in decide(), so a perpetual-loop session gets two
evolution passes and then none, however stale last_evolution_at_time is — the
2026-12-09 starvation: 15 days stale, stamp 2026-11-24T10:17:17, cadence 12h,
cap 2/2 reached, and the log's last evolution_pass row dated 2026-11-24.

THE FIX (zeta's filed decision, g-378-17919): count the cap over a TRAILING 24h
window of evolution PASSES instead of the loop session. window_ages is the list
of ages (hours ago) of THIS agent's recorded passes — the evolution_pass_times
WM slot that loop-state-bump-counters.py --evolution-fired appends to, once per
pass; a pass counts toward the cap only when its age is < window_hours. The cap
is therefore "max_evo passes in the last 24h" — a stale stamp always re-arms,
because the passes that held the cap age out. window_ages None means the window
is DISABLED (evolution_pass_window_hours <= 0): the old per-session counter
applies. The first shipped version counted evolution_pass ROWS of the
fleet-wide evolution log instead: an event name no writer is told to use (the
LLM logs evolve_pass, evolution_complete, ...), over rows that name no agent,
so it counted nothing of this agent's and any agent's rows could cap it.

These tests pin the pure decision (a capped-but-STALE session fires; passes
inside the trailing window still noop; the cap re-arms once passes age out; a
disabled window uses the session cap), the slot reader, main() end to end, and
the writer -> reader round trip.

Pattern: same importlib + sys.path shape as test_evolution_cadence_check.py
(the script name has hyphens, so it cannot be a plain `import`).
"""

from __future__ import annotations

import datetime as dt
import importlib.util
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import yaml

SCRIPT = Path(__file__).resolve().parent.parent / "evolution-cadence-check.py"

NOW = dt.datetime(2026, 12, 9, 17, 0, 0)
NOW_EPOCH = NOW.timestamp()
CADENCE = 12.0      # maintenance_cadence.evolution.hours_cadence
MAX_EVO = 2         # global.max_evolutions_per_session
WINDOW_H = 24.0     # trailing-window hours for the cap


def _import():
    spec = importlib.util.spec_from_file_location(
        "evolution_cadence_window_check", SCRIPT
    )
    mod = importlib.util.module_from_spec(spec)
    sys.modules["evolution_cadence_window_check"] = mod
    spec.loader.exec_module(mod)
    return mod


def _epoch(iso: str) -> float:
    return dt.datetime.strptime(iso[:19], "%Y-%m-%dT%H:%M:%S").timestamp()


def test_capped_but_stale_fires():
    """Cap counter at the limit + stamp 15 days stale + zero passes in the window
    must FIRE (the starvation g-378-17919 names)."""
    m = _import()
    last = "2026-11-24T10:17:17"  # ~15 days before NOW
    code, msg, warn = m.decide(
        last, _epoch(last), CADENCE, MAX_EVO, MAX_EVO, NOW_EPOCH, [], WINDOW_H
    )
    assert code == 0
    assert warn is None
    assert "fire:" in msg


def test_two_passes_inside_window_still_noop():
    """Cap is NOT a hard stop: 2 passes inside the trailing 24h window noop,
    even when the stamp is stale (a fresh pass resets the staleness clock)."""
    m = _import()
    last = "2026-12-09T10:00:00"  # 7h stale, still >= no — fresh is 12h; 7h < 12h
    code, msg, warn = m.decide(
        last, _epoch(last), CADENCE, MAX_EVO, MAX_EVO, NOW_EPOCH, [0.5, 6.0], WINDOW_H
    )
    assert code == 1
    assert warn is None


def test_passes_aging_out_of_window_rearm():
    """Session counter says capped, but both window passes are older than the
    trailing window -> cap has zero recent passes -> stale stamp FIRES."""
    m = _import()
    last = "2026-12-07T10:00:00"  # 55h stale
    code, msg, warn = m.decide(
        last,
        _epoch(last),
        CADENCE,
        MAX_EVO,
        MAX_EVO,
        NOW_EPOCH,
        [30.0, 30.0],  # two passes 30h ago: outside the 24h window
        WINDOW_H,
    )
    assert code == 0
    assert "fire:" in msg
    assert warn is None


def test_window_disabled_uses_session_cap():
    """window_ages None = the window is disabled (evolution_pass_window_hours
    <= 0): the old per-session counter applies — a capped session noops, loud."""
    m = _import()
    last = "2026-11-24T10:17:17"  # stale
    code, msg, warn = m.decide(
        last, _epoch(last), CADENCE, MAX_EVO, MAX_EVO, NOW_EPOCH, None, WINDOW_H
    )
    assert code == 1
    assert "evolution cap reached" in msg and "per-session cap" in msg
    # still loud (capped-and-stale) so the starvation shape stays visible
    assert warn is not None and "capped-and-stale" in warn and "window disabled" in warn


def test_window_disabled_fresh_stamp_still_noops():
    """Window disabled: stamp fresh, session cap not reached -> noop (unchanged)."""
    m = _import()
    last = "2026-12-09T12:30:00"  # 0.5h old
    code, msg, warn = m.decide(
        last, _epoch(last), CADENCE, 1, MAX_EVO, NOW_EPOCH, None, WINDOW_H
    )
    assert code == 1
    assert warn is None


def test_window_disabled_unset_stamp_fires():
    """Window disabled: stamp unset fires regardless (unchanged)."""
    m = _import()
    code, msg, warn = m.decide(None, None, CADENCE, 0, MAX_EVO, NOW_EPOCH, None, WINDOW_H)
    assert code == 0
    assert "unset" in msg


def test_window_unparseable_stamp_still_fails_open_noop():
    """An unparseable stamp is staleness-indeterminate: NOOP + loud warn, even
    when the window would otherwise fire (guard-424)."""
    m = _import()
    code, msg, warn = m.decide(
        "garbage-not-a-date", None, CADENCE, MAX_EVO, MAX_EVO, NOW_EPOCH, [], WINDOW_H
    )
    assert code == 1
    assert msg == ""
    assert warn is not None and "unparseable" in warn


# --- the producer/consumer seam ( follow-up) ----------------------
# The first shipped fix counted evolution_pass ROWS of the fleet-wide evolution
# log, while the single writer already appended each pass to the
# evolution_pass_times slot: reader and writer never met, and no test crossed
# them. The cap now counts THIS agent's recorded passes from that slot; the
# tests below pin the reader, main() end to end, the writer's canonical log row
# and the writer -> reader round trip.

HELPER = Path(__file__).resolve().parent.parent / "loop-state-bump-counters.py"

CONFIGS = {
    "aspirations.yaml": {"maintenance_cadence": {"evolution": {"hours_cadence": CADENCE}}},
    "evolution-triggers.yaml": {
        "global": {
            "max_evolutions_per_session": MAX_EVO,
            "evolution_pass_window_hours": WINDOW_H,
        }
    },
}


def _iso(epoch: float) -> str:
    return dt.datetime.fromtimestamp(epoch).strftime("%Y-%m-%dT%H:%M:%S")


def _run_main(m, monkeypatch, slots):
    """main() against fake WM slots and pinned config; returns the exit code."""
    monkeypatch.setattr(m, "_wm_slot", lambda name: slots.get(name))
    monkeypatch.setattr(m, "_load_yaml", lambda path: CONFIGS[Path(path).name])
    return m.main()


def test_slot_ages_are_hours_before_now(monkeypatch):
    m = _import()
    monkeypatch.setattr(
        m, "_wm_slot", lambda name: [NOW_EPOCH - 1800, NOW_EPOCH - 6 * 3600]
    )
    assert m._pass_ages_from_slot(NOW_EPOCH) == [0.5, 6.0]


def test_absent_or_malformed_slot_is_an_empty_history(monkeypatch):
    """No recorded pass means nothing to cap — not a session-counter fallback."""
    m = _import()
    for raw in (None, "", "garbage", {"a": 1}, 7):
        monkeypatch.setattr(m, "_wm_slot", lambda name, raw=raw: raw)
        assert m._pass_ages_from_slot(NOW_EPOCH) == []


def test_non_numeric_slot_entries_are_ignored(monkeypatch):
    m = _import()
    monkeypatch.setattr(
        m, "_wm_slot", lambda name: [True, "x", None, NOW_EPOCH - 3600]
    )
    assert m._pass_ages_from_slot(NOW_EPOCH) == [1.0]


def test_main_capped_stale_session_fires_despite_fleet_log_rows(
    monkeypatch, capsys, tmp_path
):
    """Outcome 1 end to end: loop_state.evolutions at the cap, the stamp 15 days
    old, and two evolution_pass rows dated today in the FLEET-WIDE log (other
    agents' passes: the rows that capped every agent under the log-based
    reader). This agent recorded no pass in the window, so the gate FIRES."""
    m = _import()
    now = time.time()
    today = dt.date.today().isoformat()
    (tmp_path / "evolution-log.jsonl").write_text(
        "".join(
            json.dumps(
                {"date": today, "event": "evolution_pass", "details": "another agent"}
            )
            + "\n"
            for _ in range(MAX_EVO)
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(m._paths, "META_DIR", tmp_path)
    slots = {
        "loop_state": {"evolutions": MAX_EVO},
        "last_evolution_at_time": _iso(now - 15 * 86400),
    }
    code = _run_main(m, monkeypatch, slots)
    assert code == 0
    assert capsys.readouterr().out.startswith("fire:")


def test_main_passes_aging_out_of_window_rearm(monkeypatch, capsys):
    """Two recorded passes, both older than the trailing window, a stale stamp
    and the session counter at the cap: FIRE (the cap is the window)."""
    m = _import()
    now = time.time()
    slots = {
        "loop_state": {"evolutions": MAX_EVO},
        "last_evolution_at_time": _iso(now - 30 * 3600),
        "evolution_pass_times": [now - 30 * 3600, now - 40 * 3600],
    }
    code = _run_main(m, monkeypatch, slots)
    assert code == 0
    assert capsys.readouterr().out.startswith("fire:")


def test_main_two_recorded_passes_inside_window_noop(monkeypatch, capsys):
    """Two recorded passes inside the trailing window hold the cap even with the
    stamp past the cadence: noop, with the capped-and-stale canary on stderr."""
    m = _import()
    now = time.time()
    slots = {
        "loop_state": {"evolutions": MAX_EVO},
        "last_evolution_at_time": _iso(now - 13 * 3600),
        "evolution_pass_times": [now - 13 * 3600, now - 20 * 3600],
    }
    code = _run_main(m, monkeypatch, slots)
    out = capsys.readouterr()
    assert code == 1
    assert "evolution cap reached" in out.out
    assert "capped-and-stale" in out.err


def _import_helper():
    spec = importlib.util.spec_from_file_location(
        "loop_state_bump_counters_evolution", HELPER
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_writer_slot_round_trips_into_the_cap(tmp_path, monkeypatch):
    """The seam the first fix left uncrossed: run the REAL single writer twice
    against a fixture working memory, then hand the slot it wrote to the reader."""
    agent_dir = tmp_path / "agent"
    (agent_dir / "session").mkdir(parents=True)
    wm = agent_dir / "session" / "working-memory.yaml"
    wm.write_text(
        yaml.safe_dump({"slots": {"loop_state": {"goals_completed": 3, "evolutions": 0}}}),
        encoding="utf-8",
    )
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in ("BODY_WM_PATH", "BODY_ROLE", "MIND_SID", "MIND_GOAL_ID")
    }
    env["MIND_AGENT_DIR"] = str(agent_dir)
    env["MIND_AGENT"] = "test-agent-isolated"
    for _ in range(MAX_EVO):
        r = subprocess.run(
            [sys.executable, str(HELPER), "--evolution-fired"],
            env=env, capture_output=True, text=True, timeout=60,
        )
        assert r.returncode == 0, r.stderr
    slots = yaml.safe_load(wm.read_text(encoding="utf-8"))["slots"]
    assert slots["loop_state"]["evolutions"] == MAX_EVO
    assert len(slots["evolution_pass_times"]) == MAX_EVO

    m = _import()
    monkeypatch.setattr(m, "_wm_slot", lambda name: slots.get(name))
    now = time.time()
    ages = m._pass_ages_from_slot(now)
    assert len(ages) == MAX_EVO and all(0 <= a < 0.1 for a in ages)
    # stamp past the cadence, two passes inside the window: the cap holds
    stale = now - 13 * 3600
    code, msg, warn = m.decide(
        _iso(stale), stale, CADENCE, MAX_EVO, MAX_EVO, now, ages, WINDOW_H
    )
    assert code == 1 and "evolution cap reached" in msg


class _Proc:
    def __init__(self, returncode=0, stderr=""):
        self.returncode, self.stderr, self.stdout = returncode, stderr, ""


def test_writer_appends_one_canonical_evolution_pass_row(monkeypatch):
    h = _import_helper()
    monkeypatch.delenv("MIND_AGENT_DIR", raising=False)
    monkeypatch.setenv("MIND_AGENT", "agent-a")
    calls = []
    monkeypatch.setattr(
        h.subprocess, "run", lambda cmd, **kw: calls.append((cmd, kw)) or _Proc()
    )
    h._log_evolution_pass()
    assert len(calls) == 1
    cmd, kw = calls[0]
    assert len(cmd) == 2 and cmd[1].endswith("/evolution-log-append.sh")
    row = json.loads(kw["input"])
    assert row["event"] == "evolution_pass"
    assert row["trigger_reason"] == "evolution-fired"
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", row["date"])
    assert "agent=agent-a" in row["details"]


def test_writer_skips_the_log_under_the_test_agent_dir_override(monkeypatch, tmp_path):
    h = _import_helper()
    monkeypatch.setenv("MIND_AGENT_DIR", str(tmp_path))

    def _forbidden(*a, **k):
        raise AssertionError("a fixture run reached the fleet-wide evolution log")

    monkeypatch.setattr(h.subprocess, "run", _forbidden)
    h._log_evolution_pass()


def test_writer_log_failure_is_loud_never_fatal(monkeypatch, capsys):
    h = _import_helper()
    monkeypatch.delenv("MIND_AGENT_DIR", raising=False)
    monkeypatch.setattr(
        h.subprocess, "run", lambda *a, **k: _Proc(returncode=1, stderr="daemon down")
    )
    h._log_evolution_pass()
    assert "evolution_pass row not appended" in capsys.readouterr().err

    def _boom(*a, **k):
        raise OSError("no bash")

    monkeypatch.setattr(h.subprocess, "run", _boom)
    h._log_evolution_pass()
    assert "evolution_pass row not appended" in capsys.readouterr().err