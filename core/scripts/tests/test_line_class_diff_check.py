"""Replays the 6e87b2afb6 /start loss and pins line-class-diff-check's 7 classes ().

THE GOAL. guard-5042 prescribes a line-class diff over front matter, headings,
`Bash:` lines, `**` bold directives, numbered steps, `>` display lines and code
fences; the pre-g-115-10840 tool implemented four of the seven, so the
6e87b2afb6 bulk pass deleted the /start 0-pre branch bodies — list-item procedure
and inline-code command lines — and the tool's clean-per-class report was read
as 'no procedure lost'. This suite pins the fix:

1. BLOB REPLAY — the 6e87b2afb6 pass is replayed blob-to-blob through the real
   CLI: the before blob committed as HEAD in a throwaway repo, the after blob
   in the worktree, `--ref HEAD --json`. The four 0-pre list items and the two
   session-mode-get.sh / stop-checkpoint.sh clear command lines MUST be in the
   removed sets. Blob-to-blob, not live-worktree, on purpose: 5d4f047b52
   later restored four of the six lines into the worktree, so the live diff no
   longer shows the full loss, while the git blobs are the immutable record of
   the pass that was missed.
2. OLD-CLASS PARITY — the four pre-g-115-10840 classes (front matter,
   blockquote, bold_directive, heading) report exactly as the old algorithm
   does on the same inputs; the heading class's only permitted change is that
   it now skips lines inside code fences (the fence-comment false positive,
   g-306-284 occ207).
3. DEFECT SHAPE — a `Bash:` lead-in with no command after it is a DEFECT,
   fenced or not; a `Bash:` line that carries a command is an ordinary class
   line.
"""

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

_SCRIPTS = Path(__file__).resolve().parents[1]
_REPO = Path(__file__).resolve().parents[3]
_TOOL = _SCRIPTS / "line-class-diff-check.py"
_START = ".claude/skills/start/SKILL.md"
_BEFORE_REF = "6e87b2afb6~1"
_AFTER_REF = "6e87b2afb6"

# The six named 0-pre lines the goal's outcome 1 pins: four list items
# carrying a bold lead-in, and the two inline-code command lines. Read from
# the git blobs at module load so a reword of the expectation is visible
# against the immutable record, never copied from a summary.


def _git_show(ref, path=_START):
    r = subprocess.run(["git", "show", f"{ref}:{path}"],
                       capture_output=True, text=True, cwd=_REPO)
    assert r.returncode == 0, (
        "cannot read blob %s:%s — the 6e87b2afb6 history is not in this "
        "clone; the replay test cannot run" % (ref, path))
    return r.stdout


def _stripped_lines(text):
    return [ln.strip() for ln in text.splitlines() if ln.strip()]


def _named_targets():
    before = set(_stripped_lines(_git_show(_BEFORE_REF)))
    after = set(_stripped_lines(_git_show(_AFTER_REF)))
    gone = before - after
    bold = [ln for ln in gone
            if ln.startswith("- **") and
            (ln.startswith("- **Exit 0** (a `stop-checkpoint.json` is present")
             or ln.startswith("- **If current mode == `autonomous`** (the interrupted")
             or ln.startswith("- **Else** (current mode is already `assistant`/`reader`")
             or ln.startswith("- **Exit 1** (the common case — no interrupted"))]
    code = [ln for ln in gone
            if ln.startswith("`MIND_AGENT=<agent-name> bash core/scripts/")
            and ("session-mode-get.sh" in ln or "stop-checkpoint.sh clear" in ln)]
    assert len(bold) == 4, "expected the four 0-pre list items in the blob loss, got %r" % bold
    assert len(code) == 2, "expected the two 0-pre command lines in the blob loss, got %r" % code
    return bold, code


def _load_tool():
    spec = importlib.util.spec_from_file_location("line_class_diff_check", _TOOL)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# The pre- classifier, pasted verbatim from the original
#  implementation: the parity baseline. It must keep matching the
# new tool's four old classes on every input the suite feeds it.
def _classify_old(lines):
    c = {"blockquote": set(), "bold_directive": set(), "heading": set()}
    fm = 0
    if lines and lines[0].strip() == "---":
        for i, ln in enumerate(lines[1:], start=1):
            if ln.strip() == "---":
                fm = i + 1
                break
    for ln in lines:
        s = ln.strip()
        if not s:
            continue
        if s.startswith(">"):
            c["blockquote"].add(s)
        elif s.startswith("**"):
            c["bold_directive"].add(s)
        elif s.startswith("#"):
            c["heading"].add(s)
    return fm, c


def _git(repo, *args):
    r = subprocess.run(["git", "-c", "user.email=test@test", "-c",
                        "user.name=test", *args],
                       capture_output=True, text=True, cwd=repo)
    assert r.returncode == 0, "git %r failed: %s" % (args, r.stderr.strip())
    return r.stdout


@pytest.fixture(scope="module")
def tool():
    return _load_tool()


@pytest.fixture(scope="module")
def blobs():
    return _git_show(_BEFORE_REF), _git_show(_AFTER_REF)


def _commit_baseline(repo, text, relpath):
    p = Path(repo) / relpath
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    _git(repo, "init", "-q")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "baseline")


def _run_cli(repo, relpath, *extra):
    r = subprocess.run([sys.executable, str(_TOOL), relpath, "--ref", "HEAD",
                        *extra],
                       capture_output=True, text=True, cwd=repo)
    return r


class TestBlobReplayZeroPreLoss:
    """Outcome 1 + check 1: the 6e87b2afb6 /start diff, replayed through the
    real CLI, flags the 0-pre list items and command lines."""

    def test_cli_replay_flags_zero_pre_loss(self, tool, blobs, tmp_path):
        before, after = blobs
        relpath = "start/SKILL.md"
        _commit_baseline(tmp_path, before, relpath)
        (tmp_path / relpath).write_text(after, encoding="utf-8")

        r = _run_cli(tmp_path, relpath, "--json")
        assert r.returncode == 1, (
            "replay must be DEFECT (rc=1); got rc=%d\nstdout:\n%s\nstderr:\n%s"
            % (r.returncode, r.stdout[:2000], r.stderr[:500]))
        report = json.loads(r.stdout)
        res = report["results"][0]
        assert res["status"] == "DEFECT"
        delta = res["delta"]
        bold_removed = set(delta["bold_step"]["removed"])
        code_removed = set(delta["inline_code"]["removed"])

        bold_targets, code_targets = _named_targets()
        for t in bold_targets:
            assert t in bold_removed, (
                "0-pre list item invisible to the replayed diff: %r" % t[:80])
        for t in code_targets:
            assert t in code_removed, (
                "0-pre inline-code command line invisible to the replayed diff: %r"
                % t[:80])

    def test_new_classes_carry_no_removed_noise(self, tool, blobs):
        # The classes must NAME the loss: the removed sets are non-empty on
        # exactly the shapes the pass deleted (the 6e87b2afb6 diff removed
        # zero `Bash:`-led lines — its mangled replacements are additions).
        _, c_before, _ = tool.classify(blobs[0].splitlines())
        _, c_after, _ = tool.classify(blobs[1].splitlines())
        assert len(c_before["bold_step"] - c_after["bold_step"]) >= 4
        assert len(c_before["inline_code"] - c_after["inline_code"]) >= 2
        assert c_before["bash_lead_in"] - c_after["bash_lead_in"] == set()


class TestOldClassParity:
    """Outcome 3: the four existing classes report exactly as before."""

    def test_old_classes_identical_on_real_blobs(self, tool, blobs):
        for text in blobs:
            lines = text.splitlines()
            fm_old, old = _classify_old(lines)
            fm_new, new, _bash = tool.classify(lines)
            assert fm_old == fm_new, "front matter count changed"
            for k in ("blockquote", "bold_directive"):
                assert old[k] == new[k], (
                    "%s set changed vs the pre-g-115-10840 algorithm" % k)
            # Heading: identical EXCEPT lines inside code fences, which the
            # new class correctly refuses to count as headings.
            fenced = set()
            in_fence = False
            for ln in lines:
                s = ln.strip()
                if tool.CODE_FENCE.match(s):
                    in_fence = not in_fence
                    continue
                if in_fence and s.startswith("#"):
                    fenced.add(s)
            assert new["heading"] == old["heading"] - fenced
            # Disjointness: a line the new classes count was never counted by
            # the old ones (and the old elif order is untouched).
            for k in ("bash_lead_in", "inline_code", "bold_step"):
                assert new[k].isdisjoint(
                    old["blockquote"] | old["bold_directive"] | old["heading"]), \
                    "class overlap means a line moved between classes: %s" % k

    def test_heading_class_skips_fenced_comments(self, tool):
        text = "\n".join([
            "# Real Heading",
            "```",
            "# Step 0: pseudocode comment",
            "## another pseudocode comment",
            "- **inside the fence this is code, not procedure**",
            "Bash:",
            "```",
            "~~~",
            "# tilde-fence comment",
            "~~~",
            "# Second Real Heading",
        ])
        _, new, bash_new = tool.classify(text.splitlines())
        _, old = _classify_old(text.splitlines())
        assert new["heading"] == {"# Real Heading", "# Second Real Heading"}
        assert len(old["heading"]) == 5  # the false-positive shape this goal removes
        # A `Bash:` inside a fence is still the defect shape (fence state is
        # irrelevant to a broken directive); code lines are not counted.
        assert [ln for _no, ln in bash_new] == ["Bash:"]
        assert new["bold_step"] == set()


class TestCommandlessBashDefect:
    """Outcome 2: a `Bash:` lead-in with no command after it is a DEFECT."""

    def _repo_with_file(self, tmp_path, baseline, worktree, relpath="s/SKILL.md"):
        _commit_baseline(tmp_path, baseline, relpath)
        (tmp_path / relpath).write_text(worktree, encoding="utf-8")
        return tmp_path, relpath

    def test_commandless_bash_is_defect(self, tool, tmp_path, monkeypatch):
        baseline = "\n".join([
            "---", "name: t", "---",
            "",
            "Step 0:",
            "",
            "   Bash: echo normal command",
        ])
        worktree = baseline.replace("   Bash: echo normal command",
                                    "   Bash:").rstrip() + "\n"
        repo, relpath = self._repo_with_file(tmp_path, baseline, worktree)

        # classify-level: the shape is captured, fenced or not.
        _, _new, bash = tool.classify(worktree.splitlines())
        assert [ln for _no, ln in bash] == ["Bash:"]
        _, _old, bash_fenced = tool.classify(
            ("```\n   Bash:\n```\n").splitlines())
        assert [ln for _no, ln in bash_fenced] == ["Bash:"]

        # check-level: the verdict is DEFECT and names the shape.
        monkeypatch.chdir(repo)
        res = tool.check(relpath, "HEAD")
        assert res["status"] == "DEFECT"
        assert res["commandless_bash"] == ["Bash:"]

        # CLI-level: it is printed, not just computed.
        r = _run_cli(repo, relpath)
        assert r.returncode == 1
        assert "COMMANDLESS" in r.stdout
        assert "DEFECT SHAPE: Bash:" in r.stdout

    def test_bash_lead_in_with_command_is_ordinary(self, tool, tmp_path, monkeypatch):
        baseline = "\n".join([
            "---", "name: t", "---",
            "",
            "Step 0:",
        ])
        worktree = baseline + "\n   Bash: echo new command\n"
        repo, relpath = self._repo_with_file(tmp_path, baseline, worktree)

        monkeypatch.chdir(repo)
        res = tool.check(relpath, "HEAD")
        # A `Bash:` line that carries a command is an ordinary class line, and
        # additions never fail the check.
        assert res["status"] == "ok", res
        assert res["commandless_bash"] == []
