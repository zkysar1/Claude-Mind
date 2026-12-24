"""A command that changes something does nothing on --help, and refuses an argument it does not know.

THE DEFECT. Each wrapper below ended its argument loop in `*) shift;;`, or looked at no
argument at all. A token it did not know was dropped, and the command ran for real with
exit status 0:

    history-prune.sh --help, --dryrun                   deleted old history snapshots
    team-state-retire.sh --agent <name> --dryrun        retired the agent
    aspirations-rehome-recurring-backfill.sh --dryrun   moved the archived goals
    meta-transfer.sh import --input <f> --dryrun        merged the bundle into the strategies
    skill-quality-score.sh score ... --dryrun           recorded the grades
    wm-init.sh --help                                   replaced working memory with a blank one
    wm-reset.sh --help                                  emptied working memory
    wm-clear-identity.sh --help                         cleared the session's identity fields
    curriculum-promote.sh --help                        moved the agent up a stage
    session-manifest-clear.sh --help                    took away a running session's identity files
    reflection-cadence-stamp.sh --help                  stamped a reflection in the mode "--help"

`wm-prune.sh --help` ran five recorded real prunes before it was repaired (g-378-12659),
so nobody has to imagine a caller who types this.

WHY A STUBBED RUNTIME. As in test_wm_prune_clear_argv_strict.py: each script is copied
beside a stub `_runtime.sh` that records the request and sends nothing, so a revert turns
these tests red and changes no state. `calls == []` proves something only because the
first two tests show that the same stub records the request of a call that is right.

rc == 2 EXACTLY, not `!= 0`: see the header of _argv_strict.sh.
"""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[2].parent
SCRIPTS = PROJECT_ROOT / "core" / "scripts"

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from _runtime_bash import bash_cmd  # noqa: E402

# wrapper -> (arguments that make it act, the one request it then sends)
ACTS = {
    "history-prune.sh": ([], "POST /v1/history/prune --query"),
    "team-state-retire.sh": (
        ["--agent", "agent-z", "--source", "why"],
        "POST /v1/team-state/retire-agent --query agent=agent-z&source=why"),
    "aspirations-rehome-recurring-backfill.sh": (
        ["--source", "agent", "--target", "asp-9"],
        "POST /v1/aspirations/rehome-recurring-backfill --query source=agent&dry_run=false&rehome_target=asp-9"),
    "meta-transfer.sh": (
        ["import", "--input", "b.yaml"],
        'POST /v1/meta/transfer-import --body-string {"input": "b.yaml"}'),
    "skill-quality-score.sh": (
        ["score", "--skill", "s", "--goal", "g-1"],
        'POST /v1/skill-quality/score --body-string {"skill": "s", "goal": "g-1"}'),
    "wm-init.sh": ([], "POST /v1/wm/init"),
    "wm-reset.sh": ([], "POST /v1/wm/reset"),
    "wm-clear-identity.sh": ([], "POST /v1/wm/clear-identity"),
    "curriculum-promote.sh": ([], "POST /v1/curriculum/promote"),
}
WRAPPERS = list(ACTS)

# The request of the same call with --dry-run added. The other four have no preview.
PREVIEW = {
    "history-prune.sh": "POST /v1/history/prune --query dry_run=1",
    "team-state-retire.sh":
        "POST /v1/team-state/retire-agent --query agent=agent-z&source=why&dry_run=true",
    "aspirations-rehome-recurring-backfill.sh":
        "POST /v1/aspirations/rehome-recurring-backfill --query source=agent&dry_run=true&rehome_target=asp-9",
    "meta-transfer.sh":
        'POST /v1/meta/transfer-import --body-string {"input": "b.yaml", "dry_run": true}',
    "skill-quality-score.sh":
        'POST /v1/skill-quality/score --body-string {"skill": "s", "goal": "g-1", "dry_run": true}',
}

# Records every request and answers it; nothing else exists, so a wrapper that
# reaches for more fails here instead of touching a daemon.
_STUB_RUNTIME = """\
rt_call() { printf '%s\\n' "$*" >> "$STUB_CALLS"; printf '%s' '{"ok":true,"slots":1}'; return 0; }
rt_python_launcher() { printf '%s' "$STUB_PY"; }
rt_try_autospawn() { return 1; }
rt_no_daemon_error() { echo "stub: no daemon" >&2; exit 1; }
rt_url_encode() { printf '%s' "$1"; }
rt_judge_provenance() { RT_JUDGE_MODEL=""; RT_JUDGE_HARNESS=""; }
"""


@pytest.fixture
def stub_tree(tmp_path):
    scripts = tmp_path / "core" / "scripts"
    scripts.mkdir(parents=True)
    for name in WRAPPERS + ["_argv_strict.sh"]:
        shutil.copy(SCRIPTS / name, scripts / name)
    # newline="\n": a CRLF stub would break bash on a Windows checkout.
    with open(scripts / "_runtime.sh", "w", encoding="utf-8", newline="\n") as fh:
        fh.write(_STUB_RUNTIME)
    return tmp_path


def _run(stub_tree, wrapper, argv):
    calls = stub_tree / "calls.log"
    calls.write_text("", encoding="utf-8")
    env = dict(os.environ)
    env["STORAGE_BACKEND"] = "local"
    env["STUB_CALLS"] = calls.as_posix()
    env["STUB_PY"] = "py -3" if shutil.which("py") else "python3"
    r = subprocess.run(
        bash_cmd(stub_tree / "core" / "scripts" / wrapper, *argv),
        capture_output=True,
        text=True,
        input="",
        env=env,
        cwd=str(stub_tree),
        timeout=60,
    )
    recorded = [c.strip() for c in calls.read_text(encoding="utf-8").splitlines() if c.strip()]
    return r, recorded


@pytest.mark.parametrize("wrapper", WRAPPERS)
def test_the_right_call_still_sends_its_one_request(stub_tree, wrapper):
    argv, request = ACTS[wrapper]
    r, calls = _run(stub_tree, wrapper, argv)
    assert r.returncode == 0, r.stderr
    assert calls == [request]


@pytest.mark.parametrize("wrapper", list(PREVIEW))
def test_dry_run_still_asks_for_a_preview(stub_tree, wrapper):
    r, calls = _run(stub_tree, wrapper, ACTS[wrapper][0] + ["--dry-run"])
    assert r.returncode == 0, r.stderr
    assert calls == [PREVIEW[wrapper]]


@pytest.mark.parametrize("flag", ["-h", "--help"])
@pytest.mark.parametrize("wrapper", WRAPPERS)
def test_help_prints_the_usage_and_sends_nothing(stub_tree, wrapper, flag):
    for argv in ([flag], ACTS[wrapper][0] + [flag]):
        r, calls = _run(stub_tree, wrapper, argv)
        assert r.returncode == 0, f"{wrapper} {argv} returned {r.returncode}\n{r.stderr}"
        assert "Usage:" in r.stdout and wrapper in r.stdout, r.stdout
        assert calls == [], f"{wrapper} {argv} acted: {calls}"


@pytest.mark.parametrize("bad", ["--dryrun", "--dry_run", "--dry-runn", "-n", "stray"])
@pytest.mark.parametrize("wrapper", WRAPPERS)
def test_an_unknown_argument_is_refused_and_sends_nothing(stub_tree, wrapper, bad):
    r, calls = _run(stub_tree, wrapper, ACTS[wrapper][0] + [bad])
    assert r.returncode == 2, (
        f"{wrapper} {bad} returned {r.returncode}, expected 2.\n"
        f"stdout={r.stdout!r}\nstderr={r.stderr!r}")
    assert calls == [], f"{wrapper} {bad} acted: {calls}"
    assert f"'{bad}'" in r.stderr and "Accepted flags:" in r.stderr, r.stderr
    assert r.stdout == "", r.stdout


@pytest.mark.parametrize("wrapper", [w for w in WRAPPERS if w not in PREVIEW])
def test_dry_run_is_refused_where_there_is_no_preview(stub_tree, wrapper):
    """Asking for a preview that does not exist must not run the real thing."""
    r, calls = _run(stub_tree, wrapper, ["--dry-run"])
    assert r.returncode == 2, r.stderr
    assert calls == [], f"{wrapper} --dry-run acted: {calls}"


SWALLOWED = [
    ("team-state-retire.sh", ["--agent", "agent-z", "--source", "--dry-run"]),
    ("team-state-retire.sh", ["--agent", "agent-z", "--author", "--dry-run"]),
    ("aspirations-rehome-recurring-backfill.sh", ["--target", "--dry-run"]),
    ("meta-transfer.sh", ["import", "--input", "--dry-run"]),
    ("skill-quality-score.sh", ["score", "--skill", "s", "--goal", "--dry-run"]),
]


@pytest.mark.parametrize("wrapper,argv", SWALLOWED,
                         ids=[f"{w}-{a[-2]}" for w, a in SWALLOWED])
def test_dry_run_is_never_taken_for_another_flags_value(stub_tree, wrapper, argv):
    r, calls = _run(stub_tree, wrapper, argv)
    assert r.returncode == 2, r.stderr
    assert calls == [], f"{wrapper} {argv} acted: {calls}"


@pytest.mark.parametrize("argv", [["--target"], ["--target", ""], ["--source"], ["--source", ""]],
                         ids=["target", "target-empty", "source", "source-empty"])
def test_an_option_without_a_value_moves_no_goal(stub_tree, argv):
    """The daemon picks the target itself when it gets none, so `--target` alone moved the goals there."""
    r, calls = _run(stub_tree, "aspirations-rehome-recurring-backfill.sh", argv)
    assert r.returncode == 2 and f"{argv[0]} needs a value" in r.stderr, r.stderr
    assert calls == [], f"{argv} acted: {calls}"


# Two scripts without a daemon call: they load _paths.sh and go to work. Its stub records that and ends the script.
LOCAL = {"session-manifest-clear.sh": [], "reflection-cadence-stamp.sh": ["full-cycle"]}


@pytest.mark.parametrize("bad", ["--help", "-h", "--dry-run", "--dryrun"])
@pytest.mark.parametrize("script", list(LOCAL))
def test_a_local_script_reads_its_arguments_before_it_does_anything(stub_tree, script, bad):
    shutil.copy(SCRIPTS / script, stub_tree / "core" / "scripts" / script)
    with open(stub_tree / "core" / "scripts" / "_paths.sh", "w", encoding="utf-8", newline="\n") as fh:
        fh.write('echo loaded >> "$STUB_CALLS"; exit 0\n')
    assert _run(stub_tree, script, LOCAL[script])[1] == ["loaded"], "the stub no longer sees the script go to work"
    r, calls = _run(stub_tree, script, [bad])
    helped = script == "session-manifest-clear.sh" and bad in ("--help", "-h")
    assert r.returncode == (0 if helped else 2), r.stdout + r.stderr
    assert "sage:" in r.stdout + r.stderr or "Accepted flags:" in r.stderr, r.stdout + r.stderr
    assert calls == [], f"{script} {bad} went to work"


@pytest.mark.parametrize("wrapper", WRAPPERS)
def test_the_arguments_are_read_before_the_runtime_is_loaded(wrapper):
    """If the order flips, a daemon failure masks the refusal."""
    text = (SCRIPTS / wrapper).read_text(encoding="utf-8")
    strict = text.index('source "$CORE_ROOT/scripts/_argv_strict.sh"')
    refusal = text.index("argv_strict_refuse_unknown \"$(basename")
    runtime = text.index('source "$CORE_ROOT/scripts/_runtime.sh"')
    assert strict < refusal < runtime
