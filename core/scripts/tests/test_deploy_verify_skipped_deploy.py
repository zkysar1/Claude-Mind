"""deploy-verify.sh reports a skipped deploy as deploy_skipped, not ok ().

WHY THIS EXISTS. A GitHub Actions run whose deploy STEP was skipped concludes
`success`, identically to a run that deployed (guard-4038). deploy-verify.sh --
guard-119's canonical post-push probe -- classified on the RUN conclusion only,
so it returned {"status":"ok"} exit 0 for a sha whose CI deploy never ran.
Measured 2026-09-14 on a live Lambda repo: run 32117015446 skipped 'Configure AWS
credentials', 'Deploy to AWS Lambda' and 'Verify deployment' (the credential gate
found no keys), emitted the notice 'Deploy SKIPPED -- AWS_ACCESS_KEY_ID /
AWS_SECRET_ACCESS_KEY are not set on this repo.', concluded success, and the
probe said ok for its sha. The function was current only because an out-of-band
session updated it six minutes after the skipped run (LastModified
2026-08-18T08:40:12Z), not because CI deployed it (g-318-159's filing note).

THE CONTRACT these tests pin (g-318-159; the rule is the script header's
DEPLOY_SKIPPED paragraph):
  * a green PUSH run that did not deploy -> status deploy_skipped, exit 2, with
    the signal that fired in skipped_deploys[];
  * a green PUSH run that DID deploy -> still status ok, exit 0 -- including
    when it holds an unrelated skipped step named like the trap
    'Report deploy skipped' (the step that RAN-or-not is not a deploy step);
  * a failed run -> still status failed, exit 1;
  * a deploy gated on the default branch is skipped BY DESIGN elsewhere, so the
    STRUCTURAL signals do not fire off the default branch;
  * a jobs listing that cannot be read is "cannot tell" -> unverified exit 2,
    never a quiet ok.

POSITIVE CONTROL (measured 2026-11-01, g-318-159): against the pre-fix script 7
tests FAIL and 5 PASS; against the fix all 12 pass. The 7 are every deploy_skipped
arm plus both cannot-tell arms (the pre-fix script answers ok to all of them); the
5 are the clear arms, which must hold on both. Re-run it by pointing the suite
at the pre-fix copy:
    git show <pre-fix-commit>:core/scripts/deploy-verify.sh > <dir>/deploy-verify.sh
    (copy _python_launcher.sh, _repo_slug.sh, _paths.sh beside it)
    DEPLOY_VERIFY_SCRIPT=<dir>/deploy-verify.sh pytest <this file>
MUTATION CONTROLS (same date, each applied to a copy of the fix): loosening the
step rule to match any 'deploy' substring fails 2 tests; dropping the
default-branch gate fails 1; admitting non-push events fails 1; dropping the
annotation signal fails 2; turning a jobs-read error into a clean result fails 2.
The gh stub serves canned JSON from a fixture dir, so no assertion touches the
network and the GitHub half is fully determined by the fixture.
"""
import json
import os
import subprocess
from pathlib import Path

import pytest

from _bash_helpers import BASH

REPO_ROOT = Path(__file__).resolve().parents[2].parent
SCRIPT = Path(os.environ.get("DEPLOY_VERIFY_SCRIPT")
              or (REPO_ROOT / "core" / "scripts" / "deploy-verify.sh"))

SHA = "a" * 40
# A workflow file whose `on:` is push, base64'd -- the push-capability helper
# parses this to decide the repo can produce a deploy run.
WORKFLOW_YAML_B64 = "b246IHB1c2gKam9iczoge30K"  # "on: push\njobs: {}\n"

GH_STUB = r"""#!/usr/bin/env bash
# gh stand-in for deploy-verify.sh: serves canned JSON from $FIX, 404s otherwise.
path=""
q=""
prev=""
for a in "$@"; do
    case "$prev" in -q) q="$a" ;; esac
    case "$a" in repos/*) [ -z "$path" ] && path="$a" ;; esac
    prev="$a"
done
echo "$path" >> "$FIX/calls.log"
serve() {
    if [ -f "$FIX/$1" ]; then cat "$FIX/$1"; exit 0; fi
    echo "gh: Not Found (HTTP 404)" >&2
    exit 1
}
case "$path" in
    */actions/workflows*)
        case "$q" in
            *length*) echo 1 ;;
            *) echo ".github/workflows/deploy.yml" ;;
        esac ;;
    */contents/*)
        printf '{"encoding":"base64","content":"%s"}\n' "WORKFLOW_B64" ;;
    */actions/runs/*/jobs*)
        id="${path#*/actions/runs/}"; id="${id%%/*}"; serve "jobs-$id.json" ;;
    */check-runs/*/annotations*)
        id="${path#*/check-runs/}"; id="${id%%/*}"; serve "ann-$id.json" ;;
    */actions/runs*)
        serve "runs.json" ;;
    */commits/*)
        echo "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa" ;;
    repos/*/*)
        serve "repo.json" ;;
    *)
        echo "{}" ;;
esac
"""

RUN_ID = 777
JOB_ID = 9001


def _run_doc(conclusion="success", event="push", branch="main", name="Deploy to Lambda"):
    return {"workflow_runs": [{
        "id": RUN_ID, "name": name, "status": "completed", "conclusion": conclusion,
        "html_url": "https://example.invalid/runs/%d" % RUN_ID, "event": event,
        "head_branch": branch}]}


def _jobs_doc(steps, job_name="Build and Deploy Lambda", job_conclusion="success"):
    return {"jobs": [{
        "id": JOB_ID, "name": job_name, "conclusion": job_conclusion,
        "steps": [{"name": n, "conclusion": c} for n, c in steps]}]}


# The step list of a  deploy job whose credential gate found no keys, and
# the same job when the deploy RAN. Both hold unrelated skipped steps, and the
# executed one holds 'Report deploy skipped' skipped -- a name that contains
# 'deploy' and 'skipped' yet is NOT a skipped deploy.
STEPS_DEPLOY_SKIPPED = [
    ("Set up job", "success"), ("Detect deploy credentials", "success"),
    ("Configure AWS credentials", "skipped"), ("Run tests", "success"),
    ("Deploy to AWS Lambda", "skipped"), ("Verify deployment", "skipped"),
    ("Report deploy skipped", "success"), ("Send error alert on failure", "skipped"),
]
STEPS_DEPLOY_RAN = [
    ("Set up job", "success"), ("Detect deploy credentials", "success"),
    ("Configure AWS credentials", "success"), ("Run tests", "success"),
    ("Deploy to AWS Lambda", "success"), ("Verify deployment", "success"),
    ("Report deploy skipped", "skipped"), ("Send error alert on failure", "skipped"),
]
NOTICE_DEPLOY_SKIPPED = [
    {"annotation_level": "notice",
     "message": "Deploy SKIPPED -- AWS_ACCESS_KEY_ID / AWS_SECRET_ACCESS_KEY are not set on this repo."},
    {"annotation_level": "warning",
     "message": "AWS_ACCESS_KEY_ID is not set -- tests and packaging will run; deploy is skipped."},
]
NOTICE_RUNNER_NOISE = [
    {"annotation_level": "notice",
     "message": "The ubuntu-latest label will migrate to a newer image. See the runner-images notice."},
]


@pytest.fixture()
def rig(tmp_path):
    """A git repo, a fixture dir and a gh stub; returns run(...) -> (rc, payload, err, calls)."""
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "remote", "add", "origin",
                    "https://github.com/acme/widget-service.git"], cwd=repo, check=True)
    (repo / "f.txt").write_text("x", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "-c", "user.email=t@e.invalid", "-c", "user.name=t",
                    "commit", "-qm", "init"], cwd=repo, check=True)

    fix = tmp_path / "fix"
    fix.mkdir()
    gh = tmp_path / "gh-stub.sh"
    gh.write_text(GH_STUB.replace("WORKFLOW_B64", WORKFLOW_YAML_B64), encoding="utf-8")
    gh.chmod(0o755)

    def run(runs, jobs=None, annotations=None, repo_doc=None, timeout_mins="1"):
        (fix / "runs.json").write_text(json.dumps(runs), encoding="utf-8")
        (fix / "repo.json").write_text(
            json.dumps(repo_doc if repo_doc is not None else {"default_branch": "main"}),
            encoding="utf-8")
        if jobs is not None:
            (fix / ("jobs-%d.json" % RUN_ID)).write_text(json.dumps(jobs), encoding="utf-8")
        if annotations is not None:
            (fix / ("ann-%d.json" % JOB_ID)).write_text(json.dumps(annotations), encoding="utf-8")
        env = dict(os.environ)
        env.update({"GH_BIN": str(gh), "FIX": str(fix), "STORAGE_BACKEND": "local",
                    "WORLD_DIR": str(tmp_path / "no-world")})
        proc = subprocess.run(
            [BASH, SCRIPT.as_posix(), "--dir", repo.as_posix(), "--repo", "acme/widget-service",
             "--sha", SHA, "--timeout-mins", timeout_mins, "--poll-secs", "1", "--grace-secs", "1"],
            capture_output=True, text=True, env=env, timeout=180)
        lines = [l for l in proc.stdout.splitlines() if l.strip().startswith("{")]
        payload = json.loads(lines[-1]) if lines else {}
        calls = (fix / "calls.log").read_text(encoding="utf-8") if (fix / "calls.log").exists() else ""
        return proc.returncode, payload, proc.stderr, calls

    return run


# ── the arm that must CHANGE: a green push run that did not deploy ─────────────

def test_skipped_deploy_with_notice_is_deploy_skipped(rig):
    rc, payload, err, _ = rig(_run_doc(), _jobs_doc(STEPS_DEPLOY_SKIPPED), NOTICE_DEPLOY_SKIPPED)
    assert payload.get("status") == "deploy_skipped", payload
    assert rc == 2
    found = payload["skipped_deploys"]
    assert len(found) == 1 and found[0]["signal"] == "annotation"
    # The notice is the producer's own statement and carries the CAUSE.
    assert "AWS_ACCESS_KEY_ID" in found[0]["detail"]
    assert found[0]["run_id"] == RUN_ID and found[0]["job"] == "Build and Deploy Lambda"
    # CI is green, so this must not read as a CI failure: the runs payload keeps
    # the real conclusion and the status string is not 'failed'.
    assert payload["runs"][0]["conclusion"] == "success"
    assert "deploy_skipped" in err and "NOT deployed" in err


def test_silent_skip_on_default_branch_is_step_skipped(rig):
    # No annotation at all: the structural signal must still catch the skipped step.
    rc, payload, _, _ = rig(_run_doc(), _jobs_doc(STEPS_DEPLOY_SKIPPED), [])
    assert (rc, payload.get("status")) == (2, "deploy_skipped"), payload
    assert payload["skipped_deploys"][0]["signal"] == "step-skipped"
    assert payload["skipped_deploys"][0]["step"] == "Deploy to AWS Lambda"


def test_skipped_deploy_job_on_default_branch_is_job_skipped(rig):
    jobs = _jobs_doc([("Set up job", "skipped"), ("Run deploy script", "skipped")],
                     job_name="deploy", job_conclusion="skipped")
    rc, payload, _, _ = rig(_run_doc(), jobs, [])
    assert (rc, payload.get("status")) == (2, "deploy_skipped"), payload
    assert payload["skipped_deploys"][0]["signal"] == "job-skipped"


def test_whole_run_skipped_deploy_workflow_is_run_skipped(rig):
    jobs = _jobs_doc([("Set up job", "skipped")], job_name="build", job_conclusion="skipped")
    rc, payload, _, _ = rig(_run_doc(conclusion="skipped"), jobs, [])
    assert (rc, payload.get("status")) == (2, "deploy_skipped"), payload
    assert payload["skipped_deploys"][0]["signal"] == "run-skipped"


# ── the arm that must NOT change: clear verdicts ───────────────────────────────

def test_executed_deploy_is_still_ok(rig):
    rc, payload, err, _ = rig(_run_doc(), _jobs_doc(STEPS_DEPLOY_RAN), NOTICE_RUNNER_NOISE)
    assert (rc, payload.get("status")) == (0, "ok"), payload
    assert "skipped_deploys" not in payload
    assert "SKIPPED" not in err


def test_skipped_step_with_deploy_in_its_name_is_not_a_skipped_deploy(rig):
    # 'Report deploy skipped' concluding skipped means the deploy RAN. A rule that
    # matched any skipped step containing 'deploy' would flag every healthy repo.
    steps = [("Deploy to AWS Lambda", "success"), ("Report deploy skipped", "skipped")]
    rc, payload, _, _ = rig(_run_doc(), _jobs_doc(steps), [])
    assert (rc, payload.get("status")) == (0, "ok"), payload


def test_failed_run_is_still_failed_and_reads_no_jobs(rig):
    rc, payload, _, calls = rig(_run_doc(conclusion="failure"), None, None)
    assert (rc, payload.get("status")) == (1, "failed"), payload
    assert "/jobs" not in calls          # a failure needs no deploy-step read


def test_structural_signals_do_not_fire_off_the_default_branch(rig):
    # A deploy gated on the default branch is skipped BY DESIGN on a feature
    # branch; flagging it would turn every branch push into deploy_skipped.
    rc, payload, _, _ = rig(_run_doc(branch="feature/x"), _jobs_doc(STEPS_DEPLOY_SKIPPED), [])
    assert (rc, payload.get("status")) == (0, "ok"), payload


def test_explicit_notice_fires_off_the_default_branch(rig):
    # The notice is the producer saying "Deploy SKIPPED" -- explicit, not by design.
    rc, payload, _, _ = rig(_run_doc(branch="feature/x"), _jobs_doc(STEPS_DEPLOY_SKIPPED),
                            NOTICE_DEPLOY_SKIPPED)
    assert (rc, payload.get("status")) == (2, "deploy_skipped"), payload
    assert payload["skipped_deploys"][0]["signal"] == "annotation"


def test_pull_request_runs_are_not_examined(rig):
    rc, payload, _, calls = rig(_run_doc(event="pull_request"), _jobs_doc(STEPS_DEPLOY_SKIPPED),
                                NOTICE_DEPLOY_SKIPPED)
    assert (rc, payload.get("status")) == (0, "ok"), payload
    assert "/jobs" not in calls


# ── cannot tell is never ok ────────────────────────────────────────────────────

def test_unreadable_jobs_listing_is_unverified_not_ok(rig):
    # No jobs fixture -> the stub 404s the jobs call. --timeout-mins 0 makes the
    # first read-error the deadline, so this does not wait out the retry window.
    rc, payload, _, _ = rig(_run_doc(), None, None, timeout_mins="0")
    assert payload.get("status") == "unverified", payload
    assert rc == 2
    assert "could not be read" in payload["detail"]


def test_unreadable_repo_doc_is_unverified_not_ok(rig):
    # The default branch gates the structural signals; not knowing it is "cannot
    # tell" too. A body of the wrong shape is an error, not 'no default branch'.
    rc, payload, _, _ = rig(_run_doc(), _jobs_doc(STEPS_DEPLOY_RAN), [], repo_doc="not json",
                            timeout_mins="0")
    assert payload.get("status") == "unverified", payload
    assert rc == 2
