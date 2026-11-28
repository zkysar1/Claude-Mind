"""Tests for the close-path advisory (close-path-advisory-gate.{sh,py}, _close_path_predicate.py).

guard-1451: the cases that matter spawn the real gate (or its wrapper) as a subprocess, feed it a real
PreToolUse payload on stdin and assert on what it emits. The in-process corpus is the recall/precision
evidence; the subprocess tests are the behaviour evidence.
guard-3134: every SILENT shape is paired with a TWIN that differs in one property and must FIRE, so a
silence that holds for an unrelated reason (an early exit, a mis-parse) cannot pass as a working one.
guard-1742: the wrapper runs in the invocation environment the harness provides (no MIND_*, no WORLD_*),
by absolute path, as $CLAUDE_PROJECT_DIR does.
guard-1943: the gate is asserted registered, once, on a matcher that covers Bash, Read and Grep.
Every test points the rate-limit stamp at tmp_path, so none touches the box's own stamp (or the reads log
beside it, which makes an emission say how many reads the box made within the hour).
"""

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = PROJECT_ROOT / "core" / "scripts"
GATE = SCRIPTS / "close-path-advisory-gate.py"
WRAPPER = SCRIPTS / "close-path-advisory-gate.sh"
SETTINGS = PROJECT_ROOT / ".claude" / "settings.json"

sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import hook_registry  # noqa: E402
from _bash_helpers import BASH  # noqa: E402
import _close_path_predicate as P  # noqa: E402

_FRAMEWORK_ENV_PREFIXES = ("MIND_", "WORLD_", "META_", "STORAGE_", "ENVIRONMENT_", "BODY_", "CLOSE_PATH_")
INJECTED = 'export PATH="core/scripts/.python-shim:$PATH"; export MIND_AGENT=alpha; export MIND_SID=0123abcd; '


# ------------------------------------------------------------------ PREDICATE corpus

# (tool, input, what detect returns): each silent row sits next to the twin that fires.
CORPUS = [
    # a reader on a close file fires; running the same file does not
    ("Bash", {"command": "sed -n 150,280p /opt/ayoai-mind/core/scripts/verify-preflight.py"}, "verify-preflight.py"),
    ("Bash", {"command": "py -3 core/scripts/verify-preflight.py --goal g-1"}, None),
    ("Bash", {"command": "grep -n reason-kind core/scripts/iteration-close.sh"}, "iteration-close.sh"),
    ("Bash", {"command": "bash core/scripts/iteration-close.sh --phase verify --goal g-1 --status completed"}, None),
    ("Bash", {"command": "cat core/scripts/closure-evidence-gate.py"}, "closure-evidence-gate.py"),
    ("Bash", {"command": "py -3 core/scripts/closure-evidence-gate.py --goal g-1"}, None),
    ("Bash", {"command": "grep -n RECURRING_TALLY_OWNER core/scripts/recurring-close.sh"}, "recurring-close.sh"),
    ("Bash", {"command": "bash core/scripts/recurring-close.sh g-1 routine --source world"}, None),
    # the env prefix the agent-inject hook prepends, and a cd, do not hide the reader
    ("Bash", {"command": INJECTED + 'grep -n -E "defer|NOT MET" core/scripts/gates/closure_evidence.py'},
     "gates/closure_evidence.py"),
    ("Bash", {"command": "cd /opt/ayoai-mind && sed -n '1,80p' .claude/skills/aspirations-verify/SKILL.md"},
     "aspirations-verify/SKILL.md"),
    # a later segment that reads fires; a pipe into a reader that names no close file does not
    ("Bash", {"command": "ls core/scripts | grep -i closure; grep -n not-due core/scripts/gates/residual_work.py"},
     "gates/residual_work.py"),
    ("Bash", {"command": "bash core/scripts/verify-preflight.sh --goal g-1 2>&1 | head -40"}, None),
    # a reader on the schema doc (the right reference) is silent; on the gate it fires
    ("Bash", {"command": "grep -n 'Closure Evidence Table' core/config/conventions/goal-schemas.md"}, None),
    ("Bash", {"command": "grep -n 'Closure Evidence Table' core/scripts/gates/closure_evidence.py"},
     "gates/closure_evidence.py"),
    # a file NAMED after a write redirection or inside a here-document is not read; before one it is
    ("Bash", {"command": "cat > note.txt <<'EOF'\nI ran iteration-close.sh and it's done\nEOF"}, None),
    ("Bash", {"command": "cat > core/scripts/iteration-close.sh <<'EOF'\nset -e\nEOF"}, None),
    ("Bash", {"command": "cat core/scripts/iteration-close.sh > copy.txt"}, "iteration-close.sh"),
    ("Bash", {"command": "grep -n foo core/scripts/iteration-close.sh > out.txt"}, "iteration-close.sh"),
    ("Bash", {"command": "echo see core/scripts/iteration-close.sh > out.txt"}, None),
    # an apostrophe inside double quotes is balanced; an unbalanced one falls back to a line-by-line reading
    ("Bash", {"command": "grep -n \"it's\" core/scripts/closure-evidence-write.sh"}, "closure-evidence-write.sh"),
    ("Bash", {"command": "echo \"it's\" core/scripts/closure-evidence-write.sh"}, None),
    ("Bash", {"command": "cat > note.txt <<'EOF'\nit's noted\nEOF\ngrep -n foo core/scripts/closure-evidence-write.sh"},
     "closure-evidence-write.sh"),
    ("Bash", {"command": "cat > note.txt <<'EOF'\nit's noted\nEOF\necho core/scripts/closure-evidence-write.sh"}, None),
    # Read and Grep tools by path, under both harnesses' spellings and either key
    ("Read", {"path": "/opt/ayoai-mind/core/scripts/gates/residual_work.py"}, "gates/residual_work.py"),
    ("Read", {"path": "/opt/ayoai-mind/core/scripts/aspirations.py"}, None),
    ("read_file", {"file_path": "C:\\Users\\x\\ayoai-mind\\core\\scripts\\iteration-close.sh"}, "iteration-close.sh"),
    ("Grep", {"pattern": "NOT MET", "path": "core/scripts/gates/closure_evidence.py"}, "gates/closure_evidence.py"),
    ("Grep", {"pattern": "gates/closure_evidence.py", "path": "core/scripts"}, None),
    # other tools never fire, even on a close file
    ("Write", {"file_path": "core/scripts/iteration-close.sh", "content": "x"}, None),
    ("Edit", {"file_path": "core/scripts/gates/closure_evidence.py"}, None),
    # no tool name reads as Bash, as for every Bash gate here
    (None, {"command": "tail -n 40 core/scripts/iteration-close.sh"}, "iteration-close.sh"),
    (None, {"command": ""}, None),
]


@pytest.mark.parametrize("tool,tool_input,expected", CORPUS)
def test_detect_corpus(tool, tool_input, expected):
    assert P.detect(tool, tool_input) == expected


def test_detect_survives_shapes_it_cannot_read():
    assert P.detect("Bash", None) is None
    assert P.detect("Bash", {"command": 7}) is None
    assert P.detect("Read", {"path": None}) is None


def test_the_wrapper_needle_is_a_superset_of_every_close_file():
    """The wrapper leaves before python when the payload matches no needle: a close file the needle missed
    would be a finding skipped in silence."""
    needle = re.compile(_wrapper_needles()[0])
    alternatives = [a.replace("\\.", ".") for a in P.CLOSE_FILES.pattern.replace("(?:py|sh)", "py").split("|")]
    assert len(alternatives) == 8
    for path in alternatives:
        assert needle.search(json.dumps({"tool_input": {"path": "core/scripts/" + path}})), path


def test_the_advisory_tells_a_worker_how_a_recurring_goal_closes():
    """Two worker Bodies that met guard-1591's reducer wording closed a recurring goal through recurring-close.sh
    and read its source 23 times in a day (2026-11-26). The pointer names the worker's own close for a recurring
    goal and whose close recurring-close.sh is, so a worker reading either script gets the answer."""
    assert P.detect("Read", {"path": "core/scripts/recurring-close.sh"}) == "recurring-close.sh"
    assert "recurring goal through the same worker-loop Phase 4a call" in P.ADVISORY
    assert "recurring-close.sh is the reducer's close" in P.ADVISORY


def test_the_advisory_gives_the_table_rows_and_the_check_that_reads_them():
    """Over the 24 h to 2026-11-27T08:19Z, 15 of 25 reading spells came with no pre-flight run before them, and the
    reads searched for the table's rows. Both texts name the pre-flight with the worker's file; the advisory also
    gives the rows, copied from the worker-loop skill (one source), and the command's flags are the CLI's own."""
    skill = (PROJECT_ROOT / ".claude" / "skills" / "worker-loop" / "SKILL.md").read_text(encoding="utf-8")
    rows = re.findall(r"`(OUTCOME <n>: [^`]+)`", P.ADVISORY)
    assert len(rows) == 2 and all(row in skill for row in rows), rows
    cli = (PROJECT_ROOT / "core" / "scripts" / "verify-preflight.py").read_text(encoding="utf-8")
    for text in (P.ADVISORY, P.ESCALATED):
        check = re.search(r"bash core/scripts/verify-preflight\.sh( --\S+ <[^>]+>)+", text)
        assert check, text[:160]
        flags = re.findall(r"(--[a-z-]+) <", check.group(0))
        assert flags == ["--goal", "--source", "--summary-file"], flags
        assert all(f'add_argument("{f}"' in cli for f in flags), flags


def test_the_advisory_points_at_a_recipe_that_exists():
    """The advisory sends a Body to one paragraph of the worker-loop skill through a grep it can run as written
    (a Body handed only 'worker-loop Phase 4a' searched aspirations-verify for it, 2026-11-23). The anchor must
    occur once, and the lines that grep prints must hold the release recipe the advisory promises."""
    found = re.search(r"grep -n -A(\d+) '([^']+)' (\S+)", P.ADVISORY)
    assert found, "the advisory names no grep anchor"
    after, anchor, rel = int(found.group(1)), found.group(2), found.group(3)
    lines = (PROJECT_ROOT / rel).read_text(encoding="utf-8").splitlines()
    hits = [i for i, line in enumerate(lines) if anchor in line]
    assert len(hits) == 1, hits
    window = "\n".join(lines[hits[0]:hits[0] + after + 1])
    for promised in ("aspirations-release.sh", "not-due", "precondition_unmet"):
        assert promised in window, promised


# ------------------------------------------------------------------ GATE, as a subprocess

def _env(stamp, **overrides):
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(_FRAMEWORK_ENV_PREFIXES) and k != "PROJECT_ROOT"}
    env[P.STAMP_ENV] = str(stamp)
    env.update(overrides)
    return env


def run_gate(tool_input, stamp, tool_name="Bash", raw=None):
    body = raw if raw is not None else json.dumps({"tool_name": tool_name, "tool_input": tool_input})
    return subprocess.run([sys.executable, str(GATE)], input=body, capture_output=True, text=True,
                          timeout=60, env=_env(stamp))


def test_gate_emits_the_advisory_once_and_records_it(tmp_path):
    stamp = tmp_path / "logs" / "close-path-advisory.emitted"
    proc = run_gate({"command": "sed -n 1,50p core/scripts/gates/closure_evidence.py"}, stamp)
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout)
    assert out["hookSpecificOutput"]["permissionDecision"] == "allow"
    assert out["hookSpecificOutput"]["additionalContext"] == P.ADVISORY
    assert out["systemMessage"] == P.ADVISORY
    lines = stamp.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1 and lines[0].endswith(" gates/closure_evidence.py")


def test_gate_stays_quiet_inside_the_quiet_window_and_speaks_after_it(tmp_path):
    stamp = tmp_path / "close-path-advisory.emitted"
    read = {"command": "grep -n x core/scripts/iteration-close.sh"}
    assert run_gate(read, stamp).stdout.strip()
    second = run_gate(read, stamp)
    assert second.returncode == 0 and second.stdout.strip() == ""
    old = time.time() - P.QUIET_S - 5
    os.utime(stamp, (old, old))
    third = run_gate(read, stamp)
    assert json.loads(third.stdout)["hookSpecificOutput"]["additionalContext"] == P.ADVISORY
    assert len(stamp.read_text(encoding="utf-8").splitlines()) == 2


def test_a_stamp_from_the_future_does_not_silence_the_gate(tmp_path):
    stamp = tmp_path / "close-path-advisory.emitted"
    stamp.write_text("", encoding="utf-8")
    later = time.time() + 3600
    os.utime(stamp, (later, later))
    assert run_gate({"command": "cat core/scripts/iteration-close.sh"}, stamp).stdout.strip()


def test_gate_is_silent_when_the_stamp_cannot_be_written(tmp_path):
    """Emitting without a record would emit on every call: the gate keeps quiet instead."""
    blocker = tmp_path / "a-file"
    blocker.write_text("x", encoding="utf-8")
    proc = run_gate({"command": "cat core/scripts/iteration-close.sh"}, blocker / "stamp")
    assert proc.returncode == 0 and proc.stdout.strip() == ""
    twin = run_gate({"command": "cat core/scripts/iteration-close.sh"}, tmp_path / "ok" / "stamp")
    assert twin.stdout.strip()


def test_gate_reads_the_read_tool_by_path(tmp_path):
    proc = run_gate({"path": "/x/core/scripts/gates/residual_work.py"}, tmp_path / "s", tool_name="Read")
    assert json.loads(proc.stdout)["hookSpecificOutput"]["additionalContext"] == P.ADVISORY


def test_gate_is_silent_on_a_run_and_on_bad_input(tmp_path):
    stamp = tmp_path / "s"
    for proc in (run_gate({"command": "bash core/scripts/iteration-close.sh --phase verify --goal g-1"}, stamp),
                 run_gate(None, stamp, raw="not json"),
                 run_gate(None, stamp, raw="[1, 2]")):
        assert proc.returncode == 0 and proc.stdout.strip() == ""
    assert not stamp.exists()
    assert not (tmp_path / "s.reads").exists(), "a run of the close is not a read of its source"


# ------------------------------------------------------------------ ESCALATION (2026-11-24)

def test_note_read_counts_the_reads_within_the_hour_and_keeps_the_newest(tmp_path):
    log = tmp_path / "logs" / "close-path-advisory.reads"
    now = 1_800_000_000
    for age in (P.ESCALATE_WINDOW_S + 60, P.ESCALATE_WINDOW_S + 1, 30, 10):
        P.note_read(str(log), "iteration-close.sh", now=now - age)
    assert P.note_read(str(log), "iteration-close.sh", now=now) == 3, "the two reads over an hour old fall out"
    log.write_text(log.read_text(encoding="utf-8") + "not a time\n%d future\n" % (now + 600), encoding="utf-8")
    assert P.note_read(str(log), "x", now=now) == 4, "an unreadable line and one from the future count as none"
    for _ in range(P.READS_KEEP + 20):
        P.note_read(str(log), "x", now=now)
    assert len(log.read_text(encoding="utf-8").splitlines()) == P.READS_KEEP


def test_the_text_escalates_at_the_threshold_with_the_count_and_the_same_recipe():
    assert P.advisory_text(P.ESCALATE_READS - 1) == P.ADVISORY
    at = P.advisory_text(P.ESCALATE_READS)
    assert at == P.ESCALATED.format(n=P.ESCALATE_READS) != P.ADVISORY, "it escalates AT the threshold"
    text = P.advisory_text(P.ESCALATE_READS + 2)
    assert text != P.ADVISORY and f"{P.ESCALATE_READS + 2} times in the last hour" in text
    assert "The close is its own check" in text and "writes no status" in text
    recipe = re.search(r"grep -n -A\d+ '[^']+' \S+", P.ADVISORY).group(0)
    assert recipe in text, "both texts send a Body to the same paragraph"


def test_gate_escalates_once_the_box_has_read_the_close_scripts_often(tmp_path):
    stamp = tmp_path / "close-path-advisory.emitted"
    read = {"command": "sed -n 1720,1900p core/scripts/iteration-close.sh"}
    first = run_gate(read, stamp)
    assert json.loads(first.stdout)["hookSpecificOutput"]["additionalContext"] == P.ADVISORY
    for _ in range(P.ESCALATE_READS - 2):
        assert run_gate(read, stamp).stdout.strip() == "", "inside the quiet window: still silent"
    old = time.time() - P.QUIET_S - 5
    os.utime(stamp, (old, old))
    out = json.loads(run_gate(read, stamp).stdout)["hookSpecificOutput"]["additionalContext"]
    assert out == P.ESCALATED.format(n=P.ESCALATE_READS), out[:120]
    assert len((tmp_path / "close-path-advisory.reads").read_text(encoding="utf-8").splitlines()) == P.ESCALATE_READS


@pytest.mark.parametrize("age, escalated", [(P.ESCALATE_WINDOW_S + 60, False), (60, True)])
def test_only_reads_within_the_hour_escalate(tmp_path, age, escalated):
    stamp = tmp_path / "close-path-advisory.emitted"
    then = int(time.time()) - age
    (tmp_path / "close-path-advisory.reads").write_text(
        "".join("%d iteration-close.sh\n" % then for _ in range(10)), encoding="utf-8")
    out = json.loads(run_gate({"command": "cat core/scripts/iteration-close.sh"}, stamp).stdout)
    text = out["hookSpecificOutput"]["additionalContext"]
    assert text == (P.ESCALATED.format(n=11) if escalated else P.ADVISORY)


# ------------------------------------------------------------------ WRAPPER, invocation environment

def _to_bash_path(p):
    s = str(p).replace("\\", "/")
    return "/" + s[0].lower() + s[2:] if len(s) >= 2 and s[1] == ":" else s


def run_wrapper(body, stamp):
    raw = body if isinstance(body, str) else json.dumps(body)
    return subprocess.run([BASH, _to_bash_path(WRAPPER)], input=raw, capture_output=True, text=True,
                          timeout=90, env=_env(stamp))


def test_wrapper_advises_in_the_harness_environment(tmp_path):
    stamp = tmp_path / "close-path-advisory.emitted"
    proc = run_wrapper({"tool_name": "Bash", "tool_input": {
        "command": INJECTED + "sed -n 300,378p .claude/skills/aspirations-verify/SKILL.md"}}, stamp)
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout)["hookSpecificOutput"]["additionalContext"] == P.ADVISORY
    assert stamp.exists()
    sentinel = PROJECT_ROOT / "core" / "logs" / "hook-fires" / "close-path-advisory-gate"
    assert sentinel.exists(), "hook-fire sentinel not written"


def test_wrapper_is_silent_and_quick_on_an_ordinary_command(tmp_path):
    started = time.monotonic()
    proc = run_wrapper({"tool_name": "Bash", "tool_input": {"command": "ls -la"}}, tmp_path / "s")
    assert proc.returncode == 0 and proc.stdout.strip() == "" and proc.stderr.strip() == ""
    assert time.monotonic() - started < 10


def test_wrapper_exits_zero_whatever_the_gate_does(tmp_path):
    proc = run_wrapper("not json", tmp_path / "s")
    assert proc.returncode == 0 and proc.stdout.strip() == ""


# ------------------------------------------------------------------ WIRING (guard-1943)

def _wrapper_needles():
    found = re.findall(r"hook_bash_cannot_fire '([^']+)'", WRAPPER.read_text(encoding="utf-8"))
    assert len(found) == 1
    return found


def _wired():
    settings = hook_registry.effective_settings(json.loads(SETTINGS.read_text(encoding="utf-8")))
    return [(entry.get("matcher"), hook)
            for entry in settings.get("hooks", {}).get("PreToolUse", [])
            for hook in entry.get("hooks", [])
            if "close-path-advisory-gate.sh" in hook.get("command", "")]


def test_gate_is_wired_on_bash_with_its_needles_and_on_read_and_grep():
    """A gate that is not registered never runs, and every other test here would still pass. Needles live only
    on the PreToolUse Bash block (test_hook_dispatch_needles), so the Read and Grep entries carry none: the
    wrapper's own early exit does that job there. One block per tool, because the per-slot reading in
    test_hook_dispatcher matches a block by a single tool name."""
    wired = {matcher: hook for matcher, hook in _wired()}
    assert len(_wired()) == 3 and set(wired) == {"Bash", "Read", "Grep"}, _wired()
    assert wired["Bash"].get("needles") == _wrapper_needles()
    assert "needles" not in wired["Read"] and "needles" not in wired["Grep"]
    for hook in wired.values():
        assert 0 < hook["timeout"] <= 15
