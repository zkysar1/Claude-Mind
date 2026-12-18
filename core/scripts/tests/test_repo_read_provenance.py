"""Whole-resource git and gh reads reach the provenance manifest ().

The Q4 provenance sampler reported decorative-citation on files and pull requests that a
session had genuinely read through git or gh in Bash, because the manifest could see only
curl, wget and the web tools (five independent PR reviews, 2026-11-23 to 2026-12-01).

TWO KINDS OF TEST, following test_bash_fetch_provenance.py. The POSITIVES pin the new
records. The CONTROLS carry the weight: the effect of this change is that findings STOP
appearing, which is indistinguishable from a broken check unless something that must NOT
flip is asserted beside it (guard-4166), and a recorder that over-records launders a
fabricated citation (guard-1901). Every control below is a way a read can be partial,
failed or merely mentioned, and the end-to-end half shows a source nobody read still fails.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path

import pytest

TESTS_DIR = Path(__file__).resolve().parent
SCRIPTS = TESTS_DIR.parent
PROJECT_ROOT = SCRIPTS.parent.parent
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(TESTS_DIR))

import _fetch_provenance_extract as fpe  # noqa: E402
import context_reads as cr  # noqa: E402
import q4_provenance_sample as q4  # noqa: E402
from _bash_helpers import BASH  # noqa: E402
from _fetch_provenance_extract import extract  # noqa: E402
from ground_truth_citation import analyze  # noqa: E402

BLOB = "git show 7c7cd67:lib/widget.ts"


def _bash(command, stdout="content\n", cwd="/work/widgets", **resp):
    response = {"stdout": stdout, "stderr": "", "interrupted": False}
    response.update(resp)
    return {"tool_name": "Bash", "session_id": "sid-test", "cwd": cwd,
            "tool_input": {"command": command}, "tool_response": response}


def _repo(payload):
    _sid, recs = extract(payload)
    return [v for k, v in recs if k == "repo"]


# ─── positives ───────────────────────────────────────────────────────────────

def test_a_git_show_of_a_blob_is_recorded_as_rev_colon_path():
    assert _repo(_bash(BLOB)) == ["7c7cd67:lib/widget.ts"]


@pytest.mark.parametrize("command,expected", [
    ("git -C /srv/widgets show origin/main:docs/guide.md", "origin/main:docs/guide.md"),
    ("git --no-pager show HEAD:lib/widget.ts", "HEAD:lib/widget.ts"),
    ("git cat-file -p HEAD:README.md", "HEAD:README.md"),
    ("git cat-file blob abc123:src/a.py", "abc123:src/a.py"),
    ("git show HEAD:lib/widget.ts 2>&1", "HEAD:lib/widget.ts"),
    ("git show HEAD:lib/widget.ts 2>/dev/null", "HEAD:lib/widget.ts"),
    ("GIT_PAGER=cat git show HEAD:lib/widget.ts", "HEAD:lib/widget.ts"),
    ("git fetch origin && git show origin/dev:lib/a.ts", "origin/dev:lib/a.ts"),
])
def test_the_whole_blob_forms_are_recorded(command, expected):
    assert _repo(_bash(command)) == [expected]


def test_a_pull_request_read_with_an_explicit_repo_is_recorded():
    pr = "https://github.com/acme/widgets/pull/602"
    assert _repo(_bash("gh pr view 602 --repo acme/widgets")) == [pr]
    assert _repo(_bash("gh pr checks 602 -R acme/widgets")) == [pr]
    assert _repo(_bash("gh issue view 7 --repo=acme/widgets")) == [
        "https://github.com/acme/widgets/issues/7"]


def test_a_pull_request_url_argument_is_recorded_without_query_or_fragment():
    got = _repo(_bash("gh pr view https://github.com/acme/widgets/pull/602#issuecomment-9"))
    assert got == ["https://github.com/acme/widgets/pull/602"]


def test_a_bare_number_resolves_against_the_payload_cwd(monkeypatch):
    seen = []
    monkeypatch.setattr(fpe, "_origin_repo", lambda cwd: seen.append(cwd) or "acme/widgets")
    assert _repo(_bash("gh pr checks 602", cwd="/work/widgets")) == [
        "https://github.com/acme/widgets/pull/602"]
    assert seen == ["/work/widgets"]


def test_gh_pr_create_records_the_url_it_printed():
    out = ("Creating pull request for feature into main in acme/widgets\n\n"
           "https://github.com/acme/widgets/pull/603\n")
    assert _repo(_bash("gh pr create --title t --body b", stdout=out)) == [
        "https://github.com/acme/widgets/pull/603"]


def test_a_gh_api_contents_read_records_the_endpoint_the_path_and_the_ref():
    got = _repo(_bash("gh api repos/acme/widgets/contents/lib/data.ts?ref=abc123"))
    assert got == ["https://api.github.com/repos/acme/widgets/contents/lib/data.ts",
                   "acme/widgets/lib/data.ts", "abc123:lib/data.ts"]


def test_a_gh_api_ref_given_as_a_field_is_read_only_with_an_explicit_get():
    base = "gh api repos/acme/widgets/contents/lib/data.ts"
    assert "abc123:lib/data.ts" in _repo(_bash(base.replace("api ", "api -X GET ") + " -f ref=abc123"))
    assert "abc123:lib/data.ts" in _repo(_bash(base + " --method=GET -F ref=abc123"))
    assert _repo(_bash(base + " -f ref=abc123")) == [], "a field with no method is a POST"


def test_a_gh_api_raw_content_read_with_a_header_is_recorded():
    cmd = 'gh api -H "Accept: application/vnd.github.raw" repos/acme/widgets/contents/lib/data.ts?ref=abc'
    assert _repo(_bash(cmd)) == ["https://api.github.com/repos/acme/widgets/contents/lib/data.ts",
                                 "acme/widgets/lib/data.ts", "abc:lib/data.ts"]


def test_attached_short_flags_are_read_as_their_flag():
    assert _repo(_bash("gh pr view 602 -Racme/widgets")) == ["https://github.com/acme/widgets/pull/602"]
    assert _repo(_bash("gh api -XGET repos/acme/widgets/contents/lib/data.ts"))
    assert _repo(_bash("gh api -XPOST repos/acme/widgets/issues/9/comments")) == []
    assert _repo(_bash("gh api -XDELETE repos/acme/widgets/issues/comments/1")) == []


def test_gh_api_pull_and_issue_endpoints_record_the_pull_request_url():
    pr = "https://github.com/acme/widgets/pull/9"
    assert pr in _repo(_bash("gh api /repos/acme/widgets/pulls/9/comments"))
    got = _repo(_bash("gh api repos/acme/widgets/issues/9/comments"))
    assert pr in got and "https://github.com/acme/widgets/issues/9" in got
    assert "https://github.com/acme/widgets/commit/abc123" in _repo(
        _bash("gh api repos/acme/widgets/commits/abc123"))


def test_a_command_with_both_a_curl_and_a_git_show_records_both():
    recs = extract(_bash("curl -s https://api.example.test/x && " + BLOB))[1]
    assert ("url", "https://api.example.test/x") in recs
    assert ("repo", "7c7cd67:lib/widget.ts") in recs


def test_the_same_resource_read_twice_in_one_call_is_recorded_once():
    cmd = "gh pr view 602 --repo acme/widgets && gh pr diff 602 --repo acme/widgets"
    assert _repo(_bash(cmd)) == ["https://github.com/acme/widgets/pull/602"]


def test_result_cap_bounds_the_records_one_call_can_add(monkeypatch):
    monkeypatch.setenv("RESULT_CAP", "2")
    assert len(_repo(_bash("gh api repos/acme/widgets/issues/9/comments"))) == 2


# ─── controls: a read that is partial, failed or merely mentioned ────────────

@pytest.mark.parametrize("command", [
    "git show HEAD:lib/widget.ts | head -20",
    "git show HEAD:lib/widget.ts | cat",
    "git show HEAD:lib/widget.ts > /tmp/out.txt",
    "git show HEAD:lib/widget.ts >> /tmp/out.txt",
    "git show HEAD:lib/widget.ts &",
    "cat <<EOF\nx\nEOF\ngit show HEAD:lib/widget.ts",
    "gh api repos/acme/widgets/contents/lib/data.ts | head",
    "gh pr view 602 --repo acme/widgets | head -5",
])
def test_a_filtered_or_redirected_read_records_nothing(command):
    assert _repo(_bash(command)) == []


@pytest.mark.parametrize("command", [
    "git show HEAD",
    "git show abc123 -- lib/widget.ts",
    "git show --stat HEAD:lib/widget.ts",
    "git show -- HEAD:lib/widget.ts",
    "git diff HEAD~1 -- lib/widget.ts",
    "git log -p -1 -- lib/widget.ts",
    "git ls-tree HEAD lib/",
    "git show HEAD:lib/",
    "git show HEAD:$TARGET",
    "git show HEAD:lib/*.ts",
    "git show HEAD:lib/widget.ts --stat",
    "git show HEAD:lib/widget.ts HEAD:lib/other.ts",
    "git cat-file -s HEAD:lib/widget.ts",
    "git cat-file -t HEAD:lib/widget.ts",
    "git cat-file -e HEAD:lib/widget.ts",
])
def test_a_command_that_does_not_print_one_whole_blob_records_nothing(command):
    assert _repo(_bash(command)) == []


@pytest.mark.parametrize("command", [
    'echo "git show HEAD:lib/widget.ts"',
    "grep -n 'gh pr view 5 --repo acme/widgets' notes.md",
    "printf 'gh api repos/acme/widgets/contents/lib/data.ts'",
    "cat docs/git-show-notes.md",
])
def test_a_mere_mention_records_nothing(command):
    assert _repo(_bash(command)) == []


def test_a_read_that_did_not_deliver_a_whole_successful_output_records_nothing():
    assert _repo(_bash(BLOB)) == ["7c7cd67:lib/widget.ts"], "the positive this control pairs with"
    assert _repo(_bash(BLOB, stdout="")) == []
    assert _repo(_bash(BLOB, stdout="fatal: path 'lib/widget.ts' does not exist in '7c7cd67'\n")) == []
    assert _repo(_bash(BLOB, stderr="fatal: bad object 7c7cd67\n")) == []
    assert _repo(_bash(BLOB, interrupted=True)) == []
    assert _repo(_bash(BLOB, stdout="x" * 30000)) == []
    no_response = _bash(BLOB)
    del no_response["tool_response"]
    assert _repo(no_response) == []
    assert _repo(_bash("gh api repos/acme/widgets/contents/x.ts",
                       stdout='{"message": "Not Found"}')) == []


@pytest.mark.parametrize("command", [
    "gh pr list --repo acme/widgets",
    "gh pr view --repo acme/widgets",
    "gh pr view some-branch --repo acme/widgets",
    "gh auth status",
    "gh api graphql -f query=x",
    "gh api user",
    "gh api repos/{owner}/{repo}/contents/x.ts",
])
def test_a_gh_command_that_names_no_whole_resource_records_nothing(command):
    assert _repo(_bash(command)) == []


@pytest.mark.parametrize("verb", ["merge", "comment", "review", "edit", "close", "reopen", "ready"])
def test_a_gh_verb_that_only_prints_a_confirmation_is_not_a_read(verb):
    assert _repo(_bash("gh pr view 602 --repo acme/widgets")), "the positive this control pairs with"
    assert _repo(_bash("gh pr %s 602 --repo acme/widgets" % verb, stdout="done\n")) == []
    assert _repo(_bash("gh issue %s 7 --repo acme/widgets" % verb, stdout="done\n")) == []


@pytest.mark.parametrize("flags", [
    "--web", "-w", "--json number", "--json title --jq .title", "-q .title", "--template x",
    "--jq .title",
])
def test_a_gh_read_that_projects_or_opens_a_browser_records_nothing(flags):
    assert _repo(_bash("gh pr view 602 --repo acme/widgets")), "the positive this control pairs with"
    assert _repo(_bash("gh pr view 602 --repo acme/widgets " + flags, stdout="602\n")) == []
    assert _repo(_bash("gh issue view 7 --repo acme/widgets " + flags, stdout="7\n")) == []


def test_a_name_only_diff_is_a_projection():
    assert _repo(_bash("gh pr diff 602 --repo acme/widgets")), "the positive this control pairs with"
    assert _repo(_bash("gh pr diff 602 --repo acme/widgets --name-only", stdout="a.ts\n")) == []


@pytest.mark.parametrize("command", [
    "gh api repos/acme/widgets/issues/9/comments -f body=hello",
    "gh api repos/acme/widgets/issues/9/comments -F body=hello",
    "gh api -X POST repos/acme/widgets/issues/9/comments -f body=hello",
    "gh api --method PATCH repos/acme/widgets/pulls/9 -f title=t",
    "gh api --method=PUT repos/acme/widgets/pulls/9/merge",
    "gh api repos/acme/widgets/pulls/9/comments --input payload.json",
    "gh api repos/acme/widgets/contents/lib/data.ts --hostname ghe.example.test",
    "gh api repos/acme/widgets/contents/lib/data.ts --silent",
])
def test_a_gh_api_write_or_unnameable_host_records_nothing(command):
    assert _repo(_bash("gh api repos/acme/widgets/contents/lib/data.ts")), "the paired positive"
    assert _repo(_bash(command, stdout='{"id": 1}\n')) == []


@pytest.mark.parametrize("command", [
    "GH_REPO=other/thing gh pr view 602",
    "export GH_REPO=other/thing; gh pr view 602",
    "GH_HOST=ghe.example.test gh pr view 602",
])
def test_a_bare_number_beside_gh_repo_or_host_is_not_resolved_against_origin(command, monkeypatch):
    monkeypatch.setattr(fpe, "_origin_repo", lambda cwd: "acme/widgets")
    assert _repo(_bash("gh pr view 602")) == ["https://github.com/acme/widgets/pull/602"], "paired positive"
    assert _repo(_bash(command)) == []


def test_a_directory_listing_is_not_a_read_of_the_files_under_it():
    rows = json.dumps([{"name": "data.ts", "path": "lib/data.ts", "type": "file"},
                       {"name": "sub", "path": "lib/sub", "type": "dir"}])
    got = _repo(_bash("gh api repos/acme/widgets/contents/lib", stdout=rows))
    assert got == ["https://api.github.com/repos/acme/widgets/contents/lib"], "only the endpoint itself"
    one = json.dumps({"name": "data.ts", "path": "lib/data.ts", "type": "file", "content": "eA=="})
    assert "acme/widgets/lib/data.ts" in _repo(
        _bash("gh api repos/acme/widgets/contents/lib/data.ts", stdout=one))
    tree = "tree HEAD:lib\n\ndata.ts\nsub/\n"
    assert _repo(_bash("git show HEAD:lib", stdout=tree)) == []
    assert _repo(_bash("git show HEAD:lib/data.ts", stdout="export const x = 1\n")) == [
        "HEAD:lib/data.ts"]


def test_a_response_that_says_it_was_cut_or_spilled_to_a_file_records_nothing():
    assert _repo(_bash(BLOB)) == ["7c7cd67:lib/widget.ts"], "the positive this control pairs with"
    assert _repo(_bash(BLOB, persistedOutputPath="/tmp/out.txt")) == []
    assert _repo(_bash(BLOB, truncated=True)) == []
    assert _repo(_bash(BLOB, persistedOutputPath="")) == ["7c7cd67:lib/widget.ts"], \
        "an empty marker is not a signal"


def test_a_cd_in_the_command_makes_a_bare_number_unresolvable(monkeypatch):
    monkeypatch.setattr(fpe, "_origin_repo",
                        lambda cwd: pytest.fail("the payload cwd is not where gh ran"))
    assert _repo(_bash("cd /elsewhere && gh pr checks 602")) == []


def test_a_bare_number_in_a_directory_with_no_github_origin_records_nothing(monkeypatch):
    monkeypatch.setattr(fpe, "_origin_repo", lambda cwd: None)
    assert _repo(_bash("gh pr checks 602")) == []


def test_origin_repo_parses_the_remote_forms_and_survives_a_failed_git(tmp_path):
    assert fpe._origin_repo(str(tmp_path / "no-such-dir")) is None
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    assert fpe._origin_repo(str(tmp_path)) is None, "no origin remote"
    for url in ("https://github.com/acme/widgets.git", "git@github.com:acme/widgets.git",
                "https://github.com/acme/widgets"):
        subprocess.run(["git", "-C", str(tmp_path), "remote", "remove", "origin"],
                       capture_output=True)
        subprocess.run(["git", "-C", str(tmp_path), "remote", "add", "origin", url], check=True)
        assert fpe._origin_repo(str(tmp_path)) == "acme/widgets", url


# ─── a `#` is a comment only where the shell says so ────────────────────────

def test_a_hash_inside_a_word_is_part_of_the_word():
    assert _repo(_bash("git show 7c7cd67:docs/a#b.md")) == ["7c7cd67:docs/a#b.md"]
    assert _repo(_bash("git show 7c7cd67:docs/a.md && git show 7c7cd67:docs/b#c.md")) == [
        "7c7cd67:docs/a.md", "7c7cd67:docs/b#c.md"]


def test_a_pull_request_url_with_a_fragment_is_recorded_without_it():
    pr = "https://github.com/acme/widgets/pull/12"
    assert _repo(_bash("gh pr view " + pr + "#issuecomment-345")) == [pr]
    assert _repo(_bash("gh pr view " + pr + "?tab=files#diff-1")) == [pr]


@pytest.mark.parametrize("command", [
    "git show 7c7cd67:docs/a#b.md | head -3",
    "gh pr view https://github.com/acme/widgets/pull/12#frag | head -2",
    "git show 7c7cd67:docs/a#b.md > /tmp/out",
])
def test_a_hash_inside_a_word_does_not_hide_the_pipe_or_redirect_after_it(command):
    assert _repo(_bash("git show 7c7cd67:docs/a#b.md")) == ["7c7cd67:docs/a#b.md"], "paired positive"
    assert _repo(_bash(command)) == []


def test_a_comment_after_code_records_nothing_because_it_can_hide_a_second_command():
    assert _repo(_bash("git show 7c7cd67:a.md # && git show 7c7cd67:b.md")) == [], \
        "the shell runs only the first, so recording the second would invent a read"
    assert _repo(_bash(BLOB + " # the widget")) == []


def test_a_whole_line_comment_above_a_read_does_not_stop_it_recording():
    assert _repo(_bash("# the widget, whole\n" + BLOB)) == ["7c7cd67:lib/widget.ts"]
    assert _repo(_bash("# don't quote me\n" + BLOB)) == ["7c7cd67:lib/widget.ts"], \
        "an apostrophe in a comment must not read as an unclosed quote"


# ─── the new kind must not count as a consultation of the stores ─────────────

def test_a_repo_entry_is_provenance_but_not_a_deliberate_retrieval(monkeypatch):
    assert "repo" in cr.PROVENANCE_KINDS
    assert "repo" not in cr.DELIBERATE_RETRIEVAL_KINDS
    monkeypatch.setattr(cr, "read_provenance", lambda scope, session_id=None: [
        ("repo", "ts", "7c7cd67:lib/widget.ts"), ("repo", "ts", "acme/widgets/lib/data.ts"),
        ("url", "ts", "https://api.example.test/x")])
    assert cr.count_deliberate_retrievals(None) == 1, "only the url is a consultation"


# ─── end to end: the real hook, then Q4 ──────────────────────────────────────

AGENT = "_repo_read_provenance_test_throwaway_agent_"
SID = "repo-read-sid-001"


@contextmanager
def _throwaway_agent():
    agent_dir = PROJECT_ROOT / "agents" / AGENT
    try:
        (agent_dir / "session").mkdir(parents=True, exist_ok=True)
        (agent_dir / "local-paths.conf").write_text("WORLD_PATH=\nMETA_PATH=\n", encoding="utf-8",
                                                    newline="")
        env = dict(os.environ)
        env["MIND_AGENT"] = AGENT
        env.pop("MIND_SID", None)
        yield env
    finally:
        if agent_dir.name == AGENT and agent_dir.is_dir():
            shutil.rmtree(agent_dir, ignore_errors=True)


def _hook(payload, env):
    payload = dict(payload, session_id=SID)
    r = subprocess.run([BASH, "core/scripts/context-reads-record-bash-fetch.sh"],
                       input=json.dumps(payload), capture_output=True, text=True, env=env,
                       timeout=60, cwd=str(PROJECT_ROOT))
    return r.returncode, r.stderr


def _manifest():
    mf = PROJECT_ROOT / "agents" / AGENT / "session" / "context-reads.txt"
    if not mf.exists():
        return []
    return [ln.strip() for ln in mf.read_text(encoding="utf-8").splitlines() if ln.strip()]


def test_the_real_hook_writes_a_repo_entry_for_a_whole_git_blob():
    with _throwaway_agent() as env:
        rc, err = _hook(_bash(BLOB), env)
        assert rc == 0, err
        assert any(ln.startswith("#prov:repo|") and ln.endswith("|7c7cd67:lib/widget.ts")
                   for ln in _manifest()), _manifest()


def test_the_real_hook_records_nothing_for_a_piped_read_a_mention_or_a_plain_command():
    with _throwaway_agent() as env:
        for command in (BLOB + " | head -5", 'echo "' + BLOB + '"', "ls -la core/scripts"):
            rc, err = _hook(_bash(command), env)
            assert rc == 0, err
        assert [ln for ln in _manifest() if ln.startswith("#prov:")] == []


def _findings(tmp_path, monkeypatch, payloads, text):
    """Q4's own predicate over what the extractor recorded for these payloads."""
    values = [v for p in payloads for k, v in extract(p)[1]]
    stub = tmp_path / "stub"
    stub.mkdir(exist_ok=True)
    (stub / "context-reads.py").write_text(
        "def read_provenance(session_id=None):\n    return %r\n"
        "def read_tracker(session_id=None):\n    return set()\n"
        % ([("repo", "ts", v) for v in values],), encoding="utf-8")
    monkeypatch.setattr("q4_provenance_sample.SCRIPTS", stub)
    pred = q4.retrieved_predicate("sid")
    assert pred is not None
    return [f.kind for f in analyze(text, retrieved=pred)]


CLAIM = "Acme Corporation reported revenue of 4.2 billion in 2024,\nper %s.\n"


def test_a_file_the_session_read_through_git_show_no_longer_reads_decorative(tmp_path, monkeypatch):
    got = _findings(tmp_path, monkeypatch, [_bash(BLOB)], CLAIM % "lib/widget.ts")
    assert got == []


def test_a_file_the_session_never_read_still_reads_decorative(tmp_path, monkeypatch):
    """THE load-bearing control. Without it this recorder certifies invention (guard-1901)."""
    got = _findings(tmp_path, monkeypatch, [_bash(BLOB)], CLAIM % "lib/other.ts")
    assert got == ["decorative-citation"]


def test_a_file_only_read_through_a_pipe_still_reads_decorative(tmp_path, monkeypatch):
    # An unrelated fetch keeps the manifest non-empty: an EMPTY manifest makes Q4 skip the
    # check (guard-1760), which would pass this control for the wrong reason.
    payloads = [_bash(BLOB + " | head -5"), _bash("curl -s https://api.example.test/x")]
    got = _findings(tmp_path, monkeypatch, payloads, CLAIM % "lib/widget.ts")
    assert got == ["decorative-citation"]


def test_a_gh_api_file_read_matches_an_owner_repo_path_citation(tmp_path, monkeypatch):
    payload = _bash("gh api repos/acme/widgets/contents/lib/data.ts?ref=abc123")
    assert _findings(tmp_path, monkeypatch, [payload], CLAIM % "acme/widgets/lib/data.ts") == []
    assert _findings(tmp_path, monkeypatch, [payload], CLAIM % "lib/data.ts") == []
    assert _findings(tmp_path, monkeypatch, [payload], CLAIM % "acme/widgets/lib/nope.ts") == [
        "decorative-citation"]


def test_a_pull_request_the_session_read_through_gh_no_longer_reads_decorative(tmp_path,
                                                                              monkeypatch):
    payload = _bash("gh pr view 602 --repo acme/widgets")
    cited = CLAIM % "https://github.com/acme/widgets/pull/602"
    assert _findings(tmp_path, monkeypatch, [payload], cited) == []
    never = CLAIM % "https://github.com/acme/widgets/pull/603"
    assert _findings(tmp_path, monkeypatch, [payload], never) == ["decorative-citation"]


# ─── the agent-facing check answers a path, exactly ──────────────────────────

def _check(query, env):
    r = subprocess.run([BASH, "core/scripts/provenance-check.sh", "--session-id", SID, query],
                       capture_output=True, text=True, env=env, timeout=60, cwd=str(PROJECT_ROOT))
    return r.returncode, r.stdout


def test_provenance_check_answers_a_bare_path_from_a_git_read_and_nothing_looser():
    with _throwaway_agent() as env:
        assert _hook(_bash(BLOB), env)[0] == 0
        rc, out = _check("lib/widget.ts", env)
        assert rc == 0 and "RETRIEVED\trepo" in out, out
        assert _check("./lib/widget.ts", env)[0] == 0
        assert _check("7c7cd67:lib/widget.ts", env)[0] == 0, "the recorded value itself"
        for miss in ("lib/other.ts", "widget.ts", "lib/widget", "lib/widget.tsx",
                     "7c7cd68:lib/other.ts", "7c7cd67"):
            assert _check(miss, env)[0] == 1, miss


def test_provenance_check_answers_a_gh_read_with_no_ref_by_its_path():
    """Without a ref only the owner/name/path value carries the path, so it is the one under test."""
    with _throwaway_agent() as env:
        assert _hook(_bash("gh api repos/acme/widgets/contents/lib/data.ts"), env)[0] == 0
        assert _check("lib/data.ts", env)[0] == 0
        assert _check("widgets/lib/data.ts", env)[0] == 1
        assert _check("acme/widgets/lib/data.ts", env)[0] == 0, "the recorded value itself"


def test_provenance_check_answers_a_gh_contents_read_by_its_path_but_not_by_its_owner_alone():
    cmd = 'gh api -H "Accept: application/vnd.github.raw" repos/acme/widgets/contents/lib/data.ts?ref=abc'
    with _throwaway_agent() as env:
        assert _hook(_bash(cmd), env)[0] == 0
        assert _check("lib/data.ts", env)[0] == 0
        assert _check("acme/widgets/lib/data.ts", env)[0] == 0
        assert _check("https://api.github.com/repos/acme/widgets/contents/lib/data.ts", env)[0] == 0
        for miss in ("data.ts", "acme", "acme/widgets", "widgets/lib/data.ts"):
            assert _check(miss, env)[0] == 1, miss


def test_provenance_check_gives_a_bare_path_lane_to_repo_entries_only():
    """A search query or a url that merely contains a colon is not a path read."""
    with _throwaway_agent() as env:
        for kind, value in (("search", "note:lib/widget.ts"), ("retrieval", "topic:lib/widget.ts"),
                            ("url", "https://example.test/lib/widget.ts")):
            r = subprocess.run([sys.executable, "core/scripts/context-reads.py", "record-prov",
                                "--session-id", SID, "--kind", kind, value],
                               capture_output=True, text=True, env=env, timeout=60,
                               cwd=str(PROJECT_ROOT))
            assert r.returncode == 0, r.stderr
        assert _check("note:lib/widget.ts", env)[0] == 0, "the recorded value itself still answers"
        assert _check("lib/widget.ts", env)[0] == 1, "no repo entry names this path"
        assert _hook(_bash(BLOB), env)[0] == 0
        assert _check("lib/widget.ts", env)[0] == 0
