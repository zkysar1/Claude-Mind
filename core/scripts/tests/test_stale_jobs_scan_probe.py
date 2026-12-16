"""The stale-process scanner's engine: Tier B classification and its gates, the overlay, the kill path.

A deployment's own half (its signatures and its do-not-kill hook) is tested in the
world, beside that code.
"""

import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2].parent

sys.path.insert(0, str(REPO_ROOT / "core" / "scripts"))

spec = importlib.util.spec_from_file_location(
    "stale_jobs_scan", REPO_ROOT / "core" / "scripts" / "stale-jobs-scan.py")
sjs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sjs)


@pytest.fixture(autouse=True)
def _no_overlay(monkeypatch):
    """These tests pin the framework, so this box's overlay must not decide them."""
    monkeypatch.setattr(sjs, "_overlay", dict)
    monkeypatch.setattr(sjs, "_SIGNATURES", None)


def _make_hook_python_proc(pid, ppid, age_hours, cmdline=None, name="python.exe"):
    """A python.exe whose cmdline references core/scripts (inline `py -c`,
    PreToolUse hook, or .python-shim). Default cmdline is a forward-slash
    inline-py-c; pass cmdline to exercise the backslash / shim shapes."""
    return {
        "ProcessId": pid,
        "ParentProcessId": ppid,
        "Name": name,
        "CommandLine": cmdline or (
            "C:\\Python312\\python.exe -c \"import sys; "
            "sys.path.insert(0, 'core/scripts'); from _paths import PROJECT_ROOT\""
        ),
        "CreationDate": datetime.now() - timedelta(hours=age_hours),
    }


class HookPythonOrphanTest(unittest.TestCase):
    """g-?? (2026-05-28 chat-mode): hook-python Tier-B signature closes the
    windows-process-orphan-blind-spot. A python.exe referencing core/scripts
    whose parent (claude/bash) is dead is a stuck orphan; one with a live
    parent is an active hook (protected). Threshold 0.5h. The parent-liveness
    check reads the process-table snapshot (console-independent), NOT
    os.kill(pid,0) — see _parent_is_live and the lifecycle.is_pid_alive fix."""

    def test_classify_hook_python_forward_slash(self):
        proc = _make_hook_python_proc(7001, 6001, 1.0)
        self.assertEqual(sjs.classify_orphan(proc["CommandLine"], proc["Name"]),
                         "hook-python")

    def test_classify_hook_python_backslash_and_shim(self):
        shim = ("C:\\Python312\\python.exe "
                "C:\\repo\\core\\scripts\\.python-shim\\python3 retrieve.sh")
        self.assertEqual(sjs.classify_orphan(shim, "python.exe"), "hook-python")

    def test_bash_wrapper_mentioning_core_scripts_not_classified(self):
        """`bash core/scripts/foo.sh` has Name=bash.exe — the name filter must
        exclude it so we only ever reap true python.exe processes."""
        cmd = "C:\\Program Files\\Git\\bin\\bash.exe core/scripts/retrieve.sh --category x"
        self.assertIsNone(sjs.classify_orphan(cmd, "bash.exe"))

    def test_daemon_not_classified_as_hook_python(self):
        """The daemon is `python -m mind_api.src` — no core/scripts in cmdline,
        so it must NOT match (would be catastrophic to reap)."""
        cmd = "C:\\Python312\\python.exe -m mind_api.src --port 51763"
        self.assertIsNone(sjs.classify_orphan(cmd, "python.exe"))

    def test_parent_is_live_dead_recycled_alive(self):
        child = _make_hook_python_proc(7001, 6001, 1.0)
        # (a) parent absent from table -> dead
        self.assertFalse(sjs._parent_is_live(child, {7001: child}))
        # (b) parent present, born BEFORE child -> live
        live_parent = {"ProcessId": 6001, "ParentProcessId": 1, "Name": "bash.exe",
                       "CommandLine": "bash.exe",
                       "CreationDate": datetime.now() - timedelta(hours=2.0)}
        self.assertTrue(sjs._parent_is_live(child, {7001: child, 6001: live_parent}))
        # (c) parent present but born AFTER child -> recycled PID -> dead
        recycled = {"ProcessId": 6001, "ParentProcessId": 1, "Name": "notepad.exe",
                    "CommandLine": "notepad.exe",
                    "CreationDate": datetime.now() - timedelta(hours=0.25)}
        self.assertFalse(sjs._parent_is_live(child, {7001: child, 6001: recycled}))

    def test_dead_parent_aged_orphan_is_candidate(self):
        """Aged hook-python whose parent is gone -> reap candidate."""
        child = _make_hook_python_proc(7001, 6001, 1.0)  # parent 6001 absent
        cands = sjs.identify_candidates([child], None, [], set(), sjs.DEFAULT_THRESHOLDS)
        pids = {c["pid"] for c in cands}
        self.assertIn(7001, pids)
        self.assertEqual(next(c for c in cands if c["pid"] == 7001)["type"], "hook-python")

    def test_live_parent_protected(self):
        """Aged hook-python with a LIVE parent must NOT be a candidate. This is
        the regression-catch: deleting the parent-gate makes 7001 a candidate."""
        child = _make_hook_python_proc(7001, 6001, 1.0)
        parent = {"ProcessId": 6001, "ParentProcessId": 1, "Name": "bash.exe",
                  "CommandLine": "C:\\Program Files\\Git\\bin\\bash.exe",
                  "CreationDate": datetime.now() - timedelta(hours=2.0)}
        cands = sjs.identify_candidates([child, parent], None, [], set(),
                                        sjs.DEFAULT_THRESHOLDS)
        self.assertNotIn(7001, {c["pid"] for c in cands})

    def test_recycled_parent_aged_orphan_is_candidate(self):
        """Parent PID present but born after child (recycled) -> true parent
        dead -> candidate."""
        child = _make_hook_python_proc(7001, 6001, 1.0)
        recycled = {"ProcessId": 6001, "ParentProcessId": 1, "Name": "notepad.exe",
                    "CommandLine": "notepad.exe",
                    "CreationDate": datetime.now() - timedelta(hours=0.25)}
        cands = sjs.identify_candidates([child, recycled], None, [], set(),
                                        sjs.DEFAULT_THRESHOLDS)
        self.assertIn(7001, {c["pid"] for c in cands})

    def test_young_hook_python_below_threshold_not_candidate(self):
        """Dead parent but only 12 min old (< 0.5h threshold) -> not yet a
        candidate. Isolates the threshold from the parent gate and cooldown."""
        child = _make_hook_python_proc(7001, 6001, 0.2)  # 12 min, parent absent
        cands = sjs.identify_candidates([child], None, [], set(), sjs.DEFAULT_THRESHOLDS)
        self.assertNotIn(7001, {c["pid"] for c in cands})


class ForeignRootOrphanScopingTest(unittest.TestCase):
    """: a hook-python orphan rooted in a SIBLING Mind install
    (.../Zak-Data-Solutions-Mind/core/scripts/...) belongs to that install's
    scanner, not ours. It must be EXCLUDED from our candidate set so it cannot
    form a permanent floor that pins MAX_KILLS_PER_RUN and blocks auto-reap of
    OUR own orphans (canonical g-115-106: 8 Tier-B orphans, 4 rooted in the
    sibling install permanently held the count >3). Our own absolute-rooted
    orphans, and relative/ambiguous ones, stay candidates."""

    def _our_root(self):
        from _paths import PROJECT_ROOT
        return str(PROJECT_ROOT).replace("\\", "/")

    def _abs_orphan(self, pid, root, script="presence-tick.py", age=40.0):
        # ppid 999999 is absent from the procs list -> dead parent -> reap-eligible.
        return _make_hook_python_proc(
            pid, 999999, age,
            cmdline=f"C:\\Windows\\py.exe {root}/core/scripts/{script}",
        )

    def test_orphan_is_foreign_helper(self):
        ours = f"C:\\Windows\\py.exe {self._our_root()}/core/scripts/presence-tick.py"
        foreign = ("C:\\Windows\\py.exe "
                   "<REPO_ROOT>/"
                   "Zak-Data-Solutions-Mind/core/scripts/presence-tick.py")
        relative = ("C:\\Python312\\python.exe -c "
                    "\"import sys; sys.path.insert(0, 'core/scripts')\"")
        self.assertFalse(sjs.orphan_is_foreign(ours), "our own absolute root is not foreign")
        self.assertTrue(sjs.orphan_is_foreign(foreign), "sibling-Mind absolute root is foreign")
        self.assertFalse(sjs.orphan_is_foreign(relative),
                         "relative core/scripts (no absolute root) is not foreign")
        self.assertFalse(sjs.orphan_is_foreign(""), "empty cmdline is not foreign")

    def test_foreign_orphan_excluded_own_kept(self):
        """Canonical  shape: our orphan + a sibling-Mind orphan, both
        aged + dead-parent. Only ours is a candidate; the sibling is scoped out."""
        ours = self._abs_orphan(18456, self._our_root(), "presence-tick.py")
        foreign = self._abs_orphan(
            4428,
            "<REPO_ROOT>/Zak-Data-Solutions-Mind",
            "context-reads.py",
        )
        cands = sjs.identify_candidates([ours, foreign], None, [], set(),
                                        sjs.DEFAULT_THRESHOLDS)
        pids = {c["pid"] for c in cands}
        self.assertIn(18456, pids, "our own absolute-rooted orphan stays a candidate")
        self.assertNotIn(4428, pids,
                         "sibling-Mind orphan must be scoped out (g-115-1518)")

    def test_relative_core_scripts_still_candidate(self):
        """Regression-catch: the inline `py -c` relative-core/scripts shape (no
        absolute root) must remain a candidate -- the fix excludes only
        POSITIVELY-foreign absolute roots, never relative/ambiguous ones."""
        child = _make_hook_python_proc(7001, 6001, 1.0)  # default relative cmdline; parent absent
        cands = sjs.identify_candidates([child], None, [], set(), sjs.DEFAULT_THRESHOLDS)
        self.assertIn(7001, {c["pid"] for c in cands})

    def test_foreign_floor_does_not_pin_gate(self):
        """The whole point: N sibling orphans must NOT count toward the candidate
        total. With 4 foreign + 2 ours, the candidate set is {ours} (size 2),
        NOT 6 -- so a count-gated reaper sees only what it owns."""
        ours = [self._abs_orphan(100 + i, self._our_root(), f"s{i}.py") for i in range(2)]
        foreign = [self._abs_orphan(
            200 + i,
            "<REPO_ROOT>/Zak-Data-Solutions-Mind",
            f"f{i}.py") for i in range(4)]
        cands = sjs.identify_candidates(ours + foreign, None, [], set(),
                                        sjs.DEFAULT_THRESHOLDS)
        pids = {c["pid"] for c in cands}
        self.assertEqual(pids, {100, 101},
                         "only our 2 orphans count; the 4 sibling orphans are scoped out")


def _unallocatable_pid():
    """A PID the kernel can never assign, so /proc/<pid> is guaranteed absent.

    guard-1699: do NOT hardcode a plausible PID as a stand-in for the category
    "a process that does not exist". Measured on a fleet box: pid_max is 4194304 and
    live PIDs already exceed 3.1M, so a hardcoded 999999 sits squarely inside
    the allocatable range -- absent by luck, not by construction. The day the
    counter wraps onto it, CreationDate stops being None and the test below
    inverts, reading as a regression in the scanner rather than as fixture rot.
    """
    try:
        with open("/proc/sys/kernel/pid_max") as fh:
            return int(fh.read().strip()) + 1
    except Exception:
        # No /proc at all (non-Linux): every /proc read the scanner attempts
        # fails anyway, which is exactly the state these cases are pinning.
        return 2 ** 31 - 1


@unittest.skipIf(sys.platform == "win32", "/proc unavailable on Windows")


class UnixProcessAgeCorruptionTest(unittest.TestCase):
    """. `ps -o etimes` is not trustworthy for young processes.

    Measured 2026-08-06 on a Linux box: for a process
    younger than the box's btime/uptime skew (~16s there) etimes returns
    4123168576 -- an exact 32-bit unsigned wrap of a negative elapsed
    (4294967296 - 4123168576 = 171798720). `ps -o lstart` and /proc were both
    correct for the same PID at the same instant.

    The consequence INVERTS this scanner: the YOUNGEST processes report as the
    OLDEST (~130 years => 1145324h), past every threshold at once. The
    MIN_PROCESS_AGE_SECONDS newborn cooldown cannot catch it, because that guard
    is computed FROM the corrupted age -- the one check written to protect young
    processes is the one the defect disables. Demonstrated live before the fix: a
    1-SECOND-old healthy `python3 ... core/scripts ...` was reported as a
    hook-python B-orphan at elapsed=1145324.6h against a 0.5h threshold, i.e. a
    SIGTERM/SIGKILL candidate under `scan --auto-kill`, in its first second.

    These tests drive a SYNTHETIC ps table so they pin the defect on every box,
    including ones whose clocks show no skew and where the bug cannot reproduce.
    """

    _PS_HEADER = "    PID    PPID  ELAPSED COMMAND COMMAND"
    _WRAPPED = 4123168576
    _NO_SUCH_PID = _unallocatable_pid()

    def _run_with_ps(self, ps_stdout):
        fake = mock.MagicMock(returncode=0, stdout=ps_stdout, stderr="")
        with mock.patch.object(sjs, "IS_WINDOWS", False), \
                mock.patch.object(sjs.subprocess, "run", return_value=fake):
            return sjs.get_all_processes()

    def test_wrapped_etimes_never_yields_a_geologic_age(self):
        """The core regression. A live PID (this test process) carrying a wrapped
        etimes must not come back ~130 years old -- /proc is authoritative and is
        consulted first, so the wrapped value never reaches CreationDate."""
        pid = os.getpid()
        procs = self._run_with_ps(
            f"{self._PS_HEADER}\n{pid} 1 {self._WRAPPED} python3 python3 -c pass\n"
        )
        self.assertEqual(len(procs), 1)
        age_h = sjs.process_age_hours(procs[0])
        self.assertIsNotNone(age_h, "a live PID must remain ageable via /proc")
        self.assertLess(
            age_h, 24,
            f"wrapped etimes leaked into CreationDate: age={age_h}h. This is the "
            "defect that made a 1s-old process a SIGKILL candidate.",
        )

    def test_unageable_process_is_never_a_candidate(self):
        """Fail-safe half. A PID with no /proc entry AND a corrupt etimes must
        yield CreationDate=None, and None must keep it OUT of the candidate set
        rather than defaulting it to something reapable."""
        pid = self._NO_SUCH_PID
        self.assertFalse(
            os.path.exists(f"/proc/{pid}"),
            f"precondition: /proc/{pid} must not exist, else this case silently "
            "stops testing the un-ageable path (guard-1699)",
        )
        procs = self._run_with_ps(
            f"{self._PS_HEADER}\n"
            f"{pid} 1 {self._WRAPPED} python3 python3 /x/core/scripts/hook.py\n"
        )
        self.assertEqual(len(procs), 1)
        self.assertIsNone(procs[0]["CreationDate"])
        self.assertIsNone(sjs.process_age_hours(procs[0]))
        cands = sjs.identify_candidates(procs, None, [], set(),
                                        sjs.DEFAULT_THRESHOLDS)
        self.assertEqual(
            [c for c in cands if c["pid"] == pid], [],
            "an un-ageable process must never be reaped -- unknown age is not old age",
        )

    def test_unageable_process_still_enumerated_for_ancestry(self):
        """None must mean 'age unknown', NOT 'drop the row'. Dropping it would
        punch a hole in by_pid, making a live parent look dead and turning its
        children reapable -- a fix that creates the failure it prevents."""
        pid = self._NO_SUCH_PID
        procs = self._run_with_ps(
            f"{self._PS_HEADER}\n"
            f"{pid} 1 {self._WRAPPED} bash bash /x/wrapper.sh\n"
        )
        self.assertEqual([p["ProcessId"] for p in procs], [pid])


@unittest.skipUnless(sys.platform.startswith("linux"), "the Unix branch reads procps ps")
class PsWidthTest(unittest.TestCase):
    """. ps cuts each line at $COLUMNS unless it is passed -ww, and a Python
    parent that imported readline (pytest 9 does at startup) hands every child
    COLUMNS=80, so a process whose signature sits past column 80 matched nothing."""

    _MARKER = "ps-width-marker-g-115-16124"

    def test_a_signature_past_column_80_is_read_under_columns_80(self):
        child = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(60)", "x" * 100, self._MARKER])
        real_run = subprocess.run

        def run_with_columns_80(*args, **kwargs):
            kwargs["env"] = dict(os.environ, COLUMNS="80")
            return real_run(*args, **kwargs)

        try:
            with mock.patch.object(sjs.subprocess, "run", side_effect=run_with_columns_80):
                procs = sjs.get_all_processes()
            mine = [p for p in procs if p["ProcessId"] == child.pid]
            self.assertEqual(len(mine), 1, "the live child must be in the census")
            self.assertIn(self._MARKER, mine[0]["CommandLine"])
        finally:
            child.kill()
            child.wait(timeout=10)


class KillOutcomeOnlyForASeenDeathTest(unittest.TestCase):
    """. is_alive returned `"Y" in out` on Windows, so a PowerShell
    probe that failed or timed out on a busy box read as dead, and kill_candidate
    logged 'graceful' for a process that was still running (measured 2026-11-05 on
    a Windows box). is_alive now answers True / False / None, and kill_candidate
    records a kill only for a death it saw. Every case mocks taskkill/os.kill, so
    nothing is signalled."""

    def _kill(self, answers):
        """kill_candidate on the Windows path with is_alive scripted; the last
        answer repeats once the script runs out."""
        seq = list(answers)

        def fake_alive(_pid):
            return seq.pop(0) if len(seq) > 1 else seq[0]

        with mock.patch.object(sjs, "IS_WINDOWS", True), \
                mock.patch.object(sjs, "is_alive", side_effect=fake_alive), \
                mock.patch.object(sjs, "GRACEFUL_KILL_WAIT_SECONDS", 2), \
                mock.patch.object(sjs, "FORCEFUL_KILL_WAIT_SECONDS", 2), \
                mock.patch.object(sjs.subprocess, "run",
                                  return_value=mock.MagicMock(returncode=0)), \
                mock.patch.object(sjs.time, "sleep"):
            return sjs.kill_candidate({"pid": 4242, "type": "hook-python", "tier": "B"})

    def test_a_liveness_probe_that_cannot_tell_is_never_logged_as_a_kill(self):
        self.assertEqual(self._kill([None])["outcome"], "unverified")

    def test_a_death_seen_in_the_grace_window_is_graceful(self):
        self.assertEqual(self._kill([True, False])["outcome"], "graceful")

    def test_a_death_seen_after_the_force_kill_is_forceful(self):
        self.assertEqual(self._kill([True, True, False])["outcome"], "forceful")

    def test_a_process_seen_alive_to_the_end_is_failed(self):
        self.assertEqual(self._kill([True])["outcome"], "failed")

    def test_windows_fallback_probe_counts_only_an_exact_answer(self):
        cases = (("Y", True), ("N", False), ("", None), ("Y?N", None))
        for out, want in cases:
            with self.subTest(out=out), \
                    mock.patch.object(sjs, "IS_WINDOWS", True), \
                    mock.patch.object(sjs, "_win_pid_alive", return_value=None), \
                    mock.patch.object(sjs, "_ps_run", return_value=out):
                self.assertIs(sjs.is_alive(4242), want)

    def test_windows_native_answer_skips_the_fallback(self):
        for native in (True, False):
            with self.subTest(native=native), \
                    mock.patch.object(sjs, "IS_WINDOWS", True), \
                    mock.patch.object(sjs, "_win_pid_alive", return_value=native), \
                    mock.patch.object(sjs, "_ps_run") as ps:
                self.assertIs(sjs.is_alive(4242), native)
                ps.assert_not_called()

    @unittest.skipUnless(sys.platform == "win32", "native probe is Windows-only")
    def test_windows_native_probe_sees_this_process(self):
        """Positive control on the real API: a probe that always said None
        would pass every mocked case above."""
        self.assertIs(sjs._win_pid_alive(os.getpid()), True)

    def test_unix_probe_reads_permission_as_alive_and_other_errors_as_unknown(self):
        cases = ((None, True), (ProcessLookupError(), False),
                 (PermissionError(), True), (OSError(), None))
        for effect, want in cases:
            with self.subTest(effect=type(effect).__name__), \
                    mock.patch.object(sjs, "IS_WINDOWS", False), \
                    mock.patch.object(sjs.os, "kill", side_effect=effect):
                self.assertIs(sjs.is_alive(4242), want)


if __name__ == "__main__":
    unittest.main()


def _proc(pid, ppid, age_hours, cmdline, name):
    return {"ProcessId": pid, "ParentProcessId": ppid, "Name": name, "CommandLine": cmdline,
            "CreationDate": datetime.now() - timedelta(hours=age_hours)}


def _parent(pid, age_hours):
    return _proc(pid, 1, age_hours, "bash.exe", "bash.exe")


class OverlayTest(unittest.TestCase):
    """A deployment's process types arrive through world/config/stale-scanner.yaml
    (g-115-14344). The fixture at the top of this file runs every other test with
    no overlay, which is the case a fresh world is in."""

    def _with(self, overlay):
        self.addCleanup(setattr, sjs, "_SIGNATURES", None)
        patcher = mock.patch.object(sjs, "_overlay", return_value=overlay)
        patcher.start()
        self.addCleanup(patcher.stop)
        sjs._SIGNATURES = None

    def test_no_overlay_is_the_framework_alone(self):
        self.assertEqual(sjs.load_config()["thresholds"], sjs.DEFAULT_THRESHOLDS)
        self.assertEqual(sjs.orphan_signatures(), sjs.FRAMEWORK_SIGNATURES)

    def test_overlay_thresholds_merge_per_key(self):
        self._with({"thresholds": {"widget-service": 2, "hook-python": 3}})
        thresholds = sjs.load_config()["thresholds"]
        self.assertEqual(thresholds["widget-service"], 2)
        self.assertEqual(thresholds["hook-python"], 3)
        self.assertEqual(thresholds["default"], sjs.DEFAULT_THRESHOLDS["default"])

    def test_an_overlay_signature_labels_a_process_and_can_require_a_name(self):
        self._with({"signatures": [{"label": "widget-service", "cmdline": r"widget\.py",
                                    "name": r"^python\.exe$"}]})
        self.assertEqual(sjs.classify_orphan("python.exe widget.py", "python.exe"),
                         "widget-service")
        self.assertIsNone(sjs.classify_orphan("bash widget.py", "bash.exe"))

    def test_an_overlay_signature_with_no_name_filter_matches_any_name(self):
        self._with({"signatures": [{"label": "widget-service", "cmdline": r"widget\.py"}]})
        self.assertEqual(sjs.classify_orphan("bash widget.py", "bash.exe"), "widget-service")

    def test_overlay_signatures_are_tried_before_the_framework(self):
        """hook-python matches any python naming core/scripts, so a more specific
        label loses to it unless the overlay goes first."""
        cmd = "python.exe core/scripts/widget.py"
        self.assertEqual(sjs.classify_orphan(cmd, "python.exe"), "hook-python")
        self._with({"signatures": [{"label": "widget-service", "cmdline": r"widget\.py"}]})
        self.assertEqual(sjs.classify_orphan(cmd, "python.exe"), "widget-service")

    def test_a_bad_overlay_signature_is_skipped_and_named(self):
        self._with({"signatures": [{"label": "no-cmdline"},
                                   {"label": "bad-regex", "cmdline": "("},
                                   "not-a-mapping",
                                   {"label": "widget-service", "cmdline": r"widget\.py"}]})
        err = io.StringIO()
        with mock.patch("sys.stderr", err):
            labels = [s[0] for s in sjs.orphan_signatures()]
        self.assertEqual(labels[0], "widget-service")
        self.assertEqual(labels[1:], [s[0] for s in sjs.FRAMEWORK_SIGNATURES])
        self.assertEqual(err.getvalue().count("overlay signature skipped"), 3)

    def test_signatures_that_are_not_a_list_change_nothing(self):
        self._with({"signatures": "widget"})
        self.assertEqual(sjs.orphan_signatures(), sjs.FRAMEWORK_SIGNATURES)


class ProtectHookTest(unittest.TestCase):
    """protect_hook is a do-not-kill rule that needs code. It gates a KILL, so a hook
    that cannot run must stop the kill and say so (g-115-14344)."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.world = Path(tmp.name)
        (self.world / "scripts").mkdir()
        for patcher in (mock.patch.object(sjs, "WORLD_DIR", str(self.world)),
                        mock.patch.object(sjs, "_overlay",
                                          return_value={"protect_hook": "scripts/keep.py"}),
                        mock.patch.object(sjs, "LOG_DIR", self.world / "logs"),
                        mock.patch.object(sjs, "REPORT_FILE", self.world / "logs" / "r.jsonl")):
            patcher.start()
            self.addCleanup(patcher.stop)

    def _hook(self, body):
        (self.world / "scripts" / "keep.py").write_text(body, encoding="utf-8")

    def _scan(self, procs):
        """One `scan --auto-kill` over `procs`: what it killed, and its report."""
        killed = []

        def kill(cand):
            killed.append(cand["pid"])
            return {"outcome": "graceful"}

        with mock.patch.object(sjs, "get_all_processes", return_value=procs), \
                mock.patch.object(sjs, "read_all_agent_registries", return_value=[]), \
                mock.patch.object(sjs, "read_this_agent_registry", return_value=None), \
                mock.patch.object(sjs, "kill_candidate", side_effect=kill), \
                mock.patch.object(sjs, "append_kill_log"), \
                mock.patch("sys.stdout", io.StringIO()), \
                mock.patch("sys.stderr", io.StringIO()):
            sjs.cmd_scan(mock.Mock(auto_kill=True))
        return killed, json.loads((self.world / "logs" / "r.jsonl").read_text(
            encoding="utf-8").splitlines()[-1])

    def test_no_hook_declared_is_not_a_problem(self):
        with mock.patch.object(sjs, "_overlay", return_value={}):
            self.assertEqual(sjs.protect_hook_pids([]), (set(), None))

    def test_a_hook_is_called_with_the_process_table(self):
        self._hook("def protected_pids(all_procs):\n"
                   "    return {p['ProcessId'] for p in all_procs if p.get('keep')}\n")
        pids, problem = sjs.protect_hook_pids([{"ProcessId": 5, "keep": True},
                                               {"ProcessId": 6}])
        self.assertEqual((pids, problem), ({5}, None))

    def test_a_hook_that_cannot_run_names_itself(self):
        cases = {"raises": "def protected_pids(all_procs):\n    raise ValueError('boom')\n",
                 "no-function": "x = 1\n",
                 "syntax": "def (\n",
                 "bad-return": "def protected_pids(all_procs):\n    return ['not-a-pid']\n"}
        for name, body in cases.items():
            with self.subTest(name):
                self._hook(body)
                pids, problem = sjs.protect_hook_pids([])
                self.assertEqual(pids, set())
                self.assertIn("scripts/keep.py", problem)

    def test_a_declared_hook_that_is_missing_names_itself(self):
        pids, problem = sjs.protect_hook_pids([])
        self.assertEqual(pids, set())
        self.assertIn("scripts/keep.py", problem)

    def test_a_process_the_hook_keeps_is_not_a_candidate(self):
        self._hook("def protected_pids(all_procs):\n    return {7001}\n")
        killed, report = self._scan([_make_hook_python_proc(7001, 6001, 1.0)])
        self.assertEqual(killed, [])
        self.assertEqual(report["candidate_count"], 0)
        self.assertNotIn("do_not_kill_degraded", report)

    def test_a_hook_failure_reports_the_candidate_and_kills_nothing(self):
        self._hook("def protected_pids(all_procs):\n    raise ValueError('boom')\n")
        killed, report = self._scan([_make_hook_python_proc(7001, 6001, 1.0)])
        self.assertEqual(killed, [], "a do-not-kill set known to be short must not kill")
        self.assertEqual([c["pid"] for c in report["candidates"]], [7001])
        self.assertIn("boom", report["do_not_kill_degraded"])

    def test_the_same_scan_kills_when_the_hook_runs(self):
        """Negative control for the test above: the hook failure is what stopped it."""
        self._hook("def protected_pids(all_procs):\n    return set()\n")
        killed, _report = self._scan([_make_hook_python_proc(7001, 6001, 1.0)])
        self.assertEqual(killed, [7001])


class AgentRegistryPathTest(unittest.TestCase):
    """Agent dirs live under agents/. Both readers looked directly under the repo
    root, found nothing, and raised nothing, so Tier A and the registered-pid
    protect layer stayed empty for months (g-115-14344)."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "agents"
        for agent, pid in (("agent-a", 7001), ("agent-b", 7002)):
            session = self.root / agent / "session"
            session.mkdir(parents=True)
            (session / "background-jobs.yaml").write_text(
                f"jobs:\n- job_id: j-{pid}\n  pid: {pid}\n  type: widget\n", encoding="utf-8")
        for patcher in (mock.patch.object(sjs, "agents_root", return_value=self.root),
                        mock.patch.object(sjs, "agent_dir", side_effect=lambda a: self.root / a)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_every_agents_registry_is_read(self):
        found = {name: pids for name, pids, _jobs in sjs.read_all_agent_registries()}
        self.assertEqual(found, {"agent-a": {7001}, "agent-b": {7002}})

    def test_this_agents_registry_is_read(self):
        with mock.patch.dict(os.environ, {"MIND_AGENT": "agent-b"}):
            name, pids, jobs = sjs.read_this_agent_registry()
        self.assertEqual((name, pids), ("agent-b", {7002}))
        self.assertEqual(len(jobs), 1)

    def test_a_registered_process_is_not_an_orphan_candidate(self):
        """What the dead path cost: a registered process read as an orphan."""
        orphan = _make_hook_python_proc(7001, 6001, 1.0)
        dnk = sjs.build_do_not_kill([orphan], sjs.read_all_agent_registries())
        self.assertIn(7001, dnk)
        self.assertEqual(sjs.identify_candidates([orphan], None, [], dnk, sjs.DEFAULT_THRESHOLDS), [])


LAUNCHER = "C:\\Windows\\py.exe -c \"import sys, json; print(json.load(sys.stdin))\""


class InlinePythonOrphanTest(unittest.TestCase):
    """: a py.exe launcher running inline code never names core/scripts,
    so hook-python could not see one. Measured shape: dead parent, no child, 1 thread."""

    def _listed(self, *procs):
        cands = sjs.identify_candidates(list(procs), None, [], set(), sjs.DEFAULT_THRESHOLDS)
        return {c["pid"]: c["type"] for c in cands}

    def test_a_dead_parent_no_child_aged_launcher_is_listed(self):
        self.assertEqual(self._listed(_proc(7001, 6001, 1.0, LAUNCHER, "py.exe")),
                         {7001: "inline-python"})

    def test_a_flag_before_the_code_still_matches(self):
        cmd = "C:\\Windows\\py.exe -3 -c \"print(1)\""
        self.assertEqual(sjs.classify_orphan(cmd, "py.exe"), "inline-python")

    def test_a_live_parent_keeps_it_off_the_list(self):
        launcher = _proc(7001, 6001, 1.0, LAUNCHER, "py.exe")
        self.assertEqual(self._listed(launcher, _parent(6001, 2.0)), {})

    def test_a_recycled_parent_does_not_keep_it_off_the_list(self):
        launcher = _proc(7001, 6001, 1.0, LAUNCHER, "py.exe")
        self.assertEqual(self._listed(launcher, _parent(6001, 0.25)), {7001: "inline-python"})

    def test_a_live_child_keeps_it_off_the_list(self):
        launcher = _proc(7001, 6001, 1.0, LAUNCHER, "py.exe")
        child = _proc(7002, 7001, 0.9, "python.exe", "python.exe")
        self.assertEqual(self._listed(launcher, child), {})

    def test_a_process_older_than_the_launcher_is_not_its_child(self):
        """Its parent was an earlier process that held the same pid."""
        launcher = _proc(7001, 6001, 1.0, LAUNCHER, "py.exe")
        older = _proc(7002, 7001, 3.0, "notepad.exe", "notepad.exe")
        self.assertEqual(self._listed(launcher, older), {7001: "inline-python"})

    def test_a_young_launcher_is_not_listed(self):
        self.assertEqual(self._listed(_proc(7001, 6001, 0.25, LAUNCHER, "py.exe")), {})

    def test_python_exe_running_inline_code_is_not_this_signature(self):
        """python.exe IS the running code, so it may be doing real work."""
        self.assertIsNone(sjs.classify_orphan("python.exe -c \"print(1)\"", "python.exe"))

    def test_a_launcher_running_a_script_is_not_this_signature(self):
        self.assertIsNone(sjs.classify_orphan("C:\\Windows\\py.exe tool.py", "py.exe"))

    def test_a_launcher_naming_core_scripts_stays_hook_python(self):
        """Own-repo evidence on the command line keeps it auto-reapable."""
        cmd = "C:\\Windows\\py.exe -c \"sys.path.insert(0, 'core/scripts')\""
        self.assertEqual(sjs.classify_orphan(cmd, "py.exe"), "hook-python")


# The command line Windows reports for an MSYS tail, read from Win32_Process on the owner
# desktop 2026-11-22 (two live 15 s tails): quoted exe path, arguments verbatim.
TAIL_WAIT = '"C:\\Program Files\\Git\\usr\\bin\\tail.exe" -f /dev/null'


class TailDevnullOrphanTest(unittest.TestCase):
    """rb-101849: a `tail -f /dev/null` wait whose wrapper was hard-killed on Windows has no
    parent and never ends; 200 piled up unseen on one desktop. Listed, never auto-killed."""

    def _listed(self, *procs):
        cands = sjs.identify_candidates(list(procs), None, [], set(), sjs.DEFAULT_THRESHOLDS)
        return {c["pid"]: c["type"] for c in cands}

    def test_a_dead_parent_aged_wait_is_listed(self):
        self.assertEqual(self._listed(_proc(7001, 6001, 2.0, TAIL_WAIT, "tail.exe")),
                         {7001: "tail-devnull"})

    def test_a_live_parent_keeps_a_running_wait_off_the_list(self):
        wait = _proc(7001, 6001, 2.0, TAIL_WAIT, "tail.exe")
        self.assertEqual(self._listed(wait, _parent(6001, 3.0)), {})

    def test_a_young_orphan_is_not_listed(self):
        self.assertEqual(self._listed(_proc(7001, 6001, 0.5, TAIL_WAIT, "tail.exe")), {})

    def test_the_follow_forms_match(self):
        for args in ("-f", "-F", "-qF", "--follow", "--follow=name", "-f --"):
            with self.subTest(args):
                cmd = '"C:\\Program Files\\Git\\usr\\bin\\tail.exe" %s /dev/null' % args
                self.assertEqual(sjs.classify_orphan(cmd, "tail.exe"), "tail-devnull")

    def test_bounded_and_non_waiting_tails_are_not_this_signature(self):
        for cmd in ('"C:\\Git\\usr\\bin\\tail.exe" --pid=1234 -f /dev/null',
                    '"C:\\Git\\usr\\bin\\tail.exe" -f log.txt',
                    '"C:\\Git\\usr\\bin\\tail.exe" -n 5 /dev/null'):
            with self.subTest(cmd):
                self.assertNotEqual(sjs.classify_orphan(cmd, "tail.exe"), "tail-devnull")

    def test_a_shell_holding_the_wait_text_is_not_this_signature(self):
        """The name filter: the bash.exe whose -c text names the wait is not the tail."""
        self.assertIsNone(sjs.classify_orphan('bash.exe -c "timeout 300 tail -f /dev/null"',
                                              "bash.exe"))


# The hook chain on Windows, measured 2026-11-29 on a desktop host: the harness's
# shell (gone) -> bash running the .python-shim -> the py launcher -> the interpreter.
# Rooted at THIS checkout: a sibling root would be scoped out as foreign ().
_HOOK_SCRIPTS = str(sjs.PROJECT_ROOT).replace("\\", "/") + "/core/scripts"
HOOK_SHIM_BASH = ('"C:\\Program Files\\Git\\usr\\bin\\bash.exe" '
                  + _HOOK_SCRIPTS + "/.python-shim/python3 " + _HOOK_SCRIPTS + "/bash-store-write-guard.py")
HOOK_LAUNCHER = "C:\\Windows\\py.exe " + _HOOK_SCRIPTS + "/bash-store-write-guard.py"
HOOK_INTERPRETER = ("C:\\Users\\u\\AppData\\Local\\Programs\\Python\\Python312\\python.exe "
                    + _HOOK_SCRIPTS + "/bash-store-write-guard.py")


class LauncherChainTest(unittest.TestCase):
    """2026-11-29 (desktop host): three bash-store-write-guard.py hooks ran 7.6-8.3h at
    ~80% of a core each and the scan never listed them. Each was python.exe <- py.exe <-
    the .python-shim bash <- a parent that was gone. The launcher and the shim wait on
    their child, so they live exactly as long as the stuck hook does, and a gate that
    stopped at the immediate parent always read "live". The gate walks through that
    launch plumbing and lets the first process that is not plumbing decide."""

    def _listed(self, *procs):
        cands = sjs.identify_candidates(list(procs), None, [], set(), sjs.DEFAULT_THRESHOLDS)
        return {c["pid"]: c["type"] for c in cands}

    def _chain(self):
        # Each parent born a little before its child, as in a real chain.
        return [_proc(7003, 7002, 8.00, HOOK_INTERPRETER, "python.exe"),
                _proc(7002, 7001, 8.01, HOOK_LAUNCHER, "py.exe"),
                _proc(7001, 7000, 8.02, HOOK_SHIM_BASH, "bash.exe")]

    def test_a_stuck_hook_under_a_live_launcher_chain_is_listed(self):
        # 7000, the shim's parent, is gone.
        self.assertEqual(self._listed(*self._chain()),
                         {7003: "hook-python", 7002: "hook-python"})

    def test_a_chain_that_reaches_a_live_owner_is_protected(self):
        env = _proc(7000, 6999, 8.03, "env.exe bash /c/repo/core/scripts/.python-shim/python3 "
                    "C:/repo/core/scripts/bash-store-write-guard.py", "env.exe")
        dispatcher = _proc(6999, 1, 8.04, "bash.exe /c/repo/core/scripts/hook-dispatcher.sh pre",
                           "bash.exe")
        self.assertEqual(self._listed(*self._chain(), env, dispatcher), {})

    def test_a_recycled_pid_inside_the_chain_reads_dead(self):
        recycled = _proc(7000, 1, 0.25, "notepad.exe", "notepad.exe")  # born after the shim
        self.assertEqual(self._listed(*self._chain(), recycled),
                         {7003: "hook-python", 7002: "hook-python"})

    def test_an_ordinary_shell_parent_still_owns_its_child(self):
        """Only launch plumbing is walked through. A bash running a script owns its
        children even after its own parent exits (a detached runner), so a hook under
        one stays protected exactly as before."""
        runner = _proc(7001, 7000, 8.02, "bash.exe core/scripts/some-runner.sh", "bash.exe")
        hook = _proc(7003, 7001, 8.00, HOOK_INTERPRETER, "python.exe")
        self.assertEqual(self._listed(hook, runner), {})

    def test_parent_is_live_walks_the_plumbing(self):
        chain = self._chain()
        by_pid = {p["ProcessId"]: p for p in chain}
        self.assertFalse(sjs._parent_is_live(chain[0], by_pid))
        by_pid[7000] = _parent(7000, 9.0)
        self.assertTrue(sjs._parent_is_live(chain[0], by_pid))


# The three stages of one Bash call, measured 2026-11-29: each outlived the call by
# 4.2h, and their parents (MSYS forks) were already gone.
PIPE_GREP = ('"C:\\Program Files\\Git\\usr\\bin\\grep.exe" -oE .{0,320}g-1-1.{0,320} '
              'C:/Users/u/.claude/projects/p/s.jsonl')
PIPE_TAIL = '"C:\\Program Files\\Git\\usr\\bin\\tail.exe" -3'
PIPE_CUT = '"C:\\Program Files\\Git\\usr\\bin\\cut.exe" -c1-700'
# A find left by a timed-out call the same night, at ~85% of a core (guard-2576).
PIPE_FIND = ('"C:\\Program Files\\Git\\usr\\bin\\find.exe" /c/Users/u/.claude /c/repos '
             '-maxdepth 6 ( -name a-hook* -o -name b-hook* ) -not -path */node_modules/*')


class ToolPipelineOrphanTest(unittest.TestCase):
    """guard-7453: on Windows the harness ends a timed-out Bash call's shell, not the
    programs its pipeline started. A slow grep keeps a core busy (three stages, 4.2h, on
    a desktop, 2026-11-29) and, over a shared store, keeps a read handle that refuses
    every writer. Listed after 1h with a dead parent; never auto-killed, because nothing
    on its command line ties it to this repo (guard-725)."""

    def _listed(self, *procs):
        cands = sjs.identify_candidates(list(procs), None, [], set(), sjs.DEFAULT_THRESHOLDS)
        return {c["pid"]: c["type"] for c in cands}

    def test_dead_parent_aged_stages_are_listed(self):
        self.assertEqual(self._listed(_proc(7001, 6001, 4.2, PIPE_GREP, "grep.exe"),
                                      _proc(7002, 6002, 4.2, PIPE_TAIL, "tail.exe"),
                                      _proc(7003, 6003, 4.2, PIPE_CUT, "cut.exe")),
                         {7001: "tool-pipeline", 7002: "tool-pipeline", 7003: "tool-pipeline"})

    def test_an_orphaned_find_is_listed(self):
        self.assertEqual(self._listed(_proc(7004, 6004, 1.5, PIPE_FIND, "find.exe")),
                         {7004: "tool-pipeline"})

    def test_a_live_parent_keeps_a_running_stage_off_the_list(self):
        self.assertEqual(self._listed(_proc(7001, 6001, 4.2, PIPE_GREP, "grep.exe"),
                                      _parent(6001, 5.0)), {})

    def test_a_young_stage_is_not_listed(self):
        self.assertEqual(self._listed(_proc(7001, 6001, 0.5, PIPE_GREP, "grep.exe")), {})

    def test_a_tail_wait_keeps_its_own_label(self):
        self.assertEqual(sjs.classify_orphan(TAIL_WAIT, "tail.exe"), "tail-devnull")
        self.assertEqual(sjs.classify_orphan(PIPE_TAIL, "tail.exe"), "tool-pipeline")

    def test_other_programs_are_not_this_signature(self):
        for cmd, name in ((PIPE_GREP, "bash.exe"),
                          ('bash.exe -c "grep -c x f | tail -1"', "bash.exe"),
                          ("notepad.exe f.txt", "notepad.exe")):
            with self.subTest(name=name, cmd=cmd):
                self.assertNotEqual(sjs.classify_orphan(cmd, name), "tool-pipeline")


HELPER = ('"\\\\?\\C:\\Program Files\\Git\\usr\\bin\\cygwin-console-helper.exe" '
          '0x1D8 0x20C')
HELPER_NAME = "cygwin-console-helper.exe"


class ConsoleHelperOrphanTest(unittest.TestCase):
    """: 11 helpers left by dead MSYS parents, none listed. A name match
    is not enough: a helper whose console a live process shares is in use."""

    def _listed(self, procs, members):
        with mock.patch.object(sjs, "_console_members", return_value=members):
            cands = sjs.identify_candidates(procs, None, [], set(), sjs.DEFAULT_THRESHOLDS)
        return {c["pid"]: c["type"] for c in cands}

    def test_a_dead_parent_aged_helper_alone_on_its_console_is_listed(self):
        helper = _proc(7001, 6001, 2.0, HELPER, HELPER_NAME)
        self.assertEqual(self._listed([helper], {7001}), {7001: "console-helper"})

    def test_only_the_two_handle_form_matches(self):
        self.assertEqual(sjs.classify_orphan(HELPER, HELPER_NAME), "console-helper")
        for cmd in ('"C:\\Git\\usr\\bin\\cygwin-console-helper.exe"',
                    '"C:\\Git\\usr\\bin\\cygwin-console-helper.exe" 0x1D8',
                    '"C:\\Git\\usr\\bin\\cygwin-console-helper.exe" 0x1D8 0x20C extra'):
            with self.subTest(cmd):
                self.assertIsNone(sjs.classify_orphan(cmd, HELPER_NAME))

    def test_a_process_merely_naming_the_helper_is_not_this_signature(self):
        self.assertIsNone(sjs.classify_orphan(HELPER, "bash.exe"))

    def test_a_live_parent_keeps_it_off_the_list(self):
        helper = _proc(7001, 6001, 2.0, HELPER, HELPER_NAME)
        self.assertEqual(self._listed([helper, _parent(6001, 3.0)], {7001}), {})

    def test_a_recycled_parent_does_not_keep_it_off_the_list(self):
        helper = _proc(7001, 6001, 2.0, HELPER, HELPER_NAME)
        self.assertEqual(self._listed([helper, _parent(6001, 0.5)], {7001}),
                         {7001: "console-helper"})

    def test_a_helper_under_an_hour_old_is_not_listed(self):
        helper = _proc(7001, 6001, 0.5, HELPER, HELPER_NAME)
        self.assertEqual(self._listed([helper], {7001}), {})

    def test_a_console_a_live_process_shares_keeps_it_off_the_list(self):
        helper = _proc(7001, 6001, 2.0, HELPER, HELPER_NAME)
        other = _proc(7002, 6002, 2.0, "notepad.exe", "notepad.exe")
        self.assertEqual(self._listed([helper, other], {7001, 7002}), {})

    def test_a_dead_pid_on_the_console_list_does_not_share_it(self):
        helper = _proc(7001, 6001, 2.0, HELPER, HELPER_NAME)
        self.assertEqual(self._listed([helper], {7001, 7999}), {7001: "console-helper"})

    def test_a_console_the_probe_cannot_read_keeps_it_off_the_list(self):
        """Cannot tell is not the same as alone."""
        helper = _proc(7001, 6001, 2.0, HELPER, HELPER_NAME)
        self.assertEqual(self._listed([helper], None), {})

    def test_the_probe_spends_nothing_on_a_helper_that_fails_the_cheap_gates(self):
        helper = _proc(7001, 6001, 0.5, HELPER, HELPER_NAME)
        with mock.patch.object(sjs, "_console_members") as probe:
            sjs.identify_candidates([helper], None, [], set(), sjs.DEFAULT_THRESHOLDS)
        probe.assert_not_called()


@unittest.skipUnless(sys.platform == "win32", "AttachConsole is Windows only")
class ConsoleMembersProbeTest(unittest.TestCase):
    """The real probe against real consoles. CREATE_NO_WINDOW gives a child a console
    with no window, so nothing appears on the desktop."""

    SLEEP = "import time; time.sleep(120)"

    def _spawn(self, code, **kw):
        proc = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE,
                                stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL, text=True,
                                creationflags=subprocess.CREATE_NO_WINDOW, **kw)
        self.addCleanup(proc.wait)
        self.addCleanup(subprocess.run, ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                        capture_output=True, stdin=subprocess.DEVNULL)
        return proc

    def test_a_pid_that_cannot_exist_cannot_be_read(self):
        self.assertIsNone(sjs._console_members(_unallocatable_pid()))

    def test_a_process_alone_on_its_console(self):
        proc = self._spawn(f"print('up', flush=True); {self.SLEEP}")
        self.assertEqual(proc.stdout.readline().strip(), "up")
        self.assertEqual(sjs._console_members(proc.pid), {proc.pid})

    def test_a_process_sharing_its_console(self):
        code = ("import subprocess, sys; "
                f"c = subprocess.Popen([sys.executable, '-c', {self.SLEEP!r}]); "
                "print(c.pid, flush=True); c.wait()")
        proc = self._spawn(code)
        child = int(proc.stdout.readline().strip())
        self.assertEqual(sjs._console_members(proc.pid), {proc.pid, child})


class ReportOnlyLabelsTest(unittest.TestCase):
    """Nothing on these command lines ties them to this repo, so guard-725 keeps them
    out of an automatic reap. They are listed for a person, and they must not fill
    the per-run cap for the orphans the scanner may reap."""

    def _kill(self, candidates):
        killed = []

        def kill(cand):
            killed.append(cand["pid"])
            return {"outcome": "graceful"}

        with mock.patch.object(sjs, "assess", return_value=(candidates, set(), None)), \
                mock.patch.object(sjs, "report_is_fresh", return_value=True), \
                mock.patch.object(sjs, "kill_candidate", side_effect=kill), \
                mock.patch.object(sjs, "append_kill_log"), \
                mock.patch("sys.stdout", io.StringIO()), \
                mock.patch("sys.stderr", io.StringIO()):
            sjs.cmd_scan(mock.Mock(auto_kill=True))
        return killed

    def _cands(self, label, pids):
        return [{"pid": p, "type": label} for p in pids]

    def test_report_only_labels_are_never_killed(self):
        for label in ("console-helper", "inline-python", "tail-devnull", "tool-pipeline"):
            with self.subTest(label):
                self.assertEqual(self._kill(self._cands(label, [1, 2])), [])

    def test_they_do_not_count_toward_the_cap(self):
        over_the_cap = range(10, 10 + sjs.MAX_KILLS_PER_RUN + 1)
        cands = self._cands("console-helper", over_the_cap) + self._cands("hook-python", [1])
        self.assertEqual(self._kill(cands), [1])

    def test_the_cap_still_holds_for_reapable_labels(self):
        """Negative control: the same count of reapable orphans kills nothing."""
        over_the_cap = range(10, 10 + sjs.MAX_KILLS_PER_RUN + 1)
        self.assertEqual(self._kill(self._cands("hook-python", over_the_cap)), [])


class ConfidentOrphanReapTest(unittest.TestCase):
    """reap-orphans: the one unattended stop of a label nothing ties to this repo
    (owner approval 2026-12-15, after five by-hand reaps of console helpers). It
    stops a helper only when a SECOND reading of the process table lists the same
    process again, sends the graceful request only, and touches no other label."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.logs = Path(tmp.name)
        for patcher in (mock.patch.object(sjs, "LOG_DIR", self.logs),
                        mock.patch.object(sjs, "REPORT_FILE", self.logs / "r.jsonl"),
                        mock.patch.object(sjs, "KILL_LOG", self.logs / "k.jsonl")):
            patcher.start()
            self.addCleanup(patcher.stop)

    def _reap(self, first, second=None, members=None, degraded=None, outcome="graceful",
              same=None):
        """One reap-orphans over two readings of the table: the pids it asked to
        stop, the keyword arguments of each request, and the report records."""
        tables = [first, first if second is None else second]
        readings = list(degraded) if isinstance(degraded, list) else [degraded, degraded]
        stopped, kwargs = [], []

        def kill(cand, **kw):
            stopped.append(cand["pid"])
            kwargs.append(kw)
            return {"pid": cand["pid"], "outcome": outcome}

        with mock.patch.object(sjs, "get_all_processes", side_effect=lambda: tables.pop(0)), \
                mock.patch.object(sjs, "read_all_agent_registries", return_value=[]), \
                mock.patch.object(sjs, "read_this_agent_registry", return_value=None), \
                mock.patch.object(sjs, "protect_hook_pids",
                                  side_effect=lambda procs: (set(), readings.pop(0))), \
                mock.patch.object(sjs, "_same_process_now",
                                  side_effect=same or (lambda cand: True)), \
                mock.patch.object(sjs, "_console_members",
                                  side_effect=members or (lambda pid: {pid})), \
                mock.patch.object(sjs, "kill_candidate", side_effect=kill), \
                mock.patch("sys.stdout", io.StringIO()), \
                mock.patch("sys.stderr", io.StringIO()):
            sjs.cmd_reap_orphans(mock.Mock())
        records = [json.loads(line) for line in
                   (self.logs / "r.jsonl").read_text(encoding="utf-8").splitlines()]
        return stopped, kwargs, records

    def test_an_orphaned_helper_is_stopped_with_the_graceful_request_only(self):
        helper = _proc(7001, 6001, 2.0, HELPER, HELPER_NAME)
        stopped, kwargs, records = self._reap([helper])
        self.assertEqual(stopped, [7001])
        self.assertEqual(kwargs, [{"force": False, "wait": sjs.CONFIDENT_KILL_WAIT_SECONDS,
                                   "image": HELPER_NAME}])
        self.assertEqual([r["candidate_count"] for r in records], [1, 0])
        self.assertEqual(records[-1]["reaped"], 1)
        logged = json.loads((self.logs / "k.jsonl").read_text(encoding="utf-8"))
        self.assertEqual((logged["pid"], logged["lane"]), (7001, "reap-orphans"))

    def test_a_pid_reused_between_the_two_readings_is_left_alone(self):
        helper = _proc(7001, 6001, 2.0, HELPER, HELPER_NAME)
        reused = _proc(7001, 6001, 1.5, HELPER, HELPER_NAME)
        stopped, _, records = self._reap([helper], second=[reused])
        self.assertEqual(stopped, [])
        self.assertEqual(len(records), 1, "nothing stopped, so no second record")

    def test_a_console_that_gains_a_live_process_is_left_alone(self):
        helper = _proc(7001, 6001, 2.0, HELPER, HELPER_NAME)
        answers = [{7001}, {7001, 8000}]
        stopped, _, _ = self._reap([helper], second=[helper, _parent(8000, 0.1)],
                                   members=lambda pid: answers.pop(0))
        self.assertEqual(stopped, [])

    def test_a_console_the_second_probe_cannot_read_is_left_alone(self):
        helper = _proc(7001, 6001, 2.0, HELPER, HELPER_NAME)
        answers = [{7001}, None]
        stopped, _, _ = self._reap([helper], members=lambda pid: answers.pop(0))
        self.assertEqual(stopped, [])

    def test_no_other_label_is_ever_stopped(self):
        """Each is a candidate on the report (the control), and none is touched:
        not the other report-only labels, and not hook-python, which belongs to
        scan --auto-kill."""
        others = [_proc(7003, 6001, 2.0, '"C:\\Git\\usr\\bin\\tail.exe" -f /dev/null', "tail.exe"),
                  _proc(7004, 6001, 2.0, "grep -c x store.jsonl", "grep.exe"),
                  _proc(7005, 6001, 2.0, 'py.exe -c "import time"', "py.exe"),
                  _make_hook_python_proc(7006, 6001, 2.0)]
        stopped, _, records = self._reap(others)
        self.assertEqual(sorted(c["type"] for c in records[0]["candidates"]),
                         ["hook-python", "inline-python", "tail-devnull", "tool-pipeline"])
        self.assertEqual(stopped, [])

    def test_the_cap_takes_the_oldest_and_leaves_the_rest_on_the_report(self):
        cap = sjs.MAX_CONFIDENT_KILLS_PER_RUN
        helpers = [_proc(7100 + i, 6001, 2.0 + i, HELPER, HELPER_NAME) for i in range(cap + 2)]
        stopped, _, records = self._reap(helpers)
        self.assertEqual(stopped, [7100 + i for i in range(cap + 1, 1, -1)])
        self.assertEqual((records[-1]["reaped"], records[-1]["candidate_count"]), (cap, 2))
        self.assertEqual({c["pid"] for c in records[-1]["candidates"]}, {7100, 7101})

    def test_an_incomplete_do_not_kill_set_stops_nothing(self):
        helper = _proc(7001, 6001, 2.0, HELPER, HELPER_NAME)
        stopped, _, records = self._reap([helper], degraded="protect_hook failed")
        self.assertEqual(stopped, [])
        self.assertEqual(records[0]["candidate_count"], 1)

    def test_a_helper_that_outlives_the_request_stays_on_the_report(self):
        helper = _proc(7001, 6001, 2.0, HELPER, HELPER_NAME)
        stopped, _, records = self._reap([helper], outcome="survived")
        self.assertEqual(stopped, [7001])
        self.assertEqual([r["candidate_count"] for r in records], [1])

    def test_force_false_never_sends_the_forceful_kill(self):
        calls = []
        with mock.patch.object(sjs, "IS_WINDOWS", True), \
                mock.patch.object(sjs.subprocess, "run",
                                  side_effect=lambda argv, **kw: calls.append(argv)), \
                mock.patch.object(sjs, "is_alive", return_value=True), \
                mock.patch.object(sjs.time, "sleep"):
            result = sjs.kill_candidate({"pid": 4242, "type": "console-helper", "tier": "B"},
                                        force=False, wait=3)
        self.assertEqual(result["outcome"], "survived")
        self.assertEqual(calls, [["taskkill", "/PID", "4242"]])

    def test_a_pid_that_changed_hands_after_the_second_reading_is_left_alone(self):
        """The stops run one at a time, each up to CONFIDENT_KILL_WAIT_SECONDS long,
        so every stop looks once more right before its own request."""
        helper = _proc(7001, 6001, 2.0, HELPER, HELPER_NAME)
        stopped, _, records = self._reap([helper], same=lambda cand: False)
        self.assertEqual(stopped, [])
        self.assertEqual(len(records), 1, "nothing stopped, so no second record")

    def test_the_last_look_compares_image_and_start_time(self):
        stamp = "2026-12-15T09:30:05.1234560"
        cand = {"pid": 4242, "type": "console-helper",
                "launched_at": sjs._parse_creation_date(stamp).isoformat()}
        answers = {"same": HELPER_NAME + "|" + stamp,
                   "other start": HELPER_NAME + "|2026-12-15T09:31:05.1234560",
                   "other image": "notepad.exe|" + stamp,
                   "no answer": ""}
        seen = {}
        for name, out in answers.items():
            with mock.patch.object(sjs, "IS_WINDOWS", True), \
                    mock.patch.object(sjs, "_ps_run", return_value=out):
                seen[name] = sjs._same_process_now(cand)
        self.assertEqual(seen, {"same": True, "other start": False, "other image": False,
                                "no answer": False})
        with mock.patch.object(sjs, "IS_WINDOWS", True), \
                mock.patch.object(sjs, "_ps_run", return_value=answers["same"]):
            self.assertFalse(sjs._same_process_now(dict(cand, type="tail-devnull")),
                             "a label with no expected image is never confirmed")
        with mock.patch.object(sjs, "IS_WINDOWS", False), \
                mock.patch.object(sjs, "_ps_run", return_value=answers["same"]):
            self.assertFalse(sjs._same_process_now(cand), "no such process off Windows")

    def test_the_stop_request_names_the_image_it_expects(self):
        """taskkill then refuses a pid that now belongs to another program."""
        calls = []
        with mock.patch.object(sjs, "IS_WINDOWS", True), \
                mock.patch.object(sjs.subprocess, "run",
                                  side_effect=lambda argv, **kw: calls.append(argv)), \
                mock.patch.object(sjs, "is_alive", return_value=False), \
                mock.patch.object(sjs.time, "sleep"):
            result = sjs.kill_candidate({"pid": 4242, "type": "console-helper", "tier": "B-orphan"},
                                        force=False, wait=1, image=HELPER_NAME)
        self.assertEqual(result["outcome"], "graceful")
        self.assertEqual(calls, [["taskkill", "/PID", "4242", "/FI",
                                  "IMAGENAME eq " + HELPER_NAME]])

    def test_a_kill_log_that_cannot_be_written_does_not_end_the_run(self):
        helpers = [_proc(7001, 6001, 3.0, HELPER, HELPER_NAME),
                   _proc(7002, 6001, 2.0, HELPER, HELPER_NAME)]
        with mock.patch.object(sjs, "append_kill_log", side_effect=OSError("disk full")):
            stopped, _, records = self._reap(helpers)
        self.assertEqual(stopped, [7001, 7002])
        self.assertEqual(records[-1]["reaped"], 2)

    def test_an_incomplete_do_not_kill_set_on_the_second_reading_stops_nothing(self):
        helper = _proc(7001, 6001, 2.0, HELPER, HELPER_NAME)
        stopped, _, records = self._reap([helper], degraded=[None, "protect_hook failed"])
        self.assertEqual(stopped, [])
        self.assertEqual(len(records), 1)

    def test_a_registered_job_with_that_label_never_takes_a_slot(self):
        """The label alone is not the proof: a registered job belongs to scan --auto-kill."""
        registered = {"tier": "A-registered", "pid": 7001, "type": "console-helper",
                      "launched_at": "2026-12-15T09:30:05", "elapsed_hours": 9.0,
                      "threshold_hours": 1, "cmdline": HELPER, "reason": "past its lifetime"}
        stopped = []

        def kill(cand, **kw):
            stopped.append(cand["pid"])
            return {"pid": cand["pid"], "outcome": "graceful"}

        with mock.patch.object(sjs, "_judge",
                               return_value=([registered], set(), None, 1, 0)) as judge, \
                mock.patch.object(sjs, "_same_process_now", return_value=True), \
                mock.patch.object(sjs, "kill_candidate", side_effect=kill), \
                mock.patch("sys.stdout", io.StringIO()), \
                mock.patch("sys.stderr", io.StringIO()):
            sjs.cmd_reap_orphans(mock.Mock())
        self.assertEqual((judge.call_count, stopped), (1, []))
