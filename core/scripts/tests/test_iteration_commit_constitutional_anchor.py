"""test_iteration_commit_constitutional_anchor.py — regression test for
g-115-13112.

The agent MUST NOT edit the constitutional anchor (`.claude/settings.local.json`
and `core/scripts/settings-structural-validator.{py,sh}` — CLAUDE.md "two-file
settings rule"), and a change to one is a user-authorized maintenance act. But
the loop's whole-tree commit stages every modified path that survives the
filters, and no filter named the anchor. Measured 2026-10-22: two whole-tree
iteration-commit runs staged `.claude/settings.local.json` among 20 paths; the
commit failed only because an unrelated gate refused a `.sh` staged 100644.
The agent's own edit ledger (`session/uncommitted-edits.jsonl`) held records
for the anchor, which is also the evidence that KEEPS a neutral path through
the partner-attribution filters. Had that gate passed, one box's local
permission edit would have been committed, pushed, and pulled by every box.

Fix under test: the root-runtime denylist `case` in iteration-commit.sh lists
the three anchor paths (exact, no glob) and routes them to `skipped_files`.

Production shape (guard-920): a WHOLE-TREE run (no --session-sid) in a scratch
repo where the three anchor files are tracked and modified, each has a ledger
record shaped like the writer's rows (`file`, `mtime`, `edit_ts`, `goal_id`,
`sid`), and team-state answers null so the partner and pre-claim filters are
inert and the denylist is the only thing between the anchor and the index.

Cases:
  1. PATCHED script: the three anchors are absent from the staging plan and
     listed under "skipping sensitive files"; an ordinary modified file AND the
     agent-editable `.claude/settings.json` (the near-miss a glob such as
     `.claude/settings*.json` would have caught) are still staged.
  2. POSITIVE CONTROL: the same run at a copy of the script with the anchor arm
     disabled stages all three — the incident, so case 1 is not vacuous.
  3. iteration-push.sh's self-heal staging cannot reach the anchor. Its only
     `git add` stages the `_heal_stage` array, and a path outside agents/* and
     .mind-data/ joins that array only through the `mergeable_shared` arm, which
     requires `merge=union` or a merge driver registered for the path. This pins
     the attribute, so a later .gitattributes rule covering the anchor fails
     here instead of opening the route silently.

Pattern: subprocess + tempdir + scripted git init, mirroring
test_iteration_commit_foreign_inflight_anchor.py (same shim mechanics).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
REPO_ROOT = CORE_SCRIPTS.parent.parent
ITERATION_COMMIT_SH = CORE_SCRIPTS / "iteration-commit.sh"

PROJECT_TMP = SCRIPT_DIR / "_tmp_iteration_commit_anchor_test"

sys.path.insert(0, str(SCRIPT_DIR))
from _bash_helpers import BASH as GIT_BASH  # noqa: E402

ANCHOR_PATHS = (
    ".claude/settings.local.json",
    "core/scripts/settings-structural-validator.py",
    "core/scripts/settings-structural-validator.sh",
)
ANCHOR_ARM = "|".join(ANCHOR_PATHS) + ")"
ORDINARY = "core/scripts/ordinary-edit.py"
EDITABLE_SETTINGS = ".claude/settings.json"


def _to_bash_path(p) -> str:
    s = str(p).replace("\\", "/")
    if len(s) >= 2 and s[1] == ":":
        s = "/" + s[0].lower() + s[2:]
    return s


def _run_bash(args, env=None, cwd=None):
    cmd = [GIT_BASH] + [_to_bash_path(a) for a in args]
    full_env = dict(os.environ)
    if env:
        full_env.update(env)
    return subprocess.run(cmd, env=full_env, cwd=cwd,
                          capture_output=True, text=True, timeout=30)


def _setup_repo(tmpdir: Path) -> Path:
    repo = tmpdir / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True, timeout=10)
    subprocess.run(["git", "config", "user.email", "test@test.com"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "test"], cwd=repo, check=True)
    subprocess.run(["git", "config", "commit.gpgsign", "false"], cwd=repo, check=True)
    # Ignore nothing the box's user config ignores. With core.excludesFile unset
    # git reads ~/.config/git/ignore, and Claude Code writes
    # **/.claude/settings.local.json there on many boxes. `git add -A` then skips
    # the anchor in silence, and both dry-run tests below fail (measured
    # 2026-11-05, desktop-host). A missing file switches it off.
    subprocess.run(["git", "config", "core.excludesFile", str(tmpdir / "no-user-excludes")],
                   cwd=repo, check=True)
    (repo / "agents").mkdir()
    for a in ("alpha", "zeta"):
        d = repo / "agents" / a
        d.mkdir()
        (d / "self.md").write_text(f"# {a}\n")
    for rel in (*ANCHOR_PATHS, EDITABLE_SETTINGS, ORDINARY):
        f = repo / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("v1\n")
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-qm", "init"], cwd=repo, check=True)
    return repo


def _modify_and_record(repo: Path) -> None:
    """Dirty every tracked file and write a ledger row for each, shaped like
    uncommitted-edits-record.sh's rows (the incident's records carried sid "")."""
    session = repo / "agents" / "alpha" / "session"
    session.mkdir()
    rows = []
    for rel in (*ANCHOR_PATHS, EDITABLE_SETTINGS, ORDINARY):
        f = repo / rel
        f.write_text("v2\n")
        rows.append({"file": rel, "mtime": int(f.stat().st_mtime),
                     "edit_ts": "2026-10-22T20:00:00", "goal_id": "", "sid": ""})
    (session / "uncommitted-edits.jsonl").write_text(
        "".join(json.dumps(r) + "\n" for r in rows))


def _shim_iteration_commit(tmpdir: Path, transform=None) -> Path:
    """Copy iteration-commit.sh beside a team-state-read.sh that answers null
    for every field, so the partner and pre-claim filters stay inert."""
    shim_dir = tmpdir / "scripts"
    shim_dir.mkdir()
    target = shim_dir / "iteration-commit.sh"
    body = ITERATION_COMMIT_SH.read_bytes()
    target.write_bytes(transform(body) if transform else body)
    target.chmod(0o755)
    # iteration-commit.sh sources _python_launcher.sh beside itself ().
    launcher = ITERATION_COMMIT_SH.parent / "_python_launcher.sh"
    (shim_dir / launcher.name).write_bytes(launcher.read_bytes())
    shim = shim_dir / "team-state-read.sh"
    shim.write_text("#!/usr/bin/env bash\necho null\nexit 0\n")
    shim.chmod(0o755)
    return target


def _block_after(text: str, header: str) -> list[str]:
    """The two-space-indented lines directly under the first line containing
    `header` (the shape of both the staging plan and the skipped-files list)."""
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if header in line:
            out = []
            for nxt in lines[i + 1:]:
                if not nxt.startswith("  "):
                    break
                out.append(nxt.strip())
            return out
    return []


def _dry_run(tmp: Path, transform=None):
    repo = _setup_repo(tmp)
    shim = _shim_iteration_commit(tmp, transform)
    _modify_and_record(repo)
    result = _run_bash(
        [str(shim), "--goal-id", "g-test-01", "--title", "Apply: test",
         "--outcome", "deep", "--repo", str(repo), "--dry-run"],
        env={"MIND_AGENT": "alpha"},
    )
    staged = _block_after(result.stdout, "files to stage (git add):")
    skipped = _block_after(result.stderr, "skipping sensitive files:")
    return staged, skipped, result.stderr + result.stdout


def test_anchor_is_skipped_and_ordinary_edits_still_stage():
    """Whole-tree run with all three anchor files modified and ledgered: none
    reaches the staging plan, all three are listed as skipped, and the files
    that MUST stay committable (an ordinary edit, the agent-editable
    settings.json) still stage. Fails against the pre-fix script."""
    PROJECT_TMP.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=PROJECT_TMP) as td:
        staged, skipped, combined = _dry_run(Path(td))
        assert ORDINARY in staged and EDITABLE_SETTINGS in staged, \
            f"staging plan lost a file that must stay committable. combined={combined!r}"
        for rel in ANCHOR_PATHS:
            assert rel not in staged, \
                f"anchor {rel} is in the staging plan. combined={combined!r}"
            assert rel in skipped, \
                f"anchor {rel} is not listed as skipped. combined={combined!r}"


def test_positive_control_arm_disabled_stages_the_anchor():
    """The same run at a copy of the script with the anchor arm disabled stages
    all three anchors: the incident reproduces, so the test above is not
    vacuous. The replace is asserted, so rewording the arm fails this control
    loudly instead of turning it into a no-op."""
    def disable_arm(body: bytes) -> bytes:
        assert ANCHOR_ARM.encode() in body, "anchor arm not found in iteration-commit.sh"
        return body.replace(ANCHOR_ARM.encode(), b"__anchor-arm-disabled__)")

    PROJECT_TMP.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=PROJECT_TMP) as td:
        staged, skipped, combined = _dry_run(Path(td), transform=disable_arm)
        for rel in ANCHOR_PATHS:
            assert rel in staged, \
                f"control did not reproduce the incident for {rel}. combined={combined!r}"
            assert rel not in skipped, \
                f"control listed {rel} as skipped. combined={combined!r}"


def test_selfheal_route_to_the_anchor_stays_closed():
    """The only `git add` in iteration-push.sh stages the `_heal_stage` array;
    a path outside agents/* and .mind-data/ joins it only when its `merge`
    attribute is `union` or names a registered driver. The anchor paths carry
    no such attribute. The control path proves the probe reports a rule when
    one applies."""
    def merge_attrs(*paths):
        r = subprocess.run(["git", "check-attr", "merge", "--", *paths],
                           cwd=REPO_ROOT, capture_output=True, text=True, timeout=10)
        assert r.returncode == 0, f"git check-attr failed: {r.stderr!r}"
        out = {}
        for line in r.stdout.splitlines():
            path, _attr, value = line.split(": ", 2)
            out[path] = value
        return out

    control = "agents/alpha/experience.jsonl"
    assert merge_attrs(control) == {control: "ayoai-ledger"}, \
        "control path no longer carries its merge rule; the probe cannot be trusted"
    assert merge_attrs(*ANCHOR_PATHS) == {p: "unspecified" for p in ANCHOR_PATHS}, \
        "a merge attribute now covers the anchor: iteration-push self-heal can stage it"


if __name__ == "__main__":
    test_anchor_is_skipped_and_ordinary_edits_still_stage()
    test_positive_control_arm_disabled_stages_the_anchor()
    test_selfheal_route_to_the_anchor_stays_closed()
    print("All 3 tests passed.")
