"""An option whose value was forgotten is refused; it never takes the next option as its value.

THE DEFECT. `--dry-run` right behind an option that wants a value was read as that value, and the
call then did for real what it was asked to show, with exit status 0 (measured 2026-12-24 with
made-up repositories, vaults and files):

    iteration-push.sh ... --min-commits --dry-run              pushed to origin
    iteration-commit.sh ... --message --dry-run                committed
    cross-world-inject-goal.sh ... --reason --dry-run          wrote the goal into the other world
    cross-world-post.sh ... --reason --dry-run                 did the same
    provision-from-vault.sh --also --dry-run                   wrote the credentials file
    provision-github-from-vault.sh --agent --dry-run           went on to register a key for "--dry-run"
    cold-snapshot-target-provision.sh --bucket --dry-run       made "--dry-run" the archive's bucket
    clock-install.sh --uninstall --box --dry-run               took the clock's line away

Each case runs the real script in a sandbox of its own: once as it should be called (it acts, so a
refusal proves something), then with the value forgotten: refused, and no file in the sandbox has
changed. worker-ref-consume.sh had the same defect; its cases are in test_worker_ref_drain_hold.py.
"""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_clock as clock_kit  # noqa: E402
import test_cross_world_target_resolution as peer_kit  # noqa: E402
import test_iteration_commit_oversize_filter as commit_kit  # noqa: E402
import test_provision_github_from_vault as github_kit  # noqa: E402
from _runtime_bash import bash_cmd  # noqa: E402
from test_clock import world  # noqa: E402,F401  (a fixture)
from test_iteration_push_unknown_arg_refused import ahead_clone  # noqa: E402,F401  (a fixture)

ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = ROOT / "core" / "scripts"


def _bash(script, *args, cwd=ROOT, **env):
    full = {k: v for k, v in os.environ.items() if k not in ("VAULT_KEY_PREFIX", "VAULT_SSH_USER", "OUT", "REPO_ROOT")}
    full.update(STORAGE_BACKEND="local", MIND_AGENT="alpha", **env)
    return subprocess.run(bash_cmd(SCRIPTS / script, *args), capture_output=True, text=True, env=full, cwd=str(cwd),
                          timeout=120)


def _push(tmp_path, request):
    work = request.getfixturevalue("ahead_clone")["work"]
    return lambda *extra: _bash("iteration-push.sh", "--repo", str(work), "--min-commits", "1",
                                "--fetch-interval-min", "0", *extra, MIND_SID="testsid-0000")


def _commit(tmp_path, request):
    repo, shim = commit_kit._setup_repo(tmp_path), commit_kit._shim(tmp_path)
    commit_kit._write(repo, "core/scripts/new.txt", 10)
    return lambda *extra: commit_kit._run_commit(shim, repo, *extra)


def _peer(script, *args):
    def build(tmp_path, request):
        peer, _ = peer_kit._peer_with_target_aspiration(tmp_path)
        target = peer_kit._inject_args()[:2]    # --target and the kit's own name for that peer
        return lambda *extra: peer_kit._run(script, *target, *args, "--reason", "r", "--shared", *extra,
                                            env_extra=peer_kit._live_env(peer))
    return build


def _vault(tmp_path, request):
    ssh, vault, key = tmp_path / "ssh", tmp_path / "vault", tmp_path / "bootstrap.pem"
    vault.write_text("EXAMPLE_MIND_AWS_ACCESS_KEY_ID=PLACEHOLDER\n", encoding="utf-8")
    ssh.write_bytes(f'#!/usr/bin/env bash\ncat "{vault.as_posix()}"\n'.encode())  # never CRLF: bash reads it
    ssh.chmod(0o755)
    key.touch()
    return lambda *extra: _bash("provision-from-vault.sh", "--out", (tmp_path / "env").as_posix(), *extra,
                                cwd=tmp_path, VAULT_SSH_BIN=ssh.as_posix(), BOOTSTRAP_KEY_PATH=key.as_posix(),
                                VAULT_SSH_HOST="stub.invalid", VAULT_REMOTE_PATH="/stub", ENVIRONMENT_ID="example-mind",
                                MIND_AGENTS_ROOT=tmp_path.as_posix())


def _github(tmp_path, request):
    if not shutil.which("ssh-keygen"):
        pytest.skip("needs ssh-keygen")
    vault = f"{github_kit.VAULT_KEY}={github_kit.DUMMY_TOKEN}\n"
    github_kit._run(tmp_path, vault_body=vault, extra_args=("--help",))    # its files exist before the comparison
    return lambda *extra: github_kit._run(tmp_path, vault_body=vault, mock_state=tmp_path / "keys.json",
                                          extra_args=extra)[0]


def _cold(tmp_path, request):
    env_file = tmp_path / "env.local"
    env_file.write_text("STORAGE_BACKEND=own-cloud\nSTORAGE_S3_BUCKET=example\nMIND_AWS_ACCESS_KEY_ID=PLACEHOLDER\n"
                        "MIND_AWS_SECRET_ACCESS_KEY=PLACEHOLDER\n", encoding="utf-8")
    return lambda *extra: _bash("cold-snapshot-target-provision.sh", "--no-verify", "--env-file", env_file.as_posix(),
                                *extra)


def _clock(tmp_path, request):
    env = clock_kit.shim_env(request.getfixturevalue("world"), tmp_path)
    (tmp_path / "crontab.txt").write_text("0 1 * * * true # core-clock:" + ROOT.as_posix() + "\n", encoding="utf-8")
    return lambda *extra: clock_kit.script("clock-install.sh", env, "--uninstall", *extra)


# script -> (its sandbox, its usage error's exit code, the options that take a value)
CASES = {
    "iteration-push.sh": (_push, 2, ["--repo", "--branch", "--min-commits", "--max-age-min", "--fetch-interval-min",
                                     "--worker-ref-agent", "--worker-ref-sid"]),
    "iteration-commit.sh": (_commit, 1, ["--goal-id", "--title", "--outcome", "--repo", "--type", "--message",
                                         "--trailer", "--override-stash-overlap", "--session-sid"]),
    "cross-world-inject-goal.sh": (_peer(peer_kit.INJECT, "--title", "Test: probe", "--description", "d"), 1,
                                   ["--target", "--title", "--description", "--priority", "--category", "--reason",
                                    "--target-aspiration"]),
    "cross-world-post.sh": (_peer(peer_kit.POST, "--inject-goal", '{"title": "probe", "priority": "LOW"}'), 1,
                            ["--target", "--channel", "--reason", "--type", "--tags", "--inject-goal"]),
    "provision-from-vault.sh": (_vault, 2, ["--out", "--append-key", "--also"]),
    "provision-github-from-vault.sh": (_github, 2, ["--agent"]),
    "cold-snapshot-target-provision.sh": (_cold, 2, ["--bucket", "--env-file"]),
    "clock-install.sh": (_clock, 2, ["--agent", "--box"]),
}


def _files(root):
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


@pytest.mark.parametrize("script", CASES)
def test_the_same_call_with_its_values_acts(tmp_path, request, script):
    run = CASES[script][0](tmp_path, request)
    before = _files(tmp_path)
    r = run()
    assert r.returncode == 0, r.stdout + r.stderr
    assert _files(tmp_path) != before, "the sandbox shows nothing, so the refusals below prove nothing"


@pytest.mark.parametrize("script,option", [(s, o) for s, (_, _, options) in CASES.items() for o in options])
def test_a_forgotten_value_is_refused_and_changes_nothing(tmp_path, request, script, option):
    build, usage_error, _ = CASES[script]
    run = build(tmp_path, request)
    before = _files(tmp_path)
    r = run(option, "--dry-run")
    assert r.returncode == usage_error and option in r.stderr, (r.returncode, r.stdout, r.stderr)
    assert _files(tmp_path) == before


@pytest.mark.parametrize("text", ["- first\n- second", "--dry-run wrote nothing"])
def test_text_that_only_starts_with_a_dash_is_still_a_value(tmp_path, request, text):
    """Goal titles and descriptions reach these two from other scripts; only ONE word that starts with -- is an option."""
    r = CASES["cross-world-inject-goal.sh"][0](tmp_path / "peer", request)("--description", text)
    assert r.returncode == 0, r.stderr
    (tmp_path / "commit").mkdir()
    r = _commit(tmp_path / "commit", request)("--message", text)
    assert r.returncode == 0, r.stderr
    assert text in commit_kit._git(tmp_path / "commit" / "repo", "log", "-1", "--format=%B").stdout
