""" -- a refused carrier push says why, and names the commit in the way.

_ip_push_worker_ref sent git's stderr to /dev/null. A carrier that another writer had advanced was
then rejected at every tick and logged only "push FAILED": on one fleet box a Body's commits sat
unpublished for 27 hours, and neither its live output nor its persisted log named the cause.

These tests pin what the failure lines now carry -- git's own reason, the commit origin's carrier
holds, the remedy, and no force -- in BOTH places the script writes (stderr and the log file inside
.git). Two rejection shapes are covered: "(fetch first)", another writer's commit this clone never
had, and "(non-fast-forward)", a HEAD that was reset below its own pushed carrier. The control is a
failure that is not a rejection (origin unreachable): git's reason must still appear, and no carrier
or merge line may.

Hermetic: a bare-repo "origin" and clones in tmp_path; nothing touches the live tree or a real remote.
"""

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "core" / "scripts" / "iteration-push.sh"

sys.path.insert(0, str(REPO_ROOT / "core" / "scripts"))
from _bash_helpers import BASH  # noqa: E402

AGENT = "testagent"
SID = "testsid-g378-18829-reason"
WREF = f"refs/workers/{AGENT}/{SID}"


def _git(cwd, *args, check=True):
    return subprocess.run(
        ["git", "-C", str(cwd), *args],
        capture_output=True, text=True, check=check,
    )


def _env():
    env = os.environ.copy()
    # guard-955: never let a test inherit own-cloud -- an S3 key is derived from the filename, not
    # the tmp path, so a tmp write would hit the real store.
    env["STORAGE_BACKEND"] = "local"
    env["MIND_AGENT"] = AGENT
    env["MIND_SID"] = SID
    # The persisted copy must land in the clone's own .git, where these tests read it.
    env.pop("ITERATION_PUSH_LOG_FILE", None)
    return env


def _clone(origin, dest):
    subprocess.run(["git", "clone", str(origin), str(dest)], capture_output=True, check=True)
    _git(dest, "config", "user.email", "t@example.com")
    _git(dest, "config", "user.name", "t")
    return dest


def _commit_file(work, rel, text, subject):
    p = work / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    _git(work, "add", rel)
    _git(work, "commit", "-m", subject)
    return _git(work, "rev-parse", "HEAD").stdout.strip()


@pytest.fixture
def clean_clone(tmp_path):
    """A clean clone with one base commit on origin/main, ready for local work."""
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "--bare", "-b", "main", str(origin)],
                   capture_output=True, check=True)
    work = _clone(origin, tmp_path / "work")
    _commit_file(work, "base.txt", "base\n", "base")
    _git(work, "push", "-u", "origin", "main")
    return {"origin": origin, "work": work, "tmp": tmp_path}


def _run_push(work, *extra):
    return subprocess.run(
        [BASH, SCRIPT.as_posix(), "--repo", str(work), "--push-worker-ref",
         "--worker-ref-agent", AGENT, "--worker-ref-sid", SID,
         "--fetch-interval-min", "0", *extra],
        capture_output=True, text=True, env=_env(),
    )


def _wref_on_origin(origin):
    out = _git(origin, "for-each-ref", "--format=%(objectname)", WREF, check=False).stdout.strip()
    return out or None


def _persisted_log(work):
    p = work / ".git" / "iteration-push.log"
    return p.read_text(encoding="utf-8") if p.exists() else ""


def _assert_rejection_is_explained(res, work, origin, foreign, shape):
    err = res.stderr
    assert "push FAILED for " + WREF in err, f"no failure line at all.\n{err}"
    assert "[rejected]" in err and shape in err, (
        f"git's own reason ('[rejected] ... {shape}') is missing from the failure lines.\n{err}")
    assert foreign[:12] in err, (
        f"the commit origin's carrier holds ({foreign[:12]}) is not named.\n{err}")
    assert "Do not force over it" in err and "worker-own-merge.sh start" in err, (
        f"the failure lines carry no remedy.\n{err}")
    # : the remedy is the script's fold, never a hand merge of the slot's commit.
    assert "git merge FETCH_HEAD" not in err, (
        f"the failure lines still send the Body to a hand merge.\n{err}")
    log = _persisted_log(work)
    assert shape in log and foreign[:12] in log, (
        f"the reason reached stderr but not the persisted log, the copy a later reader has.\n{log}")
    # No force: the other writer's commit is still what origin's carrier holds.
    assert _wref_on_origin(origin) == foreign, "origin's carrier was moved off the other writer's commit"


def test_a_carrier_another_writer_advanced_names_the_reason_and_its_commit(clean_clone):
    """THE REGRESSION PIN: rejected '(fetch first)' -- origin's carrier holds a commit this clone never had."""
    origin, work = clean_clone["origin"], clean_clone["work"]
    other = _clone(origin, clean_clone["tmp"] / "other")
    foreign = _commit_file(other, "other.txt", "another writer\n", "another writer's unit")
    _git(other, "push", "origin", f"HEAD:{WREF}")
    _commit_file(work, "mine.txt", "this Body's unit\n", "this Body's unit")

    res = _run_push(work)

    _assert_rejection_is_explained(res, work, origin, foreign, "(fetch first)")


def test_a_head_reset_below_its_own_carrier_names_the_reason_and_its_commit(clean_clone):
    """Rejected '(non-fast-forward)' -- the clone HAS the carrier's commit, but HEAD no longer contains it."""
    origin, work = clean_clone["origin"], clean_clone["work"]
    pushed = _commit_file(work, "first.txt", "first unit\n", "first unit")
    first = _run_push(work)
    assert _wref_on_origin(origin) == pushed, (
        f"setup: the first push did not land.\n{first.stdout}\n{first.stderr}")
    _git(work, "reset", "--hard", "HEAD~1")
    _commit_file(work, "second.txt", "second unit\n", "second unit")

    res = _run_push(work)

    _assert_rejection_is_explained(res, work, origin, pushed, "(non-fast-forward)")


def test_an_unreachable_origin_shows_git_reason_and_no_carrier_lines(clean_clone):
    """CONTROL: a failure that is not a rejection still says why, and claims no carrier tip or merge."""
    work = clean_clone["work"]
    _commit_file(work, "mine.txt", "this Body's unit\n", "this Body's unit")
    _git(work, "remote", "set-url", "origin", str(clean_clone["tmp"] / "no-such-origin.git"))

    res = _run_push(work)
    err = res.stderr

    assert "push FAILED for " + WREF in err, f"no failure line at all.\n{err}"
    reason = [ln for ln in err.splitlines() if "git said:" in ln]
    assert reason and "(nothing)" not in reason[0], f"git's reason is missing.\n{err}"
    assert "Do not force over it" not in err and "FETCH_HEAD" not in err, (
        f"carrier lines printed for a failure that is not a rejection.\n{err}")


@pytest.mark.parametrize("what", ["carrier", "main"])
def test_a_refusal_by_the_pre_push_hook_is_shown_whole(clean_clone, what):
    """: git's last line says only 'failed to push some refs'; the hook's text above it says what to do."""
    work = clean_clone["work"]
    hook = work / ".git" / "hooks" / "pre-push"
    hook.parent.mkdir(parents=True, exist_ok=True)
    hook.write_text("#!/bin/sh\necho '[wip-commit-gate] REFUSED for this push' >&2\n"
                    "echo '    git revert --no-edit abcdef1234' >&2\nexit 1\n", encoding="utf-8")
    hook.chmod(0o755)
    _git(work, "config", "core.hooksPath", str(hook.parent))
    _commit_file(work, "mine.txt", "this Body's unit\n", "this Body's unit")

    res = _run_push(work) if what == "carrier" else subprocess.run(
        [BASH, SCRIPT.as_posix(), "--repo", str(work), "--min-commits", "1", "--fetch-interval-min", "0"],
        capture_output=True, text=True, env=_env())

    for text in (res.stderr, _persisted_log(work)):
        assert "[wip-commit-gate] REFUSED for this push" in text and "git revert --no-edit abcdef1234" in text, text


def test_every_push_failure_that_logs_only_gits_last_line_shows_the_hooks_text_too():
    lines = SCRIPT.read_text(encoding="utf-8").splitlines()
    sites = [(i, m.group(1)) for i, line in enumerate(lines)
             for m in [re.search(r"""push(?:-race recovery)? FAILED .*printf '%s' "\$(\w+)" \| tail -n 1""", line)] if m]
    assert len(sites) >= 4, sites  # the probe finds them at all
    assert [i + 1 for i, var in sites if lines[i + 1].strip() != f'_ip_log_hook_refusal "${var}"'] == []
