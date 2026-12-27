"""run-invisible-suites.sh pins a per-run meta dir for the suites it dispatches ().

_paths.sh exports the LIVE meta as MIND_META / META_PATH / META_DIR when the runner sources it, and nothing
in the invisible half is a pytest run, so the writer-side fence in _fileops (PYTEST_CURRENT_TEST) never
reaches it: one full run appended 58 history-save-telemetry rows, 88 changelog rows and 88 gate-firings rows
to the live meta (measured 2026-11-24, audit-reports/g-115-11649). The runner now exports a per-run meta
seeded with COPIES of the live yaml config and removes it on exit, signal or not.

Hermetic: the "live" meta is a tmp dir handed to the runner as MIND_META, the one suite dispatched is a tiny
probe handed over with --files, and TMPDIR is a tmp dir so the pinned dir's whole lifecycle is observable.
"""

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from _bash_helpers import BASH  # noqa: E402

RUNNER = Path(__file__).resolve().parent / "run-invisible-suites.sh"

# What the dispatched suite sees, then one row leaked the way a real suite leaks it.
PROBE = r'''#!/usr/bin/env bash
{
  echo "MIND_META=$MIND_META"
  echo "META_PATH=$META_PATH"
  echo "META_DIR=$META_DIR"
  echo "listing=$(ls "$MIND_META" | tr '\n' ' ')"
  echo "yaml=$(cat "$MIND_META/goal-selection-strategy.yaml" 2>/dev/null)"
  if [ -L "$MIND_META/goal-selection-strategy.yaml" ]; then echo "yaml_is_link=1"; else echo "yaml_is_link=0"; fi
} > "$PROBE_OUT"
sleep "${PROBE_SLEEP:-0}"
echo '{"probe":"leak"}' >> "$MIND_META/history-save-telemetry.jsonl"
echo "mutated-by-probe" >> "$MIND_META/goal-selection-strategy.yaml"
echo "rows_in_pin=$(wc -l < "$MIND_META/history-save-telemetry.jsonl")" >> "$PROBE_OUT"
exit "${PROBE_RC:-0}"
'''

LIVE_ROW = '{"live":1}\n'
LIVE_YAML = "weights: {a: 1}\n"


def _setup(tmp_path):
    live = tmp_path / "live-meta"
    live.mkdir()
    (live / "goal-selection-strategy.yaml").write_text(LIVE_YAML)
    (live / "evolution-strategy.yaml").write_text("stage: 1\n")
    (live / "history-save-telemetry.jsonl").write_text(LIVE_ROW)
    (live / "notes.md").write_text("not config\n")
    probe = tmp_path / "test_meta_probe.sh"
    probe.write_text(PROBE)
    runner_tmp = tmp_path / "runner-tmp"
    runner_tmp.mkdir()
    return live, probe, runner_tmp, tmp_path / "probe.out"


def _env(live, runner_tmp, out, **extra):
    env = {k: v for k, v in os.environ.items()
           if k not in ("MIND_META", "META_PATH", "META_DIR", "MIND_SID", "PROBE_RC", "PROBE_SLEEP")}
    env.update(MIND_AGENT="metapin", MIND_META=live.as_posix(), TMPDIR=runner_tmp.as_posix(),
               PROBE_OUT=out.as_posix(), STORAGE_BACKEND="local", **extra)
    return env


def _run(args, live, runner_tmp, out, **extra):
    return subprocess.run([BASH, RUNNER.as_posix(), *args], capture_output=True, text=True,
                          stdin=subprocess.DEVNULL, timeout=180, env=_env(live, runner_tmp, out, **extra))


def _seen(out):
    return dict(line.split("=", 1) for line in out.read_text().splitlines() if "=" in line)


def test_the_dispatched_suite_sees_a_pinned_seeded_meta_and_the_live_meta_is_untouched(tmp_path):
    live, probe, runner_tmp, out = _setup(tmp_path)
    proc = _run(["--files", probe.as_posix()], live, runner_tmp, out)
    assert proc.returncode == 0, (proc.returncode, proc.stdout[-600:], proc.stderr[-400:])
    assert "1/1 files passed" in proc.stdout, proc.stdout[-400:]
    seen = _seen(out)
    pinned = seen["MIND_META"]
    assert pinned and Path(pinned).name.startswith("invisible-meta-"), pinned
    assert Path(pinned) != live
    # the three names _paths.sh exports move together, or a suite reading META_PATH still hits the live dir
    assert seen["META_PATH"] == pinned and seen["META_DIR"] == pinned, seen
    # seeded with the yaml config only: no store, no other file kind
    assert seen["listing"].split() == ["evolution-strategy.yaml", "goal-selection-strategy.yaml"], seen
    assert seen["yaml"] == LIVE_YAML.strip()
    assert seen["yaml_is_link"] == "0"
    # POSITIVE CONTROL: the pinned dir is where the leaked row landed (one row, not the live row plus one)
    assert seen["rows_in_pin"] == "1", seen
    # the live meta: store byte-identical, config byte-identical although the probe wrote to its copy
    assert (live / "history-save-telemetry.jsonl").read_text() == LIVE_ROW
    assert (live / "goal-selection-strategy.yaml").read_text() == LIVE_YAML
    # and the pinned dir is gone once the run ends
    assert not Path(pinned).exists()
    assert list(runner_tmp.iterdir()) == []


def test_the_banner_counts_the_config_files_it_copied(tmp_path):
    live, probe, runner_tmp, out = _setup(tmp_path)
    proc = _run(["--files", probe.as_posix()], live, runner_tmp, out)
    assert "meta pinned to a per-run dir, 2 yaml config file(s) copied in" in proc.stdout, proc.stdout[-600:]


def test_a_failing_suite_run_still_removes_the_pinned_dir(tmp_path):
    live, probe, runner_tmp, out = _setup(tmp_path)
    proc = _run(["--files", probe.as_posix()], live, runner_tmp, out, PROBE_RC="1")
    assert proc.returncode == 1, (proc.returncode, proc.stdout[-600:])
    assert "FAIL(rc=1) test_meta_probe.sh (shell)" in proc.stdout
    assert out.exists(), "POSITIVE CONTROL: the probe ran"
    assert list(runner_tmp.iterdir()) == []
    assert (live / "history-save-telemetry.jsonl").read_text() == LIVE_ROW


@pytest.mark.parametrize("mode", ["--list", "--resolve-only"])
def test_a_mode_that_dispatches_nothing_creates_no_pinned_dir(mode, tmp_path):
    live, probe, runner_tmp, out = _setup(tmp_path)
    proc = _run([mode], live, runner_tmp, out)
    assert proc.returncode == 0, (proc.stdout[-400:], proc.stderr[-400:])
    assert proc.stdout.strip(), "POSITIVE CONTROL: the mode answered"
    assert list(runner_tmp.iterdir()) == [], mode


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals")
# Windows has no SIGHUP, and decorator arguments run at import: a bare signal.SIGHUP here
# aborts collection of this file and of the whole chunk it runs in (guard-7328).
@pytest.mark.parametrize("sig,rc", [(signal.SIGTERM, 143), (getattr(signal, "SIGHUP", None), 143),
                                    (signal.SIGINT, 130)])
def test_a_signalled_run_still_removes_the_pinned_dir(sig, rc, tmp_path):
    live, probe, runner_tmp, out = _setup(tmp_path)

    def signals_at_default():
        # This test's own precondition. A suite launched through nohup, or as a background job of a
        # non-interactive shell, hands its children SIGHUP (and SIGINT) already ignored, and bash cannot
        # trap a signal ignored at entry: the runner then ignores the signal sent below and exits 0.
        # The 2026-12-16 full-suite run read returncode 0 for SIGHUP that way (rb-102077).
        for s in (signal.SIGHUP, signal.SIGINT, signal.SIGQUIT):
            signal.signal(s, signal.SIG_DFL)

    proc = subprocess.Popen([BASH, RUNNER.as_posix(), "--files", probe.as_posix()], text=True,
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            env=_env(live, runner_tmp, out, PROBE_SLEEP="2"),
                            preexec_fn=signals_at_default)
    try:
        deadline = time.time() + 120
        while not out.exists() and proc.poll() is None and time.time() < deadline:
            time.sleep(0.05)   # the probe has started: the pin and its traps are in place
        assert out.exists(), "the probe never started"
        assert any(runner_tmp.iterdir()), "POSITIVE CONTROL: the pinned dir exists while the suite runs"
        proc.send_signal(sig)
        proc.communicate(timeout=120)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.communicate()
    # bash holds a trapped signal until the foreground suite ends, then exits with the trap's status
    assert proc.returncode == rc, proc.returncode
    assert list(runner_tmp.iterdir()) == []
    assert (live / "history-save-telemetry.jsonl").read_text() == LIVE_ROW


# Stands in for MSYS cygpath: -m answers the same directory through an alias only this stub produces.
CYGPATH_STUB = r'''#!/usr/bin/env bash
[ "${STUB_CYGPATH:-}" = "empty" ] && exit 0
printf '%s/./%s\n' "$(dirname "$2")" "$(basename "$2")"
'''


def _with_cygpath(tmp_path, mode):
    bindir = tmp_path / "stub-bin"
    bindir.mkdir()
    stub = bindir / "cygpath"
    stub.write_text(CYGPATH_STUB)
    stub.chmod(0o755)
    return {"PATH": bindir.as_posix() + os.pathsep + os.environ["PATH"], "STUB_CYGPATH": mode}


@pytest.mark.skipif(sys.platform == "win32", reason="the stub stands in for the Windows-only cygpath")
def test_the_exported_meta_is_the_cygpath_m_form_when_cygpath_exists(tmp_path):
    # _platform.sh sets MSYS_NO_PATHCONV=1 on a Windows box, where a native python reads a bare /tmp/x as C:/tmp/x
    live, probe, runner_tmp, out = _setup(tmp_path)
    proc = _run(["--files", probe.as_posix()], live, runner_tmp, out, **_with_cygpath(tmp_path, "alias"))
    assert proc.returncode == 0, (proc.returncode, proc.stdout[-600:], proc.stderr[-400:])
    seen = _seen(out)
    assert "/./invisible-meta-" in seen["MIND_META"], seen      # the stub's answer, not the mktemp path
    assert seen["META_PATH"] == seen["META_DIR"] == seen["MIND_META"], seen
    assert list(runner_tmp.iterdir()) == []                        # cleanup still removes the real dir


@pytest.mark.skipif(sys.platform == "win32", reason="the stub stands in for the Windows-only cygpath")
def test_an_empty_cygpath_answer_refuses_to_run_unpinned(tmp_path):
    # an empty MIND_META reads as unset to _paths.sh, which would resolve the live meta: refuse instead
    live, probe, runner_tmp, out = _setup(tmp_path)
    proc = _run(["--files", probe.as_posix()], live, runner_tmp, out, **_with_cygpath(tmp_path, "empty"))
    assert proc.returncode == 2, (proc.returncode, proc.stdout[-400:], proc.stderr[-400:])
    assert "no native path for the per-run meta dir" in proc.stderr
    assert not out.exists(), "the probe must not have run"
    assert list(runner_tmp.iterdir()) == []
    assert (live / "history-save-telemetry.jsonl").read_text() == LIVE_ROW


@pytest.mark.parametrize("probe_rc,rc,line", [
    (77, 0, "SKIP test_skip_probe.py — SKIP: needs a record this checkout lacks"),
    (1, 1, "FAIL(rc=1) test_skip_probe.py"),
])
def test_a_python_file_states_its_own_skip_with_exit_77(probe_rc, rc, line, tmp_path):
    # The python half reads exit 77 as the file's own skip, as the shell half does ().
    live, _, runner_tmp, out = _setup(tmp_path)
    probe = tmp_path / "test_skip_probe.py"
    probe.write_text("import sys\nprint('SKIP: needs a record this checkout lacks')\nsys.exit(%d)\n" % probe_rc,
                     encoding="utf-8")
    proc = _run(["--files", probe.as_posix()], live, runner_tmp, out)
    assert proc.returncode == rc, (proc.returncode, proc.stdout[-600:], proc.stderr[-400:])
    assert line in proc.stdout, proc.stdout[-600:]
    assert ("1 file(s) SKIPPED" in proc.stdout) == (probe_rc == 77), proc.stdout[-600:]
