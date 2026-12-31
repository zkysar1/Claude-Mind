"""test_agent_watchdog_git_drift.py — GitDriftProbe (agent-watchdog.py, ).

THE GAP THIS PROBE CLOSES. Until 2026-08-14 nothing monitored per-box git
divergence, carrier-ref depth, or host disk. Every divergence measured on
2026-08-13 was found the same way — an operator asked a question: cc-07 forked
at 342 ahead since 2026-08-08; cc-08 accumulated 223 main-bound commits in 3
days; cc-03 sat DORMANT 163 behind with 0 ahead and 0 dirty, so no launch and no
loop ever fired a heal path. The companion disk metric is here for the identical
reason: zakbox1 reached 90% of 905G, equally invisible.

THE POSITIVE CONTROL IS THE POINT OF THIS FILE. A detector with no positive
control is indistinguishable from one that never fires (the g-115-4236 lesson,
restated in this goal's own verification criteria). So the ahead/behind tests do
NOT stub `_git` — they build a REAL git repository with a REAL local remote and
REAL commits, run the REAL probe against it, and assert the alert path fires.
Three guardrails shape how:

  - guard-1276: the fixture repo lives in pytest's `tmp_path`, NEVER under
    `agents/<agent>/temp/`. That directory is gitignored INSIDE the main repo, so
    `git init` there gives git no repo to find and it walks UP to the real one —
    a throwaway fixture would then operate on the live checkout.
  - guard-1833: the fixture is built from fresh commits, never from git HISTORY
    (`git show <ref>:<path>`, `git log`). CI checkouts are shallow by default, so
    a history-sourced fixture is a test that passes locally and cannot run in CI.
  - guard-1094: nothing here writes production state. `_file_drift_goal`,
    `_post_board_alert` and `_close_drift_goal` are monkeypatched in every test
    that reaches them; a positive control that writes real state must use
    synthetic identifiers, and the cleanest synthetic identifier is no write.

Tests:
  1.  Config — defaults come from aspirations.yaml, env overrides win, malformed
      overrides fall back rather than disabling the probe with an unreachable
      threshold.
  2.  POSITIVE CONTROL (ahead) — a real repo seeded past threshold fires critical.
  3.  DISCRIMINATION — the SAME repo under a raised threshold stays silent. A
      detector that fires on everything has not detected anything.
  4.  POSITIVE CONTROL (behind) — the cc-03 dormant-box shape.
  5.  Disk — fires above threshold, quiet below, and quiet when unreadable.
  6.  Carrier axis SKIPS (never counts) when liveness is unreadable, and records
      WHY in the payload — counting a closed Body's frozen ref is the false
      positive this goal's first draft fell into.
  7.  Carrier axis counts LIVE sids only.
  8.  ticks_to_file — one event per episode, not one per tick.
  9.  Clear path emits `git_drift_cleared` and releases the lease (guard-3419: a
      dedup keyed on open-goal existence with no release path disables the
      detector permanently).
  10. State round-trips through to_dict/from_dict (tick mode persists across
      separate process invocations).
  11. Registered in build_probes() AND in WORKER_SAFE_PROBES — the boxes that
      forked (cc-07, cc-08) were not reducers.
  12. Fail-open on a non-git directory.
  13. g-115-13512 — the filing is graded (HIGH for behind, disk, or ahead at
      ahead_high_multiple x threshold; MEDIUM below), a reading that crosses
      into HIGH raises the open goal in place instead of filing a twin, the
      title names the box, and the goal is released only at the clear mark.
  14. g-115-13951 — `ahead` counts WORK: integration merges and iteration-push's
      own pre-merge self-heal commits are bookkeeping a worker Body accrues
      without bound (one worker box, 2026-11-05: 56 ahead = 36 merges + 20
      self-heal + 0 work). Real commits still fire; the self-heal subject is pinned to the
      producer's own templates; the filed remedy depends on the reader's role.
"""
from __future__ import annotations

import importlib.util
import json
import re
import subprocess
import sys
import time
import types
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
if str(CORE_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(CORE_SCRIPTS))


def _load_watchdog():
    # agent-watchdog.py is hyphenated — load via importlib for its symbols.
    spec = importlib.util.spec_from_file_location(
        "agent_watchdog_gitdrift", CORE_SCRIPTS / "agent-watchdog.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


WD = _load_watchdog()

_GIT_ID = ("-c", "user.email=probe@example.invalid", "-c", "user.name=probe")


class _Ctx:
    """Minimal stand-in for WatchdogContext."""

    def __init__(self, root: Path, agent_dir: Path | None = None) -> None:
        self.agent_name = "testagent"
        self.project_root_path = root
        self.agent_dir = agent_dir or root


def _run(cwd: Path, *args: str) -> None:
    proc = subprocess.run(["git", "-C", str(cwd), *args],
                          capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, f"git {' '.join(args)} failed: {proc.stderr}"


def _seed_repo(tmp_path: Path, *, ahead: int = 0, behind: int = 0) -> Path:
    """A real repo with a real local remote, `ahead` local-only commits and
    `behind` remote-only commits. Built from fresh commits only (guard-1833)."""
    remote = tmp_path / "remote.git"
    work = tmp_path / "work"
    other = tmp_path / "other"
    remote.mkdir()
    subprocess.run(["git", "init", "--bare", "-b", "main", str(remote)],
                   capture_output=True, text=True, timeout=60, check=True)
    subprocess.run(["git", "init", "-b", "main", str(work)],
                   capture_output=True, text=True, timeout=60, check=True)
    (work / "seed.txt").write_text("seed\n", encoding="utf-8")
    _run(work, "add", "seed.txt")
    _run(work, *_GIT_ID, "commit", "-m", "seed")
    _run(work, "remote", "add", "origin", str(remote))
    _run(work, "push", "-q", "origin", "main")

    if behind:
        # A second clone pushes commits `work` has not seen — the dormant-box shape.
        subprocess.run(["git", "clone", "-q", str(remote), str(other)],
                       capture_output=True, text=True, timeout=60, check=True)
        for i in range(behind):
            (other / f"r{i}.txt").write_text(f"{i}\n", encoding="utf-8")
            _run(other, "add", f"r{i}.txt")
            _run(other, *_GIT_ID, "commit", "-m", f"remote {i}")
        _run(other, "push", "-q", "origin", "main")

    for i in range(ahead):
        (work / f"l{i}.txt").write_text(f"{i}\n", encoding="utf-8")
        _run(work, "add", f"l{i}.txt")
        _run(work, *_GIT_ID, "commit", "-m", f"local {i}")

    _run(work, "fetch", "-q", "origin", "main")
    return work


def _probe(monkeypatch, root: Path, *, live_sids=frozenset(), no_escalate=True):
    """A probe on `root` with escalation stubbed out (guard-1094 — no test may
    write production queue or board state)."""
    monkeypatch.setattr(WD, "_live_body_sids", lambda _w: set(live_sids))
    p = WD.GitDriftProbe(_Ctx(root))
    if no_escalate:
        monkeypatch.setattr(p, "_file_drift_goal",
                            lambda payload: {"filed": True, "goal_id": "g-test-01",
                                             "error": None})
        monkeypatch.setattr(p, "_post_board_alert",
                            lambda payload, goal: {"posted": True, "msg_id": "msg-test"})
        monkeypatch.setattr(p, "_close_drift_goal",
                            lambda: {"attempted": False, "detail": None})
        monkeypatch.setattr(p, "_close_box_goal",
                            lambda payload: {"attempted": False, "detail": None})
        # : stub the goal-gone check to return True (goal is still
        # open) so existing episode-dedup tests are preserved. Tests that want
        # to drive re-filing override this to return False.
        monkeypatch.setattr(p, "_covering_goal_open", lambda *a: True)
    # : the fleet-lease sweep reads the queue at _paths.WORLD_DIR, which is
    # the LIVE world unless a test pins it, so it is stubbed in both modes; section 17
    # runs it for real against a tmp queue.
    monkeypatch.setattr(p, "_retire_cleared_fleet_leases",
                        lambda root, cfg: {"attempted": False, "detail": None})
    return p


def _clear_env(monkeypatch) -> None:
    for name in WD._GIT_DRIFT_ENV.values():
        monkeypatch.delenv(name, raising=False)


# ── 1. config ────────────────────────────────────────────────────────────────

def test_config_defaults_come_from_aspirations_yaml(monkeypatch):
    """guard-308: the probe must READ the config, not restate it. If this drifts
    from core/config/aspirations.yaml the probe is running on stale policy."""
    _clear_env(monkeypatch)
    import yaml
    cfg_path = CORE_SCRIPTS.parent / "config" / "aspirations.yaml"
    with cfg_path.open(encoding="utf-8") as f:
        declared = (yaml.safe_load(f) or {}).get("git_drift") or {}
    assert declared, "aspirations.yaml must declare a git_drift block"
    got = WD._git_drift_config()
    for key, value in declared.items():
        assert got[key] == value, f"{key}: probe read {got[key]}, config declares {value}"
    monkeypatch.setattr(WD, "_safe_load", lambda _f: {})
    assert WD._git_drift_config() == got, "the code's last-resort values are not the config's"


def test_env_override_wins(monkeypatch):
    _clear_env(monkeypatch)
    monkeypatch.setenv("GIT_DRIFT_AHEAD", "3")
    monkeypatch.setenv("GIT_DRIFT_DISK_PCT", "95")
    cfg = WD._git_drift_config()
    assert cfg["ahead_threshold"] == 3
    assert cfg["disk_used_pct_threshold"] == 95


@pytest.mark.parametrize("raw", ["", "   ", "abc", "25%", "1e999x", "--4"])
def test_malformed_override_falls_back_to_config(monkeypatch, raw):
    """A bad value must not crash and must not silently disable the probe by
    yielding a threshold nothing can reach."""
    _clear_env(monkeypatch)
    monkeypatch.setenv("GIT_DRIFT_AHEAD", raw)
    assert WD._git_drift_config()["ahead_threshold"] == 25


@pytest.mark.parametrize("raw", ["-1", "-5", "-0.5"])
def test_negative_override_is_rejected(monkeypatch, raw):
    """A sign error is the one malformed value that does NOT look malformed.

    `-5` parses cleanly through int(), so without an explicit guard it becomes a
    live threshold and every metric breaches on every tick, forever. The config
    path has always carried a `>= 0` check; the env path did not until this test
    forced it (found by re-reading the parser, not by a failing run)."""
    _clear_env(monkeypatch)
    monkeypatch.setenv("GIT_DRIFT_AHEAD", raw)
    assert WD._git_drift_config()["ahead_threshold"] == 25


def test_zero_override_is_allowed(monkeypatch):
    """0 is a legitimate value — 'alert on ANY divergence' — and must survive the
    negative guard. A `> 0` check instead of `>= 0` would silently discard it."""
    _clear_env(monkeypatch)
    monkeypatch.setenv("GIT_DRIFT_AHEAD", "0")
    assert WD._git_drift_config()["ahead_threshold"] == 0


# ── 2-3. POSITIVE CONTROL: ahead, and the discrimination proof ───────────────

def test_positive_control_seeded_ahead_fires(monkeypatch, tmp_path):
    """A REAL repo seeded past the ahead threshold fires the alert path.

    This is the goal's explicit verification criterion: 'a seeded ahead/behind
    condition past threshold fires the alert path'."""
    _clear_env(monkeypatch)
    monkeypatch.setenv("GIT_DRIFT_AHEAD", "3")
    monkeypatch.setenv("GIT_DRIFT_TICKS_TO_FILE", "1")
    monkeypatch.setenv("GIT_DRIFT_DISK_PCT", "100")  # isolate the git axis
    repo = _seed_repo(tmp_path, ahead=5)
    p = _probe(monkeypatch, repo)
    events = p.check()
    assert len(events) == 1, f"expected one event, got {events}"
    ev = events[0]
    assert ev.probe == "git-drift"
    assert ev.event == "git_drift"
    assert ev.severity == "critical"
    assert ev.payload["ahead"] == 5
    assert ev.payload["behind"] == 0
    assert any("ahead=5" in b for b in ev.payload["breaches"])
    assert ev.payload["goal"]["goal_id"] == "g-test-01"
    assert ev.payload["board"]["posted"] is True


def test_discrimination_same_repo_under_threshold_is_silent(monkeypatch, tmp_path):
    """The SAME seeded repo, threshold raised above the seeded value: no event.

    Without this, test 2 proves only that the probe emits — not that it
    discriminates. A detector that fires on every input has detected nothing."""
    _clear_env(monkeypatch)
    monkeypatch.setenv("GIT_DRIFT_AHEAD", "50")
    monkeypatch.setenv("GIT_DRIFT_TICKS_TO_FILE", "1")
    monkeypatch.setenv("GIT_DRIFT_DISK_PCT", "100")
    repo = _seed_repo(tmp_path, ahead=5)
    p = _probe(monkeypatch, repo)
    assert p.check() == []


# ── 3b. the push destination (coach@zc-03, 2026-08-30) ───────────────────────
#
# `ahead` asks "is this box's work reaching everyone else?", and the answer
# lives at the URL the box PUSHES to. A deployment whose origin is a read-only
# upstream sets `remote.origin.pushurl` to where its commits really land; HEAD
# was 0 ahead of that tip and 52 ahead of the fetch ref, so the probe fired on
# 28 consecutive ticks against work that had been delivered on every one.

def _add_push_destination(tmp_path: Path, repo: Path) -> Path:
    push = tmp_path / "push.git"
    subprocess.run(["git", "init", "--bare", "-b", "main", str(push)],
                   capture_output=True, text=True, timeout=60, check=True)
    _run(repo, "config", "remote.origin.pushurl", str(push))
    _run(repo, "push", "-q", "origin", "main")  # goes to the pushurl now
    return push


def test_ahead_is_measured_against_the_push_destination(monkeypatch, tmp_path):
    """Delivered-to-pushurl commits are not drift, however far the fetch ref lags."""
    _clear_env(monkeypatch)
    monkeypatch.setenv("GIT_DRIFT_AHEAD", "3")
    monkeypatch.setenv("GIT_DRIFT_TICKS_TO_FILE", "1")
    monkeypatch.setenv("GIT_DRIFT_DISK_PCT", "100")
    repo = _seed_repo(tmp_path, ahead=5)          # 5 ahead of the FETCH ref
    _add_push_destination(tmp_path, repo)          # ...and all 5 delivered
    p = _probe(monkeypatch, repo)
    assert p.check() == [], "delivered work must not read as drift"
    ab = p._ahead_behind(repo)
    assert ab["ahead"] == 0 and ab["behind"] == 0
    assert ab["ahead_basis"].startswith("pushurl:"), ab
    assert ab["error"] is None

    # DISCRIMINATION: commits not yet pushed to the destination ARE drift.
    for i in range(4):
        (repo / f"u{i}.txt").write_text(f"{i}\n", encoding="utf-8")
        _run(repo, "add", f"u{i}.txt")
        _run(repo, *_GIT_ID, "commit", "-m", f"unpushed {i}")
    p.last_fetch_ts = 0.0                          # let the basis refresh
    events = p.check()
    assert len(events) == 1 and events[0].payload["ahead"] == 4
    assert events[0].payload["ahead_basis"].startswith("pushurl:")


def test_unreachable_pushurl_falls_back_to_the_fetch_ref_and_says_so(monkeypatch, tmp_path):
    _clear_env(monkeypatch)
    monkeypatch.setenv("GIT_DRIFT_AHEAD", "3")
    monkeypatch.setenv("GIT_DRIFT_TICKS_TO_FILE", "1")
    monkeypatch.setenv("GIT_DRIFT_DISK_PCT", "100")
    repo = _seed_repo(tmp_path, ahead=5)
    _run(repo, "config", "remote.origin.pushurl", str(tmp_path / "missing.git"))
    p = _probe(monkeypatch, repo)
    events = p.check()
    assert len(events) == 1 and events[0].payload["ahead"] == 5
    assert events[0].payload["ahead_basis"] == "origin/main"
    assert "unreachable" in (events[0].payload["ahead_behind_error"] or "")


def test_pushurl_credentials_never_reach_the_payload(monkeypatch, tmp_path):
    _clear_env(monkeypatch)
    repo = _seed_repo(tmp_path)
    _run(repo, "config", "remote.origin.pushurl",
         "https://user:s3cret-token@example.invalid/org/repo.git")
    p = _probe(monkeypatch, repo)
    basis = p._resolve_push_basis(repo)
    assert basis is not None and "s3cret" not in basis["url"]
    assert basis["url"].startswith("https://***@example.invalid/")


def test_push_basis_round_trips_with_state(tmp_path):
    p = WD.GitDriftProbe(_Ctx(tmp_path))
    p.push_basis = {"url": "/x/push.git", "tip": "abc123", "error": None}
    q = WD.GitDriftProbe(_Ctx(tmp_path))
    q.from_dict(p.to_dict())
    assert q.push_basis == p.push_basis
    q.from_dict({"push_basis": "garbage"})
    assert q.push_basis is None


# ── 4. POSITIVE CONTROL: behind (the cc-03 dormant-box shape) ────────────────

def test_positive_control_seeded_behind_fires(monkeypatch, tmp_path):
    _clear_env(monkeypatch)
    monkeypatch.setenv("GIT_DRIFT_BEHIND", "2")
    monkeypatch.setenv("GIT_DRIFT_TICKS_TO_FILE", "1")
    monkeypatch.setenv("GIT_DRIFT_DISK_PCT", "100")
    repo = _seed_repo(tmp_path, behind=4)
    p = _probe(monkeypatch, repo)
    events = p.check()
    assert len(events) == 1
    assert events[0].payload["behind"] == 4
    assert events[0].payload["ahead"] == 0
    assert any("behind=4" in b for b in events[0].payload["breaches"])


# ── 5. disk ──────────────────────────────────────────────────────────────────

def test_disk_breach_fires(monkeypatch, tmp_path):
    _clear_env(monkeypatch)
    monkeypatch.setenv("GIT_DRIFT_DISK_PCT", "80")
    monkeypatch.setenv("GIT_DRIFT_TICKS_TO_FILE", "1")
    monkeypatch.setattr(WD, "_disk_used_pct", lambda _p: 92.0)
    # Pinned LOW so this is a genuine breach under the both-conditions rule
    # (2026-08-22). Before that rule this test passed on the percentage alone,
    # and the unpinned real free space of the box running the suite silently
    # decided the outcome.
    monkeypatch.setattr(WD, "_disk_free_gib", lambda _p: 3.0)
    repo = _seed_repo(tmp_path)
    p = _probe(monkeypatch, repo)
    events = p.check()
    assert len(events) == 1
    assert events[0].payload["disk_used_pct"] == 92.0
    assert events[0].payload["disk_free_gib"] == 3.0
    # PIN THE `host-` PREFIX, not a bare `disk=` substring. The prior assertion
    # was `any("disk=92.0%" in b ...)`, which "host-disk=92.0%" ALSO satisfies —
    # so it survived the rename without noticing it, and would equally survive
    # the prefix being REMOVED again. That prefix is the whole point of the
    # change: shutil.disk_usage measures the filesystem CONTAINING the path,
    # which on a shared-fs container is the HOST volume, and a breach string
    # that does not say so becomes a goal title nobody can act on (guard-846;
    # guard-602 — assert the specific attribute you just wrote).
    # Back-ported from downstream prod 2026-08-23, where the assertion was
    # authored alongside the rename it pins.
    breach = next(b for b in events[0].payload["breaches"] if "disk=92.0%" in b)
    assert breach.startswith("host-disk=92.0%"), breach
    assert "HOST volume" in breach and "not reclaimable from inside" in breach


def test_disk_unreadable_is_not_a_breach(monkeypatch, tmp_path):
    """None means 'could not measure'. Treating it as a breach would alarm every
    platform where the call fails; treating it as 0% would be a false all-clear.
    It is neither — the metric is simply absent from the breach list."""
    _clear_env(monkeypatch)
    monkeypatch.setenv("GIT_DRIFT_TICKS_TO_FILE", "1")
    monkeypatch.setattr(WD, "_disk_used_pct", lambda _p: None)
    repo = _seed_repo(tmp_path)
    p = _probe(monkeypatch, repo)
    assert p.check() == []


def test_disk_used_pct_is_df_style(tmp_path):
    """df's Use% is used/(used+avail), which excludes root-reserved blocks and is
    both what a human sees and the more conservative reading."""
    pct = WD._disk_used_pct(tmp_path)
    assert pct is None or 0.0 <= pct <= 100.0


# ── 6-7. carrier axis ────────────────────────────────────────────────────────

def test_carrier_axis_skips_when_liveness_unreadable(monkeypatch, tmp_path):
    """An unreadable liveness source must SKIP, never count.

    Counting a CLOSED Body's ref is the false positive g-115-6128's first draft
    fell into: that history is frozen by design, not unconsumed work. The skip
    must also be VISIBLE in the payload — a probe that declines to run and says
    nothing reports success by default."""
    _clear_env(monkeypatch)
    monkeypatch.setenv("GIT_DRIFT_TICKS_TO_FILE", "1")
    monkeypatch.setenv("GIT_DRIFT_DISK_PCT", "100")
    monkeypatch.setattr(WD, "_live_body_sids", lambda _w: None)
    repo = _seed_repo(tmp_path)
    p = WD.GitDriftProbe(_Ctx(repo))
    result = p._carrier_depths(repo)
    assert result["skipped"] is True
    assert result["max_unconsumed"] is None
    assert result["reason"], "a skip with no recorded reason is an invisible silence"


def test_carrier_axis_counts_live_sids_only(monkeypatch, tmp_path):
    """A live Body's ref is counted; a closed Body's identically-shaped ref is not."""
    _clear_env(monkeypatch)
    repo = _seed_repo(tmp_path, ahead=3)
    head = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"],
                          capture_output=True, text=True, timeout=60).stdout.strip()
    live_sid = "11111111-aaaa-4bbb-8ccc-000000000001"
    dead_sid = "22222222-aaaa-4bbb-8ccc-000000000002"
    for sid in (live_sid, dead_sid):
        _run(repo, "update-ref", f"refs/workers/testagent/{sid}", head)

    monkeypatch.setattr(WD, "_live_body_sids", lambda _w: {live_sid})
    p = WD.GitDriftProbe(_Ctx(repo))
    result = p._carrier_depths(repo)
    assert result["skipped"] is False
    sids = [r["sid"] for r in result["refs"]]
    assert sids == [live_sid], f"closed-body ref must be skipped, got {sids}"
    assert result["max_unconsumed"] == 3


# ── 8. episode dedup ─────────────────────────────────────────────────────────

def test_ticks_to_file_dedups_the_episode(monkeypatch, tmp_path):
    """The probe runs every iteration-close. A sustained breach must emit ONCE."""
    _clear_env(monkeypatch)
    monkeypatch.setenv("GIT_DRIFT_AHEAD", "2")
    monkeypatch.setenv("GIT_DRIFT_TICKS_TO_FILE", "2")
    monkeypatch.setenv("GIT_DRIFT_DISK_PCT", "100")
    repo = _seed_repo(tmp_path, ahead=5)
    p = _probe(monkeypatch, repo)
    assert p.check() == [], "tick 1 is below ticks_to_file — must not fire yet"
    fired = p.check()
    assert len(fired) == 1, "tick 2 reaches ticks_to_file — must fire once"
    assert p.check() == [], "tick 3 is the same episode — must stay quiet"
    assert p.consecutive_breach == 3


# ── 9. the release path (guard-3419) ─────────────────────────────────────────

def test_clear_emits_cleared_and_releases_the_lease(monkeypatch, tmp_path):
    """A dedup keyed on open-goal existence is a LEASE. Without a release path it
    disables the detector permanently — MirrorWedgeProbe learned this with three
    goals open at 7, 14 and 17 days."""
    _clear_env(monkeypatch)
    monkeypatch.setenv("GIT_DRIFT_AHEAD", "2")
    monkeypatch.setenv("GIT_DRIFT_TICKS_TO_FILE", "1")
    monkeypatch.setenv("GIT_DRIFT_DISK_PCT", "100")
    repo = _seed_repo(tmp_path, ahead=5)
    p = _probe(monkeypatch, repo)
    assert len(p.check()) == 1 and p.fired is True

    closes: list[bool] = []
    monkeypatch.setattr(p, "_close_drift_goal",
                        lambda: (closes.append(True) or {"attempted": True,
                                                         "closed": ["g-test-01"],
                                                         "held": [],
                                                         "detail": "closed g-test-01"}))
    monkeypatch.setenv("GIT_DRIFT_AHEAD", "500")  # condition resolves
    events = p.check()
    assert closes == [True], "the release path must run when the drift clears"
    assert len(events) == 1
    assert events[0].event == "git_drift_cleared"
    assert events[0].severity == "info"
    assert p.fired is False and p.consecutive_breach == 0


def test_close_path_is_not_gated_on_fired(monkeypatch, tmp_path):
    """`fired` lives in a box-local, ephemeral state file. A reset would make a
    goal filed by a previous episode unclosable forever, which is the same
    filed-never-closed defect one level up."""
    _clear_env(monkeypatch)
    monkeypatch.setenv("GIT_DRIFT_DISK_PCT", "100")
    monkeypatch.setenv("GIT_DRIFT_AHEAD", "500")
    repo = _seed_repo(tmp_path, ahead=1)
    p = _probe(monkeypatch, repo, no_escalate=False)
    monkeypatch.setattr(p, "_close_drift_goal",
                        lambda: {"attempted": True, "closed": ["g-test-02"],
                                 "held": [], "detail": "closed g-test-02"})
    assert p.fired is False  # never fired in this process
    events = p.check()
    assert len(events) == 1 and events[0].event == "git_drift_cleared"


# ── 10. tick-mode state ──────────────────────────────────────────────────────

def test_state_round_trips(tmp_path):
    p = WD.GitDriftProbe(_Ctx(tmp_path))
    p.consecutive_breach, p.fired, p.last_fetch_ts = 4, True, 1234.5
    q = WD.GitDriftProbe(_Ctx(tmp_path))
    q.from_dict(p.to_dict())
    assert (q.consecutive_breach, q.fired, q.last_fetch_ts) == (4, True, 1234.5)


def test_from_dict_tolerates_garbage(tmp_path):
    p = WD.GitDriftProbe(_Ctx(tmp_path))
    p.from_dict({"consecutive_breach": None, "fired": None, "last_fetch_ts": "nope"})
    assert (p.consecutive_breach, p.fired, p.last_fetch_ts) == (0, False, 0.0)


# ── 11. registration ─────────────────────────────────────────────────────────

def test_registered_in_build_probes(tmp_path):
    ctx = WD.WatchdogContext(agent_name="testagent", agent_dir=tmp_path,
                             project_root_path=tmp_path)
    assert "git-drift" in {p.name for p in WD.build_probes(ctx)}


def test_registered_for_worker_bodies(tmp_path):
    """cc-07 (342 ahead) and cc-08 (223 unpushed) were not reducers. A worker has
    the same checkout, the same host disk, and pushes its own carrier ref."""
    assert "git-drift" in WD.WORKER_SAFE_PROBES
    ctx = WD.WatchdogContext(agent_name="testagent", agent_dir=tmp_path,
                             project_root_path=tmp_path, body_role="worker")
    assert "git-drift" in {p.name for p in WD.build_probes(ctx)}


def test_worker_safe_names_all_resolve(tmp_path):
    """A typo'd filter is indistinguishable from a working one at the call site —
    the hyphen-vs-underscore lesson that silently registered 1 probe of 5."""
    ctx = WD.WatchdogContext(agent_name="testagent", agent_dir=tmp_path,
                             project_root_path=tmp_path)
    real = {p.name for p in WD.build_probes(ctx)}
    assert WD.WORKER_SAFE_PROBES <= real, WD.WORKER_SAFE_PROBES - real


# ── 12. fail-open ────────────────────────────────────────────────────────────

def test_non_git_directory_is_silent(monkeypatch, tmp_path):
    _clear_env(monkeypatch)
    monkeypatch.setenv("GIT_DRIFT_TICKS_TO_FILE", "1")
    plain = tmp_path / "not-a-repo"
    plain.mkdir()
    p = _probe(monkeypatch, plain)
    assert p.check() == []


# ---------------------------------------------------------------------------
# Disk breach requires BOTH a percentage over threshold AND an absolute free
# floor (2026-08-22). A bare percentage filed five HIGH goals in one hour for a
# 905 GiB volume with 169 GiB free.
# ---------------------------------------------------------------------------

def test_disk_free_floor_is_configured():
    cfg = WD._git_drift_config()
    assert cfg["disk_free_floor_gib"] == 15


def test_large_volume_over_pct_but_plenty_free_does_not_breach(monkeypatch, tmp_path):
    """THE 2026-08-22 FALSE ALARM, verbatim: 905 GiB at 81% = 169 GiB free.
    Five HIGH goals in one hour across four containers, every one correctly
    ignored. Drives the real probe -- an earlier draft of this test recomputed
    the threshold expression by hand, which asserts nothing about the code."""
    _clear_env(monkeypatch)
    monkeypatch.setenv("GIT_DRIFT_DISK_PCT", "80")
    monkeypatch.setenv("GIT_DRIFT_TICKS_TO_FILE", "1")
    monkeypatch.setattr(WD, "_disk_used_pct", lambda _p: 81.0)
    monkeypatch.setattr(WD, "_disk_free_gib", lambda _p: 169.0)
    repo = _seed_repo(tmp_path)
    p = _probe(monkeypatch, repo)
    assert p.check() == []


def test_small_volume_over_pct_and_low_free_still_breaches(monkeypatch, tmp_path):
    """The case the percentage exists for: a 40 GiB root at 97% = 1.2 GiB free.
    The absolute floor must not cost us this."""
    _clear_env(monkeypatch)
    monkeypatch.setenv("GIT_DRIFT_DISK_PCT", "80")
    monkeypatch.setenv("GIT_DRIFT_TICKS_TO_FILE", "1")
    monkeypatch.setattr(WD, "_disk_used_pct", lambda _p: 97.0)
    monkeypatch.setattr(WD, "_disk_free_gib", lambda _p: 1.2)
    repo = _seed_repo(tmp_path)
    events = _probe(monkeypatch, repo).check()
    assert len(events) == 1
    assert any("1.2GiB free" in b for b in events[0].payload["breaches"])


def test_unreadable_free_lets_percentage_speak_alone(monkeypatch, tmp_path):
    """None free must not SUPPRESS -- it cannot confirm headroom, so the
    percentage is allowed to fire on its own."""
    _clear_env(monkeypatch)
    monkeypatch.setenv("GIT_DRIFT_DISK_PCT", "80")
    monkeypatch.setenv("GIT_DRIFT_TICKS_TO_FILE", "1")
    monkeypatch.setattr(WD, "_disk_used_pct", lambda _p: 95.0)
    monkeypatch.setattr(WD, "_disk_free_gib", lambda _p: None)
    repo = _seed_repo(tmp_path)
    assert len(_probe(monkeypatch, repo).check()) == 1


def test_disk_free_gib_reads_real_filesystem(tmp_path):
    got = WD._disk_free_gib(tmp_path)
    assert got is not None and got > 0


def test_disk_free_gib_returns_none_on_error(monkeypatch):
    monkeypatch.setattr(WD.shutil, "disk_usage",
                        lambda p: (_ for _ in ()).throw(OSError("gone")))
    assert WD._disk_free_gib(Path(".")) is None


# ── 10. the fired-latch re-validation () ───────────────────────────

def test_persistent_breach_reopens_latch_and_refiles(monkeypatch, tmp_path):
    """: the `fired` latch MUST re-arm while the breach persists.

    `fired` is written False only in the CLEARED branch, so during a persistent
    breach the probe never writes the negative -- a latch by guard-4870's
    definition ("a store written ONLY inside its own fire condition"). Once
    fired, if the covering goal is closed (or never landed) while the breach
    continues, the box is breached + un-goaled + UN-REFILEABLE, because
    `not self.fired` short-circuits BEFORE _file_drift_goal()'s own dedup is
    ever reached. A latched detector has silently stopped detecting, which is
    worse than an absent one: the fleet reads the quiet as health.

    Models the exact latched state -- the breach never clears AND the filer
    would now succeed (no open goal covers this box any more).

    The interval is READ OFF THE CONFIG, never hardcoded. GitDriftProbe takes
    its thresholds from a config dict rather than class constants (the reason
    this fix is a config key and the twin's is a class constant), so the test
    reads it the same way the probe does -- guard-3560 step 3, a value
    enshrined in a test that then blocks its own correction.
    """
    _clear_env(monkeypatch)
    monkeypatch.setenv("GIT_DRIFT_AHEAD", "2")
    monkeypatch.setenv("GIT_DRIFT_TICKS_TO_FILE", "2")
    monkeypatch.setenv("GIT_DRIFT_TICKS_TO_REVALIDATE", "5")
    monkeypatch.setenv("GIT_DRIFT_DISK_PCT", "100")

    N = WD._git_drift_config()["ticks_to_revalidate"]
    assert N > WD._git_drift_config()["ticks_to_file"], \
        "re-validation must outlast the fire threshold, or every tick re-files"

    repo = _seed_repo(tmp_path, ahead=5)
    p = _probe(monkeypatch, repo)

    filed: list[int] = []
    monkeypatch.setattr(p, "_file_drift_goal",
                        lambda payload: (filed.append(1) or
                                         {"filed": True, "dedup": False,
                                          "goal_id": f"g-test-{len(filed):02d}"}))

    for _ in range(N - 1):
        p.check()
    assert len(filed) == 1, \
        "episode dedup must hold BETWEEN re-validations -- no respam"
    assert p.fired is True

    p.check()                                   # tick N -- the re-validation tick
    assert len(filed) == 2, (
        "latch must re-open so the filer can re-decide; without this a box stays "
        "breached + un-goaled forever (the twin was measured at 981 ticks)")


def test_revalidation_does_not_respam_while_goal_still_open(monkeypatch, tmp_path):
    """The BOUND on the re-arm: when a goal IS still open the filer returns
    dedup, so re-validation costs one open-goal read per N breaching ticks and
    creates NO second goal. This is what keeps the re-arm from reintroducing the
    spam that test_ticks_to_file_dedups_the_episode pins.
    """
    _clear_env(monkeypatch)
    monkeypatch.setenv("GIT_DRIFT_AHEAD", "2")
    monkeypatch.setenv("GIT_DRIFT_TICKS_TO_FILE", "2")
    monkeypatch.setenv("GIT_DRIFT_TICKS_TO_REVALIDATE", "5")
    monkeypatch.setenv("GIT_DRIFT_DISK_PCT", "100")

    N = WD._git_drift_config()["ticks_to_revalidate"]
    repo = _seed_repo(tmp_path, ahead=5)
    p = _probe(monkeypatch, repo)

    attempts: list[int] = []
    monkeypatch.setattr(p, "_file_drift_goal",
                        lambda payload: (attempts.append(1) or
                                         {"filed": False, "dedup": True,
                                          "goal_id": None,
                                          "error": "open goal exists (dedup)"}))

    for _ in range(2 * N + 1):
        p.check()
    # Exactly: the initial fire at ticks_to_file, then re-validation at tick N
    # and tick 2N. Three store consultations across 2N+1 ticks -- not one per tick.
    assert len(attempts) == 3, \
        f"expected 3 bounded consultations, got {len(attempts)}"
    assert p.fired is True


def test_revalidate_zero_restores_fire_once_behaviour(monkeypatch, tmp_path):
    """The documented off-switch. `ticks_to_revalidate: 0` must not crash on a
    modulo-by-zero and must reproduce the pre-fix semantics exactly -- fire
    once, then stay quiet for the whole episode.

    This is the POSITIVE CONTROL for the two tests above: it pins that they are
    measuring the re-validation and not some unrelated re-entry.
    """
    _clear_env(monkeypatch)
    monkeypatch.setenv("GIT_DRIFT_AHEAD", "2")
    monkeypatch.setenv("GIT_DRIFT_TICKS_TO_FILE", "2")
    monkeypatch.setenv("GIT_DRIFT_TICKS_TO_REVALIDATE", "0")
    monkeypatch.setenv("GIT_DRIFT_DISK_PCT", "100")

    repo = _seed_repo(tmp_path, ahead=5)
    p = _probe(monkeypatch, repo)

    filed: list[int] = []
    monkeypatch.setattr(p, "_file_drift_goal",
                        lambda payload: (filed.append(1) or
                                         {"filed": True, "dedup": False,
                                          "goal_id": "g-test-01"}))

    for _ in range(25):
        p.check()
    assert len(filed) == 1, \
        "with re-validation disabled the episode must fire exactly once"
    assert p.fired is True


def test_revalidate_interval_matches_the_twin_probe(monkeypatch):
    """ fresh-eyes finding: the ALIGNMENT was a comment, not a test.

    GitDriftProbe reads `ticks_to_revalidate` from config and MirrorWedgeProbe
    reads WEDGED_TICKS_TO_REVALIDATE off the class -- each correctly sourced
    (guard-3560), and nothing whatsoever tied the two VALUES together. So the
    stated property ("the twin probes re-file on ONE cadence rather than two
    that drift apart") could be broken by editing either side alone, silently,
    with every existing test still green.

    That is the guard-5163 shape: a claimed property no assertion can falsify.
    This pins it. If the two are intentionally decoupled later, delete this test
    DELIBERATELY and drop the alignment claim from the config comment and from
    aspirations.yaml in the same change -- do not just retune one number.
    """
    _clear_env(monkeypatch)   # env overrides must not mask a real config drift
    cfg_interval = WD._git_drift_config()["ticks_to_revalidate"]
    twin_interval = WD.MirrorWedgeProbe.WEDGED_TICKS_TO_REVALIDATE
    assert cfg_interval == twin_interval, (
        f"git_drift.ticks_to_revalidate={cfg_interval} has drifted from "
        f"MirrorWedgeProbe.WEDGED_TICKS_TO_REVALIDATE={twin_interval}; the twin "
        "probes no longer re-file on one cadence"
    )


# ── 13. : graded priority, raise in place, the box, the clear mark ─
#
# Measured 2026-10-28: 17 visible filings in 7 days on 14 boxes, all HIGH; 13
# were ahead 26-32 against >25. Box-less titles let a triage skip 8 boxes as
# duplicates of one goal, and a box hovering at the threshold (cc-08: 28, 26,
# 26) filed again each time it crossed, because the goal was retired on the
# first tick under it.

def test_the_grade_and_the_clear_mark_have_env_overrides(monkeypatch):
    _clear_env(monkeypatch)
    monkeypatch.setenv("GIT_DRIFT_AHEAD_HIGH_MULTIPLE", "3")
    monkeypatch.setenv("GIT_DRIFT_CLEAR_RATIO", "0.5")
    cfg = WD._git_drift_config()
    assert cfg["ahead_high_multiple"] == 3 and cfg["clear_ratio"] == 0.5


def _graded_probe(monkeypatch, tmp_path, *, ahead=0, behind=0, carrier_max=None):
    """A probe with pinned readings and the DEFAULT thresholds, so the grade is
    tested at the goal's own numbers. The filer stub records each payload."""
    _clear_env(monkeypatch)
    monkeypatch.setenv("GIT_DRIFT_TICKS_TO_FILE", "1")
    monkeypatch.setenv("GIT_DRIFT_DISK_PCT", "100")
    p = _probe(monkeypatch, _seed_repo(tmp_path))
    monkeypatch.setattr(p, "_ahead_behind", lambda root: {
        "ahead": ahead, "behind": behind, "ahead_basis": "origin/main", "error": None})
    if carrier_max is not None:
        monkeypatch.setattr(p, "_carrier_depths", lambda root: {
            "skipped": False, "reason": None, "max_unconsumed": carrier_max,
            "refs": [{"ref": "refs/workers/testagent/s1", "sid": "s1",
                      "unconsumed": carrier_max}]})
    filed: list[dict] = []
    monkeypatch.setattr(p, "_file_drift_goal",
                        lambda payload: (filed.append(payload) or
                                         {"filed": True, "goal_id": "g-test-01",
                                          "error": None}))
    return p, filed


@pytest.mark.parametrize("ahead,behind,want", [
    (28, 0, "MEDIUM"),   # the mild band
    (49, 0, "MEDIUM"),
    (50, 0, "HIGH"),     # ahead_high_multiple x ahead_threshold, inclusive
    (60, 0, "HIGH"),
    (0, 501, "HIGH"),    # any behind breach
])
def test_the_filing_is_graded(monkeypatch, tmp_path, ahead, behind, want):
    p, filed = _graded_probe(monkeypatch, tmp_path, ahead=ahead, behind=behind)
    events = p.check()
    assert len(events) == 1 and len(filed) == 1
    assert filed[0]["priority"] == want, filed[0]["breaches"]
    assert p.filed_priority == want


def test_a_box_that_merged_this_morning_files_nothing(monkeypatch, tmp_path):
    """2026-12-27: main takes 26 to 68 commits an hour, so the old limit of 50 was normal running."""
    p, filed = _graded_probe(monkeypatch, tmp_path, behind=500)
    assert p.check() == [] and filed == []


def test_a_disk_breach_files_high(monkeypatch, tmp_path):
    p, filed = _graded_probe(monkeypatch, tmp_path)
    monkeypatch.setenv("GIT_DRIFT_DISK_PCT", "80")
    monkeypatch.setattr(WD, "_disk_used_pct", lambda _p: 92.0)
    monkeypatch.setattr(WD, "_disk_free_gib", lambda _p: 3.0)
    assert len(p.check()) == 1 and filed[0]["priority"] == "HIGH"


def test_a_carrier_only_breach_files_medium(monkeypatch, tmp_path):
    p, filed = _graded_probe(monkeypatch, tmp_path, carrier_max=150)
    assert len(p.check()) == 1
    assert filed[0]["breaches"] == ["live-carrier-unconsumed=150 (>100)"]
    assert filed[0]["priority"] == "MEDIUM"


def test_crossing_into_the_high_band_reaches_the_filer_once(monkeypatch, tmp_path):
    """Real git: 3 ahead over a threshold of 2 is MEDIUM; one more commit makes
    4 = 2 x 2, HIGH. The latch re-opens once so the filer's dedup branch can
    raise the open goal; later HIGH ticks stay quiet."""
    _clear_env(monkeypatch)
    monkeypatch.setenv("GIT_DRIFT_AHEAD", "2")
    monkeypatch.setenv("GIT_DRIFT_TICKS_TO_FILE", "1")
    monkeypatch.setenv("GIT_DRIFT_DISK_PCT", "100")
    repo = _seed_repo(tmp_path, ahead=3)
    p = _probe(monkeypatch, repo)
    calls: list[str] = []

    def filer(payload):
        calls.append(payload["priority"])
        if len(calls) == 1:
            return {"filed": True, "goal_id": "g-test-01", "error": None}
        return {"filed": False, "dedup": True, "goal_id": "g-test-01",
                "raised": ["g-test-01"], "raise_failed": []}
    monkeypatch.setattr(p, "_file_drift_goal", filer)

    assert len(p.check()) == 1 and calls == ["MEDIUM"]
    assert p.check() == [] and calls == ["MEDIUM"], "same band: the latch holds"
    (repo / "x.txt").write_text("x\n", encoding="utf-8")
    _run(repo, "add", "x.txt")
    _run(repo, *_GIT_ID, "commit", "-m", "one more")
    events = p.check()
    assert calls == ["MEDIUM", "HIGH"], calls
    assert len(events) == 1 and events[0].payload["goal"]["raised"] == ["g-test-01"]
    assert p.filed_priority == "HIGH"
    assert p.check() == [] and calls == ["MEDIUM", "HIGH"], "raised once, not every tick"


def test_a_failed_raise_is_retried_next_tick(monkeypatch, tmp_path):
    p, _ = _graded_probe(monkeypatch, tmp_path, ahead=60)
    p.fired, p.filed_priority = True, "MEDIUM"
    tries: list[int] = []
    monkeypatch.setattr(p, "_file_drift_goal",
                        lambda payload: (tries.append(1) or
                                         {"filed": False, "dedup": True, "goal_id": None,
                                          "raised": [], "raise_failed": ["g-med"]}))
    p.check()
    p.check()
    assert len(tries) == 2 and p.filed_priority == "MEDIUM"


_PAYLOAD = {"breaches": ["ahead=60 (>25)"], "consecutive_breach": 2, "branch": "main",
            "ahead": 60, "behind": 0, "disk_used_pct": 40, "fetched_this_tick": True,
            "carrier_refs": []}


def _real_filer(monkeypatch, tmp_path, *, open_goals):
    """The REAL _file_drift_goal over stubbed stores and subprocess: nothing
    reaches a real queue (guard-1094). Returns the probe, every subprocess call,
    and every open_goal_records read."""
    import pointer_freshness as pf
    monkeypatch.setitem(sys.modules, "_paths",
                        types.SimpleNamespace(WORLD_DIR=str(tmp_path / "world")))
    monkeypatch.setitem(sys.modules, "_runtime_bash", types.SimpleNamespace(BASH="bash"))
    monkeypatch.setattr(WD, "_box_id", lambda: "cc-test")
    monkeypatch.setattr(WD, "_lane_pin_box_local_surface", lambda *a: None)
    monkeypatch.setattr(pf, "open_goal_exists", lambda *a, **k: bool(open_goals))
    reads: list[int] = []
    monkeypatch.setattr(pf, "open_goal_records",
                        lambda *a: (reads.append(1), list(open_goals))[1])
    runs: list[dict] = []

    def runner(argv, **kw):
        runs.append({"argv": argv, "input": kw.get("input")})
        return types.SimpleNamespace(returncode=0, stdout='{"id": "g-new"}', stderr="")
    monkeypatch.setattr(WD.subprocess, "run", runner)
    return WD.GitDriftProbe(_Ctx(tmp_path)), runs, reads


def test_a_high_reading_raises_the_open_medium_goal_in_place(monkeypatch, tmp_path):
    p, runs, _ = _real_filer(monkeypatch, tmp_path, open_goals=[
        {"id": "g-med", "priority": "MEDIUM", "_source": "world"},
        {"id": "g-high", "priority": "HIGH", "_source": "world"}])
    out = p._file_drift_goal(dict(_PAYLOAD, priority="HIGH"))
    assert out["dedup"] is True and out["goal_id"] == "g-med"
    assert out["raised"] == ["g-med"] and out["raise_failed"] == []
    # One write, and it is the raise: no second goal is filed.
    assert [r["argv"][1:] for r in runs] == [
        ["core/scripts/aspirations-update-goal.sh", "g-med", "priority", "HIGH",
         "--source", "world"]]


@pytest.mark.parametrize("grade", ["MEDIUM", None])
def test_a_medium_or_ungraded_dedup_raises_nothing(monkeypatch, tmp_path, grade):
    """None is a caller that predates the grade (the lease tests' fixtures):
    its dedup must not even read the open records."""
    p, runs, reads = _real_filer(monkeypatch, tmp_path,
                                 open_goals=[{"id": "g-med", "priority": "MEDIUM"}])
    payload = dict(_PAYLOAD) if grade is None else dict(_PAYLOAD, priority=grade)
    out = p._file_drift_goal(payload)
    assert out["dedup"] is True and "raised" not in out
    assert runs == [] and reads == []


@pytest.mark.parametrize("grade,want", [("MEDIUM", "MEDIUM"), ("HIGH", "HIGH"),
                                        (None, "HIGH")])
def test_the_filed_goal_names_the_box_and_carries_the_grade(monkeypatch, tmp_path,
                                                            grade, want):
    p, runs, _ = _real_filer(monkeypatch, tmp_path, open_goals=[])
    payload = dict(_PAYLOAD) if grade is None else dict(_PAYLOAD, priority=grade)
    assert p._file_drift_goal(payload)["filed"] is True
    body = json.loads(runs[-1]["input"])
    assert body["title"].startswith(
        "Investigate: git/capacity drift on testagent's box [cc-test] — ahead=60"), body["title"]
    assert "box [cc-test] breached" in body["description"]
    assert body["origin_signal"].endswith("-on-cc-test")
    assert body["priority"] == want


def test_a_reading_between_the_clear_mark_and_the_threshold_holds_the_goal(monkeypatch,
                                                                         tmp_path):
    _clear_env(monkeypatch)
    monkeypatch.setenv("GIT_DRIFT_AHEAD", "4")
    monkeypatch.setenv("GIT_DRIFT_TICKS_TO_FILE", "1")
    monkeypatch.setenv("GIT_DRIFT_DISK_PCT", "100")
    repo = _seed_repo(tmp_path, ahead=5)
    p = _probe(monkeypatch, repo)
    closes: list[int] = []
    monkeypatch.setattr(p, "_close_drift_goal",
                        lambda: (closes.append(1) or
                                 {"attempted": True, "closed": ["g-test-01"],
                                  "held": [], "detail": "closed g-test-01"}))
    assert len(p.check()) == 1 and p.fired is True

    monkeypatch.setenv("GIT_DRIFT_AHEAD", "6")   # 5: under 6, over the mark 4.8
    assert p.check() == [] and closes == []
    assert p.fired is True and p.consecutive_breach == 0

    monkeypatch.setenv("GIT_DRIFT_AHEAD", "7")   # 5: at or below the mark 5.6
    events = p.check()
    assert closes == [1] and len(events) == 1
    assert events[0].event == "git_drift_cleared"
    assert p.fired is False and p.filed_priority is None


def test_clear_ratio_one_restores_the_single_threshold(monkeypatch, tmp_path):
    _clear_env(monkeypatch)
    monkeypatch.setenv("GIT_DRIFT_AHEAD", "4")
    monkeypatch.setenv("GIT_DRIFT_TICKS_TO_FILE", "1")
    monkeypatch.setenv("GIT_DRIFT_DISK_PCT", "100")
    monkeypatch.setenv("GIT_DRIFT_CLEAR_RATIO", "1")
    repo = _seed_repo(tmp_path, ahead=5)
    p = _probe(monkeypatch, repo)
    assert len(p.check()) == 1
    monkeypatch.setenv("GIT_DRIFT_AHEAD", "6")
    events = p.check()
    assert len(events) == 1 and events[0].event == "git_drift_cleared"


def test_filed_priority_round_trips_and_tolerates_garbage(tmp_path):
    p = WD.GitDriftProbe(_Ctx(tmp_path))
    p.filed_priority = "MEDIUM"
    q = WD.GitDriftProbe(_Ctx(tmp_path))
    q.from_dict(p.to_dict())
    assert q.filed_priority == "MEDIUM"
    for junk in (None, "LOW", 3, ["HIGH"]):
        q.from_dict({"filed_priority": junk})
        assert q.filed_priority is None


# ── 11. the box pin () ────────────────────────────────────────────
# `intended_agent` names the AGENT and one agent runs Bodies on many boxes, so a
# goal only the filing box can act on was claimed and held for hours elsewhere
# (4 cross-box holds on 2026-11-02, the longest 7.8 h). The pin is a structured
# `host_is` precondition: the selector drops the goal from every other box.

def _filed_body(monkeypatch, tmp_path) -> dict:
    p, runs, _ = _real_filer(monkeypatch, tmp_path, open_goals=[])
    assert p._file_drift_goal(dict(_PAYLOAD))["filed"] is True
    return json.loads(runs[-1]["input"])


def test_the_filed_goal_is_pinned_to_the_box_that_filed_it(monkeypatch, tmp_path):
    body = _filed_body(monkeypatch, tmp_path)
    assert body["verification"] == {"preconditions": [
        {"id": "pc-host-cc-test", "type": "host_is", "host": "cc-test",
         "box_local": True}]}


def test_the_filed_pin_passes_on_its_own_box_and_fails_on_every_other(monkeypatch, tmp_path):
    """The filer's own output, through the real evaluator the selector calls."""
    import _session_telemetry
    import predicate
    pin = _filed_body(monkeypatch, tmp_path)["verification"]["preconditions"][0]
    for here, want in (("cc-test", True), ("CC-TEST", True), ("zc-05", False),
                       ("cc-tes", False), ("unknown", False)):
        monkeypatch.setattr(_session_telemetry, "_machine_id", lambda h=here: h)
        r = predicate.evaluate(dict(pin))
        assert r.passed is want and r.evaluable is True, (here, r)


def test_a_box_with_no_identity_files_unpinned(monkeypatch, tmp_path):
    """"unknown" names no box. A pin to it would hide the goal from every box that
    CAN resolve a name, so it files as it did before the pin existed."""
    p, runs, _ = _real_filer(monkeypatch, tmp_path, open_goals=[])
    monkeypatch.setattr(WD, "_box_id", lambda: "unknown")
    assert p._file_drift_goal(dict(_PAYLOAD))["filed"] is True
    assert "verification" not in json.loads(runs[-1]["input"])


def test_the_pinned_body_passes_the_stores_own_validator(monkeypatch, tmp_path):
    import aspirations
    body = _filed_body(monkeypatch, tmp_path)
    aspirations.validate_verification(body["verification"], "g-pin-01")


def test_the_probe_still_retires_a_pinned_goal_once_its_box_is_clean(monkeypatch, tmp_path):
    """The pin changes who is OFFERED the goal, not who may CLOSE it. The stored
    record is the filer's own output (pending, unclaimed), and the REAL close path
    (pf.open_goal_records + pf.is_retirable) finds it and retires it as `skipped`."""
    with monkeypatch.context() as m:
        filed = _filed_body(m, tmp_path)
    assert filed["verification"]["preconditions"][0]["type"] == "host_is"
    world = tmp_path / "world"
    world.mkdir()
    goal = dict(filed, id="g-pinned-01", status="pending")
    (world / "aspirations.jsonl").write_text(
        json.dumps({"id": "asp-115", "goals": [goal]}) + "\n", encoding="utf-8")

    monkeypatch.setitem(sys.modules, "_paths", types.SimpleNamespace(WORLD_DIR=str(world)))
    monkeypatch.setitem(sys.modules, "_runtime_bash", types.SimpleNamespace(BASH="bash"))
    monkeypatch.setattr(WD, "_box_id", lambda: "cc-test")
    calls: list[list] = []

    def runner(argv, **kw):
        calls.append(argv)
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")
    monkeypatch.setattr(WD.subprocess, "run", runner)

    out = WD.GitDriftProbe(_Ctx(tmp_path))._close_drift_goal()
    assert out["closed"] == ["g-pinned-01"] and out["held"] == [], out
    assert [(c[2], c[3]) for c in calls] == [("g-pinned-01", "outcome_note"),
                                              ("g-pinned-01", "skip_kind"),
                                              ("g-pinned-01", "status")]
    assert [c[4] for c in calls[1:]] == ["cleared", "skipped"]


# ── 14.  — `ahead` counts WORK, not bookkeeping ───────────────────
#
# A worker Body runs `iteration-push --no-push`: its box never publishes the shared
# branch, so raw `ahead` grows by one integration merge per pass plus a self-heal
# commit for the churn that merge would refuse over. Measured on one worker box 2026-11-05:
# 56 ahead = 36 merges + 20 self-heal + 0 work commits, made over 41 h. The goal
# the probe filed for it could never be discharged by the Body it was filed for, so
# every pass claimed and released it. `ahead` is now the non-merge commits that are
# not iteration-push's own pre-merge self-heal commits; the payload keeps the old
# count as `ahead_raw`.

_SELF_HEAL = ("chore(alpha): pre-merge self-namespace churn "
              "(iteration-push self-heal, g-115-2249)")


def _commit_file(repo: Path, rel: str, subject: str) -> None:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(f"{subject}\n")
    _run(repo, "add", rel)
    _run(repo, *_GIT_ID, "commit", "-m", subject)


def _integrate(tmp_path: Path, repo: Path, merges: int) -> None:
    """`merges` real integration merges, made the way iteration-push makes them:
    the remote advances, the box fetches, then merges origin/main into its own
    main. Each is a merge commit that origin/main does not hold."""
    other = tmp_path / "other"
    if not other.exists():
        subprocess.run(["git", "clone", "-q", str(tmp_path / "remote.git"), str(other)],
                       capture_output=True, text=True, timeout=60, check=True)
    for i in range(merges):
        _commit_file(other, f"upstream/u{i}.txt", f"upstream {i}")
        _run(other, "push", "-q", "origin", "main")
        _run(repo, "fetch", "-q", "origin", "main")
        _run(repo, *_GIT_ID, "merge", "--no-ff", "--no-edit", "origin/main")


def _bookkeeping_repo(tmp_path: Path, *, self_heal: int, merges: int) -> Path:
    repo = _seed_repo(tmp_path)
    for _ in range(self_heal):
        _commit_file(repo, "agents/alpha/changelog.jsonl", _SELF_HEAL)
    _integrate(tmp_path, repo, merges)
    return repo


def _ahead_env(monkeypatch, threshold: int = 3) -> None:
    _clear_env(monkeypatch)
    monkeypatch.setenv("GIT_DRIFT_AHEAD", str(threshold))
    monkeypatch.setenv("GIT_DRIFT_TICKS_TO_FILE", "1")
    monkeypatch.setenv("GIT_DRIFT_DISK_PCT", "100")  # isolate the git axis


def test_merges_and_self_heal_commits_are_not_ahead(monkeypatch, tmp_path):
    """POSITIVE CONTROL for the fix (): a worker box that has done
    nothing but integrate and self-heal reads 0 ahead though its raw count is far
    past the threshold, and stays silent."""
    _ahead_env(monkeypatch)
    repo = _bookkeeping_repo(tmp_path, self_heal=5, merges=4)
    p = _probe(monkeypatch, repo)
    ab = p._ahead_behind(repo)
    assert (ab["ahead"], ab["ahead_raw"], ab["behind"]) == (0, 9, 0), ab
    assert p.check() == []


def test_real_commits_still_fire_beside_the_bookkeeping(monkeypatch, tmp_path):
    """DISCRIMINATION: the same repo plus 4 real commits fires on exactly those 4
    and the payload still carries the raw count. A fix that silenced the axis
    would pass the test above and fail this one."""
    _ahead_env(monkeypatch)
    repo = _bookkeeping_repo(tmp_path, self_heal=5, merges=4)
    for i in range(4):
        _commit_file(repo, f"core/scripts/real{i}.py", f"fix(g-1-0{i}): a real change")
    events = _probe(monkeypatch, repo).check()
    assert len(events) == 1, events
    payload = events[0].payload
    assert (payload["ahead"], payload["ahead_raw"]) == (4, 13), payload
    assert any("ahead=4" in b for b in payload["breaches"]), payload["breaches"]


@pytest.mark.parametrize("subject", [
    "chore(core): pre-merge hook fix",
    "docs: why iteration-push self-heal commits read pre-merge",
    # The one OTHER chore() commit iteration-push makes, and it is real work.
    "chore(alpha): untrack 2 path(s) origin/main deleted and ignores, kept on disk "
    "(iteration-push untrack-ahead, g-306-536)",
])
def test_a_commit_that_only_resembles_a_self_heal_commit_still_counts(
        monkeypatch, tmp_path, subject):
    """The pattern is anchored on the producer's own shape, not on a keyword."""
    repo = _seed_repo(tmp_path)
    _commit_file(repo, "core/scripts/x.py", subject)
    assert _probe(monkeypatch, repo)._unlanded_ahead(repo, "origin/main") == 1


def _producer_messages() -> list[str]:
    """Every `chore($self): pre-merge ...` message iteration-push.sh can commit,
    read from the producer itself so the two cannot drift apart silently."""
    src = (CORE_SCRIPTS / "iteration-push.sh").read_text(encoding="utf-8")
    # `_heal_msg="${_heal_msg} + N partner union ledger(s) committed, not discarded"`
    # extends whichever base message was chosen; it is not a message of its own.
    assert "partner union ledger(s) committed, not discarded" in src
    # Rendered under two agent names: the pattern must not be tied to this box's own
    # (a pattern spelling `chore(alpha)` passes every other test in this section).
    bases = {re.sub(r"\$\{#[^}]*\[@\]\}", "2", m.group(1).replace("$self", who))
             for m in re.finditer(r'"(chore\(\$self\): pre-merge[^"]*)"', src)
             for who in ("alpha", "bravo")}
    return sorted(bases | {b + " + 2 partner union ledger(s) committed, not discarded"
                           for b in bases})


def test_every_self_heal_message_iteration_push_can_commit_is_excluded(
        monkeypatch, tmp_path):
    msgs = _producer_messages()
    assert len(msgs) >= 6, msgs  # a regex that finds nothing must not pass vacuously
    repo = _seed_repo(tmp_path)
    for msg in msgs:
        _commit_file(repo, "agents/alpha/changelog.jsonl", msg)
    p = _probe(monkeypatch, repo)
    assert p._ahead_behind(repo)["ahead_raw"] == len(msgs)
    assert p._unlanded_ahead(repo, "origin/main") == 0, msgs


def test_an_unreadable_work_count_falls_back_to_the_raw_count(monkeypatch, tmp_path):
    """Fail toward alerting: a refinement that cannot be read must not hide drift."""
    _ahead_env(monkeypatch)
    repo = _bookkeeping_repo(tmp_path, self_heal=5, merges=0)
    p = _probe(monkeypatch, repo)
    monkeypatch.setattr(p, "_unlanded_ahead", lambda root, base: None)
    ab = p._ahead_behind(repo)
    assert (ab["ahead"], ab["ahead_raw"]) == (5, 5), ab
    assert "raw ahead used" in ab["error"]
    events = p.check()
    assert len(events) == 1 and events[0].payload["ahead"] == 5


def _filed_description(monkeypatch, tmp_path, **payload_extra) -> str:
    p, runs, _ = _real_filer(monkeypatch, tmp_path, open_goals=[])
    assert p._file_drift_goal(dict(_PAYLOAD, **payload_extra))["filed"] is True
    return json.loads(runs[-1]["input"])["description"]


def test_a_worker_is_not_told_to_push_the_shared_branch(monkeypatch, tmp_path):
    monkeypatch.setenv("BODY_ROLE", "worker")
    desc = _filed_description(monkeypatch, tmp_path)
    assert "--push-worker-ref" in desc and "never publishes the shared branch" in desc
    assert "push the shared branch for `ahead`" not in desc


def test_the_reducer_is_still_told_to_push_the_shared_branch(monkeypatch, tmp_path):
    monkeypatch.delenv("BODY_ROLE", raising=False)
    desc = _filed_description(monkeypatch, tmp_path)
    assert "push the shared branch for `ahead`" in desc
    assert "--push-worker-ref" not in desc


@pytest.mark.parametrize("role", ["worker", ""])
def test_the_filed_text_names_the_live_owner_and_a_re_measure_that_prints(
        monkeypatch, tmp_path, role):
    monkeypatch.setenv("BODY_ROLE", role)
    desc = _filed_description(monkeypatch, tmp_path)
    assert "g-306-284" in desc and "g-115-5945" not in desc
    assert "agent-watchdog.py --tick" not in desc
    assert "git rev-list --left-right --count origin/main...HEAD" in desc


def test_the_filed_ahead_shows_the_raw_count_only_when_it_differs(monkeypatch, tmp_path):
    desc = _filed_description(monkeypatch, tmp_path, ahead=3, ahead_raw=56)
    assert "ahead=3 work commit(s) (raw 56, merges and self-heal commits included)" in desc
    for extra in ({"ahead": 60, "ahead_raw": 60}, {"ahead": 60}):  # equal, and absent
        desc = _filed_description(monkeypatch, tmp_path, **extra)
        assert "ahead=60 " in desc and "work commit(s)" not in desc


def test_the_printed_re_measure_command_agrees_with_the_probe(monkeypatch, tmp_path):
    """The goal prints the exact counter the probe thresholds; run it for real.
    `_real_filer` patches subprocess.run for the whole test, so the probe's own
    reading is taken, and the real runner captured, BEFORE the filer runs."""
    repo = _bookkeeping_repo(tmp_path, self_heal=3, merges=2)
    for i in range(2):
        _commit_file(repo, f"core/scripts/r{i}.py", f"fix(g-1-0{i}): real")
    want = _probe(monkeypatch, repo)._ahead_behind(repo)["ahead"]
    real_run = subprocess.run
    desc = _filed_description(monkeypatch, tmp_path)
    pattern = re.search(r"--grep='([^']*)'", desc).group(1)
    proc = real_run(["git", "-C", str(repo), "rev-list", "--count", "--no-merges",
                     "--invert-grep", f"--grep={pattern}", "origin/main..HEAD"],
                    capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    assert int(proc.stdout) == want == 2


# ── 15.  — the carrier axis is FLEET-scoped, the rest stays per box ──
#
# Every box reads the same live carriers, so a carrier-only breach used to file one
# goal per box (13 boxes, 13 goals in 4 h for one 151-commit carrier). It now files
# one goal keyed on the deepest carrier; ahead, behind and disk stay on the box lease.

_FLEET_PAYLOAD = dict(_PAYLOAD, breaches=["live-carrier-unconsumed=151 (>100)"],
                      carrier_only=True, carrier_sid="s1", carrier_agent="alpha",
                      carrier_refs=[{"ref": "refs/workers/alpha/s1", "sid": "s1",
                                     "agent": "alpha", "unconsumed": 151}],
                      carrier_max_unconsumed=151, priority="MEDIUM")
_FLEET_SIGNAL = "investigate:git-drift-carrier-s1"


def _two_box_store(monkeypatch, tmp_path):
    """The real filer on two boxes over ONE shared store: the add-goal call records
    its origin_signal, and open_goal_exists answers from what has been recorded."""
    import pointer_freshness as pf
    monkeypatch.setitem(sys.modules, "_paths",
                        types.SimpleNamespace(WORLD_DIR=str(tmp_path / "world")))
    monkeypatch.setitem(sys.modules, "_runtime_bash", types.SimpleNamespace(BASH="bash"))
    monkeypatch.setattr(WD, "_lane_pin_box_local_surface", lambda *a: None)
    store: list[str] = []
    bodies: list[dict] = []
    monkeypatch.setattr(pf, "open_goal_exists", lambda sig, *a, **k: sig in store)

    def runner(argv, **kw):
        body = json.loads(kw["input"])
        store.append(body["origin_signal"])
        bodies.append(body)
        return types.SimpleNamespace(returncode=0, stdout='{"id": "g-new"}', stderr="")
    monkeypatch.setattr(WD.subprocess, "run", runner)
    return store, bodies


def test_two_boxes_reading_one_carrier_file_one_goal_between_them(monkeypatch, tmp_path):
    store, bodies = _two_box_store(monkeypatch, tmp_path)
    outs = []
    for box in ("cc-test", "zc-other"):
        monkeypatch.setattr(WD, "_box_id", lambda b=box: b)
        outs.append(WD.GitDriftProbe(_Ctx(tmp_path))._file_drift_goal(dict(_FLEET_PAYLOAD)))
    assert [o.get("filed") for o in outs] == [True, False]
    assert outs[1]["dedup"] is True
    assert store == [_FLEET_SIGNAL] and len(bodies) == 1


def test_a_fleet_goal_names_the_carrier_and_carries_no_box_pin(monkeypatch, tmp_path):
    _, bodies = _two_box_store(monkeypatch, tmp_path)
    monkeypatch.setattr(WD, "_box_id", lambda: "cc-test")
    WD.GitDriftProbe(_Ctx(tmp_path))._file_drift_goal(dict(_FLEET_PAYLOAD))
    body = bodies[0]
    assert body["origin_signal"] == _FLEET_SIGNAL
    assert body["intended_agent"] == "alpha", "the carrier's own agent, not the filing box's"
    assert "verification" not in body and "work_surface" not in body
    assert body["title"].startswith("Investigate: fleet-wide worker carrier ref alpha/s1")
    assert "FLEET-SCOPED" in body["description"] and "BOX-LOCAL" not in body["description"]


def test_a_box_local_breach_still_files_one_goal_per_box(monkeypatch, tmp_path):
    """POSITIVE CONTROL: ahead is box-local, so two boxes still file two goals."""
    store, bodies = _two_box_store(monkeypatch, tmp_path)
    for box in ("cc-test", "zc-other"):
        monkeypatch.setattr(WD, "_box_id", lambda b=box: b)
        out = WD.GitDriftProbe(_Ctx(tmp_path))._file_drift_goal(dict(_PAYLOAD))
        assert out["filed"] is True
    assert store == ["investigate:git-drift-detected-testagent-on-cc-test",
                     "investigate:git-drift-detected-testagent-on-zc-other"]


def test_the_payload_marks_a_carrier_only_breach_and_names_the_deepest_carrier(
        monkeypatch, tmp_path):
    p, filed = _graded_probe(monkeypatch, tmp_path, carrier_max=150)
    monkeypatch.setattr(p, "_carrier_depths", lambda root: {
        "skipped": False, "reason": None, "max_unconsumed": 150,
        "refs": [{"ref": "refs/workers/a/s0", "sid": "s0", "agent": "a", "unconsumed": 10},
                 {"ref": "refs/workers/alpha/s1", "sid": "s1", "agent": "alpha",
                  "unconsumed": 150}]})
    assert len(p.check()) == 1
    assert (filed[0]["carrier_only"], filed[0]["carrier_sid"], filed[0]["carrier_agent"]
            ) == (True, "s1", "alpha")


def test_a_carrier_breach_beside_a_box_local_one_stays_on_the_box_lease(monkeypatch, tmp_path):
    p, filed = _graded_probe(monkeypatch, tmp_path, ahead=60, carrier_max=150)
    assert len(p.check()) == 1
    assert filed[0]["carrier_only"] is False and filed[0]["carrier_sid"] is None
    assert len(filed[0]["breaches"]) == 2


def test_the_other_boxes_do_not_repost_an_already_open_fleet_goal(monkeypatch, tmp_path):
    p, _ = _graded_probe(monkeypatch, tmp_path, carrier_max=150)
    posts: list[dict] = []
    monkeypatch.setattr(p, "_post_board_alert", lambda payload, goal: posts.append(payload) or {})
    monkeypatch.setattr(p, "_file_drift_goal", lambda payload: {
        "filed": False, "dedup": True, "goal_id": None, "error": "open goal exists (dedup)"})
    assert len(p.check()) == 1
    assert posts == [], "the box that filed it already announced the carrier"


def test_a_dedup_on_a_box_local_breach_still_posts(monkeypatch, tmp_path):
    """POSITIVE CONTROL for the skip above: a box-local breach posts as before."""
    p, _ = _graded_probe(monkeypatch, tmp_path, ahead=60)
    posts: list[dict] = []
    monkeypatch.setattr(p, "_post_board_alert", lambda payload, goal: posts.append(payload) or {})
    monkeypatch.setattr(p, "_file_drift_goal", lambda payload: {
        "filed": False, "dedup": True, "goal_id": None, "error": "dedup"})
    assert len(p.check()) == 1 and len(posts) == 1


def test_the_findings_post_names_the_box(monkeypatch, tmp_path):
    monkeypatch.setitem(sys.modules, "_runtime_bash", types.SimpleNamespace(BASH="bash"))
    monkeypatch.setattr(WD, "_box_id", lambda: "cc-test")
    sent: list[str] = []

    def runner(argv, **kw):
        sent.append(kw["input"])
        return types.SimpleNamespace(returncode=0, stdout="msg-1", stderr="")
    monkeypatch.setattr(WD.subprocess, "run", runner)
    out = WD.GitDriftProbe(_Ctx(tmp_path))._post_board_alert(
        dict(_PAYLOAD, carrier_max_unconsumed=None, branch="main"), {"goal_id": "g-1"})
    assert out["posted"] is True
    assert "testagent's box [cc-test] breached" in sent[0], sent[0]


def test_the_probe_retires_a_fleet_lease_once_the_carrier_is_under_the_clear_mark(
        monkeypatch, tmp_path):
    """The REAL close path over a stored fleet goal: found by its exact key via the
    sid this box remembered, while a goal under an unrelated or another box's signal
    in the same store is left alone."""
    world = tmp_path / "world"
    world.mkdir()
    goals = [{"id": "g-fleet", "status": "pending", "origin_signal": _FLEET_SIGNAL},
             {"id": "g-other", "status": "pending", "origin_signal": "investigate:something-else"},
             {"id": "g-otherbox", "status": "pending",
              "origin_signal": "investigate:git-drift-detected-testagent-on-zc-other"}]
    (world / "aspirations.jsonl").write_text(
        json.dumps({"id": "asp-115", "goals": goals}) + "\n", encoding="utf-8")
    monkeypatch.setitem(sys.modules, "_paths", types.SimpleNamespace(WORLD_DIR=str(world)))
    monkeypatch.setitem(sys.modules, "_runtime_bash", types.SimpleNamespace(BASH="bash"))
    monkeypatch.setattr(WD, "_box_id", lambda: "cc-test")
    calls: list[list] = []
    monkeypatch.setattr(WD.subprocess, "run", lambda argv, **kw: (
        calls.append(argv), types.SimpleNamespace(returncode=0, stdout="", stderr=""))[1])
    p = WD.GitDriftProbe(_Ctx(tmp_path))
    p.fleet_sid = "s1"
    out = p._close_drift_goal()
    assert out["closed"] == ["g-fleet"], out
    assert {c[2] for c in calls} == {"g-fleet"}


def test_a_box_that_never_met_the_fleet_lease_leaves_it_alone(monkeypatch, tmp_path):
    """POSITIVE CONTROL for the close above: with no remembered sid the same store
    yields nothing to close, so a box with only a box lease cannot retire a fleet
    goal it knows nothing about."""
    world = tmp_path / "world"
    world.mkdir()
    (world / "aspirations.jsonl").write_text(json.dumps({"id": "asp-115", "goals": [
        {"id": "g-fleet", "status": "pending", "origin_signal": _FLEET_SIGNAL}]}) + "\n",
        encoding="utf-8")
    monkeypatch.setitem(sys.modules, "_paths", types.SimpleNamespace(WORLD_DIR=str(world)))
    monkeypatch.setitem(sys.modules, "_runtime_bash", types.SimpleNamespace(BASH="bash"))
    monkeypatch.setattr(WD, "_box_id", lambda: "cc-test")
    monkeypatch.setattr(WD.subprocess, "run", lambda *a, **k: pytest.fail("nothing to close"))
    out = WD.GitDriftProbe(_Ctx(tmp_path))._close_drift_goal()
    assert out == {"attempted": False, "detail": None}


def test_the_probe_remembers_the_fleet_sid_it_filed_against_and_forgets_it_on_clear(
        monkeypatch, tmp_path):
    p, _ = _graded_probe(monkeypatch, tmp_path, carrier_max=150)
    monkeypatch.setattr(p, "_post_board_alert", lambda payload, goal: {})
    assert len(p.check()) == 1 and p.fleet_sid == "s1"
    q = WD.GitDriftProbe(_Ctx(tmp_path))
    q.from_dict(p.to_dict())
    assert q.fleet_sid == "s1", "survives a tick-mode restart"
    for junk in (None, "", 3):
        q.from_dict({"fleet_sid": junk})
        assert q.fleet_sid is None
    monkeypatch.setattr(p, "_carrier_depths", lambda root: {
        "skipped": False, "reason": None, "max_unconsumed": 0, "refs": []})
    monkeypatch.setattr(p, "_close_drift_goal", lambda: {"attempted": False, "detail": None})
    p.check()
    assert p.fleet_sid is None


# ── 16.  — the box goal retires on the box's OWN axes ────────────────
#
# Section 15 made the carrier a fleet lease, but the box-pinned goal still closed
# only when every axis, the fleet carrier included, was under its clear mark. With
# the deepest carrier over its threshold for days, clean boxes kept their box goals
# open and their Bodies claimed them and handed them back with nothing to do (on
# 2026-12-16, 12 open box-pinned drift goals carried 41 hand-backs). The box goal
# now retires once this box's own axes are clear, and the latch asks about the
# lease the current breach files under, so a held fleet lease does not read "gone".

_BOX_SIGNAL = "investigate:git-drift-detected-testagent-on-cc-test"


def _box_goal(claimed_by=None):
    return {"id": "g-box", "status": "pending", "origin_signal": _BOX_SIGNAL,
            "claimed_by": claimed_by}


def _shared_queue(monkeypatch, tmp_path, queue: dict) -> list:
    """One queue keyed by origin_signal behind the REAL covering check, filer and
    closers: add-goal and status writes change it, git still runs for real, and
    every other call is recorded. Nothing reaches a real queue (guard-1094)."""
    import pointer_freshness as pf
    monkeypatch.setitem(sys.modules, "_paths",
                        types.SimpleNamespace(WORLD_DIR=str(tmp_path / "world")))
    monkeypatch.setitem(sys.modules, "_runtime_bash", types.SimpleNamespace(BASH="bash"))
    monkeypatch.setattr(WD, "_box_id", lambda: "cc-test")
    monkeypatch.setattr(WD, "_lane_pin_box_local_surface", lambda *a: None)
    monkeypatch.setattr(pf, "open_goal_exists", lambda sig, *a, **k: sig in queue)
    monkeypatch.setattr(pf, "open_goal_records",
                        lambda sig, *a: [dict(queue[sig])] if sig in queue else [])
    real_run = subprocess.run
    calls: list[list] = []

    def runner(argv, **kw):
        if argv[0] == "git":
            return real_run(argv, **kw)
        calls.append(list(argv))
        if argv[1].endswith("aspirations-add-goal.sh"):
            sig = json.loads(kw["input"])["origin_signal"]
            queue[sig] = {"id": "g-new", "status": "pending", "origin_signal": sig}
            return types.SimpleNamespace(returncode=0, stdout='{"id": "g-new"}', stderr="")
        if argv[1].endswith("aspirations-update-goal.sh") and argv[3] == "status":
            for sig in [s for s, g in queue.items() if g["id"] == argv[2]]:
                del queue[sig]
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")
    monkeypatch.setattr(WD.subprocess, "run", runner)
    return calls


def _measured(monkeypatch, tmp_path, queue: dict, *, ahead=0, behind=0, carrier_max=150):
    """The REAL check() at the default thresholds on pinned readings, one live
    carrier `s1`, and a latch still holding a box goal an earlier episode filed."""
    _clear_env(monkeypatch)
    monkeypatch.setenv("GIT_DRIFT_TICKS_TO_FILE", "1")
    monkeypatch.setenv("GIT_DRIFT_DISK_PCT", "100")
    repo = _seed_repo(tmp_path)
    calls = _shared_queue(monkeypatch, tmp_path, queue)
    p = _probe(monkeypatch, repo, no_escalate=False)
    monkeypatch.setattr(p, "_ahead_behind", lambda root: {
        "ahead": ahead, "behind": behind, "ahead_basis": "origin/main", "error": None})
    monkeypatch.setattr(p, "_carrier_depths", lambda root: {
        "skipped": False, "reason": None, "max_unconsumed": carrier_max,
        "refs": [{"ref": "refs/workers/alpha/s1", "sid": "s1", "agent": "alpha",
                  "unconsumed": carrier_max}]})
    p.fired, p.fleet_sid, p.filed_priority, p.consecutive_breach = True, None, "HIGH", 4
    return p, calls


def _status_writes(calls: list) -> list:
    return [(c[2], c[4]) for c in calls
            if c[1].endswith("aspirations-update-goal.sh") and c[3] == "status"]


def test_a_clean_box_retires_its_box_goal_and_hands_the_carrier_to_the_fleet_lease(
        monkeypatch, tmp_path):
    queue = {_BOX_SIGNAL: _box_goal()}
    p, calls = _measured(monkeypatch, tmp_path, queue)
    events = p.check()
    assert _BOX_SIGNAL not in queue and _status_writes(calls) == [("g-box", "skipped")]
    note = next(c[4] for c in calls if c[1].endswith("aspirations-update-goal.sh")
                and c[3] == "outcome_note")
    assert "fleet-wide live-carrier depth (deepest 150 unconsumed)" in note, note
    assert "every git/capacity metric is back" not in note, "the carrier is still deep"
    assert _FLEET_SIGNAL in queue and p.fleet_sid == "s1"
    assert [e.event for e in events] == ["git_drift_box_cleared", "git_drift"]


def test_a_held_fleet_lease_keeps_the_latch_quiet_on_the_next_tick(monkeypatch, tmp_path):
    queue = {_BOX_SIGNAL: _box_goal()}
    p, calls = _measured(monkeypatch, tmp_path, queue)
    p.check()
    before = len(calls)
    assert p.check() == [], "the fleet lease still covers the breach"
    assert calls[before:] == [], "no re-file, no write while the lease is open"


@pytest.mark.parametrize("ahead,behind", [
    (22, 0),     # ahead under its threshold 25 but over its clear mark 20
    (0, 450),    # behind under 500 but over its clear mark 400
    (None, 0),   # unreadable: cannot say the box is clean
])
def test_a_box_goal_stays_while_this_boxs_own_axes_are_not_clear(monkeypatch, tmp_path,
                                                                 ahead, behind):
    queue = {_BOX_SIGNAL: _box_goal()}
    p, calls = _measured(monkeypatch, tmp_path, queue, ahead=ahead, behind=behind)
    p.check()
    assert _BOX_SIGNAL in queue and _status_writes(calls) == []


def test_in_the_carrier_band_the_box_goal_retires_and_the_fleet_lease_stays(
        monkeypatch, tmp_path):
    """90 is under the carrier threshold but over its clear mark 80: the box goal
    goes, and the fleet lease this box remembers is not this path's to close."""
    queue = {_BOX_SIGNAL: _box_goal(),
             _FLEET_SIGNAL: {"id": "g-fleet", "status": "pending",
                             "origin_signal": _FLEET_SIGNAL}}
    p, calls = _measured(monkeypatch, tmp_path, queue, carrier_max=90)
    p.fleet_sid = "s1"
    events = p.check()
    assert _status_writes(calls) == [("g-box", "skipped")]
    assert _FLEET_SIGNAL in queue
    assert [e.event for e in events] == ["git_drift_box_cleared"]


def test_a_claimed_box_goal_is_never_retired(monkeypatch, tmp_path):
    """guard-3437 (2): a claimed goal is someone's live work."""
    queue = {_BOX_SIGNAL: _box_goal(claimed_by="alpha")}
    p, calls = _measured(monkeypatch, tmp_path, queue)
    events = p.check()
    assert _BOX_SIGNAL in queue and _status_writes(calls) == []
    assert "git_drift_box_cleared" not in [e.event for e in events]


# ----------------------------------------------------------- host drive ()

@pytest.fixture(autouse=True)
def _pin_host_drive_absent(monkeypatch):
    """The suite must not read the C: drive of the box that runs it (a Studio host
    with a low drive would add a breach to every test above). Tests below that want
    a reading override this pin."""
    monkeypatch.setattr(WD, "_host_drive_free_gib", lambda *a, **k: None)


def test_host_drive_below_floor_breaches_high(monkeypatch, tmp_path):
    _clear_env(monkeypatch)
    monkeypatch.setenv("GIT_DRIFT_TICKS_TO_FILE", "1")
    monkeypatch.setattr(WD, "_host_drive_free_gib", lambda *a, **k: 9.0)
    p = _probe(monkeypatch, _seed_repo(tmp_path))
    events = p.check()
    assert len(events) == 1
    pl = events[0].payload
    assert pl["host_drive_free_gib"] == 9.0
    assert pl["priority"] == "HIGH"
    assert any(b.startswith("host-drive /mnt/c=9.0GiB free (<15") for b in pl["breaches"])
    # : the breach must separate the two reclaimable halves and name
    # the procedure, and must not say the whole drive is unreclaimable from WSL.
    breach = next(b for b in pl["breaches"] if b.startswith("host-drive /mnt/c="))
    assert "not reclaimable from inside WSL" not in breach
    assert "/mnt/c" in breach and "reclaimable" in breach and "rb-102141" in breach
    assert "wsl --shutdown" in breach and "slack" in breach


def test_host_drive_above_floor_is_silent(monkeypatch, tmp_path):
    _clear_env(monkeypatch)
    monkeypatch.setenv("GIT_DRIFT_TICKS_TO_FILE", "1")
    monkeypatch.setenv("GIT_DRIFT_DISK_PCT", "100")  # not the root volume of the box that runs this
    monkeypatch.setattr(WD, "_host_drive_free_gib", lambda *a, **k: 40.0)
    # : the root-disk readers must be pinned too. On a box whose root
    # volume is under the floor (95% used, 12 GiB free) the disk breach fires on
    # its OWN axis and turns this silence-expecting test red, so the reading is
    # healthy on every box — the same pin the neighbouring disk tests use.
    monkeypatch.setattr(WD, "_disk_used_pct", lambda _p: 40.0)
    monkeypatch.setattr(WD, "_disk_free_gib", lambda _p: 800.0)
    assert _probe(monkeypatch, _seed_repo(tmp_path)).check() == []


def test_host_drive_absent_keeps_old_behaviour(monkeypatch, tmp_path):
    """No /mnt/c (the autouse pin returns None): a root volume far under the floor
    on the percentage half still behaves exactly as before, and nothing is added."""
    _clear_env(monkeypatch)
    monkeypatch.setenv("GIT_DRIFT_TICKS_TO_FILE", "1")
    monkeypatch.setenv("GIT_DRIFT_DISK_PCT", "100")  # not the root volume of the box that runs this
    # : pin the root-disk readers as above — the real disk_usage would
    # breach on a near-full box and add an event this test asserts is absent.
    monkeypatch.setattr(WD, "_disk_used_pct", lambda _p: 40.0)
    monkeypatch.setattr(WD, "_disk_free_gib", lambda _p: 800.0)
    assert _probe(monkeypatch, _seed_repo(tmp_path)).check() == []


def test_host_drive_reader_is_gated_on_a_populated_mount(monkeypatch):
    real = _real_host_drive_free_gib
    st = type("S", (), {"f_blocks": 1000, "f_frsize": 1 << 30, "f_bavail": 25})()
    # raising=False: os has no statvfs on Windows, and the reader's gate is the subject here.
    monkeypatch.setattr(WD.os, "statvfs", lambda _m: st, raising=False)
    monkeypatch.setattr(WD.os, "listdir", lambda _m: ["Users"])
    monkeypatch.setattr(WD.os.path, "ismount", lambda _m: True)
    assert real() == 25.0
    monkeypatch.setattr(WD.os.path, "ismount", lambda _m: False)
    assert real() is None                      # an empty dir answers for the WSL root
    monkeypatch.setattr(WD.os.path, "ismount", lambda _m: True)
    monkeypatch.setattr(WD.os, "listdir", lambda _m: [])
    assert real() is None
    monkeypatch.setattr(WD.os, "listdir", lambda _m: ["Users"])
    st.f_blocks = 0
    assert real() is None                      # zero-size answer is not a reading


_real_host_drive_free_gib = WD._host_drive_free_gib


# ── : off-main-branch breach and goal-gone re-file ───────────────────

def test_off_main_branch_breach_fires(monkeypatch, tmp_path):
    """A fleet box sat on a feature branch from 12-07; 1492 behind on 12-09 with
    no drift goal. The branch was recorded in the payload but never compared against
    main. Now a non-main checkout breaches on its own."""
    _clear_env(monkeypatch)
    monkeypatch.setenv("GIT_DRIFT_TICKS_TO_FILE", "1")
    monkeypatch.setenv("GIT_DRIFT_DISK_PCT", "100")
    repo = _seed_repo(tmp_path)
    _run(repo, "checkout", "-b", "fix/test-off-main")
    p = _probe(monkeypatch, repo)
    events = p.check()
    assert len(events) == 1
    pl = events[0].payload
    assert pl["branch"] == "fix/test-off-main"
    assert any("off-main-branch" in b and "fix/test-off-main" in b for b in pl["breaches"])


def test_on_main_branch_is_silent(monkeypatch, tmp_path):
    """The control: a checkout on main does not add the off-main breach."""
    _clear_env(monkeypatch)
    monkeypatch.setenv("GIT_DRIFT_TICKS_TO_FILE", "1")
    monkeypatch.setenv("GIT_DRIFT_DISK_PCT", "100")
    repo = _seed_repo(tmp_path)  # seeded on main
    p = _probe(monkeypatch, repo)
    assert p.check() == []


def test_refile_after_goal_closed(monkeypatch, tmp_path):
    """ outcome 2: the fired latch held a covering goal that was closed
    by something other than this probe's clear path. The latch must let a re-file
    through on the next tick when the covering goal is gone (goal_gone_ticks=0)."""
    _clear_env(monkeypatch)
    monkeypatch.setenv("GIT_DRIFT_AHEAD", "2")
    monkeypatch.setenv("GIT_DRIFT_TICKS_TO_FILE", "1")
    monkeypatch.setenv("GIT_DRIFT_DISK_PCT", "100")
    repo = _seed_repo(tmp_path, ahead=5)
    p = _probe(monkeypatch, repo)
    # Tick 1: fire once.
    events1 = p.check()
    assert len(events1) == 1 and p.fired is True
    # Simulate the covering goal being closed: _covering_goal_open returns False.
    monkeypatch.setattr(p, "_covering_goal_open", lambda *a: False)
    # Tick 2: the latch checks the queue, sees the goal gone, and re-fires.
    events2 = p.check()
    assert len(events2) == 1
    assert events2[0].event == "git_drift"


def test_goal_gone_streak_resets_on_clear(monkeypatch, tmp_path):
    """The streak resets when the breach clears, so a box that oscillates does not
    accumulate an unbounded count that would trigger a re-file on the next breach."""
    _clear_env(monkeypatch)
    monkeypatch.setenv("GIT_DRIFT_AHEAD", "2")
    monkeypatch.setenv("GIT_DRIFT_TICKS_TO_FILE", "1")
    monkeypatch.setenv("GIT_DRIFT_DISK_PCT", "100")
    repo = _seed_repo(tmp_path, ahead=5)
    p = _probe(monkeypatch, repo)
    events = p.check()
    assert len(events) == 1 and p.fired is True
    assert p.goal_gone_streak == 0
    # Clear the breach.
    monkeypatch.setenv("GIT_DRIFT_AHEAD", "500")
    cleared = p.check()
    assert len(cleared) == 1 and cleared[0].event == "git_drift_cleared"
    assert p.fired is False
    assert p.goal_gone_streak == 0


# ── 17.  — a fleet lease retires on its OWN carrier ──────────────────
#
# A fleet lease covers one carrier, the sid at the end of its key, but it closed only
# through _close_drift_goal: on a box that remembered that sid, once EVERY metric was
# clear. While any carrier stayed deep that never ran, and on 2026-12-16 four of the
# five open leases covered carriers deleted from origin or holding 47 and 0 unconsumed.
# On a tick whose two fetches succeeded, each lease now retires when its own ref is gone
# or at or below the clear mark. Real git throughout: each carrier is a real ref on a
# real remote, and the deleted one leaves a stale DEEP copy on this box that only the
# probe's own pruning fetch removes.

_SID_CONSUMED = "aaaaaaaa-0000-4000-8000-000000000001"  # the 36-char session uuid shape
_SID_AT_MARK = "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"      # the 32-char hex shape
_SID_BAND = "cccccccc-0000-4000-8000-000000000003"
_SID_DEEP = "dddddddd-0000-4000-8000-000000000004"
_SID_GONE = "eeeeeeee-0000-4000-8000-000000000005"


def _push_carrier(repo: Path, sid: str, depth: int) -> None:
    """Publish refs/workers/alpha/<sid> holding `depth` commits origin/main lacks."""
    _run(repo, "checkout", "-q", "--detach", "origin/main")
    for i in range(depth):
        name = f"c-{sid[:8]}-{i}.txt"
        (repo / name).write_text(f"{i}\n", encoding="utf-8")
        _run(repo, "add", name)
        _run(repo, *_GIT_ID, "commit", "-q", "-m", f"carrier {sid[:8]} {i}")
    _run(repo, "push", "-q", "origin", f"HEAD:refs/workers/alpha/{sid}")
    _run(repo, "checkout", "-q", "main")


def _lease(gid: str, sid: str, **kw) -> dict:
    return dict({"id": gid, "status": "candidate", "priority": "MEDIUM",
                 "title": f"Investigate: fleet-wide worker carrier ref alpha/{sid[:8]} is "
                          f"unconsumed",
                 "origin_signal": f"investigate:git-drift-carrier-{sid}"}, **kw)


def _lease_queue(monkeypatch, tmp_path, goals: list) -> list:
    """A REAL queue file under a pinned WORLD_DIR, scanned by the REAL readers. The
    update-goal writes are recorded and applied to it, git runs for real, and nothing
    reaches a real queue (guard-1094)."""
    world = tmp_path / "world"
    world.mkdir(exist_ok=True)
    queue = world / "aspirations.jsonl"

    def save() -> None:
        queue.write_text(json.dumps({"id": "asp-378", "goals": goals}) + "\n",
                         encoding="utf-8")
    save()
    monkeypatch.setitem(sys.modules, "_paths", types.SimpleNamespace(WORLD_DIR=str(world)))
    monkeypatch.setitem(sys.modules, "_runtime_bash", types.SimpleNamespace(BASH="bash"))
    real_run = subprocess.run
    calls: list[list] = []

    def runner(argv, **kw):
        if argv[0] == "git":
            return real_run(argv, **kw)
        calls.append(list(argv))
        if argv[1].endswith("aspirations-update-goal.sh"):
            for g in goals:
                if g["id"] == argv[2]:
                    g[argv[3]] = argv[4]
            save()
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")
    monkeypatch.setattr(WD.subprocess, "run", runner)
    return calls


def _fleet_world(monkeypatch, tmp_path, goals: list):
    """A real repo whose remote holds five carriers under threshold 5 (clear mark 4):
    consumed 0, at the mark 4, in the band 5, deep 6, and one at 7 that this box
    fetched before origin deleted it. No Body is live, so no axis breaches."""
    _clear_env(monkeypatch)
    monkeypatch.setenv("GIT_DRIFT_UNCONSUMED", "5")
    monkeypatch.setenv("GIT_DRIFT_DISK_PCT", "100")
    repo = _seed_repo(tmp_path)
    for sid, depth in ((_SID_CONSUMED, 0), (_SID_AT_MARK, 4), (_SID_BAND, 5),
                       (_SID_DEEP, 6), (_SID_GONE, 7)):
        _push_carrier(repo, sid, depth)
    _run(repo, "fetch", "-q", "origin", "+refs/workers/*:refs/workers/*")
    _run(repo, "push", "-q", "origin", f":refs/workers/alpha/{_SID_GONE}")
    calls = _lease_queue(monkeypatch, tmp_path, goals)
    monkeypatch.setattr(WD, "_live_body_sids", lambda _w: set())
    monkeypatch.setattr(WD, "_box_id", lambda: "cc-test")
    return repo, WD.GitDriftProbe(_Ctx(repo)), calls


def _writes(calls: list, field: str) -> list:
    return [(c[2], c[4]) for c in calls
            if c[1].endswith("aspirations-update-goal.sh") and c[3] == field]


def test_each_fleet_lease_retires_on_its_own_carrier(monkeypatch, tmp_path):
    goals = [_lease("g-consumed", _SID_CONSUMED), _lease("g-mark", _SID_AT_MARK),
             _lease("g-band", _SID_BAND), _lease("g-deep", _SID_DEEP),
             _lease("g-gone", _SID_GONE)]
    repo, p, calls = _fleet_world(monkeypatch, tmp_path, goals)
    # The deleted carrier's stale copy is on this box at depth 7, over the threshold:
    # only the probe's own pruning fetch can make its lease retire.
    assert subprocess.run(["git", "-C", str(repo), "rev-parse", "--verify", "-q",
                           f"refs/workers/alpha/{_SID_GONE}"],
                          capture_output=True).returncode == 0

    events = p.check()

    assert sorted(_writes(calls, "status")) == [
        ("g-consumed", "skipped"), ("g-gone", "skipped"), ("g-mark", "skipped")]
    assert all(c[1].endswith("aspirations-update-goal.sh") for c in calls), calls
    for gid in ("g-consumed", "g-gone", "g-mark"):  # the note lands first
        assert [c[3] for c in calls if c[2] == gid] == ["outcome_note", "skip_kind", "status"], gid
    notes = dict(_writes(calls, "outcome_note"))
    assert "holds 0 commit(s)" in notes["g-consumed"], notes["g-consumed"]
    assert "holds 4 commit(s)" in notes["g-mark"] and "clear mark of 4 " in notes["g-mark"]
    assert "no ref for its carrier sid exists on origin" in notes["g-gone"]
    assert {g["id"]: g["status"] for g in goals} == {
        "g-consumed": "skipped", "g-mark": "skipped", "g-band": "candidate",
        "g-deep": "candidate", "g-gone": "skipped"}
    assert [e.event for e in events] == ["git_drift_fleet_lease_retired"]
    assert events[0].payload["fleet_lease_sweep"]["kept"] == ["cccccccc=5", "dddddddd=6"]

    # The next fetch tick re-reads both survivors and writes nothing.
    monkeypatch.setenv("GIT_DRIFT_FETCH_THROTTLE_MIN", "0")
    before = len(calls)
    assert p.check() == [] and calls[before:] == []


@pytest.mark.parametrize("shape", ["throttled", "fetch-failed"])
def test_no_lease_is_touched_without_a_fresh_successful_fetch(monkeypatch, tmp_path, shape):
    """The consumed carrier reads 0 on this box's refs either way, so a missing gate
    would retire its lease. "throttled" holds fetch_ok from an earlier fetch tick, as a
    long-lived probe does, so only `fetched` stops it; "fetch-failed" runs a fetch that
    fails, so only `fetch_ok` stops it."""
    goals = [_lease("g-consumed", _SID_CONSUMED)]
    repo, p, calls = _fleet_world(monkeypatch, tmp_path, goals)
    if shape == "throttled":
        p.last_fetch_ts, p.fetch_ok = time.time(), True
    else:
        _run(repo, "remote", "set-url", "origin", str(tmp_path / "nowhere.git"))
    assert p.check() == []
    assert calls == [] and goals[0]["status"] == "candidate"
    if shape == "fetch-failed":
        assert p.fetch_ok is False


@pytest.mark.parametrize("status,claimed_by", [
    ("candidate", "bravo"), ("pending", "bravo"), ("in-progress", None), ("blocked", None)])
def test_a_lease_someone_holds_is_never_retired(monkeypatch, tmp_path, status, claimed_by):
    """guard-3437: only an unclaimed pending or candidate lease is retired, however
    consumed its carrier. The free lease in the same store is the positive control."""
    goals = [_lease("g-held", _SID_CONSUMED, status=status, claimed_by=claimed_by),
             _lease("g-free", _SID_GONE)]
    _, p, calls = _fleet_world(monkeypatch, tmp_path, goals)
    events = p.check()
    assert _writes(calls, "status") == [("g-free", "skipped")]
    assert goals[0]["status"] == status
    assert any(h.startswith("g-held:") for h in events[0].payload["fleet_lease_sweep"]["held"])


def test_only_a_key_the_filer_writes_is_acted_on(monkeypatch, tmp_path):
    """rb-4012: a prefix hit is not a lease. No tail below is a whole carrier sid and
    none has a ref, so each would read as a deleted carrier if the sweep trusted the
    prefix. The well-formed lease for the deleted carrier is the positive control."""
    pre = "investigate:git-drift-carrier-"
    odd = [{"id": f"g-odd{i}", "status": "candidate", "origin_signal": pre + tail}
           for i, tail in enumerate(("NOT-A-SID-0000", "abc", _SID_GONE + ":x",
                                     _SID_GONE + "/extra"))]
    goals = odd + [_lease("g-free", _SID_GONE)]
    _, p, calls = _fleet_world(monkeypatch, tmp_path, goals)
    p.check()
    assert _writes(calls, "status") == [("g-free", "skipped")]


def test_a_depth_it_cannot_read_keeps_the_lease(monkeypatch, tmp_path):
    """An unreadable count is not a zero. The lease at the clear mark is the control."""
    goals = [_lease("g-consumed", _SID_CONSUMED), _lease("g-mark", _SID_AT_MARK)]
    _, p, calls = _fleet_world(monkeypatch, tmp_path, goals)
    real_git = WD._git

    def git(root, *args, **kw):
        if args[:1] == ("rev-list",) and _SID_CONSUMED in args[-1]:
            return 128, "", "fatal: simulated unreadable ref"
        return real_git(root, *args, **kw)
    monkeypatch.setattr(WD, "_git", git)
    events = p.check()
    assert _writes(calls, "status") == [("g-mark", "skipped")]
    assert "aaaaaaaa=unreadable" in events[0].payload["fleet_lease_sweep"]["kept"]


def test_a_sweep_failure_does_not_kill_the_tick(monkeypatch, tmp_path):
    goals = [_lease("g-consumed", _SID_CONSUMED)]
    repo, p, calls = _fleet_world(monkeypatch, tmp_path, goals)
    import pointer_freshness as pf

    def boom(*a, **k):
        raise RuntimeError("queue unreadable")
    monkeypatch.setattr(pf, "open_goal_records_with_prefix", boom)
    assert p.check() == [] and calls == []
    out = p._retire_cleared_fleet_leases(repo, WD._git_drift_config())
    assert out["closed"] == [] and out["detail"] == "error: RuntimeError: queue unreadable"


# ── 18.  — the carrier axis counts WORK, not bookkeeping ───────────
#
# The carrier ref is the consumer's view of a worker box's history. Its depth used to
# be the raw `rev-list --count`, which grows with every integration merge and every
# self-heal commit a worker accrues WITHOUT moving work — the same bookkeeping
#  removed from `ahead`. Measured 2026-12-11 on one live carrier: raw 96
# against a work depth of 1, so the raw count fired false drift alarms while moving
# no work. The axis now thresholds the WORK count (the same non-merge, non-self-heal
# count `ahead` uses); the raw count stays a reported field (`unconsumed_raw`) so
# nothing becomes invisible, and an unreadable work count falls back to the raw count,
# the direction that keeps the alarm audible. The fleet-lease sweep's clear mark reads
# the SAME count the axis thresholds, so a lease cannot outlive the carrier's work it
# was filed for.

_SID_SHALLOW_RAW = "f0f0f0f0-f0f0-4000-8000-000000000011"  # deep raw, shallow work


def _carrier_env(monkeypatch, *, threshold: int = 5) -> None:
    _clear_env(monkeypatch)
    monkeypatch.setenv("GIT_DRIFT_UNCONSUMED", str(threshold))
    monkeypatch.setenv("GIT_DRIFT_TICKS_TO_FILE", "1")
    monkeypatch.setenv("GIT_DRIFT_DISK_PCT", "100")  # isolate the git axis


def _shallow_raw_carrier(tmp_path: Path, *, sid: str, self_heal: int, merges: int,
                         work: int = 0) -> Path:
    """A repo whose local `main` holds bookkeeping (self-heal + integration merges)
    plus `work` real commits, all pushed to a carrier ref the remote holds. The
    carrier reads deep raw but shallow work — the 2026-12-11 false-alarm shape."""
    repo = _seed_repo(tmp_path)
    for _ in range(self_heal):
        _commit_file(repo, "agents/alpha/changelog.jsonl", _SELF_HEAL)
    _integrate(tmp_path, repo, merges)
    for i in range(work):
        _commit_file(repo, f"core/scripts/carrier{i}.py", f"fix(g-1-0{i}): real work")
    head = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"],
                          capture_output=True, text=True, timeout=60).stdout.strip()
    _run(repo, "push", "-q", "origin", f"HEAD:refs/workers/testagent/{sid}")
    _run(repo, "fetch", "-q", "origin", "+refs/workers/*:refs/workers/*")
    return repo


def test_carrier_axis_counts_work_not_raw_depth(monkeypatch, tmp_path):
    """The fix's own scenario (): a live carrier 9 commits deep of pure
    bookkeeping (5 self-heal + 4 merges) and 0 work reads 0 work depth under a
    threshold of 5 and stays SILENT — where the raw count would fire. The raw
    count stays reported (`unconsumed_raw`), and the axis reads the same work count
    the ahead axis uses."""
    _carrier_env(monkeypatch, threshold=5)
    repo = _shallow_raw_carrier(tmp_path, sid=_SID_SHALLOW_RAW,
                                self_heal=5, merges=4, work=0)
    monkeypatch.setattr(WD, "_live_body_sids", lambda _w: {_SID_SHALLOW_RAW})
    p = WD.GitDriftProbe(_Ctx(repo))

    depths = p._carrier_depths(repo)
    assert depths["skipped"] is False
    ref = depths["refs"][0]
    assert (ref["unconsumed"], ref["unconsumed_raw"], ref["unconsumed_work"]) == (0, 9, 0)
    assert (depths["max_unconsumed"], depths["max_unconsumed_raw"]) == (0, 9)

    assert p.check() == [], "a carrier of pure bookkeeping must not fire the carrier axis"


def test_carrier_axis_fires_on_real_work_beside_the_bookkeeping(monkeypatch, tmp_path):
    """DISCRIMINATION: the SAME repo plus 2 real commits. Under threshold 1 the work
    count 2 breaches and fires — while the raw count 11 is only reported. A fix that
    silenced the axis would pass the test above and fail this one."""
    _carrier_env(monkeypatch, threshold=1)
    repo = _shallow_raw_carrier(tmp_path, sid=_SID_SHALLOW_RAW,
                                self_heal=5, merges=4, work=2)
    monkeypatch.setattr(WD, "_live_body_sids", lambda _w: {_SID_SHALLOW_RAW})
    p = WD.GitDriftProbe(_Ctx(repo))

    depths = p._carrier_depths(repo)
    ref = depths["refs"][0]
    assert (ref["unconsumed"], ref["unconsumed_raw"], ref["unconsumed_work"]) == (2, 11, 2)
    events = p.check()
    assert len(events) == 1, events
    payload = events[0].payload
    assert payload["carrier_max_unconsumed"] == 2
    assert any("live-carrier-unconsumed=2" in b for b in payload["breaches"])


def test_an_unreadable_carrier_work_count_falls_back_to_the_raw_count(monkeypatch, tmp_path):
    """Fail toward alerting: a work count the probe cannot read must not hide the
    carrier. The raw reading keeps the alarm audible, the same fallback the ahead
    axis carries (g-115-13951)."""
    _carrier_env(monkeypatch, threshold=1)
    repo = _shallow_raw_carrier(tmp_path, sid=_SID_SHALLOW_RAW,
                                self_heal=5, merges=4, work=0)
    monkeypatch.setattr(WD, "_live_body_sids", lambda _w: {_SID_SHALLOW_RAW})
    p = WD.GitDriftProbe(_Ctx(repo))
    monkeypatch.setattr(p, "_work_commits", lambda root, base: None)

    depths = p._carrier_depths(repo)
    ref = depths["refs"][0]
    # work unreadable -> the raw count (9) thresholds the axis and is reported as such
    assert (ref["unconsumed"], ref["unconsumed_raw"], ref["unconsumed_work"]) == (9, 9, None)
    assert depths["max_unconsumed"] == 9
    events = p.check()
    assert len(events) == 1 and events[0].payload["carrier_max_unconsumed"] == 9


def test_the_fleet_lease_sweep_reads_the_same_work_count(monkeypatch, tmp_path):
    """The clear mark reads the SAME count the carrier axis thresholds. A lease on
    a carrier of pure bookkeeping (raw 9, work 0) retires — the raw-only mark would
    hold it (9 > 4)."""
    _carrier_env(monkeypatch, threshold=5)  # clear mark = 5 x 0.8 = 4
    repo = _shallow_raw_carrier(tmp_path, sid=_SID_SHALLOW_RAW,
                                self_heal=5, merges=4, work=0)
    calls = _lease_queue(monkeypatch, tmp_path, [_lease("g-book", _SID_SHALLOW_RAW)])
    monkeypatch.setattr(WD, "_live_body_sids", lambda _w: {_SID_SHALLOW_RAW})
    monkeypatch.setattr(WD, "_box_id", lambda: "cc-test")
    p = WD.GitDriftProbe(_Ctx(repo))
    events = p.check()
    # The carrier axis stays silent (work 0); the sweep retires the lease on work 0.
    assert _writes(calls, "status") == [("g-book", "skipped")], calls
    assert [e.event for e in events] == ["git_drift_fleet_lease_retired"]
    assert "holds 0 commit(s)" in dict(_writes(calls, "outcome_note"))["g-book"]


def test_the_fleet_lease_sweep_holds_a_carrier_with_real_work(monkeypatch, tmp_path):
    """Positive control: a carrier at work depth 5 (threshold 5, clear mark 4) is
    NOT retired by the sweep — the work count, not the raw count, decides. Its raw
    count (14) is over the mark too, so a raw-only reading would coincidentally hold
    it; the axis test above is what separates work from raw. The lease survives."""
    _carrier_env(monkeypatch, threshold=5)
    repo = _shallow_raw_carrier(tmp_path, sid=_SID_SHALLOW_RAW,
                                self_heal=5, merges=4, work=5)
    calls = _lease_queue(monkeypatch, tmp_path, [_lease("g-band", _SID_SHALLOW_RAW)])
    monkeypatch.setattr(WD, "_live_body_sids", lambda _w: {_SID_SHALLOW_RAW})
    monkeypatch.setattr(WD, "_box_id", lambda: "cc-test")
    p = WD.GitDriftProbe(_Ctx(repo))
    assert p.check() == []
    assert calls == [], "a carrier holding 5 work commits is over the clear mark of 4"


def test_the_filed_refs_list_both_the_work_and_raw_counts(monkeypatch, tmp_path):
    """The filed goal's `live-carrier-refs` line carries BOTH counts per ref, so a
    reader re-measuring from the goal sees the decomposition instead of hand-deriving
    it (g-378-18314). The raw is shown only when it differs from the work count."""
    _carrier_env(monkeypatch, threshold=5)
    repo = _shallow_raw_carrier(tmp_path, sid=_SID_SHALLOW_RAW,
                                self_heal=5, merges=4, work=0)
    monkeypatch.setattr(WD, "_live_body_sids", lambda _w: {_SID_SHALLOW_RAW})
    p = WD.GitDriftProbe(_Ctx(repo))
    depths = p._carrier_depths(repo)
    payload = {
        "agent": "testagent", "branch": "main", "ahead": 0, "ahead_raw": 0,
        "behind": 0, "ahead_basis": None, "ahead_behind_error": None,
        "carrier_refs": depths["refs"], "carrier_max_unconsumed": 0,
        "carrier_skipped": False, "carrier_skip_reason": None,
        "disk_used_pct": 1.0, "disk_free_gib": 100.0, "host_drive_free_gib": None,
        "fetched_this_tick": True, "stale_basis": False,
        "thresholds": {"unconsumed_threshold": 5}, "breaches": [],
        "priority": "MEDIUM", "consecutive_breach": 2,
    }
    # The same refs-list expression the filer builds (kept inline here so the test
    # pins the shape without driving the whole filing path).
    refs = "; ".join(
        f"{r['ref']} ({r['unconsumed']} work"
        + (f", {r['unconsumed_raw']} raw"
           if r.get("unconsumed_raw") is not None
           and r["unconsumed_raw"] != r["unconsumed"] else "")
        + " unconsumed)"
        for r in payload["carrier_refs"]) or "none live"
    assert "0 work, 9 raw unconsumed" in refs, refs


# ── the latch check on a queue it cannot read ────────────────────────────────

def test_an_unreadable_queue_reads_as_covered_and_keeps_the_latch(monkeypatch, tmp_path):
    """_covering_goal_open fails open to "open" on a queue read failure, as its own
    comment says: an unreadable queue must not release the latch, because the re-file's
    dedup reads the same queue and would file a duplicate goal (research repo
    mind-code-findings.md, entry 2026-12-14 early morning ET, finding 3). A missing
    queue is the control: it is a clean read that holds no goal."""
    world = tmp_path / "world"
    world.mkdir()
    monkeypatch.setitem(sys.modules, "_paths", types.SimpleNamespace(WORLD_DIR=str(world)))
    agent = tmp_path / "agent"
    agent.mkdir()
    p = WD.GitDriftProbe(_Ctx(tmp_path, agent_dir=agent))
    assert p._covering_goal_open(dict(_PAYLOAD)) is False      # no queue file: nothing covers it
    (world / "aspirations.jsonl").mkdir()                       # a queue that cannot be opened
    assert p._covering_goal_open(dict(_PAYLOAD)) is True
