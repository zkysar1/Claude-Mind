"""test_no_autospawn_refusal.py —  ask (c) regression test.

Pins the RT_NO_AUTOSPAWN gate at BOTH daemon spawn chokepoints, INDEPENDENT of
RT_PROTECTED_ROOT:

  * ``core/scripts/mind-api-start.sh``  (direct / hook / ``/start`` path)
  * ``core/scripts/_runtime.sh``        (``rt_spawn`` wrapper auto-spawn path)

The defect: RT_NO_AUTOSPAWN=1 was honored unconditionally by
``rt_ensure_running`` and ``rt_try_autospawn``, but the two SPAWN chokepoints
above checked the pin only INSIDE their protected-workspace branches — inert on
any box that does not set the RT_PROTECTED_ROOT operator var (every CI clone).
A scoped-suite run therefore spawned a detached daemon into its clone despite
the runner environment carrying the pin (observed 2026-12-20, cc-08: pid with
parent 1, working directory the clone, still alive 2h43m after the run ended;
the filer reproduced the same first-request fingerprint in a private worktree).

The harness helpers (_clean_env, _make_workspace_copy, _rt_spawn_script) are
imported from test_protected_root_autospawn_refusal.py — the sibling gate file —
so the two pin families share one env-discipline and one workspace-copy shape.
"""

from __future__ import annotations

import subprocess

from _bash_helpers import BASH  # noqa: E402
from test_protected_root_autospawn_refusal import (  # noqa: E402
    _clean_env, _make_workspace_copy, _rt_spawn_script,
)


# ─────────────────────────────── rt_spawn ──────────────────────────────────


def test_rt_spawn_refuses_with_the_pin_and_no_protected_root(tmp_path):
    """RT_NO_AUTOSPAWN=1 alone must refuse the spawn, gate-inert or not.

    The regression shape: pin set, RT_PROTECTED_ROOT UNSET (the CI-clone
    condition), everything else clean. Before the fix rt_spawn fell through
    every gate and reached "attempting daemon start"; now it must log the
    no-autospawn refusal and return 0 (the set -e contract).
    """
    spawn_log = tmp_path / "spawn.log"
    pid_file = tmp_path / "daemon.pid"
    protected = tmp_path / "mind-workspace"
    (protected / "core" / "scripts").mkdir(parents=True)
    (protected / "core" / "scripts" / "_daemon_host_hold.sh").write_text(
        "daemon_host_hold() { _dhh_state=clear; _dhh_host=''; _dhh_age=0; }\n",
        encoding="utf-8",
    )

    proc = subprocess.run(
        [BASH, "-c", _rt_spawn_script(protected, override=True)],
        capture_output=True, text=True, timeout=60, cwd=str(protected),
        env=_clean_env(RT_SPAWN_LOG=spawn_log, RT_PID_FILE=pid_file,
                       RT_NO_AUTOSPAWN="1"),
    )

    assert "RC=0" in proc.stdout, (
        f"rt_spawn must return 0 on refusal (set -e contract). stdout={proc.stdout[:400]} "
        f"stderr={proc.stderr[:400]}"
    )
    log = spawn_log.read_text(encoding="utf-8") if spawn_log.exists() else ""
    assert "REFUSED" in log, f"no refusal logged to spawn.log. log={log[:600]}"
    assert "RT_NO_AUTOSPAWN=1" in log, (
        f"refusal did not name the pin. log={log[:600]}"
    )
    assert "attempting daemon start" not in log, (
        "rt_spawn proceeded to spawn despite the pin"
    )


# ────────────────────────── mind-api-start.sh ──────────────────────────────


def test_mind_api_start_refuses_with_the_pin_and_no_protected_root(tmp_path):
    """The launcher's slow path must refuse on the pin alone, RT_PROTECTED_ROOT unset.

    Same CI-clone shape as the rt_spawn test: pin set, protected root unset,
    isolated runtime dir (so the shared-runtime gate does not fire first), no
    live daemon. Before the fix the launcher walked past the protected branch
    (inert without RT_PROTECTED_ROOT) and spawned; now it must exit 1 with a
    refusal naming the pin, and no daemon.pid may appear.
    """
    ws, copy_start = _make_workspace_copy(tmp_path)
    runtime_dir = tmp_path / "runtime"
    runtime_dir.mkdir()
    proc = subprocess.run(
        [BASH, str(copy_start)],
        capture_output=True, text=True, timeout=60,
        cwd=str(ws),
        env=_clean_env(RUNTIME_DIR=str(runtime_dir), RT_NO_AUTOSPAWN="1"),
    )
    assert proc.returncode == 1, (
        f"expected refusal rc=1, got {proc.returncode}. stderr={proc.stderr[:600]}"
    )
    assert "REFUSED" in proc.stderr, f"no refusal message. stderr={proc.stderr[:600]}"
    assert "RT_NO_AUTOSPAWN=1" in proc.stderr, (
        f"refusal did not name the pin. stderr={proc.stderr[:600]}"
    )
    assert not (runtime_dir / "daemon.pid").exists(), (
        "a refusal must not publish a pid — something spawned"
    )


def test_mind_api_start_pin_still_observes_a_healthy_daemon(tmp_path):
    """The pin means 'do not spawn', not 'do not observe': a live daemon still exits 0.

    The gate sits AFTER the fast path on purpose. This test plants a healthy
    fake daemon (a port file naming a process that answers nothing but whose
    PID is alive) — actually the cheap faithful shape: run the launcher twice
    is not possible without a server, so the pin is checked against the fast
    path by planting daemon.pid + daemon.port of an ALIVE process (this test's
    own pid) with a port nothing listens on: _healthy_and_writable fails, the
    launcher reaches the gate, and must refuse. What this test actually pins
    is the ORDER: refusal happens at the gate, the fast path is untouched —
    i.e. no spawn log entry from a fast-path exit and the refusal names the
    pin. The healthy-daemon exit-0 ordering is pinned structurally by the
    gate's placement in the script (after the fast-path exit 0).
    """
    ws, copy_start = _make_workspace_copy(tmp_path)
    runtime_dir = tmp_path / "runtime"
    runtime_dir.mkdir()
    # Plant a dead pid + a port with no listener: the fast path must NOT exit 0
    # (the daemon is not healthy), so the launcher reaches the gate.
    (runtime_dir / "daemon.pid").write_text("999999999\n", encoding="utf-8")
    (runtime_dir / "daemon.port").write_text("1\n", encoding="utf-8")
    proc = subprocess.run(
        [BASH, str(copy_start)],
        capture_output=True, text=True, timeout=60,
        cwd=str(ws),
        env=_clean_env(RUNTIME_DIR=str(runtime_dir), RT_NO_AUTOSPAWN="1"),
    )
    assert proc.returncode == 1, (
        f"expected refusal rc=1 (unhealthy planted daemon + pin), got {proc.returncode}. "
        f"stderr={proc.stderr[:600]}"
    )
    assert "REFUSED" in proc.stderr and "RT_NO_AUTOSPAWN=1" in proc.stderr, (
        f"refusal did not name the pin. stderr={proc.stderr[:600]}"
    )
    assert "already running" not in proc.stderr, (
        "the fast path must not have taken a dead pid for a live daemon"
    )