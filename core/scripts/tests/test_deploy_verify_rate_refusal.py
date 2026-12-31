"""deploy-verify.sh says when a REST refusal ends, and never calls it a failed build ().

On 2026-12-25 the login's 5,000 REST calls an hour were used up after 19 minutes (msg-20261225-070904-bravo-1264). The script
then answered "runs API error until timeout" after asking again and again, each refused call counted. Now a refusal ends the
run at once: status unverified, refused rest_rate_limit, retry_after. The gh stub serves canned answers, so nothing here
reaches the network. A path named in refuse.txt is refused the way the host refuses it: with -i the status line, headers and
body, without -i the body on stdout, the reason on stderr and rc 1.
"""
import json
import os
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import pytest

from _bash_helpers import BASH

REPO_ROOT = Path(__file__).resolve().parents[2].parent
SCRIPT = Path(os.environ.get("DEPLOY_VERIFY_SCRIPT") or (REPO_ROOT / "core" / "scripts" / "deploy-verify.sh"))
SHA = "a" * 40
RESET = 1798352687  # an epoch the fake headers name

GH_STUB = r"""#!/usr/bin/env bash
path=""; q=""; prev=""; hdr=0
for a in "$@"; do
    case "$prev" in -q) q="$a" ;; esac
    case "$a" in repos/*) [ -z "$path" ] && path="$a" ;; -i) hdr=1 ;; esac
    prev="$a"
done
echo "$hdr $path" >> "$FIX/calls.log"
kind=""
case "$path" in
    */actions/workflows*) kind=workflows ;;
    */actions/runs/*/jobs*) kind=jobs ;;
    */check-runs/*) kind=annotations ;;
    */actions/runs*) kind=runs ;;
    */commits/*) kind=commit ;;
    */contents/*) kind=contents ;;
    *) kind=repo ;;
esac
line=$(grep -E "^$kind " "$FIX/refuse.txt" 2>/dev/null | head -1)
if [ -n "$line" ]; then
    set -- $line; mode="$2"; times="$3"
    n=$(grep -c -F -x "$hdr $path" "$FIX/calls.log")
    if [ "$times" = "always" ] || { [ "$hdr" = 0 ] && [ "$n" -le "$times" ]; }; then
        body='{"message":"API rate limit exceeded for user ID 1.","status":"403"}'
        head="x-ratelimit-remaining: 0
x-ratelimit-reset: RESET_EPOCH"
        if [ "$mode" = secondary ]; then
            body='{"message":"You have exceeded a secondary rate limit.","status":"403"}'
            head="retry-after: 60"
        elif [ "$mode" = forbidden ]; then
            body='{"message":"Resource not accessible by integration","status":"403"}'
            head="x-ratelimit-remaining: 4000"
        fi
        if [ "$hdr" = 1 ]; then printf 'HTTP/2.0 403 Forbidden\n%s\n\n%s\n' "$head" "$body"
        else echo "$body"; fi
        echo "gh: API rate limit exceeded for user ID 1. (HTTP 403)" >&2
        exit 1
    fi
fi
case "$kind" in
    workflows) case "$q" in *length*) echo 1 ;; *) echo ".github/workflows/deploy.yml" ;; esac ;;
    contents) printf '{"encoding":"base64","content":"%s"}\n' "b246IHB1c2gKam9iczoge30K" ;;
    jobs) echo '{"jobs": []}' ;;
    runs) cat "$FIX/runs.json" ;;
    commit) echo "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa" ;;
    repo) echo '{"default_branch": "main"}' ;;
    *) echo "{}" ;;
esac
""".replace("RESET_EPOCH", str(RESET))


@pytest.fixture()
def rig(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "remote", "add", "origin", "https://github.com/acme/widget-service.git"], cwd=repo, check=True)
    fix = tmp_path / "fix"
    fix.mkdir()
    (fix / "runs.json").write_text(json.dumps({"workflow_runs": [{
        "id": 777, "name": "Tests", "status": "completed", "conclusion": "success",
        "html_url": "https://example.invalid/runs/777", "event": "push", "head_branch": "main"}]}), encoding="utf-8")
    gh = tmp_path / "gh-stub.sh"
    gh.write_text(GH_STUB, encoding="utf-8")
    gh.chmod(0o755)

    def run(refuse, sha=SHA):
        (fix / "refuse.txt").write_text(refuse, encoding="utf-8")
        env = dict(os.environ)
        env.update({"GH_BIN": str(gh), "FIX": str(fix), "STORAGE_BACKEND": "local", "WORLD_DIR": str(tmp_path / "no-world")})
        proc = subprocess.run(
            [BASH, SCRIPT.as_posix(), "--dir", repo.as_posix(), "--repo", "acme/widget-service", "--sha", sha,
             "--timeout-mins", "1", "--poll-secs", "1", "--grace-secs", "1"],
            capture_output=True, text=True, env=env, timeout=180)
        lines = [l for l in proc.stdout.splitlines() if l.strip().startswith("{")]
        payload = json.loads(lines[-1]) if lines else {}
        calls = (fix / "calls.log").read_text(encoding="utf-8").splitlines()
        return proc.returncode, payload, proc.stderr, calls

    return run


def _iso(epoch):
    return datetime.fromtimestamp(epoch, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _is_refusal(rc, payload):
    assert payload.get("status") == "unverified", payload
    assert payload.get("refused") == "rest_rate_limit", payload
    assert rc == 2, (rc, payload)


@pytest.mark.parametrize("kind", ["workflows", "runs"])
def test_a_used_up_count_ends_at_once_with_the_reset_time(rig, kind):
    rc, payload, err, calls = rig(f"{kind} primary always\n")
    _is_refusal(rc, payload)
    assert payload["retry_after"] == _iso(RESET)
    assert "NOT a build result" in payload["detail"]
    mine = [c for c in calls if f"/actions/{kind}" in c]
    assert len(mine) == 2, calls   # the call that failed and the one look at its headers, then no polling on


def test_a_refused_short_sha_lookup_is_a_refusal_not_a_lookup_failure(rig):
    rc, payload, _, _ = rig("commit primary always\n", sha="abc1234")
    _is_refusal(rc, payload)
    assert payload["retry_after"] == _iso(RESET)


def test_a_refused_jobs_read_after_a_green_run_is_a_refusal(rig):
    rc, payload, _, _ = rig("jobs primary always\n")
    _is_refusal(rc, payload)


def test_a_secondary_limit_reports_the_retry_after_it_named(rig):
    before = datetime.now(timezone.utc).timestamp()
    rc, payload, _, _ = rig("runs secondary always\n")
    _is_refusal(rc, payload)
    end = datetime.strptime(payload["retry_after"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()
    assert before + 55 <= end <= datetime.now(timezone.utc).timestamp() + 61


def test_an_answered_header_look_goes_on_polling(rig):
    rc, payload, _, calls = rig("runs primary 1\n")   # only the first plain runs call is refused
    assert payload.get("status") == "ok", payload
    assert rc == 0
    assert any(c.startswith("1 ") and "/actions/runs" in c for c in calls)


def test_a_403_that_is_not_a_rate_limit_is_not_called_one(rig):
    rc, payload, _, _ = rig("workflows forbidden always\n")
    assert payload.get("status") == "unverified" and "refused" not in payload, payload
    assert rc == 2
