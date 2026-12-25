"""Behavioural tests for the piped-wrapper gate (guard-1451: subprocess, not import).

Every refused shape below was observed in the transcript corpus (g-115-14082) or is named by a guardrail
(guard-3257, guard-6457, guard-3293, guard-4361); every allowed shape is a negative control the predicate must
leave alone. The gate runs the way the hook runs it: a real process, a real JSON payload on stdin.
"""

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPT_DIR))
from _piped_wrapper_predicate import MAX_TEXT, classify, decide, early_exit  # noqa: E402
from _bash_helpers import BASH  # noqa: E402

GATE = SCRIPT_DIR / "piped-wrapper-gate.py"
WRAPPER = SCRIPT_DIR / "piped-wrapper-gate.sh"
AUDIT = SCRIPT_DIR / "piped-wrapper-audit.py"
REGISTRY = SCRIPT_DIR.parent / "config" / "hook-registry.json"
HELPER = SCRIPT_DIR / "_hook_bash_cheap.sh"

REFUSED = [
    ("recurring-close through cut and head (2026-11-03)", 'bash core/scripts/recurring-close.sh g-353-03 routine --source agent --summary "x" 2>&1 | cut -c1-260 | head -60'),
    ("recurring-close into head -c 9000 (2026-11-22)", 'recurring-close.sh g-001-10 routine --source agent --summary "t" 2>&1 | head -c 9000'),
    ("iteration-close verify into tail (guard-3257)", 'bash core/scripts/iteration-close.sh --phase verify --goal g-1 --status completed --source world --outcome deep --summary "x" 2>&1 | tail -18'),
    ("iteration-close productivity-check into head (2026-11-04)", "bash core/scripts/iteration-close.sh --phase productivity-check 2>&1 | head -60"),
    ("verify-preflight into tail", "bash core/scripts/verify-preflight.sh --goal g-1 --source world --summary-file $N 2>&1 | tail -15; echo rc=$?"),
    ("verify-preflight into grep", 'bash core/scripts/verify-preflight.sh --goal g-1 --source world 2>&1 | grep -E "PASS|FAIL" | head -3'),
    ("run-full-suite into tail", "bash core/scripts/run-full-suite.sh 2>&1 | tail -40"),
    ("through a timeout launcher", "timeout 600 bash core/scripts/run-full-suite.sh 2>&1 | tail -5"),
    ("claim into head -c (2026-11-18)", "bash core/scripts/aspirations-claim.sh g-1 foxtrot --source world --start 2>&1 | head -c 300"),
    ("claim-top into head", "py -3 core/scripts/worker_execute.py claim-top --top 10 2>&1 | head -c 3000"),
    ("write wrapper into head -3 (guard-3293)", "echo '{\"goal_id\":\"g-1\"}' | bash core/scripts/wm-append.sh exp_capture | head -3"),
    ("counter incrementer into head -c (guard-3293)", "bash core/scripts/guardrails-increment.sh guard-1 utilization.times_active 2>&1 | head -c 300"),
    ("push into grep then head (2026-11-04)", 'bash core/scripts/iteration-push.sh --no-push 2>&1 | grep -E "ESCALATION|MERGE" | head -3'),
    ("utilization-feedback into head -c (2026-11-04)", "bash core/scripts/utilization-feedback.sh --goal g-1 --helpful rb-1 2>&1 | head -c 1500"),
    ("a bare push does the push", "bash core/scripts/iteration-push.sh 2>&1 | head -5"),
    ("dispose into head (2026-11-16)", "bash core/scripts/iteration-open.sh --dispose g-1 2>&1 | head -5"),
    ("write wrapper into grep -q", "bash core/scripts/aspirations-update-goal.sh g-1 status completed 2>&1 | grep -q completed"),
    ("write wrapper into sed with q", "bash core/scripts/board-post.sh --channel c 2>&1 | sed -n '1,3p;3q'"),
    ("inside bash -c", "bash -c 'bash core/scripts/iteration-close.sh --phase verify | tail -3'"),
    ("inside a command substitution", 'X=$(bash core/scripts/iteration-close.sh --phase verify 2>&1 | tail -3); echo "$X"'),
    ("inside a loop", "for g in a b; do bash core/scripts/iteration-close.sh --goal $g | head -3; done"),
    ("operator at the end of the line", "bash core/scripts/verify-preflight.sh --goal g-1 2>&1 |\n  tail -20"),
    ("the |& form", "bash core/scripts/iteration-close.sh --goal g |& tail -5"),
    ("subshell group", "(cd x && bash core/scripts/iteration-close.sh y) | head"),
]

ALLOWED = [
    ("redirect to a file, read afterwards", 'bash core/scripts/recurring-close.sh g routine > "$F" 2>&1; rc=$?; tail -n 40 "$F"'),
    ("stdout redirected before the pipe", "bash core/scripts/iteration-close.sh --phase verify --goal g > out.log | tail"),
    ("wrapper is the last stage", "echo '{\"a\":1}' | bash core/scripts/wm-append.sh exp_capture"),
    ("write wrapper into a reader that reads to EOF", "bash core/scripts/wm-append.sh exp_capture 2>&1 | tail -3"),
    ("write wrapper into grep -c", "bash core/scripts/aspirations-claim.sh g foxtrot --source world --start 2>&1 | grep -c x"),
    ("script only named: cat", "cat core/scripts/iteration-close.sh | head -50"),
    ("script only named: grep", "grep -n foo core/scripts/recurring-close.sh | head"),
    ("syntax check", "bash -n core/scripts/recurring-close.sh | head"),
    ("--help", "bash core/scripts/iteration-close.sh --help 2>&1 | head -60"),
    ("bare call prints its usage", "bash core/scripts/wm-append.sh 2>&1 | head -8"),
    ("--dry-run", "bash core/scripts/goal-precondition-set.sh g --source world --entry-file f --dry-run 2>&1 | head -c 700"),
    ("quoted text", 'echo "bash core/scripts/iteration-close.sh x | tail"'),
    ("comment", "ls # bash core/scripts/iteration-close.sh x | tail"),
    ("heredoc body", "cat > f <<'EOF'\nbash core/scripts/iteration-close.sh x | tail\nEOF\necho ok"),
    ("unlisted script", "bash core/scripts/retrieve.sh --category x | head -5"),
    ("worker_execute subcommand that only reads", "py -3 core/scripts/worker_execute.py entry-brief g-1 | head -c 3000"),
    ("iteration-open without --dispose is a battery run", "bash core/scripts/iteration-open.sh 2>&1 | head -50"),
    ("a later statement, not the same pipeline", "bash core/scripts/iteration-close.sh --goal g; echo done | head -1"),
]


def _run(payload):
    return subprocess.run([sys.executable, str(GATE)], input=json.dumps(payload), capture_output=True, text=True)


def _payload(text, tool="Bash"):
    return {"tool_name": tool, "tool_input": {"command": text}}


def _denied(r):
    if r.returncode != 0 or not r.stdout.strip():
        return False
    return json.loads(r.stdout).get("hookSpecificOutput", {}).get("permissionDecision") == "deny"


def test_gate_never_exits_nonzero_even_on_garbage():
    """Fail-open contract: the gate must never break the calling tool."""
    r = subprocess.run([sys.executable, str(GATE)], input="not json", capture_output=True, text=True)
    assert r.returncode == 0


def test_unrelated_tool_is_approved_untouched():
    assert not _denied(_run(_payload("bash core/scripts/iteration-close.sh x | tail", tool="SomeOtherTool")))


def test_override_token_bypasses_a_refused_shape():
    cmd = "bash core/scripts/iteration-close.sh --phase verify | tail -3"
    assert _denied(_run(_payload(cmd)))
    assert not _denied(_run(_payload(cmd + "  # PIPED_WRAPPER_OVERRIDE: the line is quoted documentation")))


@pytest.mark.parametrize("label,cmd", REFUSED, ids=[x[0] for x in REFUSED])
def test_gate_refuses_the_observed_shapes(label, cmd):
    r = _run(_payload(cmd))
    assert _denied(r), label
    reason = json.loads(r.stdout)["hookSpecificOutput"]["permissionDecisionReason"]
    assert "agents/$MIND_AGENT/temp/scratch/$MIND_SID" in reason and "PIPED_WRAPPER_OVERRIDE" in reason


@pytest.mark.parametrize("piped,script", [
    ('bash core/scripts/recurring-close.sh g-1 routine --source agent --summary "t" 2>&1 | tail -5', "recurring-close.sh"),
    ("bash core/scripts/iteration-open.sh --dispose g-1 2>&1 | head -5", "iteration-open.sh")], ids=["close", "store write"])
def test_the_refusal_of_one_piped_part_says_that_the_whole_call_did_not_run(piped, script):
    """Judged run 6, 2026-12-24: a call of three parts was refused for its last one. The Mind's context was compacted right
    after it, the Mind repeated that part alone, and its closing step never ran. Nothing had said what became of the others."""
    r = _run(_payload(f"bash core/scripts/completion-report.sh gather --since 1h > report.md && echo written && {piped}"))
    assert _denied(r)
    reason = json.loads(r.stdout)["hookSpecificOutput"]["permissionDecisionReason"]
    assert reason.startswith(f"REFUSED: {script} "), "the audit counts refusals by the script named here"
    assert "none of the commands in this call ran" in reason and "Run the whole call again" in reason
    assert "the same command" not in reason


@pytest.mark.parametrize("label,cmd", ALLOWED, ids=[x[0] for x in ALLOWED])
def test_gate_leaves_the_negative_controls_alone(label, cmd):
    assert not _denied(_run(_payload(cmd))), label


def test_fixture_close_wrapper_piped_into_head_1_is_refused():
    """ outcome 2: the close wrapper with stdout piped into head -1 meets the refusal, naming the wrapper."""
    for cmd in ('bash core/scripts/recurring-close.sh g-353-03 routine --source agent --summary "x" 2>&1 | head -1',
                "bash core/scripts/iteration-close.sh --phase productivity-check 2>&1 | head -1"):
        r = _run(_payload(cmd))
        assert _denied(r)
        assert re.search(r"(recurring|iteration)-close\.sh", json.loads(r.stdout)["hookSpecificOutput"]["permissionDecisionReason"])


@pytest.mark.skipif(sys.platform == "win32", reason="SIGPIPE under MSYS bash is not the Linux mechanism")
def test_the_refused_shape_really_loses_the_last_step_and_the_redirect_keeps_it(tmp_path):
    """Positive control for the predicate itself: the command the gate refuses, run for real, dies before its last
    step; the form the gate accepts finishes. The stand-in carries a gated script's name because the gate matches on it."""
    stand_in = tmp_path / "iteration-close.sh"
    stand_in.write_text('#!/usr/bin/env bash\nfor i in $(seq 1 20000); do echo "phase line $i ' + "x" * 60 + '"; done\necho landed > "$1"\n')
    marker = tmp_path / "landed"
    piped = f"bash {stand_in} {marker} 2>&1 | head -1"
    assert _denied(_run(_payload(piped)))
    r = subprocess.run([BASH, "-c", piped + '; echo "writer_rc=${PIPESTATUS[0]}"'], capture_output=True, text=True)
    assert "writer_rc=141" in r.stdout and not marker.exists()
    redirected = f'F={tmp_path}/out.log; bash {stand_in} {marker} > "$F" 2>&1; echo "writer_rc=$?"'
    assert not _denied(_run(_payload(redirected)))
    r = subprocess.run([BASH, "-c", redirected], capture_output=True, text=True)
    assert "writer_rc=0" in r.stdout and marker.exists()


@pytest.mark.skipif(sys.platform == "win32", reason="the advised line is bash")
def test_the_advised_command_runs_the_wrapper_in_a_session_without_a_scratch_folder(tmp_path):
    """The advice followed word for word. A session has no scratch folder until something makes it, and a redirect into a missing
    folder ends before the wrapper starts, so the step would be lost a second time."""
    (tmp_path / "recurring-close.sh").write_text("echo closed | tee landed\n")
    call = "bash recurring-close.sh g-1 routine"
    reason = json.loads(_run(_payload(f"{call} 2>&1 | tail -5")).stdout)["hookSpecificOutput"]["permissionDecisionReason"]
    advised = re.search(r'F=.*?tail -n 40 "\$F"', reason)[0].replace("<name>", "close").replace("<the wrapper's command>", call)
    assert "<" not in advised and not _denied(_run(_payload(advised)))
    r = subprocess.run([BASH, "-c", f"MIND_AGENT=a; MIND_SID=s; {advised}"], cwd=tmp_path, capture_output=True, text=True)
    assert (r.stdout, r.stderr) == ("closed\n", "") and (tmp_path / "landed").exists()


def _registry_needles():
    hooks = json.loads(REGISTRY.read_text(encoding="utf-8"))["hooks"]["PreToolUse"]
    found = [h for e in hooks if e.get("matcher") == "Bash" for h in e["hooks"] if h["command"].endswith("piped-wrapper-gate.sh")]
    assert len(found) == 1, "the gate must be registered once under PreToolUse[Bash]"
    return found[0]["needles"]


def test_registry_and_wrapper_hold_the_same_needle():
    wrapper_needles = re.findall(r"hook_bash_cannot_fire\s+'([^']+)'", WRAPPER.read_text(encoding="utf-8"))
    assert wrapper_needles == _registry_needles()


@pytest.mark.skipif(sys.platform == "win32", reason="the cheap-exit helper is bash")
def test_the_needle_never_skips_a_refused_command():
    """The cheap exit leaves only when no needle matches the raw payload, so every refused command must keep the gate running."""
    needles = _registry_needles()
    probe = f'source "{HELPER}"; if hook_bash_cannot_fire "$1"; then echo LEFT; else echo STAY; fi'
    for label, cmd in REFUSED:
        r = subprocess.run([BASH, "-c", probe, "x", needles[0]], input=json.dumps(_payload(cmd)), capture_output=True, text=True)
        assert r.stdout.strip() == "STAY", label
    r = subprocess.run([BASH, "-c", probe, "x", needles[0]], input=json.dumps(_payload("ls -la && echo done")), capture_output=True, text=True)
    assert r.stdout.strip() == "LEFT"


def test_audit_counts_unique_bash_calls_and_refusals(tmp_path):
    """Layer C: the denominator is the UNIQUE Bash tool_use ids (a transcript repeats a block, ), and a hit is a predicate refusal."""
    def line(i, cmd, name="Bash"):
        return json.dumps({"message": {"content": [{"type": "tool_use", "id": i, "name": name, "input": {"command": cmd}}]}})
    lines = [line("t1", "bash core/scripts/iteration-close.sh --goal g | tail"), line("t1", "bash core/scripts/iteration-close.sh --goal g | tail"),
             line("t2", "ls | head"), line("t3", "echo x", name="Read")]
    (tmp_path / "s.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    r = subprocess.run([sys.executable, str(AUDIT), "--transcripts", str(tmp_path)], capture_output=True, text=True)
    assert r.returncode == 0
    assert "2 unique Bash call(s)" in r.stdout and "1 refused" in r.stdout and "iteration-close.sh" in r.stdout
    r = subprocess.run([sys.executable, str(AUDIT), "--transcripts", "--exit-on-hits", str(tmp_path)], capture_output=True, text=True)
    assert r.returncode == 1


def _unreadable_lines(r):
    return [ln for ln in r.stdout.splitlines() if ": UNREADABLE: " in ln]


def test_plain_mode_names_missing_paths_counts_and_fails_the_run(tmp_path):
    """ (the  defect, second instance): two nonexistent paths used to
    print '0 hit(s) across 2 file(s) scanned' and exit 0, under --exit-on-hits too, so a typo
    in a sweep's path list read as a clean corpus."""
    gone = [tmp_path / "gone-a.sh", tmp_path / "gone-b.sh"]
    for flags in ((), ("--exit-on-hits",)):
        r = subprocess.run([sys.executable, str(AUDIT), *flags, *gone], capture_output=True, text=True)
        assert r.returncode == 3, (flags, r.stdout, r.stderr)
        assert len(_unreadable_lines(r)) == 2
        for p in gone:
            assert f"{p}: UNREADABLE: " in r.stdout
        assert r.stdout.splitlines()[-1] == "[piped-wrapper-audit] 0 hit(s) across 0 file(s) scanned, 2 unreadable"


def test_plain_mode_one_unreadable_path_does_not_lend_a_clean_count_to_the_rest(tmp_path):
    """guard-5348 applied here too: a file that reads clean must not lend its count to a path
    that was never opened."""
    ok = tmp_path / "ok.sh"
    ok.write_text("echo hello\n", encoding="utf-8")
    r = subprocess.run([sys.executable, str(AUDIT), ok, tmp_path / "gone.sh"], capture_output=True, text=True)
    assert r.returncode == 3
    assert r.stdout.splitlines()[-1] == "[piped-wrapper-audit] 0 hit(s) across 1 file(s) scanned, 1 unreadable"


def test_transcripts_mode_names_missing_paths_and_returns_three(tmp_path):
    """: the --transcripts loop used to increment its file count BEFORE open() and
    drop the OSError, so missing transcripts read as files scanned and the run exited 0."""
    gone = [tmp_path / "gone-a.jsonl", tmp_path / "gone-b.jsonl"]
    for flags in ((), ("--exit-on-hits",)):
        r = subprocess.run([sys.executable, str(AUDIT), "--transcripts", *flags, *gone], capture_output=True, text=True)
        assert r.returncode == 3, (flags, r.stdout, r.stderr)
        assert len(_unreadable_lines(r)) == 2
        for p in gone:
            assert f"{p}: UNREADABLE: " in r.stdout
        assert "0 unique Bash call(s) in 0 file(s)" in r.stdout
        assert "2 unreadable" in r.stdout


def test_transcripts_mode_names_a_directory_with_no_transcript_as_a_separate_finding(tmp_path):
    """: a directory holding no transcript is a valid glob input but the sweep never
    looked where it was pointed, so it is reported and fails the run like an unreadable path."""
    empty = tmp_path / "empty-dir"
    empty.mkdir()
    ok = tmp_path / "good.jsonl"
    ok.write_text(json.dumps({"message": {"content": [{"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "bash core/scripts/iteration-close.sh --goal g | tail"}}]}}) + "\n", encoding="utf-8")
    r = subprocess.run([sys.executable, str(AUDIT), "--transcripts", empty], capture_output=True, text=True)
    assert r.returncode == 3
    assert f"{empty}: UNREADABLE: no transcript (*.jsonl) inside" in r.stdout
    assert "1 unreadable" in r.stdout
    # A mixed run: the readable directory's transcript is still read and judged.
    r = subprocess.run([sys.executable, str(AUDIT), "--transcripts", ok, empty], capture_output=True, text=True)
    assert r.returncode == 3
    assert "1 unique Bash call(s) in 1 file(s), 1 refused" in r.stdout
    assert "1 unreadable" in r.stdout


@pytest.mark.parametrize("text", [None, "", "|", "| |", "'", '"', "$(", "`", "<<", "a | ", "(" * 50, "\x00\x01 | head", "bash x.sh | " + "head " * 10])
def test_decide_never_raises_and_allows_what_it_cannot_parse(text):
    assert decide(text) is None


def test_decide_skips_input_past_the_size_cap():
    assert decide("bash core/scripts/iteration-close.sh --goal g | head " + "x" * (MAX_TEXT + 1)) is None


@pytest.mark.parametrize("name,args,expected", [
    ("head", ["-3"], True), ("head", ["-c", "300"], True), ("head", ["-n", "-5"], False), ("head", ["--lines=-5"], False),
    ("grep", ["-q", "x"], True), ("grep", ["-qE", "x"], True), ("grep", ["-m1", "x"], True), ("grep", ["-l", "x"], True),
    ("grep", ["-c", "x"], False), ("grep", ["-E", "a|b"], False), ("grep", ["-v", "x"], False),
    ("sed", ["5q"], True), ("sed", ["-e", "/x/q"], True), ("sed", ["-n", "1,3p"], False), ("sed", ["s/q/x/"], False),
    ("awk", ["NR>2{exit}"], True), ("awk", ["{print $1}"], False), ("tail", ["-5"], False), ("cut", ["-c1-9"], False),
])
def test_early_exit_names_the_readers_that_can_cut_a_writer_off(name, args, expected):
    assert early_exit(name, args) is expected


def test_classify_scopes_an_entry_to_a_subcommand_or_a_flag():
    assert classify("worker_execute.py", ["claim-top", "--top", "10"]) == "store-write"
    assert classify("worker_execute.py", ["entry-brief", "g-1"]) is None
    assert classify("iteration-open.sh", ["--dispose", "g-1"]) == "store-write"
    assert classify("iteration-open.sh", ["--other"]) is None
    assert classify("run-full-suite.sh", []) == "close/gate"
    assert classify("wm-append.sh", []) is None and classify("iteration-push.sh", []) == "store-write"
    assert classify("iteration-close.sh", ["--help"]) is None and classify("retrieve.sh", ["x"]) is None
