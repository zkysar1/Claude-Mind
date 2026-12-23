"""test_daemon_start_env_scrub.py —  regression tests.

The launcher twin of test_runtime_spawn_env_scrub.py. That file pins the scrub
on the WRAPPER auto-respawn path (_runtime.sh rt_spawn); this one pins it on
the DIRECT launcher path (mind-api-start.sh), which had no scrub at all.

INCIDENT (2026-09-02, alpha, desktop-host). mind-api-start.sh's shared-
runtime claim gate refuses a spawn whose parent is pytest; MIND_ALLOW_SHARED_
DAEMON_FROM_TEST=1 is the sanctioned opt-in past it. The opt-in lifted the
REFUSAL and, because the launcher spawned with the caller env intact, it lifted
the clean ENVIRONMENT with it. Seven --restart recycles from inside pytest
(00:33:20-00:34:27Z) each spawned the shared daemon carrying guard-955's
mandatory STORAGE_BACKEND=local; the daemon resolved LocalBackend on an
own-cloud box and every daemon-mediated world write from that box stayed on the
local mirror until the clean restart at 06:52:47Z — a goal filing, a goal close
plus outcome note, four board posts, a guardrail increment and two
override-ledger entries.

guard-2617 is why an inherited value is decisive rather than advisory: the
DAEMON resolves the backend, and mind_api's _load_env_local uses setdefault
("explicit launch env wins"), so an inherited STORAGE_BACKEND BLOCKS .env.local.

THE PREDICATE IS `PYTEST_CURRENT_TEST`, NOT THE HATCH, and both halves are
pinned below. The hatch says "this test may use the shared runtime dir"; it
says nothing about the environment, so keying the scrub to it would leave the
identical hole for any other test that reaches this launcher. Keying to
"is my parent a test" is what mind-api-start.sh's own gate comment already
argues ("that comment explicitly exempts this script as 'a deliberate
operator', which is false when the parent process is a test").

g-115-13498 ADDED THE SECOND TRIGGER: a spawn of the SHARED daemon (RUNTIME_DIR
unset, or pointed at the shared dir) is scrubbed whatever the parent is, because
the git hooks, rt_try_autospawn, the endpoint flip, the SessionStart hook and
framework_pull are not operators either (2026-10-28: a loop close carrying a
pinned STORAGE_BACKEND=local reached the shared daemon through post-merge).
`--keep-env` is the one explicit opt-out. Those cases run in a FIXTURE CLONE
(below), where "the shared runtime dir" is the clone's own. The two hook cases run
the git hooks THEMSELVES (a commit, then a fast-forward merge, that changes the
daemon surface) instead of the launcher with their call shape: they pin that a hook
never passes --keep-env and that a caller's pin does not survive hook -> launcher.

test_operator_launch_is_not_scrubbed is the load-bearing NEGATIVE control
(guard-1220 — a predicate must reject as well as accept), now scoped to an
ISOLATED runtime dir: without it, a scrub that fired unconditionally would pass
every other assertion here while silently breaking hand-set env on a private
daemon. test_keep_env_keeps_the_callers_environment_on_the_shared_runtime is
the same control for the shared runtime.

STRATEGY. Run the REAL mind-api-start.sh with RUNTIME_DIR pointed at a tmp dir
(so the shared-runtime gate never fires and this box's live daemon is never
touched — kills go by known PIDs read from that empty dir) and with a fake
`python3`/`py` first on PATH that dumps its environment and exits. The launcher
then polls ~10s for a daemon that never publishes a port and gives up; that is
expected and its exit status is deliberately NOT asserted on. The artifact
under test is the environment the launcher handed the child. The shared-runtime
cases copy the launcher and the files it sources into a tmp project tree and run
THAT copy with RUNTIME_DIR unset: the launcher derives its project root from its
own location, so the clone's mind_api/state is the "shared" dir and this box's
real one is never named, let alone touched.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
PROJECT_ROOT = CORE_SCRIPTS.parent
START_SH = CORE_SCRIPTS / "mind-api-start.sh"

sys.path.insert(0, str(SCRIPT_DIR))
from _bash_helpers import BASH as GIT_BASH  # noqa: E402
from _hermetic_env import hermetic_env, scratch_dir  # noqa: E402


def _to_bash_path(p) -> str:
    """C:\\a\\b -> /c/a/b for Git-Bash (msys) consumption."""
    s = str(p).replace("\\", "/")
    if len(s) > 1 and s[1] == ":":
        s = "/" + s[0].lower() + s[2:]
    return s


# The launcher and every file it sources (). The launcher derives its
# project root from its own location, so a copy of these in a tmp tree is a
# project whose mind_api/state is a "shared runtime dir" of its own.
CLONE_FILES = ("mind-api-start.sh", "_paths.sh", "_daemon_env_scrub.sh",
               "_daemon_host_hold.sh", "_daemon_drain_wait.sh", "_under_pytest.sh")


def _make_clone(tmp: Path):
    """Return (the cloned launcher, the clone's project root)."""
    root = tmp / "proj"
    scripts = root / "core" / "scripts"
    scripts.mkdir(parents=True)
    for name in CLONE_FILES:
        shutil.copy2(CORE_SCRIPTS / name, scripts / name)
    (root / "mind_api" / "state").mkdir(parents=True)
    return scripts / "mind-api-start.sh", root


def _run_launcher(env_overrides: dict, clone: bool = False, args: tuple = ()) -> str:
    """Run the real launcher against an isolated RUNTIME_DIR with a fake
    interpreter on PATH; return the child's captured environment. With
    clone=True the launcher is a COPY inside a tmp project tree and RUNTIME_DIR
    is left unset, so the clone's own mind_api/state is the shared runtime dir.

    The launcher runs under hermetic_env(), never the runner's own environment:
    the capture file holds whatever the child inherited, and the runner's
    credentials must not reach disk (g-115-12877). The scratch dir is removed on
    exit."""
    with scratch_dir("daemon-start-scrub-") as tmp:
        rt_dir = tmp / "rt"
        rt_dir.mkdir(parents=True, exist_ok=True)
        bindir = tmp / "bin"
        bindir.mkdir(parents=True, exist_ok=True)
        capture = tmp / "captured.env"

        # Both names: _python_launcher prefers `py` where present and falls back to
        # python3, and this box has the py shim — so faking only one can leave the
        # real interpreter selected and actually start a daemon.
        for name in ("python3", "py"):
            fake = bindir / name
            fake.write_text(
                "#!/bin/bash\n" f'env > "{_to_bash_path(capture)}"\n',
                encoding="utf-8", newline="\n",
            )
            fake.chmod(0o755)

        # The allow-list carries none of this process's own pytest/session context
        # (test markers, storage pin, shared-daemon opt-in), so each case declares
        # exactly what it wants.
        env = hermetic_env()
        env["PATH"] = f"{bindir}{os.pathsep}{env.get('PATH', '')}"
        launcher, cwd = START_SH, PROJECT_ROOT
        if clone:
            launcher, cwd = _make_clone(tmp)
            # The launcher reads pytest ANCESTRY (_under_pytest.sh, ), and this
            # clone is a pytest descendant whose env markers hermetic_env() stripped.
            # Claiming the clone's own shared runtime dir from a test is what the hatch
            # declares: it lifts the refusal and nothing else (the scrub cases pin that).
            env["MIND_ALLOW_SHARED_DAEMON_FROM_TEST"] = "1"
        else:
            env["RUNTIME_DIR"] = str(rt_dir)
        env.update(env_overrides)

        subprocess.run(
            [GIT_BASH, _to_bash_path(launcher), *args],
            capture_output=True, text=True, timeout=90,
            cwd=str(cwd), env=env,
        )
        assert capture.exists() and capture.read_text(encoding="utf-8").strip(), (
            "fake interpreter never ran — the launcher did not reach its spawn "
            "site, so this case proves nothing (anti-vacuity floor, rb-245)"
        )
        return capture.read_text(encoding="utf-8")


def _env_keys(captured: str) -> set:
    return {ln.split("=", 1)[0] for ln in captured.splitlines() if "=" in ln}


STORAGE_KEYS = {
    "STORAGE_BACKEND", "STORAGE_S3_BUCKET", "STORAGE_S3_ENDPOINT_URL",
    "STORAGE_DDB_SESSIONS_TABLE",
    "STORAGE_DDB_LOCK_TABLE", "ENVIRONMENT_ID", "MACHINE_ID", "MACHINE_MULTI",
    "OWNCLOUD_SYNC_INTERVAL", "OWNCLOUD_CACHE_TTL", "MIND_API_TOKEN",
    "MIND_API_BIND",
    "MIND_API_PORT",
    "OWNCLOUD_OBJECT_CACHE_TOKEN",
}


def test_pytest_parent_scrubs_storage_config():
    """The incident, reduced: a launcher spawn whose parent is pytest must not
    hand the daemon a STORAGE_BACKEND. Also asserts the sanctioned keeps."""
    captured = _run_launcher({
        "PYTEST_CURRENT_TEST": "core/scripts/tests/test_x.py::test_y",
        "STORAGE_BACKEND": "local",
        "STORAGE_S3_BUCKET": "pytest-fake-bucket",
        "STORAGE_S3_ENDPOINT_URL": "http://pytest-fake-store:9000",
        "ENVIRONMENT_ID": "test-env",
        "MACHINE_ID": "pytest-machine",
        "OWNCLOUD_OBJECT_CACHE_TOKEN": "pytest-fake-cache-token",
        "MIND_ALLOW_TMP_OWNCLOUD_PUT": "1",
        "MOTO_CALL_RESET_API": "false",
        "WORLD_PATH": "/tmp/some-world",
        "META_PATH": "/tmp/some-meta",
    })
    keys = _env_keys(captured)
    leaked = keys & STORAGE_KEYS
    assert not leaked, f"storage config reached the daemon: {leaked}"
    assert not {k for k in keys if k.startswith(("PYTEST_", "MOTO_"))}, (
        "test markers reached the daemon"
    )
    assert "MIND_ALLOW_TMP_OWNCLOUD_PUT" not in keys, (
        "tempdir-tripwire escape hatch reached the daemon"
    )
    # Sanctioned keeps: isolation + the documented path channel must survive.
    for keep in ("RUNTIME_DIR", "WORLD_PATH", "META_PATH"):
        assert keep in keys, f"sanctioned var {keep} was wrongly scrubbed"


def test_shared_daemon_hatch_does_not_lift_the_scrub():
    """MIND_ALLOW_SHARED_DAEMON_FROM_TEST=1 lifts the REFUSAL, never the
    scrub. This is the exact combination the incident ran under."""
    captured = _run_launcher({
        "PYTEST_CURRENT_TEST": "core/scripts/tests/test_daemon_orphan_prevention.py::test_z",
        "MIND_ALLOW_SHARED_DAEMON_FROM_TEST": "1",
        "STORAGE_BACKEND": "local",
    })
    assert "STORAGE_BACKEND" not in _env_keys(captured), (
        "the shared-daemon opt-in lifted the env scrub as well as the refusal "
        "— that is the g-115-8604 defect"
    )


def test_operator_launch_scrubs_credentials_only():
    """: an operator launch (no pytest parent) is not scrubbed of
    its hand-set env, but a credential is never env-shaping: the operator key
    must not reach the daemon, while STORAGE_BACKEND (the half of the control
    below) still does. Fails if the credentials call is dropped from the
    launcher or widened into the full scrub."""
    captured = _run_launcher({
        "AYO_OPERATOR_KEY": "pin-needle-operator",
        "STORAGE_BACKEND": "local",
    })
    keys = _env_keys(captured)
    assert "AYO_OPERATOR_KEY" not in keys, (
        "an operator launch handed the daemon the operator key"
    )
    assert "STORAGE_BACKEND" in keys, (
        "an operator launch lost its hand-set STORAGE_BACKEND - the credentials "
        "scrub was widened into the full scrub"
    )


def test_operator_launch_scrubs_credential_shapes_and_keeps_siblings():
    """: the launcher's credentials call covers the widened shapes
    (any *_API_KEY, *_ADMIN_KEY, *_CONTRIBUTE_KEY, *_PASSWORD, *_SECRET,
    COLD_SNAPSHOT_AWS_*) and the cloud SDK's three ambient credential names, and
    still leaves the names a daemon needs, in the same capture."""
    scrubbed = ("ACME_API_KEY", "ACME_ADMIN_KEY", "ACME_CONTRIBUTE_KEY", "ACME_PASSWORD",
                "ACME_SECRET",
                "COLD_SNAPSHOT_AWS_ACCESS_KEY_ID", "COLD_SNAPSHOT_AWS_SECRET_ACCESS_KEY",
                "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN")
    kept = ("EFS_SSH_KEY_PATH", "MIND_AWS_ACCESS_KEY_ID", "MIND_AWS_SECRET_ACCESS_KEY",
            "STORAGE_BACKEND")
    env = {k: "pin-needle" for k in scrubbed + kept}
    env["STORAGE_BACKEND"] = "local"
    keys = _env_keys(_run_launcher(env))
    leaked = [k for k in scrubbed if k in keys]
    assert not leaked, f"an operator launch handed the daemon credential-shaped names: {leaked}"
    lost = [k for k in kept if k not in keys]
    assert not lost, f"the credentials scrub took a sanctioned keep: {lost}"


def test_operator_launch_is_not_scrubbed(monkeypatch):
    """NEGATIVE CONTROL (guard-1220). With no pytest parent and an ISOLATED
    RUNTIME_DIR the launcher IS a deliberate operator of a private daemon, and
    hand-set env must still shape it. A scrub that fired unconditionally would
    pass both tests above and silently break this. (The shared runtime has its
    own control below: --keep-env.)"""
    # : the capture file holds whatever the child inherited, so a
    # variable the runner exports must not reach it (hermetic_env()).
    monkeypatch.setenv("ACME_API_KEY", "pin-needle")
    captured = _run_launcher({"STORAGE_BACKEND": "local"})
    keys = _env_keys(captured)
    assert "STORAGE_BACKEND" in keys, (
        "an operator launch was scrubbed — the predicate no longer "
        "discriminates test parents from deliberate operators"
    )
    assert "PATH" in keys, "sanity: capture missing PATH — harness broken"
    assert "ACME_API_KEY" not in keys, "the runner's environment reached the child"


# --- : a spawn of the SHARED daemon is scrubbed whoever the caller is ---

def test_shared_daemon_spawn_is_scrubbed_without_a_pytest_parent():
    """The 2026-10-28 incident, reduced: no pytest parent, RUNTIME_DIR unset (so the
    clone's own mind_api/state is the SHARED runtime) and a pinned
    STORAGE_BACKEND=local exported by the caller. The daemon must not be handed it.
    Both call shapes run: `--restart` is how post-merge, post-commit and the
    endpoint flip call the launcher; the bare call is the SessionStart hook and
    rt_try_autospawn. One test, a loop inside it: daemon-backend-parity.py keys
    pytest outcomes by function name, where a parametrized failure could be hidden
    behind a later pass."""
    for args in ((), ("--restart",)):
        shape = " ".join(args) or "bare start"
        captured = _run_launcher({
            "STORAGE_BACKEND": "local",
            "STORAGE_S3_BUCKET": "fixture-bucket",
            "ENVIRONMENT_ID": "fixture-env",
            "MACHINE_ID": "fixture-machine",
            "OWNCLOUD_OBJECT_CACHE_TOKEN": "fixture-cache-token",
            "WORLD_PATH": "/tmp/some-world",
            "META_PATH": "/tmp/some-meta",
        }, clone=True, args=args)
        keys = _env_keys(captured)
        leaked = keys & STORAGE_KEYS
        assert not leaked, f"[{shape}] an automated caller's storage config reached the shared daemon: {leaked}"
        for keep in ("WORLD_PATH", "META_PATH"):
            assert keep in keys, f"[{shape}] sanctioned var {keep} was wrongly scrubbed"
        assert "PATH" in keys, f"[{shape}] sanity: capture missing PATH — harness broken"


def test_session_identity_never_reaches_the_shared_daemon():
    """: a shell that starts or restarts the shared daemon must not hand it
    that shell's session identity. The bash tool injects MIND_AGENT and MIND_SID into
    every call, so a restart typed in an agent session carried them, and one daemon
    serves every agent on the box (guard-2480). A spawn into the shared runtime dir
    drops MIND_AGENT, MIND_SID and MIND_GOAL_ID on both call shapes, while
    WORLD_PATH and META_PATH, the keeps, survive in the same capture. The needles are
    literals, never a real identity."""
    names = ("MIND_AGENT", "MIND_SID", "MIND_GOAL_ID")
    for args in ((), ("--restart",)):
        shape = " ".join(args) or "bare start"
        captured = _run_launcher({
            **{k: f"pin-needle-{k.lower()}" for k in names},
            "WORLD_PATH": "/tmp/some-world",
            "META_PATH": "/tmp/some-meta",
        }, clone=True, args=args)
        keys = _env_keys(captured)
        leaked = [k for k in names if k in keys]
        assert not leaked, f"[{shape}] the caller's session identity reached the shared daemon: {leaked}"
        for keep in ("WORLD_PATH", "META_PATH"):
            assert keep in keys, f"[{shape}] sanctioned var {keep} was wrongly scrubbed"
        assert "PATH" in keys, f"[{shape}] sanity: capture missing PATH — harness broken"


def test_keep_env_keeps_the_callers_environment_on_the_shared_runtime():
    """NEGATIVE CONTROL for the shared-runtime scrub (guard-1220). --keep-env is an
    operator's explicit choice to hand the shared daemon a hand-set identity, so the
    caller's STORAGE_BACKEND must reach it. A scrub that ignored the flag would pass
    the test above and leave an operator no way to set one."""
    captured = _run_launcher({"STORAGE_BACKEND": "local"}, clone=True, args=("--keep-env",))
    keys = _env_keys(captured)
    assert "STORAGE_BACKEND" in keys, (
        "--keep-env was ignored: the shared daemon was scrubbed anyway"
    )
    assert "PATH" in keys, "sanity: capture missing PATH — harness broken"


def test_keep_env_does_not_lift_the_scrub_for_a_pytest_parent():
    """--keep-env is an OPERATOR's flag. Under pytest, with the shared-daemon hatch
    lifting the refusal, it must lift nothing: the g-115-8604 incident ran under
    exactly the hatch, and a flag a test can pass must not reopen it."""
    captured = _run_launcher({
        "PYTEST_CURRENT_TEST": "core/scripts/tests/test_x.py::test_y",
        "MIND_ALLOW_SHARED_DAEMON_FROM_TEST": "1",
        "STORAGE_BACKEND": "local",
    }, clone=True, args=("--keep-env",))
    assert "STORAGE_BACKEND" not in _env_keys(captured), (
        "--keep-env lifted the env scrub for a pytest parent — that is the g-115-8604 defect"
    )


# ---  outcome 1: the REAL git hooks drive the REAL launcher ---------------
# The cases above call the launcher with the hooks' call shape. These run the hooks
# themselves in a fixture repo: a commit (post-commit) or a fast-forward merge
# (post-merge) that changes the daemon surface, the caller exporting a pinned
# STORAGE_BACKEND=local, no pytest parent. The stub interpreter's recorded env is the
# artifact. The fixture's own mind_api/state is the "shared" runtime, so this box's
# daemon is never named, let alone restarted.
#
# The git side of the contract is cited, not assumed (guard-1605). githooks(5): "Before
# Git invokes a hook, it changes its working directory to ... the root of the working
# tree in a non-bare repository"; post-merge "is invoked by git-merge(1)". git-config(1)
# core.hooksPath: "A relative path is taken as relative to the directory where the hooks
# are run". So `-c core.hooksPath=core/githooks` on the one command under test arms
# exactly the copied hooks and nothing else.

HOOK_FILES = ("core/githooks/post-commit", "core/githooks/post-merge",
              "core/scripts/mind-api-code-changed.sh")


def _git(root: Path, env: dict, *args: str) -> None:
    proc = subprocess.run(["git", "-C", str(root), *args], capture_output=True,
                          text=True, timeout=120, env=env)
    assert proc.returncode == 0, (args, proc.stdout[-300:], proc.stderr[-300:])


def _run_hook(trigger: str) -> str:
    """Fire `trigger` ("commit" or "merge") through the real hook in a fixture repo and
    return the environment the stub interpreter recorded. The hook detaches the
    launcher, so this waits for it to log its end before the scratch dir goes."""
    with scratch_dir("daemon-hook-scrub-") as tmp:
        bindir = tmp / "bin"
        bindir.mkdir()
        capture = tmp / "captured.env"
        for name in ("python3", "py"):
            fake = bindir / name
            fake.write_text("#!/bin/bash\n" f'env > "{_to_bash_path(capture)}"\n',
                            encoding="utf-8", newline="\n")
            fake.chmod(0o755)
        env = hermetic_env()
        env["PATH"] = f"{bindir}{os.pathsep}{env.get('PATH', '')}"
        env.update({
            "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_NAME": "fixture", "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
            "GIT_COMMITTER_NAME": "fixture", "GIT_COMMITTER_EMAIL": "fixture@example.invalid",
        })
        _launcher, root = _make_clone(tmp)
        repo = CORE_SCRIPTS.parent.parent  # not PROJECT_ROOT: in this module that is core/
        for rel in HOOK_FILES:
            dest = root / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(repo / rel, dest)
            dest.chmod(0o755)
        daemon_file = root / "mind_api" / "src" / "daemon_code.py"
        daemon_file.parent.mkdir(parents=True)
        daemon_file.write_text("VERSION = 1\n", encoding="utf-8")
        _git(root, env, "init", "-q")
        _git(root, env, "symbolic-ref", "HEAD", "refs/heads/main")
        _git(root, env, "add", "-A")
        _git(root, env, "commit", "-q", "-m", "baseline")

        # The hatch, as in _run_launcher: the fixture clone is a pytest descendant that
        # claims its own shared runtime dir ().
        caller = dict(env, STORAGE_BACKEND="local", STORAGE_S3_BUCKET="fixture-bucket",
                      ENVIRONMENT_ID="fixture-env", MIND_ALLOW_SHARED_DAEMON_FROM_TEST="1",
                      WORLD_PATH="/tmp/some-world", META_PATH="/tmp/some-meta")
        assert "PYTEST_CURRENT_TEST" not in caller, "a pytest parent would scrub on its own trigger"
        hooks = ("-c", "core.hooksPath=core/githooks")
        if trigger == "commit":
            daemon_file.write_text("VERSION = 2\n", encoding="utf-8")
            _git(root, caller, *hooks, "commit", "-q", "-a", "-m", "change the daemon surface")
        else:
            _git(root, env, "checkout", "-q", "-b", "feature")
            daemon_file.write_text("VERSION = 2\n", encoding="utf-8")
            _git(root, env, "commit", "-q", "-a", "-m", "change the daemon surface")
            _git(root, env, "checkout", "-q", "main")
            _git(root, caller, *hooks, "merge", "-q", "--ff-only", "feature")

        spawn_log = root / "mind_api" / "state" / "spawn.log"
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            if spawn_log.exists() and "did not become ready" in spawn_log.read_text(
                    encoding="utf-8", errors="replace"):
                break
            time.sleep(0.25)
        assert capture.exists() and capture.read_text(encoding="utf-8").strip(), (
            f"fake interpreter never ran — the post-{trigger} hook did not reach the launcher's "
            "spawn site, so this case proves nothing (anti-vacuity floor, rb-245)"
        )
        return capture.read_text(encoding="utf-8")


def _assert_hook_scrubbed(captured: str, hook: str) -> None:
    keys = _env_keys(captured)
    assert {"PATH", "WORLD_PATH", "META_PATH"} <= keys, (
        f"[{hook}] the caller's environment never reached the launcher — the scrub "
        "assertion below would be vacuous"
    )
    leaked = keys & STORAGE_KEYS
    assert not leaked, f"[{hook}] the hook handed the shared daemon the caller's storage config: {leaked}"


def test_post_commit_hook_scrubs_the_callers_storage_pin_from_the_shared_daemon():
    _assert_hook_scrubbed(_run_hook("commit"), "post-commit")


def test_post_merge_hook_scrubs_the_callers_storage_pin_from_the_shared_daemon():
    _assert_hook_scrubbed(_run_hook("merge"), "post-merge")


def test_unknown_arg_is_refused_and_the_usage_names_keep_env():
    """A mistyped --keep-env must stop at the argument loop (rc 2), before anything
    is spawned or scrubbed on its behalf."""
    proc = subprocess.run(
        [GIT_BASH, _to_bash_path(START_SH), "--keep-envv"],
        capture_output=True, text=True, timeout=60,
        cwd=str(PROJECT_ROOT), env=hermetic_env(),
    )
    assert proc.returncode == 2, (proc.returncode, proc.stderr[-300:])
    assert "--keep-env" in proc.stderr and "--restart" in proc.stderr, proc.stderr[-300:]
