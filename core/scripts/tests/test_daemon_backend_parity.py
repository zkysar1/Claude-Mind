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
            runs for real; re-running three launcher spawns here would triple that.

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
                 test_operator_launch_is_not_scrubbed="PASSED")


def test_launcher_green_run_passes_and_names_every_open_caller(monkeypatch, capsys):
    rc, out = _run_launcher(monkeypatch, capsys, _pytest_output(**ALL_GREEN))
    assert rc == 0 and out.startswith("PASS:"), out
    assert "OPEN:" in out and "g-115-13498" in out
    for path in PARITY.AUTOMATED_CALLERS:
        assert path in out, f"{path} not named in the OPEN line"


def test_launcher_scrub_regression_is_a_fail(monkeypatch, capsys):
    broken = dict(ALL_GREEN, test_shared_daemon_hatch_does_not_lift_the_scrub="FAILED")
    rc, out = _run_launcher(monkeypatch, capsys, _pytest_output(**broken))
    assert rc == 1 and out.startswith("FAIL:") and "g-115-8604 regressed" in out, out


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


def test_launcher_control_flip_is_info_not_fail(monkeypatch, capsys):
    """ landing flips the negative control; the verdict must stay a PASS."""
    flipped = dict(ALL_GREEN, test_operator_launch_is_not_scrubbed="FAILED")
    rc, out = _run_launcher(monkeypatch, capsys, _pytest_output(**flipped))
    assert rc == 0 and out.startswith("PASS:"), out
    assert "INFO:" in out and "OPEN:" not in out, out


def test_launcher_open_line_retires_when_the_scrub_guard_is_rewritten(monkeypatch, capsys):
    """The control runs against an isolated RUNTIME_DIR, so a fix that scrubs only a
    spawn of the SHARED daemon leaves it green. The guard line is what retires OPEN."""
    monkeypatch.setattr(PARITY, "GAP_SHAPE", 'if [ -z "${RUNTIME_DIR:-}" ]; then daemon_scrub_inherited_env; fi')
    rc, out = _run_launcher(monkeypatch, capsys, _pytest_output(**ALL_GREEN))
    assert rc == 0 and out.startswith("PASS:"), out
    assert "INFO:" in out and "gone" in out and "OPEN:" not in out, out


def test_gap_shape_is_the_line_the_launcher_carries():
    """DELIBERATE TRIPWIRE for . While the launcher scrubs only a pytest
    parent, the probe reports OPEN. The fix has to rewrite this line; when this test
    fails, retire the OPEN line, GAP_SHAPE and AUTOMATED_CALLERS in
    daemon-backend-parity.py in the same change."""
    assert PARITY.GAP_SHAPE in PARITY._text(REPO / PARITY.LAUNCHER)


def test_parse_outcomes_reads_failed_lines_that_carry_a_message():
    out = f"FAILED {TESTS}::test_a - AssertionError: boom\nPASSED {TESTS}::test_b\nERROR {TESTS}::test_c\n"
    assert PARITY.parse_outcomes(out) == {"test_a": "FAILED", "test_b": "PASSED", "test_c": "ERROR"}


# --- the caller table is read, not assumed ---------------------------------------

@pytest.mark.parametrize("path", sorted(PARITY.AUTOMATED_CALLERS))
def test_every_named_automated_caller_invokes_the_launcher(path):
    assert PARITY.invokes_launcher(REPO / path), f"{path} no longer calls mind-api-start.sh"


def test_a_message_only_mention_is_not_a_caller():
    """owncloud-pull.sh prints the restart command in an error message and never runs
    it: the 2026-10-28 scope note on g-115-8616 listed it as a caller, and it is not one."""
    pull = REPO / "core" / "scripts" / "owncloud-pull.sh"
    assert "mind-api-start.sh" in pull.read_text(encoding="utf-8"), "positive control: it IS mentioned"
    assert not PARITY.invokes_launcher(pull)
    assert not PARITY.invokes_launcher(REPO / "core" / "scripts" / "no-such-file.sh")
