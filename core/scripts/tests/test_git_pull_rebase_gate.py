"""Pin : the Layer-A gate refusing worker Bodies' git REBASE.

A rebase rewrites the carrier tip out of reach and wedges every carrier push
(incidents zc-10 / zc-05, 2026-12-17). These tests exercise the gate in the
LITERAL production shape (guard-920): Claude Code's PreToolUse stdin JSON, answered
with empty stdout (approve) or a deny payload — exit code 0 either way.

Every rebase mechanism class the predicate names is pinned (a rebase is a MECHANISM
CLASS, not one flag — rb-5390 / guard-901), plus the false-positive surface that
matters most: a plain `git pull` (the safe alternative the gate recommends), prose
inside a quoted -m message that MENTIONS rebase, and `git log -r` / `git rebase`
words in grep patterns must not trip the predicate.

The override ledger is redirected to a tmp path via GIT_PULL_REBASE_LEDGER so a
test run leaves no residue in the real store.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

GATE = Path(__file__).resolve().parents[1] / "git-pull-rebase-gate.py"


def _run(command: str, tool_name: str = "Bash", ledger: Path | None = None):
    payload = {"tool_name": tool_name, "tool_input": {"command": command}}
    env = os.environ.copy()
    if ledger is not None:
        env["GIT_PULL_REBASE_LEDGER"] = str(ledger)
    proc = subprocess.run(
        [sys.executable, str(GATE)],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        timeout=60,
        env=env,
    )
    assert proc.returncode == 0, proc.stderr  # hook contract: never non-zero
    return proc.stdout.strip()


def _is_deny(stdout: str) -> bool:
    if not stdout:
        return False
    d = json.loads(stdout)
    return d["hookSpecificOutput"]["permissionDecision"] == "deny"


def _reason(stdout: str) -> str:
    return json.loads(stdout)["hookSpecificOutput"]["permissionDecisionReason"]


# ── Form 1: a rebase command directly ─────────────────────────────────────

def test_git_rebase_denied():
    out = _run("git rebase main")
    assert _is_deny(out)
    assert "g-378-19153" in _reason(out)
    assert "worker-own-merge.sh start" in _reason(out)


def test_git_dash_c_dir_rebase_denied():
    out = _run("git -C /somewhere rebase main")
    assert _is_deny(out)


def test_git_config_long_form_rebase_denied():
    out = _run("git --config pull.rebase=true rebase main")
    assert _is_deny(out)


def test_rebase_after_separator_denied():
    out = _run("git status; git rebase main")
    assert _is_deny(out)


def test_rebase_on_its_own_line_denied():
    out = _run("git log --oneline\n    git rebase main")
    assert _is_deny(out)


# ── Form 2: pull --rebase / -r / --rebase=<val> ───────────────────────────

def test_pull_rebase_denied():
    out = _run("git pull --rebase")
    assert _is_deny(out)
    assert "--rebase" in _reason(out)


def test_pull_short_r_denied():
    out = _run("git pull -r")
    assert _is_deny(out)


def test_pull_rebase_eq_val_denied():
    out = _run("git pull --rebase=true")
    assert _is_deny(out)


def test_pull_prune_rebase_cluster_denied():
    out = _run("git pull -pr")
    assert _is_deny(out)


def test_pull_rebase_false_approved():
    assert _run("git pull --rebase=false") == ""


def test_pull_rebase_off_approved():
    assert _run("git pull --rebase=off") == ""


# ── Form 3: -c pull.rebase=<true> pull ────────────────────────────────────

def test_dash_c_pull_rebase_pull_denied():
    out = _run("git -c pull.rebase=true pull")
    assert _is_deny(out)


def test_dash_c_glued_pull_rebase_pull_denied():
    out = _run("git -c=pull.rebase=true pull")
    assert _is_deny(out)


def test_dash_c_pull_rebase_false_approved():
    assert _run("git -c pull.rebase=false pull") == ""


def test_dash_c_unrelated_config_pull_approved():
    assert _run("git -c user.name=x pull") == ""


# ── Form 4: GIT_CONFIG_KEY_N / GIT_CONFIG_PARAMETERS ──────────────────────

def test_git_config_key_pull_rebase_denied():
    out = _run("GIT_CONFIG_KEY_0=pull.rebase GIT_CONFIG_VALUE_0=true git pull")
    assert _is_deny(out)


def test_git_config_key_glued_pull_rebase_denied():
    out = _run("GIT_CONFIG_KEY_0=pull.rebase=true git pull")
    assert _is_deny(out)


def test_git_config_parameters_pull_rebase_denied():
    out = _run("GIT_CONFIG_PARAMETERS='pull.rebase=true' git pull")
    assert _is_deny(out)


def test_git_config_key_other_key_approved():
    assert _run("GIT_CONFIG_KEY_0=user.name git pull") == ""


# ── False-positive surface ────────────────────────────────────────────────

def test_plain_pull_approved():
    # The safe alternative the gate recommends — must NOT trip.
    assert _run("git pull") == ""


def test_plain_push_approved():
    assert _run("git push origin main") == ""


def test_rebase_word_in_commit_message_approved():
    out = _run('git commit -m "do not rebase; fold instead"')
    assert out == ""


def test_rebase_word_in_grep_pattern_approved():
    out = _run("grep -rn 'git rebase' docs/")
    assert out == ""


def test_git_log_dash_r_approved():
    # -r belongs to `git log` (range), not a rebase.
    assert _run("git log -r main") == ""


def test_non_git_command_approved():
    assert _run("ls -la") == ""


def test_other_tool_name_approved():
    assert _run("git rebase main", tool_name="Read") == ""


# ── Override hatch ────────────────────────────────────────────────────────

def test_override_with_justification_approves_and_logs(tmp_path):
    ledger = tmp_path / "overrides.jsonl"
    out = _run(
        'GIT_PULL_REBASE_OVERRIDE="repairing wedged checkout" git rebase main',
        ledger=ledger,
    )
    assert out == ""
    assert ledger.exists()
    rows = [json.loads(line) for line in ledger.read_text().splitlines() if line]
    assert len(rows) == 1
    assert rows[0]["justification"] == "repairing wedged checkout"


def test_override_empty_justification_denied(tmp_path):
    ledger = tmp_path / "overrides.jsonl"
    out = _run('GIT_PULL_REBASE_OVERRIDE="" git rebase main', ledger=ledger)
    assert _is_deny(out)
    assert "EMPTY" in _reason(out)


def test_override_rebase_quit_repair_path_denied_without_override(tmp_path):
    # `git rebase --quit` still matches the mechanism class; the rule sends
    # the repair through worker-own-merge.sh start, which runs the quit itself.
    out = _run("git rebase --quit")
    assert _is_deny(out)

# --- command boundaries, comments and short clusters (fresh-eyes review of this gate) ---
# A blank line, CRLF, a leading newline or a backslash continuation used to land the `;`
# one token late (`cd /repo ; git ; pull --rebase`), and an apostrophe in a comment line
# unbalanced the quotes so the whole command was approved. Every shape in the first list was
# APPROVED before the fix; the second list pins that the pre-pass adds no false positive.
@pytest.mark.parametrize("command", [
    "cd /opt/repo\n\ngit pull --rebase origin main",
    "cd /repo\r\ngit pull --rebase\r\n",
    "\ngit pull --rebase",
    "git status\n\n\ngit rebase main",
    "git fetch origin && \\\n  git rebase origin/main",
    "git pull \\\n--rebase origin main",
    "# don't force push\ngit pull --rebase",
    "git pull -rXours origin main",
    "git pull -4r origin main",  # -4 (--ipv4) is a flag, so r still rebases (git 2.43)
])
def test_multiline_comment_and_cluster_shapes_denied(command):
    assert _is_deny(_run(command))


@pytest.mark.parametrize("command", [
    "git commit -m 'line one\ngit pull --rebase\nline three'",
    "git commit -m \"don't git rebase here\"",
    "# git pull --rebase is refused by the gate\ngit status",
    "git pull -Xours origin main",
    "git pull -Xtheirs",
    "git pull -srecursive origin main",
    "git pull -Sr origin main",  # -S takes the rest as its key id: no rebase (git 2.43)
])
def test_quoted_newlines_comments_and_value_clusters_allowed(command):
    assert not _is_deny(_run(command))


# ── Gaps closed 2026-12-18 ──
# Before this fix the gate let every command below through. The option, config,
# alias and autoSetupRebase forms were measured to rebase with real git 2.43 in a
# scratch repo with a diverged local commit (HEAD held the remote commit and no
# merge commit). The wrapper forms run one of those same git commands.

REBASING_FORMS = [
    # an alias to plain pull, with the rebase flag given at the call (research desk,
    # 2026-12-18: all four were allowed on the first version of this fix)
    "git -c alias.p=pull p --rebase",
    "git config alias.p pull && git p -r",
    "git -c alias.p='!git pull' p -r",
    "export GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=pull.rebase GIT_CONFIG_VALUE_0=true; git pull",
    "export GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=alias.p GIT_CONFIG_VALUE_0=pull; git p --rebase",
    "command -p git pull --rebase",
    "exec -a mygit git pull --rebase",
    # git accepts any unambiguous prefix of a long option (--re is ambiguous)
    "git pull --reb origin main",
    "git pull --reba origin main",
    "git pull --rebas=true origin main",
    # bare -c key means true; branch.<name>.rebase does what pull.rebase does
    "git -c pull.rebase pull",
    "git -c branch.main.rebase=true pull",
    "git --config-env=pull.rebase=R pull",
    "GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=branch.main.rebase GIT_CONFIG_VALUE_0=true git pull",
    "GIT_CONFIG_PARAMETERS=\"'branch.main.rebase'='true'\" git pull",
    # a persistent setting followed by a plain pull
    "git config pull.rebase true && git pull",
    "git config --local pull.rebase merges",
    "git config --global pull.rebase true",
    "git config set pull.rebase true",
    "git config branch.main.rebase true",
    "git -C repo config pull.rebase true",
    "git config branch.autoSetupRebase always",
    # an alias that runs a rebasing pull
    'git config alias.up "pull --rebase"',
    'git -c alias.up="pull --rebase" up',
    "git -c alias.up='!git pull --rebase' up",
    # git reached through a shell keyword, a group or a wrapper command
    "(git rebase main)",
    "{ git rebase main; }",
    "if true; then git rebase main; fi",
    "echo $(git rebase main)",
    "echo `git pull --rebase`",
    "env git rebase main",
    "env GIT_DIR=x git pull --rebase",
    "command git rebase main",
    "exec git pull -r",
    "nohup git rebase main",
    "time git rebase main",
    "sudo git rebase main",
    "timeout 60 git pull --rebase",
    "! git rebase main",
    "bash -c 'git rebase main'",
    'sh -c "git pull --rebase"',
    "eval 'git rebase main'",
    # the dashed program name
    '"$(git --exec-path)/git-rebase" main',
]


@pytest.mark.parametrize("command", REBASING_FORMS)
def test_measured_rebasing_form_denied(command):
    assert _is_deny(_run(command)), command


SAFE_FORMS = [
    "git config alias.p pull && git p",
    "git -c alias.st=status st -r",
    "git config alias.p 'pull --ff-only' && git p",
    "export FOO=1; git pull",
    "command -v git",
    "git pull --no-rebase",
    "git pull --no-reb",
    "git pull --reb=false",
    "git -c pull.rebase= pull",
    "git -c pull.rebase=no pull",
    "GIT_CONFIG_KEY_0=pull.rebase GIT_CONFIG_VALUE_0=false git pull",
    "git -c branch.main.rebase=false pull",
    "git -c pull.rebase=true fetch",
    "git config pull.rebase false",
    "git config --get pull.rebase",
    "git config pull.rebase",
    "git config --unset pull.rebase",
    "git config unset branch.main.rebase",
    "git config branch.autoSetupRebase never",
    'git config alias.st "status --short"',
    "git config user.name rebase",
    "git pull -Xrenormalize",
    "sudo grep -rn git rebase.md",
    "bash -c 'git pull'",
    "env git pull",
    "echo git rebase main",
]


@pytest.mark.parametrize("command", SAFE_FORMS)
def test_safe_form_approved(command):
    assert _run(command) == "", command
