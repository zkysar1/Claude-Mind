"""test_uncommitted_edits_log_filter.py —  regression test.

Verifies the partner-uncommitted-log filter in iteration-commit.sh: when
partner agent has a recorded entry in its `<partner>/session/uncommitted-edits.jsonl`,
the matching neutral-path file is filtered as partner work, EVEN WHEN partner's
in_flight is null. Closes the between-claim attribution gap that g-115-692's
filter could not catch.

Origin: g-115-695 (zeta's investigation brief naming three deepening options;
option (a) selected — see zeta/reports/g-115-695-between-claim-gap-brief.md).

Canonical incident: alpha commit 1b1dcac (2026-05-13 12:13:39, g-250-67) swept
zeta's core/scripts/agent_paths.py + aspirations_write.py changes because
zeta's in_flight was null at the moment of alpha's filter read — zeta's
previous goal had completed and the next claim had not yet fired. Both
g-248-87 (pre-claim) and g-115-692 (concurrent-partner) filters miss this
because both anchor on team-state.in_flight.

The new filter consults each partner's uncommitted-edits.jsonl directly,
which the partner's own PostToolUse hook writes at EDIT time and clears at
SELF-COMMIT time. The log persists across the partner's between-claim
window, so the filter has signal independent of in_flight state.

Diagnostic marker for the new filter: `filtered (partner-uncommitted-log):`.

Cross-references: g-115-691 (original investigation), g-115-692 (concurrent
filter), g-115-695 (between-claim gap investigation), rb-908 (Layer D parent
status), .claude/skills/aspirations-precheck/SKILL.md Phase 0.5b.7 (sibling
sweep for Unblock-parent-status — different scope but same recurrence shape).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
ITERATION_COMMIT_SH = CORE_SCRIPTS / "iteration-commit.sh"

PROJECT_TMP = SCRIPT_DIR / "_tmp_uncommitted_edits_log_filter_test"


def _to_bash_path(p) -> str:
    s = str(p).replace("\\", "/")
    if len(s) >= 2 and s[1] == ":":
        s = "/" + s[0].lower() + s[2:]
    return s


# Framework env namespace stripped before spawning the record-script
# subprocess (, rb-1324/rb-1565 non-hermetic-pollution class).
# The record-script tests below spawn a fresh shell that sources _paths.sh;
# a fresh subprocess can only be influenced by its parent via env + cwd. cwd
# is never mutated by the suite (no os.chdir anywhere), so env is the sole
# cross-test pollution vector. Earlier suite tests assign os.environ
# MIND_*/WORLD_*/META_*/STORAGE_*/FILEOPS_*/RT_*/etc. and the conftest
# autouse fixture only restores MIND_AGENT/MIND_WORLD/STORAGE_BACKEND — any
# other leaked framework var rode into the subprocess via {**os.environ} and
# perturbed _paths.sh path resolution under canonical collection order while
# the file passed in isolation. Stripping the whole framework prefix set is
# polluter-agnostic: path resolution falls back to BASH_SOURCE + the seeded
# local-paths.conf, exactly as in isolation. OS/Windows vars (PATH,
# SYSTEMROOT, TEMP, ...) do not match the prefixes and are preserved so
# `py -3`/git/bash still run.
_FRAMEWORK_ENV_PREFIXES = (
    "MIND_", "WORLD_", "META_", "STORAGE_", "FILEOPS_", "RT_",
    "RUNTIME_", "AGENTS_", "MACHINE_", "OWNERSHIP_", "ENVIRONMENT_", "MIND_",
    "BODY_",  # : BODY_WM_PATH is the FIRST branch of wm_path()
)


def _hermetic_env(**overrides) -> dict:
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(_FRAMEWORK_ENV_PREFIXES) and k != "PROJECT_ROOT"
    }
    env.update(overrides)
    return env


# Resolve bash via shared helper (, 2026-05-16). See
# core/scripts/tests/_bash_helpers.py for the canonical resolution
# priority. GIT_BASH alias kept — _run_bash uses mount-prefix paths.
sys.path.insert(0, str(SCRIPT_DIR))
from _bash_helpers import BASH as GIT_BASH  # noqa: E402


def _run_bash(args, env=None, cwd=None):
    cmd = [GIT_BASH] + [_to_bash_path(a) for a in args]
    full_env = dict(os.environ)
    if env:
        full_env.update(env)
    return subprocess.run(
        cmd,
        env=full_env,
        cwd=cwd,
        capture_output=True,
        text=True,
        timeout=30,
    )


def _setup_repo(tmpdir: Path, agents=("alpha", "zeta")) -> Path:
    repo = tmpdir / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True, timeout=10)
    subprocess.run(["git", "config", "user.email", "test@test.com"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "test"], cwd=repo, check=True)
    subprocess.run(["git", "config", "commit.gpgsign", "false"], cwd=repo, check=True)
    # Phase 2.5.D: agent dirs live under agents/ parent.
    (repo / "agents").mkdir()
    for a in agents:
        d = repo / "agents" / a
        d.mkdir()
        (d / "self.md").write_text(f"# {a}\n")
        (d / "session").mkdir()
    core_scripts = repo / "core" / "scripts"
    core_scripts.mkdir(parents=True)
    (core_scripts / ".gitkeep").write_text("")
    # : the partner-log (), own-log (), AND
    # post-commit-clear snapshots all import _normalize_rel_path from
    # $REPO/core/scripts/_cross_agent_attribution_filter.py (which pulls
    # _stdio). Copy both into the temp repo so the harness exercises the REAL
    # normalization instead of the import's fail-open identity fallback —
    # otherwise absolute-form log entries silently stay un-normalized in-test,
    # the exact blind spot the sibling concurrent-partner harness closed at
    # . Mirrors test_iteration_commit_concurrent_partner.py::_setup_repo.
    for _mod in ("_cross_agent_attribution_filter.py", "_stdio.py"):
        (core_scripts / _mod).write_bytes((CORE_SCRIPTS / _mod).read_bytes())
    # Match production: __pycache__ is gitignored. Without this, the
    # py-normalization subprocess that compiles the copied helpers leaves an
    # untracked core/scripts/__pycache__/ that git-status surfaces as a staged
    # neutral-path artifact, polluting commit/clear assertions.
    (repo / ".gitignore").write_text("__pycache__/\n")
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-qm", "init"], cwd=repo, check=True)
    return repo


def _mock_team_state_read_null(tmpdir: Path) -> Path:
    """Shim team-state-read.sh that returns null for all in_flight queries.
    Models the canonical between-claim window where partner has no current
    in_flight but has uncommitted edits."""
    shim = tmpdir / "team-state-read.sh"
    shim.write_text(
        "#!/usr/bin/env bash\n"
        "# null-everywhere shim for test_uncommitted_edits_log_filter.py\n"
        "echo null\n"
        "exit 0\n"
    )
    shim.chmod(0o755)
    return shim


def _shim_iteration_commit(tmpdir: Path) -> Path:
    shim_dir = tmpdir / "scripts"
    shim_dir.mkdir()
    target = shim_dir / "iteration-commit.sh"
    target.write_bytes(ITERATION_COMMIT_SH.read_bytes())
    target.chmod(0o755)
    # iteration-commit.sh sources _python_launcher.sh beside itself ().
    launcher = ITERATION_COMMIT_SH.parent / "_python_launcher.sh"
    (shim_dir / launcher.name).write_bytes(launcher.read_bytes())
    _mock_team_state_read_null(shim_dir)
    return target


def _seed_partner_log(repo: Path, partner: str, files: list[str]) -> Path:
    """Write the partner's uncommitted-edits.jsonl with the given rel paths.
    Mimics what uncommitted-edits-record.sh would write at edit time.

    g-115-1603: stamp a FRESH mtime/edit_ts (now) so the entry is within the
    _entry_is_stale 48h window. These tests assert the partner-log filter FIRES
    on a between-claim edit; the entry must read as ACTIVE, not age-stale. Before
    _setup_repo copied _cross_agent_attribution_filter.py the import fail-open
    made _entry_is_stale a no-op, so a hardcoded ancient timestamp was harmless;
    once the real staleness check runs, an ancient seed would (correctly) be
    dropped as stale and the firing assertions would fail spuriously."""
    log = repo / "agents" / partner / "session" / "uncommitted-edits.jsonl"
    log.parent.mkdir(parents=True, exist_ok=True)
    now_epoch = int(time.time())
    now_iso = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(now_epoch))
    with log.open("w", encoding="utf-8") as f:
        for rel in files:
            f.write(
                '{"file":"' + rel + '","mtime":' + str(now_epoch)
                + ',"edit_ts":"' + now_iso + '","goal_id":"g-test"}\n'
            )
    return log


# ---------------------------------------------------------------------------
# Filter-side tests (iteration-commit.sh)
# ---------------------------------------------------------------------------


def test_partner_log_filter_catches_between_claim_gap():
    """Canonical  incident: file in partner's uncommitted-edits.jsonl
    is filtered EVEN when partner.in_flight is null. This is the between-claim
    window that g-115-692's filter cannot see."""
    PROJECT_TMP.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=PROJECT_TMP) as td:
        tmp = Path(td)
        repo = _setup_repo(tmp)
        shim = _shim_iteration_commit(tmp)  # team-state shim returns null

        # Zeta authored core/scripts/agent_paths.py; recorded in zeta's log
        _seed_partner_log(repo, "zeta", ["core/scripts/agent_paths.py"])

        # File exists on disk (alpha sees it in git status as untracked)
        target = repo / "core" / "scripts" / "agent_paths.py"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("# zeta's between-claim edit\n")

        result = _run_bash(
            [str(shim), "--goal-id", "g-test-ul-01", "--title", "Apply: alpha goal",
             "--outcome", "deep", "--repo", str(repo), "--dry-run"],
            env={"MIND_AGENT": "alpha"},
        )

        combined = result.stderr + result.stdout
        assert "filtered (partner-uncommitted-log)" in combined, \
            f"Partner-log filter did NOT fire. combined={combined!r}"
        assert "core/scripts/agent_paths.py" in combined, \
            f"Filtered file missing from output. combined={combined!r}"
        assert "partner=zeta" in combined, \
            f"Partner attribution missing. combined={combined!r}"


def test_no_partner_log_no_filter():
    """Control: when partner's log is absent, file at neutral path stages
    normally."""
    PROJECT_TMP.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=PROJECT_TMP) as td:
        tmp = Path(td)
        repo = _setup_repo(tmp)
        shim = _shim_iteration_commit(tmp)

        # NO partner log written

        target = repo / "core" / "scripts" / "alpha-own.py"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("# alpha's own neutral-path work\n")

        result = _run_bash(
            [str(shim), "--goal-id", "g-test-ul-02", "--title", "Apply: alpha goal",
             "--outcome", "deep", "--repo", str(repo), "--dry-run"],
            env={"MIND_AGENT": "alpha"},
        )

        combined = result.stderr + result.stdout
        assert "filtered (partner-uncommitted-log)" not in combined, \
            f"Partner-log filter fired despite no partner log. combined={combined!r}"
        assert "alpha-own.py" in combined, \
            f"Own work missing from staging. combined={combined!r}"


def test_own_log_does_not_self_filter():
    """Regression: the filter MUST iterate OTHER agents' logs only. An entry
    in committer's own uncommitted-edits.jsonl must NOT cause self-filtering."""
    PROJECT_TMP.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=PROJECT_TMP) as td:
        tmp = Path(td)
        repo = _setup_repo(tmp)
        shim = _shim_iteration_commit(tmp)

        # Alpha (committer) has its OWN log entry — should not self-filter
        _seed_partner_log(repo, "alpha", ["core/scripts/alpha-own.py"])

        target = repo / "core" / "scripts" / "alpha-own.py"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("# alpha's own work\n")

        result = _run_bash(
            [str(shim), "--goal-id", "g-test-ul-03", "--title", "Apply: alpha goal",
             "--outcome", "deep", "--repo", str(repo), "--dry-run"],
            env={"MIND_AGENT": "alpha"},
        )

        combined = result.stderr + result.stdout
        assert "filtered (partner-uncommitted-log)" not in combined, \
            f"Filter wrongly fired on own log. combined={combined!r}"
        assert "alpha-own.py" in combined, \
            f"Own file missing from staging. combined={combined!r}"


def test_own_log_exempts_double_recorded_path():
    """ regression: when a neutral-path file is recorded in BOTH a
    partner's uncommitted-edits.jsonl AND the committer's OWN log (the g-115-695
    between-claim double-recording — one physical edit logged by two agents), the
    committer's first-person authorship MUST override the partner-log drop and
    the file is RETAINED.

    Before the fix the partner-uncommitted-log filter (g-115-697) lacked the
    own-log check the concurrent-partner filter (g-115-828, line ~818) has, so
    the committer's own deep-close edit was silently dropped — and because the
    drop is a WARN (not an ERROR), a deletion-free goal could report exit-0
    success while leaving its own framework edits uncommitted (observed
    g-303-33, g-115-1619). Mirrors the g-115-828 own-log exemption that
    test_iteration_commit_concurrent_partner pins for the sibling filter."""
    PROJECT_TMP.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=PROJECT_TMP) as td:
        tmp = Path(td)
        repo = _setup_repo(tmp)
        shim = _shim_iteration_commit(tmp)

        shared = "core/scripts/shared-edit.py"
        # Partner (zeta) recorded it...
        _seed_partner_log(repo, "zeta", [shared])
        # ...AND committer (alpha) ALSO recorded it — the double-recording overlap
        # (one physical edit attributed to both agents' logs).
        _seed_partner_log(repo, "alpha", [shared])

        target = repo / "core" / "scripts" / "shared-edit.py"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("# alpha's deep-close edit, also recorded under zeta\n")

        result = _run_bash(
            [str(shim), "--goal-id", "g-test-1620-01", "--title", "Apply: alpha goal",
             "--outcome", "deep", "--repo", str(repo), "--dry-run"],
            env={"MIND_AGENT": "alpha"},
        )

        combined = result.stderr + result.stdout
        # The own-log proof must override the partner-log drop.
        assert "filtered (partner-uncommitted-log): core/scripts/shared-edit.py" not in combined, \
            f"Own deep-close edit was wrongly dropped despite own-log proof. combined={combined!r}"
        assert "retained (committer-authored-log)" in combined, \
            f"g-115-1620 own-log exemption marker missing. combined={combined!r}"
        assert "shared-edit.py" in combined, \
            f"Retained file missing from staging. combined={combined!r}"


# ---------------------------------------------------------------------------
#  — an own row that is stale, or a scan of a partner's write, is no proof
# ---------------------------------------------------------------------------

SHARED = "core/scripts/shared.py"


def _git(repo: Path, *args, **env) -> str:
    return subprocess.run(["git", *args], cwd=repo, check=True, timeout=15, capture_output=True,
                          text=True, env={**os.environ, **env}).stdout


def _land_day_old_commit(repo: Path, merge_commit: bool = False) -> int:
    """Fast-forward onto a commit of SHARED made a day ago in another checkout, as a
    merge of origin does; returns the second HEAD's reflog gives the landing. With
    merge_commit a local commit is in the way, so git makes a merge commit here."""
    wt = repo.parent / "remote-wt"
    _git(repo, "worktree", "add", "-q", "-b", "feat", str(wt))
    (wt / SHARED).write_text("# remote\n")
    _git(wt, "add", SHARED)
    old = f"@{int(time.time()) - 86400} +0000"
    _git(wt, "commit", "-qm", "remote work", GIT_COMMITTER_DATE=old, GIT_AUTHOR_DATE=old)
    if merge_commit:
        _git(repo, "commit", "-q", "--allow-empty", "-m", "local work")
    time.sleep(1.1)  # the landing must not share a second with the setup
    _git(repo, "merge", "-q", "--no-edit" if merge_commit else "--ff-only", "feat")
    gd = _git(repo, "reflog", "--date=unix", "--format=%gd %gs", "-1", "HEAD").strip()
    assert ("Merge made by" in gd) == merge_commit, gd
    return int(gd[gd.index("{") + 1:gd.index("}")])


# A row as its recorder writes it: the edit tool's own, a Bash scan with one or several
# of the agent's sessions running a command at that second, a scan with none.
WITNESS = {"tool": {"sid": "s-1", "rec": 2}, "ran": {"sid": "s-1"},
           "several": {"sid": "", "candidates": ["s-1", "s-2"]}, "saw": {"sid": ""}}
OLD = "2026-01-01T00:00:00"  # an edit_ts far beyond the partner age cutoff


def _append_row(repo: Path, agent: str, mtime, witness="saw", edit_ts=None, rel=SHARED) -> None:
    rec = {"file": rel, "mtime": mtime, "goal_id": "", **WITNESS[witness],
           "edit_ts": edit_ts or time.strftime("%Y-%m-%dT%H:%M:%S")}
    if mtime is None:
        del rec["mtime"]
    with (repo / "agents" / agent / "session" / "uncommitted-edits.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(rec, separators=(",", ":")) + "\n")


def _close_as_alpha(repo: Path, shim: Path) -> tuple[set, str]:
    """What a goal close by alpha commits, and what it prints."""
    (repo / "core" / "scripts" / "alpha-own.py").write_text("# alpha's own work\n")
    result = _run_bash([str(shim), "--goal-id", "g-test-819-01", "--title", "Apply: alpha goal",
                        "--outcome", "deep", "--repo", str(repo)], env={"MIND_AGENT": "alpha"})
    assert result.returncode == 0, result.stderr
    committed = set(_git(repo, "show", "--name-only", "--format=", "HEAD").split())
    assert "core/scripts/alpha-own.py" in committed, result.stderr
    return committed, result.stderr


def _assert_left_to(owner: str, rel: str, repo: Path, committed: set, stderr: str) -> None:
    assert rel not in committed, f"the partner's edit was committed:\n{stderr}"
    assert rel in _git(repo, "status", "--porcelain", "--untracked-files=all"), "the partner's edit is gone from the tree"
    assert f"filtered (partner-uncommitted-log): {rel} (partner={owner}" in stderr, stderr


@pytest.mark.parametrize("own, partner, owner", [
    # older than the file's last commit here
    ([0], [0, 30], "zeta"),     # the incident: a merge wrote alpha's row, zeta edited after it
    ([-500, 0], [30], "zeta"),  # an older edit of alpha's, committed before the landing
    ([0, 30], [30], None),      # alpha has a row after the landing as well: kept ()
    ([None], [30], None),       # an own row with no time is not known to be old: kept
    ([0], [0], None),           # both rows are the merge's, so nobody's edit is on record: kept
    ([0], [None], None),        # a partner row with no time is not proof either: kept
    ([0], [0, (30, "tool", OLD)], None),          # nor is a partner row past the age cutoff: kept
    ([0, (30, "tool", OLD)], [(60, "tool")], None),  # an own row has no age cutoff: kept
    # a scan of the partner's own write, copied into alpha's log by alpha's next Bash call
    ([0, (30, "saw")], [(30, "tool")], "zeta"),
    ([0, (30, "ran")], [(30, "tool")], "zeta"),       # one of alpha's commands was running then
    ([0, (30, "several")], [(30, "tool")], "zeta"),
    ([0, (30, "ran")], [(30, "saw"), (30, "tool")], "zeta"),  # zeta's strongest row counts, not its first
    ([0, (30, "ran")], [(30, "tool"), (30, "saw")], "zeta"),  # and not its last
    ([0, (30, "saw")], [(30, "ran")], "zeta"),        # zeta edited it with a Bash command
    ([0, (30, "saw")], [(30, "several")], "zeta"),
    ([0, (30, "saw"), (60, "saw")], [(30, "tool"), (60, "ran")], "zeta"),
    ([(30, "tool")], [(30, "saw")], None),            # the reverse, alpha's edit and zeta's scan: kept
    ([(30, "tool")], [(30, "ran")], None),
    ([(30, "ran")], [(30, "ran")], None),             # both ran a command: the logs do not say who, kept
    ([(20, "tool"), (60, "saw")], [(60, "tool")], None),  # alpha edited it after the landing too: kept
    ([(20, "saw"), (60, "saw")], [(60, "tool")], None),   # a write only alpha's log knows: kept
])
def test_own_rows_that_prove_nothing_do_not_claim_a_partners_edit(own, partner, owner):
    """Rows are seconds from the moment the file's last commit landed here. A goal close
    committed two files a partner was still editing, because alpha's log held rows a
    merge had written days before (measured 2026-12-22)."""
    _assert_owner_after_landing(own, partner, owner)


@pytest.mark.parametrize("own, partner, owner", [
    ([1], [1, (90, "tool")], "zeta"),    # alpha's one row is the merge's write, zeta edited the file later
    ([60], [(90, "tool")], "zeta"),      # a slow disk: the last second that can still be the merge's
    ([61], [(90, "tool")], None),        # after that it is a change, and only alpha's log knows it: kept
    ([1], [1, (30, "tool")], "zeta"),    # an edit in that minute, for the edit tool logs no write of git's
    ([1, (30, "tool")], [1, (90, "tool")], None),  # alpha's edit in it: kept
    ([1], [1], None),                    # both rows are the merge's, so nobody's edit is on record: kept
])
def test_a_merge_commit_made_here_writes_files_after_its_reflog_second(own, partner, owner):
    """: a fast-forward has written its files by then, a merge commit has not.
    Its rows looked like alpha's live changes in every file the merge had brought."""
    _assert_owner_after_landing(own, partner, owner, merge_commit=True)


def test_only_a_merge_commit_at_the_landing_itself_can_write_later(monkeypatch):
    """Another merge in the reflog says nothing about a file a fast-forward brought."""
    import _cross_agent_attribution_filter as module
    monkeypatch.setitem(module._REFLOGS, "repo", [
        (100, "a", "merge feat: Merge made by the 'ort' strategy."), (200, "b", "merge feat: Fast-forward")])
    assert module._may_be_merge_write(101, 1, 100, "repo")
    assert not module._may_be_merge_write(201, 1, 200, "repo")


def _assert_owner_after_landing(own, partner, owner, merge_commit=False) -> None:
    PROJECT_TMP.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=PROJECT_TMP) as td:
        tmp = Path(td)
        repo = _setup_repo(tmp)
        shim = _shim_iteration_commit(tmp)
        landed = _land_day_old_commit(repo, merge_commit)
        for agent, rows in (("alpha", own), ("zeta", partner)):
            for row in rows:
                offset, *rest = row if isinstance(row, tuple) else (row,)
                _append_row(repo, agent, None if offset is None else landed + offset, *rest)
        (repo / SHARED).write_text("# remote\n# half-done\n")

        committed, stderr = _close_as_alpha(repo, shim)

        if owner:
            _assert_left_to(owner, SHARED, repo, committed, stderr)
        else:
            assert SHARED in committed, f"the exemption was lost:\n{stderr}"
            assert f"retained (committer-authored-log): {SHARED}" in stderr, stderr


@pytest.mark.parametrize("witness, copied", [("tool", False), ("ran", True)])
def test_the_real_bash_recorder_does_not_hand_a_partners_edit_to_the_committer(witness, copied):
    """The same with the recorder itself: zeta changes a tracked file and writes a new one,
    alpha's next Bash call scans, alpha closes a goal. The scan leaves out what zeta's edit
    tool logged (g-378-17490) and copies what a command of zeta's wrote."""
    import _bash_edit_record
    PROJECT_TMP.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=PROJECT_TMP) as td:
        tmp = Path(td)
        repo = _setup_repo(tmp)
        shim = _shim_iteration_commit(tmp)
        landed = _land_day_old_commit(repo)
        _append_row(repo, "alpha", landed)
        time.sleep(1.1)  # the edit must not share the landing's second
        new = "core/scripts/new-tool.py"
        (repo / SHARED).write_text("# remote\n# half-done\n")
        (repo / new).write_text("# half-done\n")
        for rel in (SHARED, new):
            _append_row(repo, "zeta", int(os.path.getmtime(repo / rel)), witness, rel=rel)
        _bash_edit_record.record(
            proot=str(repo), logp=str(repo / "agents" / "alpha" / "session" / "uncommitted-edits.jsonl"),
            cur=landed, nowe=int(time.time()), sid="s-1", sroot="", key="")
        log = repo / "agents" / "alpha" / "session" / "uncommitted-edits.jsonl"
        scanned = [json.loads(row)["file"] for row in log.read_text(encoding="utf-8").splitlines()[1:]]
        assert sorted(scanned) == (sorted([SHARED, new]) if copied else []), scanned

        committed, stderr = _close_as_alpha(repo, shim)

        for rel in (SHARED, new):
            _assert_left_to("zeta", rel, repo, committed, stderr)


def test_the_partner_with_the_newest_edit_is_the_one_named():
    PROJECT_TMP.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=PROJECT_TMP) as td:
        tmp = Path(td)
        repo = _setup_repo(tmp, agents=("alpha", "echo", "zeta"))
        shim = _shim_iteration_commit(tmp)
        landed = _land_day_old_commit(repo)
        _append_row(repo, "alpha", landed)
        _append_row(repo, "echo", landed + 60, "ran")
        _append_row(repo, "zeta", landed + 30, "tool")
        (repo / SHARED).write_text("# remote\n# half-done\n")

        committed, stderr = _close_as_alpha(repo, shim)

        _assert_left_to("echo", SHARED, repo, committed, stderr)


def test_a_lookup_that_fails_keeps_the_exemption_and_says_so():
    PROJECT_TMP.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=PROJECT_TMP) as td:
        tmp = Path(td)
        repo = _setup_repo(tmp)
        shim = _shim_iteration_commit(tmp)
        landed = _land_day_old_commit(repo)
        _append_row(repo, "alpha", landed)
        _append_row(repo, "zeta", landed + 30, "tool")
        (repo / SHARED).write_text("# remote\n# half-done\n")
        module = repo / "core" / "scripts" / "_cross_agent_attribution_filter.py"
        module.write_text(module.read_text(encoding="utf-8").replace("def partner_with_live_edit(", "def _renamed("))

        committed, stderr = _close_as_alpha(repo, shim)

        assert SHARED in committed, stderr
        assert f"could not tell whose edit {SHARED} carries" in stderr, stderr


def test_an_own_edit_committed_in_this_checkout_does_not_claim_a_later_partner_edit():
    """The same, where the last commit was made here and not landed by a merge."""
    PROJECT_TMP.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=PROJECT_TMP) as td:
        tmp = Path(td)
        repo = _setup_repo(tmp)
        shim = _shim_iteration_commit(tmp)
        (repo / SHARED).write_text("# alpha\n")
        _git(repo, "add", SHARED)
        _git(repo, "commit", "-qm", "by pathspec, so alpha's row stays in the log")
        committed_at = int(_git(repo, "log", "-1", "--format=%ct").strip())
        _append_row(repo, "alpha", committed_at - 60)
        _append_row(repo, "zeta", committed_at + 30)
        (repo / SHARED).write_text("# alpha\n# zeta, half-done\n")

        result = _run_bash(
            [str(shim), "--goal-id", "g-test-819-02", "--title", "Apply: alpha goal",
             "--outcome", "deep", "--repo", str(repo), "--dry-run"],
            env={"MIND_AGENT": "alpha"},
        )

        assert f"filtered (partner-uncommitted-log): {SHARED} (partner=zeta; " in result.stderr, result.stderr


def test_include_untracked_disables_partner_log_filter():
    """--include-untracked must bypass the partner-log filter, matching the
    behavior of sibling filters."""
    PROJECT_TMP.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=PROJECT_TMP) as td:
        tmp = Path(td)
        repo = _setup_repo(tmp)
        shim = _shim_iteration_commit(tmp)

        _seed_partner_log(repo, "zeta", ["core/scripts/override.py"])

        target = repo / "core" / "scripts" / "override.py"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("# would normally be filtered\n")

        result = _run_bash(
            [str(shim), "--goal-id", "g-test-ul-04", "--title", "Apply: alpha goal",
             "--outcome", "deep", "--repo", str(repo), "--dry-run",
             "--include-untracked"],
            env={"MIND_AGENT": "alpha"},
        )

        combined = result.stderr + result.stdout
        assert "filtered (partner-uncommitted-log)" not in combined, \
            f"Filter fired despite --include-untracked. combined={combined!r}"
        assert "override.py" in combined, \
            f"Override file missing from staging. combined={combined!r}"


# ---------------------------------------------------------------------------
# Record-script tests (uncommitted-edits-record.sh)
# ---------------------------------------------------------------------------


def _record_script() -> Path:
    return CORE_SCRIPTS / "uncommitted-edits-record.sh"


def test_record_appends_neutral_path():
    """Record script writes a JSONL entry for a neutral-path edit."""
    PROJECT_TMP.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=PROJECT_TMP) as td:
        tmp = Path(td)
        repo = _setup_repo(tmp)
        # Create the neutral-path file
        target = repo / "core" / "scripts" / "agent_paths.py"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("# zeta edit\n")

        # Build a fake local-paths.conf so _paths.sh can resolve PROJECT_ROOT.
        # The record script reads AGENT_DIR from _paths.sh, which needs the
        # binding file pointing at the agent.
        (tmp / "ayoai-mind.path").write_text(str(repo))
        # We can't easily set up _paths.sh in this test — just invoke the
        # script directly with PROJECT_ROOT + AGENT_DIR overrides.
        # The record script sources _paths.sh; in test mode, we bypass by
        # invoking with environment overrides that _paths.sh respects.

        hook_payload = (
            '{"tool_input":{"file_path":"'
            + str(target).replace("\\", "/").replace("/", "\\\\")
            + '"}}'
        )

        # The actual record script depends on _paths.sh sourcing — which
        # requires a fully-bound agent context. For unit tests we verify the
        # script EXISTS and is invocable; functional integration is covered
        # by the iteration-commit filter tests above using direct log seeding.
        assert _record_script().exists(), "record script not found"
        # Smoke test: script runs without crashing on empty stdin
        result = subprocess.run(
            [GIT_BASH, _to_bash_path(_record_script())],
            input="",
            capture_output=True,
            text=True,
            timeout=10,
        )
        assert result.returncode == 0, f"record script crashed on empty stdin: {result.stderr}"


def _setup_full_record_env(tmp: Path) -> Path:
    """Build a temp repo that uncommitted-edits-record.sh can actually run
    against: copies the real script + _paths.sh into the temp tree, seeds
    agents/<name>/ + local-paths.conf, returns the repo path.

    Used by the g-115-1125 tests below to exercise the neutral-path filter
    under AGENTS_PARENT_DIR=agents (the layout the live framework uses).
    The original test_record_appends_neutral_path opted out of full setup
    and only smoke-tested empty stdin; the filter regression that motivated
    this fix sat undetected behind that decision."""
    repo = _setup_repo(tmp, agents=("alpha", "zeta"))
    core_scripts = repo / "core" / "scripts"
    # Copy the real scripts + helpers. _paths.sh anchors via BASH_SOURCE so
    # placing it in repo/core/scripts/ makes PROJECT_ROOT resolve to `repo`.
    for fname in ("uncommitted-edits-record.sh", "_paths.sh", "_python_launcher.sh", "_hook_stdin.sh"):
        src = CORE_SCRIPTS / fname
        dst = core_scripts / fname
        dst.write_bytes(src.read_bytes())
        dst.chmod(0o755)
    # The goal_id lookup (_executing_goal.py, ) is not copied in, so
    # it fails open to an empty goal_id; no test here reads the recorder's stamp.
    # Seed alpha's local-paths.conf — _paths.sh sources this when MIND_AGENT
    # is set. Empty values are fine; the script doesn't read them.
    (repo / "agents" / "alpha" / "local-paths.conf").write_text(
        "WORLD_PATH=\nMETA_PATH=\n"
    )
    # Pre-seed the .python-shim/ dir so _paths.sh skips the python3 detection
    # block — on Windows the bare `python3 -c "pass"` probe hits the Microsoft
    # Store stub which can hang the test for tens of seconds. Mirrors what
    # the real _paths.sh would have built lazily on first invocation.
    # The shim MUST exec the real interpreter (sys.executable), NOT `py -3`: on a
    # host where `py` is itself an `exec python3` wrapper (e.g. this Linux box's
    # /usr/local/bin/py), a `python3->py -3` shim plus a `py -3->python3` wrapper
    # form an infinite mutual recursion once the shim dir is on PATH — the record
    # script hangs and the subprocess times out (). sys.executable is an
    # absolute path, so there is no PATH re-resolution and no loop.
    shim_dir = core_scripts / ".python-shim"
    shim_dir.mkdir()
    for name in ("python3", "python"):
        s = shim_dir / name
        s.write_text(f'#!/usr/bin/env bash\nexec "{sys.executable}" "$@"\n')
        s.chmod(0o755)
    return repo


def _hook_payload(absolute_path: Path) -> str:
    """Build a PostToolUse[Write] hook payload pointing at the given path.
    Paths are JSON-string-escaped to handle Windows backslashes."""
    p = str(absolute_path).replace("\\", "/")
    return '{"tool_input":{"file_path":"' + p + '"}}'


def test_record_filters_agent_prefixed_path_under_agents_parent():
    """ regression: under AGENTS_PARENT_DIR=agents, an edit to
    agents/<name>/foo MUST NOT land in uncommitted-edits.jsonl. Before the
    fix the loop at L72 walked `$PROJECT_ROOT/*/` looking for self.md
    sentinels — but with AGENTS_PARENT_DIR=agents, no top-level sibling has
    self.md (self.md sits at agents/<name>/self.md), so is_agent_dir stayed
    0 and every agent-private path landed in the neutral-path log
    (alpha accumulated 36 such false-positives before the fix).
    """
    PROJECT_TMP.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=PROJECT_TMP) as td:
        tmp = Path(td)
        repo = _setup_full_record_env(tmp)
        target = repo / "agents" / "alpha" / "journal.jsonl"
        target.write_text('{"goal_id":"g-test"}\n')

        result = subprocess.run(
            [GIT_BASH, _to_bash_path(repo / "core" / "scripts" / "uncommitted-edits-record.sh")],
            input=_hook_payload(target),
            capture_output=True,
            text=True,
            timeout=10,
            env=_hermetic_env(MIND_AGENT="alpha"),
        )
        assert result.returncode == 0, f"record script crashed: {result.stderr!r}"
        log = repo / "agents" / "alpha" / "session" / "uncommitted-edits.jsonl"
        assert not log.exists() or log.read_text().strip() == "", (
            f"agent-prefixed path was wrongly logged. log_contents={log.read_text() if log.exists() else '(absent)'!r}"
        )


def test_record_appends_neutral_path_under_agents_parent():
    """ regression — positive case: under AGENTS_PARENT_DIR=agents,
    an edit to core/scripts/foo MUST land in uncommitted-edits.jsonl. Pairs
    with the negative test above so the fix is verified both ways
    (rejects agent paths, accepts neutral paths)."""
    PROJECT_TMP.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=PROJECT_TMP) as td:
        tmp = Path(td)
        repo = _setup_full_record_env(tmp)
        target = repo / "core" / "scripts" / "some-new-tool.py"
        target.write_text("# new tool\n")

        result = subprocess.run(
            [GIT_BASH, _to_bash_path(repo / "core" / "scripts" / "uncommitted-edits-record.sh")],
            input=_hook_payload(target),
            capture_output=True,
            text=True,
            timeout=10,
            env=_hermetic_env(MIND_AGENT="alpha"),
        )
        assert result.returncode == 0, f"record script crashed: {result.stderr!r}"
        log = repo / "agents" / "alpha" / "session" / "uncommitted-edits.jsonl"
        assert log.exists(), "neutral-path edit was not logged at all"
        contents = log.read_text()
        assert "some-new-tool.py" in contents, (
            f"neutral-path edit was not logged. log_contents={contents!r}"
        )


def test_record_filters_world_and_meta_virtual_prefixes():
    """Sanity: world/ and meta/ virtual-prefix paths must not be logged
    (changelog-tracked elsewhere). This branch existed before the fix and
    should still work — locking it in via test prevents future refactors
    from removing the case branch."""
    PROJECT_TMP.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=PROJECT_TMP) as td:
        tmp = Path(td)
        repo = _setup_full_record_env(tmp)
        for sub in ("world", "meta"):
            target = repo / sub / "something.md"
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("# x\n")
            result = subprocess.run(
                [GIT_BASH, _to_bash_path(repo / "core" / "scripts" / "uncommitted-edits-record.sh")],
                input=_hook_payload(target),
                capture_output=True,
                text=True,
                timeout=10,
                env=_hermetic_env(MIND_AGENT="alpha"),
            )
            assert result.returncode == 0, f"record script crashed: {result.stderr!r}"
        log = repo / "agents" / "alpha" / "session" / "uncommitted-edits.jsonl"
        assert not log.exists() or "world/" not in log.read_text(), \
            f"world/ path was wrongly logged. log={log.read_text() if log.exists() else '(absent)'!r}"
        assert not log.exists() or "meta/" not in log.read_text(), \
            f"meta/ path was wrongly logged. log={log.read_text() if log.exists() else '(absent)'!r}"


# ---------------------------------------------------------------------------
# Clear-on-success tests
# ---------------------------------------------------------------------------


def test_clear_on_success_removes_committed_paths():
    """After a successful commit, committer's OWN uncommitted-edits.jsonl
    has the committed paths removed but keeps non-committed entries."""
    PROJECT_TMP.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=PROJECT_TMP) as td:
        tmp = Path(td)
        repo = _setup_repo(tmp)
        shim = _shim_iteration_commit(tmp)

        # Seed alpha's own log with TWO entries: one we'll commit, one we won't.
        log = repo / "agents" / "alpha" / "session" / "uncommitted-edits.jsonl"
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text(
            '{"file":"core/will-commit.py","mtime":1747145000,"edit_ts":"2026-05-13T12:11:00","goal_id":"g-test"}\n'
            '{"file":"core/wont-commit.py","mtime":1747145001,"edit_ts":"2026-05-13T12:12:00","goal_id":"g-test"}\n'
        )

        # Only create core/will-commit.py on disk so it appears in git status
        target = repo / "core" / "will-commit.py"
        target.write_text("# committed\n")

        result = _run_bash(
            [str(shim), "--goal-id", "g-test-clear-01", "--title", "Apply: alpha goal",
             "--outcome", "deep", "--repo", str(repo)],
            env={"MIND_AGENT": "alpha"},
        )

        assert result.returncode == 0, \
            f"commit failed: stdout={result.stdout!r} stderr={result.stderr!r}"

        # Verify log now contains ONLY the wont-commit entry
        remaining = log.read_text(encoding="utf-8").strip().splitlines()
        assert len(remaining) == 1, \
            f"expected 1 remaining entry, got {len(remaining)}: {remaining!r}"
        assert "wont-commit.py" in remaining[0], \
            f"wrong entry remained: {remaining[0]!r}"
        assert "will-commit.py" not in remaining[0], \
            f"committed entry should be removed: {remaining[0]!r}"


def test_clear_normalizes_absolute_own_log_entry():
    """ regression: the post-commit clear must prune an own-log entry
    stored in LEGACY-ABSOLUTE form (C:/.../repo/core/foo.py), not just relative
    form. The clear compares the entry's `file` against the relative committed
    set; without _normalize_rel_path (the SAME normalizer the two construction
    consumers use, g-115-1180 / g-115-1413, rb-1405 SSOT) an absolute entry
    never string-equals the relative committed path, so it is NEVER pruned and
    persists as a stale record that later false-drops a partner's legitimate
    edit at that path (the g-306-51 stale-record precondition, rb-2186)."""
    PROJECT_TMP.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=PROJECT_TMP) as td:
        tmp = Path(td)
        repo = _setup_repo(tmp)
        shim = _shim_iteration_commit(tmp)

        # Both entries stored ABSOLUTE (legacy form, pre-record.sh drive-letter
        # normalization). will-commit-abs.py is created on disk (committed);
        # wont-commit-abs.py is not (must survive the clear).
        abs_will = (repo / "core" / "will-commit-abs.py").as_posix()
        abs_wont = (repo / "core" / "wont-commit-abs.py").as_posix()
        log = repo / "agents" / "alpha" / "session" / "uncommitted-edits.jsonl"
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text(
            '{"file":"' + abs_will + '","mtime":1747145000,"edit_ts":"2026-05-13T12:11:00","goal_id":"g-test"}\n'
            '{"file":"' + abs_wont + '","mtime":1747145001,"edit_ts":"2026-05-13T12:12:00","goal_id":"g-test"}\n'
        )

        target = repo / "core" / "will-commit-abs.py"
        target.write_text("# committed via absolute-form own-log entry\n")

        result = _run_bash(
            [str(shim), "--goal-id", "g-test-clear-abs-01", "--title", "Apply: alpha goal",
             "--outcome", "deep", "--repo", str(repo)],
            env={"MIND_AGENT": "alpha"},
        )

        assert result.returncode == 0, \
            f"commit failed: stdout={result.stdout!r} stderr={result.stderr!r}"

        remaining = log.read_text(encoding="utf-8").strip().splitlines()
        # The committed absolute entry MUST be pruned; only wont-commit survives.
        assert len(remaining) == 1, \
            f"expected 1 remaining entry (absolute committed entry pruned), got {len(remaining)}: {remaining!r}"
        assert "wont-commit-abs.py" in remaining[0], \
            f"wrong entry remained: {remaining[0]!r}"
        assert "will-commit-abs.py" not in remaining[0], \
            f"committed absolute entry should be removed (normalization gap): {remaining[0]!r}"
