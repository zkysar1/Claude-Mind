"""test_protected_root_autospawn_refusal.py —  regression test.

Pins the protected-workspace autospawn refusal at BOTH daemon spawn chokepoints:

  * ``core/scripts/mind-api-start.sh``  (direct / hook / ``/start`` path)
  * ``core/scripts/_runtime.sh``        (``rt_spawn`` wrapper auto-spawn path)

The defect (billed DEV run, 2026-12): a wrapper on an operator box reached a
Mind workspace as its ``PROJECT_ROOT`` and auto-spawned a daemon THERE, losing
the Mind. The refusal is generic and domain-free: ``RT_PROTECTED_ROOT`` names
the workspace a box must never claim a daemon into; when ``PROJECT_ROOT`` sits
inside it, the spawn is refused.

SEPARATION NOTE (g-378-19447 ask (c), 2026-12-20): ``RT_NO_AUTOSPAWN`` is NOT
an override for these two gates — it is the independent no-autospawn pin,
refused unconditionally at both chokepoints regardless of ``RT_PROTECTED_ROOT``
(the old g-378-18952 wording "the deliberate override" described the then-new
behavior where the pin lifted the protected refusal; it has since been
re-shaped: the pin now fails closed on its own, see
``test_no_autospawn_refusal.py``). These tests therefore exercise the
protected-root refusal with the pin ABSENT, which is what they pin.

HARNESS NOTE (why the tests shape PROJECT_ROOT the way they do):
``_paths.sh`` unconditionally exports ``PROJECT_ROOT`` as the repo root of
wherever the script tree lives, so an env-injected ``PROJECT_ROOT`` never
survives sourcing. The gate reads ``PROJECT_ROOT`` at CALL time, and in the
field the value that reached the gate was the wrapper's own project root —
the Mind workspace. The tests reproduce that condition faithfully:

  * rt_spawn tests: ``PROJECT_ROOT`` is re-assigned AFTER sourcing
    ``_runtime.sh`` (the gate sees it when ``rt_spawn`` runs).
  * mind-api-start.sh tests: a copy of the launcher + its sourced siblings is
    placed at ``<ws>/core/scripts/`` so ``_paths.sh``'s script-location
    derivation resolves ``PROJECT_ROOT`` to the workspace itself — the actual
    incident shape (a script tree anchored inside the Mind workspace).

Non-destructive by construction: runtime/pid/log paths point at tmp dirs, so
even a regressed gate has no live PID to kill and the assertions still catch
the regression via the spawn log / stderr.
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

# Sibling files mind-api-start.sh sources at top level; the workspace copy
# needs them all or the sourced chain breaks before the gate.
_START_SIBLINGS = (
    "_paths.sh",
    "_daemon_env_scrub.sh",
    "_daemon_host_hold.sh",
    "_daemon_drain_wait.sh",
    "_protected_root_gate.sh",
    "_under_pytest.sh",
)

# Env vars the gate chain reads; removed so each test controls them.
_GATE_VARS = ("RT_DIR", "RUNTIME_DIR", "MIND_ALLOW_SHARED_DAEMON_FROM_TEST",
              "RT_PROTECTED_ROOT", "RT_NO_AUTOSPAWN", "RT_SPAWN_LOG",
              "RT_PID_FILE", "RT_PORT_FILE", "RT_PARENT_PID_FILE",
              "INBOUND_SPOOL_ROOT", "INBOUND_ENVIRONMENT_KEY",
              "WORLD_PATH", "WORLD_DIR", "MIND_WORLD")


def _clean_env(**overrides) -> dict:
    """Env with the gate-relevant overrides removed, then re-applied.

    PYTEST_CURRENT_TEST is left INTACT — this test runs under pytest, and the
    protected-root gate does not key on it, so its presence is harmless here.
    """
    env = {k: v for k, v in os.environ.items() if k not in _GATE_VARS}
    env.update({k: str(v) for k, v in overrides.items()})
    return env


def _make_workspace_copy(tmp_path: Path) -> tuple[Path, Path]:
    """Copy the launcher + sourced siblings into <ws>/core/scripts/.

    _paths.sh derives PROJECT_ROOT from the script's own location
    (SCRIPT_DIR -> CORE_ROOT -> PROJECT_ROOT), so the copy resolves
    PROJECT_ROOT to the workspace itself — the field condition.
    Returns (workspace_root, copied_launcher_path).
    """
    ws = tmp_path / "mind-workspace"
    scripts = ws / "core" / "scripts"
    scripts.mkdir(parents=True)
    copy_start = scripts / "mind-api-start.sh"
    shutil.copy2(START_SH, copy_start)
    for sib in _START_SIBLINGS:
        shutil.copy2(CORE_SCRIPTS / sib, scripts / sib)
    return ws, copy_start


# ────────────────────────── mind-api-start.sh ──────────────────────────────


def test_mind_api_start_refuses_protected_root(tmp_path):
    """Launcher anchored inside RT_PROTECTED_ROOT must refuse (rc=1, stderr).

    The copy at <ws>/core/scripts/ makes _paths.sh resolve PROJECT_ROOT to the
    workspace; with RT_PROTECTED_ROOT naming the workspace, the gate fires.
    RUNTIME_DIR isolates the runtime dir so the shared-runtime claim gate
    (which sits BEFORE this one) does not fire first with its own message.
    """
    ws, copy_start = _make_workspace_copy(tmp_path)
    runtime_dir = tmp_path / "runtime"
    runtime_dir.mkdir()
    proc = subprocess.run(
        [BASH, str(copy_start)],
        capture_output=True, text=True, timeout=60,
        cwd=str(ws),
        env=_clean_env(RT_PROTECTED_ROOT=str(ws), RUNTIME_DIR=str(runtime_dir)),
    )
    assert proc.returncode == 1, (
        f"expected refusal rc=1, got {proc.returncode}. stderr={proc.stderr[:600]}"
    )
    assert "REFUSED" in proc.stderr, f"no refusal message. stderr={proc.stderr[:600]}"
    assert "protected workspace" in proc.stderr, (
        f"refusal did not name the protected root. stderr={proc.stderr[:600]}"
    )
    assert "RT_NO_AUTOSPAWN=1" in proc.stderr, (
        f"refusal did not name the override. stderr={proc.stderr[:600]}"
    )


def test_mind_api_start_protected_root_without_the_pin_still_refuses(tmp_path):
    """With the pin ABSENT the protected-root gate still refuses, unchanged.

    Re-shaped 2026-12-20 (g-378-19447 ask (c)): RT_NO_AUTOSPAWN=1 is no longer
    an override for the protected refusal — the pin now refuses on its own at
    BOTH chokepoints (test_no_autospawn_refusal.py), so this test exercises the
    protected refusal with the pin absent, which is the condition the g-378-18952
    gate exists for.
    """
    ws, copy_start = _make_workspace_copy(tmp_path)
    runtime_dir = tmp_path / "runtime"
    runtime_dir.mkdir()
    proc = subprocess.run(
        [BASH, str(copy_start)],
        capture_output=True, text=True, timeout=90,
        cwd=str(ws),
        env=_clean_env(RT_PROTECTED_ROOT=str(ws), RUNTIME_DIR=str(runtime_dir)),
    )
    assert proc.returncode == 1, (
        f"expected refusal rc=1, got {proc.returncode}. stderr={proc.stderr[:600]}"
    )
    assert "protected workspace" in proc.stderr, (
        f"protected gate did not fire without the pin. stderr={proc.stderr[:600]}"
    )
    assert "REFUSED" in proc.stderr, (
        f"no refusal message. stderr={proc.stderr[:600]}"
    )


# ─────────────────────────────── rt_spawn ──────────────────────────────────


def _rt_spawn_script(protected: Path, *, override: bool) -> str:
    """bash body: source _runtime.sh, set PROJECT_ROOT to the workspace, rt_spawn.

    PROJECT_ROOT is assigned AFTER sourcing because _paths.sh unconditionally
    exports the repo root of the script tree; the gate reads PROJECT_ROOT at
    call time, and in the field that value was the wrapper's own project root
    (the Mind workspace).
    """
    lines = [
        "set -u",
        f'source "{RUNTIME_SH.as_posix()}"',
    ]
    if override:
        lines.append(f'PROJECT_ROOT="{protected.as_posix()}"')
        lines.append("export PROJECT_ROOT")
    lines += [
        "rt_spawn",
        'echo "RC=$?"',
    ]
    return "\n".join(lines) + "\n"


def test_rt_spawn_refuses_protected_root(tmp_path):
    """rt_spawn must refuse the protected-root claim and return 0 (never 1).

    Returning non-zero would trip `set -e` in a bare caller. RT_DIR points at
    a tmp file, so even a regressed gate has no live PID to kill.
    """
    spawn_log = tmp_path / "spawn.log"
    pid_file = tmp_path / "daemon.pid"
    protected = tmp_path / "mind-workspace"
    protected.mkdir()

    proc = subprocess.run(
        [BASH, "-c", _rt_spawn_script(protected, override=True)],
        capture_output=True, text=True, timeout=60, cwd=str(protected),
        env=_clean_env(RT_SPAWN_LOG=spawn_log, RT_PID_FILE=pid_file,
                       RT_PROTECTED_ROOT=str(protected)),
    )

    assert "RC=0" in proc.stdout, (
        f"rt_spawn must return 0 on refusal (set -e contract). stdout={proc.stdout[:400]} "
        f"stderr={proc.stderr[:400]}"
    )
    log = spawn_log.read_text(encoding="utf-8") if spawn_log.exists() else ""
    assert "REFUSED" in log, f"no refusal logged to spawn.log. log={log[:600]}"
    assert "protected workspace" in log, f"refusal did not name protected root. log={log[:600]}"
    assert "RT_NO_AUTOSPAWN=1" in log, f"refusal did not name the override. log={log[:600]}"
    assert "attempting daemon start" not in log, (
        "rt_spawn proceeded to spawn despite the gate"
    )


def test_rt_spawn_protected_root_unset_gate_inert(tmp_path):
    """Without RT_PROTECTED_ROOT the gate is inert (regression pin for -n guard).

    The workspace copy carries a minimal _daemon_host_hold.sh stub so the
    spawn path can proceed past the (now-inert) protected gate without
    sourcing the real repo's helper. The backgrounded `python -m mind_api.src`
    dies immediately on ImportError (no package in the tmp workspace) and is
    fully redirected — nothing survives the test.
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
        env=_clean_env(RT_SPAWN_LOG=spawn_log, RT_PID_FILE=pid_file),
    )

    assert "RC=0" in proc.stdout, (
        f"rt_spawn returned non-zero with the gate inert. stdout={proc.stdout[:400]} "
        f"stderr={proc.stderr[:400]}"
    )
    log = spawn_log.read_text(encoding="utf-8") if spawn_log.exists() else ""
    assert "REFUSED" not in log, (
        f"gate fired with RT_PROTECTED_ROOT unset. log={log[:600]}"
    )
    assert "attempting daemon start" in log, (
        f"gate did not merely stay inert — spawn never reached. log={log[:600]}"
    )