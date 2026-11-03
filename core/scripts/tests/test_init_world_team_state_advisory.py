""": init-world.sh step 9.7 (team-state init) must be ADVISORY.

Under `set -euo pipefail` a failing team-state-init.sh used to exit init-world.sh
BEFORE the final `touch .initialized`, so a fully seeded world read as never
initialized. This test runs the REAL 9.7 block, sliced from the script by its
section markers, under the script's own shell options with a stub that fails, and
asserts the shell survives to the marker write. The mutation control re-introduces
the fatal form and must fail the same assertion.
"""
import os
import subprocess

from _bash_helpers import BASH
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "init-world.sh"
OPEN = "# --- 9.7. Team state ---"
CLOSE = "# --- 10. Changelog ---"
FATAL_FORM = (
    OPEN + '\nbash "$CORE_ROOT/scripts/team-state-init.sh"\n'
    'echo "  Initialized team-state.yaml"\n\n'
)


def _block() -> str:
    text = SCRIPT.read_text(encoding="utf-8")
    assert text.count(OPEN) == 1 and text.count(CLOSE) == 1
    a, b = text.index(OPEN), text.index(CLOSE)
    assert a < b
    return text[a:b]


def _run(block: str, tmp_path: Path, stub_rc: int):
    core = tmp_path / "core" / "scripts"
    core.mkdir(parents=True)
    (core / "team-state-init.sh").write_text(
        f"#!/usr/bin/env bash\necho missing_agent_header >&2\nexit {stub_rc}\n", encoding="utf-8"
    )
    marker = tmp_path / ".initialized"
    prog = "set -euo pipefail\n" + block + f'\ntouch "{marker}"\n'
    env = {k: v for k, v in os.environ.items() if k not in ("MIND_AGENT", "MIND_AGENT")}
    env["CORE_ROOT"] = str(tmp_path / "core")
    r = subprocess.run([BASH, "-c", prog], capture_output=True, text=True, env=env, timeout=60)
    return r, marker


def test_failing_team_state_init_still_reaches_initialized_marker(tmp_path):
    r, marker = _run(_block(), tmp_path, stub_rc=1)
    assert r.returncode == 0, r.stderr
    assert marker.exists()
    assert "WARN: team-state init failed (rc=1)" in r.stderr


def test_succeeding_team_state_init_reports_initialized(tmp_path):
    r, marker = _run(_block(), tmp_path, stub_rc=0)
    assert r.returncode == 0 and marker.exists()
    assert "Initialized team-state.yaml" in r.stdout
    assert "WARN" not in r.stderr


def test_mutation_control_fatal_form_is_caught(tmp_path):
    r, marker = _run(FATAL_FORM, tmp_path, stub_rc=1)
    assert r.returncode != 0 and not marker.exists()


def test_team_state_init_runs_with_autospawn_suppressed(tmp_path):
    """ outcome 2: world init must not start a daemon at provision time.
    The stub records the env it was given; RT_NO_AUTOSPAWN must be 1."""
    probe = tmp_path / "seen-env"
    block = _block()
    r, _ = _run(block, tmp_path, stub_rc=0)
    stub = tmp_path / "core" / "scripts" / "team-state-init.sh"
    stub.write_text(f'#!/usr/bin/env bash\necho "${{RT_NO_AUTOSPAWN:-unset}}" > "{probe}"\n', encoding="utf-8")
    r2 = subprocess.run([BASH, "-c", "set -euo pipefail\n" + block], capture_output=True, text=True,
                        env={**os.environ, "CORE_ROOT": str(tmp_path / "core")}, timeout=60)
    assert r2.returncode == 0, r2.stderr
    assert probe.read_text().strip() == "1"


def test_mutation_control_unsuppressed_autospawn_is_caught(tmp_path):
    probe = tmp_path / "seen-env"
    block = _block().replace("RT_NO_AUTOSPAWN=1 ", "")
    assert "RT_NO_AUTOSPAWN" in _block() and "RT_NO_AUTOSPAWN=1 bash" not in block
    _run(block, tmp_path, stub_rc=0)
    stub = tmp_path / "core" / "scripts" / "team-state-init.sh"
    stub.write_text(f'#!/usr/bin/env bash\necho "${{RT_NO_AUTOSPAWN:-unset}}" > "{probe}"\n', encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if k != "RT_NO_AUTOSPAWN"}
    env["CORE_ROOT"] = str(tmp_path / "core")
    subprocess.run([BASH, "-c", "set -euo pipefail\n" + block], capture_output=True, text=True, env=env, timeout=60)
    assert probe.read_text().strip() == "unset"


# ---- : the marker is deliberately the LAST statement -----------------------------------------------
# `.initialized` means "the whole seed finished". The fresh-box S3 pull and the stub seed both key on its absence
# (: a marker written over a partial tree permanently closed the gate on a box missing subtrees), and an
# unmarked re-entry is only an idempotent per-file backfill, so a late failure heals on the next run. Writing the
# marker earlier would trade that self-healing for the  failure class.
MARKER = 'touch "$WORLD/.initialized"'


def _marker_is_last_seed_statement(text: str) -> bool:
    if text.count(MARKER) != 1:
        return False
    i = text.index(MARKER)
    last_section = max(text.rfind(m) for m in (OPEN, CLOSE, "# --- 10b. Deletion record ---"))
    return i > last_section


def test_marker_is_written_after_every_numbered_section():
    assert _marker_is_last_seed_statement(SCRIPT.read_text(encoding="utf-8"))


def test_mutation_control_marker_moved_before_optional_steps_is_caught():
    text = SCRIPT.read_text(encoding="utf-8")
    moved = text.replace(MARKER, "true", 1).replace(OPEN, MARKER + "\n" + OPEN, 1)
    assert moved.count(MARKER) == 1 and not _marker_is_last_seed_statement(moved)
