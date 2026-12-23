"""test_protected_root_vessel_exemption.py —  regression test.

Pins the VESSEL EXEMPTION at BOTH daemon spawn chokepoints:

  * ``core/scripts/mind-api-start.sh``  (direct / hook / ``/start`` path)
  * ``core/scripts/_runtime.sh``        (``rt_spawn`` wrapper auto-spawn path)

The defect: the protected-workspace autospawn gate (g-378-18952) refused EVERY
box whose PROJECT_ROOT sat inside RT_PROTECTED_ROOT — including the environment
vessel that OWNS the protected workspace, where a daemon must be allowed. The
exemption is decided by ``_protected_root_gate.sh`` from box-known env signals
only (never a host name, never a product term):

  1. INBOUND_SPOOL_ROOT set and existing;
  2. this box's OWN world root (WORLD_PATH or WORLD_DIR) sits UNDER the spool
     root — the same containment test inbound_drain.py's _destination_fence
     applies;
  3. INBOUND_ENVIRONMENT_KEY non-empty AND <spool root>/<key> existing.

All three required; anything missing reads as NOT a vessel and the gate still
refuses (fails closed).

Harness shape mirrors test_protected_root_autospawn_refusal.py: PROJECT_ROOT
inside the protected root is reproduced by the script-tree-copy trick for the
launcher and by post-source assignment for rt_spawn. Non-destructive: runtime
paths point at tmp dirs.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

from _bash_helpers import BASH  # noqa: E402

CORE_SCRIPTS = SCRIPT_DIR.parent
RUNTIME_SH = CORE_SCRIPTS / "_runtime.sh"
START_SH = CORE_SCRIPTS / "mind-api-start.sh"

_START_SIBLINGS = (
    "_paths.sh",
    "_daemon_env_scrub.sh",
    "_daemon_host_hold.sh",
    "_daemon_drain_wait.sh",
    "_protected_root_gate.sh",
    "_under_pytest.sh",
)

_GATE_VARS = ("RT_DIR", "RUNTIME_DIR", "MIND_ALLOW_SHARED_DAEMON_FROM_TEST",
              "RT_PROTECTED_ROOT", "RT_NO_AUTOSPAWN", "RT_SPAWN_LOG",
              "RT_PID_FILE", "RT_PORT_FILE", "RT_PARENT_PID_FILE",
              "INBOUND_SPOOL_ROOT", "INBOUND_ENVIRONMENT_KEY",
              "WORLD_PATH", "WORLD_DIR", "MIND_WORLD")


def _clean_env(**overrides) -> dict:
    """Env with the gate-relevant overrides removed, then re-applied."""
    env = {k: v for k, v in os.environ.items() if k not in _GATE_VARS}
    env.update({k: str(v) for k, v in overrides.items()})
    return env


def _make_vessel_env(tmp_path: Path, ws: Path) -> dict:
    """A complete, consistent vessel-identity declaration for box=tmp workspace.

    spool root -> tmp_path/spool; the box's world root is <spool>/<key>/world
    (UNDER the spool root); the environment key directory exists.

    MIND_WORLD is set (not just WORLD_PATH) because _paths.sh — sourced by both
    chokepoints — resolves WORLD_DIR from MIND_WORLD first and then RE-EXPORTS
    WORLD_PATH from the resolved value. A plain WORLD_PATH override is clobbered
    on a box with .mind-data/; MIND_WORLD survives the resolution and the
    re-exported WORLD_PATH then carries the vessel's own world root.
    """
    spool = tmp_path / "spool"
    key = "testenv+vessel1"
    world = spool / key / "world"
    world.mkdir(parents=True)
    return {
        "INBOUND_SPOOL_ROOT": str(spool),
        "INBOUND_ENVIRONMENT_KEY": key,
        "MIND_WORLD": str(world),
        "WORLD_PATH": str(world),
    }


def _make_workspace_copy(tmp_path: Path) -> tuple[Path, Path]:
    """Copy the launcher + sourced siblings into <ws>/core/scripts/ (launcher's
    PROJECT_ROOT resolves to the workspace itself). Returns (ws, copy_start)."""
    ws = tmp_path / "mind-workspace"
    scripts = ws / "core" / "scripts"
    scripts.mkdir(parents=True)
    copy_start = scripts / "mind-api-start.sh"
    shutil.copy2(START_SH, copy_start)
    for sib in _START_SIBLINGS:
        shutil.copy2(CORE_SCRIPTS / sib, scripts / sib)
    return ws, copy_start


# ────────────────────────── mind-api-start.sh ──────────────────────────────


def test_mind_api_start_vessel_exempt_spawns_not_refused(tmp_path):
    """A vessel box inside the protected root must NOT hit the refusal gate.

    With the full vessel declaration set, the exemption lifts the refusal; the
    spawn then dies on the workspace copy's missing mind_api package (no
    protected-workspace message anywhere in stderr is what this pin asserts).
    """
    ws, copy_start = _make_workspace_copy(tmp_path)
    runtime_dir = tmp_path / "runtime"
    runtime_dir.mkdir()
    proc = subprocess.run(
        [BASH, str(copy_start)],
        capture_output=True, text=True, timeout=90,
        cwd=str(ws),
        env=_clean_env(RT_PROTECTED_ROOT=str(ws), RUNTIME_DIR=str(runtime_dir),
                       **_make_vessel_env(tmp_path, ws)),
    )
    assert "protected workspace" not in proc.stderr, (
        f"vessel exemption did not lift the refusal. stderr={proc.stderr[:600]}"
    )
    assert "REFUSED" not in proc.stderr, (
        f"an unexpected refusal fired on the vessel box. stderr={proc.stderr[:600]}"
    )


def test_mind_api_start_partial_vessel_signal_still_refused(tmp_path):
    """A fleet box that mounts the spool but whose world is NOT under it: refused.

    The containment test is the load-bearing one — signal 2 missing must read
    as not-a-vessel even when signals 1 and 3 are present.
    """
    ws, copy_start = _make_workspace_copy(tmp_path)
    runtime_dir = tmp_path / "runtime"
    runtime_dir.mkdir()
    spool = tmp_path / "spool"
    key = "testenv+vessel1"
    (spool / key).mkdir(parents=True)
    # World root OUTSIDE the spool root: a fleet box, not the vessel.
    proc = subprocess.run(
        [BASH, str(copy_start)],
        capture_output=True, text=True, timeout=60,
        cwd=str(ws),
        env=_clean_env(RT_PROTECTED_ROOT=str(ws), RUNTIME_DIR=str(runtime_dir),
                       INBOUND_SPOOL_ROOT=str(spool),
                       INBOUND_ENVIRONMENT_KEY=key,
                       MIND_WORLD=str(tmp_path / "elsewhere"),
                       WORLD_PATH=str(tmp_path / "elsewhere")),
    )
    assert proc.returncode == 1, (
        f"expected refusal rc=1 for partial vessel signal, got {proc.returncode}. "
        f"stderr={proc.stderr[:600]}"
    )
    assert "protected workspace" in proc.stderr, (
        f"refusal did not name the protected root. stderr={proc.stderr[:600]}"
    )


# ─────────────────────────────── rt_spawn ──────────────────────────────────


def _rt_spawn_vessel_script(protected: Path) -> str:
    """bash body: source _runtime.sh, set PROJECT_ROOT to the workspace, rt_spawn."""
    lines = [
        "set -u",
        f'source "{RUNTIME_SH.as_posix()}"',
        f'PROJECT_ROOT="{protected.as_posix()}"',
        "export PROJECT_ROOT",
        "rt_spawn",
        'echo "RC=$?"',
    ]
    return "\n".join(lines) + "\n"


def test_rt_spawn_vessel_exempt_spawns_not_refused(tmp_path):
    """rt_spawn on a proven vessel box must pass the gate and attempt the spawn.

    The tmp workspace carries stubs for the sibling gates the spawn path sources
    (host-hold) so the exempt branch is what lets the run reach the spawn log.
    """
    spawn_log = tmp_path / "spawn.log"
    pid_file = tmp_path / "daemon.pid"
    protected = tmp_path / "mind-workspace"
    (protected / "core" / "scripts").mkdir(parents=True)
    (protected / "core" / "scripts" / "_daemon_host_hold.sh").write_text(
        "daemon_host_hold() { _dhh_state=clear; _dhh_host=''; _dhh_age=0; }\n",
        encoding="utf-8",
    )
    vessel = _make_vessel_env(tmp_path, protected)

    proc = subprocess.run(
        [BASH, "-c", _rt_spawn_vessel_script(protected)],
        capture_output=True, text=True, timeout=60, cwd=str(protected),
        env=_clean_env(RT_SPAWN_LOG=spawn_log, RT_PID_FILE=pid_file,
                       RT_PROTECTED_ROOT=str(protected), **vessel),
    )

    assert "RC=0" in proc.stdout, (
        f"rt_spawn returned non-zero on the exempt path. stdout={proc.stdout[:400]} "
        f"stderr={proc.stderr[:400]}"
    )
    log = spawn_log.read_text(encoding="utf-8") if spawn_log.exists() else ""
    assert "REFUSED" not in log, (
        f"vessel exemption did not lift the refusal at rt_spawn. log={log[:600]}"
    )
    assert "attempting daemon start" in log, (
        f"the exempt box never reached the spawn. log={log[:600]}"
    )


def test_rt_spawn_no_vessel_signal_still_refused(tmp_path):
    """The operator box: inside the protected root with NO vessel declaration.

    This is the original refusal, re-pinned at the new call site — the exemption
    must not have loosened the default.
    """
    spawn_log = tmp_path / "spawn.log"
    pid_file = tmp_path / "daemon.pid"
    protected = tmp_path / "mind-workspace"
    protected.mkdir()

    proc = subprocess.run(
        [BASH, "-c", _rt_spawn_vessel_script(protected)],
        capture_output=True, text=True, timeout=60, cwd=str(protected),
        env=_clean_env(RT_SPAWN_LOG=spawn_log, RT_PID_FILE=pid_file,
                       RT_PROTECTED_ROOT=str(protected)),
    )

    assert "RC=0" in proc.stdout, (
        f"rt_spawn must return 0 on refusal (set -e contract). stdout={proc.stdout[:400]} "
        f"stderr={proc.stderr[:400]}"
    )
    log = spawn_log.read_text(encoding="utf-8") if spawn_log.exists() else ""
    assert "REFUSED" in log, f"no refusal logged. log={log[:600]}"
    assert "protected workspace" in log, f"refusal did not name protected root. log={log[:600]}"
    assert "attempting daemon start" not in log, (
        "rt_spawn proceeded to spawn on the operator box"
    )


def test_rt_spawn_world_not_under_spool_still_refused(tmp_path):
    """Fleet box: spool mounted, key dir present, but world root NOT under spool.

    Signal 2 missing reads as not-a-vessel even with 1 and 3 present.
    """
    spawn_log = tmp_path / "spawn.log"
    pid_file = tmp_path / "daemon.pid"
    protected = tmp_path / "mind-workspace"
    protected.mkdir()
    spool = tmp_path / "spool"
    key = "testenv+vessel1"
    (spool / key).mkdir(parents=True)

    proc = subprocess.run(
        [BASH, "-c", _rt_spawn_vessel_script(protected)],
        capture_output=True, text=True, timeout=60, cwd=str(protected),
        env=_clean_env(RT_SPAWN_LOG=spawn_log, RT_PID_FILE=pid_file,
                       RT_PROTECTED_ROOT=str(protected),
                       INBOUND_SPOOL_ROOT=str(spool),
                       INBOUND_ENVIRONMENT_KEY=key,
                       MIND_WORLD=str(tmp_path / "elsewhere"),
                       WORLD_PATH=str(tmp_path / "elsewhere")),
    )

    assert "RC=0" in proc.stdout, (
        f"rt_spawn returned non-zero. stdout={proc.stdout[:400]} stderr={proc.stderr[:400]}"
    )
    log = spawn_log.read_text(encoding="utf-8") if spawn_log.exists() else ""
    assert "REFUSED" in log, (
        f"fleet box with world outside the spool was exempted. log={log[:600]}"
    )
    assert "attempting daemon start" not in log, (
        "rt_spawn proceeded to spawn on the fleet box"
    )