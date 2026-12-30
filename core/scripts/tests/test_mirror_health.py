#!/usr/bin/env python3
"""test_mirror_health.py —  mirror-wedge probe pins.

Covers the pure classifier (verdict boundaries), the file-reading probe
(RUNTIME_DIR override, backend gate), and the watchdog MirrorWedgeProbe
episode state machine (fires once after the wait, cleared transition,
unknown-holds-state). Goal filing is stubbed — no store writes.
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))

import mirror_health  # noqa: E402
from _runtime_bash import bash_cmd  # noqa: E402


# ── classify() ────────────────────────────────────────────────────────────

def test_classify_healthy_empty():
    v = mirror_health.classify({}, age_min=1.0)
    assert v["verdict"] == "healthy" and v["wedged_count"] == 0


def test_classify_subthreshold_transient_is_healthy():
    v = mirror_health.classify({"a": 1, "b": 2}, age_min=1.0, threshold=3)
    assert v["verdict"] == "healthy"
    assert "transient" in v["reason"]


def test_classify_wedged_at_threshold_boundary():
    v = mirror_health.classify({"a": 3, "b": 2}, age_min=1.0, threshold=3)
    assert v["verdict"] == "wedged"
    assert v["files"] == {"a": 3}          # b (sub-threshold) excluded
    assert v["wedged_count"] == 1


def test_classify_stale_file_is_unknown_not_healthy():
    """guard-980 class: absence of signal is not health."""
    v = mirror_health.classify({"a": 9}, age_min=120.0, max_age_min=30.0)
    assert v["verdict"] == "unknown"


def test_classify_absent_is_unknown():
    assert mirror_health.classify(None, None)["verdict"] == "unknown"


# ── probe() ───────────────────────────────────────────────────────────────

def test_probe_reads_runtime_dir_override(tmp_path, monkeypatch):
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path))
    monkeypatch.setenv("STORAGE_BACKEND", "own-cloud")
    (tmp_path / "owncloud-conflict-streaks.json").write_text(
        json.dumps({"world/x.jsonl": 7}), encoding="utf-8")
    v = mirror_health.probe()
    assert v["verdict"] == "wedged" and v["files"] == {"world/x.jsonl": 7}


def test_probe_absent_file_unknown(tmp_path, monkeypatch):
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path))
    monkeypatch.setenv("STORAGE_BACKEND", "own-cloud")
    assert mirror_health.probe()["verdict"] == "unknown"


def test_probe_non_owncloud_backend_is_na(monkeypatch):
    monkeypatch.setenv("STORAGE_BACKEND", "local")
    v = mirror_health.probe()
    assert v["verdict"] == "unknown" and "n/a" in v["reason"]


def test_probe_stale_mtime_unknown(tmp_path, monkeypatch):
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path))
    monkeypatch.setenv("STORAGE_BACKEND", "own-cloud")
    p = tmp_path / "owncloud-conflict-streaks.json"
    p.write_text(json.dumps({"a": 9}), encoding="utf-8")
    import os
    old = time.time() - 3600
    os.utime(p, (old, old))
    assert mirror_health.probe()["verdict"] == "unknown"


# ── watchdog MirrorWedgeProbe episode state machine ───────────────────────

def _load_watchdog():
    spec = importlib.util.spec_from_file_location(
        "agent_watchdog", SCRIPTS / "agent-watchdog.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def wd():
    return _load_watchdog()


def _mk_probe(wd, tmp_path, verdicts, filed_log):
    ctx = wd.WatchdogContext(agent_name="testagent", agent_dir=tmp_path,
                             project_root_path=tmp_path)
    probe = wd.MirrorWedgeProbe(ctx)
    seq = iter(verdicts)

    class FakeMH:
        @staticmethod
        def probe():
            return next(seq)
    sys.modules["mirror_health_real"] = sys.modules.get("mirror_health")
    probe._file_wedge_goal = lambda v: (filed_log.append(v) or
                                        {"filed": True, "goal_id": "g-test-1", "error": None})
    return probe, FakeMH


_HOUR = [0.0]                                         # the watchdog's clock while ticks run


def _run_ticks(probe, fake_mh, n, hours=None):
    """n ticks, one every `hours`: by default the whole wait, so that the second wedged tick files."""
    real, g = sys.modules.get("mirror_health"), type(probe).check.__globals__
    sys.modules["mirror_health"] = fake_mh
    clock, g["time"] = g["time"], SimpleNamespace(time=lambda: _HOUR[0] * 3600)
    try:
        out = []
        for _ in range(n):
            out.append(probe.check())
            _HOUR[0] += hours or type(probe).WEDGED_HOURS_TO_FILE
        return out
    finally:
        g["time"] = clock
        if real is not None:
            sys.modules["mirror_health"] = real


W = {"verdict": "wedged", "wedged_count": 1, "files": {"world/x.jsonl": 5}}
H = {"verdict": "healthy", "wedged_count": 0, "files": {}}
U = {"verdict": "unknown", "wedged_count": 0, "files": {}}


def test_probe_fires_once_when_the_wedge_has_lasted(wd, tmp_path):
    filed = []
    probe, fake = _mk_probe(wd, tmp_path, [W, W, W], filed)
    t1, t2, t3 = _run_ticks(probe, fake, 3)
    assert t1 == []                                   # tick 1: just begun
    assert len(t2) == 1 and t2[0].event == "mirror_wedged"
    assert t3 == []                                   # episode-deduped
    assert len(filed) == 1                            # goal filed exactly once


def test_a_wedge_that_clears_by_itself_files_nothing(wd, tmp_path):
    """All three wedge goals of 24 to 26 December 2026 were closed by this probe after 0.3 to 0.7 hours."""
    filed = []
    probe, fake = _mk_probe(wd, tmp_path, [W] * 11 + [H] + [W] * 13, filed)
    ticks = _run_ticks(probe, fake, 25, hours=0.25)   # wedged for 2.5 h, clear, wedged again: the wait begins anew
    assert [len(t) for t in ticks] == [0] * 24 + [1] and len(filed) == 1


def test_unknown_holds_state_between_wedged_ticks(wd, tmp_path):
    filed = []
    probe, fake = _mk_probe(wd, tmp_path, [W, U, W], filed)
    t1, t2, t3 = _run_ticks(probe, fake, 3)
    assert t1 == [] and t2 == []                      # unknown: no advance, no reset
    assert len(t3) == 1 and t3[0].event == "mirror_wedged"


def test_healthy_resets_and_emits_cleared_after_fire(wd, tmp_path):
    filed = []
    probe, fake = _mk_probe(wd, tmp_path, [W, W, H, W, W], filed)
    ticks = _run_ticks(probe, fake, 5)
    assert ticks[1][0].event == "mirror_wedged"
    assert ticks[2][0].event == "mirror_wedge_cleared"
    assert ticks[4][0].event == "mirror_wedged"       # new episode re-fires
    assert len(filed) == 2                            # one filing per episode


def test_state_roundtrip_tick_persistence(wd, tmp_path):
    filed = []
    probe, fake = _mk_probe(wd, tmp_path, [W], filed)
    _run_ticks(probe, fake, 1)
    state = probe.to_dict()
    probe2, fake2 = _mk_probe(wd, tmp_path, [W], filed)
    probe2.from_dict(json.loads(json.dumps(state)))
    assert probe2.consecutive_wedged == 1
    t = _run_ticks(probe2, fake2, 1)
    assert len(t[0]) == 1 and t[0][0].event == "mirror_wedged"  # resumes episode


def test_file_wedge_goal_passes_override_duplication(wd, tmp_path, monkeypatch):
    """: the wedge auto-file MUST pass --override-duplication.

    The probe owns exact box-scoped dedup via open_goal_exists(origin_signal)
    (checked before filing). The goal-dup-gate's fuzzy keyword check ALSO
    false-positives on the wedge goal's generic owncloud/mirror tokens — most
    during incident-heavy windows when overlapping owncloud goals sit in-queue,
    i.e. exactly when a wedge is most likely — silently defeating the auto-file
    (filed:false observed 2026-07-18 + 2026-07-20 on zeta's box). Bypassing only
    the redundant fuzzy layer (exact dedup remains) restores the mechanism.
    """
    import importlib
    ctx = wd.WatchdogContext(agent_name="testagent", agent_dir=tmp_path,
                             project_root_path=tmp_path)
    probe = wd.MirrorWedgeProbe(ctx)
    # Exact-dedup layer says "no open wedge goal" → filing proceeds.
    pf = importlib.import_module("pointer_freshness")
    monkeypatch.setattr(pf, "open_goal_exists", lambda *a, **k: False)

    captured = {}

    class _FakeProc:
        returncode = 0
        stdout = '{"id": "g-test-99"}'
        stderr = ""

    def _fake_run(argv, **kwargs):
        captured["argv"] = argv
        return _FakeProc()

    monkeypatch.setattr(wd.subprocess, "run", _fake_run)

    result = probe._file_wedge_goal(
        {"verdict": "wedged", "wedged_count": 1, "files": {"world/x.jsonl": 5}})

    assert result["filed"] is True and result["goal_id"] == "g-test-99", result
    argv = captured["argv"]
    assert "--override-duplication" in argv, argv
    # a non-empty reason must immediately follow the flag
    idx = argv.index("--override-duplication")
    assert idx + 1 < len(argv) and argv[idx + 1].strip(), argv


def test_filing_failure_retries_next_tick(wd, tmp_path):
    """: a filing FAILURE (filed:False) must NOT mark the episode
    fired.

    Setting fired=True unconditionally (before the fix) meant one failed
    attempt permanently lost the wedge goal for the whole episode while the
    freeze persisted. Leaving fired=False on failure re-attempts on the next
    wedged tick until the goal lands.
    """
    ctx = wd.WatchdogContext(agent_name="testagent", agent_dir=tmp_path,
                             project_root_path=tmp_path)
    probe = wd.MirrorWedgeProbe(ctx)
    outcomes = iter([
        {"filed": False, "goal_id": None, "error": "goal_duplication_blocked"},
        {"filed": False, "goal_id": None, "error": "transient"},
        {"filed": True, "goal_id": "g-test-9", "error": None},
    ])
    attempts = []

    def _fake_file(v):
        r = next(outcomes)
        attempts.append(r)
        return r
    probe._file_wedge_goal = _fake_file

    class FakeMH:
        @staticmethod
        def probe():
            return W

    # One tick at a time, because the fired flag must be checked BETWEEN ticks:
    # tick1 the wait begins; ticks 2-3 attempt filing and FAIL (fired stays False
    # → retry); tick4 succeeds (fired=True); tick5 deduped. Exactly 3 attempts.
    def tick():
        return _run_ticks(probe, FakeMH, 1)[0]

    assert tick() == [] and probe.fired is False
    e2 = tick()                                          # tick2: attempt#1 fails
    assert len(e2) == 1 and e2[0].event == "mirror_wedged"
    assert probe.fired is False                          # NOT marked fired on failure
    e3 = tick()                                          # tick3: attempt#2 fails
    assert len(e3) == 1 and probe.fired is False
    e4 = tick()                                          # tick4: attempt#3 lands
    assert len(e4) == 1 and probe.fired is True          # marked fired on success
    assert tick() == []                                  # tick5: deduped after success
    assert len(attempts) == 3
    assert probe.fired is True


def test_dedup_return_marks_fired_no_respam(wd, tmp_path):
    """ review: a dedup return (an open wedge goal ALREADY covers this
    box) must mark the episode fired — else a wedge that clears then reappears
    while the prior goal is still open would re-emit a critical event EVERY tick.
    Only a genuine no-goal failure keeps fired=False (see
    test_filing_failure_retries_next_tick).
    """
    ctx = wd.WatchdogContext(agent_name="testagent", agent_dir=tmp_path,
                             project_root_path=tmp_path)
    probe = wd.MirrorWedgeProbe(ctx)
    attempts = []

    def _fake_file(v):
        attempts.append(1)
        return {"filed": False, "dedup": True, "goal_id": None,
                "error": "open goal exists (dedup)"}
    probe._file_wedge_goal = _fake_file

    class FakeMH:
        @staticmethod
        def probe():
            return W

    t1, e2, t3, t4 = _run_ticks(probe, FakeMH, 4)
    assert t1 == []                                      # the wait begins
    assert len(e2) == 1 and e2[0].event == "mirror_wedged"
    assert probe.fired is True                           # dedup counts as covered
    assert t3 == [] and t4 == []                         # deduped, no re-emit
    assert len(attempts) == 1                            # filed once, no spam


def test_persistent_wedge_reopens_latch_and_refiles(wd, tmp_path):
    """: the `fired` latch MUST re-arm while the wedge persists.

    `fired` is written False only on the `healthy` branch, so during a
    persistent wedge the probe never writes the negative -- a latch by
    guard-4870's definition ("a store written ONLY inside its own fire
    condition"). Measured on cc-04: consecutive_wedged=981, fired=true, and
    ZERO open wedge goals. The box was wedged, un-goaled and un-refileable,
    because `not self.fired` short-circuits BEFORE _file_wedge_goal()'s own
    open_goal_exists() dedup is ever reached.

    Models the exact latched state: the wedge never clears AND the filer would
    succeed (i.e. no open goal covers this box any more).

    The interval is READ OFF THE CLASS, never hardcoded -- guard-3560 step 3
    is a value enshrined in a test that then blocks its own correction.
    """
    filed = []
    N = wd.MirrorWedgeProbe.WEDGED_TICKS_TO_REVALIDATE
    probe, fake = _mk_probe(wd, tmp_path, [W] * (N + 5), filed)

    _run_ticks(probe, fake, N - 1)
    assert len(filed) == 1, "episode dedup must hold BETWEEN re-validations (no respam)"
    assert probe.fired is True

    _run_ticks(probe, fake, 1)                 # tick N -- the re-validation tick
    assert len(filed) == 2, (
        "latch must re-open so the filer can re-decide; without this a box stays "
        "wedged + un-goaled forever (cc-04: 981 ticks)")


def test_revalidation_does_not_respam_while_goal_still_open(wd, tmp_path):
    """The bound on the  re-arm: when a goal IS still open the filer
    returns dedup, so re-validation costs one open_goal_exists() read per N
    wedged ticks and creates NO second goal. This is what keeps the re-arm from
    reintroducing the spam that test_dedup_return_marks_fired_no_respam pins.
    """
    ctx = wd.WatchdogContext(agent_name="testagent", agent_dir=tmp_path,
                             project_root_path=tmp_path)
    probe = wd.MirrorWedgeProbe(ctx)
    attempts = []

    def _fake_file(v):
        attempts.append(1)
        return {"filed": False, "dedup": True, "goal_id": None,
                "error": "open goal exists (dedup)"}
    probe._file_wedge_goal = _fake_file

    class FakeMH:
        @staticmethod
        def probe():
            return W

    N = wd.MirrorWedgeProbe.WEDGED_TICKS_TO_REVALIDATE
    _run_ticks(probe, FakeMH, 2 * N + 1)
    # Exactly: initial fire at tick 2, re-validation at tick N and at tick 2N.
    # Three store consultations across 2N+1 ticks -- not one per tick.
    assert len(attempts) == 3, f"expected 3 bounded consultations, got {len(attempts)}"
    assert probe.fired is True


# ── pull errors () ─────────────────────────────────────────────
# The pull counted its errors from its first sweep and nothing read the count:
# 14 deep tree nodes failed on desktop-host every pull for five days while
# this probe said healthy. PRE-FIX every assertion below on `pull-failing` or
# `pull_errors` failed: classify() had no pull input at all.

_PULL = {"errors": 2, "error_paths": [
    {"path": "C:/w/knowledge/tree/a/deep.md", "phase": "pull-refresh",
     "exc": "FileNotFoundError", "msg": "[Errno 2] No such file or directory"},
    {"path": "C:/w/knowledge/tree/b/deeper.md", "phase": "pull-refresh",
     "exc": "FileNotFoundError", "msg": "[Errno 2] No such file or directory"}]}


def test_classify_fresh_pull_errors_are_pull_failing():
    v = mirror_health.classify({}, age_min=1.0, pull=_PULL, pull_age_min=5.0)
    assert v["verdict"] == "pull-failing"
    assert v["pull_error_count"] == 2
    assert [e["path"] for e in v["pull_errors"]] == [
        "C:/w/knowledge/tree/a/deep.md", "C:/w/knowledge/tree/b/deeper.md"]
    assert mirror_health._EXIT["pull-failing"] == 1


def test_classify_clean_pull_is_healthy():
    v = mirror_health.classify({}, age_min=1.0,
                               pull={"errors": 0, "error_paths": []},
                               pull_age_min=5.0)
    assert v["verdict"] == "healthy" and v["pull_error_count"] == 0


def test_classify_ignores_a_pull_file_nobody_is_rewriting():
    """Old failures are not current ones: the pull that wrote them stopped."""
    v = mirror_health.classify(
        {}, age_min=1.0, pull=_PULL,
        pull_age_min=mirror_health.DEFAULT_PULL_MAX_AGE_MIN + 1)
    assert v["verdict"] == "healthy" and v["pull_errors"] == []


def test_classify_wedge_outranks_pull_errors_but_keeps_them():
    v = mirror_health.classify({"a": 5}, age_min=1.0, pull=_PULL,
                               pull_age_min=5.0)
    assert v["verdict"] == "wedged" and v["pull_error_count"] == 2


def test_classify_unknown_streaks_stay_unknown_with_pull_errors():
    """The pull runs on the sweep thread: stale streaks mean it is not running
    either, so its file cannot be current enough to overrule `unknown`."""
    v = mirror_health.classify({"a": 9}, age_min=120.0, pull=_PULL,
                               pull_age_min=5.0)
    assert v["verdict"] == "unknown"


def test_probe_and_cli_report_the_failing_paths(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path))
    monkeypatch.setenv("STORAGE_BACKEND", "own-cloud")
    (tmp_path / "owncloud-conflict-streaks.json").write_text("{}", encoding="utf-8")
    (tmp_path / "owncloud-pull-errors.json").write_text(
        json.dumps(_PULL), encoding="utf-8")
    assert mirror_health.probe()["verdict"] == "pull-failing"
    rc = mirror_health.main([])
    out = capsys.readouterr().out
    assert rc == 1
    assert out.startswith("mirror-health: pull-failing")
    assert "knowledge/tree/a/deep.md" in out and "knowledge/tree/b/deeper.md" in out


@pytest.mark.parametrize("streaks,pull,want_rc,marker", [
    ({}, {"errors": 0, "error_paths": []}, 0, "mirror-integrity: OK"),
    ({"world/x.jsonl": 5}, {"errors": 0, "error_paths": []}, 1,
     "mirror-integrity: WEDGED"),
    ({}, _PULL, 3, "mirror-integrity: PULL-FAILING"),
])
def test_mirror_integrity_check_gives_pull_failing_its_own_exit_code(
        tmp_path, streaks, pull, want_rc, marker):
    """Fresh-eyes finding (). mirror-integrity-check.sh returned 1 for
    PULL-FAILING as well as WEDGED, and encode-session maps rc=1 to the wedge
    repair, which does not touch a pull failure. Runs the REAL script and the
    REAL mirror-health against induced state files (guard-7053), not a stub;
    the three arms must differ or the test proves nothing (guard-1793)."""
    (tmp_path / "owncloud-conflict-streaks.json").write_text(
        json.dumps(streaks), encoding="utf-8")
    (tmp_path / "owncloud-pull-errors.json").write_text(
        json.dumps(pull), encoding="utf-8")
    env = dict(os.environ, RUNTIME_DIR=str(tmp_path), STORAGE_BACKEND="own-cloud")
    proc = subprocess.run(
        bash_cmd(SCRIPTS / "mirror-integrity-check.sh", "--no-drift"),
        capture_output=True, text=True, env=env, cwd=str(SCRIPTS.parents[1]),
        timeout=120)
    assert proc.returncode == want_rc, proc.stdout + proc.stderr
    assert marker in proc.stdout, proc.stdout


def _integrity_run(tmp_path, *args, sid):
    """The REAL mirror-integrity-check.sh against induced-healthy state files. Neither
    caller below reaches a node HEAD, so nothing leaves the box."""
    (tmp_path / "owncloud-conflict-streaks.json").write_text("{}", encoding="utf-8")
    (tmp_path / "owncloud-pull-errors.json").write_text(
        json.dumps({"errors": 0, "error_paths": []}), encoding="utf-8")
    env = dict(os.environ, RUNTIME_DIR=str(tmp_path), STORAGE_BACKEND="own-cloud",
               MIND_SID=sid, MIND_WORLD=str(tmp_path), MIND_META=str(tmp_path))
    return subprocess.run(
        bash_cmd(SCRIPTS / "mirror-integrity-check.sh", *args),
        capture_output=True, text=True, env=env, cwd=str(SCRIPTS.parents[1]),
        timeout=120)


@pytest.mark.parametrize("sid", ["00000000-0000-4000-8000-000000000000", ""])
def test_integrity_window_comes_from_the_session_binding_not_the_wm_slot(tmp_path, sid):
    """. The default window was the agent-wide WM session_start, which a
    worker's fork leaves weeks old: a SID with no binding got 'OK, 111 nodes checked'
    from that slot. An unreadable binding is now BLIND (rc 2, guard-1947), never a
    fallback to the stale window."""
    proc = _integrity_run(tmp_path, sid=sid)
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "no started_at readable for SID" in proc.stdout, proc.stdout
    assert "session nodes read back" not in proc.stdout, proc.stdout


def test_integrity_explicit_since_still_overrides_the_binding(tmp_path):
    """Positive control for the test above: the same unbound SID with --since goes
    through the listing path (a far-future window holds no nodes) and is clean, so
    the BLIND verdict above comes from the missing binding and not from the harness."""
    proc = _integrity_run(tmp_path, "--since", "2099-01-01T00:00:00",
                          sid="00000000-0000-4000-8000-000000000000")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "0 tree nodes attributed to this session" in proc.stdout, proc.stdout


P = {"verdict": "pull-failing", "wedged_count": 0, "files": {},
     "pull_error_count": 1, "pull_errors": [{"path": "world/deep.md"}]}


def test_pull_failing_clears_a_fired_wedge(wd, tmp_path):
    """pull-failing means nothing is at the wedge threshold. Treating it like
    `unknown` (hold state) would keep a cleared wedge's goal open for as long
    as any pull error persists."""
    filed = []
    probe, fake = _mk_probe(wd, tmp_path, [W, W, P], filed)
    ticks = _run_ticks(probe, fake, 3)
    assert ticks[1][0].event == "mirror_wedged"
    assert ticks[2] and ticks[2][0].event == "mirror_wedge_cleared"
    assert probe.consecutive_wedged == 0 and probe.fired is False


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
