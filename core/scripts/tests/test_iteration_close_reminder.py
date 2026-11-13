"""test_iteration_close_reminder.py —  +  regression tests.

Pins TWO independent decisions in iteration-close-reminder.py. They are separate
questions and have opposite defaults; conflating them produced the g-115-4179
false-fire class.

WHETHER to inject at all (the outcome gate, g-115-4179):

  stdout carries "[<script>-close] ... ITERATION COMPLETE"     -> inject
  --help probe / usage error / invalid outcome-class or
    --source / truncated mid-phase output / no tool_response   -> inject NOTHING

WHICH reminder text, once a close is proven (g-115-1138):

  recurring-close.sh stdout contains
    "[recurring-close] OUTCOME=deep -- NEXT ACTION REQUIRED"   -> DEEP_RECURRING
  iteration-close.sh productivity-check (no OUTCOME marker)    -> GENERIC
  recurring-close.sh OUTCOME=routine (different marker text)   -> GENERIC
  unexpected tool_response shape                               -> GENERIC (fail-open)

g-115-4179 origin (discovered during g-001-10, 2026-07-31): the hook decided
whether to fire from the COMMAND TEXT alone and never checked whether the close
succeeded. `recurring-close.sh --help` was rejected, closed nothing, printed no
ITERATION COMPLETE — and the hook injected the full deadman-pair directive
asserting an iteration had closed. The directive is maximally imperative
("your terminal response MUST be EXACTLY these TWO batched tool calls"), so an
agent obeying it mid-goal abandons its in-flight work and re-enters the loop on
a false premise. guard-1118 / guard-1162 are the Layer-A compensations this gate
makes unnecessary.

Origin (zeta investigation g-115-1121, 2026-05-22): the hook predated the
g-115-977 outcome-aware imperative split in recurring-close.sh by 27 days.
PostToolUse system-reminder wins over plain stdout in LLM priority, so the
hook's generic Skill(aspirations) imperative silently overrode
recurring-close.sh's stdout directing Skill(aspirations-spark) first. Phase 6
spark was silently skipped on every deep recurring close (witnessed: charlie
session 67/68 iter 22, exp-g-115-22-2026-05-22-iter22-exemption-applied.md
line 34). Fix design: make the hook outcome-aware by reading tool_response
and detecting the OUTCOME=deep marker.

Test strategy: tmp_path-mocked PROJECT_ROOT with synthetic
agents/<agent>/session state (agent-state=RUNNING, agent-mode=autonomous,
running-session-id=<sid>, plus .active-agent-<sid> binding) so the hook's
mode gate passes deterministically. The 4 cases vary only tool_response —
session state is identical across cases.

Refs:
  - g-115-1138 (this Apply)
  - g-115-1121 (zeta investigation)
  - agents/zeta/reports/g-115-1121-posttool-hook-overrides-recurring-imperative-analysis.md
  - core/scripts/iteration-close-reminder.py (the consumer being pinned)
  - core/scripts/recurring-close.sh:691-697 (the producer side of the marker)
  - .claude/skills/aspirations/SKILL.md "Recurring-goal shortcut"
"""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
PROJECT_ROOT_REAL = CORE_SCRIPTS.parent.parent
HOOK_PY = CORE_SCRIPTS / "iteration-close-reminder.py"


def _build_fake_project(tmp_path: Path, agent: str, sid: str) -> Path:
    """Construct a minimal PROJECT_ROOT under tmp_path with agent session
    state files arranged so the hook's mode gate (state=RUNNING +
    mode=autonomous + running_sid=sid) passes.

    Returns the tmp PROJECT_ROOT path.
    """
    proj = tmp_path / "fake-mind"
    session_dir = proj / "agents" / agent / "session"
    session_dir.mkdir(parents=True, exist_ok=True)
    (session_dir / "agent-state").write_text("RUNNING\n", encoding="utf-8")
    (session_dir / "agent-mode").write_text("autonomous\n", encoding="utf-8")
    (session_dir / "running-session-id").write_text(sid + "\n", encoding="utf-8")
    # Legacy binding file (Phase 2.6 binding YAML is the preferred path but
    # the legacy fallback is the more portable mock for tests).
    (proj / f".active-agent-{sid}").write_text(agent + "\n", encoding="utf-8")
    return proj


def _invoke_hook(payload: dict, project_root: Path) -> tuple[int, str, str]:
    """Run iteration-close-reminder.py as a PostToolUse hook with the given
    payload as stdin JSON. Returns (rc, stdout, stderr).

    Each helper that needs to import _stdio (iteration-close-reminder.py's
    sibling) requires core/scripts/ on sys.path. The hook handles that itself
    via its own location — we just point cwd at PROJECT_ROOT.
    """
    env = os.environ.copy()
    # Strip session-binding env so the host's real session doesn't leak in.
    for k in list(env):
        if k.startswith("MIND_") or k == "PROJECT_ROOT":
            env.pop(k, None)
    env["PROJECT_ROOT"] = str(project_root).replace("\\", "/")
    # Ensure core/scripts is importable for the _stdio sibling. The hook
    # itself lives in the real repo, so its dirname IS core/scripts (the
    # path we point sys.executable at).
    env["PYTHONPATH"] = str(CORE_SCRIPTS)

    result = subprocess.run(
        [sys.executable, str(HOOK_PY)],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        env=env,
        cwd=str(project_root),
        timeout=15,
    )
    return result.returncode, result.stdout, result.stderr


def _additional_context(stdout: str) -> str:
    """Extract hookSpecificOutput.additionalContext from hook stdout JSON.

    Returns empty string when stdout is empty (hook's silent fail-open path)
    or the JSON shape is unexpected. The caller's assertions distinguish
    silence-fail-open from genuine selection.
    """
    if not stdout.strip():
        return ""
    try:
        data = json.loads(stdout)
    except json.JSONDecodeError:
        return ""
    return data.get("hookSpecificOutput", {}).get("additionalContext", "")


# Markers to assert. The DEEP marker is the unique phrase only the
# DEEP_RECURRING text contains; the GENERIC marker is the unique phrase
# only the GENERIC text contains. They are NON-overlapping by design —
# the goal of the fix is to make them distinguishable from the LLM's POV.
DEEP_MARKER = "Skill(aspirations-spark)"
GENERIC_MARKER = "Skill(aspirations) with args='loop'"
SID = "test-session-g-115-1138-zzz"
AGENT = "alpha"
COMMAND_RECURRING = "bash core/scripts/recurring-close.sh g-115-817 routine"
COMMAND_ITERATION_CLOSE = "bash core/scripts/iteration-close.sh --phase productivity-check"


def _make_payload(command: str, tool_response) -> dict:
    """Construct a PostToolUse payload for the hook to ingest.

    `tool_response` may be a dict (normal shape), None (missing key), or
    any other value — the test cases exercise different shapes.
    """
    payload = {
        "tool_name": "Bash",
        "tool_input": {"command": command},
        "session_id": SID,
    }
    if tool_response is not None:
        payload["tool_response"] = tool_response
    return payload


# ── Case 1: deep recurring close → DEEP_RECURRING reminder ──────────────


def test_deep_recurring_close_emits_outcome_aware_reminder(tmp_path):
    """recurring-close.sh stdout containing OUTCOME=deep marker should
    produce the spark-first reminder. Uses the literal em-dash (U+2014)
    that the production script emits (recurring-close.sh:694)."""
    proj = _build_fake_project(tmp_path, AGENT, SID)
    deep_stdout = (
        "[recurring-close] ═══ ITERATION COMPLETE ═══\n"
        "[recurring-close] OUTCOME=deep — NEXT ACTION REQUIRED: Call "
        "Skill(aspirations-spark) FIRST (Phase 6 fires on deep; NOT wrapped "
        "by recurring-close.sh), THEN Skill(aspirations) with args='loop'."
    )
    payload = _make_payload(
        COMMAND_RECURRING, {"stdout": deep_stdout, "stderr": "", "interrupted": False}
    )
    rc, stdout, stderr = _invoke_hook(payload, proj)
    assert rc == 0, f"hook exit non-zero: rc={rc}, stderr={stderr[-300:]}"
    ctx = _additional_context(stdout)
    assert DEEP_MARKER in ctx, (
        f"deep recurring close should emit Skill(aspirations-spark) reminder; "
        f"got additionalContext: {ctx[:400]}"
    )
    # The deep reminder MUST NOT direct generic args='loop' as the
    # very-next action — that would re-introduce the spark-skip bug.
    assert "VERY NEXT tool call MUST be Skill(aspirations-spark)" in ctx, (
        f"deep reminder should pin spark as the VERY NEXT call; got: {ctx[:400]}"
    )


# ── Case 2: routine recurring close → GENERIC reminder ──────────────────


def test_routine_recurring_close_emits_generic_reminder(tmp_path):
    """recurring-close.sh stdout for OUTCOME=routine should NOT match the
    deep marker (different literal string) and should produce the generic
    reminder directing Skill(aspirations) loop directly. Uses the literal
    em-dash that the production script emits."""
    proj = _build_fake_project(tmp_path, AGENT, SID)
    routine_stdout = (
        "[recurring-close] ═══ ITERATION COMPLETE ═══\n"
        "[recurring-close] OUTCOME=routine — NEXT ACTION REQUIRED: Call "
        "Skill(aspirations) with args='loop' as your VERY NEXT tool call."
    )
    payload = _make_payload(
        COMMAND_RECURRING,
        {"stdout": routine_stdout, "stderr": "", "interrupted": False},
    )
    rc, stdout, stderr = _invoke_hook(payload, proj)
    assert rc == 0, f"hook exit non-zero: rc={rc}, stderr={stderr[-300:]}"
    ctx = _additional_context(stdout)
    assert DEEP_MARKER not in ctx, (
        f"routine recurring close should NOT emit spark reminder; got: {ctx[:400]}"
    )
    assert GENERIC_MARKER in ctx, (
        f"routine recurring close should emit generic Skill(aspirations) reminder; "
        f"got: {ctx[:400]}"
    )


# ── Case 3: iteration-close productivity-check (non-recurring) → GENERIC


def test_iteration_close_productivity_check_emits_generic_reminder(tmp_path):
    """iteration-close.sh --phase productivity-check has no OUTCOME marker
    in its stdout. The generic reminder should fire."""
    proj = _build_fake_project(tmp_path, AGENT, SID)
    productivity_stdout = (
        "[iteration-close] ═══ ITERATION COMPLETE ═══\n"
        "[iteration-close] NEXT ACTION REQUIRED: Call Skill(aspirations) "
        "with args='loop' as your VERY NEXT tool call."
    )
    payload = _make_payload(
        COMMAND_ITERATION_CLOSE,
        {"stdout": productivity_stdout, "stderr": "", "interrupted": False},
    )
    rc, stdout, stderr = _invoke_hook(payload, proj)
    assert rc == 0, f"hook exit non-zero: rc={rc}, stderr={stderr[-300:]}"
    ctx = _additional_context(stdout)
    assert DEEP_MARKER not in ctx, (
        f"productivity-check should NOT emit spark reminder; got: {ctx[:400]}"
    )
    assert GENERIC_MARKER in ctx, (
        f"productivity-check should emit generic reminder; got: {ctx[:400]}"
    )


# ── Case 4 + malformed shapes: no close evidence → inject NOTHING ───────
#
# CONTRACT CHANGE,  (2026-07-31). These three cases previously
# asserted GENERIC_MARKER — i.e. "no evidence of a close → fire anyway". That
# was the  fail-open, and it was written to answer a DIFFERENT
# question than the one it ended up governing:
#
#   _is_deep_recurring_close  answers WHICH reminder (deep vs generic).
#     Fail-open there is right, and is UNCHANGED — an unknown shape still
#     degrades to the generic text rather than crashing.
#   _close_actually_completed answers WHETHER to emit one at all.
#     Fail-open there is WRONG: it injects a maximally-imperative "an
#     iteration just closed" directive on no evidence that one did.
#
# The three cases below exercise the second question, so their assertion
# flips. Their original intent — the hook must not crash on a weird payload —
# is preserved verbatim in the rc == 0 assertions. Direction is deliberate and
# specified by the goal: a FALSE fire tells the agent to abandon live work; a
# MISSED fire is caught by the Stop hook, return-protocol discipline, and the
# pending_phase_6_spark sentinel.


def test_missing_tool_response_injects_nothing(tmp_path):
    """Older Claude Code versions / non-standard payloads may omit
    tool_response entirely. The hook must NOT crash (rc=0) AND must inject
    nothing — with no tool_response there is no evidence any iteration
    closed."""
    proj = _build_fake_project(tmp_path, AGENT, SID)
    # tool_response key entirely absent from the payload.
    payload = _make_payload(COMMAND_RECURRING, tool_response=None)
    rc, stdout, stderr = _invoke_hook(payload, proj)
    assert rc == 0, (
        f"hook must fail-open (rc=0) when tool_response missing; "
        f"got rc={rc}, stderr={stderr[-300:]}"
    )
    assert stdout.strip() == "", (
        f"missing tool_response is NO evidence of a close — the hook must "
        f"inject nothing; got stdout: {stdout[:400]}"
    )


def test_non_dict_tool_response_injects_nothing(tmp_path):
    """tool_response is a string instead of a dict — no crash, no injection."""
    proj = _build_fake_project(tmp_path, AGENT, SID)
    payload = _make_payload(COMMAND_RECURRING, tool_response="not-a-dict")
    rc, stdout, _ = _invoke_hook(payload, proj)
    assert rc == 0
    assert stdout.strip() == "", (
        f"non-dict tool_response carries no close marker — inject nothing; "
        f"got stdout: {stdout[:400]}"
    )


def test_tool_response_missing_stdout_injects_nothing(tmp_path):
    """tool_response present but stdout key missing — no crash, no injection."""
    proj = _build_fake_project(tmp_path, AGENT, SID)
    payload = _make_payload(
        COMMAND_RECURRING, tool_response={"stderr": "x", "interrupted": False}
    )
    rc, stdout, _ = _invoke_hook(payload, proj)
    assert rc == 0
    assert stdout.strip() == "", (
        f"tool_response without stdout carries no close marker — inject "
        f"nothing; got stdout: {stdout[:400]}"
    )


# ── : the false-fire class the outcome gate closes ────────────
#
# Every case below invokes a close script by command text (so the pre-fix
# predicate matched and fired) while closing NOTHING. Each is reachable from a
# normal agent turn: a --help probe, and the three early-exit rejections in
# recurring-close.sh (usage L135, invalid outcome-class L145, invalid --source
# L164). Per guard-1943, a suite that only feeds a SUCCESSFUL close cannot
# distinguish the pre-fix hook from the fixed one — these are the cases that
# can.


def test_help_probe_that_closed_nothing_injects_nothing(tmp_path):
    """The observed incident (, 2026-07-31): `recurring-close.sh
    --help` is rejected by the script, prints no ITERATION COMPLETE, and
    closes nothing — yet the command text matched and the full deadman-pair
    directive fired. Obeying it mid-goal abandons the in-flight goal."""
    proj = _build_fake_project(tmp_path, AGENT, SID)
    payload = _make_payload(
        "bash core/scripts/recurring-close.sh --help",
        {
            "stdout": "",
            "stderr": "recurring-close: unknown flag --help\n",
            "interrupted": False,
        },
    )
    rc, stdout, stderr = _invoke_hook(payload, proj)
    assert rc == 0, f"hook exit non-zero: rc={rc}, stderr={stderr[-300:]}"
    assert stdout.strip() == "", (
        f"a rejected --help probe closed no iteration — the hook must inject "
        f"nothing; got stdout: {stdout[:400]}"
    )


@pytest.mark.parametrize(
    "label,command,resp_stdout,resp_stderr",
    [
        (
            "usage-error",
            "bash core/scripts/recurring-close.sh",
            "",
            "recurring-close: usage: recurring-close.sh <goal-id> "
            "<outcome-class> [--source <world|agent>]\n",
        ),
        (
            "invalid-outcome-class",
            "bash core/scripts/recurring-close.sh g-001-05 banana",
            "",
            "recurring-close: invalid outcome class 'banana' "
            "(expected: routine|deep)\n",
        ),
        (
            "invalid-source",
            "bash core/scripts/recurring-close.sh g-001-05 routine --source moon",
            "",
            "recurring-close: invalid --source 'moon' (expected: world|agent)\n",
        ),
        (
            "iteration-close-phase-rejected",
            "bash core/scripts/iteration-close.sh --phase productivity-check",
            "[iteration-close] missing required flag(s): --source\n",
            "",
        ),
    ],
)
def test_rejected_close_invocations_inject_nothing(
    tmp_path, label, command, resp_stdout, resp_stderr
):
    """Each early-exit rejection path matched the command-text predicate and
    fired the reminder pre-fix. None of them printed ITERATION COMPLETE,
    because none of them closed anything."""
    proj = _build_fake_project(tmp_path, AGENT, SID)
    payload = _make_payload(
        command,
        {"stdout": resp_stdout, "stderr": resp_stderr, "interrupted": False},
    )
    rc, stdout, hook_stderr = _invoke_hook(payload, proj)
    assert rc == 0, f"[{label}] hook exit non-zero: rc={rc}, {hook_stderr[-300:]}"
    assert stdout.strip() == "", (
        f"[{label}] closed no iteration — the hook must inject nothing; "
        f"got stdout: {stdout[:400]}"
    )


def test_partial_output_without_the_marker_injects_nothing(tmp_path):
    """A close that ran real work but died before its terminal marker (a
    mid-phase crash, a truncated stream) is NOT a completed iteration. The
    gate keys on the marker, not on 'stdout looks close-ish'."""
    proj = _build_fake_project(tmp_path, AGENT, SID)
    truncated = (
        "[iteration-close] retrieval gate (state-update): inferred utilization\n"
        "[loop-state-bump-counters] outcome=deep goals_completed=162\n"
        "[iteration-close] iteration-commit: {\"commit_sha\": \"abc123\"}\n"
    )
    payload = _make_payload(
        COMMAND_ITERATION_CLOSE,
        {"stdout": truncated, "stderr": "", "interrupted": True},
    )
    rc, stdout, _ = _invoke_hook(payload, proj)
    assert rc == 0
    assert stdout.strip() == "", (
        f"close output without the terminal marker is not a completed "
        f"iteration; got stdout: {stdout[:400]}"
    )


def test_marker_survives_rule_character_drift(tmp_path):
    """The gate anchors on the two STABLE literals — the bracketed producer
    tag and the phrase — so a cosmetic change to the U+2550 rule characters
    cannot silently re-open the false-fire (the same tolerance
    _DEEP_RECURRING_RE has for dash drift). Mirrors the producer-side pin in
    /verify-learning sq-018."""
    proj = _build_fake_project(tmp_path, AGENT, SID)
    for variant in (
        "[iteration-close] ═══ ITERATION COMPLETE ═══",   # production literal
        "[iteration-close] === ITERATION COMPLETE ===",   # ascii drift
        "[iteration-close] --- ITERATION COMPLETE ---",   # hyphen drift
        "[iteration-close] ITERATION COMPLETE",           # rule removed
    ):
        payload = _make_payload(
            COMMAND_ITERATION_CLOSE,
            {"stdout": variant + "\n", "stderr": "", "interrupted": False},
        )
        rc, stdout, _ = _invoke_hook(payload, proj)
        assert rc == 0
        ctx = _additional_context(stdout)
        assert GENERIC_MARKER in ctx, (
            f"marker variant {variant!r} should still be recognised as a "
            f"completed close; got: {ctx[:200]}"
        )


def test_tag_and_phrase_on_separate_lines_do_not_pair(tmp_path):
    """The gate's inter-literal run excludes newlines, so a producer tag on
    one line cannot pair with the phrase on another to manufacture a false
    positive."""
    proj = _build_fake_project(tmp_path, AGENT, SID)
    payload = _make_payload(
        COMMAND_RECURRING,
        {
            "stdout": "[recurring-close] starting\nsome ITERATION COMPLETE text\n",
            "stderr": "",
            "interrupted": False,
        },
    )
    rc, stdout, _ = _invoke_hook(payload, proj)
    assert rc == 0
    assert stdout.strip() == "", (
        f"tag and phrase on separate lines must not pair; got: {stdout[:400]}"
    )


# ── INTERVAL MOVED review (): PREFIX the reminder, never replace it ──
# recurring-close.sh prints an INTERVAL MOVED review when this close's own tuner
# moved the goal's interval_hours. The reminder outranks that stdout, so when the
# review printed the reminder must lead with it; otherwise the reminder is
# byte-identical to before. The same contract is pinned against the producer's
# REAL bytes in test_recurring_close_interval_review.py section D.

REVIEW_HEADLINE = (
    "[recurring-close] ⚠ INTERVAL MOVED — g-115-817 interval_hours 4.0h -> 2.67h "
    "across this close's auto-contract step (consecutive_deep=3, "
    "original_interval_hours=4.0)."
)
PREFIX_HEAD = "<system-reminder>\nFIRST settle the INTERVAL MOVED review"


def _ctx_for(tmp_path, stdout_text):
    proj = _build_fake_project(tmp_path, AGENT, SID)
    payload = _make_payload(
        COMMAND_RECURRING, {"stdout": stdout_text, "stderr": "", "interrupted": False}
    )
    rc, stdout, stderr = _invoke_hook(payload, proj)
    assert rc == 0, f"hook exit non-zero: rc={rc}, stderr={stderr[-300:]}"
    return _additional_context(stdout)


@pytest.mark.parametrize("close_lines,marker", [
    ("[recurring-close] ═══ ITERATION COMPLETE ═══\n"
     "[recurring-close] OUTCOME=routine — NEXT ACTION REQUIRED (settle the "
     "INTERVAL MOVED review above first): Call Skill(aspirations) with args='loop'.",
     GENERIC_MARKER),
    ("[recurring-close] ═══ ITERATION COMPLETE ═══\n"
     "[recurring-close] OUTCOME=deep — NEXT ACTION REQUIRED (settle the "
     "INTERVAL MOVED review above first): Call Skill(aspirations-spark) FIRST.",
     DEEP_MARKER),
])
def test_interval_review_prefixes_the_reminder(tmp_path, close_lines, marker):
    plain = _ctx_for(tmp_path, close_lines)
    reviewed = _ctx_for(tmp_path, "\n" + REVIEW_HEADLINE + "\n" + close_lines)
    assert marker in plain and "INTERVAL MOVED" not in plain, plain[:400]
    assert reviewed.startswith(PREFIX_HEAD), reviewed[:400]
    prefix = reviewed[len("<system-reminder>\n"):reviewed.index("THEN:\n") + len("THEN:\n")]
    # Prefixed once, and everything after the prefix is the unchanged reminder.
    assert reviewed.replace(prefix, "", 1) == plain, (reviewed, plain)
    assert reviewed.count("INTERVAL MOVED") == 1, reviewed


@pytest.mark.parametrize("stdout_text", [
    # the phrase after WORD characters is not the headline
    "[recurring-close] OUTCOME=routine said INTERVAL MOVED\n",
    # the tag and the phrase on separate lines must not pair
    "[recurring-close]\n⚠ INTERVAL MOVED\n",
])
def test_only_the_review_headline_prefixes(tmp_path, stdout_text):
    ctx = _ctx_for(tmp_path, stdout_text + "[recurring-close] ═══ ITERATION COMPLETE ═══\n")
    assert GENERIC_MARKER in ctx and not ctx.startswith(PREFIX_HEAD), ctx[:400]


# ── Orphaned-stdin regression (): hook must NOT hang forever ──
# Before the guard-664 daemon-thread+join(timeout) fix, json.load(sys.stdin)
# blocked INDEFINITELY when the stdin pipe's write-end was held open by an
# inherited/orphaned handle — pid-28404 ran 343h (stale-jobs-scan flagged it,
# stale-scanner overage-deadlock). The fix makes the hook self-exit at the
# timeout instead. This test holds the pipe open and asserts the process exits.


def test_orphaned_stdin_does_not_hang_forever(tmp_path):
    """Hold the hook's stdin pipe open (never write, never close) to simulate
    the orphaned/inherited pipe that produced the 343h pid-28404 orphan. With
    ITERATION_CLOSE_REMINDER_STDIN_TIMEOUT_S=2, the hook MUST self-exit (rc 0)
    via the guard-664 daemon-thread + join() deadline rather than blocking on
    json.load(sys.stdin). A regression to a bare blocking read makes p.wait
    raise TimeoutExpired -> test fails. (g-115-1382)"""
    proj = _build_fake_project(tmp_path, AGENT, SID)
    env = os.environ.copy()
    for k in list(env):
        if k.startswith("MIND_") or k == "PROJECT_ROOT":
            env.pop(k, None)
    env["PROJECT_ROOT"] = str(proj).replace("\\", "/")
    env["PYTHONPATH"] = str(CORE_SCRIPTS)
    env["ITERATION_CLOSE_REMINDER_STDIN_TIMEOUT_S"] = "2"

    proc = subprocess.Popen(
        [sys.executable, str(HOOK_PY)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        cwd=str(proj),
    )
    try:
        # Never write to or close proc.stdin: the reader thread blocks on
        # read(), the 2s join() deadline must fire, and the process exits.
        # 8s is a generous margin over the 2s stdin timeout.
        rc = proc.wait(timeout=8)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
        pytest.fail(
            "hook hung > 8s on an orphaned stdin pipe — the guard-664 "
            "daemon-thread+join(timeout) read regressed to a blocking "
            "json.load(sys.stdin) (g-115-1382 343h-orphan class)"
        )
    finally:
        try:
            proc.stdin.close()
        except Exception:
            pass
    assert rc == 0, f"hook should fail-open rc=0 on stdin timeout; got rc={rc}"


# ── : the COMMAND gate is quote-aware ────────────────────────────
#
# `_command_invokes_iteration_close` used to split the command on `[;&|]+` with no
# regard for quotes, so a quoted grep alternation over a close script was cut into
# fragments and one fragment began with the script: a plain grep injected the
# maximally-imperative "an iteration just closed" directive. Measured by replaying
# 359 recorded genuine injections of one reducer session: 2 were such fragments
# (a `grep -n "...\|OUTCOME=" recurring-close.sh | head` and a log poll whose
# `ps | grep -E 'a|recurring-close.sh g-1'` alternation sat inside quotes).
#
# The same replay priced the obvious fix. A quote-aware split that does nothing
# else dropped 17 of the 359 REAL closes: 16 carry a heredoc body (an apostrophe
# in the body unbalances the quote tracker and hides the close) and 1 runs inside
# `bash -c '...'`. So every real-close case below is a shape that naive splitter
# lost, and each one fails when its part of the fix is reverted (guard-1475; the
# mutation table is in the goal's outcome_note).
#
# The OUTCOME gate is deliberately NOT anchored at column 0, and the last two
# tests pin why: 91 of those 359 real fires ran `grep -n` over the close's own
# log and named the banner (`close > log 2>&1; grep -n 'ITERATION COMPLETE' log`),
# so the stdout is the banner behind a `NNN:` prefix.


def _load_hook_module():
    sys.path.insert(0, str(CORE_SCRIPTS))
    spec = importlib.util.spec_from_file_location("_icr_hook_under_test", HOOK_PY)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_hook = _load_hook_module()

# What PreToolUse[Bash] (bash-agent-inject.py) prepends to every command in
# production, so the real invocation sits at a later statement.
INJECTED_PREFIX = (
    'export PATH="/opt/shims:$PATH"; export MIND_AGENT=alpha; export MIND_SID=sid-0; '
)

NOT_A_CLOSE = {
    # The recorded 2026-11-08T09:58:16Z false fire: the quoted alternation ends in a
    # bare OUTCOME= fragment that the old env-assignment regex read as `OUTCOME=" `.
    "recorded-grep-alternation-ending-in-OUTCOME=": (
        r'cd /opt/ayoai-mind && grep -n "ITERATION COMPLETE\|Skill(\|imperative'
        r'\|NEXT ACTION\|OUTCOME=" core/scripts/recurring-close.sh | head -40 | cut -c1-240'
    ),
    "one-pattern-grep-with-a-bar-in-the-pattern": (
        "grep -E 'a|recurring-close.sh g-1' log"
    ),
    "ps-grep-log-poll-alternation": (
        "ps -eo pid,args | grep -E 'iteration-close.sh --phase|recurring-close.sh g-353-178"
        "|canary' | grep -v grep | head -3"
    ),
    "double-quoted-semicolon-in-an-echo": (
        'echo "note; bash core/scripts/recurring-close.sh g-1 routine"'
    ),
    "single-quoted-alternation-naming-productivity-check": (
        "grep -n 'x|iteration-close.sh --phase productivity-check' f.log"
    ),
    "heredoc-body-quotes-a-close-after-a-semicolon": (
        "cat > note.txt <<'EOF'\n"
        "then run it; bash core/scripts/recurring-close.sh g-1 routine\n"
        "EOF"
    ),
    # Escaped quotes inside a `bash -c "..."` string: the inner command is read right only
    # once the escapes are undone.
    "escaped-quotes-in-a-bash-c-string-hide-the-close": (
        r'''bash -c "echo \"note; bash core/scripts/recurring-close.sh g-1 routine\""'''
    ),
}

REAL_CLOSE = {
    "plain": "bash core/scripts/recurring-close.sh g-001-02 routine --source world",
    "env-assigned": (
        "MIND_AGENT=alpha bash core/scripts/iteration-close.sh --phase productivity-check"
        " --source world"
    ),
    "quoted-env-value-double": (
        'SUMMARY="two words; and a semicolon" bash core/scripts/recurring-close.sh g-001-02'
        " routine"
    ),
    "quoted-env-value-single": (
        "NOTE='a b' bash core/scripts/iteration-close.sh --phase productivity-check"
    ),
    # Env values the old `\S+` accepted and a quote-only value grammar would have lost: a
    # quoted piece with a suffix, and quoted pieces joined by an escaped quote.
    "env-value-quoted-piece-with-a-suffix": (
        'LOG_DIR="$D"/run bash core/scripts/recurring-close.sh g-001-02 routine'
    ),
    "env-value-quotes-joined-by-an-escaped-quote": (
        "NOTE='it'\\''s' bash core/scripts/iteration-close.sh --phase productivity-check"
    ),
    "and-chained": "cd /opt/ayoai-mind && bash core/scripts/recurring-close.sh g-001-02 deep",
    "after-a-quoted-semicolon": (
        'echo "a; b"; bash core/scripts/recurring-close.sh g-001-02 routine'
    ),
    # The recorded idiom: note written by heredoc, close on the next line behind a `;`.
    # The body's apostrophe pairs with the escaped one in the trailing echo for a tracker
    # that does not drop the body (inside its single-quote state a backslash escapes
    # nothing). That tracker finishes BALANCED with the close inside a "quoted" region,
    # so the open-quote fallback never rescues it and the close is lost.
    "heredoc-body-with-an-apostrophe-before-the-close": (
        "cat > f <<'EOF'\n"
        "it's the first line; a | pipe & an ampersand\n"
        "EOF\n"
        'wc -c f; bash core/scripts/recurring-close.sh g-001-01 routine --summary "$(cat f)"'
        "; echo it\\'s done"
    ),
    "heredoc-on-the-closes-own-line": (
        "bash core/scripts/iteration-close.sh --phase productivity-check <<'EOF'\n"
        "body; it's | here\n"
        "EOF"
    ),
    "bash-c-single-quoted": "bash -c 'bash core/scripts/recurring-close.sh g-001-02 routine'",
    "bash-c-double-quoted": (
        'bash -c "bash core/scripts/recurring-close.sh g-001-02 routine --summary \\"x y\\""'
    ),
    # The recorded 2026-09-28 shape: a subshell, nohup, env assignments, and the close
    # as the SECOND statement inside the quoted string.
    "nohup-env-bash-c-chain": (
        "L=x.log; (nohup env MIND_AGENT=echo MIND_GOAL_ID=g-1 bash -c "
        "'bash core/scripts/iteration-close.sh --phase learning-gate --goal g-1; "
        'echo "LG=$?"; bash core/scripts/iteration-close.sh --phase productivity-check '
        "--source world' > $L 2>&1 &)"
    ),
    # Tracker confusion must reproduce the OLD verdict, never lose a close.
    "odd-apostrophe-falls-back-to-the-plain-split": (
        "echo it's; bash core/scripts/recurring-close.sh g-001-02 routine"
    ),
    "unterminated-heredoc-falls-back-to-the-plain-split": (
        "cat <<'EOF'\nno terminator here; bash core/scripts/recurring-close.sh g-001-02 routine"
    ),
}


@pytest.mark.parametrize("label", sorted(NOT_A_CLOSE))
def test_text_that_merely_names_a_close_is_not_an_invocation(label):
    command = NOT_A_CLOSE[label]
    assert _hook._command_invokes_iteration_close(command) is False, command
    assert _hook._command_invokes_iteration_close(INJECTED_PREFIX + command) is False, command


@pytest.mark.parametrize("label", sorted(REAL_CLOSE))
def test_every_real_close_shape_is_still_an_invocation(label):
    command = REAL_CLOSE[label]
    assert _hook._command_invokes_iteration_close(command) is True, command
    assert _hook._command_invokes_iteration_close(INJECTED_PREFIX + command) is True, command


# `bash -c '...'` is the one quoted place a real close lives, so it is followed through the
# words that go in front of a command and through the shell and flag spellings.
SHELL_C_WRAPPERS = (
    "nohup", "exec", "time", "setsid", "command", "env", "sudo",
    "nice -n 10", "ionice -c 3", "timeout 600", "stdbuf -oL",
)
SHELL_C_SPELLINGS = ("bash -c", "bash -lc", "sh -ec", "zsh -c", "dash -c")
CLOSE_IN_A_STRING = "bash core/scripts/recurring-close.sh g-001-02 routine"


def test_a_close_inside_a_shell_c_string_survives_every_wrapper_and_spelling():
    for wrapper in ("",) + SHELL_C_WRAPPERS:
        for spelling in SHELL_C_SPELLINGS:
            command = f"{wrapper} {spelling} '{CLOSE_IN_A_STRING}'".strip()
            assert _hook._command_invokes_iteration_close(command) is True, command


def test_nested_shell_c_strings_are_followed_two_levels_deep_and_no_further():
    two = rf'''bash -c "bash -c '{CLOSE_IN_A_STRING}'"'''
    three = rf'''bash -c "bash -c \"bash -c '{CLOSE_IN_A_STRING}'\""'''
    assert _hook._command_invokes_iteration_close(two) is True, two
    assert _hook._command_invokes_iteration_close(three) is False, three


def test_commands_that_do_not_name_a_close_skip_the_scan(monkeypatch):
    """Both close regexes need the script's literal name, so the scan may be skipped for
    every other command: the hook runs after EVERY Bash call."""
    def boom(_command):
        raise AssertionError("scanned a command that names no close script")
    monkeypatch.setattr(_hook, "_statement_segments", boom)
    assert _hook._command_invokes_iteration_close("ls -la && echo 'a;b' | head") is False


# The scanner contract, asserted on its own output: through the gate alone, the open-quote
# fallback hides every scanner defect that ends unbalanced (a here-string once read as a
# heredoc operator went unseen for exactly that reason).


def test_scanner_splits_on_separators_outside_quotes_only():
    assert _hook._statement_segments('echo "a; b"; ls | head && true') == [
        'echo "a; b"', " ls ", " head ", " true"]
    assert _hook._statement_segments("echo a\\;b; ls") == ["echo a\\;b", " ls"]


def test_scanner_drops_heredoc_bodies_and_keeps_the_text_around_them():
    assert _hook._statement_segments(
        "cat > f <<'EOF'\nbody; it's | x\nEOF\nwc -c f; ls"
    ) == ["cat > f <<'EOF'\nwc -c f", " ls"]
    # `<<-` strips leading tabs from the terminator line
    assert _hook._statement_segments("cat <<-EOF\n\tbody\n\tEOF\nls") == ["cat <<-EOF\nls"]
    # two operators on one line take their bodies in operator order
    assert _hook._statement_segments("cat <<A <<B\n1\nA\n2\nB\nls") == ["cat <<A <<B\nls"]


def test_scanner_reads_a_here_string_as_text_not_a_heredoc():
    assert _hook._statement_segments('cat <<< "x"\nls') == ['cat <<< "x"\nls']


def test_scanner_gives_up_instead_of_guessing():
    for command in ("echo it's; ls", 'echo "open; ls', "cat <<'EOF'\nno terminator", "cat <<EOF"):
        assert _hook._statement_segments(command) is None, command


ODD_INPUTS = [
    "echo recurring-close.sh \\",                       # trailing backslash
    "cat <<",                                           # bare operator, no word
    "cat <<'EOF'",                                      # operator, no newline, no body
    "bash -c 'recurring-close.sh",                      # unterminated -c string
    'bash -c "recurring-close.sh \\',                   # escape at the end of a -c string
    "echo $'it\\'s' recurring-close.sh; echo '",        # ANSI-C quote the scanner does not know
    "((((((((((( recurring-close.sh",
]


def test_odd_input_never_raises():
    for command in ODD_INPUTS:
        try:
            result = _hook._command_invokes_iteration_close(command)
        except Exception as exc:  # the gate must answer a bool for ANY text
            pytest.fail(f"{type(exc).__name__} on {command!r}")
        assert isinstance(result, bool), command


# ── the outcome gate stays unanchored: end-to-end, both directions ──────────


def test_recorded_grep_of_the_close_script_source_injects_nothing(tmp_path):
    """The recorded false fire, end to end. Its stdout is real `grep -n` output over the
    close script SOURCE, including the banner's own source line, which satisfies the
    outcome gate by itself: the command gate is what rejects it."""
    proj = _build_fake_project(tmp_path, AGENT, SID)
    payload = _make_payload(
        NOT_A_CLOSE["recorded-grep-alternation-ending-in-OUTCOME="],
        {
            "stdout": (
                '1009:    echo "[recurring-close] ═══ ITERATION COMPLETE ═══"\n'
                "1010:    # imperative: Skill(aspirations) with args='loop'\n"
                '1011:    echo "[recurring-close] OUTCOME=${OUTCOME} — NEXT ACTION REQUIRED"\n'
            ),
            "stderr": "",
            "interrupted": False,
        },
    )
    rc, stdout, stderr = _invoke_hook(payload, proj)
    assert rc == 0, f"hook exit non-zero: rc={rc}, stderr={stderr[-300:]}"
    assert stdout.strip() == "", (
        f"a grep over a close script's source closed nothing; got: {stdout[:400]}"
    )


def test_close_whose_stdout_is_a_grep_n_of_its_own_log_still_fires(tmp_path):
    """Why the outcome gate is NOT anchored at column 0: this is the shape of 91 of the
    359 recorded genuine reminders. The close ran (statement 1) and its stdout, as the
    hook sees it, is the banner behind grep -n's `NNN:` prefix."""
    proj = _build_fake_project(tmp_path, AGENT, SID)
    payload = _make_payload(
        "S=agents/alpha/temp; bash core/scripts/recurring-close.sh g-001-02 routine "
        "--source world > $S/close.log 2>&1; grep -n 'ITERATION COMPLETE' $S/close.log",
        {
            "stdout": "7:[recurring-close] ═══ ITERATION COMPLETE ═══\n",
            "stderr": "",
            "interrupted": False,
        },
    )
    rc, stdout, stderr = _invoke_hook(payload, proj)
    assert rc == 0, f"hook exit non-zero: rc={rc}, stderr={stderr[-300:]}"
    assert GENERIC_MARKER in _additional_context(stdout), (
        f"a real close read back through grep -n must still fire; got: {stdout[:400]}"
    )


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
