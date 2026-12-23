"""A test run is not a hook firing ().

The hook launchers leave telemetry in the checkout they run from: a hook-fires sentinel whose mtime hook-fire-audit reads
as the hook's last fire, a .err breakage log whose non-empty size marks a broken gate, the hook-eval outcome counters, the
store-write guard's event log, and the in-process context-reads answerer's twin of its launcher's first line. A suite that
ran the real wrappers from a live checkout moved all of them, so a hook nobody had called read as freshly fired. Under
pytest (PYTEST_CURRENT_TEST set) each writer now leaves a tree the test did not make alone, as _hook_launch_count.sh already
did; a test that checks one writer unsets the variable for its child.

Every case runs the writer's own bytes (the block line cut from each wrapper, the real _hook_eval.sh, the real modules) in
a tmp tree, and pairs the quiet run with a positive control: the same bytes with the variable unset must write.
"""
import importlib.util
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = ROOT / "core" / "scripts"
sys.path.insert(0, str(SCRIPTS))

from _runtime_bash import BASH  # noqa: E402
import _context_reads_fast as crf  # noqa: E402
import forge_enforcement_triad as forge  # noqa: E402

# The constitutional anchor (CLAUDE.md, "two-file settings rule"): an agent never edits it, so its sentinel block is the
# one left as it was. It is excluded by name, and the census below asserts the name still exists.
ANCHOR = "settings-structural-validator.sh"
BLOCK = re.compile(r"^\{ _HF_DIR=.*$", re.M)
SENTINEL = re.compile(r'hook-fires/([^"/]+)"')
DIRECT_ERR = re.compile(r'2>>?\s*"?[^\s"]*hook-fires/[^\s"]*\.err')
ERR_VARS = {"PROJECT_ROOT", "_HOOK_DIR", "_ERR_DIR", "_HF_ERR", "PYTEST_CURRENT_TEST"}
OLD = 946684800  # 2000-01-01T00:00:00Z: a last fire no test run may move


def _env(pytest_on, **extra):
    env = {k: v for k, v in os.environ.items() if k != "PYTEST_CURRENT_TEST"}
    if pytest_on:
        env["PYTEST_CURRENT_TEST"] = "test_hook_telemetry_quiet_under_pytest.py::probe (call)"
    env.update(extra)
    return env


def _texts():
    return {sh.name: sh.read_text(encoding="utf-8", errors="replace") for sh in sorted(SCRIPTS.glob("*.sh"))}


TEXTS = _texts()
BLOCKS = {name: m.group(0) for name, text in TEXTS.items() for m in [BLOCK.search(text)] if m}
GUARDED = sorted(name for name in BLOCKS if name != ANCHOR)
ERR_HOSTS = sorted(name for name, text in TEXTS.items() if name != ANCHOR and "_HF_ERR" in text)


# ------------------------------------------------------------------------------------- the hook-fires sentinel blocks

def _run_block(tmp_path, host_name, block, pytest_on):
    host = tmp_path / "core" / "scripts" / host_name
    host.parent.mkdir(parents=True, exist_ok=True)
    host.write_text("#!/usr/bin/env bash\n" + block + "\n", encoding="utf-8")
    done = subprocess.run([BASH, host.as_posix()], capture_output=True, text=True, timeout=30, env=_env(pytest_on))
    assert done.returncode == 0 and done.stderr == "", done.stderr


def _quiet_then_fires(tmp_path, host_name, block):
    found = SENTINEL.search(block)
    assert found, "no sentinel path in the block: %s" % block
    sentinel = tmp_path / "core" / "logs" / "hook-fires" / found.group(1)
    _run_block(tmp_path, host_name, block, pytest_on=True)
    assert not (tmp_path / "core" / "logs").exists(), "a test run made the telemetry folder"
    sentinel.parent.mkdir(parents=True)
    sentinel.write_bytes(b"")
    os.utime(sentinel, (OLD, OLD))
    _run_block(tmp_path, host_name, block, pytest_on=True)
    assert sentinel.stat().st_mtime == OLD, "a test run moved the hook's last fire"
    _run_block(tmp_path, host_name, block, pytest_on=False)
    assert sentinel.stat().st_mtime > OLD, "positive control: the same bytes outside a test run must be a fire"


def test_the_census_sees_the_wrappers_and_the_excluded_anchor_exists():
    assert len(GUARDED) >= 40, "the sentinel census found %d wrappers: the glob or the block pattern broke" % len(GUARDED)
    assert ANCHOR in BLOCKS, "the excluded anchor is gone or renamed: the exclusion no longer names a real file"


@pytest.mark.parametrize("name", GUARDED)
def test_a_test_run_neither_makes_nor_moves_the_sentinel_and_a_real_fire_still_does(tmp_path, name):
    _quiet_then_fires(tmp_path, name, BLOCKS[name])


def test_the_forged_wrapper_template_carries_the_same_guard(tmp_path):
    text = forge._gate_sh("probe", "Bash", "a probe purpose", "probe-rule", "g-378-19265")
    found = BLOCK.search(text)
    assert found, "the forged wrapper lost its sentinel block"
    _quiet_then_fires(tmp_path, "probe-gate.sh", found.group(0))


# ------------------------------------------------------------------------------------------------ the .err breakage logs

def test_every_breakage_log_redirect_goes_through_the_guarded_variable():
    direct = ["%s:%d" % (name, n) for name, text in TEXTS.items() if name != ANCHOR
              for n, line in enumerate(text.splitlines(), 1) if DIRECT_ERR.search(line)]
    assert direct == [], "a redirect into a .err log that a test run would grow: %s" % direct
    assert len(ERR_HOSTS) >= 10, "the .err census found %d wrappers: the pattern broke" % len(ERR_HOSTS)


@pytest.mark.parametrize("name", ERR_HOSTS)
def test_a_test_run_points_the_breakage_log_at_dev_null_and_a_real_fire_at_its_err_file(tmp_path, name):
    lines = [line for line in TEXTS[name].splitlines() if ("_HF_ERR" in line or "_ERR_DIR" in line) and "2>>" not in line]
    used = set(re.findall(r"\$\{?([A-Za-z_][A-Za-z0-9_]*)", "\n".join(lines)))
    assert used <= ERR_VARS, "the .err lines read %s, which this probe does not point at its tmp tree" % sorted(used - ERR_VARS)
    script = "\n".join(lines) + '\nprintf "%s" "$_HF_ERR"\n'
    project = tmp_path / "proj"
    hook_dir = project / "core" / "scripts"
    hook_dir.mkdir(parents=True)
    paths = {"PROJECT_ROOT": project.as_posix(), "_HOOK_DIR": hook_dir.as_posix()}
    quiet = subprocess.run([BASH, "-c", script], capture_output=True, text=True, timeout=30, env=_env(True, **paths))
    assert quiet.returncode == 0 and quiet.stdout == "/dev/null", (quiet.stdout, quiet.stderr)
    assert not (project / "core" / "logs").exists(), "a test run made the breakage log's folder"
    fire = subprocess.run([BASH, "-c", script], capture_output=True, text=True, timeout=30, env=_env(False, **paths))
    assert fire.returncode == 0 and fire.stdout.endswith(".err") and "/hook-fires/" in fire.stdout, (fire.stdout, fire.stderr)
    assert os.path.realpath(fire.stdout).startswith(os.path.realpath(project) + os.sep), fire.stdout


# ------------------------------------------------------------------------------------------------ the hook-eval counters

@pytest.mark.parametrize("pytest_on,named,expect", [
    (True, {}, False),
    (True, {"RT_DIR": "rt"}, True),
    (True, {"RT_PORT_FILE": "rt/daemon.port"}, True),
    (False, {}, True),
])
def test_hook_eval_counts_nothing_under_pytest_unless_the_test_named_its_runtime(tmp_path, pytest_on, named, expect):
    env = _env(pytest_on, **{k: (tmp_path / v).as_posix() for k, v in named.items()})
    for key in ("RT_DIR", "RT_PORT_FILE"):
        if key not in named:
            env.pop(key, None)
    done = subprocess.run([BASH, "-c", 'source "$1" && _hook_eval_count "$2" probe-hook served', "probe",
                           (SCRIPTS / "_hook_eval.sh").as_posix(), tmp_path.as_posix()],
                          capture_output=True, text=True, timeout=30, env=env)
    assert done.returncode == 0 and done.stderr == "", done.stderr
    assert (tmp_path / "hook-eval-count.probe-hook.served").exists() is expect


# --------------------------------------------------------------------------- the in-process context-reads answerer

PAYLOAD = (b'{"session_id":"0f0e0d0c-1111-4222-8333-444455556666","transcript_path":"/t/x.jsonl","cwd":"/repo",'
           b'"hook_event_name":"PreToolUse","tool_name":"Read","tool_input":{"file_path":"/repo/notes/a.txt"}}')


def test_the_in_process_answerer_leaves_the_sentinel_alone_under_pytest_as_its_launcher_does(tmp_path):
    quiet = crf.gate(PAYLOAD, str(tmp_path), {"PYTEST_CURRENT_TEST": "probe (call)"})
    assert quiet is not None, "the probe payload must be one the answerer serves"
    quiet[1]()
    assert not (tmp_path / "core").exists(), "a test run's commit made the telemetry folder"
    sentinel = tmp_path / "core" / "logs" / "hook-fires" / "context-reads-gate"
    sentinel.parent.mkdir(parents=True)
    sentinel.write_bytes(b"")
    os.utime(sentinel, (OLD, OLD))
    quiet[1]()
    assert sentinel.stat().st_mtime == OLD, "a test run's commit moved the hook's last fire"
    fire = crf.gate(PAYLOAD, str(tmp_path), {})
    fire[1]()
    assert sentinel.stat().st_mtime > OLD, "positive control: a real call's commit must be a fire"


# ------------------------------------------------------------------------------------- the store-write guard's event log

def _guard():
    spec = importlib.util.spec_from_file_location("bash_store_write_guard_quiet_probe", SCRIPTS / "bash-store-write-guard.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_store_write_guard_logs_no_event_into_a_tree_outside_the_temp_root_under_pytest(tmp_path, monkeypatch):
    guard = _guard()
    kind = "probe-not-a-gate-row"  # no _GATE_ROWS entry, so no gate-firings row reaches the real store
    assert kind not in guard._GATE_ROWS
    project = tmp_path / "proj"
    log = project / "core" / "logs" / "hook-fires" / "store-write-guard.jsonl"
    env = {"PROJECT_ROOT": str(project)}
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    guard._log(kind, "probe", [], env)
    assert log.exists(), "under pytest a tree below the temp root is the test's own and is written"
    log.unlink()
    elsewhere = tmp_path / "another-temp-root"
    elsewhere.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(elsewhere))
    guard._log(kind, "probe", [], env)
    assert not log.exists(), "under pytest a tree outside the temp root stands for a real checkout: no event"
    monkeypatch.delenv("PYTEST_CURRENT_TEST")
    guard._log(kind, "probe", [], env)
    assert log.exists(), "positive control: outside a test run the same call is an event"
