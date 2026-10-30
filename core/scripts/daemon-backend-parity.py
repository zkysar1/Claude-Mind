#!/usr/bin/env python3
"""daemon-backend-parity.py - the two /verify-learning probes for the shared-daemon
storage-backend incident class (g-115-8616).

THE CLASS. The shared mind_api daemon resolves its storage backend from the
environment of the shell that SPAWNED it, and an inherited STORAGE_BACKEND beats
.env.local (mind_api's _load_env_local uses setdefault - guard-2617). A daemon that
comes up on LocalBackend on an own-cloud box keeps every daemon-mediated world write
on the local mirror while every command still exits 0. Measured twice: 2026-09-02
(6h11m: a daemon_integration test under the shared-daemon hatch, rb-9937) and
2026-10-28 (12m: a git post-merge hook restarting the daemon from a loop close that
carried STORAGE_BACKEND=local).

  live      Does the daemon answering NOW serve the backend a CLEAN launch would
            resolve? Reads /v1/admin/health storage_backend (the daemon about
            itself, guard-1976) and compares it with what the daemon's own
            _load_env_local + _apply_environment_registry resolve in a child whose
            environment went through the launcher's scrub. Reusing those two
            functions is the point: a hand parse of .env.local goes blind on a box
            whose STORAGE_BACKEND is derived from ENVIRONMENT_ID, which is where the
            fleet is converging.
  launcher  Does mind-api-start.sh hand a pytest-parented spawn a scrubbed
            environment, hatch included? Runs the pinning tests
            (test_daemon_start_env_scrub.py): they execute the REAL launcher against
            an isolated RUNTIME_DIR and never touch the live daemon. The negative
            control then says which automated callers the scrub does NOT cover (the
            launcher scrubs only under PYTEST_CURRENT_TEST).

Output: one verdict line per probe - PASS, FAIL or N/A - then OPEN / INFO lines that
are not verdicts. Exit 1 only on FAIL. N/A is never a pass: it names what could not
be read. ASCII only; no secret and no .env.local content is printed.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

CORE_SCRIPTS = Path(__file__).resolve().parent
PROJECT_ROOT = CORE_SCRIPTS.parent.parent
sys.path.insert(0, str(CORE_SCRIPTS))

import _rt  # noqa: E402
from _runtime_bash import BASH  # noqa: E402  guard-580: never a bare "bash" argv[0]

# STORAGE_BACKEND value -> the class /v1/admin/health reports. Mirrors
# storage_backend.get_backend(): local/local-files -> LocalBackend, own-cloud ->
# OwnCloudBackend, anything else RAISES there. An unmapped value is N/A here, never a
# guess. The empty value is absent on purpose: get_backend() defaults it to local, but
# "nothing declared" is not an intent to compare against (see verdict()).
# test_daemon_backend_parity pins these names against the classes themselves.
BACKEND_CLASS = {
    "local": "LocalBackend",
    "local-files": "LocalBackend",
    "own-cloud": "OwnCloudBackend",
}

LAUNCHER_TESTS = "core/scripts/tests/test_daemon_start_env_scrub.py"
# The cases that decide the verdict: the scrubbed key list, and the incident's exact
# combination (shared-daemon hatch + pytest parent + STORAGE_BACKEND=local).
VERDICT_TESTS = (
    "test_pytest_parent_scrubs_storage_config",
    "test_shared_daemon_hatch_does_not_lift_the_scrub",
)
# Negative control: an unscrubbed launch must keep the caller's environment. While it
# passes, the callers below are NOT covered by the scrub ().
CONTROL_TEST = "test_operator_launch_is_not_scrubbed"
# The spawn-site guard whose shape IS the gap: the scrub runs for a pytest parent only.
# The control above runs against an isolated RUNTIME_DIR, which a fix that scrubs only a
# spawn of the SHARED daemon would leave unscrubbed - so the control alone cannot retire
# the OPEN claim. This line can: any fix has to rewrite it ().
LAUNCHER = "core/scripts/mind-api-start.sh"
GAP_SHAPE = 'if [ -n "${PYTEST_CURRENT_TEST:-}" ]; then daemon_scrub_inherited_env; fi'

# Automated callers that start the shared daemon through the launcher with THEIR OWN
# environment. Each was read, not assumed (): an entry CALLS the launcher.
# owncloud-pull.sh is absent on purpose - it only prints the restart command in an
# error message. invokes_launcher() re-reads every entry on each run.
AUTOMATED_CALLERS = {
    "core/githooks/post-merge": "git post-merge hook",
    "core/githooks/post-commit": "git post-commit hook",
    "core/scripts/_runtime.sh": "rt_try_autospawn",
    "core/scripts/owncloud-endpoint-flip.sh": "endpoint flip restart",
    "core/scripts/sessionstart-orchestrator.sh": "SessionStart hook",
}

# Run in a child whose environment already went through daemon_scrub_inherited_env,
# so nothing the caller exported can stand in for what .env.local / the environment
# registry say. argv: <project root holding mind_api> <root whose .env.local to read>.
_RESOLVE = (
    "import os, sys\n"
    "from pathlib import Path\n"
    "sys.path.insert(0, sys.argv[1])\n"
    "import mind_api.src.__main__ as daemon\n"
    "root = Path(sys.argv[2])\n"
    "daemon._load_env_local(root)\n"
    "daemon._apply_environment_registry(root)\n"
    "print('RESOLVED_STORAGE_BACKEND=' + (os.environ.get('STORAGE_BACKEND') or ''))\n"
)


def read_health():
    """GET /v1/admin/health through the shared client, which never spawns a daemon.
    Returns (body dict, None) or (None, reason)."""
    os.environ.setdefault("RT_CURL_TIMEOUT", "10")
    try:
        body = _rt.rt_call("GET", "/v1/admin/health")
    except _rt.RtError as exc:
        if exc.status == 401:
            return None, "health answered 401 and no bearer from the environment or .env.local was accepted"
        return None, str(exc).split(". ")[0]
    try:
        return json.loads(body), None
    except ValueError:
        return None, f"health body is not JSON ({len(body)} bytes)"


def resolve_expected(root: Path):
    """The STORAGE_BACKEND a CLEAN launch resolves for `root`: (value, None) or
    (None, reason). The launcher's own scrub list (_daemon_env_scrub.sh) removes every
    key the daemon resolves for itself before the daemon's loaders run."""
    scrub = (CORE_SCRIPTS / "_daemon_env_scrub.sh").as_posix()
    cmd = [BASH, "-c", 'source "$1" && daemon_scrub_inherited_env && shift && exec "$@"',
           "_", scrub, sys.executable, "-c", _RESOLVE, str(PROJECT_ROOT), str(root)]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", cwd=str(PROJECT_ROOT), timeout=60)
    except subprocess.TimeoutExpired:
        return None, "the resolution child timed out after 60s"
    found = re.search(r"^RESOLVED_STORAGE_BACKEND=(.*)$", proc.stdout, re.MULTILINE)
    if proc.returncode != 0 or not found:
        tail = (proc.stderr.strip().splitlines() or ["no stderr"])[-1][:200]
        return None, f"resolution child rc={proc.returncode}, stdout {len(proc.stdout)} bytes: {tail}"
    return found.group(1).strip(), None


def verdict(expected_value, actual_class, pid=None):
    """Compare a clean launch's STORAGE_BACKEND with the class the daemon reports.
    Returns (PASS|FAIL|N/A, message)."""
    kind = (expected_value or "").strip().lower()
    if not kind:
        # A daemon configured only through its launch env (a hosted workspace, a fresh
        # clone) has no file-side intent; the incident class needs a declaration for an
        # inherited value to override.
        return "N/A", ("neither .env.local nor the environment registry declares a "
                       f"STORAGE_BACKEND, so there is no intended value to compare (the "
                       f"daemon serves {actual_class})")
    want = BACKEND_CLASS.get(kind)
    if want is None:
        return "N/A", (f"a clean launch resolves STORAGE_BACKEND={kind}, which BACKEND_CLASS "
                       "does not map to a backend class - extend the map to compare")
    if want == actual_class:
        return "PASS", (f"live daemon (pid {pid}) serves {actual_class}, the backend a clean "
                        f"launch resolves (STORAGE_BACKEND={kind})")
    stranded = (" Every daemon-mediated world write from this box is staying on the local mirror."
                if actual_class == "LocalBackend" else "")
    return "FAIL", (
        f"live daemon (pid {pid}) serves {actual_class} but a clean launch resolves "
        f"STORAGE_BACKEND={kind} ({want}) from .env.local / the environment registry. The "
        f"daemon was started with a different value in its spawning shell (guard-2617: an "
        f"inherited value beats .env.local).{stranded} Recover per rb-9937: wait for in-flight "
        "sibling daemon calls, run 'env -u STORAGE_BACKEND bash core/scripts/mind-api-start.sh "
        "--restart', confirm the new 'resolved STORAGE_BACKEND=' line in "
        "mind_api/state/spawn.log, run core/scripts/owncloud-flush.sh, then re-probe the keys "
        "written since the old daemon started with core/scripts/backend-cat.sh head "
        "--exit-on-drift")


def live(root: Path) -> int:
    health, why = read_health()
    if health is None:
        print(f"N/A: the live daemon could not be read - {why}")
        return 0
    actual = health.get("storage_backend")
    if actual is None:
        print("N/A: the daemon has not constructed a storage backend yet (health "
              "storage_backend is null) - nothing to compare")
        return 0
    expected, why = resolve_expected(root)
    if expected is None:
        print(f"N/A: the backend a clean launch would resolve could not be read - {why}")
        return 0
    status, message = verdict(expected, actual, health.get("pid"))
    print(f"{status}: {message}")
    return 1 if status == "FAIL" else 0


def _text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def invokes_launcher(path: Path) -> bool:
    """True when `path` names mind-api-start.sh on a line that is neither a comment nor
    a printed message."""
    return any("mind-api-start.sh" in line and not line.strip().startswith(("#", "echo", "printf"))
               for line in _text(path).splitlines())


def parse_outcomes(output: str) -> dict:
    """{test function name: PASSED|FAILED|ERROR} from pytest -rA short-summary lines."""
    return {m.group(2): m.group(1)
            for m in re.finditer(r"^(PASSED|FAILED|ERROR) \S+::(\w+)", output, re.MULTILINE)}


def launcher() -> int:
    env = dict(os.environ, STORAGE_BACKEND="local")  # guard-955: pytest runs pinned local
    try:
        proc = subprocess.run(
            [sys.executable, "-m", "pytest", LAUNCHER_TESTS, "-q", "-rA", "-p", "no:cacheprovider"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            cwd=str(PROJECT_ROOT), env=env, timeout=300)
    except subprocess.TimeoutExpired:
        print("FAIL: the launcher pinning tests did not finish in 300s - the scrub is unverified")
        return 1
    outcomes = parse_outcomes(proc.stdout)
    missing = [t for t in VERDICT_TESTS if t not in outcomes]
    failed = [t for t in VERDICT_TESTS if t in outcomes and outcomes[t] != "PASSED"]
    if missing or failed:
        if missing:
            print(f"FAIL: pinning test(s) {missing} did not run (renamed or deleted?) - the launcher "
                  f"scrub is unverified (pytest rc={proc.returncode}, {len(outcomes)} outcome lines)")
        else:
            print(f"FAIL: the launcher spawned the shared daemon from a pytest parent with an "
                  f"unscrubbed environment - pinning test(s) {failed} failed (g-115-8604 regressed)")
        print("\n".join(proc.stdout.strip().splitlines()[-25:]))
        return 1
    print(f"PASS: mind-api-start.sh scrubs a pytest-parented spawn, shared-daemon hatch included - "
          f"{', '.join(VERDICT_TESTS)} passed against the real launcher in an isolated RUNTIME_DIR")
    callers = [p for p in AUTOMATED_CALLERS if invokes_launcher(PROJECT_ROOT / p)]
    stale = [p for p in AUTOMATED_CALLERS if p not in callers]
    control = outcomes.get(CONTROL_TEST)
    gap_shape = GAP_SHAPE in _text(PROJECT_ROOT / LAUNCHER)
    if control == "PASSED" and gap_shape:
        names = "; ".join(f"{p} ({AUTOMATED_CALLERS[p]})" for p in callers)
        print(f"OPEN: the launcher scrubs only a pytest-parented spawn ({CONTROL_TEST} passes: an "
              f"unscrubbed launch keeps the caller's STORAGE_BACKEND), so these automated callers "
              f"start the shared daemon with their own environment (fix: g-115-13498): {names}. "
              "'daemon-backend-parity.py live' is the detector for this class")
    else:
        print(f"INFO: the OPEN claim no longer holds as written (control test {CONTROL_TEST} is "
              f"{control or 'absent'}; the launcher's pytest-only scrub guard is "
              f"{'still there' if gap_shape else 'gone'}) - g-115-13498 landed, a caller started "
              "scrubbing itself, or the harness broke. Re-derive the OPEN line, GAP_SHAPE and "
              "AUTOMATED_CALLERS, and read the pytest output")
    if stale:
        print(f"INFO: AUTOMATED_CALLERS is stale - {stale} no longer name the launcher outside a "
              "comment or message; refresh the table")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="mode", required=True)
    lv = sub.add_parser("live", help="the live daemon's backend vs what a clean launch resolves")
    lv.add_argument("--root", type=Path, default=PROJECT_ROOT,
                    help="project root whose .env.local and registry define the expected "
                         "backend (tests only)")
    sub.add_parser("launcher", help="the launcher scrubs a pytest-parented spawn; names the "
                                    "automated callers it does not cover")
    args = ap.parse_args(argv)
    return live(args.root) if args.mode == "live" else launcher()


if __name__ == "__main__":
    sys.exit(main())
