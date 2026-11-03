"""test_daemon_backend_parity.py - : the two /verify-learning probes for the
shared-daemon storage-backend incident class (core/scripts/daemon-backend-parity.py).

  live      the daemon answering now vs the backend a CLEAN launch resolves. Pinned
            end to end: a real subprocess talks HTTP to a fake daemon on a tmp port
            file and reads a tmp project root, so the box's own .env.local and live
            daemon never decide the outcome. The caller's STORAGE_BACKEND=local is
            exported in every case on purpose: it is guard-955's mandatory pytest pin
            AND the exact value that poisoned the daemon on 2026-09-02, so a probe
            that let it stand in for the file would fail the PASS case below.
  launcher  the verdict and exit-code plumbing over canned pytest output. The scrub
            itself is pinned by test_daemon_start_env_scrub.py, which this probe
            runs for real; re-running its launcher spawns here would multiply that.

The N/A branches are tested as hard as the FAIL one: an N/A that fires when it should
not reads as a quiet box, which is the failure this probe exists to end.
"""
from __future__ import annotations

import http.server
import importlib.util
import json
import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
CORE_SCRIPTS = REPO / "core" / "scripts"
SCRIPT = CORE_SCRIPTS / "daemon-backend-parity.py"
if str(CORE_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(CORE_SCRIPTS))


def _load():
    spec = importlib.util.spec_from_file_location("daemon_backend_parity", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


PARITY = _load()


# --- verdict(): the comparison, every branch -------------------------------------

@pytest.mark.parametrize("expected,actual,status", [
    ("own-cloud", "OwnCloudBackend", "PASS"),
    ("local", "LocalBackend", "PASS"),
    ("local-files", "LocalBackend", "PASS"),
    (" Own-Cloud ", "OwnCloudBackend", "PASS"),
    ("own-cloud", "LocalBackend", "FAIL"),
    ("local", "OwnCloudBackend", "FAIL"),
    ("", "OwnCloudBackend", "N/A"),
    (None, "LocalBackend", "N/A"),
    ("lodestar", "OwnCloudBackend", "N/A"),
])
def test_verdict_branches(expected, actual, status):
    got, message = PARITY.verdict(expected, actual, pid=7)
    assert got == status, message


def test_the_incident_state_is_named_with_its_recovery():
    """own-cloud box, daemon on LocalBackend: the 2026-09-02 / 2026-10-28 state."""
    status, message = PARITY.verdict("own-cloud", "LocalBackend", pid=7)
    assert status == "FAIL"
    for needle in ("LocalBackend", "own-cloud", "local mirror", "rb-9937",
                   "env -u STORAGE_BACKEND", "--restart", "owncloud-flush.sh"):
        assert needle in message, f"FAIL message lost {needle!r}: {message}"


def test_the_reverse_mismatch_does_not_claim_writes_are_local():
    status, message = PARITY.verdict("local", "OwnCloudBackend", pid=7)
    assert status == "FAIL" and "local mirror" not in message


def test_backend_class_names_match_the_source_classes():
    """The map is a transcription of storage_backend.get_backend(); a renamed class
    must fail HERE, not turn every box's probe into a false FAIL."""
    import storage_backend
    assert PARITY.BACKEND_CLASS["local"] == storage_backend.LocalBackend.__name__
    assert PARITY.BACKEND_CLASS["local-files"] == storage_backend.LocalBackend.__name__
    owncloud = pytest.importorskip("owncloud_backend")
    assert PARITY.BACKEND_CLASS["own-cloud"] == owncloud.OwnCloudBackend.__name__


# --- live: a real subprocess against a fake daemon -------------------------------

class _FakeDaemon:
    """A local /v1/admin/health that answers with a fixed status and JSON body."""

    def __init__(self, status, body):
        payload = json.dumps(body).encode()

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802 (stdlib name)
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *args):
                pass

        self.server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()


def _run_live(tmp_path, env_local, status=200, body=None, port_file="fake"):
    """Run `daemon-backend-parity.py live` with the fake daemon's port file and a tmp
    project root holding `env_local` (None = no .env.local). Returns (rc, stdout)."""
    root = tmp_path / "root"
    root.mkdir()
    if env_local is not None:
        (root / ".env.local").write_text(env_local, encoding="utf-8")
    with _FakeDaemon(status, body if body is not None else {}) as daemon:
        pf = tmp_path / "daemon.port"
        if port_file == "fake":
            pf.write_text(str(daemon.port), encoding="utf-8")
        env = dict(os.environ, RT_PORT_FILE=str(pf), STORAGE_BACKEND="local")
        proc = subprocess.run([sys.executable, str(SCRIPT), "live", "--root", str(root)],
                              capture_output=True, text=True, env=env, timeout=120)
    return proc.returncode, proc.stdout


OWN = "STORAGE_BACKEND=own-cloud\n"
LIVE_CASES = [
    # (id, .env.local, http status, health body, rc, expected line prefix, must contain)
    ("clean-launch-agrees-despite-a-poisoned-caller-env", OWN, 200,
     {"pid": 7, "storage_backend": "OwnCloudBackend"}, 0, "PASS:", ("OwnCloudBackend",)),
    ("induced-fault-local-daemon-on-an-own-cloud-box", OWN, 200,
     {"pid": 7, "storage_backend": "LocalBackend"}, 1, "FAIL:", ("LocalBackend", "own-cloud")),
    ("daemon-has-built-no-backend-yet", OWN, 200,
     {"pid": 7, "storage_backend": None}, 0, "N/A:", ("not constructed",)),
    ("no-env-local-declares-nothing", None, 200,
     {"pid": 7, "storage_backend": "OwnCloudBackend"}, 0, "N/A:", ("declares",)),
    ("health-demands-a-bearer-this-process-lacks", OWN, 401,
     {"error": "unauthorized"}, 0, "N/A:", ("401",)),
    ("config-that-the-daemon-itself-refuses-to-load", "ENVIRONMENT_ID=no-such-env\n", 200,
     {"pid": 7, "storage_backend": "LocalBackend"}, 0, "N/A:", ("could not be read",)),
]


@pytest.mark.parametrize("case", LIVE_CASES, ids=[c[0] for c in LIVE_CASES])
def test_live_probe(tmp_path, case):
    _, env_local, status, body, want_rc, prefix, needles = case
    rc, out = _run_live(tmp_path, env_local, status, body)
    assert rc == want_rc, out
    assert out.startswith(prefix) and out.count("\n") == 1, out
    for needle in needles:
        assert needle in out, f"{needle!r} missing from {out!r}"


def test_live_probe_with_no_daemon_port_is_na_not_pass(tmp_path):
    rc, out = _run_live(tmp_path, OWN, port_file="absent")
    assert rc == 0 and out.startswith("N/A:") and "could not be read" in out, out


# --- launcher: verdict plumbing over canned pytest output -------------------------

TESTS = PARITY.LAUNCHER_TESTS


def _pytest_output(**outcomes):
    return "\n".join(f"{state} {TESTS}::{name}" for name, state in outcomes.items()) + "\n"


def _run_launcher(monkeypatch, capsys, stdout=None, raises=None):
    def fake_run(cmd, **kwargs):
        if raises:
            raise raises
        return subprocess.CompletedProcess(cmd, 0, stdout=stdout, stderr="")

    monkeypatch.setattr(PARITY.subprocess, "run", fake_run)
    rc = PARITY.launcher()
    return rc, capsys.readouterr().out


ALL_GREEN = dict(test_pytest_parent_scrubs_storage_config="PASSED",
                 test_shared_daemon_hatch_does_not_lift_the_scrub="PASSED",
                 test_shared_daemon_spawn_is_scrubbed_without_a_pytest_parent="PASSED",
                 test_keep_env_keeps_the_callers_environment_on_the_shared_runtime="PASSED",
                 test_keep_env_does_not_lift_the_scrub_for_a_pytest_parent="PASSED")


def test_launcher_verdict_tests_are_exactly_the_pinned_set():
    assert set(PARITY.VERDICT_TESTS) == set(ALL_GREEN), (
        "VERDICT_TESTS and the canned green run drifted apart - a verdict test was added, "
        "renamed or dropped on one side only")


def test_launcher_green_run_passes_with_no_open_claim(monkeypatch, capsys):
    """ landed: the scrub covers the shared daemon for every caller, so the probe
    no longer lists callers it does not cover."""
    rc, out = _run_launcher(monkeypatch, capsys, _pytest_output(**ALL_GREEN))
    assert rc == 0 and out.startswith("PASS:"), out
    assert "OPEN:" not in out and "INFO:" not in out, out


def test_launcher_scrub_regression_is_a_fail(monkeypatch, capsys):
    broken = dict(ALL_GREEN, test_shared_daemon_hatch_does_not_lift_the_scrub="FAILED")
    rc, out = _run_launcher(monkeypatch, capsys, _pytest_output(**broken))
    assert rc == 1 and out.startswith("FAIL:") and "regressed" in out, out


def test_launcher_shared_runtime_regression_is_a_fail(monkeypatch, capsys):
    """The 2026-10-28 shape (no pytest parent, the shared daemon) is a verdict test, not a
    control: its failure is a FAIL whatever the isolated-runtime tests say."""
    broken = dict(ALL_GREEN, test_shared_daemon_spawn_is_scrubbed_without_a_pytest_parent="FAILED")
    rc, out = _run_launcher(monkeypatch, capsys, _pytest_output(**broken))
    assert rc == 1 and out.startswith("FAIL:") and "g-115-13498 regressed" in out, out
    assert "test_shared_daemon_spawn_is_scrubbed_without_a_pytest_parent" in out


def test_launcher_missing_keep_env_control_is_a_fail_not_a_pass(monkeypatch, capsys):
    """The --keep-env controls bound the fix from the other side; a renamed or deleted
    one must not read as a clean launcher."""
    partial = {k: v for k, v in ALL_GREEN.items()
               if k != "test_keep_env_keeps_the_callers_environment_on_the_shared_runtime"}
    rc, out = _run_launcher(monkeypatch, capsys, _pytest_output(**partial))
    assert rc == 1 and "did not run" in out, out


def test_launcher_missing_pinning_test_is_a_fail_not_a_pass(monkeypatch, capsys):
    """A renamed or deleted pinning test must not read as a clean launcher."""
    partial = {k: v for k, v in ALL_GREEN.items() if k != "test_pytest_parent_scrubs_storage_config"}
    rc, out = _run_launcher(monkeypatch, capsys, _pytest_output(**partial))
    assert rc == 1 and "did not run" in out, out


def test_launcher_pytest_producing_nothing_is_a_fail(monkeypatch, capsys):
    rc, out = _run_launcher(monkeypatch, capsys, "")
    assert rc == 1 and "did not run" in out, out


def test_launcher_timeout_is_a_fail(monkeypatch, capsys):
    rc, out = _run_launcher(monkeypatch, capsys, raises=subprocess.TimeoutExpired("pytest", 300))
    assert rc == 1 and out.startswith("FAIL:") and "unverified" in out, out


def test_parse_outcomes_reads_failed_lines_that_carry_a_message():
    out = f"FAILED {TESTS}::test_a - AssertionError: boom\nPASSED {TESTS}::test_b\nERROR {TESTS}::test_c\n"
    assert PARITY.parse_outcomes(out) == {"test_a": "FAILED", "test_b": "PASSED", "test_c": "ERROR"}
