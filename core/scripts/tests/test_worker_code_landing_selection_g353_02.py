""": the worker code-landing gate selects only what its unit authored.

The first close on a box that had pulled the gate (g-306-705) was refused with
"cherry-pick ... is a merge but no -m option was given" for a unit that changed no
code. Three defects sat behind it, each pinned below against a throwaway git repo:

  1. _goal_record passed flags that aspirations-query.sh refuses (g-115-4733), so the
     claim time was never read and the ledger window was the whole ledger.
  2. A merge commit was selected; git cannot cherry-pick one without -m.
  3. A commit naming ANOTHER goal was attributed by ledger overlap alone, and a commit
     the target already carried stopped the pick as a conflict.

WCLG_GATE_UNDER_TEST points the same tests at another copy of the gate: pointed at the
copy from before g-353-02 they fail (the mutation proof, guard-1475).

g-378-18588 closes the two ways left to hand a close commits it never wrote: a claim time
that cannot be read opened the whole ledger, and a ledger row counted whoever wrote it. The
record is now also read through the REAL aspirations-query.sh (only its daemon transport is
a stub), so the gate cannot drift from the wrapper's flags unseen, as it did before g-353-02.
"""
import importlib.util
import json
import os
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))

GATE_PATH = Path(os.environ.get("WCLG_GATE_UNDER_TEST") or SCRIPTS / "worker-code-landing-gate.py")


def _load_gate():
    spec = importlib.util.spec_from_file_location("wclg_under_test", GATE_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


gate = _load_gate()

_ENV = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid",
            GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.invalid",
            GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_SYSTEM=os.devnull)
_WHEN = datetime(2026, 12, 14, 3, 20)
_CLAIM = datetime(2026, 12, 14, 3, 19)
_SID = "unit-sid"
_PEER = "peer-sid"


def git(repo, *args, check=True):
    p = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, env=_ENV)
    if check and p.returncode != 0:
        raise AssertionError(f"git {' '.join(args)} failed rc={p.returncode}: {p.stderr or p.stdout}")
    return p.stdout.strip()


def commit_file(repo, rel, text, msg):
    path = Path(repo) / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    git(repo, "add", rel)
    git(repo, "commit", "-q", "-m", msg)
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "repo"
    r.mkdir()
    git(r, "init", "-q", ".")
    git(r, "symbolic-ref", "HEAD", "refs/heads/main")
    commit_file(r, "core/base.py", "base\n", "base")
    git(r, "branch", "target")
    git(r, "checkout", "-q", "-b", "work")
    return r


def _hand_resolved_merge(repo):
    """work edits core/x.py, target edits it differently; merge and resolve by hand, so the
    merge commit's own diff lists core/x.py (as the pull's merge listed a script a unit
    also edited). Returns (the work commit, the merge commit)."""
    w1 = commit_file(repo, "core/x.py", "work\n", "work edit")
    git(repo, "checkout", "-q", "target")
    commit_file(repo, "core/x.py", "target\n", "target edit")
    git(repo, "checkout", "-q", "work")
    p = subprocess.run(["git", "-C", str(repo), "merge", "target"], capture_output=True,
                       text=True, env=_ENV)
    assert p.returncode != 0, "the fixture needs a conflicting merge"
    (Path(repo) / "core/x.py").write_text("both\n", encoding="utf-8")
    git(repo, "add", "core/x.py")
    git(repo, "commit", "-q", "--no-edit")
    merge = git(repo, "rev-parse", "HEAD")
    assert len(git(repo, "rev-list", "--parents", "-n", "1", merge).split()) == 3
    return w1, merge


def _detached_worktree(repo, tmp_path, ref):
    wt = tmp_path / "wt"
    git(repo, "worktree", "add", "-q", "--detach", str(wt), ref)
    return wt


def test_merge_commit_is_never_selected(repo):
    w1, merge = _hand_resolved_merge(repo)
    ledger = [("core/x.py", _WHEN)]
    shas, why = gate._select_unit_commits(str(repo), "target", "g-222-22", ledger, _CLAIM)
    assert merge not in shas, why
    assert shas == [w1], why


def test_commit_naming_another_goal_is_not_attributed_by_ledger_overlap(repo):
    commit_file(repo, "core/a.py", "a\n", "feat(g-111-11): another goal's work")
    own = commit_file(repo, "core/b.py", "b\n", "fix(g-222-22): this goal's work")
    bare = commit_file(repo, "core/c.py", "c\n", "chore: no goal id")
    ledger = [(f, _WHEN) for f in ("core/a.py", "core/b.py", "core/c.py")]
    shas, why = gate._select_unit_commits(str(repo), "target", "g-222-22", ledger, _CLAIM)
    assert shas == [own, bare], why


def test_goal_record_uses_the_query_flags_the_script_accepts(tmp_path, monkeypatch):
    stub = tmp_path / "core" / "scripts" / "aspirations-query.sh"
    stub.parent.mkdir(parents=True)
    stub.write_text(
        "#!/usr/bin/env bash\n"
        'if [ "$1" = "--goal-field" ] && [ "$2" = "id" ] && [ "$4" = "--full" ]; then\n'
        "  cat <<'JSON'\n"
        '[{"id": "g-222-22", "source": "agent", "claimed_at": "2026-12-14T01:00:00"},\n'
        ' {"id": "g-222-22", "source": "world", "claimed_at": "2026-12-14T03:19:18"}]\n'
        "JSON\n"
        "  exit 0\n"
        "fi\n"
        'echo "unknown option $1 - refusing" >&2\n'
        "exit 2\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    rec = gate._goal_record("g-222-22", "world")
    assert rec is not None, "the store query refused the gate's flags"
    assert rec["claimed_at"] == "2026-12-14T03:19:18"


def test_commit_the_target_already_carries_is_skipped_not_a_conflict(repo, tmp_path):
    git(repo, "checkout", "-q", "target")
    commit_file(repo, "core/z.py", "z\n", "landed copy")
    git(repo, "checkout", "-q", "work")
    local = commit_file(repo, "core/z.py", "z\n", "local original")  # same patch, other SHA
    wt = _detached_worktree(repo, tmp_path, "target")
    verdict, detail, tip = gate._land_commits(str(repo), str(wt), "target", [local])
    assert verdict == gate.NOOP, detail
    assert tip is None
    assert git(wt, "rev-parse", "-q", "--verify", "CHERRY_PICK_HEAD", check=False) == ""


def test_a_new_commit_still_lands_beside_one_the_target_already_carries(repo, tmp_path):
    git(repo, "checkout", "-q", "target")
    commit_file(repo, "core/z.py", "z\n", "landed copy")
    git(repo, "checkout", "-q", "work")
    old = commit_file(repo, "core/z.py", "z\n", "local original")
    new = commit_file(repo, "core/n.py", "n\n", "fresh work")
    wt = _detached_worktree(repo, tmp_path, "target")
    verdict, detail, tip = gate._land_commits(str(repo), str(wt), "target", [old, new])
    assert verdict == gate.LANDED, detail
    assert git(wt, "show", "HEAD:core/n.py") == "n"
    assert old[:10] in detail


def test_a_real_conflict_is_still_a_conflict(repo, tmp_path):
    git(repo, "checkout", "-q", "target")
    commit_file(repo, "core/x.py", "target\n", "target edit")
    git(repo, "checkout", "-q", "work")
    local = commit_file(repo, "core/x.py", "work\n", "work edit")
    wt = _detached_worktree(repo, tmp_path, "target")
    verdict, detail, tip = gate._land_commits(str(repo), str(wt), "target", [local])
    assert verdict == gate.CONFLICT, detail
    assert git(wt, "rev-parse", "-q", "--verify", "CHERRY_PICK_HEAD", check=False) == ""


def test_a_conflicted_pick_whose_patch_is_already_on_target_is_a_noop(repo, tmp_path):
    """: a landed unit's originals stay ahead of the target by SHA for good, so a
    later close selects them again; the pick can then CONFLICT on drifted context even
    though the target already carries the same patch under another SHA. The gate must
    read that as NOOP (the patch is carried), not a refusal. The fixture makes the pick
    conflict for real: the target's copy of the file has an extra line ABOVE the hunk, so
    the pick's context no longer matches — but the changed lines are identical, so
    git cherry (patch-id, context-blind) says the patch is carried."""
    git(repo, "checkout", "-q", "target")
    commit_file(repo, "core/z.py", "line1\nline2\nline3\n", "target base")
    git(repo, "checkout", "-q", "work")
    commit_file(repo, "core/z.py", "line1\nline2\nline3\n", "work base")  # same base
    git(repo, "checkout", "-q", "work")
    local = commit_file(repo, "core/z.py", "line1\nX\nline3\n", "local original")
    # Target makes the SAME change (same patch-id) plus context drift above the hunk.
    git(repo, "checkout", "-q", "target")
    commit_file(repo, "core/z.py", "line0\nline1\nX\nline3\n", "landed variant")
    git(repo, "checkout", "-q", "work")
    wt = _detached_worktree(repo, tmp_path, "target")
    verdict, detail, tip = gate._land_commits(str(repo), str(wt), "target", [local])
    assert verdict == gate.NOOP, detail
    assert tip is None
    assert local[:10] in detail  # reported as already on target, not as a conflict


def test_dry_run_selects_only_the_units_own_commit(repo, tmp_path):
    _hand_resolved_merge(repo)
    commit_file(repo, "core/a.py", "a\n", "feat(g-111-11): another goal's work")
    own = commit_file(repo, "core/b.py", "b\n", "fix(g-222-22): this goal's work")
    ledger = tmp_path / "ledger.jsonl"
    ledger.write_text("".join(json.dumps({"file": f, "edit_ts": "2026-12-14T03:20:00", "sid": _SID}) + "\n"
                              for f in ("core/x.py", "core/a.py", "core/b.py")), encoding="utf-8")
    p = subprocess.run(
        [sys.executable, str(GATE_PATH), "--goal", "g-222-22", "--source", "world",
         "--repo", str(repo), "--target-ref", "target", "--ledger", str(ledger),
         "--sid", _SID, "--claim-ts", "2026-12-14T03:19:00",
         "--no-fetch", "--dry-run", "--json"],
        capture_output=True, text=True, cwd=str(tmp_path),
        env=dict(_ENV, PYTHONPATH=str(SCRIPTS)))
    assert p.returncode == 0, p.stderr or p.stdout
    out = json.loads(p.stdout.strip().splitlines()[-1])
    assert out["verdict"] == "NOOP" and out["dry_run"] is True
    assert out["commits"][-1] == own
    assert len(out["commits"]) == 2, out["reason"]  # the work commit that edits core/x.py, and own


# ── : what a close may be handed ─────────────────────────────────────────────────

# Stand-in for core/scripts/_runtime.sh: exactly what aspirations-query.sh calls. rt_call logs its
# arguments and prints the body the test chose, so the REAL wrapper parses the gate's flags and
# no daemon is reached (the pattern of test_aspirations_query_field_hint.py).
_STUB_RUNTIME = """#!/usr/bin/env bash
rt_url_encode() { printf '%s' "$1"; }
rt_call() {
    echo "$*" >> "$AQ_STUB_LOG"
    printf '%s' "$AQ_STUB_BODY"
}
rt_try_autospawn() { return 1; }
rt_no_daemon_error() { echo "stub rt_no_daemon_error: $1" >&2; exit 1; }
"""


def _query_root(tmp_path):
    """A throwaway project root holding the real aspirations-query.sh and its flag guard."""
    scripts = tmp_path / "qroot" / "core" / "scripts"
    scripts.mkdir(parents=True)
    for name in ("aspirations-query.sh", "_argv_strict.sh"):
        shutil.copy(SCRIPTS / name, scripts / name)
    # newline: a CRLF stub would break a bash run on a Windows checkout.
    with open(scripts / "_runtime.sh", "w", encoding="utf-8", newline="\n") as fh:
        fh.write(_STUB_RUNTIME)
    return tmp_path / "qroot"


def _record(**fields):
    return dict({"id": "g-222-22", "source": "world", "status": "in-progress"}, **fields)


def _ledger_file(tmp_path, rows):
    path = tmp_path / "ledger.jsonl"
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    return path


def _row(file, sid=_SID):
    return {"file": file, "edit_ts": "2026-12-14T03:20:00", "sid": sid, "goal_id": ""}


def _dry_run(cwd, repo, ledger, *extra, body=None, log=None):
    """The gate as iteration-close.sh runs it, dry, from cwd. A body is what the stubbed daemon
    answers the record query with; without one, cwd holds no query wrapper at all."""
    env = dict(_ENV, PYTHONPATH=str(SCRIPTS))
    if body is not None:
        env.update(AQ_STUB_BODY=json.dumps(body), AQ_STUB_LOG=str(log))
    p = subprocess.run(
        [sys.executable, str(GATE_PATH), "--goal", "g-222-22", "--source", "world",
         "--repo", str(repo), "--target-ref", "target", "--ledger", str(ledger),
         "--sid", _SID, "--no-fetch", "--dry-run", "--json", *extra],
        capture_output=True, text=True, cwd=str(cwd), env=env)
    assert p.returncode == 0, p.stderr or p.stdout
    return json.loads(p.stdout.strip().splitlines()[-1])


def test_goal_record_is_read_through_the_real_query_wrapper(tmp_path, monkeypatch):
    root = _query_root(tmp_path)
    log = tmp_path / "rt.log"
    monkeypatch.setenv("AQ_STUB_BODY", json.dumps([_record(claimed_at="2026-12-14T03:19:18")]))
    monkeypatch.setenv("AQ_STUB_LOG", str(log))
    monkeypatch.setenv("STORAGE_BACKEND", "local")
    monkeypatch.chdir(root)
    rec = gate._goal_record("g-222-22", "world")
    assert rec is not None, "the real query wrapper refused the gate's flags"
    assert rec["claimed_at"] == "2026-12-14T03:19:18"
    sent = log.read_text(encoding="utf-8")
    assert "goal_field_name=id" in sent and "goal_field_value=g-222-22" in sent, sent
    assert "full=true" in sent, sent


def test_goal_record_skips_the_superseded_pointer(tmp_path, monkeypatch):
    root = _query_root(tmp_path)
    body = [_record(status="superseded", started="2026-11-01T00:00:00"),
            _record(started="2026-11-01T00:00:00", claimed_at="2026-12-14T03:19:18")]
    monkeypatch.setenv("AQ_STUB_BODY", json.dumps(body))
    monkeypatch.setenv("AQ_STUB_LOG", str(tmp_path / "rt.log"))
    monkeypatch.setenv("STORAGE_BACKEND", "local")
    monkeypatch.chdir(root)
    rec = gate._goal_record("g-222-22", "world")
    assert rec is not None and rec["claimed_at"] == "2026-12-14T03:19:18", rec


def test_a_close_with_no_readable_claim_time_attributes_nothing(repo, tmp_path):
    bare = [commit_file(repo, f"core/f{i}.py", "x", "chore: no goal id") for i in range(3)]
    ledger = _ledger_file(tmp_path, [_row(f"core/f{i}.py") for i in range(3)])
    # tmp_path holds no core/scripts/aspirations-query.sh, so the record cannot be read.
    out = _dry_run(tmp_path, repo, ledger)
    assert out["commits"] == [], out["reason"]
    assert "claim time" in out["reason"], out["reason"]
    # The control: the same repo and ledger with a claim time attribute all three, so the
    # empty answer above is the missing claim time and nothing else.
    out = _dry_run(tmp_path, repo, ledger, "--claim-ts", "2026-12-14T03:19:00")
    assert out["commits"] == bare, out["reason"]


def test_a_record_with_only_started_gives_no_claim_time(repo, tmp_path):
    commit_file(repo, "core/b.py", "b", "chore: no goal id")
    ledger = _ledger_file(tmp_path, [_row("core/b.py")])
    root, log = _query_root(tmp_path), tmp_path / "rt.log"
    out = _dry_run(root, repo, ledger, body=[_record(started="2026-12-14T03:00:00")], log=log)
    assert out["commits"] == [], out["reason"]
    assert "claim time" in out["reason"], out["reason"]
    # The control: the same record with claimed_at, read through the same wrapper.
    out = _dry_run(root, repo, ledger, body=[_record(started="2026-12-14T03:00:00",
                                                     claimed_at="2026-12-14T03:19:00")], log=log)
    assert len(out["commits"]) == 1, out["reason"]


def test_selection_without_a_claim_time_attributes_nothing_by_ledger(repo):
    own = commit_file(repo, "core/b.py", "b", "chore: no goal id")
    rows = [("core/b.py", _WHEN)]
    # The control: with a claim time the same row attributes the same commit, so the empty
    # selection below comes from the missing claim time and not from rows that select nothing.
    shas, why = gate._select_unit_commits(str(repo), "target", "g-222-22", rows, _CLAIM)
    assert shas == [own], why
    shas, why = gate._select_unit_commits(str(repo), "target", "g-222-22", rows, None)
    assert shas == [], why


def test_a_peer_sessions_rows_do_not_attribute_a_commit(repo, tmp_path):
    mine = commit_file(repo, "core/b.py", "b", "chore: no goal id")
    commit_file(repo, "core/c.py", "c", "chore: a peer's commit, no goal id")
    commit_file(repo, "core/d.py", "d", "chore: nobody's row, no goal id")
    ledger = _ledger_file(tmp_path, [
        _row("core/b.py"),
        _row("core/c.py", sid=_PEER),
        {"file": "core/d.py", "edit_ts": "2026-12-14T03:20:00"},  # no session id at all
    ])
    rows = gate._edit_ledger_files(None, str(ledger), {_SID})
    shas, why = gate._select_unit_commits(str(repo), "target", "g-222-22", rows, _CLAIM)
    assert shas == [mine], why


def test_no_session_id_means_no_ledger_row_counts(tmp_path):
    ledger = _ledger_file(tmp_path, [_row("core/b.py")])
    # The control: the session that wrote the row reads it back, so the empty read below comes
    # from the missing session id and not from a ledger the reader cannot parse.
    assert gate._edit_ledger_files(None, str(ledger), {_SID}) == [("core/b.py", _WHEN)]
    assert gate._edit_ledger_files(None, str(ledger), set()) == []


def test_a_discriminating_test_that_discriminates_lets_the_landing_through(tmp_path):
    """--discriminating-test: green with the commits, red with them reverted, then the
    commits are restored and pushed. Two dependent commits (the second edits the line the
    first wrote) need the revert to run newest first, and the restore must put the landed
    tip back rather than revert the originals a second time (mind-code-findings, 2026-12-14
    overnight entry, finding 5)."""
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True, env=_ENV)
    git(remote, "symbolic-ref", "HEAD", "refs/heads/main")
    work = tmp_path / "work"
    subprocess.run(["git", "clone", "-q", str(remote), str(work)], capture_output=True, env=_ENV)
    git(work, "symbolic-ref", "HEAD", "refs/heads/main")
    commit_file(work, "core/mod.py", "VALUE = 1\n", "base")
    commit_file(work, "core/test_disc.py",
                "from mod import VALUE\n\n\ndef test_value():\n    assert VALUE == 3\n", "base test")
    git(work, "push", "-q", "origin", "main")
    git(work, "fetch", "-q", "origin")
    c1 = commit_file(work, "core/mod.py", "VALUE = 2\n", "fix(g-222-22): first step")
    c2 = commit_file(work, "core/mod.py", "VALUE = 3\n", "fix(g-222-22): second step")
    # The containment probe runs from the repo root; it is self-contained.
    (work / "core/scripts").mkdir(parents=True)
    shutil.copy(SCRIPTS / "commit-reachability.py", work / "core/scripts/commit-reachability.py")
    ledger = _ledger_file(tmp_path, [])
    # No bytecode cache: a revert inside the same second leaves a same-size mod.py whose
    # cached .pyc would still read as current.
    env = dict(_ENV, PYTHONPATH=str(SCRIPTS), PYTHONDONTWRITEBYTECODE="1")
    p = subprocess.run(
        [sys.executable, str(GATE_PATH), "--goal", "g-222-22", "--source", "world",
         "--repo", str(work), "--target-ref", "origin/main", "--remote", "origin",
         "--ledger", str(ledger), "--sid", _SID, "--claim-ts", "2026-01-01T00:00:00",
         "--discriminating-test", "core/test_disc.py", "--json"],
        capture_output=True, text=True, cwd=str(tmp_path), env=env)
    out = json.loads(p.stdout.strip().splitlines()[-1])
    assert out["commits"] == [c1, c2], out
    assert out["verdict"] == "LANDED", out
    assert p.returncode == 0, p.stderr
    landed = git(remote, "show", "main:core/mod.py")
    assert landed == "VALUE = 3", landed
